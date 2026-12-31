"""
ValidationProcessor - Validation Mode Implementation for QML Static Validation

This processor handles static validation of questionnaires:
- Uses the asking order (file order) + ItemClassifier for Z3 validation
- Determines item availability (ALWAYS/CONDITIONALLY/NEVER)
- Determines postcondition effects (TAUTOLOGICAL/CONSTRAINING/INFEASIBLE)
- Generates graph data with classification colors for visualization
- Supports isolated Z3 validation for safety

Uses the common QMLEngine pipeline then adds Z3-based item classification.
"""

import ast
import logging
import operator
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, nullcontext
from typing import Any, Literal, NamedTuple

from babel import Locale, UnknownLocaleError
from z3 import (
    And,
    Bool,
    BoolRef,
    BoolVal,
    CheckSatResult,
    Implies,
    Not,
    Solver,
    sat,
    unknown,
    unsat,
)

from askalot_qml.core import display_text
from askalot_qml.core.asking_order import (
    GIVE_WAY_BLOCK,
    GIVE_WAY_CODE,
    GIVE_WAY_CYCLE,
    GIVE_WAY_CYCLIC,
    GIVE_WAY_INIT,
    GIVE_WAY_ON_CYCLE,
    GIVE_WAY_SHARED,
    GIVE_WAY_UNSTABLE,
    GIVE_WAY_WITH,
    OrderConflict,
    ProposedOrder,
    code_read_names,
    proposed_order,
)
from askalot_qml.core.controls import answer_codes, label_keys
from askalot_qml.core.qml_engine import QMLEngine
from askalot_qml.instrumentation import create_span
from askalot_qml.messages import Sentence
from askalot_qml.models.qml_state import Condition, QMLState, QuestionnaireItem
from askalot_qml.predicate_ast import (
    MAX_UNFOLDED_VALUES,
    certainly_binds,
    definitely_assigned,
    name_reads,
    none_test_of,
    none_test_operands,
    none_tested_outcomes,
    outcome_reads,
    outcome_ref_name,
    surely_bound,
    unbound_reads,
)
from askalot_qml.z3.item_classifier import ItemClassifier
from askalot_qml.z3.solver_budget import WITHHELD_ORDER_UNCHECKED, WITHHELD_READS_AHEAD, pushed
from askalot_qml.z3.static_builder import StaticBuilder


def _ordinals(positions: list[Any]) -> str:
    """``[1, 4]`` as ``"1 and 4"``, ``[1, 2, 5]`` as ``"1, 2 and 5"``."""
    words = [str(p) for p in positions]
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


#: The closed condition grammar (``askalot_qml/z3/grammar.py``) as a skipped
#: condition's suggestion states it to an author.
_VERIFIED_CONDITION_FORMS = (
    "The static validator verifies a condition built only from answer reads "
    "('q.outcome', a QuestionGroup or matrix cell by literal indices such as "
    "'m.outcome[0][1]', a Range answer's end '.low' / '.high'), variables, whole-number "
    "literals, comparisons ('==', '!=', '<', '<=', '>', '>=', chained too), 'in' / "
    "'not in' a literal list or tuple of whole numbers, 'and' / 'or' / 'not', a None "
    "test on an answer that comes before, and guards, every other read of that answer "
    "and every variable read ('X.outcome is not None and …', 'X.outcome is None or "
    "…'), '+', '-', '*', '//' and '%' by a positive whole-number literal, and '&' by "
    "a non-negative literal mask or between two Checkbox answers. A comparison "
    "of any kind, a None test and 'and' / 'or' / 'not' stand as a condition, never "
    "as a number (an operand of arithmetic or of another comparison), and 'in' and "
    "a None test stand alone, outside a chain. Count the ticks of a Checkbox with "
    "arithmetic: '(q.outcome & 1) + (q.outcome & 2) // 2 + (q.outcome & 4) // 4 <= 2'. "
    "A Textarea answer is verified only in a None "
    "test, a truth test or a comparison with a whole-number literal. "
    "'sum([...])', 'all([...])', 'any([...])' and 'len(set([...])) == N' over N values "
    "are verified over listed values, or over a list comprehension on 'range()' whose "
    f"bounds are known before the interview, up to {MAX_UNFOLDED_VALUES} values in one condition. Text "
    "comparisons, other calls, ternaries, other comprehensions, True / False, a None test on "
    "a variable and an item named without '.outcome' are not verified."
)
_REWRITE_SUGGESTION = _VERIFIED_CONDITION_FORMS + (
    " Rewrite the condition in those forms, or accept that the "
    "interview checks it and the static validator does not."
)


#: YAML spellings of literals that are NOT Python names, mapped to the fix
#: (#201). A QML `predicate:` is a YAML *string* holding a **Python** expression,
#: so `q_eligible.outcome == false` parses `false` as an identifier that resolves
#: to nothing, so the predicate raises at runtime — a precondition then skips
#: its item and a postcondition accepts the answer unchecked (#658) — and Z3 sees
#: a free symbol, so the branch proves nothing either. Either way the author's
#: branch never branches.
#:
#: These earn a targeted suggestion rather than the generic
#: "reference an item's outcome / add a codeBlock" advice, which is actively
#: unhelpful here: nobody meant to introduce a variable named `false`. A corpus
#: sweep found this shape fielded in two live campaigns, and the AI designer
#: reproduces the YAML spelling, so the generic message was being read past.
#: Same family as #186 (Switch on/off YAML-boolean coercion). The fix named is
#: the answer's code, not `True` / `False`: a boolean literal lies outside the
#: verified condition grammar (``askalot_qml/z3/grammar.py``), so it would run
#: but leave the condition unverified.
_YAML_LITERAL_SUGGESTIONS: dict[str, str] = {
    "true": (
        "QML predicates are Python expressions, not YAML, and an answer is a "
        "number: compare it with its code, '== 1' for on or yes. Lowercase "
        "'true' is an undefined name, so the condition cannot be evaluated and "
        "the branch does not branch; 'True' would run, but the static validator "
        "does not verify it."
    ),
    "false": (
        "QML predicates are Python expressions, not YAML, and an answer is a "
        "number: compare it with its code, '== 0' for off or no. Lowercase "
        "'false' is an undefined name, so the condition cannot be evaluated and "
        "the branch does not branch; 'False' would run, but the static validator "
        "does not verify it."
    ),
    "null": (
        "QML predicates are Python expressions, not YAML — did you mean 'None'? "
        "'null' is an undefined name, so the condition cannot be evaluated and "
        "the branch does not branch."
    ),
}


#: A Comment title that reads as a request for an answer. Two arms:
#:
#: * a ``?`` ANYWHERE in the title — language-neutral, so it holds for any
#:   instrument. Deliberately not anchored to the end: the case this lint was
#:   written for is "What is this person's name? (Last name, First name, MI)",
#:   where the question mark is followed by a format hint. A rhetorical question
#:   inside an instruction ("Not sure what counts as income? See the guide.")
#:   will therefore also warn — accepted, because the warning is advisory and
#:   the alternative misses the real shape;
#: * an **inscription verb** in request position (start of a sentence, or after
#:   "please" / "kérjük," / "kérem," / "por favor," / "veuillez" / "bitte").
#:   The distinction that matters is not
#:   imperative-vs-not: a Comment EXISTS to instruct, so "Please read the
#:   following carefully" is exactly right and "Please print your name" is
#:   exactly wrong. An instruction to read is what the kind is for; an
#:   instruction to write is what it cannot honour.
#:
#: The verbs cover every one of ``JUDGED_LANGUAGES``, each in the
#: register a questionnaire addresses its respondent in: English; Hungarian in
#: the formal Ön imperative ("írja be", "adja meg", "sorolja fel", "nevezze
#: meg", "töltse ki"); Spanish in the usted imperative ("escriba", "indique",
#: "anote", "especifique", "enumere", "introduzca", "rellene"); French in the
#: vous imperative and the infinitive "veuillez" takes ("écrivez"/"écrire",
#: "indiquez"/"indiquer", "précisez", "inscrivez", "énumérez", "saisissez"/
#: "saisir", "remplissez"/"remplir"); German in the Sie imperative, whose
#: separable particle ends the clause ("schreiben Sie", "geben Sie … an/ein",
#: "tragen Sie … ein", "füllen Sie … aus", "nennen Sie", "zählen Sie … auf" —
#: the gap stops at the sentence's end, and a clause carrying "kein"/"nicht"
#: is an instruction NOT to write, as "Geben Sie keine Daten an" is).
#: The reflexive "inscrivez-vous" and "tragen Sie sich ein" mean "sign up",
#: not "write in", and stay silent.
#: "Por favor, lea", "Veuillez lire" and "Bitte lesen Sie"
#: are instructions to read and stay silent. Every ``en`` instrument and its
#: twin in another judged language get the same verdict. A language added
#: to ``JUDGED_LANGUAGES`` adds its verbs here. On an instrument in any other
#: language (the caller passes ``language``) only the ``?`` arm runs, and
#: ``language_not_judged`` says the wording arm did not.
_COMMENT_ASKS_QUESTION_MARK = re.compile(r"\?")
_COMMENT_ASKS_INSCRIPTION = re.compile(
    r"(?:^|[.;:]\s+|\b(?:please|kér(?:jük|em)|por\s+favor|veuillez|bitte),?\s+)"
    r"(print|enter|write|specify|list|fill\s+in"
    r"|írja\s+(?:be|le|ide)|adja\s+meg|sorolja\s+fel|nevezze\s+meg|töltse\s+ki"
    r"|escriba|indique|anote|especifique|enumere|introduzca|rellene"
    r"|[ée]crivez|[ée]crire|indiquez|indiquer|pr[ée]cisez|pr[ée]ciser"
    r"|inscrivez(?!-vous)|inscrire|[ée]num[ée]rez|[ée]num[ée]rer"
    r"|saisissez|saisir|remplissez|remplir"
    r"|schreiben\s+Sie|nennen\s+Sie"
    r"|geben\s+Sie\b(?![^.;:?!]*\b(?:kein|nicht))[^.;:?!]*?\b(?:an|ein)(?=\s*(?:[.;:?!,]|$))"
    r"|tragen\s+Sie\b(?!\s+sich\b)(?![^.;:?!]*\b(?:kein|nicht))[^.;:?!]*?\bein(?=\s*(?:[.;:?!,]|$))"
    r"|füllen\s+Sie\b(?![^.;:?!]*\b(?:kein|nicht))[^.;:?!]*?\baus(?=\s*(?:[.;:?!,]|$))"
    r"|zählen\s+Sie\b[^.;:?!]*?\bauf(?=\s*(?:[.;:?!,]|$)))\b",
    re.IGNORECASE,
)


#: The languages the two word lists of this module hold words of
#: (``_COMMENT_ASKS_INSCRIPTION`` and ``_CHECKBOX_NONE_LABEL``). A code enters
#: together with its words, never alone: naming it here is the claim that a
#: clean verdict on an instrument in it means the lints read the text.
JUDGED_LANGUAGES = frozenset({"en", "es", "fr", "de", "hu"})


def _language_name(code: str) -> str:
    """The English name of a language the word lists do not hold (``it`` → ``Italian``).

    A code CLDR cannot name reads as itself, uppercased: visible, never a
    guessed name.
    """
    try:
        name = Locale.parse(code, sep="-").get_display_name("en")
    except (UnknownLocaleError, ValueError):
        name = None
    return name or code.upper()


#: Comparison operators that raise when an operand is None. Equality and
#: identity are deliberately absent: ``None == 1`` and ``None != 1`` evaluate
#: cleanly, which is why gating on an unasked item with ``!=`` is a sanctioned
#: idiom and ordering against one is a defect (#659).
_NONE_UNSAFE_COMPARE_OPS = (ast.Lt, ast.LtE, ast.Gt, ast.GtE)


def _syntax_error_detail(source: str, mode: str) -> str | None:
    """Python's own words for why *source* does not parse, with the line; None if it parses.

    For the ``unsafe_code`` lint, whose reader is the author: the sandbox's
    refusal names only the line (#2194), and "'(' was never closed" is what
    tells the author what to fix.
    """
    try:
        ast.parse(source, mode=mode)
    except SyntaxError as e:
        return f"{e.msg} (line {e.lineno})"
    return None


def _assignment_guard(tree: ast.Module, name: str) -> ast.expr | None:
    """The condition under which a codeBlock assigns *name*, or None for
    "assumed always".

    Modelled only where it is exact and cheap: every top-level statement that
    binds the name is an ``if`` that binds it on one branch and not at all on
    the other — the one-branch shape #1024 names. The guard is the disjunction
    of those branch conditions, so ``if a: r = 1`` followed by ``if not a:
    r = 0`` reads as always assigning. A test is used only when it reads
    nothing but item outcomes, because a variable in it would compile against
    a static SSA version the runtime state may not hold. Any other binding site
    (a loop, a nested or partial branch, a variable-reading test) makes the
    whole block count as always assigning: the lint then says less, never
    something false. So does a test that checks an outcome against ``None``.
    """
    if name in definitely_assigned(tree.body):
        return None
    guards: list[ast.expr] = []
    for st in tree.body:
        if name not in StaticBuilder._collect_leaking_bound_names(
            ast.Module(body=[st], type_ignores=[])
        ):
            continue
        if not isinstance(st, ast.If):
            return None
        in_body = name in definitely_assigned(st.body)
        in_else = name in definitely_assigned(st.orelse)
        other = st.orelse if in_body else st.body
        if in_body == in_else or name in StaticBuilder._collect_leaking_bound_names(
            ast.Module(body=other, type_ignores=[])
        ):
            return None
        if name_reads(st.test) - outcome_reads(st.test):
            return None
        # A None test lowers to a free ``answered`` Bool (#1250), and an answer
        # can arrive whatever the item's gate, so it would let the lint read the
        # assignment as skippable where the respondent's walk always makes it.
        if none_test_operands(st.test):
            return None
        guards.append(st.test if in_body else ast.UnaryOp(op=ast.Not(), operand=st.test))
    if not guards:
        return None
    return guards[0] if len(guards) == 1 else ast.BoolOp(op=ast.Or(), values=guards)


def _parsed_condition(condition: Mapping[str, Any]) -> ast.expr | None:
    """The predicate of *condition*, or None when it does not parse."""
    try:
        return ast.parse(condition.get("predicate") or "True", mode="eval").body
    except SyntaxError:
        return None


def _operands_before(condition: ast.expr, name: str, *, gate: bool) -> list[dict[str, Any]]:
    """What the operands of a top-level ``and`` / ``or`` say where the first
    one reading *name* is evaluated, each as a condition of its own: one before
    it in an ``and`` held, one in an ``or`` did not. Only a None test says so in
    an ``or``, or in a check (not *gate*): the runtime reads on past any other
    operand a blank answer left undecided."""
    before: list[dict[str, Any]] = []
    if isinstance(condition, ast.BoolOp):
        every = isinstance(condition.op, ast.And)
        for operand in condition.values:
            if name in _free_reads(operand):
                break
            if none_test_of(operand) is not None or (every and gate):
                said = operand if every else ast.UnaryOp(op=ast.Not(), operand=operand)
                before.append({"predicate": ast.unparse(said)})
    return before


def _free_reads(tree: ast.AST) -> set[str]:
    """Bare names *tree* reads that it does not bind itself (comprehension,
    lambda and walrus locals excluded, scope-flattened as the undefined-name
    lint does)."""
    return name_reads(tree) - StaticBuilder._collect_bound_names(tree)


def _none_unsafe_item_references(tree: ast.AST | None) -> set[str]:
    """Item ids whose ``.outcome`` this condition uses where None would raise.

    Ordering comparisons and binary arithmetic only, in the condition the
    interview evaluates (``StaticBuilder.condition_tree``). A chained comparison is
    walked operator by operator, so ``a == b < c`` reports ``b`` and ``c`` and
    not ``a`` — the equality half is safe on its own.

    An unparseable predicate yields nothing: the syntax error is another lint's
    finding, and guessing at a broken AST would produce noise on top of it.
    """
    if tree is None:
        return set()

    found: set[str] = set()
    for node in ast.walk(tree):
        operands: list[ast.expr] = []
        if isinstance(node, ast.Compare):
            chain = [node.left, *node.comparators]
            for index, op in enumerate(node.ops):
                if isinstance(op, _NONE_UNSAFE_COMPARE_OPS):
                    operands.extend(chain[index : index + 2])
        elif isinstance(node, ast.BinOp):
            operands = [node.left, node.right]
        for operand in operands:
            owner = outcome_ref_name(operand)
            if owner:
                found.add(owner)
    # An explicit None test anywhere in the predicate means the author already
    # knows the item may not have been asked — 'Y.outcome is None or …' (the
    # guard this lint suggests) and 'Y.outcome is not None and …' both land
    # here. Recognising it is what stops the lint firing on its own remedy; the
    # runtime honours the same guard (predicate_ast, #1023).
    return found - none_tested_outcomes(tree)


_ORDER_OPS = {
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}


def _outcome_owner(node: ast.AST) -> str | None:
    """The item id ``node`` reads the answer of: ``X.outcome``, a QuestionGroup
    slot ``X.outcome[i]`` or a MatrixQuestion cell ``X.outcome[i][j]``."""
    while isinstance(node, ast.Subscript):
        node = node.value
    return outcome_ref_name(node)


def _answer_read_name(node: ast.AST) -> str:
    """How a read of an answer (``X.outcome``, a slot or a cell of it) is named
    in a finding: with its literal whole-number indices, a negative one
    included (each answer read keeps a name of its own), and ``[…]`` for any
    other index, so no finding quotes text the author wrote."""
    indices: list[str] = []
    while isinstance(node, ast.Subscript):
        index = node.slice
        negative = isinstance(index, ast.UnaryOp) and isinstance(index.op, ast.USub)
        digits = index.operand if negative else index
        literal = isinstance(digits, ast.Constant) and type(digits.value) is int
        indices.append(f"[{'-' if negative else ''}{digits.value}]" if literal else "[…]")
        node = node.value
    return f"{outcome_ref_name(node)}.outcome" + "".join(reversed(indices))


def _int_literal(node: ast.AST) -> int | None:
    try:
        value = ast.literal_eval(node)
    except (ValueError, SyntaxError, TypeError):
        return None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _out_of_scale_excluded(leaf: ast.AST, out_of_scale: dict[str, tuple[int, ...]]) -> set[str]:
    """Answer reads whose every out-of-scale code ``leaf`` refuses, read as one conjunct of an ``and``.

    A read is named by its source text (``q.outcome``, ``g.outcome[1]``), so a
    bound on one slot or cell leaves another slot of the same item unbounded.

    ``q.outcome <= 5``, ``5 >= q.outcome``, ``q.outcome not in (8,)``,
    ``q.outcome in (4, 5)``, and a chain ``4 <= q.outcome <= 5`` all leave the
    out-of-scale codes out of the conjunction they stand in.
    """
    if not isinstance(leaf, ast.Compare):
        return set()
    excluded: set[str] = set()
    chain = [leaf.left, *leaf.comparators]
    for index, op in enumerate(leaf.ops):
        left, right = chain[index], chain[index + 1]
        for target, other, flipped in ((left, right, False), (right, left, True)):
            owner = _outcome_owner(target)
            if owner not in out_of_scale:
                continue
            codes = out_of_scale[owner]
            if type(op) in _ORDER_OPS:
                bound = _int_literal(other)
                compare = _ORDER_OPS[type(op)]
                if bound is not None and not any(
                    compare(bound, code) if flipped else compare(code, bound) for code in codes
                ):
                    excluded.add(_answer_read_name(target))
            elif isinstance(op, (ast.In, ast.NotIn)) and not flipped:
                try:
                    members = ast.literal_eval(other)
                except (ValueError, SyntaxError, TypeError):
                    continue
                if not isinstance(members, (tuple, list, set, frozenset)):
                    continue
                listed = [code in members for code in codes]
                if (isinstance(op, ast.In) and not any(listed)) or (
                    isinstance(op, ast.NotIn) and all(listed)
                ):
                    excluded.add(_answer_read_name(target))
    return excluded


_ORDER_SYMBOLS = {ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">="}
_FLIPPED_SYMBOLS = {"<": ">", "<=": ">=", ">": "<", ">=": "<="}


def _orderings_admitting_out_of_scale(
    tree: ast.AST | None, out_of_scale: dict[str, tuple[int, ...]]
) -> list[tuple[str, str, str]]:
    """``(item id, answer read, operator)`` for each answer read the condition ``tree`` orders in a way an out-of-scale code can satisfy.

    An ordered comparison (``<``, ``<=``, ``>``, ``>=``) of ``X.outcome`` (or
    ``X.outcome[i]``) is reported when some out-of-scale code of ``X``
    satisfies it (``q.outcome >= 4`` admits 8, ``q.outcome <= 2`` does not) or
    its other side is not a whole-number literal, unless a sibling conjunct of
    an enclosing ``and`` refuses every out-of-scale code (``q.outcome >= 4 and
    q.outcome <= 5``). A chained comparison is walked operator by operator, so
    ``4 <= q.outcome <= 5`` bounds itself. Inside a ``not`` every ordering
    counts, since negation turns a refusal into an admission. A read is the
    exact operand as written (``q.outcome``, a QuestionGroup slot
    ``g.outcome[1]``, a MatrixQuestion cell ``m.outcome[0][0]``): a bound
    holds for that slot or cell only, so each is listed once, with the
    operator as read with the answer on its left (``4 <= q.outcome`` is
    ``>=``). An unparseable predicate yields nothing: its syntax error is
    another lint's.
    """
    if tree is None:
        return []
    found: dict[str, tuple[str, str]] = {}

    def visit(node: ast.AST, excluded: frozenset[str], negated: bool) -> None:
        if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.And) and not negated:
            bounds = set(excluded)
            for value in node.values:
                bounds |= _out_of_scale_excluded(value, out_of_scale)
            for value in node.values:
                visit(value, frozenset(bounds), negated)
            return
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            visit(node.operand, frozenset(), True)
            return
        if isinstance(node, ast.Compare):
            reads = {
                _answer_read_name(n)
                for n in [node.left, *node.comparators]
                if _outcome_owner(n) in out_of_scale
            }
            if not negated and _out_of_scale_excluded(node, out_of_scale) >= reads:
                return
            chain = [node.left, *node.comparators]
            for index, op in enumerate(node.ops):
                if type(op) not in _ORDER_OPS:
                    continue
                left, right = chain[index], chain[index + 1]
                symbol = _ORDER_SYMBOLS[type(op)]
                # Past the early return, an ordering of such an item admits an
                # out-of-scale code: its bound is no literal, or some code
                # satisfies it.
                for target, as_read in ((left, symbol), (right, _FLIPPED_SYMBOLS[symbol])):
                    owner = _outcome_owner(target)
                    if owner not in out_of_scale:
                        continue
                    read = _answer_read_name(target)
                    if read not in excluded and read not in found:
                        found[read] = (owner, as_read)
        for child in ast.iter_child_nodes(node):
            visit(child, excluded if not isinstance(node, ast.Compare) else frozenset(), negated)

    visit(tree.body, frozenset(), False)
    return [(owner, read, op) for read, (owner, op) in found.items()]


#: A Checkbox label that denies every other option: "None of the above", "No
#: health insurance", "Neither"; in Hungarian "Egyik sem", "Semmi", "Nincs
#: biztosításom", "Semelyik"; in Spanish "Ninguno", "Ningún vehículo", "Nada";
#: in French "Aucun", "Aucune assurance", "Rien"; in German "Keine davon",
#: "Kein Fahrzeug", "Nichts". Anchored at the start so a label merely
#: CONTAINING "no" ("Know someone", "Not sure") does not match; ``\b`` keeps
#: "Not"/"Nothing but…" from matching the ``no`` arm.
#:
#: A "don't know" or "no answer" option does not deny the other options, and
#: no arm may match one in any judged language. Hungarian "nem" is left out
#: on purpose ("Nem tudom"); French "ne" likewise ("Ne sais pas"). The rest
#: share a stem with a denial and are excluded by lookahead: the ``no`` arm
#: refuses English "No idea", "No opinion", "No answer", "No response" and
#: Spanish "No sé", "No lo sé", "No (lo) sabe", "No aplica", "No procede", "No
#: contesta", "No responde", "No opina", "No recuerdo", "No estoy seguro/a",
#: "No tengo opinión"; the ``ningun`` arm refuses "Ninguna opinión"; the
#: ``nincs`` arm refuses "Nincs véleményem"; the ``aucun`` arm refuses "Aucune
#: idée", "Aucun avis", "Aucune opinion"; the ``kein`` arm refuses "Keine
#: Angabe", "Keine Ahnung", "Keine Antwort", "Keine Meinung".
#: Every ``en`` instrument and its twin in another judged language get the
#: same verdict; a language added to ``JUDGED_LANGUAGES`` adds its words here.
#: On an instrument in any other language the lint does not run
#: (``language_not_judged``).
_CHECKBOX_NONE_LABEL = re.compile(
    r"^\s*(?:"
    r"no(?!\s+(?:lo\s+)?(?:s[eé]|sabe)\b"
    r"|\s+(?:idea|opinion|answer|response|aplica|procede|contesta|responde|opina"
    r"|recuerdo|estoy\s+segur[oa]|tengo\s+opini[oó]n)\b)"
    r"|none|nothing|neither"
    r"|egyik(?:et)?\s+sem|semelyik(?:et)?|semmi(?:t|lyen)?|nincs(?:en)?(?!\s+vélemény)"
    r"|ning[uú]n(?:o|a)?(?!\s+opini[oó]n\b)|nada"
    r"|aucun(?:e)?(?!\s+(?:id[ée]e|avis|opinion)\b)|rien"
    r"|kein(?:e|er|es|en|em)?(?!\s+(?:angabe|ahnung|antwort|meinung)\b)|nichts"
    r")\b",
    re.IGNORECASE,
)

#: Spanish "No" before a word opens a sentence ("No lo necesito", "No tuve
#: tiempo"), where English "No" before a word denies ("No vehicle"). One label
#: cannot say which language it is in, so only a questionnaire known to be
#: Spanish reads it this way.
_SPANISH_NO_SENTENCE = re.compile(r"^\s*no\s+\w", re.IGNORECASE)


def _denies_every_other_option(label: str, language: str | None) -> bool:
    """Whether a Checkbox label reads as "none of the above" in *language*.

    ``None`` (a bare file) reads the union of every judged language's words.
    """
    if language == "es" and _SPANISH_NO_SENTENCE.search(label):
        return False
    return bool(_CHECKBOX_NONE_LABEL.search(label))


_CMP_OPS: dict[type[ast.cmpop], Any] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
}

#: The operators a QML author tests a Checkbox bit with: ``//`` and ``%``
#: (``(q.outcome // 256) % 2 == 0``), or ``&`` by a literal mask, which Z3
#: lowers too (#2037); ``|`` combines bits.
_BIN_OPS: dict[type[ast.operator], Any] = {
    ast.BitAnd: operator.and_,
    ast.BitOr: operator.or_,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}


class _NotLocal(Exception):
    """The predicate reads something other than its own item's outcome."""


#: Node types a local predicate may contain, besides the operators in
#: ``_CMP_OPS`` / ``_BIN_OPS``. Checked over the WHOLE tree before evaluating:
#: a foreign reference in a branch short-circuit never reaches
#: (``q.outcome == 1 or (False and other.outcome == 1)``) still makes the
#: predicate relational.
_LOCAL_NODE_TYPES = (
    ast.Expression,
    ast.Constant,
    ast.Attribute,
    ast.Name,
    ast.Load,
    ast.Tuple,
    ast.List,
    ast.Set,
    ast.BoolOp,
    ast.And,
    ast.Or,
    ast.UnaryOp,
    ast.Not,
    ast.USub,
    ast.BinOp,
    ast.Compare,
    *_CMP_OPS,
    *_BIN_OPS,
)


def _is_local(tree: ast.AST, item_id: str) -> bool:
    """True iff every name in ``tree`` is ``<item_id>.outcome`` and every node
    is one the interpreter evaluates."""
    for node in ast.walk(tree):
        if not isinstance(node, _LOCAL_NODE_TYPES):
            return False
        if isinstance(node, ast.Attribute) and outcome_ref_name(node) != item_id:
            return False
        if isinstance(node, ast.Name) and node.id != item_id:
            return False
    return True


def _eval_own_outcome(node: ast.AST, item_id: str, value: int) -> Any:
    """Evaluate a predicate that reads nothing but ``<item_id>.outcome``.

    A deliberately tiny interpreter rather than ``eval``: literals, the item's
    own outcome, comparisons, ``and``/``or``/``not``, unary minus, the
    ``_BIN_OPS`` bit arithmetic and literal collections for ``in``. Anything
    else — another item, a variable, a call — raises ``_NotLocal``, because the answer set of such a
    predicate cannot be read off the item's own domain.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, str)):
        return node.value
    if outcome_ref_name(node) == item_id:
        return value
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        elements = [_eval_own_outcome(e, item_id, value) for e in node.elts]
        # Keep the collection's own type: (1, 2) != [1, 2] in Python too.
        return {ast.Tuple: tuple, ast.List: list, ast.Set: set}[type(node)](elements)
    if isinstance(node, ast.BoolOp):
        # Python's and/or return an OPERAND, not a bool, and short-circuit:
        # ``(q.outcome == 1 or 2) == 2`` depends on which operand came back.
        result: Any = None
        for operand in node.values:
            result = _eval_own_outcome(operand, item_id, value)
            if bool(result) != isinstance(node.op, ast.And):
                return result
        return result
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.Not, ast.USub)):
        operand = _eval_own_outcome(node.operand, item_id, value)
        return (not operand) if isinstance(node.op, ast.Not) else -operand
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left = _eval_own_outcome(node.left, item_id, value)
        right = _eval_own_outcome(node.right, item_id, value)
        return _BIN_OPS[type(node.op)](left, right)
    if isinstance(node, ast.Compare) and all(type(op) in _CMP_OPS for op in node.ops):
        left = _eval_own_outcome(node.left, item_id, value)
        for op, comparator in zip(node.ops, node.comparators, strict=True):
            right = _eval_own_outcome(comparator, item_id, value)
            if not _CMP_OPS[type(op)](left, right):
                return False
            left = right
        return True
    raise _NotLocal


def _admitted_outcomes(tree: ast.AST | None, item_id: str, values: list[int]) -> set[int] | None:
    """The subset of ``values`` for which a LOCAL condition holds.

    ``None`` when the predicate is not local (reads another item, a variable,
    a call) or does not evaluate: the caller cannot reason about it, and an
    advisory lint must stay silent rather than guess. Any evaluation error is
    swallowed for the same reason: ``to_issues`` feeds the publish gate, which
    turns an exception into a blocking ``validation_error`` — an advisory lint
    must never be the thing that refuses a publish.
    """
    if tree is None:
        return None
    if not _is_local(tree, item_id):
        return None
    try:
        return {v for v in values if _eval_own_outcome(tree.body, item_id, v)}
    except Exception:
        return None


def _choice_domain(input_spec: dict[str, Any]) -> list[int]:
    """A single-choice control's outcome values; empty for any other control.

    The codes are ``controls.answer_codes``, as the Z3 domain reads them.
    """
    if input_spec.get("control") not in ("Radio", "Dropdown", "Switch"):
        return []
    return sorted(answer_codes(input_spec))


#: Why a codeBlock read stays early, as the ``code_reads_later`` message
#: says it (``asking_order._try_edges``).
_GIVE_WAY_TEXT = {
    GIVE_WAY_CYCLE: "asking it first would close a dependency cycle",
    GIVE_WAY_CODE: (
        "the order moves a codeBlock only when it is plain assignments of answers and constants, "
        "and this one or its source's is not"
    ),
    GIVE_WAY_SHARED: "asking it first would reorder codeBlocks that share a variable or an answer",
    GIVE_WAY_UNSTABLE: "no order that asks it first is still asked so once the file is rewritten in it",
    GIVE_WAY_INIT: "a codeBlock it would move sets a name codeInit may leave unset",
    GIVE_WAY_WITH: (
        "the same codeBlock reads something else that cannot be asked first, "
        "and a codeBlock is moved for all its reads or none"
    ),
    GIVE_WAY_ON_CYCLE: "both are on a dependency cycle, which decides their order; break the cycle first",
    GIVE_WAY_BLOCK: "asking it first would move an item out of its block",
    GIVE_WAY_CYCLIC: "the questionnaire has a dependency cycle, and no order is proposed until it is broken",
}

#: The most items of a proposed order a ``file_order_conflict`` suggestion
#: quotes; a longer stretch keeps its ends, and the validation answer's
#: ``proposed_order`` carries the whole order.
_PROPOSAL_EXCERPT = 12


def _quoted(items: tuple[str, ...] | list[str]) -> str:
    """``'a', 'b'``: item ids or names as a message lists them."""
    return ", ".join(f"'{item}'" for item in items)


def _proposal_excerpt(order: tuple[str, ...], place: Mapping[str, int], conflict: OrderConflict) -> str:
    """The stretch of the proposed ``order`` (each item's position in it in
    ``place``) from the reader's first supplier to the reader, with ``…``
    where the order goes on, and the middle left out of a stretch longer
    than ``_PROPOSAL_EXCERPT``."""
    spots = [place[item] for item in (*conflict.suppliers, conflict.reader)]
    start, end = min(spots), max(spots) + 1
    stretch = list(order[start:end])
    if len(stretch) > _PROPOSAL_EXCERPT:
        half = _PROPOSAL_EXCERPT // 2
        stretch = [*stretch[:half], "…", *stretch[-half:]]
    return ", ".join([*(["…"] if start > 0 else []), *stretch, *(["…"] if end < len(order) else [])])


#: What the checks look for, in the author's words: a check that fails names it
#: (``ValidationProcessor._guarded``).
_ITEM_VERDICTS = "items that can never be shown and answer checks that no answer can pass"
_GLOBAL_CONFLICT = "answer checks that no respondent can pass together"
_CYCLES = "items that depend on each other in a cycle"
_FILE_ORDER = "items asked before what their conditions read"
_DEAD_CODE = "items unreachable once earlier answers are given"
_HYGIENE = "unused variables and answer checks that repeat the input limits"
_REFERENCES = "conditions that read an answer that may be missing"
_UNSET_READS = "variables read before they are set"
_REQUIRED_ONLY = "answer checks that only make a question required"


#: On which of the walks that ask a question its check refuses a blank.
type BlankRefusal = Literal["never", "sometimes", "always"]


#: What is known of a variable read with no value certain: a walk leaves it
#: unset, or whether one does was not checked.
type _Unset = Literal["unset", "unchecked"]


class _ReadSite(NamedTuple):
    """Where a variable is read: ``kind`` (precondition, postcondition,
    codeBlock or iterateOver) of the ``scope`` (item, block or Roster) ``owner``,
    the conditions that held ``before`` the read, the item's postconditions
    ``checked`` before it, and the reading condition."""

    kind: str
    owner: str
    scope: str
    before: list[dict[str, Any]]
    checked: list[dict[str, Any]]
    condition: dict[str, Any] | None


#: What the runtime does with the NameError of an unset variable, by where it is
#: read (FlowProcessor._UNEVALUATABLE_CONDITION_POLICY, _execute_code_block and
#: _enter_roster_pass).
_UNSET_CONSEQUENCE = {
    "precondition": "the precondition raises NameError and the item is skipped (recorded degraded)",
    "postcondition": "the postcondition raises NameError and the answer is accepted "
    "unchecked (recorded critical, which excludes the survey from datasets)",
    "codeBlock": "the codeBlock stops at the read and leaves what follows it "
    "unassigned (recorded critical, which excludes the survey from datasets)",
    "iterateOver": "the iterateOver raises NameError and the Roster asks nobody (recorded informational)",
}


#: What a check that only warns asks about, as ``_unreached_issues`` counts it.
type _Unreached = Literal["read", "reference", "blank"]


class _Lint(NamedTuple):
    """One lint of ``to_issues``: a method that appends its findings to the
    list it is given, so what it proved before a failure is kept."""

    method: str
    looks_for: str
    #: Whether it can make an error, so that its failure must block publication.
    blocking: bool


class ValidationProcessor:
    """
    Validation mode processor for static questionnaire validation.

    Provides:
    - Z3-based item classification (availability and postcondition effects)
    - Detailed validation diagrams with semantic coloring
    - Comprehensive static validation reports
    """

    def __init__(self, questionnaire_state: QMLState, *, language: str | None = None):
        """
        Initialize validation processor with questionnaire state.

        Args:
            questionnaire_state: The questionnaire to validate
            language: The questionnaire's language (``questionnaires.language``)
                when the caller holds one, as a canonical BCP-47 code (``de``,
                ``pt-BR``): it is taken as given, since what may be a
                questionnaire's language, and how it is spelled, is the host's
                rule. A language outside ``JUDGED_LANGUAGES`` turns off the
                word-list lints, which cannot read it, and reports
                ``language_not_judged`` instead (#2200).
                ``None`` (a bare file no questionnaire states a language for)
                keeps the union of every judged language's words.
        """
        self.logger = logging.getLogger(__name__)
        self.state = questionnaire_state
        self.language = language

        # Use unified engine for common pipeline
        self.engine = QMLEngine(questionnaire_state)

        # Item classifications (lazy-loaded)
        self._classifications: dict[str, Any] | None = None

        # Postcondition analysis records (lazy-loaded). ``analyze_postconditions``
        # re-parses every postcondition AST; three consumers (_hygiene_issues,
        # generate_validation_report, get_statistics) need the same records, so
        # memoize once. A ValidationProcessor is per-validation over one fixed
        # ``engine.static_builder``, and the analysis mutates no state, so a plain
        # lazy memo is correct (mirrors ``self._classifications``).
        self._postcondition_records: list[dict[str, Any]] | None = None

        self._proposal: ProposedOrder | None = None
        #: What each check that raised was looking for -> whether a finding of
        #: it can block publication (``_guarded``, ``_failed_check_issues``).
        self._failed_checks: dict[str, bool] = {}
        #: Each ``(item, variable)`` a codeBlock finding of
        #: ``uninitialized_read`` names: the late-read lint leaves it that read.
        self._uninitialized_code_reads: set[tuple[str, str]] = set()
        #: Each ``(item, variable)`` a codeBlock reads where nothing before it
        #: sets the variable and the model cannot tell whether the read runs:
        #: the late-read lint says what happens there.
        self._reads_of_nothing: set[tuple[str, str]] = set()
        #: What ``_refuses_a_blank`` answered, per question asked: a block's
        #: postcondition asks it of the same item for each of its neighbours.
        self._blank_refusals: dict[tuple[str, bool, frozenset[int]], BlankRefusal | None] = {}

        #: What the checks that only warn did not get to before their
        #: allowance ended (``SolverBudget.warnings_ended``), by what was left out.
        self._unreached: dict[_Unreached, set[Any]] = {}

        # The guard tree (#1970), built at most once per build and only when
        # asked (``get_guard_tree``): its Z3 checks are bounded per check and per
        # build (``QMLGuardTree``), and nothing on the validation answer reads it.
        self._guard_tree: dict[str, Any] | None = None

        self.logger.info(
            f"ValidationProcessor initialized for {len(self.engine.get_items())} items"
        )

    @property
    def _words_judged(self) -> bool:
        """Whether the word-list lints can read this questionnaire's language."""
        return self.language is None or self.language in JUDGED_LANGUAGES

    def _has_word_judged_items(self) -> bool:
        """Whether a word-list lint would have read anything: a Comment, or a Checkbox Question.

        With neither, the skipped lints had nothing to judge, so no notice asks
        the author to read titles or options that do not exist.
        """
        return any(
            item.get("kind") == "Comment"
            or (item.get("kind") == "Question" and (item.get("input") or {}).get("control") == "Checkbox")
            for item in self.state.get_all_items()
        )

    def get_item_classifications(self) -> dict[str, Any]:
        """
        Get Z3-based item classifications (lazy-loaded).

        Returns:
            Dict mapping item_id to classification results
        """
        if self._classifications is not None:
            return self._classifications

        # A run that fails keeps what it proved before, and is made again when
        # asked again: kept, it would read as a finished one.
        found: dict[str, Any] = {}
        with self._guarded(_ITEM_VERDICTS, blocking=True):
            self.logger.info("Running Z3 validation...")
            item_count = len(self.engine.get_items())
            with create_span("qml.z3_validation", {"item_count": item_count}):
                classifier = ItemClassifier(self.engine.static_builder)
                classifier.classify_all_items(found)
            self._classifications = found
            self.logger.info("Z3 validation completed successfully")

        return found

    @contextmanager
    def _guarded(self, looked_for: str, *, blocking: bool) -> Iterator[None]:
        """Run a check so that its failure costs its own findings only, and is said.

        The one place a check's exception is caught. ``to_issues`` feeds the
        validation endpoint, which turns an exception into a 500, and the publish
        gate, which turns it into a refusal naming no cause; and a failure that
        is only logged lets a questionnaire through on a check nobody made.
        So the failure is recorded, and ``_failed_check_issues`` reports it:
        ``looked_for`` is what the check looks for, in the author's words, and
        ``blocking`` whether one of its findings blocks publication.
        """
        try:
            yield
        except Exception as e:
            self.logger.error(f"The check for {looked_for} failed: {e}", exc_info=True)
            self._failed_checks[looked_for] = blocking or self._failed_checks.get(looked_for, False)

    def _failed_check_issues(self) -> list[dict[str, Any]]:
        """One finding per check that raised (``_guarded``): the blocking
        ``validation_incomplete`` where an error may be missing, since soundness
        is then unknown, else a ``check_not_run`` warning."""
        issues: list[dict[str, Any]] = []
        for looked_for, blocking in self._failed_checks.items():
            if blocking:
                message = (
                    f"The logic check failed while it looked for {looked_for}, so such a fault may be "
                    f"missing here and the questionnaire's soundness is unknown."
                )
            else:
                message = (
                    f"The check for {looked_for} failed before it finished, so such a warning may be "
                    f"missing here. This does not block publication."
                )
            issues.append(
                {
                    "item_id": None,
                    "severity": "error" if blocking else "warning",
                    "type": "validation_incomplete" if blocking else "check_not_run",
                    "message": message,
                    "suggestion": "Check again; if this persists, report the questionnaire to support.",
                }
            )
        return issues

    def _unreached_issues(self) -> list[dict[str, Any]]:
        """One ``check_not_run`` WARNING with how much the checks that only warn
        did not get to. It never blocks: no error can be missing."""
        words: dict[_Unreached, tuple[str, str]] = {
            "read": ("read of a variable", "reads of a variable"),
            "reference": ("read of another item's answer", "reads of another item's answer"),
            "blank": ("test of a blank answer", "tests of a blank answer"),
        }
        left = [
            f"{len(self._unreached[what])} {one if len(self._unreached[what]) == 1 else many}"
            for what, (one, many) in words.items()
            if self._unreached.get(what)
        ]
        if not left:
            return []
        return [
            {
                "item_id": None,
                "severity": "warning",
                "type": "check_not_run",
                "message": (
                    f"The checks that only warn reached their limit before they got to {_ordinals(left)}, so a "
                    f"warning about those may be missing here. Every check that can block publication was made."
                ),
                "suggestion": (
                    "This does not block publication. A variable with a start value in codeInit needs no such "
                    "check, so adding start values leaves more of the limit for the rest."
                ),
            }
        ]

    def get_guard_tree(self) -> dict[str, Any]:
        """The questionnaire's guard tree, for the diagram's Tree view (``POST /guard-tree``).

        A fault while building it does not take the diagram down: it is logged
        and answered as ``{"error": ...}``, which QML Explorer shows as the reason
        its tree view is unavailable.
        """
        if self._guard_tree is not None:
            return self._guard_tree
        from askalot_qml.core.qml_guard_tree import QMLGuardTree

        try:
            with create_span("qml.guard_tree", {"item_count": len(self.engine.get_items())}):
                self._guard_tree = QMLGuardTree(
                    self.engine.static_builder,
                    self.state,
                    list(self.engine.topology.topological_order or []),
                ).build()
        except Exception as e:
            self.logger.error(f"Guard tree failed: {e}", exc_info=True)
            self._guard_tree = {"error": "The branch structure could not be computed."}
        return self._guard_tree

    def get_proposed_order(self) -> ProposedOrder:
        """The order an author can adopt (``asking_order.proposed_order``).

        It writes every item after what its conditions read, so adopting it
        clears every ``file_order_conflict``, and asks first, where it can,
        what a codeBlock reads (each late read is a ``code_reads_later``
        finding). ``advice`` is ``None`` when it is the file's own order or
        the file rewritten in it would still conflict.
        """
        if self._proposal is None:
            with self._guarded(_FILE_ORDER, blocking=True):
                self._proposal = proposed_order(self.engine.topology.asking)
                return self._proposal
            # Computing it failed: no proposal and no late read to report. It is
            # not kept, so the next ``to_issues`` reports a failure of its own.
            items = tuple(self.engine.topology.asking.census.items)
            return ProposedOrder(
                order=items, written=items, late_reads=(), skipped=frozenset(), give_way={}, clears=False
            )
        return self._proposal

    def _late_code_read_issues(self, issues: list[dict[str, Any]]) -> None:
        """One WARNING per codeBlock read written before its supplier.

        The block then reads an answer not given yet (``None``) or a variable's
        earlier value. When some condition reads a variable the block binds
        from that read, the condition sees the stale value too, which the
        message says. The asking order never moves an item for a codeBlock
        read (owner decision 2026-12-17, "warnings only"); the suggestion
        points at the proposed order where it asks every supplier first, else
        names why it cannot (``ProposedOrder.give_way``). A warning, never
        blocking: the order the author wrote is riskier, not wrong. A read ``uninitialized_read`` already reports on the same block
        (``_uninitialized_code_reads``) is left to it.
        """
        proposal = self.get_proposed_order()
        proposed_place = {item: index for index, item in enumerate(proposal.order)}
        for late in proposal.late_reads:
            if late.variable and (late.reader, late.name) in self._uninitialized_code_reads:
                continue
            suppliers = ", ".join(f"'{supplier}'" for supplier in late.suppliers)
            if late.variable:
                what = f"variable '{late.name}', which {suppliers} may set later in the file"
                consequence = "its earlier value"
            else:
                what = f"the answer of '{late.name}', which is written after '{late.reader}'"
                consequence = "no answer (None)"
            message = f"The codeBlock of item '{late.reader}' reads {what}, "
            if late.variable and (late.reader, late.name) in self._reads_of_nothing:
                message += (
                    f"and nothing sets it before: a read that is reached raises NameError, and unless the "
                    f"codeBlock catches that, {_UNSET_CONSEQUENCE['codeBlock']}."
                )
            else:
                message += f"so it reads {consequence} there."
            if late.conditions:
                readers = ", ".join(f"'{item}'" for item in late.conditions)
                message += (
                    f" The conditions of {readers} read what this codeBlock sets from it, "
                    f"so they see a value computed too early."
                )
            if all(proposed_place[supplier] < proposed_place[late.reader] for supplier in late.suppliers):
                suggestion = (
                    f"Move {suppliers} before '{late.reader}' in the file, as the proposed order does, "
                    f"or read it in the codeBlock of an item asked after it."
                )
            else:
                why = next(
                    (
                        proposal.give_way[(late.reader, supplier)]
                        for supplier in late.suppliers
                        if (late.reader, supplier) in proposal.give_way
                    ),
                    GIVE_WAY_UNSTABLE,
                )
                suggestion = (
                    f"{suppliers} cannot be asked before '{late.reader}' "
                    f"({_GIVE_WAY_TEXT[why]}): read it in the codeBlock of an item asked after it."
                )
            issues.append(
                {
                    "item_id": late.reader,
                    "severity": "warning",
                    "type": "code_reads_later",
                    "message": message,
                    "suggestion": suggestion,
                }
            )

    def _get_postcondition_records(self) -> list[dict[str, Any]]:
        """Return the builder's postcondition analysis records (lazy-loaded).

        See :meth:`StaticBuilder.analyze_postconditions` for the record shape.
        Memoized because three consumers read it per validation and each call
        re-parses every postcondition AST.
        """
        if self._postcondition_records is None:
            self._postcondition_records = self.engine.static_builder.analyze_postconditions()
        return self._postcondition_records

    def to_issues(self, *, deep: bool = False) -> list[dict[str, Any]]:
        """
        Translate Z3 item classifications into a graded list of validation issues.

        Maps each per-item classification (and block-level coverage gap) produced
        by :meth:`get_item_classifications` into a structured issue carrying a
        ``severity`` (``error`` / ``warning``), a stable machine ``type``, a
        human-readable ``message``, and a remediation ``suggestion``. This is the
        severity-and-message policy: which classifications are surfaced, whether
        each is an error or a warning, and the exact author-facing wording. It
        lives here, beside the classifier that produces its input, so every
        consumer (the MCP ``validate_qml_file`` tool, future UI surfaces) renders
        identical issues without re-implementing the mapping.

        **Validation hierarchy coverage.** Beyond the per-item classifications
        (Level 1) and the structural lints, this channel also surfaces the higher
        hierarchy levels via :meth:`_hierarchy_issues`, so the publish gate's
        "formally verified before fielding" promise is not limited to per-item
        properties: Level 2 global satisfiability (``global_unsat`` — a
        questionnaire that traps every respondent) and Level 3 dependency cycles
        (``dependency_cycle`` — ambiguous evaluation order) are ERRORS run
        unconditionally (Level 2 is one solver call; Level 3 is computed at engine
        init). Level 4 accumulated dead code (``accumulated_dead_code``, WARNING)
        is O(items²) solver work, so it runs only when ``deep`` is set — the
        publish gate passes ``deep=True``; the interactive ``validate_qml_file``
        tool keeps the default so the edit-validate loop stays fast.

        A single pass covers both per-item statuses (NEVER, INFEASIBLE, ...) and
        coverage gaps carried alongside them. Block-level gaps keyed by block_id
        rather than item_id would otherwise be invisible and produce
        ``is_valid=True`` for a block with a structural defect, leading the Designer
        agent to save an unvalidated questionnaire. The capped-Group independence
        check records a ``group_dependency`` gap per offending intra-Group
        dependency edge; the classifier surfaces it ONLY under a synthetic
        block-keyed entry (disjoint from item_order), so each edge yields exactly
        one issue. The U1 undefined-name lint records an ``undefined_name`` gap
        (severity ``error``) per phantom identifier — an identifier in a
        precondition, postcondition, or codeBlock resolving to no item id, produced
        variable, or safe builtin — keyed under the owning item (or block).

        Returns:
            List of issue dicts, each with keys ``item_id``, ``severity``,
            ``type``, ``message``, and ``suggestion``.
        """
        issues: list[dict[str, Any]] = []
        self._uninitialized_code_reads.clear()
        self._reads_of_nothing.clear()
        # What an earlier call left: a check that failed then is made again here.
        self._failed_checks.clear()
        self._blank_refusals.clear()
        self._unreached.clear()
        # The solver checks that can block come first, on the whole budget: the
        # item verdicts, which the lints read, and the levels above them. What
        # only warns follows on an allowance of its own (``_run_lint``).
        self.get_item_classifications()
        levels: list[dict[str, Any]] = []
        self._hierarchy_issues(levels, deep=deep)
        for lint in self._LINTS:
            self._run_lint(lint, issues)
        issues.extend(levels)
        # After every solver check, which has then run under the budget.
        self._run_lint(self._UNDECIDED_LINT, issues)
        issues.extend(self._failed_check_issues())
        issues.extend(self._unreached_issues())
        return issues

    #: The lints, in the order they run. A lint added here is guarded, and the
    #: test that makes each one raise covers it.
    _LINTS: tuple[_Lint, ...] = (
        _Lint("_classification_issues", _ITEM_VERDICTS, blocking=True),
        # Variable- and postcondition-level aggregates, from the builder's
        # read/write census and its postcondition analysis.
        _Lint("_hygiene_issues", _HYGIENE, blocking=False),
        _Lint("_frozen_variable_issues", "conditions on a value that never changes", blocking=True),
        # Sourced from the AUTHORED tree (item kinds, titles, block metadata)
        # rather than from the Z3 census the hygiene lints read.
        _Lint("_authoring_issues", "wording and answer rules that mislead a respondent", blocking=False),
        # Pairwise reachability questions, so neither per item nor whole
        # questionnaire: is what a condition reads there when it runs.
        _Lint("_condition_reference_issues", _REFERENCES, blocking=False),
        _Lint("_uninitialized_read_issues", _UNSET_READS, blocking=False),
        # After the uninitialized-read lint, whose finding on the same read wins.
        _Lint("_late_code_read_issues", "code that reads a value set later", blocking=False),
        _Lint("_unsafe_code_issues", "code that is not allowed", blocking=True),
        _Lint("_duplicate_id_issues", "ids used more than once", blocking=True),
    )
    #: Apart, because it reports on the solver checks every other one makes.
    _UNDECIDED_LINT = _Lint("_undecided_check_issues", "conditions it could not decide", blocking=True)

    def _run_lint(self, lint: _Lint, issues: list[dict[str, Any]]) -> None:
        builder = self.engine.static_builder
        allowance = nullcontext() if lint.blocking else builder.solver_budget.for_warnings(builder.ctx)
        with self._guarded(lint.looks_for, blocking=lint.blocking), allowance:
            getattr(self, lint.method)(issues)

    def _classification_issues(self, issues: list[dict[str, Any]]) -> None:
        """The findings of the per-item verdicts and of the coverage gaps
        recorded beside them (``get_item_classifications``)."""
        classifications = self.get_item_classifications()

        # Items whose postcondition merely restates the control's own min/max
        # (duplicate_input_bound, emitted as a WARNING by _hygiene_issues). Such a
        # postcondition is TAUTOLOGICAL by construction — the domain base already
        # implies it — so the classifier ALSO flags it tautological: one authoring
        # defect, two overlapping findings (#167). The more specific
        # duplicate_input_bound wins; the ``tautological_postcondition`` branch
        # below suppresses these to avoid the double-report.
        duplicate_bound_items: set[str] = set()
        with self._guarded(_HYGIENE, blocking=False):
            duplicate_bound_items = {
                r["item_id"] for r in self._get_postcondition_records() if r["duplicate_input_bound"]
            }

        # A block's condition is composed into every item of the block, so the
        # builder records its gap once per item, and the same predicate can
        # lower differently in each item's context (a self-reference). It is
        # reported once, against the block (#1817): one finding per block
        # condition, the stronger one when the items disagree (skipped beats
        # partly verified), added after the per-item findings.
        block_findings: dict[tuple[str, str, int], dict[str, Any]] = {}
        builder = self.engine.static_builder
        # Each item's gap names only the reads skippable in ITS context; the
        # block's one finding names (and guards) the union.
        block_reads = builder.block_condition_reads()

        def gap_owner(item_id: str, gap: dict[str, Any]) -> tuple[str, str, tuple[str, str, int] | None]:
            """``(owner, "Item" | "Block", the block condition's key or None)``."""
            idx = gap.get("condition_idx", 0)
            owner, scope = builder.condition_owner(item_id, gap.get("kind", ""), idx)
            return owner, scope.capitalize(), ((owner, gap["kind"], idx) if scope == "block" else None)

        def emit(issue: dict[str, Any], key: tuple[str, str, int] | None) -> None:
            if key is None:
                issues.append(issue)
            elif key not in block_findings or (
                block_findings[key]["type"] == "inexact_condition" and issue["type"] == "skipped_condition"
            ):
                block_findings[key] = issue

        for item_id, classification in classifications.items():
            pre_status = classification.get("precondition", {}).get("status", "UNKNOWN")
            post_invariant = classification.get("postcondition", {}).get("invariant", "UNKNOWN")
            post_vacuous = classification.get("postcondition", {}).get("vacuous", False)
            post_global = classification.get("postcondition", {}).get("global", {})

            # An item code answers before the walk reaches it, in every walk,
            # is never asked but has its answer: not unreachable (#2259).
            if pre_status == "NEVER" and classification.get("precondition", {}).get("code_answered"):
                issues.append(
                    {
                        "item_id": item_id,
                        "severity": "warning",
                        "type": "code_answered_item",
                        "message": (
                            f"Item '{item_id}' is answered by code before the walk reaches it, "
                            f"so it is never asked."
                        ),
                        "suggestion": (
                            f"If '{item_id}' should be asked, move the codeBlock that sets "
                            f"'{item_id}.outcome' after it, or keep it out of the questionnaire's "
                            f"questions if it only holds a computed value."
                        ),
                    }
                )
            # Unreachable items (NEVER reachable), unless whether code answers
            # them was left undecided (#2561: ``undecided_check`` reports it).
            elif pre_status == "NEVER" and not classification.get("precondition", {}).get(
                "code_answered_undecided"
            ):
                issues.append(
                    {
                        "item_id": item_id,
                        "severity": "error",
                        "type": "unreachable_item",
                        "message": f"Item '{item_id}' is unreachable (precondition is never satisfiable).",
                        "suggestion": (
                            f"Check the precondition of '{item_id}'. It may reference "
                            f"variables that can never have the required values, or it may "
                            f"depend on items that set contradictory conditions."
                        ),
                    }
                )

            # Infeasible postconditions
            if post_invariant == "INFEASIBLE":
                issues.append(
                    {
                        "item_id": item_id,
                        "severity": "error",
                        "type": "infeasible_postcondition",
                        "message": f"Item '{item_id}' has an infeasible postcondition (contradicts global constraints).",
                        "suggestion": (
                            f"The postcondition of '{item_id}' cannot be satisfied given "
                            f"the control's domain constraints (min/max, allowed values). "
                            f"Review the validation rule or control configuration."
                        ),
                    }
                )

            # Globally false postcondition
            if post_global.get("q_globally_false"):
                issues.append(
                    {
                        "item_id": item_id,
                        "severity": "error",
                        "type": "globally_false_postcondition",
                        "message": f"Item '{item_id}' has a postcondition that is always false.",
                        "suggestion": (
                            f"The postcondition of '{item_id}' can never be true for any "
                            f"valid response. Remove it or fix the validation logic."
                        ),
                    }
                )

            # Tautological postconditions (warning, not error). Suppressed for a
            # vacuous (NEVER-reachable) item: UNSAT(B ∧ P ∧ ¬Q) is *vacuously*
            # true whenever P is unsatisfiable, so the classifier's TAUTOLOGICAL
            # label there is an artifact of unreachability, not a redundant rule.
            # Reporting it would mislabel the finding and send the author to
            # "remove the redundant postcondition" instead of the real problem —
            # the item is unreachable, already surfaced as ``unreachable_item``
            # above. Checking vacuity first is the VACUOUS-before-TAUTOLOGICAL
            # order fix (#169). The separate ``vacuous_postcondition`` warning was
            # removed as pure noise: it fired iff ``pre_status == NEVER``, i.e.
            # exactly when ``unreachable_item`` already fires, so it doubled every
            # dead-item finding without adding an action.
            if (
                post_invariant == "TAUTOLOGICAL"
                and not post_vacuous
                and item_id not in duplicate_bound_items
            ):
                refuses = self._refuses_a_blank(item_id)
                required = self._required_by_block_check(item_id)
                names = _ordinals([f"'{other}'" for other in required]) if required else ""
                if refuses is None:
                    message = (
                        f"Item '{item_id}' has a postcondition that every given answer meets. The logic "
                        f"check could not tell whether it refuses a blank, which would make the "
                        f"question required."
                    )
                    suggestion = (
                        f"Keep the postcondition if '{item_id}' must be answered: without it a blank may "
                        f"pass. It checks nothing about the answer itself; if it was meant to, correct it."
                    )
                elif refuses == "sometimes":
                    message = (
                        f"Item '{item_id}' has a postcondition that every given answer meets: "
                        f"all it can do is refuse a blank, depending on other answers."
                    )
                    suggestion = (
                        f"Keep the postcondition if a blank must be refused for '{item_id}' there. It checks "
                        f"nothing about the answer itself; if it was meant to, correct it."
                    )
                elif refuses == "always":
                    message = (
                        f"Item '{item_id}' has a postcondition that every given answer meets: "
                        f"all it does is refuse a blank, which makes the question required."
                    )
                    suggestion = (
                        f"Keep the postcondition if '{item_id}' must be answered. It checks nothing "
                        f"about the answer itself; if it was meant to, correct it."
                    )
                elif required:
                    message = (
                        f"Item '{item_id}' has a postcondition that is always true for '{item_id}', but its "
                        f"block puts it on every item of the block, where it may refuse a blank for {names}."
                    )
                    suggestion = (
                        f"Do not remove the block's postcondition if a blank must be refused for {names}, "
                        f"or put it on the question it is about instead of the block."
                    )
                else:
                    message = f"Item '{item_id}' has a tautological postcondition (always true, redundant)."
                    suggestion = (
                        f"The postcondition of '{item_id}' is always satisfied. "
                        f"It can be safely removed unless it serves as documentation."
                    )
                if refuses != "never" and required:
                    suggestion += f" The block's postcondition may also refuse a blank for {names}."
                issues.append(
                    {
                        "item_id": item_id,
                        "severity": "warning",
                        "type": "tautological_postcondition",
                        "message": message,
                        "suggestion": suggestion,
                    }
                )

            # Structured coverage gaps recorded by the static builder. Both the
            # capped-Group independence violation (U8, block-keyed) and the U1
            # undefined-name lint (item- or block-keyed) travel through the same
            # ``coverage_gaps`` list; each is surfaced exactly once (the block-keyed
            # ones under a synthetic block entry disjoint from item_order), so we
            # append directly with no dedup.
            for gap in classification.get("coverage_gaps", []) or []:
                gap_kind = gap.get("kind")

                # Capped-Group independence violation (U8). A count-capped Group
                # whose inner item depends — directly or transitively /
                # variable-mediated — on a sibling inner item of the same Group is
                # rejected: the draw can leave the sibling undrawn, so the
                # dependant would evaluate against a None outcome at runtime.
                if gap_kind == "group_dependency":
                    block_id = gap["block_id"]
                    dependant = gap["item_id"]
                    depends_on = gap["depends_on"]
                    issues.append(
                        {
                            "item_id": block_id,
                            "severity": "error",
                            "type": "group_dependency",
                            "message": (
                                f"Capped Group '{block_id}': inner item '{dependant}' depends "
                                f"on sibling inner item '{depends_on}'. Inner items of a "
                                f"count-capped Group must be independent — the draw can leave "
                                f"'{depends_on}' undrawn, so '{dependant}' may evaluate against "
                                f"a None outcome."
                            ),
                            "suggestion": (
                                f"Move '{dependant}' or '{depends_on}' to a separate block, or "
                                f"remove the 'count' cap so the Group asks every inner item."
                            ),
                        }
                    )

                # Undefined-name lint (U1, ERROR). An identifier in a precondition,
                # postcondition, or codeBlock that resolves to no item id,
                # codeInit/codeBlock variable, or safe builtin. The predicate eval
                # namespace is closed, so at runtime the predicate raises: a
                # precondition skips its item, a postcondition accepts the answer
                # unchecked (#658), and Z3 sees a free symbol — either way the gate
                # enforces nothing it declared. ``item_id`` here is the classification key: the
                # owning item, or the block for a block-level condition.
                elif gap_kind == "undefined_name":
                    identifier = gap["identifier"]
                    condition_kind = gap["condition_kind"]
                    suggested = gap.get("suggested_outcome")
                    issues.append(
                        {
                            "item_id": item_id,
                            "severity": "error",
                            "type": "undefined_name",
                            "message": (
                                f"Item '{item_id}' references undefined name "
                                f"'{identifier}' in its {condition_kind}. It resolves to no "
                                f"item id, produced variable, or safe builtin, so the "
                                f"predicate cannot be evaluated at runtime and the "
                                f"logic enforces nothing."
                            ),
                            "suggestion": (
                                f"Reference '{suggested}' instead."
                                if suggested
                                else _YAML_LITERAL_SUGGESTIONS.get(identifier)
                                or (
                                    # Ordered so the FIRST option is the one the other
                                    # lints endorse — the old wording led with "produce it
                                    # in codeInit/codeBlock", which is exactly the
                                    # frozen-variable (codeInit) and pass-through-alias
                                    # (codeBlock) anti-patterns those lints then flag (#167).
                                    f"Reference an existing item's outcome directly "
                                    f"(e.g. 'q_{identifier}.outcome') if one measures "
                                    f"'{identifier}'; if the value comes from outside the "
                                    f"interview (prefill, sample file, roster, proxy flag), "
                                    f"add an explicit admin/preamble question and gate on ITS "
                                    f"outcome; only introduce a variable when '{identifier}' "
                                    f"is genuinely derived (accumulate / classify / "
                                    f"consolidate) and add a codeBlock that actually produces "
                                    f"it before it is read."
                                )
                            ),
                        }
                    )

                # Textarea-in-predicate lint (WARNING). A predicate/codeBlock
                # references a Textarea item's ``.outcome`` — a free-text answer
                # with no Z3 model. A comparison of it with whole numbers is
                # decided (no text equals a number, the builder's ``_text_leaf``,
                # #2241) and any other read leaves the condition unverified, so
                # this warning says the logic is outside the verified envelope.
                # A comparison of the text with text is outside the verified
                # grammar and reported as a skipped condition instead, never
                # also here. It is a WARNING, not an error, so stored files
                # that already do this still save. ``item_id`` is
                # the referencing location's classification key; ``gap["item"]``
                # is the Textarea item.
                elif gap_kind == "textarea_in_predicate":
                    textarea_item = gap["item"]
                    condition_kind = gap["condition_kind"]
                    issues.append(
                        {
                            "item_id": item_id,
                            "severity": "warning",
                            "type": "textarea_in_predicate",
                            "message": (
                                f"Item '{item_id}' references Textarea outcome "
                                f"'{textarea_item}.outcome' in its {condition_kind}. A "
                                f"free-text outcome has no Z3 model: a comparison of the "
                                f"text with a number is decided statically (no text equals "
                                f"a number), and everything else about what the text says "
                                f"is left undecided, outside the verified envelope."
                            ),
                            "suggestion": (
                                "free-text outcomes are outside the verified envelope — "
                                "gate logic on a coded control (Radio/Switch/Dropdown) "
                                "instead"
                            ),
                        }
                    )

                # Skipped-condition coverage gap (#165, WARNING). A precondition
                # or postcondition the static translator could not fully lower to
                # Z3 — an unsupported Call / ListComp / GeneratorExp, or a
                # Subscript over an outcome the model does not represent per-cell.
                # The gap was RECORDED in ``coverage_gaps`` but, before
                # #165, no ``to_issues`` branch surfaced it, so the author saw a
                # clean file while the item's classification silently fell back to
                # a trivial default (a skipped precondition → ALWAYS, a skipped
                # postcondition → TAUTOLOGICAL) and only the runtime enforced the
                # rule. WARNING, not error: the runtime still applies the predicate
                # and some forms are legitimately runtime-only — but the author
                # must know the static guarantee does not cover it.
                #
                # A gap carrying ``range_items`` was caused by a Range read the
                # model does not represent (#1474, #1755): a Range answer has two
                # named ends, so the message names that cause and the two forms
                # that are proven. A gap carrying ``group_items`` read a
                # QuestionGroup in a form the model does not hold (#184): the
                # whole list, a set of answers, a group in a Roster or capped
                # Group, more than one index; or a codeBlock wrote one. A gap
                # carrying ``matrix_items`` read a MatrixQuestion's whole answer
                # or a whole row (#1781): the model holds one variable per cell.
                # A gap carrying ``outside_grammar`` is a condition outside the
                # verified grammar, left out whole and named by its construct.
                # A ``codeBlock`` gap is a Range outcome WRITE the model cannot
                # hold (anything but a ``[a, b]`` literal on a Range Question):
                # the runtime writes the pair, but conditions read later are
                # proven without it.
                # A condition reading a variable or an answer that code leaves
                # in a form the model does not verify as a whole number
                # (``unverified_reads``, #2492: a loop, an unpacking,
                # ``bool()``, ``len()``, a comprehension it cannot unroll, text,
                # ``None``): the condition is left out of every formula whole,
                # so nothing is claimed through it. Its own type, with a
                # message naming what was read and the construct. Reported
                # whatever the item's other conditions prove: a NEVER or an
                # INFEASIBLE found without this condition says nothing of it.
                elif gap.get("unverified_reads"):
                    owner, scope, block_key = gap_owner(item_id, gap)
                    # A block condition names the union of its members' reads,
                    # so one member's gap cannot hide another's.
                    reads = block_reads[block_key] if block_key else gap
                    named = self._computed_values(reads["unverified_reads"])
                    emit(
                        {
                            "item_id": owner,
                            "severity": "warning",
                            "type": "inexact_condition",
                            "message": (
                                f"{scope} '{owner}' has a {gap_kind} that reads {named}, a form the "
                                f"static validator does not verify, so it leaves the {gap_kind} out "
                                f"of its checks: a {gap_kind} no answer can satisfy through it is not "
                                f"found. The interview still checks it."
                            ),
                            "suggestion": (
                                "Compute the value in a verified form: plain assignments and "
                                "arithmetic, if / elif / else, a ternary, abs(), int(<comparison>) "
                                "(for bool(x), int(x != 0)), sum([...]) over listed values, or a "
                                "comprehension over range() with literal bounds; or state the "
                                "check on the answers the value comes from."
                            ),
                        },
                        block_key,
                    )

                elif gap_kind in ("precondition", "postcondition", "codeBlock"):
                    owner, scope, block_key = gap_owner(item_id, gap)
                    range_items = gap.get("range_items") or []
                    group_items = gap.get("group_items") or []
                    matrix_items = gap.get("matrix_items") or []
                    construct = gap.get("outside_grammar")
                    if construct:
                        cause = (
                            f"it uses {construct}, which is outside the forms the static "
                            f"validator verifies"
                        )
                        suggestion = _REWRITE_SUGGESTION
                    elif group_items and not range_items:
                        named = ", ".join(f"'{g}'" for g in group_items)
                        verb = "writes" if gap_kind == "codeBlock" else "reads"
                        cause = (
                            f"it {verb} the QuestionGroup {named} in a form the static "
                            f"model does not represent"
                        )
                        suggestion = (
                            "A QuestionGroup answer is proven when a precondition or "
                            "postcondition reads one answer, 'qg.outcome[i]' (or "
                            "'qg.outcome[i].low' / '.high' on a Range group) with a literal "
                            "index, or tests the group with "
                            "'qg.outcome is not None'. The whole list read as a value, a "
                            "set of answers, a group inside a Roster or capped Group, and "
                            "a codeBlock write to a group are runtime-only and unverified."
                        )
                    elif range_items:
                        named = ", ".join(f"'{r}'" for r in range_items)
                        verb = "writes" if gap_kind == "codeBlock" else "reads"
                        cause = (
                            f"it {verb} the Range answer of {named} in a form the static "
                            f"model does not represent"
                        )
                        suggestion = (
                            "A Range answer has two named ends: read them as "
                            "'q.outcome.low' / 'q.outcome.high' on a Range Question, or "
                            "'m.outcome[j][k].low' / '.high' with literal indices on a "
                            "Range matrix cell — those are proven, as is a codeBlock "
                            "write of a literal pair 'q.outcome = [a, b]'. A positional "
                            "read such as 'q.outcome[0]' fails at runtime. A whole Range "
                            "answer compared as a number, a fold over Range cells, any "
                            "positional Range QuestionGroup read and any other Range "
                            "codeBlock write are runtime-only and unverified. A Range "
                            "QuestionGroup answer reads as 'qg.outcome[i].low' / '.high'."
                        )
                    elif matrix_items:
                        named = ", ".join(f"'{m}'" for m in matrix_items)
                        cause = (
                            f"it reads the MatrixQuestion {named} as a whole or by row, "
                            f"a form the static model does not represent"
                        )
                        suggestion = (
                            "A matrix answer is proven cell by cell: read "
                            "'m.outcome[j][k]' with literal indices, and compare cells "
                            "with each other ('m.outcome[0][1] != m.outcome[1][0]') or "
                            "with whole numbers. The whole answer or a "
                            "whole row read as a value is runtime-only and unverified."
                        )
                    else:
                        nodes = (
                            ", ".join(gap.get("unsupported_nodes", []) or [])
                            or "an unsupported construct"
                        )
                        cause = f"the static validator could not lower it to Z3 ({nodes})"
                        suggestion = _REWRITE_SUGGESTION
                    covers = f"'{owner}'" if scope == "Item" else f"every item of block '{owner}'"
                    emit(
                        {
                            "item_id": owner,
                            "severity": "warning",
                            "type": "skipped_condition",
                            "message": (
                                f"{scope} '{owner}' has a {gap_kind} that was skipped "
                                f"because {cause}: its {gap_kind} classification "
                                f"fell back to a trivial default and only the runtime "
                                f"enforces the rule — it sits outside the verified "
                                f"envelope, so reachability/invariant results for "
                                f"{covers} may be wrong."
                            ),
                            "suggestion": suggestion,
                        },
                        block_key,
                    )

        issues.extend(block_findings.values())
        issues.extend(self._unmodelled_mask_issue(block, *why) for block, why in builder.unmodelled_masks.items())
        # One warning per item says its conditions were left out, whatever the cause.
        named = {i["item_id"] for i in issues if i["type"] in ("inexact_condition", "skipped_condition")}
        issues.extend(self._unassumed_check_issue(i) for i in builder.unassumed_checks() if i not in named)

    def _required_by_block_check(self, item_id: str) -> list[str]:
        """The other items of ``item_id``'s block that a postcondition of the
        block reads and may refuse a blank of (#3195).

        A block's postcondition is each member's own, so one that only makes
        ``a`` required is always true for its neighbour ``b``: advice to remove
        it, given for ``b``, would make ``a`` optional.
        """
        builder = self.engine.static_builder
        read = {
            node.id
            for idx, condition in enumerate(builder.item_details[item_id]["postconditions"])
            if builder.condition_owner(item_id, "postcondition", idx)[1] == "block"
            and (tree := builder.condition_tree(condition.get("predicate", ""))) is not None
            for node in ast.walk(tree)
            if isinstance(node, ast.Name)
        }
        if not read:
            return []
        block_id = (self.state.get_item(item_id) or {}).get("blockId")
        return [
            other["id"]
            for other in self.state.get_items_by_block(block_id)
            if other["id"] in read - {item_id} and self._refuses_a_blank(other["id"], block_only=True) != "never"
        ]

    def _refuses_a_blank(
        self, item_id: str, *, block_only: bool = False, removed: frozenset[int] = frozenset()
    ) -> BlankRefusal | None:
        """Whether ``item_id``'s own postconditions (``block_only``: those its
        block puts on it; ``removed``: those at these indices, where the others
        accept a blank) refuse a blank on the walks that ask it (#3195):
        ``always`` makes the question required, ``sometimes`` only where other
        answers have it so. None when the solver left it open or the check
        failed: nothing is claimed then.

        The verdict TAUTOLOGICAL speaks of the answers given, so a check with it
        can still refuse a blank: ``n.outcome + 1 > 0`` raises on the item's own
        missing answer, which the runtime refuses (#3005). Only a proof that
        every blank passes answers ``never``: an undecided or failed check must not lead
        to the advice to remove it.
        """
        key = (item_id, block_only, removed)
        if key not in self._blank_refusals:
            self._blank_refusals[key] = self._ask_blank_refusal(item_id, block_only=block_only, removed=removed)
        return self._blank_refusals[key]

    def _ask_blank_refusal(
        self, item_id: str, *, block_only: bool, removed: frozenset[int]
    ) -> BlankRefusal | None:
        """The solver's answer to ``_refuses_a_blank``."""
        answer: BlankRefusal | None = None
        builder = self.engine.static_builder
        budget = builder.solver_budget
        with self._guarded(_REQUIRED_ONLY, blocking=False), budget.for_warnings(builder.ctx):
            blank = builder.blank_answer(item_id, block_only=block_only, removed=removed)
            if blank is None:
                return None
            solver = Solver(ctx=builder.ctx)
            solver.add(builder.get_full_base())
            solver.add(
                builder.compile_conditions(
                    item_id, builder.item_details[item_id]["preconditions"], kind="precondition"
                )
            )

            def possible(outcome: BoolRef) -> CheckSatResult:
                with pushed(solver):
                    solver.add(outcome)
                    return budget.check(solver, item_id=item_id, what="blank_answer")

            refused, accepted = blank
            found = possible(refused)
            if found == unsat:
                answer = "never"
            elif found == sat:
                # Holds whatever becomes of the second check.
                answer = "sometimes"
                if possible(accepted) == unsat:
                    answer = "always"
            if budget.warnings_ended and answer in (None, "sometimes"):
                self._unreached.setdefault("blank", set()).add((item_id, block_only, removed))
        return answer

    def _duplicate_id_issues(self, issues: list[dict[str, Any]]) -> None:
        """A block id, or an item id anywhere in the document (across blocks or
        within one), used more than once (#2448, ERROR): one issue per id,
        naming every position in file order.

        Every condition, outcome read, codeBlock write and dataset column is
        keyed by id, and every index over the document (``QMLState``'s item
        and block indexes, the Z3 model) keeps one of the holders, so which
        one a reference means is undefined. A validator error, not a load
        refusal: the publish gate refuses it, while a stored questionnaire
        that already carries one keeps loading, so a survey in the field
        never stops.

        A QuestionGroup's ``questions`` and a MatrixQuestion's ``rows`` and
        ``columns`` are plain text addressed by position (``qg.outcome[i]``,
        ``m.outcome[r][c]``), not ids, so there is no sub-item id to check.
        """
        block_positions: dict[str, list[int]] = {}
        for position, block in enumerate(self.state.get_blocks(), start=1):
            block_positions.setdefault(str(block.get("id")), []).append(position)
        for block_id, positions in block_positions.items():
            if len(positions) < 2:
                continue
            issues.append(
                {
                    "item_id": block_id,
                    "severity": "error",
                    "type": "duplicate_id",
                    "message": (
                        f"Block id '{block_id}' is used by blocks {_ordinals(positions)} "
                        f"(counted in file order). Conditions and items are keyed by "
                        f"id, so which block a reference means is undefined."
                    ),
                    "suggestion": "Give each block an id of its own.",
                }
            )
        item_positions: dict[str, list[tuple[int, str]]] = {}
        for position, item in enumerate(self.state.get_items(), start=1):
            item_positions.setdefault(str(item.get("id")), []).append((position, str(item.get("blockId"))))
        for item_id, held in item_positions.items():
            if len(held) < 2:
                continue
            holders = list(dict.fromkeys(block_id for _, block_id in held))
            blocks = f"block{'s' if len(holders) > 1 else ''} " + _ordinals([f"'{b}'" for b in holders])
            issues.append(
                {
                    "item_id": item_id,
                    "severity": "error",
                    "type": "duplicate_id",
                    "message": (
                        f"Item id '{item_id}' is used by items {_ordinals([p for p, _ in held])} "
                        f"(counted across the questionnaire in file order), in {blocks}. Conditions, outcomes "
                        f"and dataset columns are keyed by id, so which item a reference "
                        f"reads, and which answer is kept, is undefined."
                    ),
                    "suggestion": "Give each item an id of its own, and update the conditions and code that read it.",
                }
            )

    def _computed_values(self, names: list[str]) -> str:
        """Each unverified value of ``names`` with what computed it, for an
        ``inexact_condition`` message."""
        constructs = self.engine.static_builder.unverified_constructs
        return ", ".join(f"'{name}' (computed with {' and '.join(constructs(name))})" for name in names)

    def _unmodelled_mask_issue(self, block_id: str, issue_type: str, named: list[str]) -> dict[str, Any]:
        """The WARNING for a Roster whose ``iterateOver`` the model does not hold
        (#2942): ``inexact_condition`` where it reads a value code computes in an
        unverified form, else ``skipped_condition``, as for a condition
        (``StaticBuilder.unmodelled_masks``)."""
        if issue_type == "inexact_condition":
            cause = f"it reads {self._computed_values(named)}, a form the static validator does not verify"
        else:
            cause = f"it uses {', '.join(named)}, which the static validator does not verify"
        return {
            "item_id": block_id,
            "severity": "warning",
            "type": issue_type,
            "message": (
                f"Roster '{block_id}' has an iterateOver that was left out of the checks because {cause}. "
                f"When the Roster asks nobody is not known, so none of its items is claimed to be always "
                f"asked, and a conflict between their postconditions and the rest of the questionnaire "
                f"is not found. The interview still evaluates it."
            ),
            "suggestion": (
                "Drive the Roster with a Checkbox answer ('iterateOver: q.outcome'), or with a variable a "
                "codeBlock sets by plain assignments and arithmetic. For a count with at most 16 possible "
                "answers, use '2 ** q.outcome - 1', or write the mask of each count out: "
                "'mask = 1 if q.outcome == 1 else 3 if q.outcome == 2 else 0'."
            ),
        }

    def _unassumed_check_issue(self, item_id: str) -> dict[str, Any]:
        """The WARNING for a Roster item or capped-Group member whose check the
        Global and Path-based formulas leave out because code writes its answer
        (``StaticBuilder.unassumed_checks``, #2792)."""
        return {
            "item_id": item_id,
            "severity": "warning",
            "type": "inexact_condition",
            "message": (
                f"Item '{item_id}' has a postcondition on an answer that code writes ('{item_id}.outcome'), a "
                f"form the static validator does not verify inside a Roster or a capped Group, so it leaves "
                f"the postcondition out of its checks of the whole questionnaire: a conflict between it and "
                f"the rest of the questionnaire is not found. The interview still checks it."
            ),
            "suggestion": (
                f"Store the value in a variable instead of '{item_id}.outcome', and read that variable where "
                f"the value is needed."
            ),
        }

    #: What each budgeted check decides, as named in an ``undecided_check``
    #: message (``SolverBudget.check``'s ``what``).
    _UNDECIDED_CHECK_WORDS: dict[str, str] = {
        "reachability": "whether its precondition can hold",
        "postcondition": "whether its postcondition can pass",
        "code_answered": "whether code answers it before it is asked",
        "dead_code": "whether earlier answers make it unreachable",
        "presented": "whether its Roster or its Group always asks it",
        "reference_safety": "whether the answers its precondition reads are given",
        "uninitialized_read": "whether a variable it reads is always set first",
        "blank_answer": "whether its postcondition refuses a blank",
    }

    def _undecided_check_issues(self, issues: list[dict[str, Any]]) -> None:
        """One ``undecided_check`` WARNING per item a bounded check left open (#2561).

        A check neither step of ``z3/solver_budget.py`` decided claims nothing: the item keeps the
        CONDITIONAL / CONSTRAINING reading and no finding is made from it. This
        warning is how that becomes visible (owner decision D163, 2026-11-27):
        it never blocks publication. Undecided whole-questionnaire checks are
        reported by Level 2 as ``global_unknown`` and are not repeated here.

        The one exception is an analysis that ended before every check was made
        (``SolverBudget.cut_short``): a check that was never tried may hide a
        real error. That is one
        ``validation_incomplete`` ERROR, which blocks publication (owner,
        2026-11-27). Where a clock had a part in it (``load_dependent``, #2762)
        the finding says that checking again may help; the editor's capped
        route refuses an answer its cap cut short outright
        (``503 validation_over_time``).
        """
        budget = self.engine.static_builder.solver_budget
        if budget.withheld_reason == WITHHELD_READS_AHEAD:
            # A condition is asked before an item it waits for, so the walk
            # reads that answer as not given yet while the model reads it as
            # given: nothing is claimed. The ``file_order_conflict`` error
            # already blocks publication and says how to fix the order, so
            # this is a warning, one for the questionnaire.
            issues.extend([
                {
                    "item_id": None,
                    "severity": "warning",
                    "type": "undecided_check",
                    "message": (
                        "An item is asked before what its conditions read, so the logic "
                        "check claims nothing about any item: every item is treated as "
                        "possibly shown and every check as possibly failing."
                    ),
                    "suggestion": (
                        "Reorder the items as the file_order_conflict errors say, then "
                        "check again."
                    ),
                }
            ])
            return
        if budget.withheld_reason == WITHHELD_ORDER_UNCHECKED:
            # No verdict was made, and the order check may well succeed when it
            # runs again for its own findings, so nothing else would block.
            self._failed_checks[_FILE_ORDER] = True
            return
        if budget.withheld:
            # Every check was withheld because the model was lowered out of
            # its walk's order (#2829), which the builder's invariant guard
            # reports: one ``undecided_check`` for the questionnaire, not one
            # per item, because the cause is the model, not an item.
            # No check was made, so, as when the analysis's work runs out, a
            # real error may be missing: ``validation_incomplete`` blocks
            # publication (owner, 2026-12-16).
            issues.extend([
                {
                    "item_id": None,
                    "severity": "error",
                    "type": "validation_incomplete",
                    "message": (
                        "The logic check could not follow the order an interview asks the "
                        "items in, so no item was checked and the questionnaire's soundness "
                        "is unknown."
                    ),
                    "suggestion": "Resolve what the undecided_check warning names, then check again.",
                },
                {
                    "item_id": None,
                    "severity": "warning",
                    "type": "undecided_check",
                    "message": (
                        "The logic check modelled the codeBlocks and the conditions that "
                        "read their variables in another order than an interview asks them, "
                        "which is a fault of the checker, not of the questionnaire. Nothing "
                        "is claimed about any item: every item is treated as possibly shown "
                        "and every check as possibly failing."
                    ),
                    "suggestion": (
                        "Report this questionnaire to support: editing it cannot settle the "
                        "check, which needs a fix in the validator."
                    ),
                }
            ])
            return
        if budget.cut_short:
            # Some checks were never tried (owner, 2026-11-27), so an undecided
            # finding no longer marks a hard condition but an unfinished
            # analysis, and errors may be missing. That blocks.
            issues.append(
                {
                    "item_id": None,
                    "severity": "error",
                    "type": "validation_incomplete",
                    "message": (
                        "The logic check reached its limit before it finished, so some items "
                        "were not checked and the questionnaire's soundness is unknown."
                        + (
                            " How far it gets can depend on how busy the server is, so checking "
                            "again may help."
                            if budget.load_dependent
                            else ""
                        )
                    ),
                    "suggestion": (
                        "Simplify the conditions the undecided_check warnings name (products "
                        "or powers of two answers are the usual cause), then check again."
                    ),
                }
            )
        for item_id, checks in budget.undecided.items():
            if item_id is None:
                continue
            words = "; ".join(self._UNDECIDED_CHECK_WORDS.get(check, check) for check in checks)
            issues.append(
                {
                    "item_id": item_id,
                    "severity": "warning",
                    "type": "undecided_check",
                    "message": (
                        f"The logic check could not decide (the solver gave up, or needed "
                        f"more time than one check gets, which can depend on how busy the server is) {words} "
                        f"for '{item_id}', so nothing is claimed about it: it is treated as "
                        "possibly shown and its checks as possibly failing."
                    ),
                    "suggestion": (
                        "Simplify the conditions that involve this item: a product or power "
                        "of two answers is the usual cause. Prefer comparisons of each answer "
                        "with a fixed number."
                    ),
                }
            )

    def _unsafe_code_issues(self, issues: list[dict[str, Any]]) -> None:
        """Refuse, at validation time, code the sandbox will refuse at runtime.

        ``PythonRunner.validate_code`` / ``validate_expr`` were reachable only
        from ``run_code`` / ``eval_expr``, so nothing on the static path ever
        asked whether a body was admissible (#729). A ``codeBlock`` containing
        ``import os`` passed validation, passed the publish gate, and was
        fielded — and then every respondent who reached that item tripped the
        same refusal, ``FlowProcessor`` recorded a critical warning and returned
        the context unchanged, so no variable the block was supposed to set
        existed downstream and anything gated on one took the wrong branch
        silently. A construct the sandbox categorically refuses is a property of
        the FILE, knowable before anyone is interviewed.

        The runner's own gate is called rather than its forbidden sets being
        re-read here. The allowlist is deliberately narrow and versioned (#697),
        and a second copy of the rule would drift the first time either moved —
        which is the defect this module has already paid for twice, in the
        role-scope rule and the diagram's cycle red.

        Predicates are checked as well as bodies. They also run through the
        sandbox (``eval_expr``), and a lint that walked ``codeBlock`` alone
        would leave the more common authoring surface unguarded.

        Every message is the runner's verbatim text: the author needs to see
        the sandbox's own reason, and paraphrasing it here would give the
        static path and the runtime path two vocabularies for one refusal. The
        refusal is a ``Sentence``, so its shape is told by its msgid, never by
        matching its English. A syntax error is the exception: the runner names
        only its line (Python's text is English and can quote the code, #2194),
        and the author needs Python's words, so they are read off the unit here.

        **A call refusal is worded neutrally, because the runner cannot tell a
        typo from an escape.** ``_check_ast_safety``'s Call-to-Name branch asks
        only whether the name is in the safe set, so it returns the identical
        string for ``eval``, ``__import__`` and a misspelling. Dressing that as
        a security refusal accuses an author who mistyped; dressing it as a typo
        excuses a real escape. So "Call to disallowed function: X" is reported
        as *X is not available here*, which is the only thing that is true of
        both, and the consequence — the unit is skipped at fielding — is stated
        either way. Every other refusal (a forbidden NODE type, or an attribute
        reached on an allowlisted module the sandbox does not declare) IS
        unambiguous, and keeps the sandbox's own wording.

        **Nothing is suppressed.** An earlier revision dropped a call refusal
        when ``undefined_name`` already named X on the same owner, on #167's
        "more specific finding survives" rule. Two things were wrong with it.
        ``codeInit`` gets no ``undefined_name`` at all — the census scans it with
        ``item_id=None`` because no item owns it — so the suppression could never
        fire there and every ``codeInit`` typo kept the security wording. And
        because ``_check_ast_safety`` returns on the FIRST refusal it meets,
        dropping a call refusal drops the unit's only finding: a predicate
        reading ``math.__dict__ == 1 and undefined_fn(1)`` reports the call,
        and suppressing it hid the attribute escape behind it. The two lints do
        not actually overlap — ``undefined_name`` says a name does not resolve,
        this one says the unit will not RUN — so both are true and both are kept.

        One property worth knowing: ``_check_ast_safety`` returns on the FIRST
        refusal it meets, so a body with three forbidden constructs yields one
        finding, not three. That is the runner's contract, not a choice made
        here, and re-walking the tree to enumerate the rest would be the second
        copy of the rule this method exists to avoid.
        """
        from askalot_qml.core.python_runner import (
            SYNTAX_ERROR_MSGID,
            UNKNOWN_CALL_MSGID,
            PythonRunner,
        )

        runner = PythonRunner()

        # What a refused unit costs at fielding — the same for every refusal
        # shape, so it is stated once and appended to whichever lead applies.
        consequence = (
            "A unit the sandbox refuses does not fail loudly at fielding: it is "
            "skipped for every respondent, so any variable it assigns is missing "
            "and any item gated on that variable takes the wrong branch."
        )

        def _refuse(owner_id: str, where: str, refusal: Sentence, source: str, mode: str) -> None:
            if refusal.msgid == SYNTAX_ERROR_MSGID:
                # Not a refusal at all: the sandbox never got as far as judging
                # what the code DOES. Saying it "will be refused by the execution
                # sandbox" and advising the author to use only declared modules
                # sends them looking for a permissions problem in code that does
                # not parse.
                message = (
                    f"'{owner_id}': the {where} is not valid Python — "
                    f"{_syntax_error_detail(source, mode) or refusal}"
                )
                suggestion = (
                    "Fix the syntax. An unparseable unit is skipped for every "
                    "respondent exactly as a refused one is, so any variable it "
                    "assigns is missing and any item gated on that variable "
                    "takes the wrong branch."
                )
            elif refusal.msgid == UNKNOWN_CALL_MSGID:
                # Ambiguous by construction: the runner returns this same string
                # for a misspelling and for ``__import__``. Say only what holds
                # of both.
                name = refusal.variables["name"]
                message = (
                    f"'{owner_id}': the {where} calls '{name}', which the "
                    f"execution sandbox does not provide."
                )
                suggestion = (
                    f"Check the spelling of '{name}'. If it is intentional, it is "
                    f"still unavailable — the sandbox provides a declared set of "
                    f"modules and builtins and nothing else. " + consequence
                )
            else:
                message = (
                    f"'{owner_id}': the {where} will be refused by the "
                    f"execution sandbox — {refusal}"
                )
                suggestion = (
                    "Rewrite it using only the modules and builtins the sandbox "
                    "declares. " + consequence
                )
            issues.append(
                {
                    "item_id": owner_id,
                    "severity": "error",
                    "type": "unsafe_code",
                    "message": message,
                    "suggestion": suggestion,
                }
            )

        code_init = self.state.get_code_init()
        if code_init:
            refusal = runner.validate_code(code_init)
            if refusal:
                _refuse("codeInit", "questionnaire codeInit", refusal, code_init, "exec")

        for block in self.state.get_blocks():
            block_id = block.get("id")
            if not block_id:
                continue
            # A Roster's iterateOver is author-written Python evaluated by the
            # same sandbox at fielding (flow_processor._prime_roster_pass). A
            # refusal there is caught, logged and recorded only as
            # ``informational``, and the whole roster pass is skipped — so
            # without this walk the escape is invisible to the publish gate.
            iterate_over = block.get("iterateOver")
            if iterate_over is not None:
                refusal = runner.validate_expr(iterate_over)
                if refusal:
                    _refuse(block_id, f"block iterateOver '{iterate_over}'", refusal, iterate_over, "eval")

            for kind in ("precondition", "postcondition"):
                for condition in block.get(kind) or []:
                    predicate = (condition or {}).get("predicate")
                    if not predicate:
                        continue
                    refusal = runner.validate_expr(predicate)
                    if refusal:
                        _refuse(block_id, f"block {kind} '{predicate}'", refusal, predicate, "eval")

        for item in self.state.get_all_items():
            item_id = item.get("id")
            if not item_id:
                continue
            body = item.get("codeBlock")
            if body:
                refusal = runner.validate_code(body)
                if refusal:
                    _refuse(item_id, "codeBlock", refusal, body, "exec")
            for kind in ("precondition", "postcondition"):
                for condition in item.get(kind) or []:
                    predicate = (condition or {}).get("predicate")
                    if not predicate:
                        continue
                    refusal = runner.validate_expr(predicate)
                    if refusal:
                        _refuse(item_id, f"{kind} '{predicate}'", refusal, predicate, "eval")

    def _condition_reference_issues(self, issues: list[dict[str, Any]]) -> None:
        """Flag a condition that orders or computes on an item it cannot count on (#659).

        An item that was never asked has ``outcome is None``. Equality survives
        that (``None != 1`` is a clean True), which is why the idiom is safe and
        common; an ORDERING comparison or an arithmetic operand does not — it
        raises ``TypeError``, and the runtime then skips the gated item
        (precondition) or accepts the answer unchecked (postcondition, recorded
        ``critical`` and excluded from Bronze). See
        ``FlowProcessor._UNEVALUATABLE_CONDITION_POLICY``.

        The rule: for a condition owned by X that orders on ``Y.outcome``, Y must
        be reachable whenever X is — ``UNSAT(base ∧ P_X ∧ ¬P_Y)``. The check is
        skipped outright when Y is classified ALWAYS, which is the overwhelming
        majority of references, so this costs one push/pop per genuinely
        conditional referent rather than one per predicate.

        WARNING, not ERROR: the shape is fielded in live instruments (BRFSS's
        ``q_cdem_01.outcome >= q_cchc_13.outcome`` excluded 58 of 60 surveys from
        Bronze) and a publish-blocking error would strand them. It shows in the
        quality report and never flips Portor's error-only ``is_valid`` gate.
        """
        builder = self.engine.static_builder

        # Y is safe to order against iff it is asked on every path. That status
        # is already computed; consulting it first keeps the solver out of the
        # common case entirely.
        always_reachable = {
            item_id
            for item_id, result in self.get_item_classifications().items()
            if (result.get("precondition") or {}).get("status") == "ALWAYS"
        }

        solver = Solver(ctx=builder.ctx)
        solver.add(builder.get_reachability_base())

        def is_guaranteed(owner_id: str, referenced: str, before: list[dict[str, Any]]) -> bool:
            """Is ``referenced`` asked on every path that reaches ``owner_id``?
            ``before``: the owner's preconditions that held before the
            reading condition is evaluated.

            A solver failure answers True — the finding is dropped, and the
            failure reported (``_guarded``), rather than
            asserted on evidence the solver never produced. Reporting a gate as
            unsafe because Z3 fell over would send the author to edit a correct
            predicate. An owner gate that did not lower whole answers True for
            the same reason: it is wider than the real gate, so a SAT here could
            be a path the real gate never takes (#1164).
            """
            with self._guarded(_REFERENCES, blocking=False):
                owner_gate, owner_exact = builder.compile_conditions_exactly(
                    owner_id, _gate(owner_id), kind="precondition"
                )
                if not owner_exact:
                    return True
                referenced_gate = builder.compile_conditions(referenced, _gate(referenced), kind="precondition")
                with pushed(solver):
                    solver.add(owner_gate)
                    solver.add(Not(referenced_gate))
                    # An earlier precondition that finds ``referenced`` answered is a
                    # guard: it holds only where ``referenced`` was asked. A later one
                    # guards nothing, since the read raises before it is evaluated.
                    held = builder.compile_conditions(owner_id, before, kind="precondition")
                    solver.add(held)
                    for answered, read in builder.answered_reads(held):
                        if read == referenced:
                            solver.add(Implies(answered, referenced_gate))
                    # Not ``== unsat``: an undecided check (#2561) claims nothing,
                    # so it must not report the reference as unsafe.
                    answer = builder.solver_budget.check(solver, item_id=owner_id, what="reference_safety") != sat
                return answer
            return True

        def _gate(item_id: str) -> list[dict[str, Any]]:
            return builder.item_details[item_id].get("preconditions") or []

        # One block-level condition appears in the composed list of EVERY item in
        # the block (static_builder composes block + item at population time), so
        # without this the author is told to fix N problems that are one line in
        # one block, each keyed to an item that declares nothing. Report a
        # block-sourced condition once, against the block.
        reported: set[tuple[str, str, str]] = set()
        left: set[tuple[str, str, str]] = set()

        for owner_id, details in builder.item_details.items():
            for kind in ("preconditions", "postconditions"):
                for idx, condition in enumerate(details.get(kind) or []):
                    predicate = condition.get("predicate", "")
                    if not predicate:
                        continue
                    # Attribute a block-sourced condition to the block that declares it.
                    declared_by, scope = builder.condition_owner(owner_id, kind[:-1], idx)
                    for referenced in sorted(_none_unsafe_item_references(builder.condition_tree(predicate))):
                        if referenced == owner_id or referenced in always_reachable:
                            continue
                        if referenced not in builder.item_details:
                            continue  # undefined_name lint owns this case
                        if (declared_by, predicate, referenced) in reported:
                            continue
                        before = _gate(owner_id)[:idx] if kind == "preconditions" else _gate(owner_id)
                        if builder.solver_budget.warnings_ended or is_guaranteed(owner_id, referenced, before):
                            if builder.solver_budget.warnings_ended:
                                left.add((declared_by, predicate, referenced))
                            continue
                        reported.add((declared_by, predicate, referenced))
                        condition_kind = kind[:-1]  # 'preconditions' -> 'precondition'
                        # The guard must fail to the side the RUNTIME fails to, and
                        # the two sides are opposite: a precondition that cannot be
                        # evaluated skips its item, so its guard must make the
                        # unasked case FALSE ('is not None and'); a postcondition
                        # accepts the answer, so its guard makes the unasked case
                        # TRUE ('is None or'). Emitting the postcondition form for a
                        # precondition is #658 written back into the remedy: the
                        # gate becomes true for exactly the respondents it excludes.
                        # Parenthesised because 'and' binds tighter than 'or' — an
                        # unparenthesised 'A is not None and X or Y' lets Y through.
                        guard = (
                            f"{referenced}.outcome is not None and ({predicate})"
                            if condition_kind == "precondition"
                            else f"{referenced}.outcome is None or ({predicate})"
                        )
                        issues.append(
                            {
                                "item_id": declared_by,
                                "severity": "warning",
                                "type": "none_unsafe_reference",
                                "message": (
                                    f"The {condition_kind} of {scope} '{declared_by}' orders or "
                                    f"computes on '{referenced}.outcome', but '{referenced}' is "
                                    f"not asked on every path that reaches it. When it was not "
                                    f"asked its outcome is None and the predicate raises, so the "
                                    f"rule does not apply where the author meant it to."
                                ),
                                "suggestion": (
                                    f"Guard the reference — '{guard}' — or repeat "
                                    f"'{referenced}'s own gate so the two are always reached "
                                    f"together. An equality test against "
                                    f"'{referenced}.outcome' needs no guard; only ordering and "
                                    f"arithmetic raise on None."
                                ),
                            }
                        )
        if left:
            self._unreached["reference"] = left

    def _uninitialized_read_issues(self, issues: list[dict[str, Any]]) -> None:
        """Report a codeBlock variable read where it may not hold a value (#1024).

        ``undefined_name`` is file-scoped by design: a name any codeBlock binds
        is "known" everywhere, so a read that precedes its assignment in
        execution order, or follows an assignment made on one branch only,
        passes it. At runtime such a read raises ``NameError`` — since #1021
        the state chain makes that the honest outcome instead of a stale value —
        and what follows depends on the site: a precondition skips its item
        (``degraded``), a postcondition accepts the answer unchecked, a
        codeBlock stops part-way (both ``critical``) and a Roster's iterateOver
        asks nobody (``informational``). This lint moves the
        finding to publish time, and a block-level condition is reported once,
        against the block.

        For each item reading variable ``v`` (in a condition or its codeBlock)
        with the assigners of ``v`` that run before it in ``navigation_path``
        order: SAT(base ∧ P_reader ∧ ⋀ ¬(P_assigner ∧ guard)) means a
        respondent can reach the read with no assignment having run. Path-
        sensitive on purpose — a read gated on the same condition as the
        assignment (``q_b.outcome > 5 and risk == 1``) is safe and is not
        flagged. What that leaves silent is judged by the builder's lowering of
        each codeBlock (``judged``): its nested branches and the missing answers
        it stops at; where the model does not hold what decides it, the finding
        says that it was not checked. A read of a variable the same codeBlock
        sets counts where nothing in the block has set it yet (``x = x + 1``,
        ``unbound_reads``). Exempt: names codeInit always binds and
        names nothing binds (``undefined_name``'s).

        WARNING: it never flips Portor's error-only ``is_valid`` gate, since
        instruments already in the field carry the shape.

        ``_uninitialized_code_reads`` receives each ``(item, variable)`` a
        codeBlock finding names, so the late-read lint leaves that read to this one.
        """
        builder = self.engine.static_builder
        order = {item_id: i for i, item_id in enumerate(self.engine.topology.topological_order)}

        init_code = self.state.get_code_init()
        init_tree = ast.parse(init_code or "")
        init_bound = surely_bound(init_tree)
        # What codeInit sets on a branch or in a loop only: whether it did is not
        # followed, so a read of it is never said to be unset, only unchecked.
        init_may_bind = StaticBuilder._collect_leaking_bound_names(init_tree) - init_bound

        # variable -> {assigning item: guard or None}
        assigners: dict[str, dict[str, ast.expr | None]] = {}
        code_trees: dict[str, ast.Module] = {}
        for item in self.state.get_all_items():
            code = item.get("codeBlock")
            if not code or item.get("id") not in order:
                continue
            try:
                tree = ast.parse(code)
            except SyntaxError:
                continue  # the syntax lint owns this block
            item_id = item["id"]
            code_trees[item_id] = tree
            for name in StaticBuilder._collect_leaking_bound_names(tree):
                assigners.setdefault(name, {})[item_id] = _assignment_guard(tree, name)

        for name in init_may_bind:
            assigners.setdefault(name, {})

        candidates = set(assigners) - init_bound - set(builder.item_details)
        if not candidates:
            return

        solver = Solver(ctx=builder.ctx)
        solver.add(builder.get_reachability_base())

        # Each item's gate and each (assigner, variable) run condition is compiled
        # once: the same assigner is consulted for every later reader of the name.
        gates: dict[str, Any] = {}
        runs: dict[tuple[str, str], Any] = {}

        def gate(item_id: str) -> Any:
            if item_id not in gates:
                gates[item_id] = builder.compile_conditions(
                    item_id, builder.item_details[item_id].get("preconditions") or [], kind="precondition"
                )
            return gates[item_id]

        def ran(item_id: str, name: str) -> Any:
            if (item_id, name) not in runs:
                guard = assigners[name][item_id]
                runs[item_id, name] = (
                    gate(item_id)
                    if guard is None
                    else And(
                        gate(item_id),
                        # A codeBlock ``if`` that raises takes no branch: a precondition's
                        # rule. It runs plain Python, where a blank answer is None and
                        # not unknown, so no blank is modelled (code_guard, #1784).
                        builder.compile_conditions(
                            item_id,
                            [{"predicate": ast.unparse(guard)}],
                            kind="precondition",
                            code_guard=True,
                        ),
                    )
                )
                if not builder._plain_writer(item_id):
                    # A Roster or capped-Group member runs only where its pass
                    # or the draw reaches it, which no gate states: it may not
                    # run at all, so it guarantees no assignment.
                    runs[item_id, name] = And(runs[item_id, name], drawn(item_id))
            return runs[item_id, name]

        def drawn(item_id: str) -> Any:
            return Bool(f"drawn@{item_id}", builder.ctx)

        def asked(item_id: str) -> Any:
            """Where the walk asked ``item_id``, so where its codeBlock ran (its
            gate does not hold where code answered it first)."""
            return gate(item_id) if builder._plain_writer(item_id) else And(gate(item_id), drawn(item_id))

        # The Z3 lowering drops a predicate it cannot express whole (#1164: one
        # unlowerable operand of ``str(q.outcome) == '9' and …`` drops the whole
        # predicate, leaving the gate True). On an assigner that only widens "it ran"
        # (fewer findings); on the READER it widens where the read can happen and
        # would flag a read its own gate protects. So a reader whose gate uses a
        # construct outside the plain comparison-and-arithmetic subset (a call, a
        # subscript, a string literal), or whose gate did not lower whole (an
        # unmodelled None test, #1250), is not judged: the lint says less rather
        # than something false.
        exact_gates: dict[str, bool] = {}

        def gate_is_exact(item_id: str) -> bool:
            if item_id not in exact_gates:
                preconditions = builder.item_details[item_id].get("preconditions") or []
                exact = builder.compile_conditions_exactly(item_id, preconditions, kind="precondition")[1]
                for condition in preconditions:
                    try:
                        tree = ast.parse(condition.get("predicate", "") or "True", mode="eval")
                    except SyntaxError:
                        exact = False
                        break
                    if any(
                        isinstance(node, (ast.Call, ast.Subscript))
                        or (isinstance(node, ast.Constant) and isinstance(node.value, str))
                        for node in ast.walk(tree)
                    ):
                        exact = False
                        break
                exact_gates[item_id] = exact
            return exact_gates[item_id]

        def readable_unassigned(reader: str, name: str, site: _ReadSite) -> bool:
            """Can a respondent reach *site* with no earlier assigner of *name* run?
            A solver failure (reported, ``_guarded``), or a reader gate Z3 cannot
            fully express, answers False — no finding on evidence the solver
            never produced."""
            if not gate_is_exact(reader):
                return False
            with self._guarded(_UNSET_READS, blocking=False):
                with pushed(solver):
                    solver.add(gate(reader))
                    held = builder.compile_conditions(reader, site.before, kind="precondition")
                    if site.kind == "codeBlock":
                        sure, every = builder.reads_when(reader, name)
                        if not every:
                            return False  # Python may not evaluate the read: ``judged`` says so.
                        solver.add(sure)
                    earlier = [assigner for assigner in assigners[name] if order[assigner] < order[reader]]
                    solver.add(held)
                    solver.add([Not(ran(assigner, name)) for assigner in earlier])
                    # A precondition that finds an assigner answered holds only
                    # where that item was asked, so its codeBlock ran. That says
                    # the name is bound only for a block that certainly binds it.
                    # An assigner's own gate says it too: one asked where another
                    # is unanswered (``w.outcome is None``) covers what that left,
                    # when its gate lowered whole and its block certainly binds
                    # the name too, its own answer left blank included.
                    covering = [
                        ran(assigner, name)
                        for assigner in earlier
                        if gate_is_exact(assigner) and certainly_binds(code_trees[assigner], name, None, builder.item_vars)
                    ]
                    for formula in (held, *covering):
                        for answered, read in builder.answered_reads(formula):
                            if read in assigners[name] and certainly_binds(code_trees[read], name, read, builder.item_vars):
                                solver.add(Implies(answered, asked(read)))
                    return builder.solver_budget.check(solver, item_id=reader, what="uninitialized_read") == sat
            return False

        def exact(item_id: str) -> bool:
            """Whether the model holds the item's gate whole."""
            if item_id not in whole_gates:
                preconditions = builder.item_details[item_id].get("preconditions") or []
                whole_gates[item_id] = builder.compile_conditions_exactly(item_id, preconditions, kind="precondition")[1]
            return whole_gates[item_id]

        def refusal_unknown(item_id: str) -> bool:
            """Whether a check of the item may refuse a blank where the model cannot tell."""
            if item_id not in unknown_refusals:
                unknown_refusals[item_id] = (
                    bool(builder.item_details[item_id]["postconditions"]) and builder.blank_answer(item_id) is None
                )
            return unknown_refusals[item_id]

        budget = builder.solver_budget
        whole_gates: dict[str, bool] = {}
        unknown_refusals: dict[str, bool] = {}
        # The walk up to the reader. An item asked before it was skipped where its
        # gate did not hold; readers are judged in the walk's order, so the ties
        # only grow.
        world = Solver(ctx=builder.ctx)
        world.add(builder.get_full_base())
        walked = [
            item_id for item_id in sorted(builder.item_details, key=lambda i: order.get(i, len(order)))
            if item_id in order and builder._plain_writer(item_id)
        ]
        tied = 0
        walked_raises: list[BoolRef] = []

        def tie_none_tests(*formulas: BoolRef) -> None:
            """Tie each None test in *formulas* to whether the walk left the
            item it tests unanswered: it is a free choice of its own otherwise."""
            for formula in formulas:
                for answered, item_id in builder.answered_reads(formula):
                    if (known := builder.answered_by_world(item_id, skippable=True)) is not None:
                        world.add(answered == known)
                    else:
                        world.add(Implies(answered, asked(item_id)))

        def walk_to(reader: str) -> None:
            nonlocal tied
            while tied < len(walked) and order[walked[tied]] < order[reader]:
                item_id = walked[tied]
                if exact(item_id):
                    world.add(Bool(f"skipped@{item_id}", builder.ctx) == Not(gate(item_id)))
                    tie_none_tests(gate(item_id))
                    walked_raises.extend(builder.raise_choices(gate(item_id)))
                tied += 1

        def judged(reader: str, name: str, site: _ReadSite) -> _Unset | Literal["unreached"] | None:
            """Whether every earlier codeBlock that sets *name* can have left it
            unset where *site* reads it, by the builder's own lowering of the
            branches it takes and of the answers it stops at: ``unset`` when a
            walk does, ``unchecked`` when that rests on something the model does
            not hold. None when it is set on every walk, or left undecided
            (``undecided_check`` reports it); ``unreached`` when the checks that
            only warn have no allowance left to tell."""
            earlier = [a for a in assigners[name] if order[a] < order[reader]]
            if not earlier and site.kind == "codeBlock" and reader not in assigners[name] and name not in init_may_bind:
                self._reads_of_nothing.add((reader, name))
                return None  # ``code_reads_later`` names what sets it.
            if any(
                not builder.item_details[a]["preconditions"] and builder._plain_writer(a) and builder._code_answered(a) is None
                and certainly_binds(code_trees[a], name, None, builder.item_vars)
                for a in earlier
            ):
                return None
            if budget.warnings_ended:
                return "unreached"
            # Neither list is the reader's own, so neither records a gap: the
            # classifier has recorded those of its conditions.
            held, whole = builder.compile_conditions_exactly(reader, site.before, kind="precondition", record_gaps=False)
            whole = whole and name not in init_may_bind
            if site.checked:
                # The runtime reads on only past a check that did not refuse.
                passed, sure = builder.compile_conditions_exactly(reader, site.checked, kind="postcondition", record_gaps=False)
                held, whole = And(held, passed), whole and sure
            read: BoolRef = BoolVal(True, builder.ctx)
            if site.kind == "codeBlock":
                sure, every = builder.reads_when(reader, name)
                whole = whole and every
                read = sure if every else read
            elif site.kind == "iterateOver":
                whole = whole and site.owner not in builder.unmodelled_masks
            elif site.condition is not None:
                whole = whole and builder.compile_conditions_exactly(
                    reader, [site.condition], kind=site.kind, record_gaps=False
                )[1]
            set_there = []
            for assigner in earlier:
                # A block that stops at a missing answer is the codeBlock's own
                # failure, recorded where it happens, and the Roster asks nobody
                # after it: the way the guide's ``2 ** n - 1`` treats no count.
                when, every = builder.binds_when(assigner, name, stops=site.kind != "iterateOver")
                whole = whole and every and exact(assigner)
                if exact(assigner):
                    set_there.append(And(asked(assigner), when))
            # An earlier block that stops at its own read of the name (``x = x + 1``)
            # has that read reported against it, so it counts as having set the name
            # for the readers after it.
            own_stops = [
                choice
                for formula in set_there
                for choice in builder.raise_choices(formula)
                if str(choice).startswith(f"unbound@{name}#")
            ]
            walk_to(reader)
            with pushed(world):
                world.add(held, read, builder.late_state(reader), *(Not(formula) for formula in (*set_there, *own_stops)))
                tie_none_tests(held, read, *set_there)
                found = budget.check(world, item_id=reader, what="uninitialized_read")
                if found != sat:
                    return "unreached" if found == unknown and budget.warnings_ended else None
                if not whole:
                    return "unchecked"
                # A walk that rests on a blank, a skip or a raise the model could
                # not judge need not exist.
                doubtful = [
                    Not(Bool(f"{choice}@{item_id}", builder.ctx))
                    for item_id in walked[:tied]
                    for choice, unsure in (("blank", refusal_unknown(item_id)), ("skipped", not exact(item_id)))
                    if unsure
                ]
                raises = [choice for formula in (held, read, *set_there) for choice in builder.raise_choices(formula)]
                doubtful += [builder.cannot_raise(choice) for choice in (*walked_raises, *raises)]
                if not doubtful:
                    return "unset"
                world.add(doubtful)
                certain = budget.check(world, item_id=reader, what="uninitialized_read")
                if certain == unknown:
                    return "unreached" if budget.warnings_ended else None
                return "unset" if certain == sat else "unchecked"

        # A block-level condition sits in the composed list of every member, so
        # it is reported once, against the block, as _condition_reference_issues
        # does; one member's proof that the read can fail wins over another's doubt.
        reads = [
            (reader, name, site)
            for reader in sorted(builder.item_details, key=lambda i: order.get(i, len(order)))
            if reader in order
            for name, site in self._variable_reads(reader, candidates, code_trees.get(reader))
        ]
        found: dict[tuple[str, str, str], tuple[_Unset, str, _ReadSite]] = {}
        # Every read first gets the question that costs least: a warning it
        # gives must not depend on what the costlier one leaves of the allowance.
        for reader, name, site in reads:
            if budget.warnings_ended:
                break
            key = (site.owner, site.kind, name)
            # A block that sets the name itself is ``judged`` alone: whether it had
            # set it by then can turn on a blank, which this question leaves open.
            own = site.kind == "codeBlock" and reader in assigners[name]
            asks = site.kind != "iterateOver" and not own and name not in init_may_bind
            if key not in found and asks and readable_unassigned(reader, name, site):
                found[key] = ("unset", reader, site)
        unreached: set[tuple[str, str, str]] = set()
        for reader, name, site in reads:
            key = (site.owner, site.kind, name)
            if key in found and found[key][0] == "unset":
                continue
            verdict = None
            with self._guarded(_UNSET_READS, blocking=False):
                verdict = judged(reader, name, site)
            if verdict == "unreached":
                unreached.add(key)
            elif verdict is not None and (key not in found or verdict == "unset"):
                found[key] = (verdict, reader, site)
        if left := unreached - found.keys():
            self._unreached["read"] = left
        place = {(site.owner, site.kind, name): i for i, (_, name, site) in reversed(list(enumerate(reads)))}
        found = dict(sorted(found.items(), key=lambda entry: place[entry[0]]))

        for (owner, kind, name), (verdict, reader, site) in found.items():
            if verdict == "unchecked":
                self._say_unchecked(issues, site, name)
                continue
            later = sorted(a for a in assigners[name] if order[a] >= order[reader])
            earlier = sorted(a for a in assigners[name] if order[a] < order[reader])
            causes = "skipped by its precondition, assigned on one branch only, or its codeBlock stopped at a missing answer"
            if earlier:
                where = (
                    f"a respondent can reach it without {', '.join(repr(a) for a in earlier)} "
                    f"having assigned it ({causes})"
                )
            elif kind == "codeBlock" and reader in later:
                others = ", ".join(repr(a) for a in later if a != reader)
                where = (
                    "a respondent can reach it with nothing having set it: the codeBlock itself sets it "
                    "only after that read or on a branch not taken"
                ) + (f", and {others} later in the file" if others else "")
            else:
                where = (
                    "it is assigned only by "
                    + ", ".join("its own codeBlock" if a == reader else repr(a) for a in later)
                    + ", which runs after the read"
                )
            if kind == "codeBlock":
                self._uninitialized_code_reads.add((owner, name))
            issues.append(
                {
                    "item_id": owner,
                    "severity": "warning",
                    "type": "uninitialized_read",
                    "message": (
                        f"The {kind} of {site.scope} '{owner}' reads variable "
                        f"'{name}', but {where}. At runtime {_UNSET_CONSEQUENCE[kind]}."
                    ),
                    "suggestion": (
                        f"Give '{name}' a value on every path before '{owner}' — "
                        f"assign a default in codeInit (e.g. '{name} = 0') or on both "
                        f"branches — or gate '{owner}' on the same condition as "
                        f"the assignment. Where only a missing answer leaves it unset, "
                        f"a postcondition that refuses a blank there is enough."
                    ),
                }
            )

    def _variable_reads(
        self, reader: str, candidates: set[str], code: ast.Module | None
    ) -> Iterator[tuple[str, _ReadSite]]:
        """Each read *reader* makes of a variable in *candidates*, by name: in
        its conditions, in its codeBlock (*code*, where the block may not have
        set it yet) and, for the first item of a Roster, in the iterateOver."""
        builder = self.engine.static_builder
        reads: list[tuple[str, _ReadSite]] = []
        details = builder.item_details[reader]
        gates = details.get("preconditions") or []
        for kind in ("precondition", "postcondition"):
            for idx, condition in enumerate(details.get(f"{kind}s") or []):
                if (tree := _parsed_condition(condition)) is None:
                    continue
                gated = kind == "precondition"
                owner, scope = builder.condition_owner(reader, kind, idx)
                for name in _free_reads(tree) & candidates:
                    before = [*(gates[:idx] if gated else gates), *_operands_before(tree, name, gate=gated)]
                    checked = [] if gated else details["postconditions"][:idx]
                    reads.append((name, _ReadSite(kind, owner, scope, before, checked, condition)))
        if code is not None:
            for name in set().union(*unbound_reads(code).values()) & candidates:
                reads.append((name, _ReadSite("codeBlock", reader, "item", gates, [], None)))
        item = self.state.get_item(reader) or {}
        block_id = item.get("_roster_block_id")
        if block_id and self.state.get_items_by_block(block_id)[0]["id"] == reader:
            mask = _parsed_condition({"predicate": str(item.get("_roster_iterate_over"))})
            # Where the block's own gate fails nobody is asked, so an unset mask
            # changes nothing there.
            before = [c for idx, c in enumerate(gates) if builder.condition_owner(reader, "precondition", idx)[1] == "block"]
            for name in _free_reads(mask) & candidates if mask is not None else ():
                reads.append((name, _ReadSite("iterateOver", block_id, "Roster", before, [], None)))
        yield from sorted(reads, key=lambda read: read[0])

    @staticmethod
    def _say_unchecked(issues: list[dict[str, Any]], site: _ReadSite, name: str) -> None:
        """Say that whether *name* is set where *site* reads it was not checked:
        in the finding that already names what was left out there (``skipped_condition``,
        ``inexact_condition``), else in one of its own."""
        beside = [
            issue
            for issue in issues
            if issue["item_id"] == site.owner and issue["type"] in ("skipped_condition", "inexact_condition")
        ]
        if beside:
            finding = next((issue for issue in beside if f"has a {site.kind} " in issue["message"]), beside[0])
            finding["message"] += (
                f" Whether variable '{name}' is set when the {site.kind} reads it was not checked either: "
                f"if it is not, {_UNSET_CONSEQUENCE[site.kind]}."
            )
            return
        issues.append(
            {
                "item_id": site.owner,
                "severity": "warning",
                "type": "uninitialized_read",
                "message": (
                    f"The {site.kind} of {site.scope} '{site.owner}' reads variable '{name}', and whether it is set "
                    f"by then was not checked: a condition or a codeBlock that decides it is in a form the static "
                    f"validator does not verify. If it is not set, {_UNSET_CONSEQUENCE[site.kind]}."
                ),
                "suggestion": f"Give '{name}' a value in codeInit (e.g. '{name} = 0'), so it is set on every path.",
            }
        )

    def _hierarchy_issues(self, issues: list[dict[str, Any]], *, deep: bool) -> None:
        """Surface validation-hierarchy Levels 2–4 as graded issues.

        The three levels are implemented and tested in ``askalot_qml/z3/`` but,
        before #164, no production channel ran them — only Level 1 reached
        ``to_issues``. Consequences: a globally-UNSAT questionnaire (traps every
        respondent) and a cyclic one (ambiguous evaluation order) both passed the
        publish gate. This method closes that gap, reusing the already-built
        ``engine`` (StaticBuilder + topology) so no work is duplicated.

        Severity policy:

        - **Level 2 — global satisfiability** (``GlobalFormula``, one solver
          call): ``global_unsat`` ERROR when ``F := B ∧ ∧(P_i ⇒ Q_i)`` is UNSAT
          (no valid completion exists — every path is trapped). ``UNKNOWN`` from
          the solver is a ``global_unknown`` WARNING (soundness unproven, rare for
          the linear-integer domain), never a false block.
        - **Level 3 — dependency cycles** (computed at engine init, free):
          ``dependency_cycle`` ERROR per cycle — a variable feedback loop makes
          evaluation order ambiguous; the author must break the loop.
        - **File order** (free, from the same asking order): a
          ``file_order_conflict`` ERROR per item written before what it
          reads.
        - **Level 4 — accumulated dead code** (``PathBasedValidator``, O(items²)
          solver work): ``accumulated_dead_code`` WARNING per item that is
          CONDITIONAL per-item yet unreachable once predecessor postconditions
          accumulate. WARNING (not error) because the analysis depends on the
          asking order; gated behind ``deep`` so it never slows the
          interactive validate loop (only the publish gate opts in).

        Each level is guarded apart (``_guarded``), so a fault in one keeps the
        findings of the others and blocks publication, Level 4's too: the gate
        promises that every level ran.
        """
        from askalot_qml.z3.global_formula import GlobalFormula

        builder = self.engine.static_builder

        # Level 2 — global satisfiability F := B ∧ ∧(P_i ⇒ Q_i). A build whose
        # every check is withheld answers it ``unknown`` unsolved; the one
        # ``undecided_check`` names that cause, and a ``global_unknown`` beside it
        # would tell the author to simplify postconditions that were never solved.
        with self._guarded(_GLOBAL_CONFLICT, blocking=True):
            if not builder.solver_budget.withheld:
                gf = GlobalFormula(builder)
                result = gf.check()
                if result.status == "UNSAT":
                    # The conflict is proven: failing to name it must not lose it.
                    conflicting: list[str] = []
                    with self._guarded(_GLOBAL_CONFLICT, blocking=True):
                        conflicting = gf.get_conflicting_items()
                    where = (
                        f" The conflict involves: {', '.join(conflicting)}."
                        if conflicting
                        else ""
                    )
                    issues.append(
                        {
                            "item_id": None,
                            "severity": "error",
                            "type": "global_unsat",
                            "message": (
                                "The questionnaire has no valid completion: accumulated "
                                "postconditions conflict, so every respondent is trapped at "
                                f"runtime (global formula B ∧ ∧(Pᵢ ⇒ Qᵢ) is UNSAT).{where}"
                            ),
                            "suggestion": (
                                "Relax or remove the conflicting postconditions so at least "
                                "one set of answers satisfies every reachable item's "
                                "postcondition simultaneously."
                            ),
                        }
                    )
                elif result.status == "UNKNOWN":
                    issues.append(
                        {
                            "item_id": None,
                            "severity": "warning",
                            "type": "global_unknown",
                            "message": (
                                "Global satisfiability could not be decided by the solver, so "
                                "the questionnaire's soundness is unproven (it may or may not "
                                "have a valid completion)."
                            ),
                            "suggestion": (
                                "Simplify the postcondition logic (fewer non-linear or deeply "
                                "nested constraints) so the solver can decide it."
                            ),
                        }
                    )

        # Level 3 — dependency cycles.
        with self._guarded(_CYCLES, blocking=True):
            if self.engine.has_cycles():
                for cycle in self.engine.get_cycles():
                    if not cycle:
                        continue
                    # get_cycles() returns each cycle already closed (first id repeated last).
                    path = " → ".join(cycle)
                    issues.append(
                        {
                            "item_id": cycle[0],
                            "severity": "error",
                            "type": "dependency_cycle",
                            "message": (
                                f"Items form a dependency cycle ({path}): each reads a "
                                "value the next produces, so their evaluation order is "
                                "ambiguous."
                            ),
                            "suggestion": (
                                "Break the loop by removing one of the cross-references — "
                                "give the cycle a single acyclic direction (one item "
                                "produces, the others read)."
                            ),
                        }
                    )

        with self._guarded(_FILE_ORDER, blocking=True):
            self._file_order_conflict_issues(issues)

        # Level 4 — accumulated dead code (deep only; O(items²) solver work).
        if deep:
            from askalot_qml.z3.path_based_validation import PathBasedValidator

            with self._guarded(_DEAD_CODE, blocking=True):
                path_result = PathBasedValidator(builder, self.engine.topology).validate()
                for item_id in path_result.dead_code_items:
                    item_result = path_result.item_results.get(item_id)
                    preds = (
                        ", ".join(item_result.predecessors)
                        if item_result and item_result.predecessors
                        else "earlier items"
                    )
                    issues.append(
                        {
                            "item_id": item_id,
                            "severity": "warning",
                            "type": "accumulated_dead_code",
                            "message": (
                                f"Item '{item_id}' is reachable in isolation but becomes "
                                f"unreachable once the postconditions of preceding items "
                                f"({preds}) accumulate — it is dead code on every valid "
                                f"path."
                            ),
                            "suggestion": (
                                f"Loosen the precondition of '{item_id}' or the upstream "
                                f"postconditions that contradict it, or remove '{item_id}' "
                                f"if it is genuinely unreachable."
                            ),
                        }
                    )

    def _file_order_conflict_issues(self, issues: list[dict[str, Any]]) -> None:
        """One ERROR per item written before what it reads (``file_order_conflicts``).

        The author writes the questionnaire in the order it is asked (owner
        decision 2026-12-16), so a condition, a Roster's ``iterateOver`` or
        an answer store reading an answer or a variable that a later item
        supplies blocks publication and pinning: a read between two writers
        of a variable too (owner, 2026-12-17). The suggestion quotes the
        stretch of the proposed order that fixes it when the file rewritten
        in that order has no conflict; the validation answer carries the
        whole order as ``proposed_order``. A quote that fails leaves the
        conflict reported without it.
        """
        conflicts = self.engine.topology.file_order_conflicts
        if not conflicts:
            return
        proposal = self.get_proposed_order()
        place = {item: index for index, item in enumerate(proposal.order)}
        for conflict in conflicts:
            reads = []
            if conflict.answers:
                reads.append(f"the answer of {_quoted(conflict.answers)}")
            if conflict.variables:
                noun = "variable" if len(conflict.variables) == 1 else "variables"
                reads.append(f"{noun} {_quoted(conflict.variables)}")
            suppliers = _quoted(conflict.suppliers)
            message = (
                f"Item '{conflict.reader}' reads {' and '.join(reads) or 'a value'}, which depends on "
                f"{suppliers}, written later in the file."
            )
            if conflict.feeders:
                feeders, setters = _quoted(conflict.feeders), _quoted(conflict.setters)
                message += f" {setters} {'sets' if len(conflict.setters) == 1 else 'set'} it from {feeders}."
                suggestion = (
                    f"Move {feeders} before {setters} in the file, so the value is set from an answer "
                    f"already given, and before '{conflict.reader}'."
                )
            else:
                suggestion = f"Move '{conflict.reader}' after {suppliers} in the file, or {suppliers} before it."
            if proposal.clears and proposal.differs:
                with self._guarded(_FILE_ORDER, blocking=True):
                    suggestion += (
                        " The proposed order clears every such conflict: "
                        f"{_proposal_excerpt(proposal.order, place, conflict)}."
                    )
            issues.append(
                {
                    "item_id": conflict.reader,
                    "severity": "error",
                    "type": "file_order_conflict",
                    "message": message,
                    "suggestion": suggestion,
                }
            )

    def _display_text_reads(self) -> set[str]:
        """Every name a ``{{…}}`` in displayed text reads, over the loader's stamps
        (``display_text.STAMP_KEY``) on items and on blocks (postcondition hints)."""
        names: set[str] = set()
        for owner in (*self.state.get_blocks(), *self.state.get_all_items()):
            for entry in owner.get(display_text.STAMP_KEY) or []:
                for expression in entry["expressions"]:
                    tree = ast.parse(str(expression["expression"]), mode="eval")
                    names |= {node.id for node in code_read_names(tree)}
        return names

    def _hygiene_issues(self, issues: list[dict[str, Any]]) -> None:
        """Build the U3 hygiene warnings (R11): write-only variables, pass-through
        aliases, and postconditions that duplicate an input control's bounds.

        Sources: the StaticBuilder read/write census
        (:meth:`StaticBuilder.get_variable_census`) for the two variable lints,
        and :meth:`StaticBuilder.analyze_postconditions` for the bound-duplicate
        lint. Each issue carries the same five contract keys as every other issue.
        """
        builder = self.engine.static_builder
        shown = self._display_text_reads()

        for var_name, entry in builder.get_variable_census().items():
            assignments = entry["assignments"]
            if not assignments:
                continue

            # Write-only: assigned at least once, never read anywhere (across
            # predicates and codeBlock RHS). A self-only accumulator (``x = x +
            # 1``) still records a read of ``x``, so reads>0 keeps it off this
            # lint — the target is the LFS ``path`` shape (constant assignments,
            # zero reads). Attributed to the first real item that assigns it, or
            # to the ``"codeInit"`` label when every assignment is in codeInit —
            # never ``None`` (every issue carries a real owner string, and
            # ``"codeInit"`` is now a reserved id so it can't shadow a real item).
            # A variable shown in displayed text ("{{employed_count}} of them in
            # work") is read by the respondent, though no condition or codeBlock
            # reads it: the census, which feeds Z3, never sees display text.
            if entry["reads"] == 0 and var_name not in shown:
                # Enumerate EVERY writer site (#167): the finding used to name
                # only the first assigning item, so a fixer who trusted it removed
                # one dead write and left the rest (LFS: ``path`` written by six
                # codeBlocks, flagged at one). ``owner`` remains the first real
                # item (or the ``"codeInit"`` label) as the issue's anchor; the
                # message lists all sites so the fixer removes them all.
                sites = list(dict.fromkeys(a["context"] for a in assignments))
                owner = next((c for c in sites if c != "codeInit"), "codeInit")
                site_list = ", ".join(f"'{s}'" for s in sites)
                issues.append(
                    {
                        "item_id": owner,
                        "severity": "warning",
                        "type": "write_only_variable",
                        "message": (
                            f"Variable '{var_name}' is assigned at {len(sites)} site(s) "
                            f"({site_list}) but never read (write-only). Its value gates "
                            f"nothing, so every assignment is dead state."
                        ),
                        "suggestion": (
                            f"Remove '{var_name}' and all {len(sites)} of its assignments, "
                            f"or add the condition that was meant to consume it."
                        ),
                    }
                )
                continue

            # Pass-through alias: exactly one assignment, a bare ``<item>.outcome``
            # with no transformation, and the variable is read somewhere (reads>0,
            # guaranteed here since write-only was handled above). Two producers
            # (consolidation) or any transformation leaves ``bare_outcome_item``
            # None and exempts the variable.
            if len(assignments) == 1 and assignments[0]["bare_outcome_item"]:
                # ``context`` is the owning item id, or the ``"codeInit"`` label
                # for a codeInit-only alias — never None (see write-only above).
                context = assignments[0]["context"]
                source_item = assignments[0]["bare_outcome_item"]
                issues.append(
                    {
                        "item_id": context,
                        "severity": "warning",
                        "type": "pass_through_alias",
                        "message": (
                            f"Variable '{var_name}' is a pass-through alias of "
                            f"'{source_item}.outcome' (assigned once, no "
                            f"transformation)."
                        ),
                        "suggestion": (
                            f"Reference '{source_item}.outcome' directly instead of "
                            f"introducing the '{var_name}' variable."
                        ),
                    }
                )

        # One warning per ITEM, not per postcondition predicate (#167): an item
        # that restates its min in one condition and its max in another (or has
        # the same bound in two conditions) is a single authoring defect, but
        # analyze_postconditions yields one record per predicate — dedup here so
        # the item is flagged once.
        duplicated: dict[str, set[int]] = {}
        for record in self._get_postcondition_records():
            if record["duplicate_input_bound"]:
                item_id = record["item_id"]
                # A record counts the item's own checks; the builder's list
                # starts with its block's.
                own = (self.state.get_item(item_id) or {}).get("postcondition") or []
                composed = self.engine.static_builder.item_details[item_id]["postconditions"]
                duplicated.setdefault(item_id, set()).add(len(composed) - len(own) + record["condition_idx"])
        for item_id, conditions in duplicated.items():
            # A comparison with a missing answer fails, so the check may be what
            # makes the question required, though it repeats the control's limits.
            refuses = self._refuses_a_blank(item_id, removed=frozenset(conditions))
            restates = (
                f"Item '{item_id}' has a postcondition that restates its input control's min/max bounds"
            )
            if refuses == "never":
                message = (
                    f"Item '{item_id}' has a postcondition that merely restates "
                    f"its input control's min/max bounds — the control's domain "
                    f"already enforces them, so the rule constrains nothing new."
                )
                suggestion = (
                    f"Remove the postcondition, or replace it with a "
                    f"cross-question constraint that ties '{item_id}' to another "
                    f"answer."
                )
            else:
                if refuses == "always":
                    message = f"{restates}: all it does is refuse a blank, which makes the question required."
                    keep = f"Keep the postcondition if '{item_id}' must be answered."
                else:
                    message = (
                        f"{restates}. The logic check could not tell whether it refuses a blank, which "
                        f"would make the question required."
                    )
                    keep = f"Keep the postcondition if '{item_id}' must be answered: without it a blank may pass."
                suggestion = (
                    f"{keep} To check the answer itself, add a constraint that ties '{item_id}' to another answer."
                )
            issues.append(
                {
                    "item_id": item_id,
                    "severity": "warning",
                    "type": "duplicate_input_bound",
                    "message": message,
                    "suggestion": suggestion,
                }
            )

    def _frozen_variable_issues(self, issues: list[dict[str, Any]]) -> None:
        """ERROR per frozen variable a condition reads (#169).

        One initialized in codeInit and never reassigned by any codeBlock is a
        constant, so every condition that reads it is statically decided while
        looking conditional. The classifier uses that fact for reachability
        (``get_reachability_base``), which shows an always-false gate only as its
        downstream ``unreachable_item`` errors and an always-true one not at all.
        This names the root cause and lists the affected gates, beside those
        findings, which stay per location. Structural — no solver calls.
        """
        for var_name, locations in self.engine.static_builder.get_frozen_variable_gates().items():
            loc_list = ", ".join(f"'{loc}'" for loc in locations)
            issues.append(
                {
                    "item_id": "codeInit",
                    "severity": "error",
                    "type": "frozen_variable",
                    "message": (
                        f"Variable '{var_name}' is initialized in codeInit and read by the "
                        f"condition(s) of {len(locations)} item(s)/block(s) ({loc_list}) but "
                        f"never assigned by any codeBlock — it always holds its initial "
                        f"value, so every gate on it is statically decided (always true or "
                        f"always false) while looking conditional."
                    ),
                    "suggestion": (
                        f"If '{var_name}' is an external value (prefill, sample file, "
                        f"roster, proxy flag), model it as a normal question with a real "
                        f"input domain, mark that item 'external: true', and gate on its "
                        f"outcome — the platform pre-answers it at survey init from the "
                        f"respondent record when a value is available and asks it otherwise; "
                        f"if it is meant to be derived, add a codeBlock that actually "
                        f"produces it; if it is a true constant, fold it into the predicates "
                        f"and drop the dead gate."
                    ),
                }
            )

    def _authoring_issues(self, issues: list[dict[str, Any]]) -> None:
        """Build the authoring warnings: a Comment that asks, a Roster whose
        ``subjectFrom`` names an item that can never answer, a
        questionnaire-level condition nothing will ever evaluate, and the three
        per-item shapes the Demo-instrument review found by reading (#559): a
        self-assignment, a mandated-answer postcondition and a combinable
        "none of the above" option; and a condition ordering the answer of an
        item that has out-of-scale answers.

        All read the AUTHORED tree (item ``kind``/``title``/``input``, the
        conditions and codeBlocks as written, block metadata) rather than the Z3
        census, so none needs the solver. All are WARNINGs: they describe an
        instrument that runs, just not as its own wording promises, so they
        must not reach the publish gate.
        """

        # --- Word lists that cannot read the language (#2200) -------------
        # The inscription arm of ``comment_titled_as_question`` and the whole of
        # ``combinable_none_option`` read words in the judged languages only.
        # On an "other" instrument they would answer a silent clean verdict, so
        # they do not run and one notice says so; the ``?`` arm, which reads no
        # words, still does.
        if not self._words_judged and self._has_word_judged_items():
            issues.append(
                {
                    "item_id": self.state.get("title") or "questionnaire",
                    "severity": "warning",
                    "type": "language_not_judged",
                    "message": (
                        f"The questionnaire is written in "
                        f"{_language_name(self.language)} ({self.language}), "
                        f"which the word-based checks cannot read: "
                        f"comment_titled_as_question (its wording arm; a '?' in a "
                        f"Comment title is still checked) and combinable_none_option "
                        f"were not run."
                    ),
                    "suggestion": (
                        "Read the Comment titles for requests to write an answer, and "
                        "check that a Checkbox 'none of the above' option cannot be "
                        "ticked together with the others."
                    ),
                }
            )

        # --- A questionnaire-level condition (#559) ----------------------
        # Conditions exist at ITEM and BLOCK level. The schema advertised the
        # two root-level keys and no consumer ever read them: not the flow
        # processor (``_effective_conditions`` composes block + item only), not
        # the Z3 builder (``item_details`` composes the same two), not the
        # diagram. An author who wrote one got a gate that silently enforced
        # nothing. The keys are gone from the schema; this lint exists because
        # the schema does not reject unknown keys, so removal alone would leave
        # the same silence.
        for condition_kind in ("precondition", "postcondition"):
            if not self.state.get(condition_kind):
                continue
            issues.append(
                {
                    "item_id": self.state.get("title") or "questionnaire",
                    "severity": "warning",
                    "type": "questionnaire_level_condition",
                    "message": (
                        f"The questionnaire declares a root-level "
                        f"'{condition_kind}'. Conditions are evaluated at item and "
                        f"block level only, so this one never runs — it enforces "
                        f"nothing and is invisible to Z3."
                    ),
                    "suggestion": (
                        f"Move the {condition_kind} onto the block it should gate "
                        f"(a block-level {condition_kind} applies to every item in "
                        f"the block, evaluated before the item's own), or onto the "
                        f"individual items."
                    ),
                }
            )

        # --- A Comment titled as a request -------------------------------
        # A Comment carries no outcome by contract (ItemProxy.from_outcome), so
        # a title asking for one is unanswerable by construction: the item
        # renders as text with no control, and the respondent is asked a
        # question the instrument then refuses to record. An expression in
        # the title ({{q.outcome or "?"}}) is masked first: its code asks
        # nothing of the respondent.
        for item in self.state.get_all_items():
            if item.get("kind") != "Comment":
                continue
            title = display_text.mask(item.get("title") or "").strip()
            if not title:
                continue
            if not (
                _COMMENT_ASKS_QUESTION_MARK.search(title)
                or (self._words_judged and _COMMENT_ASKS_INSCRIPTION.search(title))
            ):
                continue
            item_id = item.get("id")
            issues.append(
                {
                    "item_id": item_id,
                    "severity": "warning",
                    "type": "comment_titled_as_question",
                    "message": (
                        f"Comment '{item_id}' is titled as a request for an answer "
                        f"({title[:80]!r}), but a Comment is display-only and carries "
                        f"no outcome — it renders with no input control, so the "
                        f"respondent is asked something the instrument cannot record."
                    ),
                    "suggestion": (
                        f"If '{item_id}' should collect an answer, make it a Question "
                        f"with an 'input' block (control: Textarea for free text). If "
                        f"it should not, reword the title so it states rather than "
                        f"asks — the current wording promises a field that will never "
                        f"appear."
                    ),
                }
            )

        # --- A Roster subject that can never resolve ----------------------
        # ``subjectFrom`` names the item whose per-iteration ANSWER becomes the
        # iteration's display subject: an item of this Roster, or of an earlier
        # one that has every one of its label keys (#2859). Any other target
        # leaves an iteration without a subject, and QMLState.roster_subject
        # degrades silently to the static label — so without this the defect
        # has no surface at any layer.
        rosters = [block for block in self.state.get_blocks() if block.get("kind") == "Roster"]
        earlier: dict[str, set[str]] = {}
        for block in rosters:
            keys = {str(key) for key in block.get("labels") or {}}
            earlier[block.get("id")] = keys
            subject_from = block.get("subjectFrom")
            if not subject_from:
                continue
            block_id = block.get("id")
            target = self.state.get_item(subject_from)
            source = (target or {}).get("_roster_block_id")
            if target is None:
                reason = "names no item in this questionnaire"
            elif target.get("kind") == "Comment":
                reason = "names a Comment, which carries no outcome by contract"
            elif source is None:
                reason = "names an item outside any Roster"
            elif source not in earlier:
                reason = f"names an item of '{source}', a Roster asked later"
            elif missing := keys - earlier[source]:
                reason = (
                    f"names an item of '{source}', a Roster without the label "
                    f"keys {', '.join(sorted(missing, key=int))}"
                )
            else:
                continue
            issues.append(
                {
                    "item_id": block_id,
                    "severity": "warning",
                    "type": "roster_subject_not_answerable",
                    "message": (
                        f"Roster '{block_id}' declares subjectFrom '{subject_from}', "
                        f"which {reason}. An iteration it gives no subject silently "
                        f"falls back to its static label."
                    ),
                    "suggestion": (
                        f"Point subjectFrom at an answerable item inside '{block_id}', "
                        f"or inside an earlier Roster with the same label keys — "
                        f"typically the Textarea Question collecting the subject's "
                        f"name — or drop it and keep the static labels."
                    ),
                }
            )

        for item in self.state.get_all_items():
            issues.extend(self._self_assignment_issues(item))
            # Only a single Question has a scalar outcome. A QuestionGroup or
            # MatrixQuestion answers a list, which the domain interpreter would
            # misread and the suggested ``//``/``%`` guard would crash on.
            if item.get("kind") != "Question" or not item.get("id"):
                continue
            # A block-level postcondition runs for every item in its block
            # (``FlowProcessor._effective_conditions``), so it can mandate an
            # answer or refuse a combination just as an item-level one can.
            block_id = item.get("blockId")
            block = self.state.get_block(block_id) if block_id else None
            postconditions = list((block or {}).get("postcondition") or []) + list(
                item.get("postcondition") or []
            )
            issues.extend(self._mandated_answer_issues(item, postconditions))
            if self._words_judged:
                issues.extend(self._combinable_none_option_issues(item, postconditions, self.language))

        issues.extend(self._out_of_scale_ordering_issues())

    def _conditions(self) -> list[tuple[str, str, str]]:
        """Every block and item condition as ``(owner id, kind, predicate)``, in document order.

        A block condition is listed once, against the block, though it runs
        for every member item.
        """
        found: list[tuple[str, str, str]] = []
        owners = [*self.state.get_blocks(), *self.state.get_all_items()]
        for owner in owners:
            for kind in ("precondition", "postcondition"):
                for condition in owner.get(kind) or []:
                    predicate = condition.get("predicate")
                    if predicate:
                        found.append((owner.get("id"), kind, predicate))
        return found

    def _out_of_scale_ordering_issues(self) -> list[dict[str, Any]]:
        """A condition ordering the answer of an item that has out-of-scale answers.

        An out-of-scale answer ("Don't know") is coded above every point of
        its item's declared scale, so ``q.outcome >= 4`` admits it. The codes
        are read from the item's lowered ``input.options``. Only an ordering an
        out-of-scale code can satisfy is reported
        (``_orderings_admitting_out_of_scale``): ``q.outcome <= 2`` and
        ``q.outcome >= 4 and q.outcome <= 5`` leave them out and are silent.
        Equality reads one code and is silent, as is ordering an item with no
        out-of-scale answer or no declared scale. The suggested bound names
        the exact read (a QuestionGroup slot, a MatrixQuestion cell), since
        bounding the whole answer would compare a list with a number. A block
        condition is reported once, against the block.
        """
        out_of_scale: dict[str, tuple[int, ...]] = {}
        top: dict[str, int] = {}
        for item in self.state.get_all_items():
            options = (item.get("input") or {}).get("options")
            if not isinstance(options, list):
                continue
            codes = tuple(option["code"] for option in options if option["outOfScale"])
            if codes:
                out_of_scale[item.get("id")] = codes
                top[item.get("id")] = max(
                    option["code"] for option in options if not option["outOfScale"]
                )
        if not out_of_scale:
            return []
        issues: list[dict[str, Any]] = []
        condition_tree = self.engine.static_builder.condition_tree
        for owner, kind, predicate in self._conditions():
            for target, read, op in _orderings_admitting_out_of_scale(condition_tree(predicate), out_of_scale):
                codes = ", ".join(map(str, out_of_scale[target]))
                issues.append(
                    {
                        "item_id": owner,
                        "severity": "warning",
                        "type": "ordered_comparison_with_out_of_scale",
                        "message": (
                            f"The {kind} '{predicate}' on '{owner}' compares "
                            f"'{read}' with '{op}', but '{target}' has answers "
                            f"outside its scale (codes {codes}). They are coded above every "
                            f"point, so the comparison includes them as if they were the "
                            f"scale's top."
                        ),
                        "suggestion": (
                            f"Bound the comparison at the scale's top code by adding "
                            f"'and {read} <= {top[target]}', or name the points "
                            f"the condition means with 'in'."
                        ),
                    }
                )
        return issues

    @staticmethod
    def _self_assignment_issues(item: QuestionnaireItem) -> list[dict[str, Any]]:
        """A codeBlock statement that assigns a name or outcome to itself (#559).

        ``q_h1_building.outcome = q_h1_building.outcome`` changes nothing, yet
        reads like a derivation — a reader looks for the transformation that was
        meant to be there. Compared on the unparsed text so ``x = x`` and
        ``q.outcome = q.outcome`` both match and ``x = x + 0`` does not; the
        finding names a name or a dotted name only, and anything else (a
        subscript, which may hold the author's text) as what it is. A
        codeBlock that does not parse is ``unsafe_code``'s finding. Nested
        statements (inside an ``if`` or a loop) are walked too.
        """
        code = item.get("codeBlock")
        if not code:
            return []
        try:
            tree = ast.parse(code)
        except SyntaxError:
            return []
        item_id = item.get("id")
        issues = []
        for statement in ast.walk(tree):
            if not (isinstance(statement, ast.Assign) and len(statement.targets) == 1):
                continue
            stored = statement.targets[0]
            if ast.unparse(stored) != ast.unparse(statement.value):
                continue
            base: ast.AST = stored
            while isinstance(base, ast.Attribute):
                base = base.value
            target = f"'{ast.unparse(stored)}'" if isinstance(base, ast.Name) else "a subscripted value"
            issues.append(
                {
                    "item_id": item_id,
                    "severity": "warning",
                    "type": "self_assignment",
                    "message": (
                        f"The codeBlock of '{item_id}' assigns {target} to itself "
                        f"(line {statement.lineno}). The statement changes nothing, "
                        f"but reads as if it derived a value."
                    ),
                    "suggestion": (
                        f"Delete the statement, or write the transformation it was "
                        f"meant to apply to {target}."
                    ),
                }
            )
        return issues

    def _mandated_answer_issues(
        self, item: QuestionnaireItem, postconditions: list[Condition]
    ) -> list[dict[str, Any]]:
        """Postconditions that together admit exactly one answer of a choice control (#559).

        ``q_ssn_consent.outcome == 1`` on a Yes/No item is not validation: every
        respondent who answers No is held on the item and can only leave the
        interview, so the refusal the item exists to measure never becomes a
        row. Only LOCAL postconditions (ones that read nothing but the item's
        own outcome) are judged — a relational one depends on other answers, and
        admitting one value there can be a legitimate consistency rule. The
        local ones are intersected, since the respondent must satisfy every one
        (``!= 1`` and ``!= 2`` on a three-option Radio mandate 3 as surely as
        ``== 3`` does). ``postconditions`` is the block's plus the item's own.
        One warning per item.
        """
        domain = _choice_domain(item.get("input") or {})
        if len(domain) < 2:
            return []
        item_id = item.get("id")
        admitted = set(domain)
        narrowing: list[str] = []
        condition_tree = self.engine.static_builder.condition_tree
        for condition in postconditions:
            predicate = condition.get("predicate") or ""
            local = _admitted_outcomes(condition_tree(predicate), item_id, domain)
            if local is None or local >= admitted:
                continue
            admitted &= local
            narrowing.append(predicate)
        if len(admitted) == 1:
            (only,) = admitted
            predicate = " and ".join(narrowing)
            return [
                {
                    "item_id": item_id,
                    "severity": "warning",
                    "type": "mandated_answer_postcondition",
                    "message": (
                        f"The postcondition '{predicate}' on '{item_id}' admits only "
                        f"the answer {only} of {len(domain)}. A respondent who gives "
                        f"any other answer cannot move past the item, so that answer "
                        f"is never recorded."
                    ),
                    "suggestion": (
                        f"Accept every answer and route on it instead: gate the items "
                        f"that follow on '{item_id}.outcome == {only}', and close the "
                        f"other branch with a screen-out Comment, so the refusal is "
                        f"recorded as data."
                    ),
                }
            ]
        return []

    def _combinable_none_option_issues(
        self, item: QuestionnaireItem, postconditions: list[Condition], language: str | None
    ) -> list[dict[str, Any]]:
        """A Checkbox "none of the above" option that can be ticked beside others (#559).

        A Checkbox outcome is the sum of the ticked bits, so "No health
        insurance" plus a plan is a valid answer unless a postcondition refuses
        it, and a downstream gate reading ``!= 256`` then counts that respondent
        as insured and uninsured at once. Warns when some combination of the
        option with another bit passes every postcondition on the item. A
        postcondition this lint cannot evaluate (it reads another item, a
        variable or a call) silences it: the rule may already exclude the
        combination. ``postconditions`` is the block's plus the item's own, so a
        guard written on the block clears it too.
        """
        input_spec = item.get("input") or {}
        if input_spec.get("control") != "Checkbox":
            return []
        bits = label_keys(input_spec)
        if len(bits) < 2:
            return []
        raw_labels = input_spec.get("labels") or {}
        item_id = item.get("id")
        # Every postcondition must admit the combination, so judge their
        # conjunction; no postcondition at all admits everything.
        conjunction = self.engine.static_builder.condition_tree(
            " and ".join(f"({c.get('predicate') or 'True'})" for c in postconditions) or "True"
        )
        issues = []
        for bit in bits:
            label = str(raw_labels.get(bit, raw_labels.get(str(bit), "")))
            if not _denies_every_other_option(label, language):
                continue
            combinations = [bit | other for other in bits if other != bit]
            admitted = _admitted_outcomes(conjunction, item_id, combinations)
            if not admitted:
                continue
            issues.append(
                {
                    "item_id": item_id,
                    "severity": "warning",
                    "type": "combinable_none_option",
                    "message": (
                        f"Checkbox '{item_id}' offers {label!r} (bit {bit}), which "
                        f"denies the other options, yet it can be ticked together "
                        f"with them. An answer carrying both contradicts itself, and "
                        f"a gate on '{item_id}.outcome' reads it as both."
                    ),
                    "suggestion": (
                        f"Add a postcondition that refuses the combination, e.g. "
                        f"'({item_id}.outcome // {bit}) % 2 == 0 or "
                        f"{item_id}.outcome == {bit}', with a hint telling the "
                        f"respondent to untick the other options."
                    ),
                }
            )
        return issues

    def classify_item(self, item_id: str) -> dict[str, Any]:
        """
        Get classification for a specific item.

        Args:
            item_id: ID of the item to classify

        Returns:
            Classification result for the item
        """
        classifications = self.get_item_classifications()
        return classifications.get(
            item_id,
            {
                "precondition": {"status": "UNKNOWN"},
                "postcondition": {
                    "invariant": "UNKNOWN",
                    "vacuous": False,
                    "global": {"q_globally_true": False, "q_globally_false": False},
                },
            },
        )

    def generate_validation_graph(self, enable_z3_validation: bool = True) -> dict:
        """
        Generate positions-free structural IR with Z3 validation coloring.

        Builds the JSON IR and inlines per-item classifications onto the item
        entries directly. Layout is computed client-side in the QML Explorer
        React webview via ELK.js — the server never emits coordinates.

        Args:
            enable_z3_validation: Whether to inline Z3 classifications

        Returns:
            IR dict with top-level arrays (blocks, items, conditions, variables,
            edges) and metadata; items carry a `classification` field when
            ``enable_z3_validation=True``.
        """
        from askalot_qml.core.qml_diagram_ir import QMLDiagramIR

        diagram_generator = QMLDiagramIR(self.engine.topology, self.engine.static_builder, self.state)
        base_graph = diagram_generator.generate_base_graph()

        if enable_z3_validation:
            # Reuse cached classifications (lazy-loaded once, not re-computed)
            classifications = self.get_item_classifications()
            return diagram_generator.apply_validation_coloring(
                base_graph, classifications=classifications
            )
        return base_graph

    def generate_validation_report(self) -> str:
        """
        Generate comprehensive text validation report.

        Returns:
            Detailed text report of questionnaire validation
        """
        from askalot_qml.core.qml_diagram_ir import QMLDiagramIR

        diagram_generator = QMLDiagramIR(self.engine.topology, self.engine.static_builder, self.state)
        base_report = diagram_generator.generate_validation_report()

        # Add Z3 classification summary if available
        classifications = self.get_item_classifications()
        if classifications:
            lines = [base_report, "", "Z3 Validation Results:"]

            # Count classification types
            always_count = sum(
                1
                for c in classifications.values()
                if c.get("precondition", {}).get("status") == "ALWAYS"
            )
            conditional_count = sum(
                1
                for c in classifications.values()
                if c.get("precondition", {}).get("status") == "CONDITIONAL"
            )
            never_count = sum(
                1
                for c in classifications.values()
                if c.get("precondition", {}).get("status") == "NEVER"
            )

            tautological_count = sum(
                1
                for c in classifications.values()
                if c.get("postcondition", {}).get("invariant") == "TAUTOLOGICAL"
            )
            constraining_count = sum(
                1
                for c in classifications.values()
                if c.get("postcondition", {}).get("invariant") == "CONSTRAINING"
            )
            infeasible_count = sum(
                1
                for c in classifications.values()
                if c.get("postcondition", {}).get("invariant") == "INFEASIBLE"
            )

            # Count block pre/postcondition inheritance (R25 reads from
            # block objects directly — block conditions are no longer
            # copied onto items at load time).
            items_with_block_preconds = sum(
                len(self.state.get_items_by_block(block.get("id", "")))
                for block in self.state.get_blocks()
                if block.get("precondition")
            )
            items_with_block_postconds = sum(
                len(self.state.get_items_by_block(block.get("id", "")))
                for block in self.state.get_blocks()
                if block.get("postcondition")
            )

            lines.append("  Precondition Reachability:")
            lines.append(
                f"    Always: {always_count}, Conditional: {conditional_count}, Never: {never_count}"
            )
            if items_with_block_preconds:
                lines.append(
                    f"    ({items_with_block_preconds} items inherit block-level preconditions)"
                )
            lines.append("  Postcondition Effects:")
            lines.append(
                f"    Tautological: {tautological_count}, Constraining: {constraining_count}, Infeasible: {infeasible_count}"
            )
            if items_with_block_postconds:
                lines.append(
                    f"    ({items_with_block_postconds} items inherit block-level postconditions)"
                )

            # R12: relational vs local postcondition coverage — how many
            # item-level postconditions actually tie one answer to another
            # (relational) vs constrain a single answer in isolation (local).
            postcondition_records = self._get_postcondition_records()
            relational = sum(1 for r in postcondition_records if r["relational"])
            local = len(postcondition_records) - relational
            lines.append("  Postcondition Coverage:")
            lines.append(f"    Relational: {relational}, Local: {local}")

            # Highlight problematic items
            problematic_items = []
            for item_id, classification in classifications.items():
                precond_status = classification.get("precondition", {}).get("status", "UNKNOWN")
                postcond_invariant = classification.get("postcondition", {}).get(
                    "invariant", "UNKNOWN"
                )

                if precond_status == "NEVER":
                    problematic_items.append(f"{item_id} (never reachable)")
                elif postcond_invariant == "INFEASIBLE":
                    problematic_items.append(f"{item_id} (infeasible postcondition)")

            if problematic_items:
                lines.append("\n⚠️  Potential Issues:")
                for item in problematic_items[:5]:  # Show first 5
                    lines.append(f"    {item}")
                if len(problematic_items) > 5:
                    lines.append(f"    ... and {len(problematic_items) - 5} more")

            return "\n".join(lines)

        return base_report

    def get_quality_report(self, issues: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Compute the D2-D8 quality scorecard over this validation's artifacts.

        Thin delegate to :func:`askalot_qml.core.quality_metrics.compute_quality_report`
        — the scorecard is a *consumer* of validation artifacts, not a
        validation level, so the metric definitions live in their own module.
        Advisory only: nothing here feeds ``is_valid`` or the publish gate.

        Args:
            issues: Pre-computed ``to_issues()`` output. Callers that already
                have it (the publish gate computes it first) pass it to avoid a
                redundant second walk; ``None`` falls back to computing it here.
        """
        from askalot_qml.core.quality_metrics import compute_quality_report

        if issues is None:
            issues = self.to_issues()
        classifications = self.get_item_classifications()
        return compute_quality_report(
            state=self.state,
            topology=self.engine.topology,
            builder=self.engine.static_builder,
            # A part of the verdicts is no ground for a grade.
            classifications={} if _ITEM_VERDICTS in self._failed_checks else classifications,
            postcondition_records=self._get_postcondition_records(),
            issues=issues,
            hygiene_checked=_HYGIENE not in self._failed_checks,
        )

    def get_statistics(self) -> dict[str, Any]:
        """
        Get validation-specific statistics.

        Returns:
            Statistics about the questionnaire validation
        """
        stats = self.engine.get_statistics()

        # Add validation-specific information
        classifications = self.get_item_classifications()
        stats.update({"validation_mode": True, "z3_validation_available": bool(classifications)})

        if classifications:
            # Add classification statistics
            precond_stats = {}
            postcond_stats = {}

            for _item_id, classification in classifications.items():
                precond_status = classification.get("precondition", {}).get("status", "UNKNOWN")
                postcond_invariant = classification.get("postcondition", {}).get(
                    "invariant", "UNKNOWN"
                )

                precond_stats[precond_status] = precond_stats.get(precond_status, 0) + 1
                postcond_stats[postcond_invariant] = postcond_stats.get(postcond_invariant, 0) + 1

            # Count block pre/postcondition inheritance (R25 reads from
            # block objects directly). "Items inheriting" = items in any
            # block that declares a precondition/postcondition; "total
            # block predicates" = sum of block-level predicate lengths
            # multiplied by the number of items that inherit each one.
            items_with_block_preconditions = sum(
                len(self.state.get_items_by_block(block.get("id", "")))
                for block in self.state.get_blocks()
                if block.get("precondition")
            )
            total_block_preconditions = sum(
                len(self.state.get_items_by_block(block.get("id", "")))
                * len(block.get("precondition") or [])
                for block in self.state.get_blocks()
                if block.get("precondition")
            )
            items_with_block_postconditions = sum(
                len(self.state.get_items_by_block(block.get("id", "")))
                for block in self.state.get_blocks()
                if block.get("postcondition")
            )
            total_block_postconditions = sum(
                len(self.state.get_items_by_block(block.get("id", "")))
                * len(block.get("postcondition") or [])
                for block in self.state.get_blocks()
                if block.get("postcondition")
            )

            stats.update(
                {
                    "precondition_classification": precond_stats,
                    "postcondition_classification": postcond_stats,
                    "block_precondition_items": items_with_block_preconditions,
                    "block_preconditions_total": total_block_preconditions,
                    "block_postcondition_items": items_with_block_postconditions,
                    "block_postconditions_total": total_block_postconditions,
                }
            )

        # R12: relational vs local postcondition coverage. Independent of Z3
        # classification (it is a syntactic dependency count), so it is always
        # added — the Designer loop reads it alongside the consistency stats.
        postcondition_records = self._get_postcondition_records()
        relational = sum(1 for r in postcondition_records if r["relational"])
        stats.update(
            {
                "relational_postconditions": relational,
                "local_postconditions": len(postcondition_records) - relational,
            }
        )

        return stats

    def debug_dump(self) -> str:
        """Generate debug output for validation processor."""
        lines = []
        lines.append("=" * 60)
        lines.append("VALIDATION PROCESSOR DEBUG DUMP")
        lines.append("=" * 60)

        stats = self.get_statistics()
        lines.append("\nValidation Summary:")
        lines.append(f"  Z3 validation available: {stats['z3_validation_available']}")
        lines.append(f"  Has cycles: {self.engine.has_cycles()}")

        if stats.get("precondition_classification"):
            lines.append("\nPrecondition Classification:")
            for status, count in stats["precondition_classification"].items():
                lines.append(f"    {status}: {count}")

        if stats.get("postcondition_classification"):
            lines.append("\nPostcondition Classification:")
            for invariant, count in stats["postcondition_classification"].items():
                lines.append(f"    {invariant}: {count}")

        # Include engine debug info
        lines.append("\n" + self.engine.debug_dump())

        return "\n".join(lines)

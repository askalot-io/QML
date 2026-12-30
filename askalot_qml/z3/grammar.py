"""
The closed grammars the static validator verifies: of conditions
(``outside_grammar``) and of codeInit / codeBlock code (``outside_code_grammar``).

A precondition or postcondition (an item's or a block's) is modelled in Z3 only
when it is built from these forms:

- reads: ``X.outcome``, an answer subscripted by literal indices (a
  QuestionGroup's or MatrixQuestion's cell, ``g.outcome[i]``,
  ``m.outcome[j][k]``), a Range end (``.low`` / ``.high``) of a Range answer or
  of a cell of one, and a variable (a name that is no item's id);
- whole-number literals (a negated one included);
- ``==``, ``!=``, ``<``, ``<=``, ``>``, ``>=``, chained or not, and ``in`` /
  ``not in`` a literal list or tuple of whole numbers (alone, never in a chain),
  each as a condition only, never as a number;
- ``and``, ``or``, ``not``, and unary minus;
- a None test on ``X.outcome`` (``is None``, ``is not None``, ``== None``,
  ``!= None``), alone, guarding every other read of ``X.outcome`` and every
  variable read (each sits in a later operand of an ``and`` holding
  ``X is not None`` or an ``or`` holding ``X is None``); on a Textarea, only
  in a condition that reads no variable; and a None test on a cell, alone;
- a Textarea's answer only in a None test, a truth test (an operand of
  ``and`` / ``or`` / ``not``), or compared with a whole-number literal;
- ``+``, ``-``, ``*``; ``//`` and ``%`` by a positive whole-number literal; ``&``
  by a non-negative literal mask, or between two Checkbox answers. The ticks
  of a Checkbox are counted with these alone:
  ``(x & 1) + (x & 2) // 2 + (x & 4) // 4 <= 2``;
- a whole-number literal to the power of an answer with few known values
  (``2 ** n.outcome``, the mask of the first n keys of a Roster is one less;
  ``exponent_values``), which the lowering writes out as one case per value.

A chain of comparisons holds only ``==``, ``!=`` and orderings, so every
clause of it lowers and a read that raises on ``None`` in it raises at a
clause the lowering can place (``StaticBuilder._place_raises``).

A fold is judged as what it stands for: ``sum([...])``, ``all([...])``,
``any([...])`` and ``len(set([...])) == N`` over N values are unfolded before the
condition is judged (``predicate_ast.parse_condition``, #3004), so this grammar
meets their ``+``, ``and``, ``or`` and ``!=``. A fold that cannot be unfolded is
still a call here, and one over more than ``MAX_UNFOLDED_VALUES`` values is
named as such (``FOLD_TOO_LONG``).

Anything else (a string literal or any comparison of text, a number that is not
whole, a call, a ternary, a comprehension, another container, a boolean
literal, a chain holding ``in`` or a None test, a None test on a variable, a
text answer in arithmetic or subscripted, ``&`` by a negative number or on
other answers, a Range end of an answer that is not a Range, a comparison of
any kind or ``and`` / ``or`` / ``not`` used as a number (an operand of
arithmetic, of unary minus or of another comparison:
``((x & 1) != 0) + ((x & 2) != 0) <= 1``), an item read without
``.outcome`` (the runtime compares the item itself, which no number stands
for), a lambda, a walrus, another operator) is outside the grammar.
The builder judges each condition here before lowering it, and a condition
outside is left out of every formula whole and reported as a skipped condition
naming the construct, so the lowering only ever meets the forms above. The publish gate still passes it: the
interview checks it at runtime.

The judgement is syntactic, given the item ids and which items are Textareas,
Checkboxes and Ranges. A form inside the grammar can still be one the lowering
refuses for its item's kind (a whole MatrixQuestion answer read as a number, a
positional Range read, a None test on a cell where the model holds no
unanswered choice for it or on an index the group or matrix does not hold, a
Checkbox some code writes in an ``&``, a power by an answer some code writes); the lowering reports those itself,
named by their cause, and any other condition the grammar admits that does not
lower as "a form the static validator could not model"
(``StaticBuilder._record_unlowered``), so none is left out silently. A
condition inside the grammar is left out whole, too, when it reads a variable
version or an answer that code leaves outside the verified whole-number forms
(text, ``None``, a list, a sandbox name): no Int stands for such a value, and
the condition is reported as an inexact one naming what it read
(``StaticBuilder._unverified_condition_reads``).

The library templates' conditions all lie inside this grammar, as measured by
``scripts/dev/qml_verdict_snapshot.py census``; the integration oracle
``tests/integration/test_unverified_constructs.py`` holds the verified and
unverified condition forms end to end.

codeInit and codeBlock code is modelled only statement by statement inside
the code grammar:

- statements: an assignment to a variable (no item's id, no name the sandbox
  binds), chained or not; ``+=``, ``-=``, ``*=``, and ``//=`` / ``%=`` by a
  positive whole-number literal, on a variable; a store of a number into a
  scalar item's ``X.outcome`` or into one cell of a MatrixQuestion, neither
  a Range; ``if`` / ``elif`` / ``else`` whose test is a condition of this
  grammar; ``pass``;
- numbers: whole-number literals, variables, one whole number of an answer
  (a scalar's ``X.outcome``, a MatrixQuestion's cell by two literal indices,
  then ``.low`` / ``.high`` iff X is a Range), ``+``, ``-``, ``*``, ``//`` and
  ``%`` by a positive whole-number literal, ``**`` as in a condition, unary
  minus, a ternary,
  ``abs(x)``, ``int(<condition>)``, and ``sum()`` over listed numbers or over
  a list comprehension on ``range()`` of one or two whole-number literals (no
  step); every call takes one positional argument, and none is a call of a
  name some code of the questionnaire binds (``abs = 0``);
- conditions, as the test of an ``if`` or of a ternary and inside ``int()``:
  the comparisons, ``in`` and None tests of the condition grammar, and
  ``and`` / ``or`` / ``not``.

Everything else is outside: any other statement (a loop, ``match``, ``try``,
``with``, a definition, ``del``, an annotated assignment, an expression
statement), tuple unpacking, a walrus, any other call or argument form, a
comprehension anywhere else, a generator expression (its body runs in a scope
the sandbox gives no variable), any other ``**``, ``&``, text, ``None``, a boolean, a
container, a truth value stored as a number, a Textarea's answer, one answer
of a QuestionGroup (the codeBlock lowering holds none), a row or a whole list
of an answer (a mutable object a later statement may write through), an item
or a sandbox name read as a value, and any store other than those above
(through an alias, into an attribute or a subscript, an update of an answer,
into a Range answer, which the runtime may refuse, into one answer of a
QuestionGroup). The builder judges each statement here before lowering it
(``StaticBuilder._code_outside``): one outside gets no formula of any kind,
every name it may bind is unverified by the construct's name, and so is every
item whose id it names other than to read its answer's value (one whole
number of it, or a Textarea's text: a read changes no answer), and it may
stop its unit, so nothing after it certainly ran.
``tests/unit/z3/test_grammar.py`` pins the grammar form by form, and the
oracle's ``VERIFIED`` / ``UNVERIFIED`` lists hold it end to end.
"""

from __future__ import annotations

import ast
from collections.abc import Collection, Mapping
from typing import Any

from askalot_qml.predicate_ast import (
    MAX_UNFOLDED_VALUES,
    NONE_TEST_OPS,
    is_none_literal,
    name_reads,
    none_guarded_outcomes,
    none_test_of,
    outcome_reads,
    outcome_ref_name,
    range_steps,
)

#: How a fold, and a codeBlock's comprehension, longer than the validator
#: writes out is named to an author.
FOLD_TOO_LONG = f"a fold over more than {MAX_UNFOLDED_VALUES} values"
COMPREHENSION_TOO_LONG = f"a comprehension over more than {MAX_UNFOLDED_VALUES} values"

#: How many values an exponent may take, and the largest one: each value is one
#: case of the lowered power, holding the power itself.
MAX_EXPONENT_VALUES = 16
MAX_EXPONENT = 64

#: The largest base of such a power, by magnitude: Python refuses to write out a
#: number of more than 4,300 digits, which the solver's constants need.
MAX_POWER_BASE = 2**32

#: The operators a chain of more than one comparison may hold.
_CHAINABLE = (ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE)

#: Operators that lower without any condition on their operands.
_ARITHMETIC = (ast.Add, ast.Sub, ast.Mult)

#: How a binary operator outside the grammar is named to an author.
_OPERATOR_SYMBOLS: dict[type[ast.operator], str] = {
    ast.Pow: "**",
    ast.Div: "/",
    ast.BitOr: "|",
    ast.BitXor: "^",
    ast.LShift: "<<",
    ast.RShift: ">>",
    ast.MatMult: "@",
}

#: How a truth value used as a number is named to an author: a comparison, and
#: a junction, which holds no comparison an author could look for.
COMPARISON_AS_NUMBER = "a comparison used as a number"
JUNCTION_AS_NUMBER = "'and', 'or' or 'not' used as a number"

#: How a bare item name is named to an author, as the codeBlock lowering names
#: one (``StaticBuilder._unlowered_value``).
ITEM_WITHOUT_OUTCOME = "an item read without '.outcome'"

_CONTAINER_NAMES: dict[type[ast.AST], str] = {
    ast.List: "a list",
    ast.Tuple: "a tuple",
    ast.Set: "a set",
    ast.Dict: "a dict",
}


def exponent_values(item: Mapping[str, Any]) -> tuple[int, ...]:
    """The values the answer of ``item`` may take where a power by it is
    written out case by case (#3090): a Radio's or Dropdown's codes, or every
    whole number between an Editbox's or Slider's bounds. Empty for any other
    item, and where the values are not known, more than
    ``MAX_EXPONENT_VALUES``, negative (the power is then a fraction) or above
    ``MAX_EXPONENT``."""
    # Imported here: ``askalot_qml.core`` imports the engine, which imports this package.
    from askalot_qml.core.controls import answer_codes

    given = item.get("input") or {}
    if item.get("kind") != "Question":
        return ()
    values: Collection[int] = ()
    if given.get("control") in ("Radio", "Dropdown"):
        values = answer_codes(given)
    elif given.get("control") in ("Editbox", "Slider"):
        low, high = given.get("min"), given.get("max")
        # Judged by its bounds first: ``len()`` of a range past ``sys.maxsize`` raises.
        if type(low) is int and type(high) is int and 0 <= low and high <= MAX_EXPONENT:
            values = range(low, high + 1)
    if not 0 < len(values) <= MAX_EXPONENT_VALUES or min(values) < 0 or max(values) > MAX_EXPONENT:
        return ()
    return tuple(values)


def power_base(node: ast.AST) -> int | None:
    """The base of a power that is written out: a whole-number literal, a
    negated one included, of at most ``MAX_POWER_BASE``; else ``None``."""
    base = _int_literal(node)
    return base if base is not None and abs(base) <= MAX_POWER_BASE else None


def outside_grammar(
    tree: ast.AST,
    *,
    items: Collection[str],
    textareas: Collection[str],
    checkboxes: Collection[str],
    ranges: Collection[str],
    exponents: Collection[str] = (),
) -> str | None:
    """The first construct of a parsed condition outside the verified grammar,
    named for an author ("a text comparison", "a call (sum)", "a ternary"), or
    ``None`` when the whole condition is inside it.

    ``tree`` is ``ast.parse(predicate, mode="eval")`` or its body; ``items``
    are the ids of every item of the questionnaire, and ``textareas``,
    ``checkboxes`` and ``ranges`` those of its Textarea, Checkbox and Range
    items, ``exponents`` those a power may be raised to (``exponent_values``;
    with none given, every power is outside). Constructs are met in reading order (a node before its operands,
    left to right); the None-test placement rule is judged last, over the
    whole condition.
    """
    root = tree.body if isinstance(tree, ast.Expression) else tree
    textareas = frozenset(textareas)
    judge = _Judge(frozenset(items), textareas, frozenset(checkboxes), frozenset(ranges), frozenset(exponents))
    return judge.first(root) or _unguarded_none_test(root, textareas)


class _Judge:
    """One walk over a condition against the grammar."""

    def __init__(
        self,
        items: frozenset[str],
        textareas: frozenset[str],
        checkboxes: frozenset[str],
        ranges: frozenset[str],
        exponents: frozenset[str],
    ) -> None:
        self.items = items
        self.textareas = textareas
        self.checkboxes = checkboxes
        self.ranges = ranges
        self.exponents = exponents

    def first(self, node: ast.AST) -> str | None:
        """The first out-of-grammar construct at or under ``node``."""
        if isinstance(node, ast.BoolOp):
            return self._first_of(node.values)
        if isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.USub) and self._text(node.operand):
                return "a text answer in arithmetic"
            if isinstance(node.op, ast.Not):
                return self.first(node.operand)
            if isinstance(node.op, ast.USub):
                return self._number(node.operand)
            return (
                f"the operator '{'~' if isinstance(node.op, ast.Invert) else '+'}' on one operand"
            )
        if isinstance(node, ast.Compare):
            return self._compare(node)
        if isinstance(node, ast.BinOp):
            return self._binary(node)
        if isinstance(node, ast.Name):
            # An item's id names the item itself (``q != q.outcome`` compares
            # the item with its answer); any other name is a variable.
            return ITEM_WITHOUT_OUTCOME if node.id in self.items else None
        if isinstance(node, ast.Attribute):
            return self._attribute(node)
        if isinstance(node, ast.Subscript):
            if not _answer_cell(node):
                return "a subscript other than a literal index into an answer"
            return "a subscript of a text answer" if self._text(_cell_answer(node)) else None
        if isinstance(node, ast.Constant):
            return _constant(node)
        if isinstance(node, ast.JoinedStr):
            return "a string literal"
        if isinstance(node, ast.Call):
            return f"a call ({call_name(node)})"
        if isinstance(node, ast.IfExp):
            return "a ternary"
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            return "a comprehension"
        if isinstance(node, ast.Lambda):
            return "a lambda"
        if isinstance(node, ast.NamedExpr):
            return "a walrus"
        if type(node) in _CONTAINER_NAMES:
            return _CONTAINER_NAMES[type(node)]
        return f"an unsupported expression ({type(node).__name__})"

    def _first_of(self, nodes: list[ast.expr]) -> str | None:
        for node in nodes:
            found = self.first(node)
            if found is not None:
                return found
        return None

    def _number(self, node: ast.AST) -> str | None:
        """The first out-of-grammar construct of ``node`` read as a number (an
        operand of arithmetic, of unary minus or of a comparison). Nothing
        that answers a truth value is a number here, though Python reads
        ``True`` as 1: a comparison of any kind (single, chained, ``in``, a
        None test) and ``and`` / ``or`` / ``not`` stand as conditions only."""
        if isinstance(node, ast.BoolOp) or (isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not)):
            return JUNCTION_AS_NUMBER
        if isinstance(node, ast.Compare):
            return COMPARISON_AS_NUMBER
        return self.first(node)

    def _numbers(self, nodes: list[ast.expr]) -> str | None:
        for node in nodes:
            found = self._number(node)
            if found is not None:
                return found
        return None

    def _compare(self, node: ast.Compare) -> str | None:
        operands = [node.left, *node.comparators]
        if self._compares_text(operands):
            return "a text comparison"
        if len(node.ops) > 1 and (
            not all(isinstance(op, _CHAINABLE) for op in node.ops)
            or any(is_none_literal(operand) for operand in operands)
        ):
            return "a chained comparison holding 'in', 'not in' or a None test"
        for index, op in enumerate(node.ops):
            left, right = operands[index], operands[index + 1]
            if isinstance(op, NONE_TEST_OPS) and (is_none_literal(left) or is_none_literal(right)):
                tested = right if is_none_literal(left) else left
                if isinstance(tested, ast.Name):
                    return ITEM_WITHOUT_OUTCOME if tested.id in self.items else "a None test on a variable"
                if outcome_ref_name(tested) is None and not isinstance(tested, ast.Subscript):
                    return "a None test on something other than an answer or a cell"
                continue
            if isinstance(op, (ast.Is, ast.IsNot)):
                return "'is' with something other than None"
            if is_none_literal(left) or is_none_literal(right):
                return "None outside a None test"
            if isinstance(op, (ast.In, ast.NotIn)) and not _whole_number_literals(right):
                return "'in' a container other than a literal list or tuple of whole numbers"
        return self._numbers(
            [
                operand
                for index, operand in enumerate(operands)
                if not is_none_literal(operand)
                and not (index > 0 and isinstance(node.ops[index - 1], (ast.In, ast.NotIn)))
            ]
        )

    def _compares_text(self, operands: list[ast.expr]) -> bool:
        """A string literal among the operands (or in an ``in`` container),
        or a Textarea's answer beside an operand that is not a whole-number
        literal. A None test is not a comparison of text."""
        for index, operand in enumerate(operands):
            if _holds_text(operand):
                return True
            if outcome_ref_name(operand) in self.textareas:
                neighbours = operands[max(index - 1, 0) : index] + operands[index + 1 : index + 2]
                if not all(is_none_literal(other) or _numeric(other) for other in neighbours):
                    return True
        return False

    def _text(self, node: ast.AST) -> bool:
        """A Textarea's answer (``t.outcome``)."""
        return outcome_ref_name(node) in self.textareas

    def _binary(self, node: ast.BinOp) -> str | None:
        if self._text(node.left) or self._text(node.right):
            return "a text answer in arithmetic"
        if isinstance(node.op, _ARITHMETIC):
            return self._numbers([node.left, node.right])
        if isinstance(node.op, (ast.FloorDiv, ast.Mod)):
            divisor = _int_literal(node.right)
            if divisor is None or divisor <= 0:
                symbol = "//" if isinstance(node.op, ast.FloorDiv) else "%"
                return f"'{symbol}' by something other than a positive whole-number literal"
            return self._number(node.left)
        if isinstance(node.op, ast.BitAnd):
            masks = [mask for side in (node.left, node.right) if (mask := _int_literal(side)) is not None]
            if any(mask < 0 for mask in masks):
                return "'&' by a negative number"
            masked = bool(masks)
            checkboxes = all(
                outcome_ref_name(side) in self.checkboxes for side in (node.left, node.right)
            )
            if not (masked or checkboxes):
                return "'&' on something other than Checkbox answers or a literal mask"
            return self._numbers([node.left, node.right])
        if (
            isinstance(node.op, ast.Pow)
            and power_base(node.left) is not None
            and outcome_ref_name(node.right) in self.exponents
        ):
            return None
        return f"the operator '{_OPERATOR_SYMBOLS.get(type(node.op), type(node.op).__name__)}'"

    def _attribute(self, node: ast.Attribute) -> str | None:
        if node.attr == "outcome" and isinstance(node.value, ast.Name):
            return None
        if node.attr in ("low", "high"):
            base = node.value
            if isinstance(base, ast.Subscript) and _answer_cell(base):
                base = _cell_answer(base)
            owner = outcome_ref_name(base)
            if owner is not None:
                return None if owner in self.ranges else f"'.{node.attr}' of an answer that is not a Range"
        return f"an attribute (.{node.attr})"


#: How each statement outside the code grammar is named to an author.
_STATEMENT_NAMES: dict[type[ast.stmt], str] = {
    ast.For: "a for loop",
    ast.AsyncFor: "a for loop",
    ast.While: "a while loop",
    ast.With: "a with block",
    ast.AsyncWith: "a with block",
    ast.Try: "a try block",
    ast.TryStar: "a try block",
    ast.Match: "a match statement",
    ast.FunctionDef: "a function definition",
    ast.AsyncFunctionDef: "a function definition",
    ast.ClassDef: "a class definition",
    ast.AnnAssign: "an annotated assignment",
    ast.Delete: "a del statement",
    ast.Global: "a global statement",
    ast.Nonlocal: "a nonlocal statement",
    ast.Assert: "an assert statement",
    ast.Raise: "a raise statement",
    ast.Return: "a return statement",
    ast.Break: "a break statement",
    ast.Continue: "a continue statement",
}

#: How each augmented operator outside the code grammar is named to an author.
_UPDATE_SYMBOLS: dict[type[ast.operator], str] = {
    ast.Add: "+=",
    ast.Sub: "-=",
    ast.Mult: "*=",
    ast.FloorDiv: "//=",
    ast.Mod: "%=",
    ast.Pow: "**=",
    ast.Div: "/=",
    ast.BitAnd: "&=",
    ast.BitOr: "|=",
    ast.BitXor: "^=",
    ast.LShift: "<<=",
    ast.RShift: ">>=",
    ast.MatMult: "@=",
}

#: How code values outside the code grammar are named to an author, as the
#: ``inexact_condition`` warning of a condition reading one names them.
TEXT_VALUE = "a text value"
NONE_VALUE = "a value that may be None"
TUPLE_UNPACKING = "tuple unpacking"
WALRUS = "an assignment expression (:=)"


def outside_code_grammar(
    tree: ast.AST,
    *,
    items: Collection[str],
    textareas: Collection[str],
    checkboxes: Collection[str],
    ranges: Collection[str],
    cells: Mapping[str, int],
    reserved: Collection[str],
    rebound: Collection[str],
    exponents: Collection[str] = (),
) -> str | None:
    """The first construct of parsed codeInit or codeBlock code outside the
    verified statement grammar, named for an author ("a for loop", "len()",
    "a text value", "tuple unpacking"), or ``None`` when all of it is inside.

    ``tree`` is ``ast.parse(code)``, one statement of it (an ``if`` with its
    branches), or one expression judged as a value (an ``if`` test);
    ``items``, ``textareas``, ``checkboxes``, ``ranges`` and ``exponents`` are as for
    ``outside_grammar``; ``cells`` gives, for each item whose answer is a
    list, how many literal indices reach one answer of it (1 for a
    QuestionGroup, 2 for a MatrixQuestion); ``reserved`` are the names the
    sandbox binds (its builtins and modules), which no assignment may take
    and no value may read; ``rebound`` are those of them some code of the
    questionnaire binds in any form all the same (``abs = 0``, a parameter, a
    loop variable), whose calls are then no call of the built-in. The name is a
    category and never quotes the code: a call is named by its dotted name
    (``call_name``), a string literal as "a text value".
    """
    judge = _CodeJudge(
        frozenset(items), frozenset(textareas), frozenset(checkboxes), frozenset(ranges), frozenset(exponents),
        cells, frozenset(reserved), frozenset(rebound),
    )
    if isinstance(tree, ast.Module):
        return judge.statements(tree.body)
    if isinstance(tree, ast.stmt):
        return judge.statement(tree)
    return judge.first(tree.body if isinstance(tree, ast.Expression) else tree)


class _CodeJudge(_Judge):
    """One walk over codeInit or codeBlock code against the statement grammar.

    A stored value is a number, judged as an operand of a condition is
    (``_Judge._number``: a comparison or ``and`` / ``or`` / ``not`` is no
    number), with what only code may hold: a ternary, ``abs()``,
    ``int(<condition>)`` and ``sum()`` over listed values or a comprehension
    on ``range()`` of literals, each with positional arguments only. A
    condition stands as the test of an ``if`` or of a ternary and inside
    ``int()``. An answer is read one whole number at a time:
    a scalar's ``X.outcome``, one answer of a QuestionGroup or one cell of a
    MatrixQuestion by literal indices, a Range's ``.low`` / ``.high``; a row
    or a whole list is a mutable object a later statement may write through.
    What only a condition may hold is outside: a Textarea's answer in any
    place, ``&``, and a name the sandbox binds."""

    def __init__(
        self,
        items: frozenset[str],
        textareas: frozenset[str],
        checkboxes: frozenset[str],
        ranges: frozenset[str],
        exponents: frozenset[str],
        cells: Mapping[str, int],
        reserved: frozenset[str],
        rebound: frozenset[str],
    ) -> None:
        super().__init__(items, textareas, checkboxes, ranges, exponents)
        self.cells = cells
        self.reserved = reserved
        self.rebound = rebound
        # The variables of the comprehensions around the node being judged.
        self._locals: tuple[str, ...] = ()
        # How many times those comprehensions repeat it.
        self._repeats = 1

    def statements(self, nodes: list[ast.stmt]) -> str | None:
        for node in nodes:
            found = self.statement(node)
            if found is not None:
                return found
        return None

    def statement(self, node: ast.stmt) -> str | None:
        """The first out-of-grammar construct of one statement."""
        if isinstance(node, ast.Pass):
            return None
        if isinstance(node, ast.If):
            return self.first(node.test) or self.statements(node.body) or self.statements(node.orelse)
        if isinstance(node, ast.Assign):
            for target in node.targets:
                found = self._store(target, node.value)
                if found is not None:
                    return found
            return None
        if isinstance(node, ast.AugAssign):
            return self._update(node)
        if isinstance(node, ast.Expr):
            if isinstance(node.value, ast.Call):
                return f"{call_name(node.value)}()"
            return "an expression used as a statement"
        return _STATEMENT_NAMES.get(type(node), f"a {type(node).__name__} statement")

    def _store(self, target: ast.expr, value: ast.expr) -> str | None:
        """One target of an assignment with the value it takes: a variable or
        a scalar answer takes a number of the grammar, and so does one cell
        of a MatrixQuestion that is no Range."""
        if isinstance(target, ast.Name):
            return self._variable(target.id) or self._number(value)
        if isinstance(target, (ast.Tuple, ast.List, ast.Starred)):
            return TUPLE_UNPACKING
        depth, inner = 0, target
        while isinstance(inner, ast.Subscript) and _int_literal(inner.slice) is not None:
            depth, inner = depth + 1, inner.value
        owner = outcome_ref_name(inner)
        if owner is None:
            if isinstance(target, ast.Subscript):
                return "a store into a subscript other than a cell of an answer"
            return "a store into an attribute other than an item's '.outcome'"
        if owner not in self.items:
            return "a store through something other than an item"
        if owner in self.textareas:
            return "a store into a text answer"
        if depth != self.cells.get(owner, 0):
            return "a row or a whole list stored into an answer"
        if depth == 1:
            return "a store into one answer of a QuestionGroup"
        if owner in self.ranges:
            # The runtime refuses a pair that is no list or whose ends are out
            # of order, where no model follows it.
            return "a store into a Range answer"
        return self._number(value)

    def _variable(self, name: str) -> str | None:
        """Why ``name`` is no variable an assignment may bind."""
        if name in self.items:
            return "an assignment to an item's name"
        if name in self.reserved:
            return "an assignment to a name the sandbox binds"
        return None

    def _update(self, node: ast.AugAssign) -> str | None:
        symbol = _UPDATE_SYMBOLS.get(type(node.op), type(node.op).__name__)
        if not isinstance(node.target, ast.Name):
            return f"'{symbol}' on something other than a variable"
        found = self._variable(node.target.id)
        if found is not None:
            return found
        if isinstance(node.op, (ast.FloorDiv, ast.Mod)):
            divisor = _int_literal(node.value)
            if divisor is None or divisor <= 0:
                return f"'{symbol}' by something other than a positive whole-number literal"
            return None
        if not isinstance(node.op, _ARITHMETIC):
            return f"the '{symbol}' update"
        return self._number(node.value)

    def first(self, node: ast.AST) -> str | None:
        if isinstance(node, ast.Name):
            if node.id in self._locals:
                return None
            if node.id in self.items:
                return ITEM_WITHOUT_OUTCOME
            return "a name the sandbox binds used as a value" if node.id in self.reserved else None
        if isinstance(node, ast.Constant) and (node.value is None or isinstance(node.value, str)):
            return NONE_VALUE if node.value is None else TEXT_VALUE
        if isinstance(node, ast.JoinedStr):
            return TEXT_VALUE
        if isinstance(node, ast.NamedExpr):
            return WALRUS
        if isinstance(node, ast.IfExp):
            return self.first(node.test) or self._numbers([node.body, node.orelse])
        if isinstance(node, ast.Call):
            return self._call(node)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitAnd):
            return "the operator '&'"
        if isinstance(node, (ast.Attribute, ast.Subscript)):
            return self._answer(node)
        return super().first(node)

    def _answer(self, node: ast.Attribute | ast.Subscript) -> str | None:
        """An attribute or a subscript as one whole number of an item's
        answer: ``X.outcome`` under as many literal indices as reach one
        answer of X (``cells``), then ``.low`` / ``.high`` iff X is a Range."""
        end = isinstance(node, ast.Attribute) and node.attr in ("low", "high")
        depth, inner = 0, node.value if end else node
        while isinstance(inner, ast.Subscript):
            if _int_literal(inner.slice) is None:
                return "a subscript other than a literal index into an answer"
            depth, inner = depth + 1, inner.value
        owner = outcome_ref_name(inner)
        if owner is None or owner in self._locals or owner not in self.items:
            base: ast.AST = inner
            while isinstance(base, (ast.Attribute, ast.Subscript)):
                base = base.value
            if isinstance(inner, ast.Attribute) and isinstance(base, ast.Name) and base.id in self.items:
                return f"an attribute (.{inner.attr})"
            return "an attribute or a subscript of something other than an item"
        if owner in self.textareas:
            return "a text answer"
        if depth != self.cells.get(owner, 0):
            if depth < self.cells.get(owner, 0):
                return "a row or the whole list of an answer"
            return "a subscript of an answer that holds no list"
        if depth == 1:
            # The codeBlock lowering holds no QuestionGroup answer.
            return "one answer of a QuestionGroup"
        if end and owner not in self.ranges:
            return f"'.{node.attr}' of an answer that is not a Range"
        if owner in self.ranges and not end:
            return "a Range answer read other than by '.low' or '.high'"
        return None

    def _compare(self, node: ast.Compare) -> str | None:
        if any(_holds_text(operand) for operand in [node.left, *node.comparators]):
            return TEXT_VALUE
        return super()._compare(node)

    def _call(self, node: ast.Call) -> str | None:
        """``abs(x)``, ``int(<condition>)`` and ``sum(...)`` over listed values
        or a comprehension on ``range()`` of literals; any other call, and any
        keyword or starred argument, is outside."""
        name = f"{call_name(node)}()"
        if not (isinstance(node.func, ast.Name) and node.func.id in ("abs", "int", "sum")):
            return name
        if node.func.id in self.rebound:
            return f"{name}, a name some code binds"
        if node.keywords or len(node.args) != 1 or isinstance(node.args[0], ast.Starred):
            return f"{name} with anything but one positional argument"
        argument = node.args[0]
        if node.func.id == "abs":
            return self._number(argument)
        if node.func.id == "int":
            if not _is_condition(argument):
                return "int() of something other than a comparison"
            return self.first(argument)
        if isinstance(argument, (ast.List, ast.Tuple)):
            return self._numbers(argument.elts)
        if isinstance(argument, ast.ListComp):
            return self._comprehension(argument)
        if isinstance(argument, ast.GeneratorExp):
            # Its body runs in a scope of its own, where the sandbox gives it
            # no variable of the code around it.
            return "a generator expression"
        return "sum() of something other than listed values or a list comprehension"

    def _comprehension(self, node: ast.ListComp) -> str | None:
        """A list comprehension ``sum()`` unrolls, ``range`` being the
        built-in (``rebound``): each ``for`` binds one name (no
        item's id, none the sandbox binds) over ``range()`` of a whole-number
        literal stop that is not negative, or of a literal start and stop, with
        no step and no ``if``: the forms ``StaticBuilder._resolve_range_call``
        resolves. All ``for`` parts together, times those of the comprehensions
        around it, take at most ``MAX_UNFOLDED_VALUES`` steps (#2765): each is one
        Z3 term, built before any solver bound applies."""
        names: list[str] = []
        repeats = self._repeats
        for generator in node.generators:
            target, source = generator.target, generator.iter
            if (
                "range" in self.rebound
                or generator.is_async
                or generator.ifs
                or not isinstance(target, ast.Name)
                or target.id in self.items
                or target.id in self.reserved
                or not (
                    isinstance(source, ast.Call)
                    and isinstance(source.func, ast.Name)
                    and source.func.id == "range"
                    and not source.keywords
                    and 1 <= len(source.args) <= 2
                    and all(_int_literal(argument) is not None for argument in source.args)
                    and (len(source.args) == 2 or (_int_literal(source.args[0]) or 0) >= 0)
                )
            ):
                return "a comprehension"
            names.append(target.id)
            steps = range_steps([_int_literal(argument) for argument in source.args])
            # A part with no step still leaves the others to be walked.
            if max(steps, 1) * repeats > MAX_UNFOLDED_VALUES:
                return COMPREHENSION_TOO_LONG
            repeats *= max(steps, 1)
        outer = self._locals, self._repeats
        self._locals, self._repeats = (*self._locals, *names), repeats
        try:
            return self._number(node.elt)
        finally:
            self._locals, self._repeats = outer


def _is_condition(node: ast.AST) -> bool:
    """A comparison, or ``and`` / ``or`` / ``not`` over comparisons: what
    answers a truth value in Python too (``a or 1`` answers an operand)."""
    if isinstance(node, ast.Compare):
        return True
    if isinstance(node, ast.BoolOp):
        return all(_is_condition(value) for value in node.values)
    return isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not)


def _unguarded_none_test(tree: ast.AST, textareas: frozenset[str]) -> str | None:
    """A None test on ``X.outcome`` the lowering cannot model, named by why.

    The lowering models X's test only when it guards every other read of
    X's answer and every variable read (``none_guarded_outcomes``: each sits
    in a later operand of an ``and`` holding ``X is not None`` or an ``or``
    holding ``X is None``), and a Textarea's test only in a condition that
    reads no variable (a variable may hold the text). An unguarded read placed
    before the test, in source order, names the test as coming after it;
    otherwise the test does not guard a read after it.
    """
    tests: dict[str, list[tuple[int, int]]] = {}
    operands: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare) and (found := none_test_of(node)) is not None:
            read = node.comparators[0] if is_none_literal(node.left) else node.left
            tests.setdefault(found[0], []).append(_place(read))
            operands.add(id(read))
    if not tests:
        return None
    reads_variables = bool(name_reads(tree) - outcome_reads(tree))
    guarded = none_guarded_outcomes(tree)
    variable_reads = [_place(node) for node in _variable_reads(tree)]
    for owner, places in tests.items():
        if owner in guarded:
            if owner in textareas and reads_variables:
                return "a None test on a text answer in a condition reading a variable"
            continue
        first_test = min(places)
        answer_reads = [
            _place(node)
            for node in ast.walk(tree)
            if outcome_ref_name(node) == owner and id(node) not in operands
        ]
        if any(place < first_test for place in answer_reads):
            return "a None test after another read of the same answer"
        if any(place < first_test for place in variable_reads):
            return "a None test after a variable read"
        return "a None test that does not guard the reads after it"
    return None


def _place(node: ast.AST) -> tuple[int, int]:
    return node.lineno, node.col_offset


def _variable_reads(tree: ast.AST) -> list[ast.Name]:
    """The variables a condition loads: names that are not an answer's
    ``X.outcome`` base (calls are outside the grammar already)."""
    bases = {id(node.value) for node in ast.walk(tree) if outcome_ref_name(node) is not None}
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and id(node) not in bases
    ]


def _answer_cell(node: ast.Subscript) -> bool:
    """A chain of literal-index subscripts of an answer (``g.outcome[i]``,
    ``m.outcome[j][k]``). Which depth an item's kind holds is the lowering's
    to judge: it names a Range, QuestionGroup or matrix read it does not hold."""
    inner: ast.AST = node
    while isinstance(inner, ast.Subscript):
        if _int_literal(inner.slice) is None:
            return False
        inner = inner.value
    return outcome_ref_name(inner) is not None


def _cell_answer(node: ast.Subscript) -> ast.AST:
    """The answer (``X.outcome``) a chain of subscripts indexes."""
    inner: ast.AST = node
    while isinstance(inner, ast.Subscript):
        inner = inner.value
    return inner


def _int_literal(node: ast.AST) -> int | None:
    """The whole number a literal (or a negated literal) spells, else ``None``."""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        value = _int_literal(node.operand)
        return None if value is None else -value
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    return None


def _whole_number_literals(node: ast.AST) -> bool:
    """A literal list or tuple of whole numbers (the right of ``in``)."""
    return isinstance(node, (ast.List, ast.Tuple)) and all(
        _int_literal(e) is not None for e in node.elts
    )


def _numeric(node: ast.AST) -> bool:
    return _int_literal(node) is not None or _whole_number_literals(node)


def _is_text(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.JoinedStr)
        or (isinstance(node, ast.Constant) and isinstance(node.value, str))
    )


def _holds_text(node: ast.AST) -> bool:
    """A string literal, or a literal container holding one."""
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return any(_is_text(e) for e in node.elts)
    return _is_text(node)


def _constant(node: ast.Constant) -> str | None:
    value = node.value
    if isinstance(value, bool):
        return "a boolean literal"
    if isinstance(value, int):
        return None
    if isinstance(value, str):
        return "a string literal"
    if value is None:
        return "None outside a None test"
    return "a number that is not whole"


def call_name(node: ast.Call) -> str:
    """How a call is named to an author: its dotted name (``sum``,
    ``math.floor``, ``q.outcome.bit_length``), and the method alone
    (``.strip``) when it is called on anything else, so a finding never
    quotes a literal the author wrote."""
    func = node.func
    base: ast.AST = func
    while isinstance(base, ast.Attribute):
        base = base.value
    if isinstance(base, ast.Name):
        return ast.unparse(func)
    if isinstance(func, ast.Attribute):
        return f".{func.attr}"
    return "a computed function"

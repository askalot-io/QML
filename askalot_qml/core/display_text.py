"""Expressions in displayed text: ``{{<expression>}}`` inside the text an item shows.

An author writes ``How old is {{q_name.outcome}}?`` and the respondent reads
"How old is Anna?". The load-time half finds every expression in the fields
that may carry one, judges it, and describes it for the walk (``judge``,
``stamp``); the walk half (``fill``) fills a presented item's copy in, at the
one exit every lane presents an item through (``flow_service.presented_item``).

**Where expressions are read.** An item's ``title`` (every kind), a
QuestionGroup's ``questions`` captions, a MatrixQuestion's ``rows`` and
``columns`` captions, a control's ``left`` / ``right`` captions, and the
``hint`` of a postcondition, item-level and block-level (``text_fields``).
Option labels, precondition hints, block titles and the questionnaire title
are not read: ``{{…}}`` there stays text in this version, because an option
label doubles as a value label in exports.

**Syntax.** ``{{`` opens an expression; it closes at the first ``}}`` after
which the text in between parses as one Python expression, so an expression
may hold strings, f-strings and single braces (``{{"}}" if x else y}}``). An
``{{`` with no such ``}}`` is refused. A single brace is ordinary text
(``{do/did}`` reads as written), and so is a ``}}`` no ``{{`` opened. No stored
questionnaire, template or fixture held ``{{`` when the syntax was chosen
(checked 2026-12-19), so it changes the meaning of nothing stored.
``string.Formatter`` is not used: it reads single braces as fields.

**What is refused** (``judge``), each naming the item and the field:

- an expression the sandbox refuses (``PythonRunner.validate_expr``), and,
  through the loader's author-code loop, one that can produce a fraction or
  change an answer, as a condition may not;
- a name the questionnaire does not have: not an item id, not a name codeInit
  or a codeBlock may bind, not a sandbox builtin or module (a comprehension's
  or a lambda's own variable is local and always known);
- an item used as a value (``{{q}}``), and a whole QuestionGroup, Matrix or
  Range answer: only a cell (``g.outcome[0]``, ``m.outcome[r][c]``) or an end
  (``r.outcome.low``) is shown;
- an answer read with no fallback of its own. Any presented item can be left
  blank, skipped or orphaned, so every read of an answer (the whole access
  chain, ``q.outcome``, ``g.outcome[i]``, ``r.outcome.high``) must be an
  operand of an ``or`` whose last operand is a non-empty literal:
  ``{{q.outcome or "that brand"}}``, ``{{(q.outcome or 0) * 10}}``. The rule
  is syntactic: proving an answer is never empty is not attempted, since every
  control's answer check accepts ``None``. The one exemption is the whole
  expression ``X.outcome`` where ``X`` is the ``subjectFrom`` of the Roster
  the text sits in: the walk shows the iteration's own label until the
  subject is answered;
- an expression inside an HTML tag (``<a href="{{…}}">``) in a field the
  renderers insert as HTML (titles, QuestionGroup captions, refusal
  messages): a filled-in value is escaped as text, which is only safe in a
  text node.

**The stamp** (``stamp``). An owner (an item, or a block for its
postcondition hints) with at least one expression gets ``_text_expressions``,
a JSON-ready list with one entry per field that carries any::

    {"field": ["questions", 1],          # path inside the owner
     "expressions": [{
        "expression": "q_name.outcome",   # the text between the braces, stripped
        "start": 11, "end": 31,           # the span of "{{…}}" in the field as written
        "label_of": "q_name" | None,      # a bare read of a coded Question: shows its label
        "subject_read": True | False,     # the Roster subjectFrom exemption applies
        "fallback": "that brand" | None,  # the top-level ``or`` literal, shown on failure
     }, ...]}

An owner without the key carries no expression, so the walk skips it without
scanning. The offsets are the source text's; a translated field holds the same
expressions (the translation check compares them) but elsewhere, so a reader
of a translated text rescans it with ``scan`` and matches by ``expression``.

``label_of`` names the item when the expression is exactly ``Y.outcome``,
optionally ``or <literal>``, and ``Y`` is a Radio, Dropdown or Checkbox
Question: the walk shows the answer's label (a Checkbox's ticked labels),
while any computation still sees the code.

**Filling in** (``fill``). Only an owner carrying the stamp is filled, and only
the expressions the stamp holds are evaluated: the field's current text (the
source's, or a translation's) is scanned, each expression matched to its stamp
entry by its text, and the result assembled from the pieces, so a value filled
in is never scanned again (a respondent who types ``{{…}}`` as a name sees it as
text). An expression the stamp does not hold is left as written, never run. The
caller supplies what the walk knows: ``evaluate`` runs an expression in the
context a condition sees, ``labels_of`` gives a coded Question's control and
translated labels, and ``subject_label`` the Roster iteration's own label.

- An answer read is evaluated null-safely (``null_safe``): a ``None`` at any
  link of an access chain (``g.outcome[0]``, ``r.outcome.low``) makes the read
  ``None``, so the author's fallback applies and nothing is reported.
- A label read shows the answer's label; an empty answer (``None``, or a
  Checkbox with nothing ticked) shows the fallback, so a Radio's code 0 still
  shows its label. A Checkbox shows its ticked labels in code order, joined by
  ", ".
- A ``subjectFrom`` read shows the iteration's label until the subject is
  answered.
- An expression that raises shows its top-level fallback literal, or nothing,
  and is returned as a fault (the field and the exception), for the caller to
  record; the value is never part of it.
- A value is ``html.escape``d into a field the renderers insert as HTML
  (titles, QuestionGroup captions, refusal messages) and left raw in one they
  insert as text (``left`` / ``right``, matrix rows and columns). The author's
  own markup around it is untouched.

A postcondition hint is not filled by ``fill``: the refusal message is resolved
where the answer is refused (``fill_hint``), against the context that holds the
refused answer, and only for the respondent's copy; every internal reader (a
warning, a log line, an error an operator's call raises) keeps the hint as
written, so no answer reaches them through it.
"""

from __future__ import annotations

import ast
import copy
import functools
import html
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from askalot_qml.core.asking_order import code_read_names

from ..refusals import StatedValueError

OPEN = "{{"
CLOSE = "}}"

#: The key an owner carries its parsed expressions under.
STAMP_KEY = "_text_expressions"

#: Controls whose bare answer read shows the label rather than the code.
CODED_CONTROLS = frozenset({"Radio", "Dropdown", "Checkbox"})

#: The index depth that reaches one cell of each kind's answer.
_CELL_DEPTH = {"QuestionGroup": 1, "MatrixQuestion": 2}

#: The start of an HTML tag, a comment or a declaration (``<b``, ``</b``,
#: ``<!--``); a ``<`` followed by anything else (``3 < 5``) is text.
_TAG_OPEN = re.compile(r"<[A-Za-z/!?]")

#: Sandbox names an expression may not use: ``print`` writes the values it
#: is given, respondent answers included, to the server's output.
_UNSHOWN_NAMES = frozenset({"print"})

#: What the text lints read in place of an expression: no ``?`` and no word.
MASK = "…"


class DisplayTextError(StatedValueError):
    """An expression in displayed text that cannot be scanned or is refused.
    ``reason`` is the refusal without where it is; the loader adds that."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Expression:
    """One ``{{…}}`` found in a text: its span and its parsed expression."""

    start: int
    end: int
    source: str
    tree: ast.Expression


def scan(text: str) -> list[Expression]:
    """Every ``{{…}}`` in ``text``, in order.

    Raises:
        DisplayTextError: an ``{{`` that no ``}}`` closes, or one whose every
            candidate close leaves text that is not one expression.
    """
    found: list[Expression] = []
    position = text.find(OPEN)
    while position != -1:
        close = text.find(CLOSE, position + len(OPEN))
        if close == -1:
            raise DisplayTextError("an '{{' is never closed by '}}'")
        while close != -1:
            source = text[position + len(OPEN) : close].strip()
            try:
                tree = ast.parse(source, mode="eval")
            except SyntaxError:
                close = text.find(CLOSE, close + 1)
                continue
            found.append(Expression(position, close + len(CLOSE), source, tree))
            break
        else:
            raise DisplayTextError("the text between '{{' and '}}' is not one Python expression")
        position = text.find(OPEN, found[-1].end)
    return found


def mask(text: str) -> str:
    """``text`` with every expression replaced by ``MASK``, for the lints that
    read the author's wording: ``{{q.outcome or "?"}}`` asks nothing."""
    if OPEN not in text:
        return text
    pieces: list[str] = []
    last = 0
    for expression in scan(text):
        pieces += [text[last : expression.start], MASK]
        last = expression.end
    return "".join(pieces) + text[last:]


def text_fields(owner: Mapping[str, Any], *, block: bool = False) -> Iterator[tuple[tuple[Any, ...], str, bool]]:
    """``(path, text, html)`` for every field of ``owner`` that may carry an
    expression and holds a string; ``html`` is true where the renderers
    insert the field as HTML. A block (``block=True``) has only its
    postcondition hints."""
    if not block:
        if isinstance(owner.get("title"), str):
            yield ("title",), owner["title"], True
        kind = owner.get("kind")
        captions = {"QuestionGroup": (("questions", True),), "MatrixQuestion": (("rows", False), ("columns", False))}
        for key, html in captions.get(kind, ()):
            values = owner.get(key)
            for index, value in enumerate(values if isinstance(values, list) else []):
                if isinstance(value, str):
                    yield (key, index), value, html
        spec = owner.get("input")
        if isinstance(spec, dict):
            for side in ("left", "right"):
                if isinstance(spec.get(side), str):
                    yield ("input", side), spec[side], False
    conditions = owner.get("postcondition")
    for index, condition in enumerate(conditions if isinstance(conditions, list) else []):
        if isinstance(condition, dict) and isinstance(condition.get("hint"), str):
            yield ("postcondition", index, "hint"), condition["hint"], True


def field_name(path: tuple[Any, ...]) -> str:
    """``("postcondition", 0, "hint")`` as an author reads it: ``postcondition[0].hint``."""
    name = ""
    for part in path:
        name += f"[{part}]" if isinstance(part, int) else (f".{part}" if name else part)
    return name


def inside_a_tag(text: str, expressions: list[Expression], index: int) -> bool:
    """Whether expression ``index`` of ``text`` stands inside an HTML tag:
    an unclosed tag opens before it, earlier expressions masked."""
    before = "".join(
        MASK if isinstance(piece, Expression) else piece
        for piece in _pieces(text[: expressions[index].start], expressions[:index])
    )
    return _ends_inside_a_tag(before)


def _ends_inside_a_tag(text: str) -> bool:
    """Whether ``text`` ends inside an HTML tag. A ``>`` inside a quoted
    attribute value does not close the tag, so ``<a title="1 > 0" href="``
    still ends inside one."""
    inside, quote, index = False, "", 0
    while index < len(text):
        char = text[index]
        if not inside:
            if _TAG_OPEN.match(text, index):
                inside = True
        elif quote:
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char == ">":
            inside = False
        index += 1
    return inside


def _pieces(text: str, expressions: list[Expression]) -> list[str | Expression]:
    pieces: list[str | Expression] = []
    last = 0
    for expression in expressions:
        pieces += [text[last : expression.start], expression]
        last = expression.end
    return pieces + [text[last:]]


@dataclass(frozen=True)
class Questionnaire:
    """What judging an expression needs to know about the questionnaire:
    each item's ``(kind, control)`` and every other name an expression may
    read (the variables code may bind and the sandbox's own names)."""

    items: Mapping[str, tuple[str | None, str | None]]
    other_names: frozenset[str]


def _is_literal(node: ast.AST) -> bool:
    """A fallback: a non-blank string or a whole number (``-1`` included)."""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        node = node.operand
        return isinstance(node, ast.Constant) and type(node.value) is int
    if not isinstance(node, ast.Constant):
        return False
    if isinstance(node.value, str):
        return bool(node.value.strip())
    return type(node.value) is int


def _fallback_value(tree: ast.Expression) -> Any:
    body = tree.body
    if isinstance(body, ast.BoolOp) and isinstance(body.op, ast.Or) and _is_literal(body.values[-1]):
        return ast.literal_eval(body.values[-1])
    return None


def _answer_chain(name: ast.Name, parents: Mapping[ast.AST, ast.AST]) -> tuple[ast.AST, str, int, bool] | None:
    """The whole access chain an item name starts, as ``(top, attribute,
    indices, end)``: ``outcome`` or ``outcomes``, how many indices it takes
    (a subscript or a ``.get(…)``), and whether it ends at a Range end. None
    for a read of the item's fixed configuration (``q.max``, ``q.labels``),
    which no answer sets.

    Raises:
        DisplayTextError: the item itself is used as a value.
    """
    parent = parents.get(name)
    if not (isinstance(parent, ast.Attribute) and parent.value is name):
        raise DisplayTextError(f"it uses the item '{name.id}' itself as a value; read its answer, '{name.id}.outcome'")
    if parent.attr not in ("outcome", "outcomes"):
        return None
    node: ast.AST = parent
    indices, end = 0, False
    while True:
        up = parents.get(node)
        if isinstance(up, ast.Subscript) and up.value is node:
            if isinstance(up.slice, ast.Slice):
                raise DisplayTextError(f"it shows a slice of the answer of '{name.id}'; show one cell, for example '{name.id}.outcome[0]'")
            indices += 1
        elif isinstance(up, ast.Attribute) and up.value is node and up.attr in ("low", "high"):
            end = True
        elif (
            isinstance(up, ast.Attribute)
            and up.value is node
            and up.attr == "get"
            and isinstance(parents.get(up), ast.Call)
            and parents[up].func is up
        ):
            indices += 1
            up = parents[up]
        else:
            return node, parent.attr, indices, end
        node = up


def judge(expression: Expression, questionnaire: Questionnaire, *, subject_from: str | None) -> dict[str, Any]:
    """Judge one expression after the sandbox has accepted it, and describe
    it for the stamp. ``subject_from`` is the ``subjectFrom`` of the Roster
    the text sits in, if any.

    Raises:
        DisplayTextError: an unknown name, an item used as a value, a whole
            answer shown, or an answer read with no fallback.
    """
    tree = expression.tree
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    if any(isinstance(node, ast.Name) and node.id in _UNSHOWN_NAMES for node in ast.walk(tree)):
        raise DisplayTextError("it calls print, which writes to the server's output instead of the text")
    reads = code_read_names(tree)
    for name in reads:
        if name.id not in questionnaire.items and name.id not in questionnaire.other_names:
            raise DisplayTextError(f"it reads '{name.id}', which is no item or variable of this questionnaire")
    subject_read = False
    for name in reads:
        if name.id not in questionnaire.items:
            continue
        chain = _answer_chain(name, parents)
        if chain is None:
            continue
        top, attribute, indices, end = chain
        kind, control = questionnaire.items[name.id]
        needed = _CELL_DEPTH.get(kind, 0) + (1 if attribute == "outcomes" else 0)
        if indices < needed or (control == "Range" and not end):
            shown = "one cell" if needed else "one end"
            example = {"QuestionGroup": "[0]", "MatrixQuestion": "[0][0]"}.get(kind, "") + (".low" if control == "Range" else "")
            raise DisplayTextError(
                f"it shows the whole answer of '{name.id}'; show {shown}, for example "
                f"'{name.id}.{attribute}{'[k]' if attribute == 'outcomes' else ''}{example}'"
            )
        if top is tree.body and attribute == "outcome" and not indices and not end and name.id == subject_from:
            subject_read = True
            continue
        up = parents.get(top)
        if not (
            isinstance(up, ast.BoolOp)
            and isinstance(up.op, ast.Or)
            and up.values[-1] is not top
            and _is_literal(up.values[-1])
        ):
            read = ast.unparse(top)
            raise DisplayTextError(
                f"it reads '{read}', which is empty when the item was skipped or left blank; "
                f"give it a fallback, for example '{{{{{read} or \"…\"}}}}'"
            )
    return {
        "expression": expression.source,
        "start": expression.start,
        "end": expression.end,
        "label_of": _label_of(tree, questionnaire),
        "subject_read": subject_read,
        "fallback": _fallback_value(tree),
    }


def _label_of(tree: ast.Expression, questionnaire: Questionnaire) -> str | None:
    """The coded Question a bare read shows the label of: the expression is
    ``Y.outcome``, or ``Y.outcome or <literal>``."""
    body = tree.body
    if isinstance(body, ast.BoolOp) and isinstance(body.op, ast.Or) and len(body.values) == 2 and _is_literal(body.values[1]):
        body = body.values[0]
    if isinstance(body, ast.Attribute) and body.attr == "outcome" and isinstance(body.value, ast.Name):
        kind, control = questionnaire.items.get(body.value.id, (None, None))
        if kind == "Question" and control in CODED_CONTROLS:
            return body.value.id
    return None


#: The fields the renderers insert as HTML: a value filled in is escaped there,
#: and an expression must stay out of any tag (the loader and translations).
HTML_FIELDS = frozenset({"title", "questions", "postcondition"})

#: The attributes that start an answer's access chain.
_ANSWER_ATTRIBUTES = ("outcome", "outcomes")


@dataclass(frozen=True)
class Fault:
    """An expression that raised while its field was filled in: the field as
    an author reads it (``title``, ``questions[1]``) and the exception, which
    a warning names by its class only."""

    field: str
    error: Exception


def _is_answer_chain(node: ast.AST) -> bool:
    """Whether ``node`` is (a link of) an answer's access chain: ``X.outcome``
    or ``X.outcomes``, then subscripts, ``.get(…)`` calls and a Range end."""
    if isinstance(node, ast.Attribute):
        if node.attr in _ANSWER_ATTRIBUTES:
            return isinstance(node.value, ast.Name)
        return node.attr in ("low", "high") and _is_answer_chain(node.value)
    if isinstance(node, ast.Subscript):
        return _is_answer_chain(node.value)
    if isinstance(node, ast.Call):
        func = node.func
        return isinstance(func, ast.Attribute) and func.attr == "get" and _is_answer_chain(func.value)
    return False


class _NullSafe(ast.NodeTransformer):
    """Guard each link after an answer read: ``a[i]`` becomes
    ``(None if a is None else a[i])``, and likewise ``a.low`` and ``a.get(k)``.
    The guarded part is evaluated twice, which is harmless: the loader admits
    only pure expressions."""

    def _guard(self, node: ast.expr, base: ast.expr) -> ast.expr:
        test = ast.Compare(left=base, ops=[ast.Is()], comparators=[ast.Constant(None)])
        return ast.IfExp(test=test, body=ast.Constant(None), orelse=node)

    def visit_Subscript(self, node: ast.Subscript) -> ast.AST:
        chain = _is_answer_chain(node)
        self.generic_visit(node)
        return self._guard(node, node.value) if chain else node

    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        chain = node.attr in ("low", "high") and _is_answer_chain(node)
        self.generic_visit(node)
        return self._guard(node, node.value) if chain else node

    def visit_Call(self, node: ast.Call) -> ast.AST:
        chain = _is_answer_chain(node)
        self.generic_visit(node)
        return self._guard(node, node.func.value) if chain else node


@functools.lru_cache(maxsize=4096)
def null_safe(source: str) -> str:
    """``source`` with every link after an answer read guarded against
    ``None``, so an empty answer reads as ``None`` wherever the chain goes
    (``g.outcome[0]``, ``r.outcome.low``, ``m.outcome[r][c]``)."""
    tree = _NullSafe().visit(ast.parse(source, mode="eval"))
    return ast.unparse(ast.fix_missing_locations(tree))


def _label(labels: Mapping[Any, Any], code: Any) -> str:
    """The label of ``code``; keys may be ints or, after a JSON round trip, strings."""
    for key in (code, str(code)):
        if key in labels:
            return str(labels[key])
    return str(code)


def _shown_value(
    entry: Mapping[str, Any],
    evaluate: Callable[[str], Any],
    labels_of: Callable[[str], tuple[str | None, Mapping[Any, Any]]],
    subject_label: Callable[[], Any],
) -> str:
    """The text one stamped expression shows. Raises what the expression raises."""
    fallback = entry.get("fallback")
    label_of = entry.get("label_of")
    if label_of:
        code = evaluate(f"{label_of}.outcome")
        control, labels = labels_of(label_of)
        if code is None or (control == "Checkbox" and code == 0):
            if entry.get("subject_read"):
                return str(subject_label() or "")
            return "" if fallback is None else str(fallback)
        if control == "Checkbox":
            keys = sorted(int(key) for key in labels if int(key) & code)
            return ", ".join(_label(labels, key) for key in keys)
        return _label(labels, code)
    value = evaluate(null_safe(entry["expression"]))
    if entry.get("subject_read") and value in (None, ""):
        return str(subject_label() or "")
    return "" if value is None else str(value)


def _fill_text(
    text: str,
    entries: list[Mapping[str, Any]],
    as_html: bool,
    shown: Callable[[Mapping[str, Any]], str],
) -> tuple[str, list[Exception]]:
    """``text`` with each stamped expression replaced by what it shows."""
    by_source = {_normalised(entry["expression"]): entry for entry in entries}
    pieces: list[str] = []
    errors: list[Exception] = []
    last = 0
    for expression in scan(text):
        entry = by_source.get(_normalised(expression.source))
        if entry is None:
            continue
        try:
            value = shown(entry)
        except Exception as error:  # noqa: BLE001 — any fault of author code degrades to the fallback
            fallback = entry.get("fallback")
            value = "" if fallback is None else str(fallback)
            errors.append(error)
        pieces += [text[last : expression.start], html.escape(value) if as_html else value]
        last = expression.end
    return "".join(pieces) + text[last:], errors


def fill(
    owner: dict[str, Any],
    *,
    evaluate: Callable[[str], Any],
    labels_of: Callable[[str], tuple[str | None, Mapping[Any, Any]]],
    subject_label: Callable[[], Any],
    escape: bool = True,
) -> list[Fault]:
    """Fill in every stamped field of ``owner`` but its postcondition hints,
    in place on ``owner``, whose rewritten containers (``input``,
    ``questions``, ``rows``, ``columns``) are copied first, so a caller
    holding a shallow copy of a stored item leaves the stored one as it was.
    ``escape=False`` leaves every value raw, for a reader that inserts even
    the HTML fields as text (the stepper sidebar shows a title as text).

    Returns the expressions that raised, one ``Fault`` each.
    """
    faults: list[Fault] = []
    copied: set[str] = set()
    for field in owner.get(STAMP_KEY) or []:
        path = tuple(field["field"])
        if path[0] == "postcondition":
            continue
        # A field is the owner's own (``title``) or one level inside a
        # container (``("questions", 1)``, ``("input", "left")``).
        container: Any = owner
        if len(path) == 2:
            if path[0] not in copied:
                owner[path[0]] = copy.copy(owner[path[0]])
                copied.add(path[0])
            container = owner[path[0]]
        key = path[-1]
        text = container[key]
        if not isinstance(text, str) or OPEN not in text:
            continue
        filled, errors = _fill_text(
            text,
            field["expressions"],
            escape and path[0] in HTML_FIELDS,
            lambda entry: _shown_value(entry, evaluate, labels_of, subject_label),
        )
        container[key] = filled
        faults += [Fault(field_name(path), error) for error in errors]
    return faults


def _normalised(source: str) -> str:
    """An expression's identity across a translation: its source with runs
    of whitespace collapsed, as the translation check compares it."""
    return " ".join(source.split())


def labels_from(state: Any) -> Callable[[str], tuple[str | None, dict[Any, Any]]]:
    """The ``labels_of`` reader over a walk state: an item's control and labels,
    as the state holds them (translated with the walk)."""

    def labels_of(read_id: str) -> tuple[str | None, dict[Any, Any]]:
        spec = (state.get_item(read_id) or {}).get("input") or {}
        return spec.get("control"), spec.get("labels") or {}

    return labels_of


def seat_label(item: Mapping[str, Any], iter_key: Any) -> Any:
    """A Roster member's static label for one iteration ("Person 2"), keyed
    by the iteration key as an int or as the str JSON made of it."""
    labels = item.get("_roster_labels") or {}
    return labels.get(iter_key) or labels.get(str(iter_key))


def fill_hint(
    owner: Mapping[str, Any],
    index: int,
    text: str,
    *,
    evaluate: Callable[[str], Any],
    labels_of: Callable[[str], tuple[str | None, Mapping[Any, Any]]],
    subject_label: Callable[[], Any],
) -> tuple[str, list[Fault]]:
    """The refusal message ``text`` of postcondition ``index`` of ``owner``
    (an item, or the block whose postcondition refused) filled in, escaped as
    HTML, for the respondent's copy only.

    ``text`` is the hint the walk holds (a translation's, when the walk is
    translated); it is filled from the owner's stamp as ``fill`` fills a field,
    so an expression the stamp does not hold stays as written and a value
    filled in is never scanned again. A hint with no stamp comes back as is.

    Returns the filled message and the expressions that raised.
    """
    path = ["postcondition", index, "hint"]
    for field in owner.get(STAMP_KEY) or []:
        if list(field["field"]) != path:
            continue
        filled, errors = _fill_text(
            text,
            field["expressions"],
            True,
            lambda entry: _shown_value(entry, evaluate, labels_of, subject_label),
        )
        return filled, [Fault(field_name(tuple(path)), error) for error in errors]
    return text, []

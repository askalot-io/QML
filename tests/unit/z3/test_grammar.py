"""
The closed condition grammar and the closed code grammar the static validator verifies.

Tests ``outside_code_grammar`` on codeInit / codeBlock code:
- each verified statement (an assignment of a whole-number value to a variable,
  chained, the updates ``+=`` ``-=`` ``*=`` and ``//=`` / ``%=`` by a positive
  literal, a store into a scalar answer or into one cell of a matrix,
  ``if`` / ``elif`` / ``else``, ``pass``) and value (arithmetic, a
  ternary, ``abs()``, ``int(<condition>)``, ``sum()`` over listed values or a
  list comprehension on ``range()`` of literals, one whole number of a scalar
  answer, a matrix cell or a Range end) is inside it
- every other statement (a loop, ``match``, ``try``, ``with``, a definition,
  ``del``, ``assert``, an annotated assignment, an expression statement, tuple
  unpacking, a store through anything but an item's answer, an update of
  anything but a variable) and value (text, ``None``, a boolean, a container, a
  truth value stored as a number, any other call, a keyword or starred
  argument, a walrus, ``**``, ``&``, a row or a whole list of an answer, a
  Textarea's answer, an item or a sandbox name read as a value, an assignment
  to either, a generator expression, one answer of a QuestionGroup, a store
  into a Range answer, a call of a built-in's name some code binds) is named
  by its construct, never by the author's text

Tests ``outside_grammar`` on single predicates:
- each verified form (an answer read, a cell subscript, a Range end, a chained
  ordering, ``in`` a literal integer list or tuple, a Checkbox mask, ``&``
  between two Checkbox answers, ``//`` and ``%`` by a positive literal,
  ``and`` / ``or`` / ``not``, a None test placed first, a Checkbox bit
  test and the arithmetic tick count of a Checkbox) is inside it
- each other form (a string literal, a number that is not whole, a text
  comparison, a call, a ternary, a comprehension, a container holding a
  variable, a boolean literal, a walrus, a lambda, ``&`` on other answers or
  by a negative number, ``**``, a chain holding ``in`` or a None test, a
  Range end of an answer that is not a Range, a comparison of any kind or
  ``and`` / ``or`` / ``not`` used as a number) is named by its construct
- a Textarea answer anywhere but a None test, a truth test or a comparison
  with a whole-number literal (arithmetic, a subscript) is outside it
- a None test on a variable is outside it (the lowering does not model it)
- an item's id read without ``.outcome`` is outside it (the runtime compares
  the item itself), while any other name is a variable
- a call is named by its dotted name, or by its method alone when it is
  called on anything else, so no literal of the author's is quoted
- a None test on an answer is inside it only where the lowering models it:
  guarding every other read of that answer and every variable read, and on a
  Textarea only in a condition reading no variable; each refused placement
  is named. A None test on a cell is inside it (whether it lowers depends on
  the model, so the lowering reports its own refusal)
- the first construct met, in reading order, is the one named

These unit tests judge parsed predicates and code directly, with the item ids,
the Textarea, Checkbox and Range item sets, the list answers' depths and the
sandbox's names passed in, so the grammars are pinned without a questionnaire.
"""

import ast

import pytest
from askalot_qml.z3.grammar import exponent_values, outside_code_grammar, outside_grammar

ITEMS = frozenset({"q", "q1", "q2", "t", "c1", "c2", "r", "m", "g"})
TEXTAREAS = frozenset({"t"})
CHECKBOXES = frozenset({"c1", "c2"})
RANGES = frozenset({"r", "m"})
#: The items a power may be raised to (``exponent_values``).
EXPONENTS = frozenset({"q"})


def _judge(predicate: str) -> str | None:
    return outside_grammar(
        ast.parse(predicate, mode="eval"),
        items=ITEMS,
        textareas=TEXTAREAS,
        checkboxes=CHECKBOXES,
        ranges=RANGES,
        exponents=EXPONENTS,
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "predicate",
    [
        "q.outcome == 1",
        "q.outcome != -1",
        "v > 3",
        "m.outcome[0][1] != m.outcome[1][0]",
        "g.outcome[2] >= 1",
        "r.outcome.low <= r.outcome.high",
        "m.outcome[0][1].high > 2",
        "1 <= q.outcome < 5",
        "q.outcome in [1, 2, -3]",
        "q.outcome not in (1, 2)",
        "c1.outcome & 4 == 4",
        "c1.outcome & c2.outcome == 0",
        "c1.outcome & c2.outcome != 0",
        "c1.outcome & 32 > 0",
        "(c1.outcome & 1) + (c1.outcome & 2) // 2 + (c1.outcome & 4) // 4 <= 2",
        "q.outcome // 2 > 1 and q.outcome % 3 == 0",
        "q.outcome + v * 2 - 1 > 0",
        "not (q.outcome == 1 or v < 2)",
        "q.outcome is not None and q.outcome > 1",
        "q.outcome is None or q.outcome > 1",
        "q.outcome == None or v != 1",
        "m.outcome[0][1][0] <= 2",
        "t.outcome is not None",
        "t.outcome == 1",
        "-q.outcome < 0",
        "not q.outcome",
        "q.outcome and not (v - 1)",
        "q2.outcome > 1 and q.outcome is not None",
        "t.outcome is not None and q.outcome > 1",
        "not t.outcome",
        "t.outcome and q.outcome > 1",
        "t.outcome in [1, 2]",
        "m.outcome[0][0] is None",
        "r.outcome is None or r.outcome.low >= 1",
        "2 ** q.outcome - 1 > 6",
        "g.outcome is not None and (g.outcome[1] is not None and g.outcome[1] > 1)",
    ],
)
def test_a_verified_form_is_inside_the_grammar(predicate: str) -> None:
    assert _judge(predicate) is None


@pytest.mark.unit
@pytest.mark.parametrize(
    ("predicate", "construct"),
    [
        ('t.outcome == "yes"', "a text comparison"),
        ("t.outcome == q.outcome", "a text comparison"),
        ("q.outcome == 'n'", "a text comparison"),
        ("q.outcome in ['a', 'b']", "a text comparison"),
        ("sum([q1.outcome, q2.outcome]) == 10", "a call (sum)"),
        ("len(g.outcome) > 2", "a call (len)"),
        ("(q.outcome if v > 1 else 0) > 2", "a ternary"),
        ("all([x > 1 for x in g.outcome])", "a call (all)"),
        ("[x for x in [1, 2]] == [1, 2]", "a comprehension"),
        (
            "q.outcome in [1, v]",
            "'in' a container other than a literal list or tuple of whole numbers",
        ),
        (
            "q.outcome in {1, 2}",
            "'in' a container other than a literal list or tuple of whole numbers",
        ),
        ("q.outcome == True", "a boolean literal"),
        ("(n := q.outcome) > 1", "a walrus"),
        ("q.outcome == (lambda: 1)", "a lambda"),
        ("math.floor(q.outcome) > 1", "a call (math.floor)"),
        ("q.outcome.bit_length() > 1", "a call (q.outcome.bit_length)"),
        ('"private text".strip()', "a call (.strip)"),
        ('", ".join([v]) == 1', "a call (.join)"),
        ("[1, 2].count(q.outcome) > 0", "a call (.count)"),
        ("g.outcome[0].bit_length() > 1", "a call (.bit_length)"),
        ("(lambda: 1)() == 1", "a call (a computed function)"),
        (
            "q.outcome & 4 == q.outcome & v",
            "'&' on something other than Checkbox answers or a literal mask",
        ),
        ("v & (v - 1) == 0", "'&' on something other than Checkbox answers or a literal mask"),
        ("q.outcome ** 2 > 4", "the operator '**'"),
        ("2 ** q1.outcome > 4", "the operator '**'"),
        ("2 ** v > 4", "the operator '**'"),
        ("4294967297 ** q.outcome > 4", "the operator '**'"),
        ("2 ** (q.outcome + 1) > 4", "the operator '**'"),
        ("q1.outcome ** q.outcome > 4", "the operator '**'"),
        ("q.outcome // v > 1", "'//' by something other than a positive whole-number literal"),
        ("q.outcome % 0 > 1", "'%' by something other than a positive whole-number literal"),
        ("q.outcome < None", "None outside a None test"),
        ("q.outcome is 1", "'is' with something other than None"),
        ("+q.outcome > 1", "the operator '+' on one operand"),
        ("v[0] > 1", "a subscript other than a literal index into an answer"),
        ("g.outcome[v] > 1", "a subscript other than a literal index into an answer"),
        ("q.rows > 1", "an attribute (.rows)"),
        ("1 < q.outcome in [1, 2]", "a chained comparison holding 'in', 'not in' or a None test"),
        ("q.outcome is None == v", "a chained comparison holding 'in', 'not in' or a None test"),
        (
            "q.outcome > 1 and q.outcome is not None",
            "a None test after another read of the same answer",
        ),
        (
            "q.outcome > 1 and None != q.outcome",
            "a None test after another read of the same answer",
        ),
        ("t.outcome + 1 > 2", "a text answer in arithmetic"),
        ("-t.outcome < 0", "a text answer in arithmetic"),
        ("t.outcome & 4 == 4", "a text answer in arithmetic"),
        ("c1.outcome & t.outcome == 0", "a text answer in arithmetic"),
        ("t.outcome[0] > 1", "a subscript of a text answer"),
        ("t.outcome.low > 1", "'.low' of an answer that is not a Range"),
        ("q.outcome.low == 1", "'.low' of an answer that is not a Range"),
        ("g.outcome[0].high > 1", "'.high' of an answer that is not a Range"),
        ("q.outcome > 2.5", "a number that is not whole"),
        ("q.outcome == 1.0", "a number that is not whole"),
        ("c1.outcome & -1 == 0", "'&' by a negative number"),
        ("-4 & q.outcome > 0", "'&' by a negative number"),
        ("5 < q.outcome != None", "a chained comparison holding 'in', 'not in' or a None test"),
        ("q.outcome == None == r.outcome", "a chained comparison holding 'in', 'not in' or a None test"),
        ("(q.outcome and 1) > 5", "'and', 'or' or 'not' used as a number"),
        ("(not q.outcome) + 1 > 1", "'and', 'or' or 'not' used as a number"),
        ("-(q.outcome == 1 or v > 1) < 0", "'and', 'or' or 'not' used as a number"),
        ("(1 < q.outcome < 3) + 1 > 1", "a comparison used as a number"),
        ("(q.outcome is None) + 1 > 1", "a comparison used as a number"),
        ("((c1.outcome & 1) != 0) + ((c1.outcome & 2) != 0) <= 1", "a comparison used as a number"),
        ("(c1.outcome & 1 > 0) + (c1.outcome & 2 > 0) <= 4", "a comparison used as a number"),
        ("(q.outcome == 1) + 1 > 5", "a comparison used as a number"),
        ("(q.outcome > 1) * 3 > 9", "a comparison used as a number"),
        ("-(q.outcome == 1) < 0", "a comparison used as a number"),
        ("(q.outcome in [1, 2]) + (v != 0) == 2", "a comparison used as a number"),
        ("(q.outcome == 1) == (v == 2)", "a comparison used as a number"),
        ("(q.outcome == 1) // 2 == 0", "a comparison used as a number"),
        ("(sum([q.outcome]) > 1) + 1 > 1", "a comparison used as a number"),
        ("3 == v and q.outcome is not None", "a None test after a variable read"),
        ("q.outcome is None and q.outcome > 1", "a None test that does not guard the reads after it"),
        ("q.outcome is not None or v > 1", "a None test that does not guard the reads after it"),
        (
            "t.outcome is not None and v > 1",
            "a None test on a text answer in a condition reading a variable",
        ),
        (
            "(q.outcome + 1) is None",
            "a None test on something other than an answer or a cell",
        ),
        ("v is None", "a None test on a variable"),
        ("q.outcome == None or None != v", "a None test on a variable"),
        ("q != q.outcome", "an item read without '.outcome'"),
        ("q.outcome == q", "an item read without '.outcome'"),
        ("q > 0", "an item read without '.outcome'"),
        ("q", "an item read without '.outcome'"),
        ("not q and v > 1", "an item read without '.outcome'"),
        ("v + q2 * 2 > 1", "an item read without '.outcome'"),
        ("q is None", "an item read without '.outcome'"),
    ],
)
def test_any_other_form_is_named(predicate: str, construct: str) -> None:
    assert _judge(predicate) == construct


@pytest.mark.unit
@pytest.mark.parametrize(
    ("control", "values"),
    [
        ({"control": "Editbox", "min": 1, "max": 6}, (1, 2, 3, 4, 5, 6)),
        ({"control": "Slider", "min": 0, "max": 15}, tuple(range(16))),
        ({"control": "Radio", "labels": {1: "a", 4: "b"}}, (1, 4)),
        ({"control": "Dropdown", "labels": {0: "a", 64: "b"}}, (0, 64)),
        # More than 16 values, a negative one, one too large, and none known.
        ({"control": "Editbox", "min": 0, "max": 16}, ()),
        # A range too long for ``len()``, which raises past ``sys.maxsize``.
        ({"control": "Editbox", "min": 0, "max": 10**20}, ()),
        ({"control": "Editbox", "min": -(10**20), "max": 0}, ()),
        ({"control": "Editbox", "min": -1, "max": 3}, ()),
        ({"control": "Radio", "labels": {1: "a", 65: "b"}}, ()),
        ({"control": "Editbox", "min": 0}, ()),
        ({"control": "Editbox", "min": 3, "max": 1}, ()),
        ({"control": "Checkbox", "labels": {1: "a", 2: "b"}}, ()),
        ({"control": "Range", "min": 0, "max": 3}, ()),
        ({"control": "Textarea"}, ()),
    ],
)
def test_the_values_a_power_is_written_out_for(control: dict, values: tuple[int, ...]) -> None:
    assert exponent_values({"id": "n", "kind": "Question", "input": control}) == values
    assert exponent_values({"id": "n", "kind": "QuestionGroup", "input": control}) == ()


@pytest.mark.unit
def test_the_first_construct_in_reading_order_is_named() -> None:
    assert _judge("sum([q.outcome]) > 1 and (1 if v else 2) == 1") == "a call (sum)"
    assert _judge("(1 if v else 2) == 1 and sum([q.outcome]) > 1") == "a ternary"


#: How many literal indices reach one answer of each list answer: the Range
#: matrix ``m`` and the QuestionGroup ``g``.
CELLS = {"m": 2, "g": 1, "mx": 2}
RESERVED = frozenset({"len", "sum", "abs", "int", "range", "math", "str"})


def _judge_code(code: str, rebound: frozenset[str] = frozenset()) -> str | None:
    return outside_code_grammar(
        ast.parse(code),
        items=ITEMS | {"mx"},
        textareas=TEXTAREAS,
        checkboxes=CHECKBOXES,
        ranges=RANGES,
        cells=CELLS,
        reserved=RESERVED,
        rebound=rebound,
        exponents=EXPONENTS,
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "code",
    [
        "v = 1",
        "v = -3",
        "v = w",
        "a = b = q.outcome + 1",
        "v += 1\nv -= w\nv *= q.outcome",
        "v //= 2\nv %= 3",
        "v = q.outcome * 2 - w // 2 + w % 3",
        "v = abs(q.outcome - 2)",
        "v = int(q.outcome > 1)",
        "v = int(q.outcome in [1, 2] and not w == 3)",
        "v = sum([q.outcome, w, 1])",
        "v = sum((q.outcome, 1))",
        "v = sum([q.outcome * i for i in range(3)])",
        "v = sum([i for i in range(1, 4)])",
        "v = sum([1 for i in range(1000)])",
        "v = sum([1 for i in range(-500, 500)]) + sum([1 for i in range(1000)])",
        "v = 1 if q.outcome == 1 or w else 0",
        "v = mx.outcome[0][1] + 1",
        "v = r.outcome.high - r.outcome.low + m.outcome[0][1].low",
        "q.outcome = w + 1",
        "mx.outcome[0][1] = w",
        "v = 0 if q.outcome is None else 1",
        "if q.outcome is not None:\n    v = q.outcome",
        "v = 2 ** q.outcome - 1",
        "if q.outcome > 1 and w:\n    v = 1\nelif not w:\n    v = 2\nelse:\n    pass",
        "pass",
    ],
)
def test_each_verified_code_form_is_inside_the_code_grammar(code: str) -> None:
    assert _judge_code(code) is None


@pytest.mark.unit
@pytest.mark.parametrize(
    ("code", "construct"),
    [
        ('v = "x"', "a text value"),
        ('v = f"{w}"', "a text value"),
        ('v = 1 if w == "x" else 0', "a text value"),
        ("v = None", "a value that may be None"),
        ("v = True", "a boolean literal"),
        ("v = 1.5", "a number that is not whole"),
        ("v = [1]", "a list"),
        ("v = {1: 2}", "a dict"),
        ("v = w > 1", "a comparison used as a number"),
        ("v = w or 1", "'and', 'or' or 'not' used as a number"),
        ("v = 1 if w else w > 1", "a comparison used as a number"),
        ("v = len([w])", "len()"),
        ("v = math.floor(w)", "math.floor()"),
        ('v = "private".strip()', ".strip()"),
        ("v = w.bit_length()", "w.bit_length()"),
        ("v = sum([w], start=1)", "sum() with anything but one positional argument"),
        ("v = sum(*[w])", "sum() with anything but one positional argument"),
        ("v = abs(w, 1)", "abs() with anything but one positional argument"),
        ("v = int(w)", "int() of something other than a comparison"),
        ("v = sum(w)", "sum() of something other than listed values or a list comprehension"),
        ("v = sum([x for x in [w, 1]])", "a comprehension"),
        ("v = sum([i for i in range(w)])", "a comprehension"),
        ("v = sum([i for i in range(1, 4, 2)])", "a comprehension"),
        ("v = sum([1 for i in range(1001)])", "a comprehension over more than 1000 values"),
        ("v = sum([1 for i in range(40) for j in range(40)])", "a comprehension over more than 1000 values"),
        ("v = sum([1 for i in range(10000000000000000000)])", "a comprehension over more than 1000 values"),
        ("v = sum([1 for i in range(1000000000) for j in range(0)])", "a comprehension over more than 1000 values"),
        ("v = sum([1 for i in range(0) for j in range(1000000000)])", "a comprehension over more than 1000 values"),
        ("v = sum([sum([1 for i in range(40)]) for j in range(40)])", "a comprehension over more than 1000 values"),
        ("v = sum([i for i in range(-3)])", "a comprehension"),
        ("v = sum(i for i in range(3))", "a generator expression"),
        ("v = g.outcome[1]", "one answer of a QuestionGroup"),
        ("r.outcome = [1, w]", "a store into a Range answer"),
        ("r.outcome = (1, 2)", "a store into a Range answer"),
        ("v = sum([i for i in range(3) if i])", "a comprehension"),
        ("v = sum([q for q in range(2)])", "a comprehension"),
        ("v = [i for i in range(3)]", "a comprehension"),
        ("v = (w := 1)", "an assignment expression (:=)"),
        ("v = w ** 2", "the operator '**'"),
        ("v = 2 ** w", "the operator '**'"),
        ("v = 2 ** q1.outcome", "the operator '**'"),
        ("v = w & 1", "the operator '&'"),
        ("v = w // w", "'//' by something other than a positive whole-number literal"),
        ("v = w % 0", "'%' by something other than a positive whole-number literal"),
        ("v = q", "an item read without '.outcome'"),
        ("v = len", "a name the sandbox binds used as a value"),
        ("v = t.outcome", "a text answer"),
        ("v = 1 if t.outcome else 0", "a text answer"),
        ("v = mx.outcome[0]", "a row or the whole list of an answer"),
        ("v = g.outcome", "a row or the whole list of an answer"),
        ("v = q.outcome[0]", "a subscript of an answer that holds no list"),
        ("v = g.outcome[w]", "a subscript other than a literal index into an answer"),
        ("v = r.outcome", "a Range answer read other than by '.low' or '.high'"),
        ("v = q.outcome.low", "'.low' of an answer that is not a Range"),
        ("v = q.title", "an attribute (.title)"),
        ("v = w.outcome", "an attribute or a subscript of something other than an item"),
        ("v = w[0]", "an attribute or a subscript of something other than an item"),
        ("q = 1", "an assignment to an item's name"),
        ("len = 1", "an assignment to a name the sandbox binds"),
        ("v, w = 1, 2", "tuple unpacking"),
        ("w.outcome = 1", "a store through something other than an item"),
        ("w[0] = 1", "a store into a subscript other than a cell of an answer"),
        ("q.title = 1", "a store into an attribute other than an item's '.outcome'"),
        ('t.outcome = "x"', "a store into a text answer"),
        ("g.outcome = [1, 2]", "a row or a whole list stored into an answer"),
        ("mx.outcome[0] = [1, 2]", "a row or a whole list stored into an answer"),
        ("mx.outcome[0][0] = [1]", "a list"),
        ("g.outcome[0] = 2", "a store into one answer of a QuestionGroup"),
        ("q.outcome = None", "a value that may be None"),
        ("r.outcome = 3", "a store into a Range answer"),
        ("v **= 2", "the '**=' update"),
        ("v &= 2", "the '&=' update"),
        ("v //= w", "'//=' by something other than a positive whole-number literal"),
        ('v += "x"', "a text value"),
        ("q.outcome += 1", "'+=' on something other than a variable"),
        ("len += 1", "an assignment to a name the sandbox binds"),
        ("v: int = 1", "an annotated assignment"),
        ("for i in range(3):\n    v = i", "a for loop"),
        ("while w:\n    w -= 1", "a while loop"),
        ("match w:\n    case x:\n        pass", "a match statement"),
        ("try:\n    v = 1\nfinally:\n    pass", "a try block"),
        ("with w:\n    pass", "a with block"),
        ("def f():\n    return 1", "a function definition"),
        ("del v", "a del statement"),
        ("assert w", "an assert statement"),
        ("q.from_outcome(1)", "q.from_outcome()"),
        ('"private"', "an expression used as a statement"),
        ("if q:\n    v = 1", "an item read without '.outcome'"),
        ("if w:\n    v = True", "a boolean literal"),
        ("if w:\n    pass\nelse:\n    v = None", "a value that may be None"),
    ],
)
def test_any_other_code_form_is_named(code: str, construct: str) -> None:
    assert _judge_code(code) == construct


@pytest.mark.unit
@pytest.mark.parametrize(
    ("code", "name", "construct"),
    [
        ("v = abs(w)", "abs", "abs(), a name some code binds"),
        ("v = int(w > 1)", "int", "int(), a name some code binds"),
        ("v = sum([w, 1])", "sum", "sum(), a name some code binds"),
        ("v = sum([w for i in range(2)])", "range", "a comprehension"),
    ],
)
def test_a_call_of_a_name_some_code_binds_is_outside(code: str, name: str, construct: str) -> None:
    assert _judge_code(code) is None
    assert _judge_code(code, frozenset({name})) == construct


@pytest.mark.unit
def test_one_statement_or_one_test_is_judged_on_its_own() -> None:
    module = ast.parse("v = 1\nif w == None:\n    v = [1]\nw = 2")
    kinds = {
        "items": ITEMS,
        "textareas": TEXTAREAS,
        "checkboxes": CHECKBOXES,
        "ranges": RANGES,
        "cells": CELLS,
        "reserved": RESERVED,
        "rebound": frozenset(),
    }

    assert outside_code_grammar(module, **kinds) == "a None test on a variable"
    assert outside_code_grammar(module.body[0], **kinds) is None
    assert outside_code_grammar(module.body[1].test, **kinds) == "a None test on a variable"
    assert outside_code_grammar(module.body[1].body[0], **kinds) == "a list"
    assert outside_code_grammar(module.body[2], **kinds) is None

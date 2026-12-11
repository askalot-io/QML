"""
Which condition and codeBlock constructs the static validator verifies, and the
warning for the rest.

Tests a postcondition no answer can satisfy (``v > 100`` with ``v`` at most 5)
when a codeBlock computes ``v`` with each construct:
- each form of the verified code grammar (arithmetic, ``//`` / ``%`` by a
  literal, the updates, a chained assignment, ``abs()``, a ternary, ``if`` /
  ``elif`` / ``else``, ``int(<comparison>)``, comparisons, ``in`` a literal
  list and ``and`` / ``or`` / ``not`` as a test, ``sum([...])`` over listed values, ``sum``
  over a comprehension on ``range()`` with literal bounds) is refused as
  ``infeasible_postcondition``
- each form outside it (``bool()``, ``while``, ``for``, ``match``, ``try``,
  tuple unpacking, ``len()``, a comprehension it cannot unroll, ``min()`` /
  ``max()`` / ``round()``, a method call, a keyword argument, ``**``, ``&``,
  ``//`` by a variable, a comparison or ``and`` / ``or`` stored as a value, a
  text value, ``None``, a boolean literal, a list, a
  dict, an annotated assignment, a walrus, a sandbox name, an item read
  without ``.outcome``) passes the gate with an ``inexact_condition`` warning
  naming ``v`` and the construct, and D4 counts the condition as degraded (#2492)
- the construct is carried through a copy (``w = bool(k)``, ``v = w + 1``)
  and through a write that may not run (``if k > 9: v = 0``); a later
  verified write clears it after a literal bound to a name (``v = k`` after
  ``v = "a"``), which cannot raise, and not after any other statement
  outside the grammar, which may stop the block before the write
- a statement outside the grammar leaves every item it reaches other than by
  reading one whole number of its answer unverified (a list or ``None``
  stored into a matrix cell, a row stored through, a method called on a
  Textarea, an augmented store into an answer), claims no reachability for an
  item it may answer, and leaves an item a comprehension's variable is named
  after alone; codeInit stopped by one keeps what it bound before, and so
  does any unit a statement stops that is outside the grammar (a store into a
  Range answer, a generator expression, a call of a built-in's name some code
  binds) or inside it over a value no number stands for (a text variable, a
  name bound only on a branch not taken); such a statement bounds no raise,
  and reaches every item its text names in any form (a ``match`` capture, a
  lambda's default value) but one it only reads a whole number of; a
  comprehension binds only the names its targets store, and the runner's own
  ``__output__`` is a name the sandbox binds
- an ``if`` test that only may raise on a blank answer is modelled exactly: the
  raise stops the block and neither branch runs, so a check only the ruled-out
  branch could satisfy is refused, and no claim contradicts a walk of the
  runtime; the exact reading holds only where every read in the test is a
  number whenever the test does not raise, so beside an answer the block
  itself writes, a cell, or a variable another block may have left ``None``
  the test stays a free choice and every verdict agrees with every walk,
  blanks included; a variable a branch gives a number after it copied a blank answer
  is not taken to raise when read; a test that does not lower leaves what
  either branch writes unverified, and so is an answer code stores through an
  unlowered construct (#2643)
- a warning never becomes a refusal
- each condition form inside the verified grammar finds a precondition no
  answer can satisfy (``unreachable_item``); each form outside it is left
  out whole: an impossible postcondition passes the gate with a
  ``skipped_condition`` naming the construct, no verdict is claimed, and D4
  counts the condition as degraded
- a Textarea text comparison in a precondition claims neither NEVER nor ALWAYS
  and is reported once, as a skipped condition
- every verified condition form lowers whole (none is left out), and a form
  inside the grammar the model cannot hold is still a skipped condition
- a comparison used as a number (an operand of arithmetic, of unary minus or
  of another comparison) is outside the grammar, while the arithmetic tick
  count of a Checkbox (``(c.outcome & 1) + (c.outcome & 2) // 2``) is verified
- an end read of a skipped Range raises as the runtime does, in a condition
  and in a codeBlock, where the raise is certain; ``&`` between two
  Checkbox answers is exact both ways, two distinct Checkboxes sharing an
  option included; a None test on one answer of a QuestionGroup or on one
  matrix cell is that answer left unanswered, and one on an answer the group
  or matrix does not hold (an index past its size, a negative one) is a
  skipped condition
- a condition outside the grammar leaves no formula in the build, and its
  finding, log line and coverage detail never quote an author's literal
- a condition reading a variable or an answer that code may leave holding no
  whole number (text, ``None``, a list's member, a builtin's result, a sandbox
  name, an aliased item's answer, a value written under an ``if`` on the item
  itself) is left out whole: it claims no NEVER, INFEASIBLE or ALWAYS where a
  walk of the runtime says otherwise, and its ``inexact_condition`` names what
  it read and the construct, never a literal the author wrote, whatever
  statement or value outside the code grammar holds the literal
- a postcondition left out does not hide what the item's other postconditions
  say about a blank answer

``VERIFIED`` and ``UNVERIFIED`` are the one list of verified codeBlock forms,
and ``PREDICATE_VERIFIED`` and ``PREDICATE_UNVERIFIED`` the one list of
verified condition forms (``askalot_qml/z3/grammar.py`` judges them): the
public QML syntax page (docs/public/knowledge-base/guide/qml-syntax.md) and the
qml-syntax plugin skill (§6.4-6.5) cite this file (#2452). These integration
tests run each construct through the publish gate, so the lists say what the
validator does, not what it is believed to do.
"""

import copy
import json
import logging

import pytest
import yaml
from askalot_qml.core.flow_processor import FlowProcessor
from askalot_qml.core.publish_gate import evaluate_publish_gate_content
from askalot_qml.core.qml_engine import QMLEngine
from askalot_qml.core.qml_loader import QMLLoader
from askalot_qml.models.qml_state import SOURCE_RESPONDENT, QMLState
from askalot_qml.z3 import ItemClassifier
from askalot_qml.z3.static_builder import UNMODELLED_FORM
from z3 import Solver, sat, unsat

from tests.helpers.soundness_fuzz import Case, explore, violations

#: codeBlock lines computing ``v`` from ``k`` (``q_a``'s answer, 0 to 5) that
#: the static model lowers: an impossible check through ``v`` is found.
VERIFIED: dict[str, str] = {
    "assignment": "v = k + 0",
    "abs": "v = abs(k)",
    "ternary": "v = k if k > 2 else 0",
    "if_else": "if k > 2:\n    v = k\nelse:\n    v = 0",
    "if_elif_else": "if k > 3:\n    v = k\nelif k > 1:\n    v = 1\nelse:\n    v = 0",
    "floor_division_and_modulo_by_a_literal": "v = k // 2 + k % 3",
    "augmented_assignment": "v = 1\nv += k\nv -= 1\nv *= 2",
    "int_of_comparison": "v = int(k > 3)",
    "sum_of_listed_values": "v = sum([k, 1])",
    "sum_over_range_comprehension": "v = sum([k for i in range(3)])",
    "chained_assignment": "v = u = k",
    "floor_division_and_modulo_updates": "v = k\nv //= 2\nv %= 3",
    "condition_as_a_test": "v = 1 if k in [1, 2] and not k > 3 or k == 5 else 0",
    "int_of_a_condition": "v = int(k in [1, 2] or not k)",
    "pass": "pass\nv = k",
}

#: codeBlock lines computing ``v`` that run but that the static model does
#: not lower, with the construct the warning names. A condition reading ``v``
#: is then left out, so an impossible check through it is not found.
UNVERIFIED: dict[str, tuple[str, str]] = {
    "bool": ("v = bool(k)", "bool()"),
    "while_loop": ("v = 0\nwhile v < k:\n    v = v + 1", "a while loop"),
    "for_loop": ("v = 0\nfor i in range(3):\n    v = v + k", "a for loop"),
    "tuple_unpacking": ("v, w = k, 0", "tuple unpacking"),
    "len": ("v = len([k, 1])", "len()"),
    "comprehension": ("v = sum([x for x in [k, 1]])", "a comprehension"),
    "min": ("v = min(k, 3)", "min()"),
    "max": ("v = max(k, 3)", "max()"),
    "round": ("v = round(k)", "round()"),
    "power": ("v = k ** 2", "'**'"),
    "text": ('v = "a"', "a text value"),
    "item_without_outcome": ("v = q_a", "an item read without '.outcome'"),
    "comparison_stored": ("v = k > 2", "a comparison used as a number"),
    "membership_stored": ("v = k in [1, 2]", "a comparison used as a number"),
    "junction_stored": ("v = k and 1", "'and', 'or' or 'not' used as a number"),
    "none": ("v = None", "a value that may be None"),
    "boolean_literal": ("v = True", "a boolean literal"),
    "list": ("v = [k]", "a list"),
    "dict": ("v = {1: k}", "a dict"),
    "subscript": ("v = [k][0]", "an attribute or a subscript of something other than an item"),
    "method_call": ("v = k.bit_length()", "k.bit_length()"),
    "keyword_argument": ("v = sum([k], start=0)", "sum() with anything but one positional argument"),
    "int_of_a_number": ("v = int(k)", "int() of something other than a comparison"),
    "sandbox_name": ("v = len", "a name the sandbox binds used as a value"),
    "generator_expression": ("v = sum(k for i in range(2))", "a generator expression"),
    "call_of_a_rebound_builtin": ("abs = 0\nv = abs(k)", "abs(), a name some code binds"),
    "floor_division_by_a_variable": ("v = k // k", "'//' by something other than a positive whole-number literal"),
    "power_update": ("v **= 2", "the '**=' update"),
    "mask": ("v = k & 1", "the operator '&'"),
    "annotated_assignment": ("v: int = k", "an annotated assignment"),
    "walrus": ("u = (v := k)", "an assignment expression (:=)"),
    "match": ("match k:\n    case 1:\n        v = 1", "a match statement"),
    "try": ("try:\n    v = k\nfinally:\n    pass", "a try block"),
}


def _document(code: str) -> str:
    """``q_a`` (Editbox 0 to 5, always answered) computes ``v`` with ``code``
    from ``k = q_a.outcome``; ``q_b``'s postcondition ``v > 100`` can never
    hold. codeInit binds ``v`` so no read of it raises (#2258)."""
    body = "\n".join(f"            {line}" for line in ["k = q_a.outcome", *code.splitlines()])
    return f"""qmlVersion: "2.0"
questionnaire:
  title: Unverified constructs
  codeInit: |
    v = 0
  blocks:
    - id: b
      title: B
      items:
        - id: q_a
          kind: Question
          title: "A?"
          input: {{control: Editbox, min: 0, max: 5}}
          postcondition:
            - predicate: q_a.outcome is not None
              hint: Please answer
          codeBlock: |
{body}
        - id: q_b
          kind: Question
          title: "B?"
          input: {{control: Editbox, min: 0, max: 10}}
          postcondition:
            - predicate: v > 100
              hint: Too big
"""


def _issues(result, issue_type: str) -> list[dict]:
    return [
        issue
        for issue in result.issues
        if issue["type"] == issue_type and issue["item_id"] == "q_b"
    ]


def _degraded(result) -> int:
    return result.quality_report["dimensions"]["verification_coverage"]["metrics"][
        "degraded_predicates"
    ]


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize("code", list(VERIFIED.values()), ids=list(VERIFIED))
def test_verified_form_refuses_an_impossible_check(code: str) -> None:
    result = evaluate_publish_gate_content(_document(code))

    assert not result.ok
    assert _issues(result, "infeasible_postcondition"), result.issues
    assert not _issues(result, "inexact_condition"), result.issues


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(("code", "construct"), list(UNVERIFIED.values()), ids=list(UNVERIFIED))
def test_condition_reading_an_unlowered_variable_is_flagged(code: str, construct: str) -> None:
    result = evaluate_publish_gate_content(_document(code))

    # A warning, never a refusal: what publishes today keeps publishing.
    assert result.ok, result.errors
    assert not _issues(result, "infeasible_postcondition")
    warnings = _issues(result, "inexact_condition")
    assert len(warnings) == 1, result.issues
    assert warnings[0]["severity"] == "warning"
    assert "'v'" in warnings[0]["message"]
    assert construct in warnings[0]["message"]
    assert _degraded(result) > 0


#: An ``if`` whose test only may raise on a blank answer is modelled exactly
#: (D188, #2643): the branch the test rules out would satisfy ``v > 100``, so
#: the check is impossible only because the test is read as written.
EXACT_BRANCH_TESTS: dict[str, str] = {
    "if_else": "if k >= 0:\n    v = 0\nelse:\n    v = 200",
    "if_elif_else": "if k > 5:\n    v = 200\nelif k >= 0:\n    v = 1\nelse:\n    v = 300",
    "arithmetic_in_the_test": "if k + 1 > 0:\n    v = 0\nelse:\n    v = 200",
    "nested": "if k >= 0:\n    if k > 5:\n        v = 200\n    else:\n        v = 0\nelse:\n    v = 200",
}

#: An ``if`` test the model does not lower: which branch ran is unknown, so
#: what either branch writes is unverified, named by the test's construct.
UNMODELLED_BRANCH_TESTS: dict[str, tuple[str, str]] = {
    "len": ("if len([k]) > 0:\n    v = 0\nelse:\n    v = 200", "len()"),
    "bool": ("if bool(k):\n    v = 0\nelse:\n    v = 200", "bool()"),
    "else_only": ("v = 0\nif max(k, 1) > 0:\n    pass\nelse:\n    v = 200", "max()"),
}


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize("code", list(EXACT_BRANCH_TESTS.values()), ids=list(EXACT_BRANCH_TESTS))
def test_a_branch_test_that_only_may_raise_is_modelled_exactly(code: str) -> None:
    result = evaluate_publish_gate_content(_document(code))

    assert not result.ok
    assert _issues(result, "infeasible_postcondition"), result.issues
    assert not _issues(result, "inexact_condition"), result.issues
    assert _degraded(result) == 0


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(
    ("code", "construct"), list(UNMODELLED_BRANCH_TESTS.values()), ids=list(UNMODELLED_BRANCH_TESTS)
)
def test_a_condition_under_an_unmodelled_branch_test_is_flagged(code: str, construct: str) -> None:
    result = evaluate_publish_gate_content(_document(code))

    assert result.ok, result.errors
    assert not _issues(result, "infeasible_postcondition")
    warnings = _issues(result, "inexact_condition")
    assert len(warnings) == 1, result.issues
    assert warnings[0]["severity"] == "warning"
    assert "'v'" in warnings[0]["message"]
    assert construct in warnings[0]["message"]
    assert _degraded(result) > 0


def _blankable_document(code: str, predicate: str) -> str:
    """``_document`` with ``q_a`` free to be left blank and ``q_b``'s check ``predicate``."""
    return (
        _document(code)
        .replace(
            "          postcondition:\n            - predicate: q_a.outcome is not None\n"
            "              hint: Please answer\n",
            "",
        )
        .replace("predicate: v > 100", f"predicate: {predicate}")
    )


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(
    ("code", "predicate"),
    [
        ("if k >= 0:\n    v = 0\nelse:\n    v = 200", "v > 100"),
        ("if k > 2:\n    v = 200\nelse:\n    v = 300", "v < 100"),
        ("w = 0\nif k > 2:\n    v = 200\nw = 200", "w > 100"),
        ("if k > 2:\n    v = 200\nelse:\n    if k + 1 > 9:\n        v = 0\n    else:\n        v = 300", "v < 100"),
    ],
    ids=["either_branch_low", "both_branches_high", "a_write_after_the_if", "nested_test"],
)
def test_a_branch_test_that_raises_on_a_blank_claims_nothing_the_walk_refutes(
    code: str, predicate: str
) -> None:
    """A blank ``q_a`` makes the test raise: the block stops, neither branch
    runs, and the runtime marks what the test guards unknown. The gate may
    call ``q_b``'s check impossible only when no respondent gets an answer to
    ``q_b`` accepted."""
    document = _blankable_document(code, predicate)
    result = evaluate_publish_gate_content(document)

    accepted = [
        answer
        for answer in (None, 0, 3, 5)
        if "q_b" in _walk(document, {"q_a": answer, "q_b": 5})[1]
    ]
    if _issues(result, "infeasible_postcondition"):
        assert not accepted, (accepted, result.issues)
    # The test is inside the grammar, so nothing here is left unverified.
    assert not _issues(result, "inexact_condition"), result.issues


#: ``k`` copies ``q_a``, a branch then gives it a number where ``q_a`` is blank,
#: and a later ordering or arithmetic read of it guards a store of 3 into
#: ``q_w``: with a blank ``q_a`` the read does not raise and the store runs.
RENUMBERED_AFTER_A_BLANK_COPY: dict[str, str] = {
    "branch_test": (
        "k = q_a.outcome\nq_w.outcome = 1\nif not q_a.outcome:\n    k = 5\n"
        "if k >= 5:\n    q_w.outcome = 3\nelse:\n    q_w.outcome = 0"
    ),
    "simple_statement": "k = q_a.outcome\nq_w.outcome = 1\nif not q_a.outcome:\n    k = 5\nq_w.outcome = k - 2",
}


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(
    "code", list(RENUMBERED_AFTER_A_BLANK_COPY.values()), ids=list(RENUMBERED_AFTER_A_BLANK_COPY)
)
def test_a_variable_given_a_number_after_a_blank_copy_is_not_taken_to_raise(code: str) -> None:
    """The ``None`` mark of a copy outlives a nested reassignment, so a read
    of the variable after one is no certain raise. An answer store carries no
    unknown mark, so the check on ``q_w`` is judged on its value: the gate
    may not call it impossible while a walk gets ``q_b`` accepted."""
    editbox = (
        '        - id: {0}\n          kind: Question\n          title: "{0}?"\n'
        "          input: {{control: Editbox, min: {1}, max: 3}}\n"
    )
    document = _items_document(
        editbox.format("q_a", 1)
        + editbox.format("q_w", 0)
        + _answered("q_w")
        + _radio("q_x", _answered("q_x"), _code(code))
        + _radio("q_b", _post("q_w.outcome == 3"))
    )
    assert "q_b" in _walk(document, {"q_a": None, "q_w": 0, "q_x": 1, "q_b": 1})[1]

    result = evaluate_publish_gate_content(document)

    assert not _issues(result, "infeasible_postcondition"), result.issues


def _question(item: str, control: dict, **fields) -> dict:
    return {"id": item, "kind": "Question", "title": item, "input": control, **fields}


def _radio_item(item: str, codes: tuple[int, ...] = (1, 2), **fields) -> dict:
    return _question(item, {"control": "Radio", "labels": {code: str(code) for code in codes}}, **fields)


def _editbox_item(item: str, **fields) -> dict:
    return _question(item, {"control": "Editbox", "min": 0, "max": 3}, **fields)


_GATE_MATRIX = {
    "id": "m",
    "kind": "MatrixQuestion",
    "title": "m",
    "rows": ["r1", "r2"],
    "columns": ["c1"],
    "input": {"control": "Radio", "labels": {1: "a", 2: "b"}},
}

#: An ``if`` test holding a read that may raise beside a read the model may
#: take for a number while the runtime holds ``None`` or another value: the
#: items, the answers each walk tries (a blank among them) and codeInit. In
#: each, a walk reaches ``g`` only through the branch the test guards, so a
#: test lowered as written over those reads would call ``g`` never asked.
RAISE_BESIDE_AN_UNTRACKED_READ: dict[str, tuple[list[dict], dict[str, list], str]] = {
    "an_answer_the_block_wrote_before_the_test": (
        [
            _radio_item("q", (1, 2, 3), codeBlock="q.outcome = 1 if q.outcome else 2\nif q.outcome > 1:\n    q.outcome = 3\n"),
            _radio_item("g", precondition=[{"predicate": "q.outcome == 3"}]),
        ],
        {"q": [None, 1, 2, 3], "g": [1]},
        "",
    ),
    "a_variable_another_block_left_none": (
        [
            _radio_item("q", codeBlock="x = q.outcome\n"),
            _radio_item("c"),
            _editbox_item("b", codeBlock="b.outcome = 1\nif c.outcome > 0 and not x and x != 0:\n    b.outcome = 2\n"),
            _radio_item("g", precondition=[{"predicate": "b.outcome == 2"}]),
        ],
        {"q": [None, 1, 2], "c": [None, 1], "b": [0, 1], "g": [1]},
        "x = 0\n",
    ),
    "a_cell_the_block_writes_after_the_test": (
        [
            _GATE_MATRIX,
            _editbox_item("b", codeBlock="b.outcome = 1\nif not m.outcome[1][0]:\n    b.outcome = 2\nm.outcome[1][0] = 1\n"),
            _radio_item("g", precondition=[{"predicate": "b.outcome == 2"}]),
        ],
        {"m": [[[1], [None]], [[1], [2]]], "b": [0, 1], "g": [1]},
        "",
    ),
    "an_answer_not_asked_yet": (
        [
            _radio_item("a", codeBlock="if a.outcome > 0 and not q.outcome:\n    v = 1\n", postcondition=[{"predicate": "a.outcome is not None", "hint": "h"}]),
            _radio_item("q", postcondition=[{"predicate": "q.outcome is not None", "hint": "h"}]),
            _radio_item("g", postcondition=[{"predicate": "v == 1", "hint": "h"}]),
        ],
        {"a": [1, 2], "q": [1, 2], "g": [1]},
        "v = 0\n",
    ),
    "an_answer_another_block_wrote": (
        [
            _radio_item("q", (1, 2, 3), codeBlock="q.outcome = 1 if q.outcome else 2\nq.outcome = q.outcome + 1\n"),
            _editbox_item("b", codeBlock="if q.outcome > 2:\n    b.outcome = 3\n"),
            _radio_item("g", precondition=[{"predicate": "b.outcome == 3"}]),
        ],
        {"q": [None, 1, 2, 3], "b": [0, 1], "g": [1]},
        "",
    ),
    "a_comment_read_beside_the_raising_read": (
        [
            {"id": "c", "kind": "Comment", "title": "c"},
            _radio_item("q"),
            _editbox_item("b", codeBlock="if q.outcome > 0 and not c.outcome and c.outcome != 0:\n    b.outcome = 3\n"),
            _radio_item("g", precondition=[{"predicate": "b.outcome == 3"}]),
        ],
        {"c": [None], "q": [1, 2], "b": [0, 1], "g": [1]},
        "",
    ),
    "a_variable_another_block_binds": (
        [
            _radio_item("q", codeBlock="n = 5\n"),
            _radio_item("s", precondition=[{"predicate": "q.outcome == 1"}], codeBlock="n = 0\n"),
            _editbox_item("b", codeBlock="if q.outcome + n > 5:\n    b.outcome = 3\n"),
            _radio_item("g", precondition=[{"predicate": "b.outcome == 3"}]),
        ],
        {"q": [None, 1, 2], "s": [1], "b": [0, 1], "g": [1]},
        "n = 0\n",
    ),
    "a_variable_a_branch_set_under_an_untracked_test": (
        [
            _radio_item("a", codeBlock="x = a.outcome\n"),
            _radio_item(
                "b",
                codeBlock="b.outcome = 1\nt = 0\nif not x and x != 0:\n    t = 1\nif t or a.outcome > 2:\n    b.outcome = 2\n",
                postcondition=[{"predicate": "b.outcome is not None", "hint": "h"}],
            ),
            _radio_item("g", postcondition=[{"predicate": "b.outcome == 2", "hint": "h"}]),
        ],
        {"a": [None, 1, 2], "b": [1], "g": [1]},
        "x = 0\n",
    ),
    "an_answer_a_condition_moves_later_in_the_walk": (
        [
            _radio_item(
                "q",
                postcondition=[
                    {"predicate": "q.outcome is not None", "hint": "h"},
                    {"predicate": "a.outcome == 1", "hint": "h"},
                ],
            ),
            _radio_item("a", codeBlock="if a.outcome > 0 and not q.outcome:\n    v = 1\n", postcondition=[{"predicate": "a.outcome is not None", "hint": "h"}]),
            _radio_item("g", postcondition=[{"predicate": "v == 1", "hint": "h"}]),
        ],
        {"q": [1, 2], "a": [1, 2], "g": [1]},
        "v = 0\n",
    ),
    "a_copy_of_a_variable_a_branch_set": (
        [
            _radio_item(
                "a",
                codeBlock="t = 0\nif not q.outcome:\n    t = 1\nu = t\nif a.outcome > 0 and u:\n    v = 1\n",
                postcondition=[{"predicate": "a.outcome is not None", "hint": "h"}],
            ),
            _radio_item("q", postcondition=[{"predicate": "q.outcome is not None", "hint": "h"}]),
            _radio_item("g", postcondition=[{"predicate": "v == 1", "hint": "h"}]),
        ],
        {"a": [1, 2], "q": [1, 2], "g": [1]},
        "v = 0\n",
    ),
    "a_branch_that_reads_an_answer_asked_later": (
        [
            _radio_item("a", codeBlock="if a.outcome > 0:\n    if q.outcome:\n        v = 0\n", postcondition=[{"predicate": "a.outcome is not None", "hint": "h"}]),
            _radio_item("q", postcondition=[{"predicate": "q.outcome is not None", "hint": "h"}]),
            _radio_item("g", postcondition=[{"predicate": "v == 1", "hint": "h"}]),
        ],
        {"a": [1, 2], "q": [1, 2], "g": [1]},
        "v = 1\n",
    ),
    "a_name_the_interpreter_drops_between_blocks": (
        [
            _radio_item("q", codeBlock="if q.outcome > 0 and __conditional_annotations__ == 1:\n    v = 0\n", postcondition=[{"predicate": "q.outcome is not None", "hint": "h"}]),
            _radio_item("g", postcondition=[{"predicate": "v == 1", "hint": "h"}]),
        ],
        {"q": [1, 2], "g": [1]},
        "v = 1\n__conditional_annotations__ = 1\n",
    ),
    "an_enclosing_test_on_an_answer_asked_later": (
        [
            _radio_item("a", codeBlock="if b.outcome:\n    if a.outcome > 0:\n        v = 0\n", postcondition=[{"predicate": "a.outcome is not None", "hint": "h"}]),
            _radio_item("b", postcondition=[{"predicate": "b.outcome is not None", "hint": "h"}]),
            _radio_item("g", postcondition=[{"predicate": "v == 1", "hint": "h"}]),
        ],
        {"a": [1, 2], "b": [1, 2], "g": [1]},
        "v = 1\n",
    ),
    "a_statement_before_the_test_that_stops_the_block": (
        [
            _radio_item("a", codeBlock="x = b.outcome + 1\nif a.outcome > 0:\n    v = 0\n", postcondition=[{"predicate": "a.outcome is not None", "hint": "h"}]),
            _radio_item("b", postcondition=[{"predicate": "b.outcome is not None", "hint": "h"}]),
            _radio_item("g", postcondition=[{"predicate": "v == 1", "hint": "h"}]),
        ],
        {"a": [1, 2], "b": [1, 2], "g": [1]},
        "v = 1\nx = 0\n",
    ),
    "a_copy_of_a_name_the_interpreter_drops": (
        [
            _radio_item("q", codeBlock="t = __conditional_annotations__\nif q.outcome > 0 and t == 1:\n    v = 0\n", postcondition=[{"predicate": "q.outcome is not None", "hint": "h"}]),
            _radio_item("g", postcondition=[{"predicate": "v == 1", "hint": "h"}]),
        ],
        {"q": [1, 2], "g": [1]},
        "v = 1\nt = 0\n__conditional_annotations__ = 1\n",
    ),
    "a_dunder_name_updated_before_the_test": (
        [
            _radio_item("q", codeBlock="__conditional_annotations__ += 1\nif q.outcome > 0:\n    v = 0\n", postcondition=[{"predicate": "q.outcome is not None", "hint": "h"}]),
            _radio_item("g", postcondition=[{"predicate": "v == 1", "hint": "h"}]),
        ],
        {"q": [1, 2], "g": [1]},
        "v = 1\n__conditional_annotations__ = 0\n",
    ),
    "a_code_init_python_refuses_to_run": (
        [
            _radio_item("q", codeBlock="v = 1\nif q.outcome > 0 and n:\n    v = 0\n", postcondition=[{"predicate": "q.outcome is not None", "hint": "h"}]),
            _radio_item("g", postcondition=[{"predicate": "v == 1", "hint": "h"}]),
        ],
        {"q": [1, 2], "g": [1]},
        "n = 1\nreturn\n",
    ),
    "a_code_init_that_stops_before_it_binds": (
        [
            _radio_item("q", codeBlock="v = 1\nif q.outcome > 0 and n == n:\n    v = 0\n", postcondition=[{"predicate": "q.outcome is not None", "hint": "h"}]),
            _radio_item("g", postcondition=[{"predicate": "v == 1", "hint": "h"}]),
        ],
        {"q": [1, 2], "g": [1]},
        "bad = {[]}\nn = 1\n",
    ),
    "an_answer_another_block_read_before_it_was_asked": (
        [
            _radio_item("a", codeBlock="if q.outcome != 1:\n    v = 1\n"),
            _radio_item("q", codeBlock="if q.outcome > 1:\n    v = 0\n", postcondition=[{"predicate": "q.outcome is not None", "hint": "h"}]),
            _radio_item("g", postcondition=[{"predicate": "v == 1", "hint": "h"}]),
        ],
        {"a": [1], "q": [1, 2], "g": [1]},
        "v = 0\n",
    ),
    "a_name_a_stopped_code_init_left_unbound_read_by_a_condition": (
        [
            _radio_item("q", codeBlock="v = 0\nif q.outcome < 0:\n    v = 1\n", postcondition=[{"predicate": "q.outcome is not None", "hint": "h"}]),
            _radio_item("g", postcondition=[{"predicate": "g.outcome == 1 and n == n and v == 1", "hint": "h"}]),
        ],
        {"q": [1, 2], "g": [1]},
        "v = 0\nbad = {[]}\nn = 1\n",
    ),
    "a_comment_whose_block_tests_its_own_answer": (
        [
            {"id": "c", "kind": "Comment", "title": "c", "codeBlock": "if not c.outcome and c.outcome != 0:\n    v = 1\n"},
            _radio_item("q", codeBlock="if q.outcome < 0:\n    v = 1\n", postcondition=[{"predicate": "q.outcome is not None", "hint": "h"}]),
            _radio_item("g", postcondition=[{"predicate": "g.outcome == 1 and v == 1", "hint": "h"}]),
        ],
        {"c": [None], "q": [1, 2], "g": [1]},
        "v = 0\n",
    ),
    "a_dunder_name_code_init_binds_read_by_a_condition": (
        [
            _radio_item("q", codeBlock="if q.outcome < 0:\n    v = 1\n", postcondition=[{"predicate": "q.outcome is not None", "hint": "h"}]),
            _radio_item(
                "g",
                postcondition=[{"predicate": "g.outcome == 1 and __conditional_annotations__ == 1 and v == 1", "hint": "h"}],
            ),
        ],
        {"q": [1, 2], "g": [1]},
        "v = 0\n__conditional_annotations__ = 1\n",
    ),
    "an_answer_a_condition_changes_through_a_method": (
        [
            _radio_item("q", codeBlock="if q.outcome > 1:\n    v = 1\n", postcondition=[{"predicate": "q.outcome is not None", "hint": "h"}]),
            _radio_item("m", postcondition=[{"predicate": "q.from_outcome(2) is None", "hint": "h"}]),
            _radio_item("g", postcondition=[{"predicate": "q.outcome == 2 and v == 0", "hint": "h"}]),
        ],
        {"q": [1], "m": [1], "g": [1]},
        "v = 0\n",
    ),
    "an_answer_a_condition_stores_through_a_comprehension": (
        [
            _radio_item("q", codeBlock="if q.outcome > 1:\n    v = 1\n", postcondition=[{"predicate": "q.outcome is not None", "hint": "h"}]),
            _radio_item("m", postcondition=[{"predicate": "[1 for p in [q] for p.outcome in [2]]", "hint": "h"}]),
            _radio_item("g", postcondition=[{"predicate": "q.outcome == 2 and v == 0", "hint": "h"}]),
        ],
        {"q": [1], "m": [1], "g": [1]},
        "v = 0\n",
    ),
    "a_comment_read_by_a_condition": (
        [
            _radio_item("q", codeBlock="if q.outcome < 0:\n    v = 1\n", postcondition=[{"predicate": "q.outcome is not None", "hint": "h"}]),
            {"id": "c", "kind": "Comment", "title": "c"},
            _radio_item("g", postcondition=[{"predicate": "g.outcome == 1 and v + 0 * c.outcome == 1", "hint": "h"}]),
        ],
        {"q": [1, 2], "c": [None], "g": [1]},
        "v = 0\n",
    ),
    "a_copy_assigned_again_before_the_test": (
        [
            _radio_item("q"),
            _editbox_item("b", codeBlock="b.outcome = 0\nk = q.outcome\nk = q.outcome if q.outcome else 3\nif k > 2:\n    b.outcome = 1\n"),
            _radio_item("g", precondition=[{"predicate": "b.outcome == 1"}]),
        ],
        {"q": [None, 1, 2], "b": [0, 1], "g": [1]},
        "k = 0\n",
    ),
}


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(
    ("items", "answers", "init"),
    list(RAISE_BESIDE_AN_UNTRACKED_READ.values()),
    ids=list(RAISE_BESIDE_AN_UNTRACKED_READ),
)
def test_a_raising_test_beside_an_untracked_read_claims_nothing_the_walks_refute(
    items: list[dict], answers: dict[str, list], init: str
) -> None:
    """The exact reading of a test that may raise (D188) holds only in a
    codeBlock the model holds whole (``_CodeReads.raises_exactly``): the free
    choice such a test otherwise gets also covers whatever else in the block
    the model reads otherwise than the runtime. In any other block the test
    stays a free choice, as it was: every answer combination is walked
    through the runtime, blanks included, and no verdict may contradict a
    walk."""
    questionnaire: dict = {"title": "t", "blocks": [{"id": "b0", "title": "B", "items": copy.deepcopy(items)}]}
    if init:
        questionnaire["codeInit"] = init
    document = QMLLoader(schema_path=None).load_from_string(
        yaml.safe_dump({"qmlVersion": "2.0", "questionnaire": questionnaire}, sort_keys=False)
    )
    case = Case(-1, document, answers)
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        facts = explore(case)
        found = violations(case, facts)
    finally:
        logging.disable(previous)

    assert "g" in facts.reached and "g" in facts.accepted
    assert not found, found



@pytest.mark.integration
@pytest.mark.z3
def test_an_outcome_stored_through_an_unlowered_construct_is_flagged() -> None:
    document = _items_document(
        _radio("q_a")
        + """        - id: q_c
          kind: Question
          title: "C?"
          input: {control: Editbox, min: 0, max: 300}
          codeBlock: |
            q_c.outcome = max(1, 2) * 100
        - id: q_d
          kind: Question
          title: "D?"
          input: {control: Editbox, min: 0, max: 10}
          postcondition:
            - predicate: q_c.outcome < 50
              hint: Too big
"""
    )
    result = evaluate_publish_gate_content(document)

    assert result.ok, result.errors
    warnings = [i for i in result.issues if i["type"] == "inexact_condition" and i["item_id"] == "q_d"]
    assert len(warnings) == 1, result.issues
    assert "'q_c.outcome'" in warnings[0]["message"]
    assert "max()" in warnings[0]["message"]

@pytest.mark.integration
@pytest.mark.z3
def test_a_copy_carries_the_construct_and_a_verified_write_clears_it() -> None:
    copied = evaluate_publish_gate_content(_document("u = bool(k)\nv = u + 1"))
    warnings = _issues(copied, "inexact_condition")
    assert len(warnings) == 1 and "bool()" in warnings[0]["message"], copied.issues

    for code in ("v = bool(k)\nif k > 9:\n    v = 0", "v = 0\nfor i in range(3):\n    v = v + k\nif k > 9:\n    v = 1"):
        partly = evaluate_publish_gate_content(_document(code))
        warnings = _issues(partly, "inexact_condition")
        assert len(warnings) == 1 and "'v'" in warnings[0]["message"], partly.issues

    # A literal bound to a name cannot raise, so the write after it runs.
    overwritten = evaluate_publish_gate_content(_document('v = "a"\nv = k'))
    assert _issues(overwritten, "infeasible_postcondition"), overwritten.issues
    assert not _issues(overwritten, "inexact_condition"), overwritten.issues
    assert _degraded(overwritten) == 0

    # Any other statement outside the grammar may raise where the model cannot
    # tell: the write after it is not certain to run, and clears nothing.
    stopped = evaluate_publish_gate_content(_document("v = bool(k)\nv = k"))
    warnings = _issues(stopped, "inexact_condition")
    assert len(warnings) == 1 and "bool()" in warnings[0]["message"], stopped.issues
    assert not _issues(stopped, "infeasible_postcondition"), stopped.issues


#: Preconditions of ``q_b`` no answer can satisfy, each written in a form of
#: the verified condition grammar: the item is found unreachable.
PREDICATE_VERIFIED: dict[str, str] = {
    "answer_read": "q_a.outcome > 5",
    "variable_read": "v > 100",
    "chained_ordering": "6 <= q_a.outcome <= 9",
    "in_a_literal_list": "q_a.outcome in [7, 8]",
    "in_a_literal_tuple": "q_a.outcome in (7, 8)",
    "not_in_a_literal_list": "q_a.outcome not in [0, 1, 2, 3, 4, 5]",
    "and_or_not": "not (q_a.outcome <= 5) or (q_a.outcome > 5 and v == 0)",
    "arithmetic": "q_a.outcome * 2 + 1 - v > 11",
    "floor_division_and_modulo_by_a_literal": "q_a.outcome // 2 > 2 or q_a.outcome % 3 > 2",
    "none_test_first": "q_a.outcome is not None and q_a.outcome > 5",
    "range_end": "r.outcome.low > 5",
    "matrix_cell": "m.outcome[0][1] > 3",
    "cell_none_test": "m.outcome[0][1] is not None and m.outcome[0][1] > 3",
    "checkbox_mask": "c1.outcome & 8 == 8",
    "and_between_two_checkbox_answers": "c1.outcome & c2.outcome != 0",
    "checkbox_tick_count": "(c1.outcome & 1) + (c1.outcome & 2) // 2 + (c1.outcome & 4) // 4 > 3",
}

#: Postconditions of ``q_b`` no answer can satisfy, in a form outside the
#: verified grammar, with the construct the warning names. The condition is
#: left out of the model whole, so no verdict about it is claimed.
PREDICATE_UNVERIFIED: dict[str, tuple[str, str]] = {
    "text_comparison": ('t.outcome == "yes" and q_a.outcome > 5', "a text comparison"),
    "string_literal_compared_with_a_number": ("q_a.outcome == 'x'", "a text comparison"),
    "call": ("sum([q_a.outcome, q_a.outcome]) > 10", "a call (sum)"),
    "ternary": ("(q_a.outcome if q_a.outcome > 1 else 0) > 5", "a ternary"),
    "comprehension": ("[x for x in [q_a.outcome]] == [9]", "a comprehension"),
    "container_holding_a_variable": (
        "q_a.outcome in [7, q_a.outcome + 9]",
        "'in' a container other than a literal list or tuple of whole numbers",
    ),
    "boolean_literal": ("q_a.outcome > 5 and q_a.outcome != False", "a boolean literal"),
    "chain_holding_in": ("0 <= q_a.outcome in [9]", "a chained comparison holding 'in', 'not in' or a None test"),
    "bitwise_and_on_other_answers": (
        "q_a.outcome & q_a.outcome == 9",
        "'&' on something other than Checkbox answers or a literal mask",
    ),
    "power": ("q_a.outcome ** 2 > 25", "the operator '**'"),
    "none_test_after_a_read": (
        "q_a.outcome > 5 and q_a.outcome is not None",
        "a None test after another read of the same answer",
    ),
    "none_test_not_guarding_a_later_read": (
        "q_a.outcome is None and q_a.outcome > 5",
        "a None test that does not guard the reads after it",
    ),
    "text_answer_in_arithmetic": ("t.outcome + 1 > 2 and q_a.outcome > 5", "a text answer in arithmetic"),
    "chained_none_test": ("5 < q_a.outcome != None", "a chained comparison holding 'in', 'not in' or a None test"),
    "negative_mask": ("c1.outcome & -1 > 100", "'&' by a negative number"),
    "range_end_of_another_answer": ("q_a.outcome.high > 5", "'.high' of an answer that is not a Range"),
    "and_as_a_number": ("(q_a.outcome and 1) > 5", "'and', 'or' or 'not' used as a number"),
    "comparison_as_a_number": ("(q_a.outcome == 1) + (q_a.outcome == 2) > 1", "a comparison used as a number"),
    "ordering_as_a_number": ("(q_a.outcome > 2) * 3 + (q_a.outcome != 0) > 4", "a comparison used as a number"),
    "bit_tests_as_numbers": (
        "((c1.outcome & 1) != 0) + ((c1.outcome & 2) != 0) + ((c1.outcome & 4) != 0) > 3",
        "a comparison used as a number",
    ),
    "comparison_of_comparisons": ("(q_a.outcome == 1) == (q_a.outcome == 2)", "a comparison used as a number"),
    "negated_comparison_as_a_number": ("-(q_a.outcome == 1) > 0", "a comparison used as a number"),
    "membership_as_a_number": ("(q_a.outcome in [1, 2]) + 0 > 1", "a comparison used as a number"),
    "chain_as_a_number": ("(0 <= q_a.outcome <= 5) + 0 > 1", "a comparison used as a number"),
    "none_test_as_a_number": ("(q_a.outcome is None) + 0 > 1", "a comparison used as a number"),
    "item_without_outcome": ("q_a > 5", "an item read without '.outcome'"),
}


def _predicate_document(predicate: str | None, *, kind: str = "postcondition") -> str:
    """``q_b`` carries ``predicate`` as its ``kind`` (no condition at all for
    ``None``); every item it may read is always answered (an Editbox ``q_a``
    0 to 5, a MatrixQuestion ``m`` coded 1 to 3, Checkboxes ``c1`` (1, 2, 4),
    ``c2`` (8, 16) and ``c3`` (1, 2), a Textarea ``t``) but the Range ``r``
    (0 to 5), whose whole answer is no verified read, and codeInit binds
    ``v = 0``."""
    condition = (
        ""
        if predicate is None
        else f"""          {kind}:
            - predicate: {predicate!r}
              hint: Checked
"""
    )
    answered = "\n".join(
        f"""        - id: {item}
          kind: {item_kind}
          title: "{item}?"
{extra}          input: {control}"""
        + (
            ""
            if item == "r"
            else f"""
          postcondition:
            - predicate: {item}.outcome is not None
              hint: Please answer"""
        )
        for item, item_kind, control, extra in (
            ("q_a", "Question", "{control: Editbox, min: 0, max: 5}", ""),
            ("r", "Question", "{control: Range, min: 0, max: 5}", ""),
            (
                "m",
                "MatrixQuestion",
                '{control: Radio, labels: {1: "Low", 2: "Mid", 3: "High"}}',
                '          rows: ["R1", "R2"]\n          columns: ["C1", "C2"]\n',
            ),
            ("c1", "Question", '{control: Checkbox, labels: {1: "A", 2: "B", 4: "C"}}', ""),
            ("c2", "Question", '{control: Checkbox, labels: {8: "D", 16: "E"}}', ""),
            ("c3", "Question", '{control: Checkbox, labels: {1: "A", 2: "B"}}', ""),
            ("t", "Question", "{control: Textarea}", ""),
        )
    )
    return f"""qmlVersion: "2.0"
questionnaire:
  title: Unverified condition constructs
  codeInit: |
    v = 0
  blocks:
    - id: b
      title: B
      items:
{answered}
        - id: q_b
          kind: Question
          title: "B?"
          input: {{control: Editbox, min: 0, max: 10}}
{condition}"""


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize("predicate", list(PREDICATE_VERIFIED.values()), ids=list(PREDICATE_VERIFIED))
def test_verified_condition_form_finds_an_impossible_gate(predicate: str) -> None:
    result = evaluate_publish_gate_content(_predicate_document(predicate, kind="precondition"))

    assert not result.ok
    assert _issues(result, "unreachable_item"), result.issues
    assert not _issues(result, "skipped_condition"), result.issues


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(
    ("predicate", "construct"), list(PREDICATE_UNVERIFIED.values()), ids=list(PREDICATE_UNVERIFIED)
)
def test_condition_outside_the_grammar_is_skipped_naming_the_construct(predicate: str, construct: str) -> None:
    result = evaluate_publish_gate_content(_predicate_document(predicate))

    # A warning, never a refusal: the interview still checks the condition.
    assert result.ok, result.errors
    assert not _issues(result, "infeasible_postcondition"), result.issues
    assert not _issues(result, "tautological_postcondition"), result.issues
    skipped = _issues(result, "skipped_condition")
    assert len(skipped) == 1, result.issues
    assert skipped[0]["severity"] == "warning"
    assert f"uses {construct}," in skipped[0]["message"]
    assert _degraded(result) > 0


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(
    ("predicate", "construct"), list(PREDICATE_UNVERIFIED.values()), ids=list(PREDICATE_UNVERIFIED)
)
def test_the_build_leaves_a_condition_outside_the_grammar_out_of_every_formula(
    predicate: str, construct: str
) -> None:
    # The build pass judges the condition itself: the gap is there before any
    # classification compiles it again, and the constraints are those of the
    # same questionnaire without the condition.
    builder = _engine(_predicate_document(predicate)).static_builder
    without = _engine(_predicate_document(None)).static_builder

    assert [gap.get("outside_grammar") for gap in builder.coverage_gaps.get("q_b", [])] == [construct]
    assert [str(c) for c in builder.get_constraints()] == [str(c) for c in without.get_constraints()]


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize("predicate", ["q_a != q_a.outcome", "q_a == q_a.outcome", "q_a >= 0"])
def test_an_item_read_without_outcome_claims_no_reachability(predicate: str) -> None:
    # The runtime compares the item itself, never its answer: no number
    # stands for it, so the gate is left to the interview.
    document = _predicate_document(predicate, kind="precondition")
    result = evaluate_publish_gate_content(document)

    assert result.ok, result.errors
    skipped = _issues(result, "skipped_condition")
    assert len(skipped) == 1 and "an item read without '.outcome'" in skipped[0]["message"], result.issues
    # Neither NEVER nor ALWAYS: an ALWAYS gate raises no finding, so the
    # classification itself is read.
    classification = ItemClassifier(_engine(document).static_builder).classify_all_items()["q_b"]
    assert classification["precondition"]["status"] == "CONDITIONAL"


@pytest.mark.integration
@pytest.mark.z3
def test_a_skipped_call_never_quotes_the_literal_it_is_called_on(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        result = evaluate_publish_gate_content(
            _predicate_document('"private survey text".strip()', kind="precondition")
        )

    skipped = _issues(result, "skipped_condition")
    assert len(skipped) == 1 and "uses a call (.strip)," in skipped[0]["message"], result.issues
    assert "a call (.strip)" in caplog.text
    reported = json.dumps([result.issues, result.quality_report], default=str)
    assert "a call (.strip)" in json.dumps(result.quality_report, default=str)
    assert "private" not in reported
    assert "private" not in caplog.text


@pytest.mark.integration
@pytest.mark.z3
def test_a_text_comparison_gate_claims_no_reachability() -> None:
    document = _predicate_document('t.outcome == "yes"', kind="precondition")
    result = evaluate_publish_gate_content(document)

    assert result.ok, result.errors
    skipped = _issues(result, "skipped_condition")
    assert len(skipped) == 1 and "a text comparison" in skipped[0]["message"], result.issues
    # One warning, not a second one for reading the Textarea's text.
    assert [issue["type"] for issue in result.issues if issue["item_id"] == "q_b"] == ["skipped_condition"]
    classification = ItemClassifier(_engine(document).static_builder).classify_all_items()["q_b"]
    assert classification["precondition"]["status"] == "CONDITIONAL"


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize("predicate", list(PREDICATE_VERIFIED.values()), ids=list(PREDICATE_VERIFIED))
def test_verified_condition_form_lowers_whole(predicate: str) -> None:
    builder = _engine(_predicate_document(predicate, kind="precondition")).static_builder

    _, exact = builder.compile_conditions_exactly(
        "q_b", builder.item_details["q_b"]["preconditions"], kind="precondition"
    )

    assert exact
    assert not builder.coverage_gaps.get("q_b"), builder.coverage_gaps


@pytest.mark.integration
@pytest.mark.z3
def test_a_verified_form_the_model_cannot_hold_is_still_a_skipped_condition() -> None:
    # A Textarea some code writes may hold a number, so its comparison with one
    # is not decided. Its own check reads the answer as submitted, so it is no
    # unverified read, and nothing more specific names why it did not lower.
    document = _items_document(
        '        - id: t\n          kind: Question\n          title: "T?"\n          input: {control: Textarea}\n'
        "          postcondition:\n            - predicate: t.outcome == 1\n              hint: Checked\n"
        "          codeBlock: |\n            t.outcome = 5\n"
    )

    result = evaluate_publish_gate_content(document)

    assert result.ok, result.errors
    skipped = [i for i in result.issues if i["type"] == "skipped_condition" and i["item_id"] == "t"]
    assert len(skipped) == 1 and UNMODELLED_FORM in skipped[0]["message"], result.issues
    assert _degraded(result) > 0


def _engine(document: str) -> QMLEngine:
    return QMLEngine(QMLState(QMLLoader(schema_path=None).load_from_string(document)))


def _gated_document(predicate: str, *, control: str = "Editbox") -> str:
    """``s`` (``control``, 0 to 5) is asked only when ``q_a`` is above 2, so
    it may be skipped (its answer then reads None), and an Editbox is never
    left blank; ``q_b`` is gated by ``predicate``."""
    refuses_a_blank = (
        """
          postcondition:
            - predicate: s.outcome is not None
              hint: Please answer"""
        if control == "Editbox"
        else ""
    )
    return f"""qmlVersion: "2.0"
questionnaire:
  title: An item that may be skipped
  blocks:
    - id: b
      title: B
      items:
        - id: q_a
          kind: Question
          title: "A?"
          input: {{control: Editbox, min: 0, max: 5}}
          postcondition:
            - predicate: q_a.outcome is not None
              hint: Please answer
        - id: s
          kind: Question
          title: "S?"
          input: {{control: {control}, min: 0, max: 5}}
          precondition:
            - predicate: q_a.outcome > 2{refuses_a_blank}
        - id: q_b
          kind: Question
          title: "B?"
          input: {{control: Editbox, min: 0, max: 10}}
          precondition:
            - predicate: {predicate!r}
"""


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(
    ("predicate", "status"),
    [
        # None.low raises before ``or 1`` is reached, which fails the gate
        # where s was skipped. A blank s only leaves the leaf unknown, which
        # ``or 1`` settles as true: without the raise each gate holds always.
        ("s.outcome.low <= s.outcome.high or 1", "CONDITIONAL"),
        ("s.outcome.low >= 0 or 1", "CONDITIONAL"),
        ("s.outcome.high <= 5 or 1", "CONDITIONAL"),
    ],
)
def test_an_end_read_of_a_skipped_range_raises_as_the_runtime(predicate: str, status: str) -> None:
    builder = _engine(_gated_document(predicate, control="Range")).static_builder

    classification = ItemClassifier(builder).classify_all_items()["q_b"]

    assert classification["precondition"]["status"] == status
    assert not builder.coverage_gaps.get("q_b"), builder.coverage_gaps


@pytest.mark.integration
@pytest.mark.z3
def test_and_between_two_checkbox_answers_is_exact_both_ways() -> None:
    # c1 declares 1, 2, 4 and c2 8, 16: no option can be ticked in both.
    disjoint = evaluate_publish_gate_content(_predicate_document("c1.outcome & c2.outcome == 0"))
    assert _issues(disjoint, "tautological_postcondition"), disjoint.issues

    # c1 with itself shares every option: overlap is possible and avoidable.
    builder = _engine(_predicate_document("c1.outcome & c1.outcome == 2", kind="precondition")).static_builder
    classification = ItemClassifier(builder).classify_all_items()["q_b"]
    assert classification["precondition"]["status"] == "CONDITIONAL"
    assert not builder.coverage_gaps.get("q_b"), builder.coverage_gaps

    # c1 and c3 are two Checkboxes that both declare 1 and 2: each is ticked
    # on its own, so the same option may be ticked in both or in one only.
    builder = _engine(_predicate_document("c1.outcome & c3.outcome != 0", kind="precondition")).static_builder
    classification = ItemClassifier(builder).classify_all_items()["q_b"]
    assert classification["precondition"]["status"] == "CONDITIONAL"
    assert not builder.coverage_gaps.get("q_b"), builder.coverage_gaps


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize("predicate", ["m.outcome[0][1] is None", "m.outcome[0][1] is not None"])
def test_a_none_test_on_a_matrix_cell_is_its_unanswered_choice(predicate: str) -> None:
    # The matrix is never left blank as a whole, and each cell may still be
    # left unanswered: neither test is decided.
    builder = _engine(_predicate_document(predicate, kind="precondition")).static_builder

    classification = ItemClassifier(builder).classify_all_items()["q_b"]

    assert classification["precondition"]["status"] == "CONDITIONAL"
    assert not builder.coverage_gaps.get("q_b"), builder.coverage_gaps


def _group_document(predicate: str, *, kind: str = "precondition") -> str:
    """QuestionGroup ``g`` (two Radio answers coded 1 to 3), never left
    blank as a whole, where each answer may still be left unanswered;
    ``q_b`` carries ``predicate`` as its ``kind`` (its gate, unless said)."""
    return f"""qmlVersion: "2.0"
questionnaire:
  title: A None test on one answer of a group
  blocks:
    - id: b
      title: B
      items:
        - id: g
          kind: QuestionGroup
          title: "G?"
          questions: ["A", "B"]
          input: {{control: Radio, labels: {{1: "Low", 2: "Mid", 3: "High"}}}}
          postcondition:
            - predicate: g.outcome is not None
              hint: Please answer
        - id: q_b
          kind: Question
          title: "B?"
          input: {{control: Editbox, min: 0, max: 10}}
          {kind}:
            - predicate: {predicate!r}
              hint: Checked
"""


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(
    ("predicate", "status"),
    [
        ("g.outcome is not None and g.outcome[1] is None", "CONDITIONAL"),
        ("g.outcome is not None and (g.outcome[1] is None or g.outcome[1] >= 1)", "ALWAYS"),
        ("g.outcome is not None and g.outcome[1] is not None and g.outcome[1] == None", "NEVER"),
        ("g.outcome is not None and g.outcome[0] != None and g.outcome[0] > 3", "NEVER"),
    ],
)
def test_a_none_test_on_one_answer_of_a_group_is_its_unanswered_choice(predicate: str, status: str) -> None:
    builder = _engine(_group_document(predicate)).static_builder

    classification = ItemClassifier(builder).classify_all_items()["q_b"]

    assert classification["precondition"]["status"] == status
    assert not builder.coverage_gaps.get("q_b"), builder.coverage_gaps


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(
    ("predicate", "kind"),
    [
        # g holds two answers: index 2 raises IndexError at runtime, and -1 is
        # answer 1 again, which the model holds under one index only.
        ("g.outcome[2] is None or 1", "precondition"),
        ("g.outcome is not None and (g.outcome[2] is None or 1)", "precondition"),
        ("g.outcome[-1] is None or 1", "precondition"),
        ("g.outcome[2] is None and 0", "postcondition"),
        # m holds two rows and two columns.
        ("m.outcome[0][2] is None or 1", "precondition"),
        ("m.outcome[-1][0] is None or 1", "precondition"),
        ("m.outcome[2][0] is None and 0", "postcondition"),
    ],
)
def test_a_none_test_on_an_answer_the_item_does_not_hold_is_a_skipped_condition(
    predicate: str, kind: str
) -> None:
    document = (_group_document if predicate.startswith("g.") else _predicate_document)(predicate, kind=kind)

    result = evaluate_publish_gate_content(document)

    # Neither ALWAYS (the gate fails on the IndexError) nor INFEASIBLE (the
    # check is waived on it) is claimed.
    assert result.ok, result.errors
    assert [issue["type"] for issue in result.issues if issue["item_id"] == "q_b"] == ["skipped_condition"]
    classification = ItemClassifier(_engine(document).static_builder).classify_all_items()["q_b"]
    if kind == "precondition":
        assert classification["precondition"]["status"] == "CONDITIONAL"
    else:
        assert classification["postcondition"]["invariant"] != "INFEASIBLE"


def _code_document(predicate: str, *, kind: str, init: str = "v = 0", code: str = "") -> str:
    """``q_a`` (Radio 1 or 2, always answered) runs ``code`` after codeInit's
    ``init``; ``q_b`` carries ``predicate`` as its ``kind``."""

    def block(key: str, source: str, indent: int) -> str:
        if not source:
            return ""
        lines = "".join(f"{' ' * (indent + 2)}{line}\n" for line in source.splitlines())
        return f"{' ' * indent}{key}: |\n{lines}"

    return f"""qmlVersion: "2.0"
questionnaire:
  title: Values that may hold text
{block("codeInit", init, 2)}  blocks:
    - id: b
      title: B
      items:
        - id: q_a
          kind: Question
          title: "A?"
          input: {{control: Radio, labels: {{1: "One", 2: "Two"}}}}
          postcondition:
            - predicate: q_a.outcome is not None
              hint: Please answer
{block("codeBlock", code, 10)}        - id: q_b
          kind: Question
          title: "B?"
          input: {{control: Editbox, min: 0, max: 10}}
          {kind}:
            - predicate: {predicate!r}
              hint: Checked
"""


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(
    "predicate",
    [
        # "" is falsy and equals no number: both operands hold at runtime.
        "not v and v != 0",
        # "" * 0 is "", which is not 0.
        "v * 0 != 0",
        "not v and v not in [0, 1]",
    ],
)
def test_a_gate_on_a_variable_that_may_hold_text_claims_no_reachability(predicate: str) -> None:
    document = _code_document(
        predicate, kind="precondition", init='v = ""', code="if q_a.outcome == 2:\n    v = 5"
    )

    result = evaluate_publish_gate_content(document)

    assert result.ok, result.errors
    assert not _issues(result, "unreachable_item"), result.issues
    warnings = _issues(result, "inexact_condition")
    assert len(warnings) == 1, result.issues
    assert "'v'" in warnings[0]["message"] and "a text value" in warnings[0]["message"]
    classification = ItemClassifier(_engine(document).static_builder).classify_all_items()["q_b"]
    assert classification["precondition"]["status"] == "CONDITIONAL"


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(
    ("init", "code"),
    [
        ('s = "a"\nt = s * 2', ""),
        ('s = "a"\nt = s + s', ""),
        ("t = 0", 's = "a"\nt = s * 2'),
    ],
    ids=["repeated", "joined", "in_a_codeblock"],
)
def test_text_carried_through_a_variable_into_arithmetic_is_still_text(init: str, code: str) -> None:
    # ``t`` is computed from ``s``, which holds text, so it is no verified
    # number either: the check reading it is left out. No number satisfies
    # it, so a ``t`` taken for one would make it infeasible, while at runtime
    # ordering text against a number raises and waives it.
    document = _code_document("t < 0 and t > 0", kind="postcondition", init=init, code=code)
    result = evaluate_publish_gate_content(document)

    assert not _issues(result, "infeasible_postcondition"), result.issues
    assert not [issue for issue in result.issues if issue["type"] == "global_unsat"], result.issues
    warnings = _issues(result, "inexact_condition")
    assert len(warnings) == 1, result.issues
    assert "'t'" in warnings[0]["message"] and "a text value" in warnings[0]["message"]
    classification = ItemClassifier(_engine(document).static_builder).classify_all_items()["q_b"]
    assert classification["postcondition"]["invariant"] == "CONSTRAINING"


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(
    "predicate", ["q_a.outcome < 0 and 0", "not q_a.outcome and q_a.outcome != 0"]
)
def test_an_answer_code_stores_text_into_is_read_unverified(predicate: str) -> None:
    result = evaluate_publish_gate_content(
        _code_document(predicate, kind="postcondition", code='q_a.outcome = "x"')
    )

    assert result.ok, result.errors
    assert not _issues(result, "infeasible_postcondition"), result.issues
    assert not [issue for issue in result.issues if issue["type"] == "global_unsat"], result.issues
    warnings = _issues(result, "inexact_condition")
    assert len(warnings) == 1, result.issues
    assert "'q_a.outcome'" in warnings[0]["message"] and "a text value" in warnings[0]["message"]
    assert _degraded(result) > 0


@pytest.mark.integration
@pytest.mark.z3
def test_an_items_own_check_judges_the_answer_as_submitted_whatever_code_stores() -> None:
    # Another item's condition on the answer claims nothing, a contradiction
    # included. The item's own check judges the answer as submitted, a number
    # of its domain, before any codeBlock stores into it.
    contradiction = evaluate_publish_gate_content(
        _code_document(
            "q_a.outcome == 1 and q_a.outcome == 2", kind="precondition", code='q_a.outcome = "x"'
        )
    )
    assert not _issues(contradiction, "unreachable_item"), contradiction.issues
    assert len(_issues(contradiction, "inexact_condition")) == 1, contradiction.issues

    own = _code_document("q_b.outcome >= 0", kind="postcondition", code='q_a.outcome = "x"').replace(
        "            - predicate: q_a.outcome is not None", "            - predicate: q_a.outcome > 5"
    )
    result = evaluate_publish_gate_content(own)
    assert [i["type"] for i in result.issues if i["item_id"] == "q_a" and i["severity"] == "error"] == [
        "infeasible_postcondition",
        "globally_false_postcondition",
    ], result.issues


@pytest.mark.integration
@pytest.mark.z3
def test_a_postcondition_left_out_keeps_the_others_refusal_of_a_blank() -> None:
    # q_a refuses a blank by its first postcondition; the second, outside the
    # grammar, says nothing about one. A gate reading q_a is then never
    # unknown: it holds for every answer the interview accepts.
    document = _predicate_document("q_a.outcome == q_a.outcome", kind="precondition").replace(
        "            - predicate: q_a.outcome is not None\n              hint: Please answer\n",
        "            - predicate: q_a.outcome is not None\n              hint: Please answer\n"
        "            - predicate: abs(q_a.outcome) >= 0\n              hint: Whole\n",
    )
    assert "abs(q_a.outcome)" in document

    classification = ItemClassifier(_engine(document).static_builder).classify_all_items()["q_b"]

    assert classification["precondition"]["status"] == "ALWAYS"


def _walk(document: str, answers: dict) -> tuple[list[str], list[str]]:
    """``(items the walk presented, items whose answer it accepted)`` when
    each presented item is given ``answers[item]``: the runtime's own verdict
    on one respondent."""
    state = QMLState(QMLLoader(schema_path=None).load_from_string(document))
    FlowProcessor(state)
    shown: list[str] = []
    accepted: list[str] = []
    while True:
        item = FlowProcessor.from_cached_state(state).get_current_item(state, backward=False)
        if item is None or item.get("isLast") or item["id"] in shown:
            return shown, accepted
        shown.append(item["id"])
        result = FlowProcessor.from_cached_state(state).process_item(
            state, item["id"], copy.deepcopy(answers[item["id"]]), source=SOURCE_RESPONDENT
        )
        if not result.get("success"):
            return shown, accepted
        accepted.append(item["id"])


def _radio(item: str, *rest: str) -> str:
    """Radio Question ``item`` (codes 1, 2) with the YAML fragments ``rest``."""
    return (
        f"        - id: {item}\n          kind: Question\n          title: \"{item}?\"\n"
        '          input: {control: Radio, labels: {1: "a", 2: "b"}}\n' + "".join(rest)
    )


def _pre(predicate: str) -> str:
    return f"          precondition:\n            - predicate: {predicate!r}\n"


def _post(predicate: str) -> str:
    return f"          postcondition:\n            - predicate: {predicate!r}\n              hint: Checked\n"


def _code(source: str) -> str:
    return "          codeBlock: |\n" + "".join(f"            {line}\n" for line in source.splitlines())


def _answered(item: str) -> str:
    return _post(f"{item}.outcome is not None")


_GROUP = """        - id: g
          kind: QuestionGroup
          title: "G?"
          questions: ["A", "B"]
          input: {control: Radio, labels: {1: "Low", 2: "Mid", 3: "High"}}
          postcondition:
            - predicate: g.outcome is not None
              hint: Please answer
"""

_MATRIX = """        - id: m
          kind: MatrixQuestion
          title: "M?"
          rows: ["R1"]
          columns: ["C1"]
          input: {control: Radio, labels: {1: "a", 2: "b"}}
"""

_TEXTAREA = '        - id: t\n          kind: Question\n          title: "t?"\n          input: {control: Textarea}\n'

_RANGE = """        - id: r
          kind: Question
          title: "r?"
          input: {control: Range, min: 0, max: 5}
"""


def _items_document(items: str, init: str = "") -> str:
    """One block of the item fragments ``items``, after codeInit ``init``."""
    code_init = "  codeInit: |\n" + "".join(f"    {line}\n" for line in init.splitlines()) if init else ""
    return (
        'qmlVersion: "2.0"\nquestionnaire:\n  title: Values code leaves unverified\n'
        f"{code_init}  blocks:\n    - id: b\n      title: B\n      items:\n{items}"
    )


#: Each: the document, the answers of one walk, the item judged with the kind
#: of its condition, whether that walk asks the item (a gate) or accepts its
#: answer (a check), and what the warning names. The verdict the validator
#: gave before reading an unverified value as no number is the opposite of
#: what the walk does, in every case.
UNVERIFIED_VALUES: dict[str, tuple[str, dict, str, str, bool, tuple[str, ...]]] = {
    # g holds two answers: ``g.outcome[2]`` raises before ``or 1`` is reached.
    "text_beside_a_raising_read": (
        _items_document(_GROUP + _code('s = ""') + _radio("z", _pre("g.outcome[2] == s or 1")) + _radio("w"), "s = 0"),
        {"g": [1, 2], "w": 1},
        "z", "precondition", False, ("'s'", "a text value"),
    ),
    # ``"xx" < 0`` raises, which waives the check.
    "augmented_text": (
        _items_document(_radio("a", _answered("a"), _code('v = 2\nv *= "x"')) + _radio("z", _post("v < 0 and 0"))),
        {"a": 1, "z": 1},
        "z", "postcondition", True, ("'v'", "a text value"),
    ),
    # ``"0b1" * 0`` is ``""``, which is not 0.
    "builtin_answering_text": (
        _items_document(_radio("a", _answered("a"), _code("v = bin(1)")) + _radio("z", _pre("v * 0 != 0"))),
        {"a": 1, "z": 1},
        "z", "precondition", True, ("'v'", "bin()"),
    ),
    "text_times_zero": (
        _items_document(_radio("a", _answered("a"), _code("v = str(1) * 0")) + _radio("z", _pre("not v and v != 0"))),
        {"a": 1, "z": 1},
        "z", "precondition", True, ("'v'", "str()"),
    ),
    "store_through_an_alias": (
        _items_document(_radio("q", _code('a = q\na.outcome = "x"')) + _radio("z", _pre("q.outcome * 0 != 0"))),
        {"q": 1, "z": 1},
        "z", "precondition", True, ("'q.outcome'", "an item read without '.outcome'"),
    ),
    "member_of_a_list_stored_into": (
        _items_document(
            _radio("a", _answered("a"), _code('arr = [0]\narr[0] = ""\nv = arr[0]')) + _radio("z", _pre("not v and v != 0"))
        ),
        {"a": 1, "z": 1},
        "z", "precondition", True, ("'v'", "a container or an object"),
    ),
    "answer_stored_from_text": (
        _items_document(_radio("q", _code("q.outcome = s * 0")) + _radio("z", _pre("q.outcome not in [0, 1, 2]")), 's = "x"'),
        {"q": 1, "z": 1},
        "z", "precondition", True, ("'q.outcome'", "a text value"),
    ),
    "ternary_over_a_text_answer": (
        _items_document(
            _radio("q", _code('q.outcome = "x"\nv = 1 if q.outcome * 0 != 0 else 0')) + _radio("z", _pre("v == 1")), "v = 0"
        ),
        {"q": 1, "z": 1},
        "z", "precondition", True, ("'v'", "a text value"),
    ),
    # ``len`` is the sandbox's function: ``len * 0`` raises, which waives the check.
    "sandbox_name": (
        _items_document(_radio("a") + _radio("z", _post("len * 0 != 0"))),
        {"a": 1, "z": 1},
        "z", "postcondition", True, ("'len'", "a name no codeInit or codeBlock assigns"),
    ),
    # ``None`` is falsy and equals no number.
    "none_stored_on_a_branch": (
        _items_document(
            _radio("a", _answered("a"), _code("if a.outcome == 1:\n    k = None")) + _radio("z", _pre("not k and k != 0")),
            "k = 1",
        ),
        {"a": 1, "z": 1},
        "z", "precondition", True, ("'k'", "a value that may be None"),
    ),
    # s is asked only when a is 2: skipped, its answer is ``None``, and so is the copy.
    "copy_of_a_skipped_answer": (
        _items_document(
            _radio("a", _answered("a"))
            + _radio("s", _pre("a.outcome == 2"), _answered("s"))
            + _radio("b", _code("k = s.outcome"))
            + _radio("z", _pre("not k and k != 0")),
            "k = 1",
        ),
        {"a": 1, "b": 1, "z": 1},
        "z", "precondition", True, ("'k'", "a value that may be None"),
    ),
    # codeInit's value is what a skipped q still holds.
    "answer_codeinit_stores": (
        _items_document(
            _radio("a", _answered("a")) + _radio("q", _pre("a.outcome == 2")) + _radio("z", _pre("q.outcome == 9")),
            "q.outcome = 9",
        ),
        {"a": 1, "z": 1},
        "z", "precondition", True, ("'q.outcome'", "a value codeInit stores"),
    ),
    "answer_stored_inside_a_loop": (
        _items_document(
            _radio("a", _answered("a"), _code("for i in range(1):\n    q.outcome = 9"))
            + _radio("q", _pre("a.outcome == 2"))
            + _radio("z", _pre("q.outcome == 9"))
        ),
        {"a": 1, "z": 1},
        "z", "precondition", True, ("'q.outcome'", "a for loop"),
    ),
    "method_called_on_the_item": (
        _items_document(
            _radio("a", _answered("a"), _code('q.from_outcome("x")')) + _radio("q") + _radio("z", _pre("q.outcome * 0 != 0"))
        ),
        {"a": 1, "z": 1},
        "z", "precondition", True, ("'q.outcome'", "q.from_outcome()"),
    ),
    # ``[] * 0`` is ``[]``, which is not 0.
    "list_stored_into_a_matrix_cell": (
        _items_document(_MATRIX + _code("m.outcome[0][0] = [1]") + _radio("z", _pre("m.outcome[0][0] * 0 != 0"))),
        {"m": [[1]], "z": 1},
        "z", "precondition", True, ("'m.outcome'", "a list"),
    ),
    "none_stored_into_a_matrix_cell": (
        _items_document(
            _MATRIX + _code("m.outcome[0][0] = None") + _radio("z", _pre("not m.outcome[0][0] and m.outcome[0][0] != 0"))
        ),
        {"m": [[1]], "z": 1},
        "z", "precondition", True, ("'m.outcome'", "a value that may be None"),
    ),
    # The row is the answer's own list: the store through it writes the cell.
    "row_of_a_matrix_stored_through": (
        _items_document(
            _MATRIX + _code('row = m.outcome[0]\nrow[0] = "x"') + _radio("z", _pre("m.outcome[0][0] * 0 != 0"))
        ),
        {"m": [[1]], "z": 1},
        "z", "precondition", True, ("'m.outcome'", "a row or the whole list of an answer"),
    ),
    # ``n`` is None in another unit: falsy and equal to no number.
    "none_tested_in_another_unit": (
        _items_document(
            _radio("a", _answered("a"), _code("v = 1 if not n and n != 0 else 0")) + _radio("z", _pre("v == 1")),
            "n = None\nv = 0",
        ),
        {"a": 1, "z": 1},
        "z", "precondition", True, ("'v'", "a value that may be None"),
    ),
    # The Textarea is answered by the call, with a number.
    "method_called_on_a_textarea": (
        _items_document(
            _radio("a", _answered("a"), _code("t.from_outcome(1)")) + _TEXTAREA + _radio("z", _pre("t.outcome == 1"))
        ),
        {"a": 1, "z": 1},
        "z", "precondition", True, ("'t.outcome'", "t.from_outcome()"),
    ),
    # ``len`` stays the sandbox's function: the branch never runs.
    "sandbox_name_bound_on_a_dead_branch": (
        _items_document(_radio("a") + _radio("z", _post("len * 0 != 0")), "if False:\n    len = 1"),
        {"a": 1, "z": 1},
        "z", "postcondition", True, ("'len'", "an assignment to a name the sandbox binds"),
    ),
    # codeInit stops at the division and keeps ``v`` as it was.
    "codeinit_stopped_before_a_rebinding": (
        _items_document(_radio("a", _answered("a")) + _radio("z", _pre("not v and v != 0")), "v = None\nd = 1 // 0\nv = 1"),
        {"a": 1, "z": 1},
        "z", "precondition", True, ("'v'", "a value that may be None"),
    ),
    # ``sum([], start=[])`` is ``[]``.
    "keyword_argument": (
        _items_document(
            _radio("a", _answered("a"), _code("v = sum([], start=[])")) + _radio("z", _pre("not v and v != 0")), "v = 1"
        ),
        {"a": 1, "z": 1},
        "z", "precondition", True, ("'v'", "sum() with anything but one positional argument"),
    ),
    "match_capture": (
        _items_document(
            _radio("a", _answered("a"), _code("match 1:\n    case captured:\n        pass"))
            + _radio("z", _pre("captured == 1"))
        ),
        {"a": 1, "z": 1},
        "z", "precondition", True, ("'captured'", "a match statement"),
    ),
    "power_update_of_an_answer": (
        _items_document(_radio("q", _answered("q"), _code("q.outcome **= 2")) + _radio("z", _pre("q.outcome == 4"))),
        {"q": 2, "z": 1},
        "z", "precondition", True, ("'q.outcome'", "'**=' on something other than a variable"),
    ),
    # The codeBlock lowering holds no QuestionGroup answer.
    "answer_of_a_group_read_in_code": (
        _items_document(_GROUP + _radio("c", _code("v = g.outcome[0]")) + _radio("z", _pre("v == 2")), "v = 0"),
        {"g": [2, 1], "c": 1, "z": 1},
        "z", "precondition", True, ("'v'", "one answer of a QuestionGroup"),
    ),
    # The item is never equal to its answer, so the branch runs.
    "written_under_a_test_of_the_item_itself": (
        _items_document(
            _radio("q", _answered("q"), _code("if q != q.outcome:\n    v = 1")) + _radio("z", _post("v == 1")), "v = 0"
        ),
        {"q": 1, "z": 1},
        "z", "postcondition", True, ("'v'", "an item read without '.outcome'"),
    ),
}


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(
    ("document", "answers", "item", "kind", "holds", "named"),
    list(UNVERIFIED_VALUES.values()),
    ids=list(UNVERIFIED_VALUES),
)
def test_a_condition_reading_an_unverified_value_claims_nothing_the_walk_refutes(
    document: str, answers: dict, item: str, kind: str, holds: bool, named: tuple[str, ...]
) -> None:
    shown, accepted = _walk(document, answers)
    assert (item in (shown if kind == "precondition" else accepted)) is holds

    classification = ItemClassifier(_engine(document).static_builder).classify_all_items()[item]
    if kind == "precondition":
        assert classification["precondition"]["status"] == "CONDITIONAL"
    else:
        assert classification["postcondition"]["invariant"] == "CONSTRAINING"
    result = evaluate_publish_gate_content(document)
    warnings = [i for i in result.issues if i["type"] == "inexact_condition" and i["item_id"] == item]
    assert len(warnings) == 1, result.issues
    for name in named:
        assert name in warnings[0]["message"]


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize("code", ['al = b\nal.outcome = "x"', 'b.from_outcome("x")'], ids=["alias", "method"])
def test_an_item_code_may_answer_outside_the_model_is_not_claimed_always_asked(code: str) -> None:
    # The store answers b before the walk reaches it, so b is never asked,
    # though it has no gate: no number of the model says when that happens.
    document = _items_document(_radio("a", _answered("a"), _code(code)) + _radio("b") + _radio("w"))
    assert _walk(document, {"a": 1, "w": 1})[0] == ["a", "w"]

    classification = ItemClassifier(_engine(document).static_builder).classify_all_items()

    assert classification["b"]["precondition"]["status"] == "CONDITIONAL"
    assert classification["w"]["precondition"]["status"] == "ALWAYS"


#: Each: the document, the answers of one walk, an item a statement outside the
#: code grammar may answer before the walk reaches it, and whether that walk
#: asks it. When the store happens is not known, so no reachability is claimed.
REACHED_OUTSIDE_THE_GRAMMAR: dict[str, tuple[str, dict, str, bool]] = {
    # The call answers the Textarea, which the walk then never asks.
    "method_called_on_a_textarea": (
        _items_document(_radio("a", _answered("a"), _code("t.from_outcome(1)")) + _TEXTAREA + _radio("w")),
        {"a": 1, "w": 1},
        "t", False,
    ),
    # codeInit's call sets the baseline, so the same value stored later
    # changes nothing and the walk still asks q.
    "baseline_set_by_a_codeinit_call": (
        _items_document(_radio("a", _answered("a"), _code("q.outcome = 1")) + _radio("q") + _radio("w"), "q.from_outcome(1)"),
        {"a": 1, "q": 1, "w": 1},
        "q", True,
    ),
    # The capture rebinds ``q`` to a number, which the runtime reads as its answer.
    "match_capture_named_as_the_item": (
        _items_document(_radio("a", _answered("a"), _code("match a:\n    case q:\n        pass")) + _radio("q") + _radio("w")),
        {"a": 1, "w": 1},
        "q", False,
    ),
    # A default value runs where the lambda is written, not in its body.
    "method_called_in_a_lambda_default": (
        _items_document(
            _radio("a", _answered("a"), _code("(lambda q=q.from_outcome(1): 0)()")) + _radio("q") + _radio("w")
        ),
        {"a": 1, "w": 1},
        "q", False,
    ),
    "whole_list_stored_into_a_group": (
        _items_document(_radio("a", _answered("a"), _code("g.outcome = [1, 2]")) + _GROUP + _radio("w")),
        {"a": 1, "w": 1},
        "g", False,
    ),
}


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(
    ("document", "answers", "item", "asked"),
    list(REACHED_OUTSIDE_THE_GRAMMAR.values()),
    ids=list(REACHED_OUTSIDE_THE_GRAMMAR),
)
def test_an_item_a_statement_outside_the_code_grammar_reaches_claims_no_reachability(
    document: str, answers: dict, item: str, asked: bool
) -> None:
    assert (item in _walk(document, answers)[0]) is asked

    classification = ItemClassifier(_engine(document).static_builder).classify_all_items()

    assert classification[item]["precondition"]["status"] == "CONDITIONAL"


#: Each: a document whose code sets ``flag`` to 1 after a statement that stops
#: it on the walk given, and the kind of ``z``'s condition, which holds only
#: while ``flag`` is still 0. The statement is outside the code grammar, or
#: inside it and reading what no number stands for.
STOPPED_BEFORE_A_WRITE: dict[str, tuple[str, dict, str]] = {
    # ``x`` is bound on a branch that never runs, so reading it raises.
    "name_bound_on_a_branch_not_taken": (
        _items_document(
            _radio("a", _answered("a")) + _radio("z", _pre("flag == 0")), "flag = 0\nif 0:\n    x = 1\ny = x\nflag = 1"
        ),
        {"a": 1, "z": 1},
        "precondition",
    ),
    # The runtime refuses a Range pair that is no list, or is out of order.
    "tuple_stored_into_a_range": (
        _items_document(_RANGE + _code("r.outcome = (1, 2)\nflag = 1") + _radio("z", _post("flag == 0")), "flag = 0"),
        {"r": [1, 2], "z": 1},
        "postcondition",
    ),
    "reversed_pair_stored_into_a_range": (
        _items_document(_RANGE + _code("r.outcome = [2, 1]\nflag = 1") + _radio("z", _post("flag == 0")), "flag = 0"),
        {"r": [1, 2], "z": 1},
        "postcondition",
    ),
    # A generator's body is a scope the sandbox gives no variable.
    "generator_reading_a_variable": (
        _items_document(
            _radio("a", _answered("a"), _code("k = 2\ntotal = sum(k for i in range(1))\nflag = 1"))
            + _radio("z", _post("flag == 0")),
            "flag = 0",
        ),
        {"a": 1, "z": 1},
        "postcondition",
    ),
    "call_of_a_rebound_builtin": (
        _items_document(
            _radio("a", _answered("a"), _code("abs = 0\nx = abs(-1)\nflag = 1")) + _radio("z", _post("flag == 0")),
            "flag = 0",
        ),
        {"a": 1, "z": 1},
        "postcondition",
    ),
    # ``abs("x")`` raises: the statement is of the grammar, its input is not.
    "verified_form_over_a_text_variable": (
        _items_document(
            _radio("a", _answered("a"), _code("v = abs(s)\nflag = 1")) + _radio("z", _post("flag == 0")),
            's = "x"\nflag = 0',
        ),
        {"a": 1, "z": 1},
        "postcondition",
    ),
}


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(
    ("document", "answers", "kind"), list(STOPPED_BEFORE_A_WRITE.values()), ids=list(STOPPED_BEFORE_A_WRITE)
)
def test_a_write_after_a_statement_that_may_stop_is_not_taken_to_have_run(
    document: str, answers: dict, kind: str
) -> None:
    shown, accepted = _walk(document, answers)
    assert "z" in (shown if kind == "precondition" else accepted)

    classification = ItemClassifier(_engine(document).static_builder).classify_all_items()["z"]

    if kind == "precondition":
        assert classification["precondition"]["status"] == "CONDITIONAL"
    else:
        assert classification["postcondition"]["invariant"] == "CONSTRAINING"


@pytest.mark.integration
@pytest.mark.z3
def test_a_statement_outside_the_code_grammar_bounds_no_raise() -> None:
    # ``"%s" % None`` raises nothing, though arithmetic on ``None`` would: where
    # q is skipped the block still runs on and sets ``flag``, a world the
    # model keeps.
    document = _items_document(
        _radio("a", _answered("a"))
        + _radio("q", _pre("a.outcome == 1"), _answered("q"))
        + _radio("c", _code('s = "%s" % q.outcome\nflag = 1'))
        + _radio("z", _pre("flag == 1 and a.outcome == 2")),
        "flag = 0",
    )
    assert "z" in _walk(document, {"a": 2, "c": 1, "z": 1})[0]

    builder = _engine(document).static_builder
    written = builder.z3_vars[f"flag_{builder.version_history['flag'][-1][0]}"]
    solver = Solver(ctx=builder.ctx)
    solver.add(builder.get_full_base(), builder._visited_sentinel("c"), builder.skip_choice("q"), written == 1)
    assert solver.check() == sat


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(
    ("document", "gate"),
    [
        (_MATRIX + _code("print(m.outcome[-1][0])"), "m.outcome[0][0] == 1"),
        (_radio("a", _answered("a"), _code("assert all(v for v in [1])\nv += 0")), "v == 3"),
    ],
    ids=["cell_read_by_a_negative_index", "comprehension_variable_named_as_a_variable"],
)
def test_a_statement_outside_the_code_grammar_costs_only_what_it_reaches(document: str, gate: str) -> None:
    # One whole number of an answer read from the end reaches no item, and a
    # comprehension's own variable binds nothing outside it.
    result = evaluate_publish_gate_content(_items_document(document + _radio("z", _pre(gate)), "v = 3"))

    assert not [i for i in result.issues if i["type"] == "inexact_condition"], result.issues


@pytest.mark.integration
@pytest.mark.z3
def test_a_store_through_an_alias_writes_only_what_an_alias_can_hold() -> None:
    # Only ``a`` is ever read without ``.outcome``, so the alias store may write
    # ``a`` alone: the matrix keeps its model, an unanswered cell included.
    matrix = _MATRIX.replace('rows: ["R1"]', 'rows: ["R1", "R2"]')
    document = _items_document(
        matrix
        + _radio("a", _answered("a"), _code("al = a\nal.outcome = 1"))
        + _radio("z", _pre("not m.outcome[1][0]"))
    )
    assert "z" in _walk(document, {"m": [[1], [None]], "a": 1, "z": 1})[0]
    assert "z" not in _walk(document, {"m": [[1], [2]], "a": 1, "z": 1})[0]

    builder = _engine(document).static_builder

    assert ItemClassifier(builder).classify_all_items()["z"]["precondition"]["status"] == "CONDITIONAL"
    assert not builder.coverage_gaps.get("z")


@pytest.mark.integration
@pytest.mark.z3
def test_a_comprehension_variable_named_as_an_item_leaves_the_item_verified() -> None:
    # The comprehension's ``q`` is its own variable: the Radio ``q`` is never
    # reached by it, and the gate on its answer keeps its verdict.
    document = _items_document(
        _radio("q", _answered("q"), _code("total = sum([q for q in range(2)])")) + _radio("z", _pre("q.outcome > 9"))
    )
    assert "z" not in _walk(document, {"q": 1, "z": 1})[0]

    result = evaluate_publish_gate_content(document)

    found = {issue["type"] for issue in result.issues if issue["item_id"] == "z"}
    assert "unreachable_item" in found and "inexact_condition" not in found, result.issues


@pytest.mark.integration
@pytest.mark.z3
def test_a_comprehension_target_that_stores_no_name_binds_none() -> None:
    # ``for t.marker in …`` stores an attribute: ``t`` there is the Textarea,
    # which the statement then answers through the list it built.
    document = _items_document(
        _TEXTAREA + _code("[t for t.marker in [0]][0].outcome = 1") + _radio("z", _pre("t.outcome == 1"))
    )
    assert "z" in _walk(document, {"t": "x", "z": 1})[0]

    classification = ItemClassifier(_engine(document).static_builder).classify_all_items()["z"]

    assert classification["precondition"]["status"] == "CONDITIONAL"


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize("value", ["1", "abs(1)"])
def test_a_variable_named_as_the_runners_output_is_never_verified(value: str) -> None:
    # The runner overwrites ``__output__`` and the walk removes it, so the gate
    # reads a name nothing holds and is skipped at runtime.
    document = _items_document(
        _radio("a", _answered("a")) + _radio("z", _pre("__output__ == 1")) + _radio("w"), f"__output__ = {value}"
    )
    assert "z" not in _walk(document, {"a": 1, "z": 1, "w": 1})[0]

    classification = ItemClassifier(_engine(document).static_builder).classify_all_items()["z"]

    assert classification["precondition"]["status"] == "CONDITIONAL"


@pytest.mark.integration
@pytest.mark.z3
def test_an_unverified_read_is_reported_beside_a_verdict_another_condition_gives() -> None:
    # q_b is unreachable by its first gate alone. The second, left out for
    # reading text, is still reported: the NEVER says nothing about it.
    document = _code_document("v == 1", kind="precondition", init='v = ""', code="if q_a.outcome == 2:\n    v = 5").replace(
        "            - predicate: 'v == 1'", "            - predicate: q_a.outcome > 2\n            - predicate: 'v == 1'"
    )
    assert "q_a.outcome > 2" in document

    result = evaluate_publish_gate_content(document)

    assert _issues(result, "unreachable_item"), result.issues
    warnings = _issues(result, "inexact_condition")
    assert len(warnings) == 1 and "'v'" in warnings[0]["message"], result.issues


@pytest.mark.integration
@pytest.mark.z3
def test_a_codeblock_stops_at_an_end_read_of_a_skipped_range() -> None:
    # r is skipped unless a is 2, and then ``r.outcome.low`` raises: the block
    # stops and ``v`` keeps 0, so w's check holds on that walk.
    document = _items_document(
        _radio("a", _answered("a"))
        + _RANGE
        + _pre("a.outcome == 2")
        + _radio("z", _code("x = r.outcome.low\nv = 1"))
        + _radio("w", _post("v == 0")),
        "v = 0",
    )
    assert "w" in _walk(document, {"a": 1, "z": 1, "w": 1})[1]
    assert "w" not in _walk(document, {"a": 2, "r": [1, 2], "z": 1, "w": 1})[1]

    classification = ItemClassifier(_engine(document).static_builder).classify_all_items()["w"]

    assert classification["postcondition"]["invariant"] == "CONSTRAINING"

    # The raise is certain, not only possible: no world where z's block ran
    # over a skipped r leaves ``v`` anything but 0.
    builder = _engine(document).static_builder
    written = builder.z3_vars[f"v_{builder.version_history['v'][-1][0]}"]
    solver = Solver(ctx=builder.ctx)
    solver.add(builder.get_full_base(), builder._visited_sentinel("z"), builder.skip_choice("r"), written != 0)
    assert solver.check() == unsat


#: codeBlock code holding a literal no finding may quote, one per kind of
#: statement or value outside the code grammar, and whether it binds ``v`` (a
#: condition reading ``v`` is then reported as inexact).
OUTSIDE_FORMS_HOLDING_A_LITERAL: dict[str, tuple[str, bool]] = {
    "text_value": ('v = "private survey text"', True),
    "f_string": ('v = f"private survey text {k}"', True),
    "method_call": ('v = "private survey text".strip()', True),
    "keyword_call": ('v //= sum([1], start=len("private survey text"))', True),
    "call": ('v = len("private survey text")', True),
    "text_comparison": ('v = k == "private survey text"', True),
    "text_in_a_ternary": ('v = 1 if k == 1 else "private survey text"', True),
    "dict": ('v = {"private survey text": 1}', True),
    "subscript_read": ('v = k["private survey text"]', True),
    "subscript_store": ('v["private survey text"] = 1', False),
    "attribute_store": ('q_a.outcome["private survey text"] = 1', False),
    "self_assignment": ('v["private survey text"] = v["private survey text"]', False),
    "augmented_text": ('v += "private survey text"', True),
    "power_update": ('v **= len("private survey text")', True),
    "walrus": ('w = (v := "private survey text")', True),
    "unpacking": ('v, w = "private survey text", 1', True),
    "if_test": ('if k == "private survey text":\n    v = 1', True),
    "for_loop": ('for v in ["private survey text"]:\n    pass', True),
    "while_loop": ('while k == "private survey text":\n    v = 1', True),
    "match": ('match k:\n    case "private survey text":\n        v = 1', True),
    "try": ('try:\n    v = int("private survey text")\nexcept Exception:\n    v = 1', True),
    "assert": ('assert k, "private survey text"', False),
    "expression_statement": ('"private survey text"', False),
    "annotated": ('v: "private survey text" = 1', True),
    "answer_store": ('q_a.outcome = "private survey text"\nv = q_a.outcome', True),
}


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(
    ("code", "binds"), list(OUTSIDE_FORMS_HOLDING_A_LITERAL.values()), ids=list(OUTSIDE_FORMS_HOLDING_A_LITERAL)
)
def test_no_finding_quotes_a_literal_of_code_outside_the_grammar(
    code: str, binds: bool, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        result = evaluate_publish_gate_content(_document(code))

    assert "private" not in json.dumps([result.issues, result.errors, result.quality_report], default=str)
    assert "private" not in caplog.text
    if binds:
        warnings = _issues(result, "inexact_condition")
        assert len(warnings) == 1 and "'v'" in warnings[0]["message"], result.issues


@pytest.mark.integration
@pytest.mark.z3
def test_an_unverified_write_never_quotes_the_literal_it_is_computed_from(caplog: pytest.LogCaptureFixture) -> None:
    document = _items_document(
        _radio("a", _answered("a"), _code('v = "private survey text".strip()')) + _radio("z", _pre("v == 1")), "v = 0"
    )

    with caplog.at_level(logging.WARNING):
        result = evaluate_publish_gate_content(document)

    warnings = [i for i in result.issues if i["type"] == "inexact_condition" and i["item_id"] == "z"]
    assert len(warnings) == 1 and "computed with .strip()" in warnings[0]["message"], result.issues
    assert "private" not in json.dumps([result.issues, result.quality_report], default=str)
    assert "private" not in caplog.text

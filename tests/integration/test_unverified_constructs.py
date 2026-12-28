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
  Range answer, a value an answer cannot hold (#2763), a generator expression, a
  call of a built-in's name some code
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
  unlowered construct (#2643); a comparison or truth test on a copy of the
  block's own answer is that test on the answer, None-aware, and keeps a held
  read of a stored answer beside it exact (#2774)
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
- a codeBlock that reads the answer of an item the walk asks after its own
  reads ``None`` there (a truth test, a comparison, a copy, a raising read, an
  answer list), so a check every such walk passes is not refused, while a
  read of an item asked earlier keeps its exact verdict (#2775)
- the shapes whose builds once asked for one order after another (#2827,
  #2829) are lowered once, in the order every walk asks, and no verdict is
  withheld or contradicted by a walk; a cyclic questionnaire keeps its other
  verdicts beside the cycle error; a model forced out of its walk's order
  claims nothing, and a counter writer (Textarea or Radio) the walk asks
  again after a later writer leaves the counter free in both bases rather
  than call a reachable gate impossible or a passing check an error (#2835),
  unless the counter only grows and the writer's gate is nothing but upper
  bounds on it, which keeps a gate it closed closed (#2839; a fall, a reset,
  a product, an added variable or answer, a loop, unpacking, walrus or
  ``match`` capture target, a lower bound, an equality, a ``not``, a chained
  comparison, a gate part that may raise before a short circuit, an answer
  changed through an alias, a random draw and an external writer survey
  init prefills each keep the writer re-askable), while a re-askable last
  writer keeps the counter's chain unless its block reads another counter a
  later item steps; an answer the walk takes later
  reopens a gate that reads it

``VERIFIED`` and ``UNVERIFIED`` are the one list of verified codeBlock forms,
and ``PREDICATE_VERIFIED`` and ``PREDICATE_UNVERIFIED`` the one list of
verified condition forms (``askalot_qml/z3/grammar.py`` judges them): the
public QML syntax page (docs/public/knowledge-base/guide/qml-syntax.md) and the
qml-syntax plugin skill (§6.4-6.5) cite this file (#2452). These integration
tests run each construct through the publish gate, so the lists say what the
validator does, not what it is believed to do.
"""

import copy
import itertools
import json
import logging
import re
from pathlib import Path

import pytest
import yaml
from askalot_qml.api import guard_tree_answer
from askalot_qml.core.flow_processor import FlowProcessor
from askalot_qml.core.publish_gate import evaluate_publish_gate_content
from askalot_qml.core.qml_engine import QMLEngine
from askalot_qml.core.qml_loader import QMLLoader
from askalot_qml.models.qml_state import SOURCE_RESPONDENT, QMLState
from askalot_qml.z3 import ItemClassifier
from askalot_qml.z3.solver_budget import WITHHELD_LOWERING
from askalot_qml.z3.static_builder import UNMODELLED_FORM, StaticBuilder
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
    "comprehension_over_too_many_values": (
        "v = sum([k for i in range(400000)])",
        "a comprehension over more than 1000 values",
    ),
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
    facts, found = _walk_items(items, answers, init)

    assert "g" in facts.reached and "g" in facts.accepted
    assert not found, found


def _walk_items(items: list[dict], answers: dict[str, list], init: str = ""):
    """``(facts, violations)`` of one block of ``items`` walked through the
    runtime over every combination of ``answers`` (logging silenced)."""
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
        return facts, violations(case, facts)
    finally:
        logging.disable(previous)


#: A variable ``q``'s codeBlock leaves ``None`` (``q`` left blank), read by a
#: later block (#2772): ``g``'s gate holds only on a walk where that ``None``
#: changed what the block did. Items, answers.
COPIED_BLANK_READ_ELSEWHERE: dict[str, tuple[list[dict], dict[str, list]]] = {
    "a_copy_of_an_answer_code_rewrites": (
        [
            _editbox_item("q", codeBlock="x = q.outcome\nq.outcome = 1\n"),
            _editbox_item("b", codeBlock="b.outcome = 1\nif not x and x != 0:\n    b.outcome = 2\n"),
            _radio_item("g", precondition=[{"predicate": "b.outcome == 2"}]),
        ],
        {"q": [None, 0, 1, 2, 3], "b": [0, 1], "g": [1]},
    ),
    "a_copy_of_a_skippable_answer": (
        [
            _radio_item("s"),
            _editbox_item("q", precondition=[{"predicate": "s.outcome == 1"}], codeBlock="x = q.outcome\n"),
            _editbox_item("b", codeBlock="b.outcome = 1\nif not x and x != 0:\n    b.outcome = 2\n"),
            _radio_item("g", precondition=[{"predicate": "b.outcome == 2"}]),
        ],
        {"s": [1, 2], "q": [None, 0, 2], "b": [0, 1], "g": [1]},
    ),
    "a_raising_test": (
        [
            _editbox_item("q", codeBlock="x = q.outcome\n"),
            _editbox_item("b", codeBlock="if x < 2 or x:\n    b.outcome = 3\nelse:\n    b.outcome = 0\n"),
            _radio_item("g", precondition=[{"predicate": "b.outcome == 0"}]),
        ],
        {"q": [None, 0, 1, 2, 3], "b": [0, 1], "g": [1]},
    ),
    "a_truth_test_beside_a_comparison": (
        [
            _editbox_item("q", codeBlock="x = q.outcome\n"),
            _editbox_item("b", codeBlock="b.outcome = 1\nif not x and x != 0:\n    b.outcome = 2\n"),
            _radio_item("g", precondition=[{"predicate": "b.outcome == 2"}]),
        ],
        {"q": [None, 0, 1, 2, 3], "b": [0, 1], "g": [1]},
    ),
    "a_raise_before_a_store": (
        [
            _editbox_item("q", codeBlock="x = q.outcome\n"),
            _editbox_item("b", codeBlock="t = x + 1\nb.outcome = 3\n"),
            _radio_item("g", precondition=[{"predicate": "b.outcome == 0"}]),
        ],
        {"q": [None, 1], "b": [0, 1], "g": [1]},
    ),
    "a_raise_before_a_variable_assignment": (
        [
            _editbox_item("q", codeBlock="x = q.outcome\n"),
            _editbox_item("b", codeBlock="t = x + 1\nv = 1\n"),
            _radio_item("g", precondition=[{"predicate": "v == 0"}]),
        ],
        {"q": [None, 1], "b": [0], "g": [1]},
    ),
    "an_augmented_assignment": (
        [
            _editbox_item("q", codeBlock="x = q.outcome\n"),
            _editbox_item("b", codeBlock="x += 1\ng.outcome = 1\n"),
            _radio_item("g"),
        ],
        {"q": [None, 1], "b": [0], "g": [1]},
    ),
    "a_reassignment_that_reads_the_variable": (
        [
            _editbox_item("q", codeBlock="x = q.outcome\n"),
            _editbox_item("c"),
            _editbox_item(
                "b",
                codeBlock=(
                    "c.outcome = 0\nb.outcome = 2 if not x and x != 0 else 1\n"
                    "x = x if b.outcome == 1 else 0\nt = x + 1\nc.outcome = 3\n"
                ),
            ),
            _radio_item("g", precondition=[{"predicate": "b.outcome == 2 and c.outcome == 3"}]),
        ],
        {"q": [None, 1], "c": [1], "b": [0], "g": [1]},
    ),
}


G2 = _radio_item("g", precondition=[{"predicate": "b.outcome == 2"}])

#: A copy of an answer code rewrites (#2818), read in another block, in the
#: shapes the Codex review of its PR drew: items, answers, codeInit.
REWRITTEN_ANSWER_COPIED: dict[str, tuple[list[dict], dict[str, list], str]] = {
    "the_reading_block_assigns_it_later": (
        [
            _editbox_item("q", codeBlock="x = q.outcome\nq.outcome = 1\n"),
            _editbox_item("b", codeBlock="b.outcome = 1\nif not x and x != 0:\n    b.outcome = 2\nx = 0\n"),
            G2,
        ],
        {"q": [None, 0, 2], "b": [0], "g": [1]},
        "x = 0\n",
    ),
    "the_reading_block_copies_an_answer_into_it_later": (
        [
            _editbox_item("q", codeBlock="x = q.outcome\nq.outcome = 1\n"),
            _editbox_item("b", codeBlock="b.outcome = 1\nif not x and x != 0:\n    b.outcome = 2\nx = b.outcome\n"),
            G2,
        ],
        {"q": [None, 0, 2], "b": [0], "g": [1]},
        "x = 0\n",
    ),
    "a_branch_assigns_it_before_the_read": (
        [
            _editbox_item("q", codeBlock="x = q.outcome\nq.outcome = 1\n"),
            _radio_item("r"),
            _editbox_item("b", codeBlock="if r.outcome == 1:\n    x = 5\nb.outcome = 1\nif not x and x != 0:\n    b.outcome = 2\n"),
            G2,
        ],
        {"q": [None, 0, 2], "r": [1, 2], "b": [0], "g": [1]},
        "x = 0\n",
    ),
    "codeInit_copies_it_first": (
        [
            _editbox_item("q", codeBlock="x = q.outcome\nq.outcome = 1\n"),
            _editbox_item("b", codeBlock="b.outcome = 2 if not x and x != 0 else 1\n"),
            G2,
        ],
        {"q": [None, 0, 2], "b": [0], "g": [1]},
        "x = q.outcome\n",
    ),
    "a_value_beside_another_none": (
        [
            _editbox_item("q", codeBlock="x = q.outcome\nx = 1\nq.outcome = 1\n"),
            _editbox_item(
                "b",
                codeBlock="t = x + 1\ny = x if x == 2 else n\nv = 1 if not y and y != 0 else 0\n",
                postcondition=[{"predicate": "v == 1", "hint": "h"}],
            ),
        ],
        {"q": [None, 0, 2], "b": [0]},
        "n = None\nv = 0\nx = 0\n",
    ),
    "a_copy_read_by_a_gate": (
        [
            _editbox_item("q", codeBlock="x = q.outcome\nq.outcome = 1\n"),
            _editbox_item("b", codeBlock="y = x\n"),
            _radio_item("g", precondition=[{"predicate": "not y and y != 0"}]),
        ],
        {"q": [None, 0, 2], "b": [0], "g": [1]},
        "x = 0\ny = 0\n",
    ),
}


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(("items", "answers", "init"), list(REWRITTEN_ANSWER_COPIED.values()), ids=list(REWRITTEN_ANSWER_COPIED))
def test_a_copy_of_a_rewritten_answer_claims_nothing_the_walks_refute(
    items: list[dict], answers: dict[str, list], init: str
) -> None:
    """#2818 (and the Codex review of its PR): a variable copied from an
    answer code then rewrites is ``None`` for a blank, and the runtime marks
    nothing, so another block reads it under a mark of its own that is
    unmarked (``_CodeReads._carry_copied_nones``, ``_answer_derived_nones``):
    a later assignment in the reading block, a later copy of an answer into
    it there, a codeInit copy, a value beside
    another ``None`` and a copy a gate reads. Every answer combination is
    walked and no verdict contradicts a walk."""
    facts, found = _walk_items(items, answers, init)

    assert facts.exhaustive
    assert not found, found


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(
    ("items", "answers"), list(COPIED_BLANK_READ_ELSEWHERE.values()), ids=list(COPIED_BLANK_READ_ELSEWHERE)
)
def test_a_variable_another_block_left_none_is_not_read_as_a_number(items: list[dict], answers: dict[str, list]) -> None:
    """#2772 (and the Codex review of its PR), #2818 (a copy of an answer
    code rewrites or a gate skips): a block reads a variable an
    earlier block left ``None`` as Python does, under the mark it carries in
    (``_CodeReads._carry_copied_nones``): an ordering or arithmetic read
    raises and stops the block before its later stores, ``x += 1`` too, and
    ``not x and x != 0`` holds. ``g``, which only that ``None`` reaches, is
    not NEVER: every answer combination is walked through the runtime,
    blanks included, and no verdict may contradict a walk."""
    facts, found = _walk_items(items, answers, "x = 0\nv = 0\n")

    assert facts.exhaustive and "g" in facts.reached
    assert not found, found



#: A codeBlock stores into an answer and reads it again (#2773): the read
#: after the store may hold the stored number though the item was left blank.
#: Items, answers, codeInit.
REWRITTEN_ANSWER_READ: dict[str, tuple[list[dict], dict[str, list], str]] = {
    "a_read_after_the_store": (
        [
            _radio_item(
                "q", (1, 2, 3), codeBlock="q.outcome = 1 if q.outcome else 2\nq.outcome = q.outcome + 1\n"
            ),
            _radio_item("g", (1, 2, 3), precondition=[{"predicate": "q.outcome == 3"}]),
        ],
        {"q": [None, 1, 2, 3], "g": [1]},
        "",
    ),
    "a_comparison_after_the_store": (
        [
            _radio_item(
                "q",
                (1, 2, 3),
                codeBlock="q.outcome = 1 if q.outcome else 2\nq.outcome = 3 if q.outcome == 2 else 1\n",
            ),
            _radio_item("g", (1, 2, 3), precondition=[{"predicate": "q.outcome == 3"}]),
        ],
        {"q": [None, 1, 2, 3], "g": [1]},
        "",
    ),
    "a_copy_after_the_store": (
        [
            _radio_item(
                "q",
                (1, 2, 3),
                codeBlock="q.outcome = 1 if q.outcome else 2\nk = q.outcome\nx = k + 1\nq.outcome = q.outcome + 1\n",
            ),
            _radio_item("g", (1, 2, 3), precondition=[{"predicate": "q.outcome == 3"}]),
        ],
        {"q": [None, 1, 2, 3], "g": [1]},
        "",
    ),
    "a_copy_after_a_store_of_another_answer": (
        [
            _radio_item("c"),
            _radio_item("q", codeBlock="q.outcome = c.outcome\nk = q.outcome\nx = k + 1\nlate = 1\n"),
            _radio_item("g", postcondition=[{"predicate": "late == 0", "hint": "h"}]),
        ],
        {"c": [None, 1], "q": [None, 1], "g": [1]},
        "late = 0\n",
    ),
    "a_read_after_a_store_of_another_answer": (
        [
            _radio_item("c"),
            _radio_item("q", codeBlock="q.outcome = c.outcome\nx = q.outcome + 1\nlate = 1\n"),
            _radio_item("g", postcondition=[{"predicate": "late == 0", "hint": "h"}]),
        ],
        {"c": [None, 1], "q": [None, 1], "g": [1]},
        "late = 0\n",
    ),
    "a_read_before_and_after_the_store": (
        [
            _radio_item("a", codeBlock="if q.outcome:\n    early = 1\nq.outcome = 1\nv = q.outcome + 1\nlate = 1\n"),
            _radio_item("q"),
            _radio_item("g", postcondition=[{"predicate": "early == 0 and late == 1", "hint": "h"}]),
        ],
        {"a": [1, 2], "q": [None, 1, 2], "g": [1]},
        "early = 0\nlate = 0\n",
    ),
}


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(
    ("items", "answers", "init"), list(REWRITTEN_ANSWER_READ.values()), ids=list(REWRITTEN_ANSWER_READ)
)
def test_an_answer_the_block_rewrote_is_not_read_under_its_blank(
    items: list[dict], answers: dict[str, list], init: str
) -> None:
    """#2773: a read of an answer after the block's own store into it may
    hold the stored number (``_CodeReads``: a read of an answer the block
    stores into is ``None`` only under the item's choice, never certainly).
    Every answer combination is walked through
    the runtime, blanks included, and no verdict may contradict a walk."""
    facts, found = _walk_items(items, answers, init)

    assert facts.exhaustive and "g" in facts.reached
    assert not found, found


#: A Comment's answer read where the runtime reads ``None`` (#2778). Items,
#: answers, codeInit.
COMMENT_ANSWER_READ: dict[str, tuple[list[dict], dict[str, list], str]] = {
    "in_a_condition": (
        [
            _radio_item("q"),
            {"id": "c", "kind": "Comment", "title": "c"},
            _radio_item("g", postcondition=[{"predicate": "g.outcome == 1 and v + 0 * c.outcome == 1", "hint": "h"}]),
        ],
        {"q": [1, 2], "c": [None], "g": [1]},
        "v = 0\n",
    ),
    "a_gated_comment_read_by_a_later_gate": (
        [
            _radio_item("q", postcondition=[{"predicate": "q.outcome is not None", "hint": "h"}], codeBlock="if q.outcome < 0:\n    v = 1\n"),
            {"id": "c", "kind": "Comment", "title": "c", "precondition": [{"predicate": "q.outcome == 2"}]},
            _radio_item(
                "g",
                precondition=[{"predicate": "not c.outcome"}],
                postcondition=[{"predicate": "v == 1 or c.outcome != 0", "hint": "h"}],
            ),
        ],
        {"q": [1, 2], "c": [None], "g": [1]},
        "v = 0\n",
    ),
    "a_skipped_comment_compared_with_itself": (
        [
            _radio_item("q", postcondition=[{"predicate": "q.outcome is not None", "hint": "h"}]),
            {"id": "c", "kind": "Comment", "title": "c", "precondition": [{"predicate": "q.outcome == 1"}]},
            _radio_item("g", postcondition=[{"predicate": "q.outcome == 2 and c.outcome != c.outcome", "hint": "h"}]),
        ],
        {"q": [1, 2], "c": [None], "g": [1]},
        "",
    ),
    "copied_in_a_codeblock": (
        [
            {"id": "c", "kind": "Comment", "title": "c"},
            _editbox_item("b", codeBlock="x = c.outcome\nb.outcome = 1\nif not x and x != 0:\n    b.outcome = 2\n"),
            _radio_item("g", precondition=[{"predicate": "b.outcome == 2"}]),
        ],
        {"c": [None], "b": [0], "g": [1]},
        "x = 0\n",
    ),
}


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(("items", "answers", "init"), list(COMMENT_ANSWER_READ.values()), ids=list(COMMENT_ANSWER_READ))
def test_a_comment_answer_is_never_a_number(items: list[dict], answers: dict[str, list], init: str) -> None:
    """#2778: a Comment takes no answer, so the runtime reads its outcome as
    ``None``: a condition leaf reading it is unknown (the check is waived),
    and a codeBlock copy of it is ``None``. The model reads every read of it
    as unverified (presented it is unknown, skipped it is Python's ``None``,
    which no answer version holds), so no verdict contradicts a walk."""
    facts, found = _walk_items(items, answers, init)

    assert facts.exhaustive
    assert not found, found


@pytest.mark.integration
@pytest.mark.z3
def test_a_condition_reading_a_comment_is_reported_inexact() -> None:
    """#2778: a condition reading a Comment's answer is left out with an
    ``inexact_condition`` finding naming it, never verified against a
    number."""
    document = """qmlVersion: "2.0"
questionnaire:
  title: t
  blocks:
    - id: b
      title: B
      items:
        - id: c
          kind: Comment
          title: c
        - id: g
          kind: Question
          title: g
          input: {control: Radio, labels: {1: one, 2: two}}
          precondition:
            - predicate: c.outcome == c.outcome
"""
    result = evaluate_publish_gate_content(document)

    inexact = [i for i in result.issues if i["type"] == "inexact_condition" and i["item_id"] == "g"]
    assert inexact and "Comment" in inexact[0]["message"], result.issues


@pytest.mark.integration
@pytest.mark.z3
def test_a_comments_own_postcondition_reading_its_answer_is_reported_inexact() -> None:
    """#2778: a Comment's own postcondition reads its ``None`` too (a
    Comment submits no number of a domain), so ``c.outcome >= 0 or
    c.outcome < 0``, which raises and is waived at run time, is left out
    with an ``inexact_condition`` finding, never called TAUTOLOGICAL."""
    document = """qmlVersion: "2.0"
questionnaire:
  title: t
  blocks:
    - id: b
      title: B
      items:
        - id: c
          kind: Comment
          title: c
          postcondition:
            - predicate: c.outcome >= 0 or c.outcome < 0
              hint: h
"""
    result = evaluate_publish_gate_content(document)

    on_c = [i for i in result.issues if i["item_id"] == "c"]
    assert [i["type"] for i in on_c] == ["inexact_condition"], result.issues
    assert "Comment" in on_c[0]["message"], result.issues


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(
    "code",
    [
        "if k != 9:\n    v = 0\nelse:\n    v = 200",
        "if k in [0, 1, 2, 3, 4, 5]:\n    v = 0\nelse:\n    v = 200",
        "if k or k == 0:\n    v = 0\nelse:\n    v = 200",
    ],
    ids=["not_equal", "membership", "truth_test"],
)
def test_an_equality_test_on_a_copied_answer_is_modelled_exactly(code: str) -> None:
    """#2774: ``k = q_a.outcome`` copies the block's own answer, so a
    comparison or truth test on ``k`` is that test on the answer, which the
    model reads None-aware (``_CodeReads.exact_copy_items``). ``q_a`` (0 to 5,
    always answered) never reaches the ``else``, so ``v > 100`` can never
    hold: the gate finds it, where the test used to be a silent free choice."""
    result = evaluate_publish_gate_content(_document(code))

    assert not result.ok
    assert _issues(result, "infeasible_postcondition"), result.issues


#: A comparison or truth test on a copy of an answer left blank (#2774): the
#: copy is ``None`` exactly where the answer is. The branch writes another
#: answer (``w``), which the runtime does not mark unknown, so a wrong reading
#: of the test shows. ``q``'s codeBlock (``k = q.outcome`` and
#: ``w.outcome = 1`` first), ``g``'s gate.
COPIED_BLANK_TESTED: dict[str, tuple[str, str]] = {
    "not_equal": ("if k != 9:\n    w.outcome = 3\n", "w.outcome == 1"),
    "membership": ("if k in [0, 1]:\n    w.outcome = 3\n", "w.outcome == 1"),
    "negation": ("if not k:\n    w.outcome = 3\n", "w.outcome == 1"),
    "falsy_and_not_zero": ("if not k and k != 0:\n    w.outcome = 3\n", "w.outcome == 3"),
    "chained_with_the_answer": ("if not q.outcome and 0 != k == q.outcome:\n    w.outcome = 3\n", "w.outcome == 3"),
}


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(("code", "gate"), list(COPIED_BLANK_TESTED.values()), ids=list(COPIED_BLANK_TESTED))
def test_a_test_on_a_copied_answer_claims_nothing_a_blank_walk_refutes(code: str, gate: str) -> None:
    """#2774 (and the Codex review of its PR): a test on a copy of the
    block's own answer is read as that test on the answer, None-aware, so a
    blank satisfies ``not k and k != 0`` as Python does. Every answer
    combination, blanks included, is walked through the runtime and no
    verdict contradicts it."""
    facts, found = _walk_items(
        [
            _editbox_item("w", postcondition=[{"predicate": "w.outcome is not None", "hint": "h"}]),
            _editbox_item("q", codeBlock="k = q.outcome\nw.outcome = 1\n" + code),
            _radio_item("g", precondition=[{"predicate": gate}]),
        ],
        {"w": [0], "q": [None, 0, 2], "g": [1]},
    )

    assert facts.exhaustive
    assert not found, found


@pytest.mark.integration
@pytest.mark.z3
def test_a_test_on_a_copied_answer_keeps_a_held_read_beside_it_exact() -> None:
    """#2774 beside #2773: ``w.outcome`` read after the block stored ``1``
    into it holds that number, also in a test that reads a copy of the
    block's own answer, so the branch always runs and ``g`` is ALWAYS asked.
    Rewriting the copy must not lose the held read's identity."""
    code = "k = q.outcome\nw.outcome = 1\nif k != 9 and w.outcome == 1:\n    w.outcome = 3\n"
    items = [
        _editbox_item("w", postcondition=[{"predicate": "w.outcome is not None", "hint": "h"}]),
        _editbox_item("q", postcondition=[{"predicate": "q.outcome is not None", "hint": "h"}], codeBlock=code),
        _radio_item("g", precondition=[{"predicate": "w.outcome == 3"}]),
    ]
    document = yaml.safe_dump(
        {"qmlVersion": "2.0", "questionnaire": {"title": "t", "blocks": [{"id": "b0", "title": "B", "items": items}]}},
        sort_keys=False,
    )

    classification = ItemClassifier(_engine(document).static_builder).classify_all_items()

    assert classification["g"]["precondition"]["status"] == "ALWAYS"


@pytest.mark.integration
@pytest.mark.z3
def test_a_read_of_an_item_whose_gate_a_later_store_opens_is_none() -> None:
    """#2806: ``q`` is gated on ``s.outcome == 1``; ``a``'s codeBlock reads
    ``q`` (skipped, so ``None``), then stores ``s.outcome = 1``, which opens
    ``q``'s gate, and the walk asks ``q`` after ``a``. ``g`` reads ``q``'s
    real answer. One skip choice cannot be ``None`` at the block and answered
    for ``g``, so the read gets a choice of its own
    (``StaticBuilder._gate_may_reopen``): the walk accepts ``g`` and the gate
    reports no error on it."""
    items = [
        _radio_item("s"),
        _radio_item("q", precondition=[{"predicate": "s.outcome == 1"}]),
        _radio_item("a", codeBlock="if q.outcome:\n    early = 1\ns.outcome = 1\n"),
        _radio_item("g", precondition=[{"predicate": "q.outcome == 1"}], postcondition=[{"predicate": "early == 0", "hint": "h"}]),
    ]
    facts, found = _walk_items(items, {"s": [1, 2], "q": [1, 2], "a": [1], "g": [1]}, "early = 0\n")

    assert facts.exhaustive and "g" in facts.accepted
    assert not found, found
    document = yaml.safe_dump(
        {"qmlVersion": "2.0", "questionnaire": {"title": "t", "codeInit": "early = 0\n", "blocks": [{"id": "b0", "title": "B", "items": items}]}},
        sort_keys=False,
    )
    result = evaluate_publish_gate_content(document)
    assert [i["type"] for i in result.issues if i["item_id"] == "g" and i["severity"] == "error"] == [], result.issues


_REOPENED_G = {"precondition": [{"predicate": "q.outcome == 1"}], "postcondition": [{"predicate": "early == 0", "hint": "h"}]}

#: More ways a codeBlock store opens a skipped item's gate (#2806, the Codex
#: review of its PR): items, answers, codeInit.
GATE_REOPENED_BY_CODE: dict[str, tuple[list[dict], dict[str, list], str]] = {
    "through_another_gated_item": (
        [
            _radio_item("s"),
            _radio_item("r", precondition=[{"predicate": "s.outcome == 1"}]),
            _radio_item("q", precondition=[{"predicate": "r.outcome == 1"}]),
            _radio_item("a", codeBlock="if q.outcome:\n    early = 1\ns.outcome = 1\n"),
            _radio_item("g", **_REOPENED_G),
        ],
        {"s": [1, 2], "r": [1], "q": [1, 2], "a": [1], "g": [1]},
        "early = 0\n",
    ),
    "through_a_match_capture": (
        [
            _radio_item("s"),
            _radio_item("w", precondition=[{"predicate": "s.outcome == 1"}], codeBlock="match 1:\n    case enabled:\n        pass\n"),
            _radio_item("q", precondition=[{"predicate": "enabled == 1"}]),
            _radio_item("a", codeBlock="if q.outcome:\n    early = 1\ns.outcome = 1\n"),
            _radio_item("g", **_REOPENED_G),
        ],
        {"s": [1, 2], "w": [1], "q": [1, 2], "a": [1], "g": [1]},
        "early = 0\nenabled = 0\n",
    ),
    "through_an_alias_of_a_list_answer": (
        [
            {"id": "s", "kind": "QuestionGroup", "title": "s", "questions": ["x", "y"], "input": {"control": "Radio", "labels": {1: "one", 2: "two"}}},
            _radio_item("q", precondition=[{"predicate": "s.outcome[0] == 1"}]),
            _radio_item("a", codeBlock="if q.outcome:\n    early = 1\nanswers = s.outcome\nanswers[0] = 1\n"),
            _radio_item("g", **_REOPENED_G),
        ],
        {"s": [[2, 2], [1, 1]], "q": [1, 2], "a": [1], "g": [1]},
        "early = 0\n",
    ),
    "through_a_method_call_on_a_list_answer": (
        [
            {"id": "s", "kind": "QuestionGroup", "title": "s", "questions": ["x", "y"], "input": {"control": "Radio", "labels": {1: "one", 2: "two"}}},
            _radio_item("q", precondition=[{"predicate": "s.outcome[0] == 1"}]),
            _radio_item("a", codeBlock="if q.outcome:\n    early = 1\ns.outcome.reverse()\n"),
            _radio_item("g", **_REOPENED_G),
        ],
        {"s": [[2, 1], [1, 2]], "q": [1, 2], "a": [1], "g": [1]},
        "early = 0\n",
    ),
    "through_a_del_on_an_alias_of_a_list_answer": (
        [
            {"id": "s", "kind": "QuestionGroup", "title": "s", "questions": ["x", "y"], "input": {"control": "Radio", "labels": {1: "one", 2: "two"}}},
            _radio_item("q", precondition=[{"predicate": "s.outcome[0] == 1"}]),
            _radio_item("a", codeBlock="if q.outcome:\n    early = 1\nanswers = s.outcome\ndel answers[0]\n"),
            _radio_item("g", **_REOPENED_G),
        ],
        {"s": [[2, 1], [1, 2]], "q": [1, 2], "a": [1], "g": [1]},
        "early = 0\n",
    ),
    "through_a_function_codeInit_defines": (
        [
            {"id": "s", "kind": "QuestionGroup", "title": "s", "questions": ["x", "y"], "input": {"control": "Radio", "labels": {1: "one", 2: "two"}}},
            _radio_item("q", precondition=[{"predicate": "s.outcome[0] == 1"}]),
            _radio_item("a", codeBlock="if q.outcome:\n    early = 1\nflip(s.outcome)\n"),
            _radio_item("g", **_REOPENED_G),
        ],
        {"s": [[2, 1], [1, 2]], "q": [1, 2], "a": [1], "g": [1]},
        "early = 0\ndef flip(xs):\n    xs.reverse()\n",
    ),
    "a_matrix_cell_read": (
        [
            _radio_item("s"),
            {"id": "q", "kind": "MatrixQuestion", "title": "q", "rows": ["r1"], "columns": ["c1"],
             "input": {"control": "Radio", "labels": {1: "one", 2: "two"}}, "precondition": [{"predicate": "s.outcome == 1"}]},
            _radio_item("a", codeBlock="s.outcome = 1\nv = q.outcome[0][0] + 1\nearly = 1\n"),
            _radio_item("g", precondition=[{"predicate": "q.outcome[0][0] == 1"}], postcondition=[{"predicate": "early == 0", "hint": "h"}]),
        ],
        {"s": [1, 2], "q": [[[1]], [[2]]], "a": [1], "g": [1]},
        "early = 0\nv = 0\n",
    ),
}


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(("items", "answers", "init"), list(GATE_REOPENED_BY_CODE.values()), ids=list(GATE_REOPENED_BY_CODE))
def test_a_gate_code_reopens_another_way_claims_nothing_the_walks_refute(
    items: list[dict], answers: dict[str, list], init: str
) -> None:
    """#2806: a gate opened by a store through another gated item, a
    ``match`` capture, an alias of a list answer, a method call on a list
    answer or a ``del`` through its alias, a function codeInit defines, or
    read as a matrix cell is
    a gate a store may reopen too (``StaticBuilder._reopenable_items``): every
    answer combination is walked and no verdict contradicts a walk."""
    facts, found = _walk_items(items, answers, init)

    assert facts.exhaustive
    assert not found, found


@pytest.mark.integration
@pytest.mark.z3
def test_a_read_before_the_blocks_own_store_still_raises_for_certain() -> None:
    """#2773 (Codex on its PR): only a read after the block's store may hold
    the stored number. ``if q.outcome: early = 1`` runs before the store, a
    blank's ``3 - q.outcome`` raises before it, and every answer sets
    ``early``: ``early == 0 and late == 1`` can never hold, and the publish
    gate still says so."""
    document = """qmlVersion: "2.0"
questionnaire:
  title: t
  codeInit: |
    early = 0
    late = 0
  blocks:
    - id: b
      title: B
      items:
        - id: q
          kind: Question
          title: q
          input: {control: Radio, labels: {1: one, 2: two}}
          codeBlock: |
            if q.outcome:
                early = 1
            q.outcome = 3 - q.outcome
            late = 1
        - id: g
          kind: Question
          title: g
          input: {control: Radio, labels: {1: one, 2: two}}
          postcondition:
            - predicate: early == 0 and late == 1
              hint: h
"""
    result = evaluate_publish_gate_content(document)

    assert [i["type"] for i in result.issues if i["item_id"] == "g" and i["type"] == "infeasible_postcondition"], result.issues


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
    "sum_of_listed_values": "sum([q_a.outcome, q_a.outcome]) > 10",
    "sum_over_a_comprehension": "sum([m.outcome[0][k] for k in range(2)]) > 6",
    "all_over_a_comprehension": "all([m.outcome[0][k] > 3 for k in range(len(m.columns))])",
    "any_with_a_filter": "any([m.outcome[0][k] > 3 for k in range(2) if k != 5])",
    "all_distinct_values": "len(set([q_a.outcome, 1, 1])) == 3",
}

#: Postconditions of ``q_b`` no answer can satisfy, in a form outside the
#: verified grammar, with the construct the warning names. The condition is
#: left out of the model whole, so no verdict about it is claimed.
PREDICATE_UNVERIFIED: dict[str, tuple[str, str]] = {
    "text_comparison": ('t.outcome == "yes" and q_a.outcome > 5', "a text comparison"),
    "string_literal_compared_with_a_number": ("q_a.outcome == 'x'", "a text comparison"),
    "call": ("max([q_a.outcome, q_a.outcome]) > 10", "a call (max)"),
    "fold_over_a_generator": ("all(q_a.outcome > k for k in range(9))", "a call (all)"),
    "fold_filtered_by_an_answer": ("sum([k for k in range(3) if k < q_a.outcome]) > 9", "a call (sum)"),
    "some_distinct_values": ("len(set([q_a.outcome, 1, 2])) == 1", "a call (len)"),
    "count_of_comparisons": ("sum([q_a.outcome == k for k in range(6)]) > 1", "a comparison used as a number"),
    "fold_over_too_many_values": (
        "sum([q_a.outcome for j in range(40) for k in range(40)]) > 9000",
        "a fold over more than 1000 values",
    ),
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


def _theory_page() -> Path | None:
    """The public page that lists the verified matrix rules, above this file in
    the monorepo and absent from the public mirror."""
    for parent in Path(__file__).resolve().parents:
        page = parent / "docs/public/knowledge-base/theory/comprehensive-validation.md"
        if page.is_file():
            return page
    return None


@pytest.mark.integration
@pytest.mark.z3
def test_the_matrix_rules_the_public_page_calls_verified_are() -> None:
    """Every form the page lists validates with no ``skipped_condition``, on a
    3 x 3 matrix, and is refused with cells no value can meet (#3001)."""
    page = _theory_page()
    if page is None:
        pytest.skip("no public knowledge base above this file")
    section = page.read_text(encoding="utf-8").split("## Matrix Postconditions")[1].split("\n## ")[0]
    forms = re.findall(r"^- \*\*(.+?)\*\*: `(.+)`$", section, re.MULTILINE)
    assert len(forms) == 3, forms

    for name, form in forms:
        predicate = re.sub(r"\bT\b", "100", re.sub(r"\b[NM]\b", "3", form))
        for high in (50, 1):
            matrix = {
                "id": "m",
                "kind": "MatrixQuestion",
                "title": "M",
                "rows": ["a", "b", "c"],
                "columns": ["d", "e", "f"],
                "input": {"control": "Editbox", "min": 0, "max": high},
                "postcondition": [{"predicate": predicate, "hint": "h"}],
            }
            block = {"id": "b", "kind": "Group", "title": "B", "items": [matrix]}
            document = {"qmlVersion": "2.0", "questionnaire": {"title": "T", "blocks": [block]}}
            result = evaluate_publish_gate_content(yaml.safe_dump(document))

            assert not _issues(result, "skipped_condition"), (name, result.issues)
            # Two values cannot fill a row of three different ones, nor add up to 100.
            assert result.ok == (high == 50 or name == "Symmetry"), (name, high, result.issues)


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(
    ("iterate_over", "asked"),
    [("sum([1 for i in range(3) if i == 1])", ["n"]), ("1 if all([k.outcome == 9 for i in range(2)]) else 0", [])],
)
def test_a_rosters_fold_is_lowered_and_evaluated_alike(iterate_over: str, asked: list[str]) -> None:
    """``iterateOver`` is unfolded on both sides too (#3004): its members are
    CONDITIONAL, not ALWAYS as for an expression that does not lower (#2942),
    and the walk enters the iterations its value names."""
    radio = {"control": "Radio", "labels": {1: "a", 2: "b"}}
    document = {
        "qmlVersion": "2.0",
        "questionnaire": {
            "title": "Roster",
            "blocks": [
                {"id": "b1", "kind": "Group", "title": "B", "items": [{"id": "k", "kind": "Question", "title": "k", "input": radio}]},
                {
                    "id": "r",
                    "kind": "Roster",
                    "title": "R",
                    "labels": {1: "one", 2: "two"},
                    "iterateOver": iterate_over,
                    "items": [{"id": "n", "kind": "Question", "title": "n", "input": radio}],
                },
            ],
        },
    }
    state = QMLState(QMLLoader(schema_path=None).load_from_string(yaml.safe_dump(document)))
    classes = ItemClassifier(QMLEngine(copy.deepcopy(state)).static_builder).classify_all_items()
    assert classes["n"]["precondition"]["status"] == "CONDITIONAL"

    processor = FlowProcessor(state)
    shown = []
    while (item := processor.get_current_item(state)) and not item.get("visited"):
        shown.append(item["id"])
        processor.process_item(state, item["id"], 1, source=SOURCE_RESPONDENT)
    assert shown == ["k", *asked]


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
    "store", ["c.outcome = [1, 2]", "c.outcome = v", "c.outcome = v * 0", "g.outcome = 5", "m.outcome = 5"]
)
def test_a_value_the_item_cannot_hold_stops_the_block_for_both(store: str) -> None:
    """#2763: the runtime refuses the store, so ``w = 5`` after it never runs:
    ``z`` is asked on no walk and every answer to ``y`` passes its check. The
    validator cannot tell where the block stops, so it leaves both open: a
    model that ran the statement would call ``y``'s check impossible."""
    code = f"{store}\nw = 5"
    items = [
        _radio_item("g") | {"kind": "QuestionGroup", "questions": ["A", "B"]},
        _radio_item("m") | {"kind": "MatrixQuestion", "rows": ["R1"], "columns": ["C1"]},
        _radio_item("a", codeBlock=code),
        _radio_item("c"),
        _radio_item("z", precondition=[{"predicate": "w == 5"}]),
        _radio_item("y", postcondition=[{"predicate": "w == 0", "hint": "h"}]),
    ]
    answers = {"g": [[1, 2]], "m": [[[1]]], **{item: [1, 2] for item in "aczy"}}
    facts, found = _walk_items(items, answers, "v = [1, 2]\nw = 0")

    assert facts.exhaustive and facts.completed == facts.runs
    assert facts.reached == facts.accepted == {"g", "m", "a", "c", "y"}
    assert not found, found
    document = _items_document(
        _GROUP
        + _MATRIX
        + _radio("a", _code(code))
        + _radio("c")
        + _radio("z", _pre("w == 5"))
        + _radio("y", _post("w == 0")),
        "v = [1, 2]\nw = 0",
    )
    classes = ItemClassifier(_engine(document).static_builder).classify_all_items()
    assert classes["z"]["precondition"]["status"] == "CONDITIONAL"
    assert classes["y"]["postcondition"]["invariant"] == "CONSTRAINING"
    assert evaluate_publish_gate_content(document).ok


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize("store", ["m.outcome[0] = 5", "m.outcome[0][0] = 2\nm.outcome[0] = 5", "m = 5"])
def test_a_row_the_matrix_cannot_hold_gives_its_answer_back_for_both(store: str) -> None:
    """#3099: the block runs on and ``m`` gets the answer from before it back,
    so ``w = 5`` holds, ``z`` is asked and ``y`` is not. The validator holds no
    value for ``m``: it claims nothing false and reports both gates."""
    code = f"{store}\nw = 5"
    items = [
        _radio_item("m") | {"kind": "MatrixQuestion", "rows": ["R1"], "columns": ["C1"]},
        _radio_item("a", codeBlock=code),
        _radio_item("z", precondition=[{"predicate": "m.outcome[0][0] == 1"}]),
        _radio_item("y", precondition=[{"predicate": "m.outcome[0][0] == 2"}]),
        _radio_item("x", precondition=[{"predicate": "w == 5"}]),
    ]
    facts, found = _walk_items(items, {"m": [[[1]]], **{item: [1, 2] for item in "azyx"}}, "w = 0")

    assert facts.exhaustive and facts.completed == facts.runs
    assert facts.reached == {"m", "a", "z", "x"}
    assert not found, found
    result = evaluate_publish_gate_content(
        _items_document(
            _MATRIX
            + _radio("a", _code(code))
            + _radio("z", _pre("m.outcome[0][0] == 1"))
            + _radio("y", _pre("m.outcome[0][0] == 2"))
            + _radio("x", _pre("w == 5")),
            "w = 0",
        )
    )
    assert result.ok
    assert {i["item_id"] for i in result.issues if i["type"] == "inexact_condition"} >= {"z", "y"}, result.issues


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


def _later_read_document(block: str, *, asked: str = "q") -> str:
    """``a``, then ``asked`` (the item ``a``'s codeBlock reads), then ``g``,
    whose check holds exactly when the block left ``early`` at 0."""
    group = _GROUP.replace("- id: g\n", "- id: g_list\n").replace("g.outcome", "g_list.outcome")
    later = group if asked == "g_list" else _radio("q", _answered("q"))
    return _items_document(_radio("a", _code(block)) + later + _radio("g", _post("early == 0")), "early = 0")


#: codeBlocks of the first item that read the answer of an item the walk asks
#: after it: a truth test, a comparison, a copy, and an arithmetic read that
#: raises and stops the block before the write.
LATER_READS: dict[str, str] = {
    "truth_test": "if q.outcome:\n    early = 1",
    "comparison": "if q.outcome == 1:\n    early = 1",
    "copy": "v = q.outcome\nif v:\n    early = 1",
    "raising_read": "v = q.outcome + 1\nearly = 1",
}


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize("block", list(LATER_READS.values()), ids=list(LATER_READS))
def test_a_codeblock_read_of_an_answer_asked_later_is_none(block: str) -> None:
    """#2775: the block of ``a`` runs while ``q`` is still unanswered, so it
    reads ``None`` there whatever the respondent answers to ``q`` afterwards,
    and the gate must not refuse a check every such walk passes. The truth
    test and the raising read are what the defect refused; the comparison and
    the copy passed before it was fixed and must keep passing."""
    document = _later_read_document(block)

    shown, accepted = _walk(document, {"a": 1, "q": 1, "g": 1})
    assert (shown, accepted) == (["a", "q", "g"], ["a", "q", "g"])

    result = evaluate_publish_gate_content(document)
    refused = [i for i in result.issues if i["item_id"] == "g" and i["type"] in ("infeasible_postcondition", "globally_false_postcondition")]
    assert not refused, result.issues
    classification = ItemClassifier(_engine(document).static_builder).classify_item("g")
    assert classification["postcondition"]["invariant"] == "CONSTRAINING"


@pytest.mark.integration
@pytest.mark.z3
def test_a_codeblock_read_of_an_answer_list_asked_later_is_none() -> None:
    """The same for a QuestionGroup's answers: ``g_list.outcome[0]`` raises on
    the ``None`` the block reads before the group is asked, so ``early`` stays 0."""
    document = _later_read_document("v = g_list.outcome[0]\nearly = 1", asked="g_list")

    shown, accepted = _walk(document, {"a": 1, "g_list": [1, 2], "g": 1})
    assert (shown, accepted) == (["a", "g_list", "g"], ["a", "g_list", "g"])

    result = evaluate_publish_gate_content(document)
    assert not [i for i in result.issues if i["item_id"] == "g" and i["type"] == "infeasible_postcondition"], result.issues


@pytest.mark.integration
@pytest.mark.z3
def test_a_codeblock_read_of_an_answer_asked_earlier_keeps_its_exact_verdict() -> None:
    """The choice is only for an item asked later: a required answer asked
    before the block is a number there, so a check it makes impossible is
    still refused."""
    document = _items_document(
        _radio("q", _answered("q"))
        # Reads ``q`` (asked before it) and ``z`` (asked after it): the second
        # read is what makes the build learn each item's place in the walk.
        + _radio("a", _code("if q.outcome:\n    early = 1\nif z.outcome:\n    late = 1"))
        + _radio("z", _answered("z"))
        + _radio("g", _post("early == 0")),
        "early = 0\nlate = 0",
    )

    _, accepted = _walk(document, {"q": 1, "a": 1, "z": 1, "g": 1})
    assert "g" not in accepted

    result = evaluate_publish_gate_content(document)
    assert [i for i in result.issues if i["item_id"] == "g" and i["type"] == "infeasible_postcondition"], result.issues


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(
    "block",
    ["v = g_list.outcome[0]\nearly = 1", "if g_list.outcome:\n    early = 1", "if g_list.outcome is not None:\n    early = 1"],
    ids=["subscript", "truth_test", "none_test"],
)
def test_an_answer_list_the_file_puts_first_and_the_walk_asks_later_is_none_too(block: str) -> None:
    """"Asked later" is the walk's order, not the file's or the build's: the
    group stands first in the file, but its gate reads ``z``, so the walk asks
    ``a`` and ``z`` before it. ``a``'s block reads ``None`` (a subscript
    stops it, a truth or ``None`` test leaves ``early`` alone), and a walk
    that then answers the group passes ``g``'s gate and check. A list's cell
    reads carry their own unanswered choices, so this held before the scalar
    fix and must keep holding."""
    # No check of its own: the group may be left blank, so only the walk's
    # order says its answers are ``None`` when ``a``'s block runs.
    group = _GROUP.replace("- id: g\n", "- id: g_list\n").split("          postcondition:")[0]
    gated = group.replace('          title: "G?"\n', '          title: "G?"\n' + _pre("z.outcome == 1"))
    document = _items_document(
        gated
        + _radio("a", _code(block))
        + _radio("z", _answered("z"))
        + _radio("g", _pre("g_list.outcome[0] == 1"), _post("early == 0")),
        "early = 0",
    )

    shown, accepted = _walk(document, {"a": 1, "z": 1, "g_list": [1, 2], "g": 1})
    assert (shown, accepted) == (["a", "z", "g_list", "g"], ["a", "z", "g_list", "g"])

    result = evaluate_publish_gate_content(document)
    assert not [i for i in result.issues if i["item_id"] == "g" and i["type"] == "infeasible_postcondition"], result.issues


@pytest.mark.integration
@pytest.mark.z3
def test_a_scalar_the_file_puts_first_and_the_walk_asks_later_is_none_too() -> None:
    """``q`` stands first in the file, but its gate reads ``z``, so the walk
    asks ``a`` and ``z`` before it and ``a``'s block reads ``None``. A walk
    that then answers ``q`` reaches ``g`` with ``early`` still 0."""
    document = _items_document(
        _radio("q", _pre("z.outcome == 1"), _answered("q"))
        + _radio("a", _code("if q.outcome:\n    early = 1"))
        + _radio("z", _answered("z"))
        + _radio("g", _pre("q.outcome == 1"), _post("early == 0")),
        "early = 0",
    )

    shown, accepted = _walk(document, {"a": 1, "z": 1, "q": 1, "g": 1})
    assert (shown, accepted) == (["a", "z", "q", "g"], ["a", "z", "q", "g"])

    result = evaluate_publish_gate_content(document)
    assert not [i for i in result.issues if i["item_id"] == "g" and i["type"] == "infeasible_postcondition"], result.issues


_CHECK = "            - predicate: '{}'\n              hint: h\n"

#: The shapes whose builds, while the order came from the lowering, each asked
#: for another order (#2827, #2829): ``(items, codeInit, their dependency
#: order)``. Each is written against its hard edges, so it is now asked as
#: written and blocked by its file-order conflicts.
_ORDER_SHAPES = {
    # ``b``'s read of ``x`` puts ``q`` (checked against ``x``) behind ``w``,
    # so ``a``'s read of ``q`` is of an item asked later.
    "read again": (
        _radio("q", _code("pass"), _post("q.outcome is not None"), _CHECK.format("b.outcome == x"))
        + _radio("b", _code("t = x if w.outcome else 0"))
        + _radio("a", _code("if q.outcome:\n    early = 1"))
        + _radio("w", _code("x = 1"))
        + _radio("g", _post("early == 0")),
        "early = 0",
        ["b", "a", "w", "q", "g"],
    ),
    # ``q`` stands behind ``w`` in the walk, so its copy of ``x`` is the 1
    # ``w`` wrote.
    "lowered next": (
        _radio("q", _code("y = x"), _post("q.outcome is not None"), _CHECK.format("b.outcome == x"))
        + _radio("b", _code("t = x if w.outcome else 0"))
        + _radio("w", _code("x = 1"))
        + _radio("g", _post("y == 1")),
        "y = 0",
        ["b", "w", "q", "g"],
    ),
    # The two orders a lowering-derived graph alternated between.
    "back and forth": (
        _radio("b", _code("z = len([1]) if b.outcome == 1 else x"), _post("b.outcome is not None"), _CHECK.format("p.outcome == 1"))
        + _radio("p", _code("z = 1\nt = x if p.outcome == 2 else 1"))
        + _radio("q", _code("flag = v"), _post("q.outcome is not None"), _CHECK.format("z == 1"))
        + _radio("w", _code("v = 1\nx = 1\np.outcome = z"))
        + _radio("g", _post("flag == 1")),
        "v = 0\nflag = 0",
        ["p", "b", "w", "q", "g"],
    ),
    # The same, with the store into ``p`` once making the walk file order.
    "back to file order": (
        _radio("p", _code("t = x if p.outcome == 2 else 1"))
        + _radio("b", _code("z = len([1]) if b.outcome == 1 else x"), _post("b.outcome is not None"), _CHECK.format("p.outcome == 1"))
        + _radio("q", _code("flag = v"), _post("q.outcome is not None"), _CHECK.format("z == 1"))
        + _radio("w", _code("v = 1\nx = 1\np.outcome = z"))
        + _radio("g", _post("flag == 1")),
        "v = 0\nflag = 0",
        ["p", "b", "w", "q", "g"],
    ),
    # Three orders in a row, so no build was ever lowered in its own walk's.
    "chain": (
        _radio("r", _code("pass"), _post("r.outcome is not None"), _CHECK.format("q.outcome == h"))
        + _radio("q", _code("flag = v"), _post("q.outcome is not None"), _CHECK.format("b.outcome == x"))
        + _radio("b", _code("t = x if b.outcome == 2 else 1"))
        + _radio("w", _code("v = 1\nx = 1\ns = h if w.outcome == 2 else 1"))
        + _radio("u", _code("h = 1"))
        + _radio("g", _post("flag == 1")),
        "v = 0\nflag = 0",
        ["b", "w", "q", "u", "r", "g"],
    ),
}


def _every_walk(document: str, items: list[str]) -> list[tuple[list[str], list[str]]]:
    """``_walk`` under every combination of the Radio codes 1 and 2."""
    return [_walk(document, dict(zip(items, combo, strict=True))) for combo in itertools.product((1, 2), repeat=len(items))]


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize("shape", list(_ORDER_SHAPES), ids=list(_ORDER_SHAPES))
def test_a_shape_whose_builds_moved_the_order_is_asked_as_written_and_claims_nothing(shape: str) -> None:
    """The walk and the one build follow file order. Each shape asks a
    condition before an item it waits for, a blocking file-order conflict,
    so the model withholds every verdict: one questionnaire-wide
    ``undecided_check`` warning, no ``validation_incomplete`` (the conflict
    already blocks), no ``global_unknown``, and no verdict on ``g`` any walk
    could refute."""
    items, init, order = _ORDER_SHAPES[shape]
    document = _items_document(items, init)
    builder = QMLEngine(QMLState(QMLLoader(schema_path=None).load_from_string(document))).static_builder
    written = list(builder.topology.items)

    assert builder.topology.dependency_order == order
    assert builder.topology.get_topological_order() == builder._lowered_order == written
    assert builder.solver_budget.withheld
    walks = _every_walk(document, written)
    assert all(shown[: len(accepted)] == written[: len(accepted)] for shown, accepted in walks)

    result = evaluate_publish_gate_content(document)
    assert not result.ok
    assert {i["type"] for i in result.errors} == {"file_order_conflict"}, result.issues
    assert [i["item_id"] for i in result.issues if i["type"] == "undecided_check"] == [None], result.issues
    assert not [i for i in result.issues if i["item_id"] == "g" and i["type"].endswith("_postcondition")], result.issues
    # The whole-questionnaire check was withheld too: no ``global_unknown``
    # telling the author to simplify postconditions no solver read.
    assert "global_unknown" not in {i["type"] for i in result.issues}, result.issues


@pytest.mark.integration
@pytest.mark.z3
def test_a_model_lowered_out_of_its_walks_order_claims_nothing(monkeypatch) -> None:
    """Lowering and walk share one order, so this guard never fires on its
    own; it stays because a model lowered in another order than its walk
    claims verdicts no walk shows (#2829). Forced here by lowering the chain
    in its dependency order while the walk asks it as written: the model
    must claim nothing, error or proof, say so once, and block publication
    as an unfinished check (owner, 2026-12-16), whatever else is wrong with
    the order."""
    items, init, order = _ORDER_SHAPES["chain"]
    monkeypatch.setattr(StaticBuilder, "_lowering_order", lambda self: list(self.topology.dependency_order))
    document = _items_document(items, init)
    builder = QMLEngine(QMLState(QMLLoader(schema_path=None).load_from_string(document))).static_builder
    assert builder.solver_budget.withheld_reason == WITHHELD_LOWERING

    result = evaluate_publish_gate_content(document)
    # The chain is written against its hard edges, so its file-order
    # conflicts are errors too; the withheld model adds only its own.
    errors = [i for i in result.issues if i["severity"] == "error" and i["type"] != "file_order_conflict"]
    assert [(i["item_id"], i["type"]) for i in errors] == [(None, "validation_incomplete")], result.issues
    withheld = [i for i in result.issues if i["type"] == "undecided_check"]
    assert [i["item_id"] for i in withheld] == [None], result.issues
    assert not [i for i in result.issues if i["type"].endswith("_postcondition") or i["type"] == "unreachable_item"]

    # The guard tree reads the same model: even a gate no answer can open
    # is left undecided there, not drawn as "never".
    body, status = guard_tree_answer(_items_document(items + _radio("z", _pre("1 == 0")), init), "chain.qml", content_origin="editor")
    assert status == 200 and body["guard_tree"]["budget_exhausted"], body
    assert {node["status"] for node in body["guard_tree"]["nodes"]} == {"undecided"}, body


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(("control", "answer"), [("Textarea", "text"), ("Radio", 1)])
def test_a_counter_writer_the_walk_asks_again_later_keeps_its_gate_reachable(control: str, answer) -> None:
    """``t`` reads and writes the counter, so the counter is read in file
    order, but its gate is closed at its place and opens once ``w`` sets the
    counter, so the walk asks ``t`` after ``w`` (#2260). The file-order chain
    of the counter's versions would never hold the 3 every such walk gives
    ``g``, whether ``t``'s gate is lowered (a Radio) or not (a Textarea), so
    the counter is left free in both bases (#2835): ``g`` is never called
    unreachable, a check every walk passes there is no error, and one every
    walk fails is still infeasible."""
    if control == "Textarea":
        t = '        - id: t\n          kind: Question\n          title: "t?"\n          input: {control: Textarea}\n'
        items = t + _pre("x == 1") + _code("x = x + 2")
    else:
        items = _radio("t", _pre("x == 1"), _code("x = x + 2"))
    for check, accepted_by_g, findings in (
        ("x == 3", True, {"tautological_postcondition"}),
        ("x == 5", False, {"infeasible_postcondition"}),
    ):
        document = _items_document(
            items + _radio("w", _pre("x == 0"), _code("x = 1")) + _radio("g", _pre("x == 3"), _post(check)),
            "x = 0",
        )

        shown, accepted = _walk(document, {"t": answer, "w": 1, "g": 1})
        assert (shown, accepted) == (["w", "t", "g"], ["w", "t", "g"] if accepted_by_g else ["w", "t"])

        result = evaluate_publish_gate_content(document)
        assert {i["type"] for i in result.issues if i["item_id"] == "g"} == findings, result.issues
        assert result.ok == accepted_by_g, result.issues


#: Each: codeInit, ``t``'s gate (its predicates), the later writer ``w``'s codeBlock (``w``
#: reads the counter too, below 9, so it is an accumulator). ``t``'s
#: gate is closed at its place and ``w`` opens it, so the walk asks ``t``
#: after ``w``. Each counter misses in one way a counter that only grows
#: read by a gate that bounds it only above (#2839), so ``t`` stays
#: re-askable and its gate reachable: read at its file-order prefix, the gate
#: would be NEVER.
NOT_CLIMBING: dict[str, tuple[str, str | tuple[str, ...], str]] = {
    "lower_bound_gate": ("x = 0", "x >= 1", "x = x + 1"),
    "equality_gate": ("x = 0", "x == 1", "x = x + 1"),
    "one_predicate_of_two_bounded_below": ("x = 0", ("x < 9", "x >= 1"), "x = x + 1"),
    "negated_gate": ("x = 0", "not x < 1", "x = x + 1"),
    "chained_gate": ("x = 0", "0 < x < 9", "x = x + 1"),
    "subtraction": ("x = 2", "x < 1", "x = x - 2"),
    "augmented_subtraction": ("x = 2", "x < 1", "x -= 2"),
    "negative_increment": ("x = 2", "x < 1", "x = x + -2"),
    "augmented_negative_increment": ("x = 2", "x < 1", "x += -2"),
    "multiplication": ("x = 2", "x < 1", "x = x * 0"),
    "reset": ("x = 2", "x < 1", "x = 0"),
    "loop_target": ("x = 2", "x < 1", "for x in [0]:\n    pass"),
    "unpacking": ("x = 2", "x < 1", "x, y = 0, 0"),
    "walrus": ("x = 2", "x < 1", "y = (x := 0)"),
    "match_capture": ("x = 2", "x < 1", "match 0:\n    case x:\n        pass"),
    "added_variable": ("x = 2\ny = 0\ny = y - 2", "x < 1", "x = x + y"),
    "added_answer": ("x = 2", "x < 1", "x = x + w.outcome - 3"),
}


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize("shape", sorted(NOT_CLIMBING))
def test_a_counter_that_may_fall_or_is_bounded_below_keeps_its_re_asked_writer_reachable(shape: str) -> None:
    """Only a counter every codeBlock raises by a non-negative literal and
    every gate bounds only above keeps its chain past a re-askable writer
    (#2839): a gate it closed stays closed. Any other shape keeps the
    #2835 rule, so ``t``, which the walk asks after ``w``, is never called
    unreachable."""
    init, gate, code = NOT_CLIMBING[shape]
    predicates = (gate,) if isinstance(gate, str) else gate
    precondition = "          precondition:\n" + "".join(f"            - predicate: {p!r}\n" for p in predicates)
    document = _items_document(
        _radio("t", precondition, _code("x = x + 2")) + _radio("w", _pre("x < 9"), _code(code)), init
    )

    assert _walk(document, {"t": 1, "w": 1})[0] == ["w", "t"]

    builder = QMLEngine(QMLState(QMLLoader(schema_path=None).load_from_string(document))).static_builder
    assert "x" in builder.accumulator_variables()
    assert "x" not in builder._climbing_counters()
    result = evaluate_publish_gate_content(document)
    assert "t" not in {i["item_id"] for i in result.issues if i["type"] == "unreachable_item"}, result.issues


#: ``w`` adds 1 to the counter only while it is below 1, so the order of the
#: writes decides whether ``g`` (``x == 3``) is reached.
_ONCE_BELOW_ONE = _code("if x < 1:\n    x = x + 1")

#: Each: the document, the answers of a walk that reaches the judged item
#: (``None`` where the walk is not deterministic), the external answers
#: survey init prefills, and the judged item. The counter only grows, yet its
#: writes run out of file order or read what changes between them (Codex on
#: #2839's PR, three rounds): a writer's gate has a part besides upper
#: bounds of the counter (one that raises at its place and is skipped by a
#: short circuit later, an answer a codeBlock changes, through an alias too,
#: a random draw, or a second counter that holds no number); a write's
#: branch, or a statement that may raise before it, reads an answer or a
#: variable a re-asked item rewrites; code
#: answers a writer, or the writer rewrites its own answer; or an external
#: item survey init prefills writes the counter, stores another writer's
#: answer, or checks the counter before any writer runs.
REORDERED_CLIMBING: dict[str, tuple[str, dict | None, str]] = {
    "short_circuit_past_a_raising_part": (
        _items_document(
            _radio("z")
            + _radio("a", _pre("z.outcome == 2"))
            + _radio("t", _pre("(x < 1 and a.outcome > 0) or 1 == 1"), _code("x = x + 2"))
            + _radio("w", _pre("x < 9"), _ONCE_BELOW_ONE)
            + _radio("g", _pre("x == 3")),
            "x = 0",
        ),
        {"z": 1, "a": 1, "t": 1, "w": 1, "g": 1},
        "g",
    ),
    "answer_changed_through_an_alias": (
        _items_document(
            _radio("a")
            + _radio("t", _pre("x < 9 and a.outcome == 2"), _code("x = x + 2"))
            + _radio("w", _pre("x < 9"), _code("if x < 1:\n    x = x + 1\nother = a\nother.outcome = 2"))
            + _radio("g", _pre("x == 3")),
            "x = 0",
        ),
        {"a": 1, "t": 1, "w": 1, "g": 1},
        "g",
    ),
    "random_draw": (
        _items_document(
            _radio("t", _pre("x < 9 and random.randint(0, 1) == 1"), _code("x = x + 2"))
            + _radio("w", _pre("x < 9"), _ONCE_BELOW_ONE)
            + _radio("g", _pre("x == 3")),
            "x = 0",
        ),
        None,
        "g",
    ),
    "answer_a_re_asked_item_rewrites": (
        _items_document(
            _radio("a")
            + _radio("z", _pre("x >= 1"), _code("a.outcome = 1"))
            + _radio("b1", _code("a.outcome = 2"))
            + _radio("t", _pre("x < 9"), _code("x = x + 2"))
            + _radio("w", _pre("x < 9"), _code("if a.outcome == 1:\n    x = x + 1"))
            + _radio("g", _pre("x == 3")),
            "x = 0",
        ),
        {"a": 1, "z": 1, "b1": 1, "t": 1, "w": 1, "g": 1},
        "g",
    ),
    "second_counter_holding_no_number": (
        _items_document(
            _radio("u1", _pre("y < 1"), _code("y = y + 1"))
            + _radio("u2", _pre("y < 1"), _code("y = y + 1"))
            + _radio("t", _pre("(x < 1 and y < 1) or x < 9"), _code("x = x + 2"))
            + _radio("w", _pre("x < 9"), _ONCE_BELOW_ONE)
            + _radio("g", _pre("x == 3")),
            "x = 0\ny = None",
        ),
        {"t": 1, "w": 1, "g": 1, "u1": 1, "u2": 1},
        "g",
    ),
    "variable_a_re_asked_item_rewrites": (
        _items_document(
            _radio("z", _pre("x >= 1"), _code("y = 1"))
            + _radio("b1", _code("y = 2"))
            + _radio("t", _pre("x < 9"), _code("x = x + 2"))
            + _radio("w", _pre("x < 9"), _code("if y == 1:\n    x = x + 1"))
            + _radio("g", _pre("x == 3")),
            "x = 0\ny = 0",
        ),
        dict.fromkeys(["z", "b1", "t", "w", "g"], 1),
        "g",
    ),
    "write_stopped_by_a_raise_on_a_rewritten_variable": (
        _items_document(
            _radio("z", _pre("x >= 1"), _code("y = 1"))
            + _radio("b1", _code("y = 2"))
            + _radio("t", _pre("x < 9"), _code("x = x + 2"))
            + _radio("w", _pre("x < 9"), _code("assert y == 1\nx = x + 1"))
            + _radio("g", _pre("x == 3")),
            "x = 0\ny = 0",
        ),
        dict.fromkeys(["z", "b1", "t", "w", "g"], 1),
        "g",
    ),
    "writer_answered_by_code": (
        _items_document(
            _radio("a")
            + _radio("z", _pre("x >= 1"), _code("a.outcome = 1"))
            + _radio("b1", _code("a.outcome = 2"))
            + _radio("t", _pre("x < 9"), _code("x = x + 2"))
            + _radio("s", _code("if a.outcome == 1:\n    w.outcome = 1"))
            + _radio("w", _code("x = x + 1"))
            + _radio("v", _pre("x < 9"), _code("x = x + 2"))
            + _radio("g", _pre("x == 4")),
            "x = 0",
        ),
        dict.fromkeys(["a", "z", "b1", "t", "s", "w", "v", "g"], 1),
        "g",
    ),
    "writer_rewrites_its_own_answer": (
        _items_document(
            _radio("a")
            + _radio("z", _pre("x >= 1"), _code("a.outcome = 1"))
            + _radio("b1", _code("a.outcome = 2"))
            + _radio("t", _pre("x < 9"), _code("x = x + 2"))
            + _radio(
                "w",
                _code("if a.outcome == 1:\n    w.outcome = 1\nelse:\n    w.outcome = 2\nif w.outcome == 1:\n    x = x + 1"),
            )
            + _radio("v", _pre("x < 9"), _code("x = x + 2"))
            + _radio("g", _pre("x == 5")),
            "x = 0",
        ),
        dict.fromkeys(["a", "z", "b1", "t", "w", "v", "g"], 1),
        "g",
    ),
    "aliased_store_reopens_another_writer": (
        _items_document(
            _radio("a")
            + _radio("u", _pre("a.outcome == 2"), _code("x = x + 2"))
            + _radio("t", _pre("x < 9"), _code("if x < 1:\n    x = x + 1\nother = a\nother.outcome = 2"))
            + _radio("v", _pre("x < 9"), _code("x = x + 2"))
            + _radio("g", _pre("x == 5")),
            "x = 0",
        ),
        dict.fromkeys(["a", "u", "t", "v", "g"], 1),
        "g",
    ),
    "random_gate_on_another_writer": (
        _items_document(
            _radio("u", _pre("random.randint(0, 1) == 1"), _code("x = x + 2"))
            + _radio("t", _pre("x < 9"), _ONCE_BELOW_ONE)
            + _radio("v", _pre("x < 9"), _code("x = x + 2"))
            + _radio("g", _pre("x == 5")),
            "x = 0",
        ),
        None,
        "g",
    ),
}


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize("shape", sorted(REORDERED_CLIMBING))
def test_a_climbing_counter_whose_writers_the_walk_may_reorder_stays_free(shape: str) -> None:
    """Only a gate made of nothing but upper bounds on one climbing counter
    stays closed once closed, and only writes that read nothing but the
    counter and their own answer keep their value (#2839): any other shape
    leaves the counter to the #2835 rule, so the item a walk reaches is never
    called unreachable or its check infeasible."""
    document, answers, judged = REORDERED_CLIMBING[shape]

    if answers is not None:
        state = QMLState(QMLLoader(schema_path=None).load_from_string(document))
        FlowProcessor(state)
        shown: list[str] = []
        while (item := FlowProcessor.from_cached_state(state).get_current_item(state, backward=False)) and not (
            item.get("isLast") or item["id"] in shown
        ):
            shown.append(item["id"])
            FlowProcessor.from_cached_state(state).process_item(
                state, item["id"], answers[item["id"]], source=SOURCE_RESPONDENT
            )
        assert judged in shown, shown

    builder = QMLEngine(QMLState(QMLLoader(schema_path=None).load_from_string(document))).static_builder
    assert "x" in builder._reordered_accumulators()
    result = evaluate_publish_gate_content(document)
    refused = {"unreachable_item", "infeasible_postcondition", "globally_false_postcondition"}
    assert not {i["type"] for i in result.issues if i["item_id"] == judged} & refused, result.issues


#: An external writer ``w`` of a variable an earlier item writes, and the
#: item ``g`` that reads it (#2841): the items asked when ``w`` is supplied.
_EXTERNAL = "          external: true\n"
EXTERNAL_WRITERS = {
    "gate_on_the_sum": (_code("x = x + 2"), _EXTERNAL + _ONCE_BELOW_ONE, _pre("x == 3"), ["t"]),
    "check_on_the_sum": (_code("x = x + 2"), _EXTERNAL + _ONCE_BELOW_ONE, _post("x == 2"), ["t", "g"]),
    "climbing_counter": (
        _pre("x < 9") + _code("x = x + 2"),
        _EXTERNAL + _pre("x < 9") + _code("x = x + 1"),
        _pre("x < 0"),
        ["t"],
    ),
}


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize("shape", sorted(EXTERNAL_WRITERS))
def test_an_external_writer_writes_at_its_place(shape: str) -> None:
    """A prefilled item's codeBlock runs after the writers before it, as the
    model chains the writes (#2841), so the walk asks the same items whether
    ``w`` is supplied or asked, an item it shows is never refused, and a
    climbing counter with an external writer keeps its exact verdict."""
    t, w, g, asked = EXTERNAL_WRITERS[shape]
    document = _items_document(_radio("t", t) + _radio("w", w) + _radio("g", g), "x = 0")

    for supplied in ({"w": 1}, {}):
        state = QMLState(QMLLoader(schema_path=None).load_from_string(document))
        FlowProcessor(state).apply_external_inputs(state, supplied)
        shown: list[str] = []
        while (item := FlowProcessor.from_cached_state(state).get_current_item(state)) and not item.get("isLast"):
            shown.append(item["id"])
            result = FlowProcessor.from_cached_state(state).process_item(
                state, item["id"], 1, source=SOURCE_RESPONDENT
            )
            assert result["success"], result
        assert shown == (asked if supplied else [asked[0], "w", *asked[1:]])
        assert state.get_history()[:2] == ["t", "w"]

    issues = {(i["type"], i["item_id"]) for i in evaluate_publish_gate_content(document).issues}
    refused = {("unreachable_item", "g"), ("infeasible_postcondition", "g"), ("globally_false_postcondition", "g")}
    if "g" in asked:
        assert not issues & refused, issues
    if shape == "climbing_counter":
        assert ("unreachable_item", "g") in issues, issues


@pytest.mark.integration
@pytest.mark.z3
def test_a_climbing_counter_keeps_its_chain_past_a_writer_it_closed() -> None:
    """The article's shape (#2839): each writer adds a literal and every gate
    bounds the counter only above, so a writer whose gate the counter closed
    is never asked again, though the static re-ask test calls ``a``
    re-askable (``b`` and ``c`` write after it). The chain holds, so every
    version of the counter is at least its codeInit 0 and ``g`` (below 0) is
    unreachable, as every walk agrees, while ``h`` is asked when ``b`` adds
    nothing."""
    document = _items_document(
        _radio("a", _pre("x < 1"), _code("x += 1"))
        + _radio("b", _pre("x < 5"), _code("if b.outcome == 1:\n    x = 1 + x"))
        + _radio("c", _code("x = x + 1"))
        + _radio("g", _pre("x < 0 or x <= -1"))
        + _radio("h", _pre("3 > x and 9 >= x")),
        "x = 0",
    )

    for b in (1, 2):
        shown = _walk(document, {"a": 1, "b": b, "c": 1, "g": 1, "h": 1})[0]
        assert shown == (["a", "b", "c", "h"] if b == 2 else ["a", "b", "c"])

    builder = QMLEngine(QMLState(QMLLoader(schema_path=None).load_from_string(document))).static_builder
    assert builder._re_askable("a") and builder._climbing_counters() == {"x"}
    assert "x" not in builder._reordered_accumulators()
    result = evaluate_publish_gate_content(document)
    assert {i["item_id"] for i in result.issues if i["type"] == "unreachable_item"} == {"g"}, result.issues


@pytest.mark.integration
@pytest.mark.z3
def test_a_counter_whose_re_askable_writer_is_its_last_keeps_its_chain() -> None:
    """``x`` and ``y`` are counters (D91); ``x`` is read only in
    postconditions, so no writer of it is re-asked for ``x``. ``t`` writes
    ``x`` last, and its gate reads ``y``, which ``b`` steps after it, so the
    walk asks ``t`` again once ``b`` opens its gate (#2260). No writer of
    ``x`` comes after ``t``, so its write still follows every other writer's:
    ``x``'s file-order chain holds, ``x`` never exceeds 3, and a gate above 3
    stays NEVER (#2835 frees only a counter rewritten after a later
    writer)."""
    document = _items_document(
        _radio("a", _pre("y < 5"), _code("y = y + 1"))
        + _radio("w", _post("x < 9"), _code("x = x + 1"))
        + _radio("t", _pre("y == 2"), _post("x < 9"), _code("x = x + 2"))
        + _radio("b", _pre("y < 5"), _code("y = y + 1"))
        + _radio("g", _pre("x == 3"))
        + _radio("h", _pre("x > 3")),
        "x = 0\ny = 0",
    )

    shown, accepted = _walk(document, dict.fromkeys(["a", "w", "t", "b", "g", "h"], 1))
    assert (shown, accepted) == (["a", "w", "b", "t", "g"], ["a", "w", "b", "t", "g"])

    builder = QMLEngine(QMLState(QMLLoader(schema_path=None).load_from_string(document))).static_builder
    assert builder.accumulator_variables() == {"x", "y"}
    assert builder._re_askable("t") and not builder._re_askable("w")
    result = evaluate_publish_gate_content(document)
    unreachable = {i["item_id"] for i in result.issues if i["type"] == "unreachable_item"}
    assert unreachable == {"h"}, result.issues


@pytest.mark.integration
@pytest.mark.z3
def test_a_late_last_writer_reading_another_counter_keeps_its_gate_reachable() -> None:
    """``t`` writes ``x`` last, so ``x`` keeps its chain, but its gate reads
    the counter ``y``, which ``b`` steps after it, so the walk asks ``t``
    after ``b`` and its block reads ``y`` as 1, not at its file-order 0
    (#2835, Codex on its PR). A kept chain's write that may read a later
    state is free where it ran, in both bases: ``g`` is not unreachable and
    its passing check is no error."""
    t = '        - id: t\n          kind: Question\n          title: "t?"\n          input: {control: Textarea}\n'
    document = _items_document(
        _radio("w", _post("x < 9"), _code("x = 1"))
        + t + _pre("y == 1") + _post("x < 9") + _code("x = x + y + 1")
        + _radio("b", _pre("y < 5"), _code("y = y + 1"))
        + _radio("d", _pre("y < 5"), _code("y = y + 1"))
        + _radio("g", _pre("x == 3"), _post("x == 3")),
        "x = 0\ny = 0",
    )

    shown, accepted = _walk(document, {"w": 1, "t": "text", "b": 1, "d": 1, "g": 1})
    assert (shown, accepted) == (["w", "b", "t", "d", "g"], ["w", "b", "t", "d", "g"])

    result = evaluate_publish_gate_content(document)
    assert result.ok, result.issues
    assert not [i for i in result.issues if i["item_id"] == "g" and i["severity"] == "error"], result.issues


@pytest.mark.integration
@pytest.mark.z3
def test_an_answer_given_late_reopens_an_earlier_counter_writer() -> None:
    """``u`` is skipped at its place and asked once ``b`` steps ``y`` to 2;
    its answer then opens ``t``'s gate, so the walk asks ``t``, an earlier
    writer of ``x``, after the later writer ``w``. A respondent's answer is
    written when its item is asked, so ``t`` is re-askable and ``x`` is left
    free (#2835, Codex on its PR): ``g`` is not unreachable."""
    w = '        - id: w\n          kind: Question\n          title: "w?"\n          input: {control: Textarea}\n'
    document = _items_document(
        _radio("a", _pre("y < 5"), _code("y = y + 1"))
        + _radio("u", _pre("y == 2"))
        + _radio("t", _pre("u.outcome == 1"), _post("x < 9"), _code("x = x + 2"))
        + w + _pre("y == 1") + _post("x < 9") + _code("x = 1")
        + _radio("b", _pre("y < 5"), _code("y = y + 1"))
        + _radio("g", _pre("x == 3"), _post("x == 3")),
        "x = 0\ny = 0",
    )

    shown, accepted = _walk(document, {"a": 1, "u": 1, "t": 1, "w": "text", "b": 1, "g": 1})
    assert (shown, accepted) == (["a", "w", "b", "u", "t", "g"], ["a", "w", "b", "u", "t", "g"])

    builder = QMLEngine(QMLState(QMLLoader(schema_path=None).load_from_string(document))).static_builder
    assert builder._re_askable("t")
    result = evaluate_publish_gate_content(document)
    assert result.ok, result.issues
    assert not [i for i in result.issues if i["item_id"] == "g" and i["severity"] == "error"], result.issues


@pytest.mark.integration
@pytest.mark.z3
def test_a_cycle_is_lowered_in_its_walks_order_and_keeps_its_other_verdicts() -> None:
    """``q`` and ``w`` read each other: a ``dependency_cycle`` (#1979). It is
    asked in file order, the order the build lowers too, and nothing but the
    cycle reads ahead, so no verdict beside the cycle error is withheld
    (#2831): an item
    gated on a variable only codeInit sets is still found unreachable, and
    one checked against it still has its impossible check refused."""
    document = _items_document(
        _radio("b", _code("t = x if b.outcome == 2 else 1"))
        + _radio("q", _code("pass"), _post("q.outcome is not None"), _CHECK.format("b.outcome == x"))
        + _radio("a", _code("early = q.outcome"))
        + _radio("w", _code("x = 1"), _post("w.outcome is not None"), _CHECK.format("q.outcome == 1"))
        + _radio("n", _pre("never == 1"))
        + _radio("k", _post("never == 1")),
        "early = 0\nnever = 0",
    )
    builder = QMLEngine(QMLState(QMLLoader(schema_path=None).load_from_string(document))).static_builder

    assert builder.topology.has_cycles
    assert builder._lowered_order == builder.topology.get_topological_order()
    assert not builder.solver_budget.withheld

    result = evaluate_publish_gate_content(document)
    assert [i for i in result.issues if i["type"] == "dependency_cycle"], result.issues
    assert [i for i in result.issues if i["item_id"] == "n" and i["type"] == "unreachable_item"], result.issues
    assert [i for i in result.issues if i["item_id"] == "k" and i["type"] == "infeasible_postcondition"], result.issues
    assert not [i for i in result.issues if i["type"] in ("undecided_check", "validation_incomplete")], result.issues

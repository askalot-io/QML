"""
The static verdicts never claim more than the runtime does, on generated questionnaires.

Tests the soundness of ``ValidationProcessor``'s verdicts against the real
runtime (``FlowProcessor``), over questionnaires ``tests/helpers/soundness_fuzz``
generates from a seed (2-4 items with whole-number and text answers, variables,
matrix cells and rows, codeInit and codeBlock stores, conditions inside the
verified grammar comparing them), over the same questionnaires with one
item gated by a condition outside that grammar, and over questionnaires whose
codeBlocks write variables and answers in verified and unverified forms:
- no item the validator calls NEVER (or ``unreachable_item``) is reached by a walk
- no postcondition it calls INFEASIBLE is met by an answer a walk gives
- no item it calls ALWAYS is skipped by a walk, unless it says the verdict is
  withheld (an inexact or skipped condition, an unbound name, a cycle)
- no postcondition it calls TAUTOLOGICAL refuses an answer a walk gives
- every condition the generator draws lies inside the verified grammar
- a condition outside the grammar is reported as a ``skipped_condition``, and
  its item gets no NEVER, INFEASIBLE or ALWAYS verdict
- where a statement outside the code grammar may leave text, ``None``, a
  list's member or an aliased item's answer in what a condition reads, no
  verdict a walk refutes is claimed, every condition left out for such a
  read is reported, and the loader and the publish gate take every such
  questionnaire on its shape
- the code-value lane's statements lie on the side of the code grammar their
  list says, and 1000 seeds draw every category outside it; its oracle wants
  one finding for each condition left out
- a fixed CI set of seeds, plus the seeds that found a counterexample before
  #2300 (an unanswered cell of a written matrix) and #2315 (a codeBlock reads
  an unanswered cell)
- ``QML_SOUNDNESS_FUZZ_CASES`` widens the range for a local run

These integration tests walk every combination of a small answer domain per
item through the runtime, on a copy of the state at each branch, so the ground
truth is what a respondent can actually reach, not a model of it. Each
counterexample is also written out as a named test in
``test_validation_to_issues.py``.
"""

import ast
import copy
import os

import pytest
from askalot_qml.core.publish_gate import evaluate_publish_gate_content
from askalot_qml.core.python_runner import sandbox_names
from askalot_qml.core.qml_loader import QMLLoader
from askalot_qml.core.validation_processor import ValidationProcessor
from askalot_qml.models.qml_state import QMLState
from askalot_qml.z3.grammar import outside_code_grammar, outside_grammar

from tests.helpers.soundness_fuzz import (
    OUTSIDE_WRITES,
    VALUE_READER,
    VERIFIED_WRITES,
    Case,
    case,
    check,
    check_code_values,
    code_value_case,
    outside_case,
    outside_claims,
    qml_source,
    unreported,
)

#: Seeds that found a counterexample: a matrix cell left unanswered beside one
#: a codeBlock writes (#2300), and a codeBlock reading such a cell (#2315).
#: Each still draws a matrix beside a codeBlock, not the questionnaire it found;
#: the named tests in ``test_validation_to_issues.py`` hold those.
_FOUND = [1791, 2142, 3159, 4389, 4583]

_CASES = int(os.environ.get("QML_SOUNDNESS_FUZZ_CASES", "200"))

_SEEDS = sorted(set(range(_CASES)) | set(_FOUND))


@pytest.mark.parametrize("seed", _SEEDS)
def test_the_static_verdicts_hold_on_every_walk(seed):
    """Every verdict the validator gives on case ``seed`` holds on every walk
    of the runtime over the answers it tries."""
    assert check(seed) == []


def test_the_generator_draws_only_inside_the_grammar():
    """Every pre- and postcondition of every case lies inside the verified
    grammar, so the soundness cases exercise the lowering, not the skip."""
    outside = {}
    for seed in _SEEDS:
        doc = case(seed).doc
        items = {item["id"] for item in doc["items"]}
        textareas = {item["id"] for item in doc["items"] if item["input"]["control"] == "Textarea"}
        for item in doc["items"]:
            for kind in ("precondition", "postcondition"):
                for condition in item.get(kind) or []:
                    tree = ast.parse(condition["predicate"], mode="eval")
                    found = outside_grammar(
                        tree, items=items, textareas=textareas, checkboxes=(), ranges=()
                    )
                    if found is not None:
                        outside[(seed, item["id"], condition["predicate"])] = found
    assert outside == {}


@pytest.mark.parametrize("seed", _SEEDS)
def test_a_condition_outside_the_grammar_is_skipped_and_claims_nothing(seed):
    """The item gated by a construct outside the grammar is reported as a
    skipped condition and gets no NEVER, INFEASIBLE or ALWAYS verdict."""
    assert outside_claims(outside_case(seed)) == []


@pytest.mark.parametrize("seed", range(_CASES))
def test_the_verdicts_hold_on_what_code_writes_in_any_form(seed):
    """Every verdict on code-value case ``seed`` holds on every walk: a
    variable or an answer a statement outside the code grammar may have left
    text, ``None`` or a list's member in is read as no number, and a
    condition left out for reading one is reported."""
    assert check_code_values(seed) == []


def test_the_code_value_lane_draws_both_sides_of_the_code_grammar():
    """Each ``VERIFIED_WRITES`` form is inside the code grammar and each
    ``OUTSIDE_WRITES`` form outside it, and 1000 seeds draw every category
    outside it, a stopped codeInit included."""
    fill = {"x": "v", "y": "w", "n": "1", "q": "a", "p": "a", "r": "a.outcome", "c": "m.outcome[0][0]"}

    def judged(form: str) -> str | None:
        return outside_code_grammar(
            ast.parse(form.format(**fill)),
            items={"a", "b", "c", "m", "r", "g", "z"},
            textareas=(),
            checkboxes=(),
            ranges={"r"},
            cells={"m": 2, "g": 1},
            reserved=sandbox_names(),
            rebound=(),
        )

    assert [form for form in VERIFIED_WRITES if judged(form) is not None] == []
    assert [form for forms in OUTSIDE_WRITES.values() for form in forms if judged(form) is None] == []
    drawn = set().union(*(code_value_case(seed).drawn for seed in range(1000)))
    assert drawn == {*OUTSIDE_WRITES, "init_stop"}


def test_the_oracle_wants_a_finding_for_each_condition_left_out():
    """A gate and a check of one item both left out for an unverified read
    need a finding each: the gate's alone does not report the check."""
    radio = {"control": "Radio", "labels": {1: "one", 2: "two"}}
    item = {"blockId": "b1", "kind": "Question", "input": radio}
    doc = {
        "title": "two conditions left out",
        "codeInit": "v = 0",
        "blocks": [{"id": "b1", "kind": "Group", "title": "B"}],
        "items": [
            {**item, "id": "a", "title": "a", "codeBlock": 'v = "x"'},
            {
                **item,
                "id": VALUE_READER,
                "title": "z",
                "precondition": [{"predicate": "v == 1"}],
                "postcondition": [{"predicate": "v != 1"}],
            },
        ],
    }
    c = Case(-1, doc, {"a": [1, 2], VALUE_READER: [1, 2]})

    class GateFindingOnly(ValidationProcessor):
        def to_issues(self):
            return [issue for issue in super().to_issues() if "has a postcondition that" not in issue["message"]]

    assert unreported(c, ValidationProcessor(QMLState(copy.deepcopy(doc)))) == []
    (missing,) = unreported(c, GateFindingOnly(QMLState(copy.deepcopy(doc))))
    assert "postcondition" in missing


def test_the_loader_and_the_gate_take_every_code_value_case_on_its_shape():
    """Each code-value case loads as a QML document, and the publish gate
    refuses none for its shape (a frozen variable, an undefined name, unsafe
    code): what it refuses, it refuses on a verdict."""
    shape = {"frozen_variable", "undefined_name", "unsafe_code"}
    refused = {}
    for seed in range(min(_CASES, 200)):
        source = qml_source(code_value_case(seed).doc)
        QMLLoader().load_from_string(source)
        found = {issue["type"] for issue in evaluate_publish_gate_content(source).issues} & shape
        if found:
            refused[seed] = sorted(found)
    assert refused == {}

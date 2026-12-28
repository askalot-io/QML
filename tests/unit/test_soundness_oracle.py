"""
The soundness fuzzer's oracle records how its walks ended.

Tests ``tests/helpers/soundness_fuzz.explore`` and its ``Facts``:
- a case cut off at ``max_runs`` is marked truncated, a full one is not
- a walk whose codeBlock stores a list into a scalar answer runs to its end,
  the item asked all the same (#2763)
- a questionnaire whose first item refuses every answer completes no walk
- a blank answer a postcondition waives is recorded apart from a value
- ``exhaustive`` is true only for a case neither truncated nor looped
- ``census`` names the controls, block shapes and constructs of a document
- an INFEASIBLE verdict on an item whose only check is its block's is held
  against the walks like one on its own check
- a Roster's item is one place per ticked key: both iterations are walked
- a walk the runtime sends back to a place it already answered is ended as
  looped: no completion, and the case is not exhaustive
- precision counts an item as tight only when its verdict is exactly what
  the walks show and nothing was withheld about it or its block, and a
  truncated case counts on neither side
- an item flagged accumulated dead code that a walk reaches, and "no valid
  completion" beside a completed walk, are violations; the deep pass is asked
  for only up to DEEP_ITEMS items
- an external item answered from outside is recorded as prefilled, reached
  and accepted; one whose gate declines the prefill is walked like any other

These unit tests drive the real runtime on hand-built questionnaires of two
or three items, because the oracle is the ground truth every soundness check
compares the validator with: a check that reads "no walk reached it" from a
walk that never finished would call a sound verdict wrong, or a wrong one
tight.
"""

import copy
import logging

import pytest
from askalot_qml.core.validation_processor import ValidationProcessor
from askalot_qml.models.qml_state import QMLState

from tests.helpers.soundness_fuzz import (
    DEEP_ITEMS,
    Case,
    _loaded,
    census,
    explore,
    precision,
    violations,
)

_RADIO = {"control": "Radio", "labels": {1: "one", 2: "two"}}


def _doc(*items: dict) -> dict:
    return {
        "title": "oracle",
        "blocks": [{"id": "b1", "kind": "Group", "title": "B"}],
        "items": [{"blockId": "b1", "kind": "Question", "title": item["id"], "input": dict(_RADIO), **item} for item in items],
    }


@pytest.fixture(autouse=True)
def _quiet():
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    yield
    logging.disable(previous)


def test_a_case_cut_off_at_max_runs_is_truncated():
    c = Case(-1, _doc({"id": "a"}, {"id": "b"}), {"a": [1, 2], "b": [1, 2]})

    cut, full = explore(c, max_runs=1), explore(c)

    assert cut.truncated and not cut.exhaustive
    assert (cut.runs, cut.completed) == (1, 1)
    assert not full.truncated and full.exhaustive
    assert (full.runs, full.completed) == (4, 4)


def test_a_walk_goes_on_past_a_list_stored_into_a_scalar_answer():
    c = Case(-1, _doc({"id": "a", "codeBlock": "b.outcome = [1, 2]"}, {"id": "b"}), {"a": [1, 2], "b": [1, 2]})

    facts = explore(c)

    assert facts.exhaustive and (facts.runs, facts.completed) == (4, 4)
    assert facts.reached == {"a", "b"}


def test_no_walk_completes_when_the_first_item_refuses_every_answer():
    doc = _doc({"id": "a", "postcondition": [{"predicate": "a.outcome == 9", "hint": "h"}]}, {"id": "b"})

    facts = explore(Case(-1, doc, {"a": [1, 2], "b": [1]}))

    assert facts.completed == 0
    assert facts.rejected == {"a"} and not facts.accepted


def test_a_blank_a_postcondition_lets_by_is_recorded_apart_from_a_value():
    doc = _doc({"id": "a", "postcondition": [{"predicate": "a.outcome != 2", "hint": "h"}]}, {"id": "b"})

    facts = explore(Case(-1, doc, {"a": [None, 2], "b": [1]}))

    assert "a" in facts.accepted_blank and "a" not in facts.accepted_value
    assert "a" in facts.rejected
    assert facts.accepted_value == {"b"}


@pytest.mark.parametrize(
    ("predicate", "answer", "blank"),
    [
        ("g.outcome[0] != 9 and g.outcome[1] != 9", [None, 1], True),
        ("g.outcome[0] is None or g.outcome[1] == 9", [None, 1], False),
        ("g.outcome[0] is None or g.outcome[1] != 9", [None, None], True),
        ("g.outcome is None or g.outcome[0] == 9", None, False),
        ("g.outcome[-1] is None", [1, None], False),
        ("g.outcome[1] != 9", [1], True),
    ],
)
def test_an_empty_cell_counts_as_an_answer_only_where_the_check_tests_it(predicate, answer, blank):
    """What the check itself says about an empty cell is its author's answer to
    it, so INFEASIBLE is refuted by it; any other accepted empty cell is a blank."""
    group = {"id": "g", "kind": "QuestionGroup", "questions": ["x", "y"], "postcondition": [{"predicate": predicate, "hint": "h"}]}

    facts = explore(Case(-1, _doc(group, {"id": "b"}), {"g": [answer], "b": [1]}))

    assert ("g" in facts.accepted_blank, "g" in facts.accepted_value) == (blank, not blank)


def test_an_answer_with_an_empty_cell_does_not_refute_infeasible():
    """Two different codes out of one: only a blank passes, and the verdict is
    judged on whole answers (#3002)."""
    rule = "g.outcome[0] != g.outcome[1] and g.outcome[0] != 2 and g.outcome[1] != 2"
    group = {"id": "g", "kind": "QuestionGroup", "questions": ["x", "y"], "postcondition": [{"predicate": rule, "hint": "h"}]}
    c = Case(-1, _doc(group, {"id": "b"}), {"g": [[1, None], [1, 1], [1, 2]], "b": [1]})
    facts = explore(c)

    assert "g" in facts.accepted
    assert ValidationProcessor(QMLState(copy.deepcopy(c.doc))).get_item_classifications()["g"]["postcondition"]["invariant"] == "INFEASIBLE"
    assert violations(c, facts) == []


def test_the_census_names_what_a_document_holds():
    doc = _doc(
        {"id": "a", "codeBlock": "v = a.outcome % 2\nv //= 1"},
        {"id": "b", "precondition": [{"predicate": "None is not a.outcome and any([v]) and all([v])"}], "external": True},
        {"id": "c", "postcondition": [{"predicate": "len([a.outcome]) == 1 or a.outcome & 1 == 1"}]},
    )
    doc["codeInit"] = "v = 0\nw = [1][0]"
    doc["blocks"] = [
        {"id": "b1", "kind": "Group", "title": "B", "precondition": [{"predicate": "v is None"}]},
        {"id": "b2", "kind": "Roster", "title": "R"},
        {"id": "b3", "kind": "Group", "title": "C", "count": 1},
    ]

    assert census(doc) == {
        "control:Radio", "codeInit", "codeBlock", "external", "second_block", "block_condition", "roster",
        "capped_group", "is None", "is not None", "%", "//", "&", "len", "any", "all", "subscript",
    }


def test_a_block_check_counts_as_the_items_own_for_infeasible():
    """An item with no check of its own still answers to its block's: a
    validator calling that check INFEASIBLE is refuted by an accepted answer."""
    doc = _doc({"id": "a"}, {"id": "b"})
    doc["blocks"] = [{"id": "b1", "kind": "Group", "title": "B", "postcondition": [{"predicate": "a.outcome >= 1", "hint": "h"}]}]
    c = Case(-1, doc, {"a": [1, 2], "b": [1]})

    class CallsItInfeasible:
        def to_issues(self, *, deep: bool = False):
            return []

        def get_item_classifications(self):
            return {"b": {"precondition": {"status": "ALWAYS"}, "postcondition": {"invariant": "INFEASIBLE"}}}

    assert violations(c, explore(c), CallsItInfeasible()) == [
        "b: an answer meets its postcondition, but the validator says none does (INFEASIBLE)"
    ]


def test_a_prefill_is_recorded_and_a_declined_one_is_walked():
    """An ungated external item answered from outside counts as reached and
    accepted without being presented; behind a gate that is false at survey
    start the prefill is declined and the walk decides."""
    free = _doc({"id": "d"}, {"id": "e", "external": True})
    gated = _doc({"id": "d"}, {"id": "e", "external": True, "precondition": [{"predicate": "v == 1"}]})
    gated["codeInit"] = "v = 0"
    answers = {"d": [1, 2], "e": [1, 2]}

    taken = explore(Case(-1, free, answers), prefill={"e": 2})
    declined = explore(Case(-1, gated, answers), prefill={"e": 2})

    assert taken.prefilled == {"e"} and "e" in taken.reached and "e" in taken.accepted_value
    assert taken.runs == 2
    assert declined.prefilled == set() and "e" in declined.skipped and "e" not in declined.reached


def test_a_roster_item_is_walked_once_per_ticked_key():
    """An item of a Roster is presented once per key: with two keys ticked
    and two answers each walk branches twice, and with none ticked the item
    is skipped."""
    doc = _doc({"id": "x", "input": {"control": "Checkbox", "labels": {1: "one", 2: "two"}}}, {"id": "p", "blockId": "r1"})
    doc["blocks"].append(
        {"id": "r1", "kind": "Roster", "title": "R", "iterateOver": "x.outcome", "labels": {1: "one", 2: "two"}}
    )
    loaded = _loaded(doc)

    both = explore(Case(-1, loaded, {"x": [3], "p": [1, 2]}))
    none = explore(Case(-1, loaded, {"x": [0], "p": [1, 2]}))

    assert (both.runs, both.completed) == (4, 4) and "p" in both.reached and not both.skipped
    assert none.runs == 1 and none.skipped == {"p"}


class _Says:
    """A validator stub answering fixed findings, recording whether the deep
    pass was asked for."""

    def __init__(self, *issues):
        self.issues = list(issues)
        self.deep = None

    def to_issues(self, *, deep: bool = False):
        self.deep = deep
        return self.issues

    def get_item_classifications(self):
        return {}


def test_dead_code_on_a_reached_item_and_unsat_beside_a_completed_walk_are_violations():
    """Level 4 and Level 2 are held against the walks: an item the validator
    calls dead code is reached, and a questionnaire it calls unsatisfiable is
    completed."""
    c = Case(-1, _doc({"id": "a"}, {"id": "b"}), {"a": [1, 2], "b": [1]})
    facts = explore(c)

    dead = _Says({"item_id": "b", "type": "accumulated_dead_code", "message": ""})
    unsat = _Says({"item_id": None, "type": "global_unsat", "message": ""})

    assert violations(c, facts, dead) == [
        "b: reached, but the validator says the checks before it leave no way there (dead code)"
    ]
    assert violations(c, facts, unsat) == [
        "a walk completed, but the validator says the questionnaire has no valid completion"
    ]
    assert dead.deep is True


def test_the_deep_pass_is_asked_for_only_on_a_small_questionnaire():
    """Level 4 is quadratic: past DEEP_ITEMS items the oracle does not ask."""
    items = [{"id": f"i{n}"} for n in range(DEEP_ITEMS + 1)]
    c = Case(-1, _doc(*items), {item["id"]: [1] for item in items})
    large = _Says()
    forced = _Says()

    violations(c, explore(c), large)
    violations(c, explore(c), forced, deep=True)

    assert large.deep is False and forced.deep is True


def test_a_walk_sent_back_to_an_answered_place_is_no_completion(monkeypatch):
    """A runtime that presents the same place twice ends the walk as looped:
    nothing completed, so "no valid completion" is not refuted by it."""
    from askalot_qml.core.flow_processor import FlowProcessor

    c = Case(-1, _doc({"id": "a"}, {"id": "b"}), {"a": [1], "b": [1]})
    real = FlowProcessor.get_current_item
    first = {}

    def always_the_first(self, state, backward=False):
        first.setdefault("item", real(self, state, backward=backward))
        return first["item"]

    monkeypatch.setattr(FlowProcessor, "get_current_item", always_the_first)
    facts = explore(c)

    assert facts.looped and not facts.exhaustive
    assert (facts.runs, facts.completed) == (1, 0) and not facts.skipped


def test_precision_counts_exact_verdicts_and_skips_a_truncated_case():
    """One always-asked item and one asked on one answer of two: both exact.
    A walk bound that cuts the case off leaves it out of both numbers."""
    doc = _doc({"id": "a"}, {"id": "b", "precondition": [{"predicate": "a.outcome == 1"}]})

    def lane(seed):
        return Case(seed, doc, {"a": [1, 2], "b": [1]})

    assert precision(lane, [0]) == (2, 2)
    assert precision(lane, [0], max_runs=1) == (0, 0)


def test_precision_does_not_count_a_weaker_or_withheld_verdict():
    doc = _doc({"id": "a"}, {"id": "b"})

    def lane(seed):
        return Case(seed, doc, {"a": [1, 2], "b": [1]})

    class Says:
        def __init__(self, status, issues=()):
            self.status, self.issues = status, list(issues)

        def get_item_classifications(self):
            return {"a": {"precondition": {"status": "ALWAYS"}}, "b": {"precondition": {"status": self.status}}}

        def to_issues(self):
            return self.issues

    assert precision(lane, [0], processor_of=lambda doc: Says("ALWAYS")) == (2, 2)
    assert precision(lane, [0], processor_of=lambda doc: Says("CONDITIONAL")) == (1, 2)
    withheld = Says("ALWAYS", [{"item_id": "b", "type": "inexact_condition"}])
    assert precision(lane, [0], processor_of=lambda doc: withheld) == (1, 2)
    # A finding on a block's condition names the block and covers its items.
    of_the_block = Says("ALWAYS", [{"item_id": "b1", "type": "skipped_condition"}])
    assert precision(lane, [0], processor_of=lambda doc: of_the_block) == (0, 2)


def test_precision_leaves_out_what_the_walks_cannot_decide():
    """A case with a walk that stops at an item refusing every answer says
    nothing about the items after it; an external item may be prefilled."""
    stuck = _doc({"id": "a", "postcondition": [{"predicate": "a.outcome == 9", "hint": "h"}]}, {"id": "b"})
    outside = _doc({"id": "a"}, {"id": "b", "external": True})

    assert precision(lambda seed: Case(seed, stuck, {"a": [1, 2], "b": [1]}), [0]) == (0, 0)
    assert precision(lambda seed: Case(seed, outside, {"a": [1, 2], "b": [1]}), [0]) == (1, 1)

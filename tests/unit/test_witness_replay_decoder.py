"""
The witness replay decodes a solver model into a walk the runtime follows.

Tests ``tests/helpers/witness_replay.py`` on hand-built questionnaires:
- a gate on one answer is realized both ways: the model's answer shows the
  item, the negation's answer skips it
- a None guard is decoded with the item's blank: answered where the gate
  needs it, blank or failing where it must not hold
- an earlier gated item is skipped in the walk exactly when its own gate is
  false in the model, so a gate behind another gate is still realized
- a Comment on the way is answered None, and an item with no Z3 value the
  model calls answered is given some text in its own shape (one per question
  of a text QuestionGroup)
- a Roster on the way is walked once per ticked key, to the item behind it
- a model whose answer an earlier check refuses is "not drivable", not a
  mismatch
- a questionnaire with author code, or with a dependency cycle, is left out,
  and so is a gate resting on a skip no gate states (an inexact gate, a
  Roster member, a capped-Group member) or testing its own item's answer
- a walk that shows the item where the model has the gate false, or skips it
  where the model has it true, is reported as a mismatch
- two items behind one gate are each replayed, and codeInit alone puts a
  questionnaire out of scope

These unit tests run the real validator, solver and runtime on documents of
three or four items, because the decoder's rules (ties between skips and
gates, blanks by named constant) are only right if the runtime agrees.
"""

import pytest

from tests.helpers import witness_replay
from tests.helpers.soundness_fuzz import _loaded
from tests.helpers.witness_replay import MISMATCH, NOT_DRIVABLE, REALIZED, replay_gates, replayable

_RADIO = {"control": "Radio", "labels": {1: "one", 2: "two", 3: "three"}}
_CHECKBOX = {"control": "Checkbox", "labels": {1: "one", 2: "two", 4: "four"}}

_FIRST = {"id": "b1", "kind": "Group", "title": "B"}
_LAST = {"id": "b9", "kind": "Group", "title": "E"}
_ROSTER = {"id": "r1", "kind": "Roster", "title": "R", "iterateOver": "x.outcome", "labels": dict(_CHECKBOX["labels"])}
_CAPPED = {"id": "g1", "kind": "Group", "title": "G", "count": 1}


def _doc(*items: dict, blocks: tuple[dict, ...] = (_FIRST,)) -> dict:
    """The items in the given blocks (``blockId``, the first block when left
    out), in block order."""
    entries = []
    for item in items:
        entry = {"blockId": "b1", "kind": "Question", "title": item["id"], "input": dict(_RADIO), **item}
        if entry["kind"] == "Comment":
            del entry["input"]
        entries.append(entry)
    return _loaded({"title": "witness", "blocks": [dict(block) for block in blocks], "items": entries})


def _by_polarity(doc: dict, item_id: str) -> dict:
    return {replay.want: replay for replay in replay_gates(doc) if replay.item_id == item_id}


@pytest.mark.unit
@pytest.mark.z3
def test_a_gate_on_one_answer_is_realized_both_ways():
    doc = _doc({"id": "a"}, {"id": "b", "precondition": [{"predicate": "a.outcome == 2"}]})

    replays = _by_polarity(doc, "b")

    assert {want: replay.outcome for want, replay in replays.items()} == {True: REALIZED, False: REALIZED}
    assert dict(replays[True].answers)["a"] == 2
    assert dict(replays[False].answers)["a"] != 2


@pytest.mark.unit
@pytest.mark.z3
def test_a_none_guard_is_decoded_with_the_blank():
    doc = _doc({"id": "a"}, {"id": "b", "precondition": [{"predicate": "a.outcome is not None and a.outcome >= 2"}]})

    replays = _by_polarity(doc, "b")

    assert {want: replay.outcome for want, replay in replays.items()} == {True: REALIZED, False: REALIZED}
    assert dict(replays[True].answers)["a"] in (2, 3)
    assert dict(replays[False].answers)["a"] in (None, 1)


@pytest.mark.unit
@pytest.mark.z3
def test_a_gate_behind_another_gate_is_realized():
    """``c`` needs ``b``'s answer, and ``b`` is only asked when ``a`` is 1: the
    model that opens ``c`` must answer ``a`` so that the walk asks ``b``."""
    doc = _doc(
        {"id": "a"},
        {"id": "b", "precondition": [{"predicate": "a.outcome == 1"}]},
        {"id": "c", "precondition": [{"predicate": "b.outcome == 2"}]},
    )

    replays = _by_polarity(doc, "c")

    assert {want: replay.outcome for want, replay in replays.items()} == {True: REALIZED, False: REALIZED}
    assert dict(replays[True].answers) == {"a": 1, "b": 2}


@pytest.mark.unit
@pytest.mark.z3
def test_a_comment_is_answered_none_and_a_text_item_gets_text():
    doc = _doc(
        {"id": "n", "kind": "Comment"},
        {"id": "t", "input": {"control": "Textarea"}},
        {"id": "b", "precondition": [{"predicate": "t.outcome is not None"}]},
    )

    replays = _by_polarity(doc, "b")

    assert {want: replay.outcome for want, replay in replays.items()} == {True: REALIZED, False: REALIZED}
    assert dict(replays[True].answers) == {"n": None, "t": "x"}
    assert dict(replays[False].answers) == {"n": None, "t": None}


@pytest.mark.unit
@pytest.mark.z3
def test_a_text_question_group_is_answered_one_text_per_question():
    """The runtime refuses a bare string for a QuestionGroup as out of its
    domain, which would stop every walk behind one."""
    doc = _doc(
        {"id": "g", "kind": "QuestionGroup", "questions": ["first", "second"], "input": {"control": "Textarea"}},
        {"id": "a"},
        {"id": "b", "precondition": [{"predicate": "a.outcome == 2"}]},
    )

    replays = _by_polarity(doc, "b")

    assert {want: replay.outcome for want, replay in replays.items()} == {True: REALIZED, False: REALIZED}
    assert dict(replays[True].answers) == {"g": ["x", "x"], "a": 2}


@pytest.mark.unit
@pytest.mark.z3
def test_a_roster_on_the_way_is_walked_once_per_ticked_key():
    """``z`` needs two keys ticked, so the Roster before it presents ``p``
    twice: the walk answers both iterations and goes on to ``z``."""
    doc = _doc(
        {"id": "x", "input": dict(_CHECKBOX)},
        {"id": "p", "blockId": "r1"},
        {"id": "z", "blockId": "b9", "precondition": [{"predicate": "x.outcome & 3 == 3"}]},
        blocks=(_FIRST, _ROSTER, _LAST),
    )

    replays = _by_polarity(doc, "z")

    assert {want: replay.outcome for want, replay in replays.items()} == {True: REALIZED, False: REALIZED}
    assert [item for item, _ in replays[True].answers].count("p") >= 2


@pytest.mark.unit
@pytest.mark.z3
def test_a_gate_resting_on_a_skip_no_gate_states_is_left_out():
    """Whether ``y`` is asked is the solver's free choice in each of these (its
    gate is outside the grammar; it is asked per ticked key; the cap may leave
    it out), so a model for ``z`` need not be a walk. ``k`` reads none of
    them and is still replayed."""
    reads_y = {"id": "z", "blockId": "b9", "precondition": [{"predicate": "y.outcome == 2"}]}
    reads_a = {"id": "k", "blockId": "b9", "precondition": [{"predicate": "a.outcome == 2"}]}
    behind_an_inexact_gate = _doc(
        {"id": "a"},
        {"id": "y", "precondition": [{"predicate": "sum([a.outcome]) == 3"}]},
        reads_y,
        reads_a,
        blocks=(_FIRST, _LAST),
    )
    a_roster_member = _doc(
        {"id": "x", "input": dict(_CHECKBOX)},
        {"id": "a"},
        {"id": "y", "blockId": "r1", "precondition": [{"predicate": "a.outcome == 1"}]},
        reads_a,
        blocks=(_FIRST, _ROSTER, _LAST),
    )
    behind_a_capped_member = _doc(
        {"id": "a"},
        {"id": "c", "blockId": "g1"},
        {"id": "y", "blockId": "g1"},
        reads_y,
        reads_a,
        blocks=(_FIRST, _CAPPED, _LAST),
    )

    for doc in (behind_an_inexact_gate, a_roster_member, behind_a_capped_member):
        replays = (replay_gates(doc))

        assert {replay.item_id for replay in replays} == {"k"}
        assert {replay.outcome for replay in replays} == {REALIZED}


@pytest.mark.unit
@pytest.mark.z3
def test_a_gate_testing_its_own_items_answer_is_left_out():
    """``b`` is not answered yet when its own gate runs, whatever the world
    says of it afterwards: the world state is no reading of that test."""
    for own_test in ("b.outcome is None", "b.outcome is not None and a.outcome == 1"):
        doc = _doc(
            {"id": "a"},
            {"id": "b", "precondition": [{"predicate": own_test}]},
            {"id": "k", "precondition": [{"predicate": "a.outcome == 2"}]},
        )

        replays = (replay_gates(doc))

        assert {replay.item_id for replay in replays} == {"k"}
        assert {replay.outcome for replay in replays} == {REALIZED}


@pytest.mark.unit
@pytest.mark.z3
def test_an_answer_an_earlier_check_refuses_is_not_drivable():
    """The witness formula leaves postconditions out, so the model may give
    an answer the runtime refuses before the item: that claims nothing."""
    doc = _doc(
        {"id": "a", "postcondition": [{"predicate": "a.outcome == 1", "hint": "h"}]},
        {"id": "b", "precondition": [{"predicate": "a.outcome == 2"}]},
    )

    replays = _by_polarity(doc, "b")

    assert replays[True].outcome == NOT_DRIVABLE and "a refused" in replays[True].detail
    assert MISMATCH not in {replay.outcome for replay in replays.values()}


@pytest.mark.unit
@pytest.mark.z3
def test_code_and_cycles_are_left_out():
    with_code = _doc({"id": "a", "codeBlock": "v = 1"}, {"id": "b", "precondition": [{"predicate": "a.outcome == 2"}]})
    cycle = _doc(
        {"id": "a", "precondition": [{"predicate": "b.outcome == 1"}]},
        {"id": "b", "precondition": [{"predicate": "a.outcome == 1"}]},
    )

    assert not replayable(with_code) and (replay_gates(with_code)) == []
    assert replayable(cycle) and (replay_gates(cycle)) == []


@pytest.mark.unit
@pytest.mark.z3
def test_a_walk_that_disagrees_with_the_model_is_a_mismatch(monkeypatch):
    """With the decoded answers replaced by a blank for every item, the walk
    skips ``b`` where the model had its gate true."""
    doc = _doc({"id": "a"}, {"id": "b", "precondition": [{"predicate": "a.outcome == 2"}]})
    monkeypatch.setattr(witness_replay, "_answers", lambda builder, model: dict.fromkeys(builder.item_order))

    replays = _by_polarity(doc, "b")

    assert replays[True].outcome == MISMATCH
    assert replays[False].outcome == REALIZED


@pytest.mark.unit
@pytest.mark.z3
def test_a_walk_that_shows_an_item_the_model_skips_is_a_mismatch(monkeypatch):
    """With every decoded answer replaced by the code that opens the gate,
    the walk shows ``b`` where the model had its gate false."""
    doc = _doc({"id": "a"}, {"id": "b", "precondition": [{"predicate": "a.outcome == 2"}]})
    monkeypatch.setattr(witness_replay, "_answers", lambda builder, model: dict.fromkeys(builder.item_order, 2))

    replays = _by_polarity(doc, "b")

    assert replays[False].outcome == MISMATCH
    assert replays[True].outcome == REALIZED


@pytest.mark.unit
@pytest.mark.z3
def test_two_items_behind_one_gate_are_each_replayed():
    gate = [{"predicate": "a.outcome == 2"}]
    doc = _doc({"id": "a"}, {"id": "b", "precondition": gate}, {"id": "c", "precondition": gate})

    replays = replay_gates(doc)

    assert sorted((replay.item_id, replay.want, replay.outcome) for replay in replays) == [
        ("b", False, REALIZED),
        ("b", True, REALIZED),
        ("c", False, REALIZED),
        ("c", True, REALIZED),
    ]


@pytest.mark.unit
@pytest.mark.z3
def test_code_init_alone_puts_a_questionnaire_out_of_scope():
    doc = _doc({"id": "a"}, {"id": "b", "precondition": [{"predicate": "a.outcome == 2"}]})
    doc["codeInit"] = "v = 1"

    assert not replayable(doc) and replay_gates(doc) == []

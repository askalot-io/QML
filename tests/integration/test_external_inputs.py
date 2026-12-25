"""
Integration tests for external-input prefill (QML External Inputs plan, U2).

Tests `FlowProcessor.apply_external_inputs`, which holds the values a campaign
supplies for `external: true` items, and the walk, which gives each one as the
answer when it reaches its item:

- Happy: an in-domain value answers the item through `process_item` (codeBlock,
  history, provenance marker, a zero-duration timing event tagged
  `external_prefill`), and the item is not shown.
- At its turn (#2789): a gate on an earlier answer decides with that answer, both
  ways; an item the path skips takes no value and records no warning.
- Refused at init, with a warning naming the gate and never the value: an item
  that is not external, one in a repeated block, a value outside the domain (a
  single number for a Range included, #1474).
- Refused at its turn: a value the item's check refuses; the item is asked.
- Back steps over an item that was never shown, also from the end; the walk
  forward answers it again when it is still on the path.
- An answer that replaces the supplied value drops the marker and the held value;
  one re-submitting it keeps the marker (R12).
- Held values survive a JSON roundtrip and leave the state when the walk ends.
- Re-entrancy: a second apply pass holds nothing.

These integration tests build a FlowProcessor over inline QML (no service
layer, no repository) and assert on the resulting QMLState, because every survey
runtime shares this logic.
"""

import inspect
import json
import sys
from typing import Any

import pytest
from askalot_qml.core.flow_processor import FlowProcessor
from askalot_qml.core.qml_loader import QMLLoader
from askalot_qml.models.qml_state import (
    SOURCE_EXTERNAL_PREFILL,
    SOURCE_RESPONDENT,
    SOURCE_SYNTHETIC,
    QMLState,
)


def _state(qml: str) -> QMLState:
    """Load inline QML into a QMLState (schema off — inline docs omit qmlVersion)."""
    return QMLState(QMLLoader(schema_path=None).load_from_string(qml))


# A questionnaire with one external item (q_rotate_out, domain {0,1}, a codeBlock
# that derives `rotate_flag`) followed by a normal question. The external item is
# NOT gated, so it is presented first when no injection is applied.
_QML_BASIC = """
questionnaire:
  title: External basic
  codeInit: |
    rotate_flag = -1
  blocks:
    - id: main
      kind: Group
      items:
        - id: q_rotate_out
          kind: Question
          title: Rotate out?
          external: true
          input:
            control: Radio
            labels:
              0: "No"
              1: "Yes"
          codeBlock: |
            rotate_flag = q_rotate_out.outcome
        - id: q_followup
          kind: Question
          title: Follow-up
          input:
            control: Radio
            labels:
              1: A
              2: B
"""


# One external Range item (0–10): its answer is a pair [low, high] (#1474).
_QML_RANGE_EXTERNAL = """
questionnaire:
  title: External range
  blocks:
    - id: main
      kind: Group
      items:
        - id: q_budget
          kind: Question
          title: Budget band
          external: true
          input:
            control: Range
            min: 0
            max: 10
        - id: q_followup
          kind: Question
          title: Follow-up
          input:
            control: Radio
            labels:
              1: A
              2: B
"""


def _first_item_id(state: QMLState) -> str | None:
    processor = FlowProcessor.from_cached_state(state)
    item = processor.get_current_item(state)
    return item.get("id") if item else None


# A question, an external item its answer gates (the skip form stored
# questionnaires use), and a last question.
_QML_GATED = """
questionnaire:
  title: Gated external
  blocks:
    - id: main
      kind: Group
      items:
        - id: q_gate
          kind: Question
          title: Gate
          input:
            control: Radio
            labels:
              1: "Yes"
              2: "No"
        - id: q_ext
          kind: Question
          title: External gated on q_gate
          external: true
          precondition:
            - predicate: "%s"
          input:
            control: Radio
            labels:
              0: "No"
              1: "Yes"
        - id: q_last
          kind: Question
          title: Last
          input:
            control: Radio
            labels:
              1: A
              2: B
"""


def _supplied(qml: str, values: dict[str, Any]) -> QMLState:
    """A walk's state with ``values`` taken at init, before its first step."""
    state = _state(qml)
    FlowProcessor(state).apply_external_inputs(state, values)
    return state


def _answer(state: QMLState, item_id: str, value: Any) -> None:
    result = FlowProcessor.from_cached_state(state).process_item(
        state, item_id, value, source=SOURCE_RESPONDENT
    )
    assert result["success"], result


def _back(state: QMLState) -> str | None:
    item = FlowProcessor.from_cached_state(state).get_current_item(state, backward=True)
    return item["id"] if item else None


def _decline_warning(state: QMLState, item_id: str, gate: str) -> dict[str, Any]:
    """The single decline warning this gate recorded for the item.

    Asserts uniqueness: a declined prefill is one event, and each gate is
    mutually exclusive with the others within one apply pass.
    """
    matches = [
        w
        for w in state.get_warnings()
        if w["item_id"] == item_id and w["type"] == f"external_prefill_{gate}"
    ]
    assert len(matches) == 1, f"expected one {gate} decline for {item_id}, got {matches!r}"
    return matches[0]


@pytest.mark.integration
@pytest.mark.flow
class TestApplyExternalInputs:
    def test_in_domain_value_auto_answers_and_runs_codeblock(self):
        """AE1 / R9: an in-domain injection auto-answers the item, its codeBlock
        runs (deriving rotate_flag), and it is not presented."""
        state = _state(_QML_BASIC)
        processor = FlowProcessor(state)
        summary = processor.apply_external_inputs(state, {"q_rotate_out": 1})

        assert summary == {"held": 1, "declined": 0, "item_ids": ["q_rotate_out"]}
        assert state.get_item("q_rotate_out").get("outcome") is None
        # Not presented: the walk answers it and goes on to the follow-up.
        assert _first_item_id(state) == "q_followup"

        item = state.get_item("q_rotate_out")
        assert item["outcome"] == 1
        assert item["visited"] is True
        # codeBlock ran: the prefilled item joined history and its derived
        # variable is in the state later items are reached with.
        assert state.get_history() == ["q_rotate_out", "q_followup"]
        assert state.tail_state()["vars"]["rotate_flag"] == 1

    def test_missing_value_is_asked_in_flow(self):
        """AE2 / R10: an external item with no injection entry is presented."""
        state = _state(_QML_BASIC)
        processor = FlowProcessor(state)
        summary = processor.apply_external_inputs(state, {})

        assert summary["held"] == 0
        item = state.get_item("q_rotate_out")
        assert item.get("outcome") is None
        assert item.get("visited") is False
        assert _first_item_id(state) == "q_rotate_out"

    def test_out_of_domain_value_rejected_and_asked(self):
        """AE3 / R11: a value outside the declared domain ({0,1}) is not applied;
        the item is asked in the flow — never silently accepted.

        R17: this is the decline that matters most — a value the platform held
        about this respondent that the instrument's own domain refuses. It is
        recorded rather than dropped into a counter.
        """
        state = _state(_QML_BASIC)
        processor = FlowProcessor(state)
        summary = processor.apply_external_inputs(state, {"q_rotate_out": 7})

        assert summary["held"] == 0
        assert summary["declined"] == 1
        item = state.get_item("q_rotate_out")
        assert item.get("outcome") is None
        assert item.get("visited") is False
        assert not state.is_externally_supplied("q_rotate_out")
        assert _first_item_id(state) == "q_rotate_out"

        warning = _decline_warning(state, "q_rotate_out", "domain")
        assert warning["severity"] == "degraded"
        assert "declared domain" in warning["message"]
        # The rejected value is respondent data and never appears in the record.
        assert "7" not in warning["message"]

    def test_range_scalar_is_declined_as_out_of_domain(self):
        """#1474: a Range answer is a pair; a single in-bounds number is not one
        and is declined at the domain gate, while the pair is applied."""
        state = _state(_QML_RANGE_EXTERNAL)
        summary = FlowProcessor(state).apply_external_inputs(state, {"q_budget": 5})

        assert summary["held"] == 0
        assert state.get_item("q_budget").get("outcome") is None
        assert _decline_warning(state, "q_budget", "domain")["severity"] == "degraded"

        state = _state(_QML_RANGE_EXTERNAL)
        summary = FlowProcessor(state).apply_external_inputs(state, {"q_budget": [2, 8]})

        assert summary["held"] == 1
        assert _first_item_id(state) == "q_followup"
        assert state.get_item("q_budget")["outcome"] == [2, 8]

    def test_provenance_marker_recorded(self):
        """R12 (write): an auto-answered item carries the externally-supplied marker."""
        state = _state(_QML_BASIC)
        processor = FlowProcessor(state)
        processor.apply_external_inputs(state, {"q_rotate_out": 0})
        _first_item_id(state)

        assert state.is_externally_supplied("q_rotate_out")
        assert state.get_external_provenance("q_rotate_out") == {"source": "q_rotate_out"}
        # A normal, un-injected item is unmarked.
        assert not state.is_externally_supplied("q_followup")

    def test_an_answer_from_another_source_drops_the_marker(self):
        """R12: the marker describes the value the item holds NOW. When the
        respondent answers an item that was prefilled — it came back onto the
        path after a backward edit — the marker goes with the replaced value,
        or the row would label the respondent's own answer as prefilled."""
        state = _state(_QML_BASIC)
        processor = FlowProcessor(state)
        processor.apply_external_inputs(state, {"q_rotate_out": 0})
        _first_item_id(state)
        assert state.is_externally_supplied("q_rotate_out")

        processor.process_item(state, "q_rotate_out", 1, source=SOURCE_RESPONDENT)

        assert not state.is_externally_supplied("q_rotate_out")
        # The respondent's answer stands: the held value is not given again.
        assert state.held_external_value("q_rotate_out") is None

    @pytest.mark.parametrize("skip_postcondition", [True, False])
    def test_resubmitting_the_prefilled_value_keeps_the_marker(self, skip_postcondition):
        """R12: a prefilled item sits in history, so a respondent paging back
        through it re-submits the value it holds — the Back button's
        convenience save, or Next on the unchanged item. The value is still
        the prefilled one, so the marker stays."""
        state = _state(_QML_BASIC)
        processor = FlowProcessor(state)
        processor.apply_external_inputs(state, {"q_rotate_out": 0})
        _first_item_id(state)

        processor.process_item(
            state,
            "q_rotate_out",
            0,
            source=SOURCE_RESPONDENT,
            skip_postcondition=skip_postcondition,
        )

        assert state.is_externally_supplied("q_rotate_out")

    def test_prefill_records_a_committed_zero_duration_event(self):
        """R9: a prefilled answer is timed like any other, tagged
        `external_prefill`, and elapses no time — nobody read the question. The
        zero is the honest record, and the tag is what keeps a survey full of
        prefills from dragging a respondent-duration median to the floor."""
        state = _state(_QML_BASIC)
        processor = FlowProcessor(state)
        processor.apply_external_inputs(state, {"q_rotate_out": 1})
        _first_item_id(state)

        events = state.get_timing_events_for_item("q_rotate_out")
        assert len(events) == 1
        event = events[0]
        assert event["src"] == SOURCE_EXTERNAL_PREFILL
        assert event["c"] is True
        # Opened and closed inside the one call, so the span is the call itself.
        assert event["s"] - event["p"] < 1000
        # A declined value produces no event at all — nothing was answered.
        assert state.get_timing_events_for_item("q_followup") == []

    def test_auto_answered_item_in_history(self):
        """AE1: an auto-answered external item appears in state['history'] so the
        history-walking Bronze extractor (U3) emits it."""
        state = _state(_QML_BASIC)
        processor = FlowProcessor(state)
        processor.apply_external_inputs(state, {"q_rotate_out": 1})
        _first_item_id(state)

        assert "q_rotate_out" in state.get_history()
        # iter_key lockstep: non-roster entry carries None.
        idx = state.get_history().index("q_rotate_out")
        assert state.get("history_iter_key")[idx] is None

    @pytest.mark.parametrize(
        ("gate", "answer", "supplied"),
        [
            ("not (q_gate.outcome == 2)", 2, False),
            ("not (q_gate.outcome == 2)", 1, True),
            ("q_gate.outcome == 1", 1, True),
            ("q_gate.outcome >= 1", 1, True),
            ("q_gate.outcome == 1", 2, False),
        ],
    )
    def test_a_gate_on_an_earlier_answer_decides_with_that_answer(self, gate, answer, supplied):
        """#2789: the value is given when the walk reaches the item, so a path
        that skips the item takes none and one that reaches it is not asked."""
        state = _supplied(_QML_GATED % gate, {"q_ext": 1})
        assert _first_item_id(state) == "q_gate"
        assert state.get_history() == ["q_gate"]

        _answer(state, "q_gate", answer)

        assert _first_item_id(state) == "q_last"
        assert state.get_item("q_ext").get("outcome") == (1 if supplied else None)
        assert state.is_externally_supplied("q_ext") is supplied
        assert state.get_history() == ["q_gate", *(["q_ext"] if supplied else []), "q_last"]
        assert state.get_warnings() == []

    def test_back_steps_over_an_item_that_was_never_shown(self):
        """Back from the item after a supplied one lands on the last item shown,
        and changing that answer takes the supplied item off the path."""
        state = _supplied(_QML_GATED % "q_gate.outcome == 1", {"q_ext": 1})
        _first_item_id(state)
        _answer(state, "q_gate", 1)
        assert _first_item_id(state) == "q_last"

        assert _back(state) == "q_gate"
        assert state.get_history() == ["q_gate"]
        assert state.get_item("q_ext")["visited"] is False

        _answer(state, "q_gate", 2)
        assert _first_item_id(state) == "q_last"
        assert state.get_history() == ["q_gate", "q_last"]

        # Back on the path, it is answered from outside again.
        assert _back(state) == "q_gate"
        _answer(state, "q_gate", 1)
        assert _first_item_id(state) == "q_last"
        assert state.get_history() == ["q_gate", "q_ext", "q_last"]
        assert state.is_externally_supplied("q_ext")

    def test_back_at_the_first_shown_item_goes_nowhere(self):
        """With only supplied items before it, the first item shown has no way
        back, and the refused step changes nothing."""
        state = _supplied(_QML_BASIC, {"q_rotate_out": 1})
        assert _first_item_id(state) == "q_followup"

        assert _back(state) is None
        assert state.get_history() == ["q_rotate_out", "q_followup"]

    def test_the_end_of_a_walk_whose_last_item_was_supplied(self):
        """The recap and the way back from the end screen are the last item
        shown; the supplied item after it was on no screen."""
        qml = (_QML_GATED % "q_gate.outcome == 1").split("        - id: q_last")[0]
        state = _supplied(qml, {"q_ext": 1})
        _first_item_id(state)
        _answer(state, "q_gate", 1)

        recap = FlowProcessor.from_cached_state(state).get_current_item(state)
        assert (recap["id"], recap["isLast"]) == ("q_gate", True)
        assert state.get_history() == ["q_gate", "q_ext"]
        assert _back(state) is None

        item = FlowProcessor.from_cached_state(state).reenter_top_of_history(state)
        assert item["id"] == "q_gate"
        assert state.get_history() == ["q_gate"]
        assert state.get_item("q_ext")["visited"] is False

    def test_a_supplied_item_the_respondent_jumped_to_stays_on_screen(self):
        """A jump by id re-opens the item on its own history entry; reading the
        step again (a page refresh) must not answer it from outside once more."""
        state = _supplied(_QML_BASIC, {"q_rotate_out": 1})
        assert _first_item_id(state) == "q_followup"

        FlowProcessor.from_cached_state(state).rewind_to_first_entry(state, "q_rotate_out")
        state.get_item("q_rotate_out")["visited"] = False

        assert _first_item_id(state) == "q_rotate_out"
        assert state.get_item("q_rotate_out")["outcome"] == 1

    def test_back_from_a_supplied_item_the_respondent_jumped_to(self):
        """On screen after a jump, the item is the one Back leaves, so Back
        lands on the item right before it."""
        state = _supplied(_QML_GATED % "q_gate.outcome == 1", {"q_ext": 1})
        _first_item_id(state)
        _answer(state, "q_gate", 1)
        assert _first_item_id(state) == "q_last"
        FlowProcessor.from_cached_state(state).rewind_to_first_entry(state, "q_ext")
        state.get_item("q_ext")["visited"] = False

        assert _back(state) == "q_gate"

    def test_a_value_refused_after_an_edit_leaves_nothing_behind(self):
        """The check accepted the value on the first path and refuses it on the
        edited one: the item is asked blank, unmarked, and timed as shown, not
        as supplied."""
        qml = (_QML_GATED % "q_gate.outcome >= 1").replace(
            "        - id: q_last",
            """          postcondition:
            - predicate: "q_ext.outcome == 2 - q_gate.outcome"
              hint: Mismatch
        - id: q_last""",
        )
        state = _supplied(qml, {"q_ext": 1})
        _first_item_id(state)
        _answer(state, "q_gate", 1)
        assert _first_item_id(state) == "q_last"
        assert _back(state) == "q_gate"
        _answer(state, "q_gate", 2)

        assert _first_item_id(state) == "q_ext"
        assert state.get_item("q_ext")["outcome"] is None
        assert not state.is_externally_supplied("q_ext")
        assert not state.has_open_timing_event("q_ext", None)
        assert _back(state) == "q_gate"
        _answer(state, "q_gate", 2)
        assert _first_item_id(state) == "q_ext"
        _answer(state, "q_ext", 0)
        assert state.get_timing_events_for_item("q_ext")[-1]["src"] == SOURCE_RESPONDENT

    def test_a_walk_of_supplied_items_only_steps_back_onto_the_last(self):
        """Nothing was shown, so the end screen's way back is the item the
        recap shows; and a long run of them takes no stack."""
        items = "".join(
            f"""
        - id: q{n}
          kind: Question
          title: Q{n}
          external: true
          input: {{control: Radio, labels: {{1: A, 2: B}}}}"""
            for n in range(60)
        )
        qml = f"""
questionnaire:
  title: Supplied only
  blocks:
    - id: main
      kind: Group
      items:{items}
"""
        state = _supplied(qml, {f"q{n}": 1 for n in range(60)})
        limit = sys.getrecursionlimit()
        depth = len(inspect.stack())
        sys.setrecursionlimit(depth + 60)
        try:
            assert _first_item_id(state) == "q59"
        finally:
            sys.setrecursionlimit(limit)
        item = FlowProcessor.from_cached_state(state).reenter_top_of_history(state)
        assert item["id"] == "q59"

    def test_a_fill_keeps_a_supplied_answers_event(self):
        """Generated timing replaces generated events only; a supplied answer's
        zero-length event stays, and a person's still refuses the fill."""
        state = _supplied(_QML_BASIC, {"q_rotate_out": 1})
        _first_item_id(state)
        FlowProcessor.from_cached_state(state).process_item(
            state, "q_followup", 1, source=SOURCE_SYNTHETIC
        )
        state.install_synthetic_timing([("q_followup", None)], [4000])
        assert [(e["i"], e["src"]) for e in state.get_timing_events()] == [
            ("q_rotate_out", SOURCE_EXTERNAL_PREFILL),
            ("q_followup", SOURCE_SYNTHETIC),
        ]
        _answer(state, "q_followup", 2)
        with pytest.raises(ValueError, match="measured events"):
            state.install_synthetic_timing([("q_followup", None)], [4000])

    def test_held_values_survive_storage_and_leave_with_a_reset(self):
        """The runtimes store the state between steps, so a held value must come
        back from JSON; a reset drops it, and init takes the values anew."""
        state = _supplied(_QML_GATED % "q_gate.outcome == 1", {"q_ext": 1})
        state = QMLState(json.loads(json.dumps(state)))
        _first_item_id(state)
        _answer(state, "q_gate", 1)
        assert _first_item_id(state) == "q_last"
        assert state.is_externally_supplied("q_ext")

        # The respondent replaces the supplied answer, which a reset forgets too.
        FlowProcessor.from_cached_state(state).rewind_to_first_entry(state, "q_ext")
        _answer(state, "q_ext", 0)

        state.reset()

        assert "external_values" not in state
        assert not state.external_inputs_applied()
        taken = FlowProcessor(state).apply_external_inputs(state, {"q_ext": 1})
        assert taken["item_ids"] == ["q_ext"]

    def test_postcondition_fail_leaves_unresolved(self):
        """An in-domain value that fails the item's postcondition leaves the item
        unresolved, with no provenance, and asked in the flow."""
        qml = """
questionnaire:
  title: Postcondition external
  blocks:
    - id: main
      kind: Group
      items:
        - id: q_ext
          kind: Question
          title: External with postcondition
          external: true
          postcondition:
            - predicate: "q_ext.outcome == 1"
              hint: Must be 1
          input:
            control: Radio
            labels:
              0: "No"
              1: "Yes"
"""
        state = _state(qml)
        processor = FlowProcessor(state)
        # 0 is in-domain but fails the postcondition (must be 1).
        processor.apply_external_inputs(state, {"q_ext": 0})

        assert _first_item_id(state) == "q_ext"
        assert state.get_item("q_ext").get("outcome") is None
        assert state.held_external_value("q_ext") is None
        assert not state.is_externally_supplied("q_ext")
        # Refused once: a second read of the step records no second warning.
        assert _first_item_id(state) == "q_ext"

        warning = _decline_warning(state, "q_ext", "postcondition")
        assert warning["severity"] == "degraded"
        # The gate's own hint identifies which rule refused the value.
        assert "Must be 1" in warning["message"]

    def test_a_declined_prefill_records_the_hint_as_written(self, caplog):
        """A refusal message that reads the answer is recorded as written: the
        warning and the log line name the rule, never the supplied value."""
        qml = """
qmlVersion: "2.10"
questionnaire:
  title: Named external
  blocks:
    - id: main
      kind: Group
      items:
        - id: q_ext
          kind: Question
          title: Employer
          external: true
          postcondition:
            - predicate: "q_ext.outcome != 'Quixotica Ltd'"
              hint: "{{q_ext.outcome or \\"That employer\\"}} is not on the list."
          input:
            control: Textarea
"""
        state = _state(qml)
        with caplog.at_level("DEBUG"):
            FlowProcessor(state).apply_external_inputs(state, {"q_ext": "Quixotica Ltd"})
            _first_item_id(state)

        warning = _decline_warning(state, "q_ext", "postcondition")
        assert '{{q_ext.outcome or "That employer"}} is not on the list.' in warning["message"]
        assert "Quixotica" not in str(state.get_warnings())
        assert "Quixotica" not in caplog.text

    def test_reentrancy_does_not_reinject(self):
        """A second apply pass honors the external_inputs_applied sentinel — no
        re-injection, no re-run of external codeBlocks."""
        state = _state(_QML_BASIC)
        processor = FlowProcessor(state)
        first = processor.apply_external_inputs(state, {"q_rotate_out": 1})
        assert first["held"] == 1
        assert state.external_inputs_applied()

        # Second pass (fresh processor, e.g. a re-entrant init) is a no-op.
        processor2 = FlowProcessor.from_cached_state(state)
        second = processor2.apply_external_inputs(state, {"q_rotate_out": 0})
        assert second["held"] == 0
        _first_item_id(state)
        # Outcome unchanged from the first pass (not overwritten with 0).
        assert state.get_item("q_rotate_out")["outcome"] == 1
        # History not duplicated.
        assert state.get_history().count("q_rotate_out") == 1

    def test_non_external_item_ignored(self):
        """Guard: a value for a non-`external` item is ignored (only external
        items are injectable) — and the mismatch between what the campaign
        mapped and what the instrument declares is recorded."""
        state = _state(_QML_BASIC)
        processor = FlowProcessor(state)
        summary = processor.apply_external_inputs(state, {"q_followup": 2})

        assert summary["held"] == 0
        item = state.get_item("q_followup")
        assert item.get("outcome") is None
        assert item.get("visited") is False

        warning = _decline_warning(state, "q_followup", "not_external")
        assert warning["severity"] == "degraded"
        assert "external: true" in warning["message"]

    def test_repeated_item_prefill_declines_and_names_the_block_gate(self):
        """A Roster inner item has no well-defined single prefill value, so it is
        asked in the flow — and the declined value is recorded against the gate
        that turned it away, not lost in the skipped counter."""
        qml = """
questionnaire:
  title: Roster external
  codeInit: |
    mask = 1
  blocks:
    - id: per_subject
      kind: Roster
      iterateOver: mask
      labels:
        1: "First"
      items:
        - id: q_ext
          kind: Question
          title: External inside a Roster
          external: true
          input:
            control: Radio
            labels:
              0: "No"
              1: "Yes"
"""
        state = _state(qml)
        processor = FlowProcessor(state)
        summary = processor.apply_external_inputs(state, {"q_ext": 1})

        assert summary["held"] == 0
        assert summary["declined"] == 1
        assert state.get_item("q_ext").get("outcome") is None

        warning = _decline_warning(state, "q_ext", "block_kind")
        assert warning["severity"] == "degraded"
        assert warning["block_id"] == "per_subject"

    def test_dependent_externals_resolve_in_order(self):
        """An external item whose codeBlock feeds a later external item resolves
        in dependency order — process_item propagates the variable forward."""
        qml = """
questionnaire:
  title: Dependent externals
  codeInit: |
    base = 0
  blocks:
    - id: main
      kind: Group
      items:
        - id: q_a
          kind: Question
          title: External A
          external: true
          input:
            control: Radio
            labels:
              0: "Zero"
              1: "One"
          codeBlock: |
            base = q_a.outcome + 10
        - id: q_b
          kind: Question
          title: External B gated on A's derived variable
          external: true
          precondition:
            - predicate: "base == 11"
          input:
            control: Radio
            labels:
              0: "No"
              1: "Yes"
"""
        state = _state(qml)
        processor = FlowProcessor(state)
        # A=1 → base becomes 11 → B's precondition (base == 11) holds → B applies.
        summary = processor.apply_external_inputs(state, {"q_a": 1, "q_b": 1})

        assert summary["held"] == 2
        # Nothing was asked, so the recap is the last item answered.
        assert _first_item_id(state) == "q_b"
        assert state.get_item("q_a")["outcome"] == 1
        assert state.get_item("q_b")["outcome"] == 1
        assert state.is_externally_supplied("q_b")

    def test_no_external_items_is_noop_but_marks_sentinel(self):
        """With no external item nothing is held, and the sentinel is still set."""
        qml = """
questionnaire:
  title: No externals
  blocks:
    - id: main
      kind: Group
      items:
        - id: q1
          kind: Question
          title: Q1
          input:
            control: Radio
            labels:
              1: A
              2: B
"""
        state = _state(qml)
        processor = FlowProcessor(state)
        summary = processor.apply_external_inputs(state, {"q1": 1})

        assert summary == {"held": 0, "declined": 1, "item_ids": []}
        assert "external_values" not in state
        assert state.get_item("q1").get("outcome") is None
        assert state.external_inputs_applied()

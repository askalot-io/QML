"""
Integration tests for the Flask-free flow service that SirWay's blueprint and the respondent lane share.

Tests the step functions in ``askalot_qml.api.flow_service`` called directly:
- Presenting an item opens its timing event and evaluating the answer closes
  it with a positive duration, tagged with the caller's source and channel
- Stepping back and then answering an earlier item rewinds the walk (B256):
  later entries leave history and are un-visited, their answers kept
- An answer is taken only for the item the walk presents now (the forward
  read's after Back included) or one on its history; a stale tab's item from
  before Back, or an item answered ahead of the walk (inside a Roster's next
  iteration too), is refused and leaves history and the codeBlock state
  untouched, and its convenience save is ignored (#2842)
- Finishing an unfinished walk closes the open event uncommitted and emits
  ``finished_early``; a finish at the end and an early one close the walk the
  same way and differ only in outcome and audit action (#1294)
- Resuming closes a stale open event, opens a fresh one on the current item,
  and emits ``resumed``
- Reading the current state opens no timing event, while presenting does
- Reading the next question answers the Comments before it under the
  caller's source and channel and opens no timing event for the question, so a
  program's read leaves nothing a later presenter would take over; its event
  opens and closes at its answer; a walk with nothing left to ask comes back
  uncompleted for its driver to finish (#1706)
- A store made for a walk its driver already read writes to the table the
  walk's own type names
- The compute phase takes no repository or store and runs on its own; the
  persist phase is the only writer
- The service runs with no Flask application context and imports no Flask
- The web blueprint's timing events carry channel ``web``; events written
  before channels existed stay readable
- Choosing a language re-materializes the walk from the campaign's pin with
  the translation's text (titles, labels, the postcondition hint a rejection
  returns) and records the row it copied; choosing again before an answer
  replaces the text; a language the pin no longer offers, a translation
  deleted or emptied after the offer was read, or a walk that holds a
  committed answer, changes nothing; a campaign rebound to another
  questionnaire offers the walk only its source language
- Every pick mints its own id, so two picks of one language differ; an answer
  shown under an earlier pick (another tab picked since) is refused before
  anything is written or frozen, and an answer naming the current pick, or a
  walk no pick re-materialized with no token, is taken (#2127)
- A walk shows a declared scale's authored labels in declared (descending)
  order with the out-of-scale answer last, whatever the source language;
  picking another language before the first answer re-materializes the options
  with that translation's labels, order and flags kept, and an out-of-scale
  answer is taken
- Displayed text (#2858): every presented item carries its ``{{…}}`` filled
  in on a copy, the stored item left as written. A Radio read shows its label
  (code 0 too) in the walk's language, a computation its code, a Checkbox its
  ticked labels in code order or the fallback when nothing is ticked; a
  variable reads the state the item runs on, forward and after Back; an
  orphaned answer, an unanswered Range end or group cell read as empty and
  show the fallback with no warning; a typed value is escaped in a title and
  raw in a caption, and a typed ``{{…}}`` is shown as text, in the stepper
  too; an expression that raises shows its fallback, or nothing, and records
  one ``display_text`` warning naming the field and the exception's class,
  never the value
- A refused answer's message, item- or block-level, is filled in from the
  context holding the refused answer ("Anna would have started before age
  15"), a typed value escaped, while the step's written copy and the stored
  hint keep the text as written and no warning or log line names the answer

These integration tests drive the real engine (QML parse, Z3 initialization,
FlowProcessor) over an in-memory repository and a deterministic clock, because
the properties are about what the steps write and when — a mocked processor
could not show a timing event opening at the right seam.
"""

import ast
import inspect
import itertools
from pathlib import Path
from types import SimpleNamespace

import flask
import pytest
from askalot_common.repository.entities import DTO_PreviewRun
from askalot_common.repository.mixins.survey import (
    LANGUAGE_PICK_KEY,
    SurveyLanguageLockedError,
    language_pick_token,
)
from askalot_qml.api import create_flow_blueprint, flow_service
from askalot_qml.api.flow_service import FlowOutcome, FlowStore, LanguageChoiceOutcome
from askalot_qml.models import qml_state as qml_state_module
from askalot_qml.models.qml_state import (
    CHANNEL_AI,
    CHANNEL_WEB,
    SOURCE_INTERVIEWER,
    SOURCE_RESPONDENT,
    SOURCE_SYNTHETIC,
    QMLState,
)

_QML = """
qmlVersion: "2.0"
questionnaire:
  title: Flow service walk
  blocks:
    - id: main
      kind: Group
      items:
        - id: q_first
          kind: Question
          title: First
          input:
            control: Radio
            labels:
              1: A
              2: B
        - id: q_second
          kind: Question
          title: Second
          input:
            control: Radio
            labels:
              1: A
              2: B
        - id: q_third
          kind: Question
          title: Third
          input:
            control: Radio
            labels:
              1: A
              2: B
"""


class _FakeSurvey:
    def __init__(self, mode: str = "direct"):
        self.id = "s-1"
        self.questionnaire_id = "q-1"
        self.campaign_id = "c-1"
        self.respondent_id = "r-1"
        self.qml_state = None
        self.status = "in_progress"
        self.current_item_id = None
        self.current_block_id = None
        self.mode = mode


class _FakeQuestionnaire:
    id = "q-1"
    document_id = "doc-1"
    language = "en"


class _FakeVersion:
    id = "v-1"
    document_id = "doc-1"
    content = _QML


class _FakeRepo:
    """The repository surface the flow service touches, recording writes."""

    def __init__(self, survey):
        self._survey = survey
        self.writes: list[str] = []

    def get_survey(self, survey_id):
        return self._survey if survey_id == self._survey.id else None

    def get_preview_run(self, run_id):
        return None

    def get_questionnaire(self, questionnaire_id):
        return _FakeQuestionnaire()

    def get_campaign(self, campaign_id):
        """A fielding, unpinned campaign: every survey has one (``ck_surveys_campaign_present``)."""
        if not campaign_id:
            return None
        return type("C", (), {"id": campaign_id, "status": "active", "qml_version_id": None})()

    def get_document_content(self, document_id, *, version_id=None):
        return _FakeVersion() if document_id == "doc-1" else None

    def get_organization(self, org_id):
        return None

    def save_survey_walk(self, survey):
        self.writes.append(survey.id)
        return survey.id


class _AuditRecorder:
    def __init__(self):
        self.actions: list[str] = []

    def __call__(self, entity_type, entity_id, action, context_extra=None):
        assert entity_type == "survey"
        self.actions.append(action)


@pytest.fixture
def clock(monkeypatch):
    """Every timing stamp advances 1000 ms, so durations are positive and exact."""
    ticks = itertools.count(1_700_000_000_000, 1000)
    monkeypatch.setattr(qml_state_module, "_now_ms", lambda: next(ticks))
    return ticks


@pytest.fixture
def walk():
    survey = _FakeSurvey()
    repo = _FakeRepo(survey)
    store = FlowStore(repo)
    loaded = flow_service.prepare_walk(store.load(survey.id))
    return store, loaded


def _present(store, survey, audit=None, channel=CHANNEL_AI):
    return flow_service.present_current_item(
        store,
        survey,
        source=SOURCE_RESPONDENT,
        channel=channel,
        audit_callback=audit,
        external_input_resolver=None,
    )


_SHOWN_UNDER_THE_CURRENT_PICK = object()


def _answer(store, survey, item_id, outcome, audit=None, pick_token=_SHOWN_UNDER_THE_CURRENT_PICK):
    """Answer ``item_id``; by default as shown under the walk's own pick."""
    if pick_token is _SHOWN_UNDER_THE_CURRENT_PICK:
        pick_token = language_pick_token(survey.qml_state)
    return flow_service.evaluate_item(
        store,
        survey,
        item_id=item_id,
        outcome=outcome,
        skip_postcondition=False,
        source=SOURCE_RESPONDENT,
        channel=CHANNEL_AI,
        pick_token=pick_token,
        audit_callback=audit,
        external_input_resolver=None,
    )


@pytest.mark.integration
@pytest.mark.flow
class TestTimingAtPresentation:
    def test_presenting_opens_and_answering_closes_with_a_positive_duration(self, clock, walk):
        store, survey = walk
        audit = _AuditRecorder()

        step = _present(store, survey, audit)

        assert step.outcome is FlowOutcome.ITEM
        assert step.item["id"] == "q_first"
        assert audit.actions == ["started"]
        [event] = survey.qml_state.get_timing_events()
        assert event["s"] is None, "presentation must open the event, not close it"
        presented_at = event["p"]

        answered = _answer(store, survey, "q_first", 1, audit)

        assert answered.outcome is FlowOutcome.ACCEPTED
        assert answered.has_next is True
        [event] = survey.qml_state.get_timing_events()
        assert event["p"] == presented_at, "the answer re-stamped the presentation"
        assert event["s"] - event["p"] > 0
        assert event["c"] is True
        assert event["src"] == SOURCE_RESPONDENT
        assert event["ch"] == CHANNEL_AI

    def test_reading_the_current_state_opens_no_timing_event(self, clock, walk):
        """A view remounting from an old transcript reads state; only a
        presentation may start the respondent's clock."""
        store, survey = walk
        audit = _AuditRecorder()

        step = flow_service.read_current_state(
            store, survey, audit_callback=audit, external_input_resolver=None
        )

        assert step.outcome is FlowOutcome.ITEM
        assert step.item["id"] == "q_first"
        assert survey.qml_state.get_timing_events() == []
        # The first read initializes the walk, and that is written and audited.
        assert store.repository.writes == ["s-1"]
        assert audit.actions == ["started"]

        flow_service.read_current_state(
            store, survey, audit_callback=audit, external_input_resolver=None
        )
        assert survey.qml_state.get_timing_events() == []
        assert store.repository.writes == ["s-1"], "a plain read wrote the walk"

        _present(store, survey)
        assert len(survey.qml_state.get_timing_events()) == 1

    def test_reading_at_the_end_of_the_walk_opens_and_completes_nothing(self, clock, walk):
        """With every item answered the engine hands back the last one
        (``isLast``). Reading it must not reopen its event — presenting does,
        which is the web's re-render of the end screen."""
        store, survey = walk
        for item_id in ("q_first", "q_second", "q_third"):
            _present(store, survey)
            _answer(store, survey, item_id, 1)
        assert len(survey.qml_state.get_timing_events()) == 3

        step = flow_service.read_current_state(
            store, survey, audit_callback=None, external_input_resolver=None
        )

        assert step.outcome is FlowOutcome.ITEM
        assert step.item["id"] == "q_third"
        assert step.item["isLast"] is True
        assert survey.status == "in_progress"
        assert len(survey.qml_state.get_timing_events()) == 3

        _present(store, survey)
        assert len(survey.qml_state.get_timing_events()) == 4


_COMMENTS_QML = """
qmlVersion: "2.0"
questionnaire:
  title: Comments around questions
  blocks:
    - id: main
      kind: Group
      items:
        - id: c_intro
          kind: Comment
          title: Welcome
        - id: q_a
          kind: Question
          title: A
          input:
            control: Radio
            labels:
              1: A
              2: B
        - id: c_between
          kind: Comment
          title: Half way
        - id: c_between_too
          kind: Comment
          title: Nearly there
        - id: q_b
          kind: Question
          title: B
          input:
            control: Radio
            labels:
              1: A
              2: B
        - id: c_thanks
          kind: Comment
          title: Thank you
"""


def _next_question(survey, instrument=None):
    return flow_service.compute_next_question(
        survey,
        instrument,
        source=SOURCE_SYNTHETIC,
        channel=CHANNEL_AI,
        external_input_resolver=None,
    )


def _accept(survey, item_id, outcome):
    step = flow_service.compute_evaluate_item(
        survey,
        None,
        item_id=item_id,
        outcome=outcome,
        skip_postcondition=False,
        source=SOURCE_SYNTHETIC,
        channel=CHANNEL_AI,
        pick_token=language_pick_token(survey.qml_state),
        external_input_resolver=None,
    )
    assert step.outcome is FlowOutcome.ACCEPTED
    return step


@pytest.mark.integration
@pytest.mark.flow
class TestReadingTheNextQuestion:
    """``compute_next_question``: the walk of a driver nobody reads Comments for."""

    def test_a_leading_comment_is_answered_and_the_question_returned(self, clock):
        survey = _FakeSurvey()

        step = _next_question(survey, _COMMENTS_QML)

        assert step.outcome is FlowOutcome.ITEM and step.item["id"] == "q_a"
        assert step.persist and step.audit_actions == ["started"]
        assert survey.current_item_id == "q_a"
        (comment,) = survey.qml_state.get_timing_events_for_item("c_intro")
        assert (comment["src"], comment["ch"], comment["c"]) == (SOURCE_SYNTHETIC, CHANNEL_AI, True)

    def test_the_question_is_not_presented_so_a_later_presenter_owns_its_event(self, clock):
        """An event a program left open would be taken over by the respondent
        who presents the item next, timing and sourcing their answer as the
        program's."""
        survey = _FakeSurvey()
        _next_question(survey, _COMMENTS_QML)

        assert survey.qml_state.get_timing_events_for_item("q_a") == []

        flow_service.compute_present_current_item(
            survey, None, source=SOURCE_RESPONDENT, channel=CHANNEL_WEB, external_input_resolver=None
        )
        (presented,) = survey.qml_state.get_timing_events_for_item("q_a")
        assert (presented["src"], presented["ch"]) == (SOURCE_RESPONDENT, CHANNEL_WEB)

    def test_the_questions_event_opens_and_closes_at_its_answer(self, clock):
        survey = _FakeSurvey()
        _next_question(survey, _COMMENTS_QML)

        _accept(survey, "q_a", 1)

        (answered,) = survey.qml_state.get_timing_events_for_item("q_a")
        assert (answered["src"], answered["ch"], answered["c"]) == (SOURCE_SYNTHETIC, CHANNEL_AI, True)

    def test_a_run_of_comments_between_two_questions_is_answered(self, clock):
        survey = _FakeSurvey()
        _next_question(survey, _COMMENTS_QML)
        _accept(survey, "q_a", 1)

        step = _next_question(survey)

        assert step.outcome is FlowOutcome.ITEM and step.item["id"] == "q_b"
        assert step.persist and step.audit_actions == []
        assert survey.qml_state.get_item("c_between")["visited"]
        assert survey.qml_state.get_item("c_between_too")["visited"]

    def test_a_walk_with_nothing_left_to_ask_is_read_and_left_to_its_driver(self, clock):
        survey = _FakeSurvey()
        _next_question(survey, _COMMENTS_QML)
        _accept(survey, "q_a", 1)
        _next_question(survey)
        _accept(survey, "q_b", 2)

        step = _next_question(survey)

        assert flow_service.step_at_end(step)
        assert step.persist, "the trailing Comment was answered, so the step asks for a write"
        assert survey.qml_state.get_item("c_thanks")["visited"]
        assert survey.status == "in_progress"
        assert all(event["s"] is not None for event in survey.qml_state.get_timing_events())

    def test_a_read_that_only_lands_on_the_next_question_asks_for_its_write(self, clock):
        """No Comment answered and nothing initialized: the landing itself
        (history, the stored position) is what the driver has to keep."""
        survey = _FakeSurvey()
        _next_question(survey, _QML)
        _accept(survey, "q_first", 1)

        step = _next_question(survey)

        assert step.item["id"] == "q_second" and survey.current_item_id == "q_second"
        assert step.persist and step.audit_actions == []

    def test_a_question_still_to_answer_is_not_the_end(self, clock):
        survey = _FakeSurvey()

        assert not flow_service.step_at_end(_next_question(survey, _COMMENTS_QML))

    def test_a_comment_the_walk_cannot_get_past_is_returned_as_it_is(self, clock, monkeypatch):
        monkeypatch.setattr(flow_service, "COMMENT_SKIP_LIMIT", 1)
        survey = _FakeSurvey()
        _next_question(survey, _COMMENTS_QML)
        _accept(survey, "q_a", 1)

        step = _next_question(survey)

        assert step.outcome is FlowOutcome.ITEM and step.item["id"] == "c_between_too"
        assert not survey.qml_state.get_item("c_between_too").get("visited")


@pytest.mark.integration
@pytest.mark.flow
class TestTheStoreOfALoadedWalk:
    """``FlowStore.of``: the kind is the walk's own type, never a caller's word."""

    class _Writes:
        def __init__(self):
            self.calls: list[str] = []

        def save_survey_walk(self, walk):
            self.calls.append("survey")

        def save_preview_walk(self, walk):
            self.calls.append("preview")

    def test_a_preview_run_is_written_to_the_preview_store(self):
        repo = self._Writes()
        run = DTO_PreviewRun(questionnaire_id="q-1")

        store = FlowStore.of(repo, run)
        store.save(run)

        assert store.kind == "preview" and repo.calls == ["preview"]

    def test_any_other_walk_is_written_as_a_survey(self):
        repo = self._Writes()
        survey = _FakeSurvey()

        store = FlowStore.of(repo, survey)
        store.save(survey)

        assert store.kind == "survey" and repo.calls == ["survey"]


@pytest.mark.integration
@pytest.mark.flow
class TestBackwardEditRewinds:
    def test_previous_then_answering_an_earlier_item_rewinds_the_walk(self, clock, walk):
        """B256: an answer to an item later entries were built on truncates
        history after it; the abandoned items are un-visited but keep their
        answers, so they come back pre-filled."""
        store, survey = walk
        for item_id in ("q_first", "q_second"):
            _present(store, survey)
            _answer(store, survey, item_id, 1)
        _present(store, survey)  # q_third on screen

        back = flow_service.previous_item(
            store,
            survey,
            source=SOURCE_RESPONDENT,
            channel=CHANNEL_AI,
            audit_callback=None,
            external_input_resolver=None,
        )
        assert back.outcome is FlowOutcome.ITEM
        assert back.item["id"] == "q_second"
        assert survey.qml_state.get_history() == ["q_first", "q_second"]

        _answer(store, survey, "q_first", 2)

        state = survey.qml_state
        assert state.get_history() == ["q_first"]
        assert state.get_item("q_first")["outcome"] == 2
        assert state.get_item("q_second")["visited"] is False
        assert state.get_item("q_second")["outcome"] == 1, "the later answer was dropped"

        again = _present(store, survey)
        assert again.item["id"] == "q_second"


# #2842: a counter whose writers the validator chains in file order. s, t and w
# share `x`; g is shown only when the writes ran s, t, w in that order.
_STALE_QML = """
qmlVersion: "2.6.2"
questionnaire:
  title: Stale submissions
  codeInit: |
    x = 0
  blocks:
    - id: main
      kind: Group
      items:
        - id: s
          kind: Question
          title: S
          input:
            control: Radio
            labels:
              1: A
              2: B
        - id: t
          kind: Question
          title: T
          precondition:
            - predicate: x < 9
          codeBlock: |
            x = x + 2
          input:
            control: Radio
            labels:
              1: A
              2: B
        - id: w
          kind: Question
          title: W
          precondition:
            - predicate: x < 9
          codeBlock: |
            if x < 1:
                x = x + 1
          input:
            control: Radio
            labels:
              1: A
              2: B
        - id: g
          kind: Question
          title: G
          precondition:
            - predicate: x == 3
          input:
            control: Radio
            labels:
              1: A
              2: B
"""


_ROSTER_QML = """
qmlVersion: "2.6.2"
questionnaire:
  title: Two iterations
  blocks:
    - id: count_block
      kind: Group
      items:
        - id: q_count
          kind: Question
          title: How many?
          input:
            control: Editbox
            min: 1
            max: 2
          codeBlock: "member_mask = 2 ** q_count.outcome - 1"
    - id: per_member
      kind: Roster
      iterateOver: member_mask
      labels:
        1: Member 1
        2: Member 2
      items:
        - id: a
          kind: Question
          title: A
          input:
            control: Radio
            labels:
              1: A
              2: B
        - id: b
          kind: Question
          title: B
          input:
            control: Radio
            labels:
              1: A
              2: B
"""


def _show(survey, instrument=None):
    return flow_service.compute_present_current_item(
        survey, instrument, source=SOURCE_RESPONDENT, channel=CHANNEL_WEB, external_input_resolver=None
    )


def _submit(survey, item_id, outcome=1, *, skip_postcondition=False):
    return flow_service.compute_evaluate_item(
        survey,
        None,
        item_id=item_id,
        outcome=outcome,
        skip_postcondition=skip_postcondition,
        source=SOURCE_RESPONDENT,
        channel=CHANNEL_WEB,
        pick_token=language_pick_token(survey.qml_state),
        external_input_resolver=None,
    )


def _back(survey):
    return flow_service.compute_previous_item(
        survey, None, source=SOURCE_RESPONDENT, channel=CHANNEL_WEB, external_input_resolver=None
    )


def _x(survey):
    return survey.qml_state.tail_state()["vars"]["x"]


@pytest.mark.integration
@pytest.mark.flow
class TestOnlyAPresentedItemOrAnEditTakesAnAnswer:
    """#2842: an answer is taken for the item the walk presents now, or for an
    item already on its history (a backward edit, B256). Anything else would
    run its codeBlock out of the asking order the validator proves against."""

    def _walk_to_w_then_back_to_s(self):
        survey = _FakeSurvey()
        _show(survey, _STALE_QML)
        _submit(survey, "s")
        _show(survey)
        _submit(survey, "t")
        assert _show(survey).item["id"] == "w" and _x(survey) == 2
        _back(survey)
        assert _back(survey).item["id"] == "s"
        assert survey.qml_state.get_history() == ["s"] and _x(survey) == 0
        return survey

    def test_an_item_presented_before_back_is_refused_and_the_walk_asks_t_next(self, clock):
        survey = self._walk_to_w_then_back_to_s()
        assert _submit(survey, "s").outcome is FlowOutcome.ACCEPTED

        stale = _submit(survey, "w")

        assert stale.outcome is FlowOutcome.REJECTED
        assert stale.message
        assert survey.qml_state.get_history() == ["s"]
        assert survey.qml_state.get_item("w")["outcome"] is None
        assert _x(survey) == 0
        assert _show(survey).item["id"] == "t"

    def test_a_stale_convenience_save_is_ignored_and_changes_nothing(self, clock):
        """Back's save of the answer on screen is never refused, so a stale
        tab's Back still works, but it writes nothing for the stale item."""
        survey = self._walk_to_w_then_back_to_s()

        saved = _submit(survey, "w", skip_postcondition=True)

        assert saved.outcome is FlowOutcome.ACCEPTED
        assert survey.qml_state.get_history() == ["s"]
        assert survey.qml_state.get_item("w")["outcome"] is None

    def test_an_item_never_presented_is_refused_on_a_fresh_walk(self, clock):
        survey = _FakeSurvey()
        assert _show(survey, _STALE_QML).item["id"] == "s"

        skipped_ahead = _submit(survey, "t")

        assert skipped_ahead.outcome is FlowOutcome.REJECTED
        assert survey.qml_state.get_history() == ["s"]

    def test_the_item_a_reload_would_present_after_back_is_taken(self, clock):
        """After Back the stored position is the item Back went to, while a
        view re-reading state shows the item past it; that one is presented
        too, so its answer is taken and joins history in the asking order."""
        survey = _FakeSurvey()
        _show(survey, _STALE_QML)
        _submit(survey, "s")
        _show(survey)
        _submit(survey, "t")
        _show(survey)
        assert _back(survey).item["id"] == "t"

        assert _submit(survey, "w").outcome is FlowOutcome.ACCEPTED
        assert survey.qml_state.get_history() == ["s", "t", "w"]

    def test_a_roster_item_ahead_in_the_next_iteration_is_refused(self, clock):
        """An entry from an earlier iteration is not an edit of this one: in
        iteration 2, b is refused while a is on screen, then taken after a."""
        survey = _FakeSurvey()
        _show(survey, _ROSTER_QML)
        _submit(survey, "q_count", 2)
        for item_id in ("a", "b"):
            assert _show(survey).item["id"] == item_id
            _submit(survey, item_id)
        assert _show(survey).item["id"] == "a"
        entries = survey.qml_state.get_history_with_iter()

        ahead = _submit(survey, "b")

        assert ahead.outcome is FlowOutcome.REJECTED
        assert survey.qml_state.get_history_with_iter() == entries
        _submit(survey, "a")
        assert _show(survey).item["id"] == "b"
        assert _submit(survey, "b").outcome is FlowOutcome.ACCEPTED

    def test_an_answer_to_an_item_on_history_is_an_edit_and_rewinds(self, clock):
        survey = _FakeSurvey()
        _show(survey, _STALE_QML)
        _submit(survey, "s")
        _show(survey)
        _submit(survey, "t")
        _show(survey)

        assert _submit(survey, "s", 2).outcome is FlowOutcome.ACCEPTED
        assert survey.qml_state.get_history() == ["s"]


@pytest.mark.integration
@pytest.mark.flow
class TestFinishAndResume:
    def test_finish_closes_the_open_event_and_emits_finished_early(self, clock, walk):
        store, survey = walk
        audit = _AuditRecorder()
        _present(store, survey, audit)

        step = flow_service.finish(store, survey, audit_callback=audit)

        assert step.outcome is FlowOutcome.FINISHED
        assert survey.status == "completed"
        assert survey.current_item_id is None
        [event] = survey.qml_state.get_timing_events()
        assert event["s"] is not None
        assert event["c"] is False
        assert audit.actions == ["started", "finished_early"]

        again = flow_service.finish(store, survey, audit_callback=audit)
        assert again.outcome is FlowOutcome.ALREADY_COMPLETED
        assert audit.actions == ["started", "finished_early"]

    def test_resume_closes_the_stale_event_and_reopens_on_the_current_item(self, clock, walk):
        """A walk completed while an event was still open (a departure no step
        closed) gets two events on resume: the stale one closed uncommitted,
        and a fresh one timing the answer that follows."""
        store, survey = walk
        audit = _AuditRecorder()
        _present(store, survey, audit)
        stale_moment = survey.qml_state.get_timing_events()[0]["p"]
        survey.status = "completed"

        step = flow_service.resume(
            store,
            survey,
            source=SOURCE_RESPONDENT,
            channel=CHANNEL_AI,
            audit_callback=audit,
            external_input_resolver=None,
        )

        assert step.outcome is FlowOutcome.RESUMED
        assert step.item["id"] == "q_first"
        assert survey.status == "in_progress"
        stale, fresh = survey.qml_state.get_timing_events_for_item("q_first")
        assert stale["p"] == stale_moment
        assert stale["c"] is False
        assert fresh["s"] is None
        assert fresh["p"] > stale["s"]
        assert audit.actions == ["started", "resumed"]

    def test_resume_refuses_a_walk_that_is_not_completed(self, walk):
        store, survey = walk

        step = flow_service.resume(
            store,
            survey,
            source=SOURCE_RESPONDENT,
            channel=CHANNEL_AI,
            audit_callback=None,
            external_input_resolver=None,
        )

        assert step.outcome is FlowOutcome.NOT_COMPLETED
        assert store.repository.writes == []


@pytest.mark.integration
@pytest.mark.flow
class TestFinishClosesTheWalkOnce:
    """#1294: one close for every driver; a finish at the end is a completion."""

    @staticmethod
    def _presented():
        survey = _FakeSurvey()
        store = FlowStore(_FakeRepo(survey))
        loaded = flow_service.prepare_walk(store.load(survey.id))
        _present(store, loaded)
        return loaded

    @staticmethod
    def _closed_state(walk):
        return (
            walk.status,
            walk.current_item_id,
            walk.current_block_id,
            [(e["i"], e["c"]) for e in walk.qml_state.get_timing_events()],
        )

    def test_both_entry_points_leave_the_same_state_and_differ_in_the_audit(self, clock):
        early, at_end = self._presented(), self._presented()

        finished = flow_service.compute_finish(early, at_end=False)
        completed = flow_service.compute_finish(at_end, at_end=True)

        assert self._closed_state(early) == self._closed_state(at_end)
        assert self._closed_state(early)[:3] == ("completed", None, None)
        assert all(committed is False for _, committed in self._closed_state(early)[3])
        assert (finished.outcome, finished.audit_actions) == (
            FlowOutcome.FINISHED,
            ["finished_early"],
        )
        assert (completed.outcome, completed.audit_actions) == (
            FlowOutcome.JUST_COMPLETED,
            ["completed"],
        )

    def test_a_finished_walk_is_not_closed_twice(self, clock):
        walk = self._presented()
        flow_service.compute_finish(walk, at_end=True)

        again = flow_service.compute_finish(walk, at_end=True)

        assert again.outcome is FlowOutcome.ALREADY_COMPLETED
        assert not again.persist


@pytest.mark.integration
@pytest.mark.flow
class TestPhases:
    def test_no_compute_function_takes_a_repository_or_store(self):
        compute = [
            obj
            for name, obj in vars(flow_service).items()
            if name.startswith("compute_") and callable(obj)
        ]
        assert len(compute) >= 7
        for function in compute:
            params = set(inspect.signature(function).parameters)
            assert not params & {"repository", "repo", "store"}, function.__name__

    def test_compute_runs_alone_and_only_persist_writes(self, clock):
        survey = _FakeSurvey()
        repo = _FakeRepo(survey)
        instrument = flow_service.load_instrument(repo, survey)

        step = flow_service.compute_present_current_item(
            survey,
            instrument,
            source=SOURCE_INTERVIEWER,
            channel=CHANNEL_WEB,
            external_input_resolver=None,
        )

        assert step.outcome is FlowOutcome.ITEM
        assert step.persist is True
        assert step.audit_actions == ["started"]
        assert repo.writes == [], "the compute phase wrote"
        # The decoration is on the copy handed back, never on the stored item.
        assert "navigationPosition" in step.item
        assert "navigationPosition" not in survey.qml_state.get_item("q_first")

        audit = _AuditRecorder()
        store = FlowStore(repo)
        store.kind = "survey"
        flow_service.persist_step(store, survey, step, audit)
        assert repo.writes == ["s-1"]
        assert audit.actions == ["started"]

    def test_computing_on_an_uninitialized_walk_without_its_instrument_is_refused(self):
        with pytest.raises(ValueError, match="load its instrument"):
            flow_service.compute_current_state(_FakeSurvey(), None, external_input_resolver=None)

    def test_the_service_runs_with_no_flask_application_context(self, clock, walk):
        store, survey = walk
        assert not flask.has_app_context()

        _present(store, survey)
        _answer(store, survey, "q_first", 1)
        flow_service.finish(store, survey, audit_callback=None)

        assert survey.status == "completed"

    def test_the_service_module_imports_nothing_from_flask(self):
        tree = ast.parse(Path(flow_service.__file__).read_text())
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        assert "flask" not in imported


@pytest.mark.integration
@pytest.mark.flow
class TestChannel:
    def test_the_event_records_the_channel_the_caller_passed(self, clock, walk):
        store, survey = walk
        _present(store, survey, channel=CHANNEL_WEB)
        _answer(store, survey, "q_first", 1)  # answered via ai; presentation fixed the channel

        [event] = survey.qml_state.get_timing_events()
        assert event["ch"] == CHANNEL_WEB

        _present(store, survey, channel=CHANNEL_AI)
        assert survey.qml_state.get_timing_events_for_item("q_second")[0]["ch"] == CHANNEL_AI

    def test_an_unknown_channel_is_refused_before_anything_runs(self, walk):
        store, survey = walk
        with pytest.raises(ValueError, match="Unknown timing channel"):
            _present(store, survey, channel="sms")
        assert store.repository.writes == []

    def test_the_web_blueprint_records_channel_web(self, clock):
        survey = _FakeSurvey()
        app = flask.Flask(__name__)
        app.register_blueprint(
            create_flow_blueprint(
                repository=_FakeRepo(survey),
                session_resolver=lambda: ("org-1", "org-slug", survey.id),
            )
        )
        client = app.test_client()

        client.get("/api/flow/current-item?survey_id=s-1")
        client.post(
            "/api/flow/evaluate-item",
            json={"survey_id": "s-1", "item_id": "q_first", "outcome": 1},
        )
        client.get("/api/flow/current-item?survey_id=s-1")
        client.get("/api/flow/previous-item?survey_id=s-1")

        events = survey.qml_state.get_timing_events()
        assert len(events) == 3
        assert {event["ch"] for event in events} == {CHANNEL_WEB}

    def test_an_event_recorded_before_channels_existed_stays_readable(self, clock):
        state = QMLState()
        state["response_timing"] = [
            {"i": "q_first", "k": None, "p": 1, "s": None, "c": None, "src": "respondent"}
        ]

        state.close_timing_event("q_first", None, committed=True)

        [event] = state.get_timing_events()
        assert event["c"] is True
        assert event.get("ch") is None
        assert state.count_timing_attempts("q_first", None) == 1


_TRANSLATED_QML = """
qmlVersion: "2.0"
questionnaire:
  title: Translated walk
  blocks:
    - id: main
      kind: Group
      items:
        - id: q_first
          kind: Question
          title: First
          postcondition:
            - predicate: "q_first.outcome == 1"
              hint: Pick A
          input:
            control: Radio
            labels:
              1: A
              2: B
        - id: q_second
          kind: Question
          title: Second
          input:
            control: Radio
            labels:
              1: A
              2: B
"""

_HU = {
    "questionnaire/title": "Lefordított",
    "item:q_first/title": "Első",
    "item:q_first/labels/1": "Egy",
    "item:q_first/labels/2": "Kettő",
    "item:q_first/postcondition/0/hint": "Válassza az Egyet",
    "item:q_second/title": "Második",
    "item:q_second/labels/1": "Egy",
    "item:q_second/labels/2": "Kettő",
}
_DE = {**_HU, "item:q_first/title": "Erste", "item:q_first/postcondition/0/hint": "Wählen Sie Eins"}


class _TranslationRepo(_FakeRepo):
    """A pinned campaign offering ``en`` (the source) and the translations it holds."""

    def __init__(self, survey):
        super().__init__(survey)
        self.pin = "v-1"
        self.campaign_questionnaire_id = survey.questionnaire_id
        self.translations = {
            "hu": SimpleNamespace(texts=_HU, updated_at="2026-11-04T10:00:00+00:00", untranslated=[]),
            "de": SimpleNamespace(texts=_DE, updated_at="2026-11-04T11:00:00+00:00", untranslated=[]),
        }
        self.picks: list[str] = []

    def get_questionnaire(self, questionnaire_id):
        return SimpleNamespace(id="q-1", document_id="doc-1", language="en")

    def get_campaign(self, campaign_id):
        return SimpleNamespace(
            id=campaign_id,
            status="active",
            qml_version_id=self.pin,
            questionnaire_id=self.campaign_questionnaire_id,
        )

    def get_document_content(self, document_id, *, version_id=None):
        return SimpleNamespace(id=version_id, document_id="doc-1", content=_TRANSLATED_QML)

    def qml_translation_seed_plan(self, questionnaire_id, version_id):
        return SimpleNamespace(sources=[])

    def offered_locales(self, questionnaire_id, version_id):
        return ["en", *sorted(self.translations)] if version_id == "v-1" else ["en"]

    def get_qml_translation(self, questionnaire_id, version_id, locale):
        return self.translations.get(locale)

    def choose_survey_language(self, survey_id, locale, *, qml_state, version_id):
        if any(e.get("c") for e in qml_state.get("response_timing", [])):
            raise SurveyLanguageLockedError(survey_id)
        self.picks.append(locale)
        return SimpleNamespace(id=survey_id, language=locale, modified_at="")


@pytest.fixture
def translated_walk():
    survey = _FakeSurvey()
    survey.language = None
    survey.modified_at = ""
    repo = _TranslationRepo(survey)
    store = FlowStore(repo)
    return store, flow_service.prepare_walk(store.load(survey.id))


def _choose(store, survey, locale):
    return flow_service.choose_language(
        store.repository, survey, locale, external_input_resolver=None
    )


@pytest.mark.integration
@pytest.mark.flow
class TestChoosingALanguage:
    def test_choosing_hu_renders_the_walk_in_hungarian_and_records_the_row(self, clock, translated_walk):
        store, survey = translated_walk
        _present(store, survey)

        choice = _choose(store, survey, "hu")

        assert choice.outcome is LanguageChoiceOutcome.CHOSEN
        assert store.repository.picks == ["hu"]
        assert survey.language == "hu"
        assert survey.qml_state[LANGUAGE_PICK_KEY] == {
            "locale": "hu",
            "version_id": "v-1",
            "updated_at": "2026-11-04T10:00:00+00:00",
            "pick_id": language_pick_token(survey.qml_state),
        }
        assert len(language_pick_token(survey.qml_state)) == 32
        item = _present(store, survey).item
        assert item["title"] == "Első"
        assert item["input"]["labels"] == {1: "Egy", 2: "Kettő"}
        assert survey.qml_state["title"] == "Lefordított"

    def test_a_postcondition_rejection_after_choosing_hu_returns_the_hungarian_hint(
        self, clock, translated_walk
    ):
        store, survey = translated_walk
        _choose(store, survey, "hu")
        _present(store, survey)

        rejected = _answer(store, survey, "q_first", 2)

        assert rejected.outcome is FlowOutcome.REJECTED
        assert rejected.message == "Válassza az Egyet"

    def test_choosing_de_before_any_answer_replaces_the_hungarian_text(self, clock, translated_walk):
        store, survey = translated_walk
        _choose(store, survey, "hu")

        _choose(store, survey, "de")

        assert survey.language == "de"
        assert _present(store, survey).item["title"] == "Erste"
        assert survey.qml_state[LANGUAGE_PICK_KEY]["updated_at"] == "2026-11-04T11:00:00+00:00"

    def test_choosing_the_source_language_records_no_translation_row(self, clock, translated_walk):
        store, survey = translated_walk

        _choose(store, survey, "en")

        assert _present(store, survey).item["title"] == "First"
        assert survey.qml_state[LANGUAGE_PICK_KEY] == {
            "locale": "en",
            "version_id": "v-1",
            "updated_at": None,
            "pick_id": language_pick_token(survey.qml_state),
        }

    def test_a_language_the_pin_no_longer_offers_changes_nothing(self, clock, translated_walk):
        store, survey = translated_walk
        _present(store, survey)
        before = dict(survey.qml_state)
        store.repository.pin = "v-2"

        choice = _choose(store, survey, "hu")

        assert choice.outcome is LanguageChoiceOutcome.NOT_OFFERED
        assert choice.offered == ["en"]
        assert store.repository.picks == []
        assert dict(survey.qml_state) == before
        assert survey.language is None

    def test_a_translation_deleted_after_the_offer_was_read_is_not_offered(
        self, clock, translated_walk
    ):
        store, survey = translated_walk
        _present(store, survey)
        before = dict(survey.qml_state)
        repo = store.repository
        repo.get_qml_translation = lambda questionnaire_id, version_id, locale: None

        choice = _choose(store, survey, "hu")

        assert choice.outcome is LanguageChoiceOutcome.NOT_OFFERED
        assert repo.picks == []
        assert dict(survey.qml_state) == before

    def test_a_translation_emptied_after_the_offer_was_read_is_not_offered(
        self, clock, translated_walk
    ):
        store, survey = translated_walk
        _present(store, survey)
        before = dict(survey.qml_state)
        repo = store.repository
        repo.translations["hu"] = SimpleNamespace(
            texts=_HU, updated_at="2026-11-04T12:00:00+00:00", untranslated=["item:q_first/title"]
        )

        choice = _choose(store, survey, "hu")

        assert choice.outcome is LanguageChoiceOutcome.NOT_OFFERED
        assert repo.picks == []
        assert dict(survey.qml_state) == before

    def test_a_campaign_rebound_to_another_questionnaire_offers_only_the_source(
        self, clock, translated_walk
    ):
        store, survey = translated_walk
        _present(store, survey)
        before = dict(survey.qml_state)
        store.repository.campaign_questionnaire_id = "q-other"

        assert flow_service.offered_languages(store.repository, survey) == ["en"]
        choice = _choose(store, survey, "hu")

        assert choice.outcome is LanguageChoiceOutcome.NOT_OFFERED
        assert choice.offered == ["en"]
        assert store.repository.picks == []
        assert dict(survey.qml_state) == before

    def test_a_walk_holding_a_committed_answer_is_locked(self, clock, translated_walk):
        store, survey = translated_walk
        _present(store, survey)
        _answer(store, survey, "q_first", 1)

        choice = _choose(store, survey, "hu")

        assert choice.outcome is LanguageChoiceOutcome.LOCKED
        assert store.repository.picks == []
        assert _present(store, survey).item["title"] == "Second"

    def test_an_answer_rendered_under_an_earlier_pick_is_refused_and_freezes_nothing(
        self, clock, translated_walk
    ):
        """#2127: tab A rendered Hungarian, tab B picked German, tab A answers."""
        store, survey = translated_walk
        _choose(store, survey, "hu")
        _present(store, survey)
        hungarian = language_pick_token(survey.qml_state)
        _choose(store, survey, "de")
        writes = list(store.repository.writes)

        step = _answer(store, survey, "q_first", 1, pick_token=hungarian)

        assert step.outcome is FlowOutcome.PICK_CHANGED
        assert store.repository.writes == writes
        assert survey.qml_state.get_item("q_first").get("outcome") is None
        assert not any(e.get("c") for e in survey.qml_state.get("response_timing", []))

    def test_an_answer_naming_the_current_pick_is_taken(self, clock, translated_walk):
        store, survey = translated_walk
        _choose(store, survey, "hu")
        _present(store, survey)

        step = _answer(store, survey, "q_first", 1, pick_token=language_pick_token(survey.qml_state))

        assert step.outcome is FlowOutcome.ACCEPTED

    def test_two_picks_of_one_language_are_told_apart(self, clock, translated_walk):
        """The source language has no row ``updated_at``, so only the pick id can tell them apart."""
        store, survey = translated_walk
        _choose(store, survey, "en")
        first = language_pick_token(survey.qml_state)
        _present(store, survey)

        _choose(store, survey, "en")

        assert language_pick_token(survey.qml_state) != first
        assert _answer(store, survey, "q_first", 1, pick_token=first).outcome is FlowOutcome.PICK_CHANGED

    def test_a_walk_no_pick_rematerialized_answers_with_no_token(self, clock, walk):
        store, survey = walk
        _present(store, survey)

        assert _answer(store, survey, "q_first", 1, pick_token=None).outcome is FlowOutcome.ACCEPTED
        assert _answer(store, survey, "q_first", 1, pick_token="stale").outcome is FlowOutcome.PICK_CHANGED



#: A declared scale shown highest first with one out-of-scale answer, then a
#: second declared item.
_SCALED_QML = """
qmlVersion: "2.9.0"
questionnaire:
  title: Scaled walk
  blocks:
    - id: main
      kind: Group
      items:
        - id: q_rate
          kind: Question
          title: Taxes should be lower
          scale:
            polarity: bipolar
            points: 3
            order: descending
          input:
            control: Radio
            labels:
              1: Disagree
              2: Neither
              3: Agree
              8: No opinion
        - id: q_mood
          kind: Question
          title: How was your stay?
          scale:
            polarity: unipolar
            points: 3
            start: 0
          input:
            control: Radio
            labels:
              0: Awful
              1: Fine
              2: Superb
"""

_SCALED_KEYS = [
    "questionnaire/title",
    "block:main/title",
    "item:q_rate/title",
    *(f"item:q_rate/labels/{code}" for code in (1, 2, 3, 8)),
    "item:q_mood/title",
    *(f"item:q_mood/labels/{code}" for code in (0, 1, 2)),
]


def _scaled_texts(locale):
    """A complete translation of the scaled QML: every text is its locale and key."""
    return {key: f"{locale} {key}" for key in _SCALED_KEYS}


def _options(item):
    return [(o["code"], o["label"], o["outOfScale"]) for o in item["input"]["options"]]


def _rate_options(locale):
    """``q_rate``'s options under ``locale``'s translation: descending points, then out of scale."""
    return [
        (code, f"{locale} item:q_rate/labels/{code}", code == 8) for code in (3, 2, 1, 8)
    ]


class _ScaledRepo(_TranslationRepo):
    """``_TranslationRepo`` over the scaled QML, with ``language`` as the source language."""

    def __init__(self, survey, language="en"):
        super().__init__(survey)
        self.language = language
        self.translations = {
            "hu": SimpleNamespace(
                texts=_scaled_texts("hu"), updated_at="2026-11-22T10:00:00+00:00", untranslated=[]
            ),
            "de": SimpleNamespace(
                texts=_scaled_texts("de"), updated_at="2026-11-22T11:00:00+00:00", untranslated=[]
            ),
        }

    def get_questionnaire(self, questionnaire_id):
        return SimpleNamespace(id="q-1", document_id="doc-1", language=self.language)

    def get_document_content(self, document_id, *, version_id=None):
        return SimpleNamespace(id=version_id, document_id="doc-1", content=_SCALED_QML)


def _scaled_walk(language="en"):
    survey = _FakeSurvey()
    survey.language = None
    survey.modified_at = ""
    store = FlowStore(_ScaledRepo(survey, language))
    return store, flow_service.prepare_walk(store.load(survey.id))


@pytest.mark.integration
@pytest.mark.flow
class TestDeclaredScaleWalk:
    _SOURCE = [(3, "Agree", False), (2, "Neither", False), (1, "Disagree", False), (8, "No opinion", True)]

    @pytest.mark.parametrize("language", ["en", "de", "pl"])
    def test_a_walk_shows_the_authored_labels_whatever_the_source_language(self, clock, language):
        """The load reads no language: the options are the author's text in declared order."""
        store, survey = _scaled_walk(language)

        item = _present(store, survey).item

        assert item["id"] == "q_rate"
        assert _options(item) == self._SOURCE
        assert item["scale"] == {
            "polarity": "bipolar",
            "points": 3,
            "start": 1,
            "order": "descending",
        }

    def test_picking_a_language_before_the_first_answer_rematerializes_the_options_in_it(self, clock):
        store, survey = _scaled_walk("en")
        assert _options(_present(store, survey).item) == self._SOURCE

        assert _choose(store, survey, "hu").outcome is LanguageChoiceOutcome.CHOSEN
        hungarian = _present(store, survey).item
        assert hungarian["title"] == "hu item:q_rate/title"
        assert _options(hungarian) == _rate_options("hu")

        assert _choose(store, survey, "de").outcome is LanguageChoiceOutcome.CHOSEN
        assert _options(_present(store, survey).item) == _rate_options("de")

        assert _choose(store, survey, "en").outcome is LanguageChoiceOutcome.CHOSEN
        assert _options(_present(store, survey).item) == self._SOURCE

    def test_an_out_of_scale_answer_is_taken_and_the_next_item_shows_translated_options(self, clock):
        store, survey = _scaled_walk("en")
        _choose(store, survey, "hu")
        _present(store, survey)
        assert _answer(store, survey, "q_rate", 8).outcome is FlowOutcome.ACCEPTED

        mood = _present(store, survey).item

        assert mood["id"] == "q_mood"
        assert _options(mood) == [
            (code, f"hu item:q_mood/labels/{code}", False) for code in (0, 1, 2)
        ]


# ---------------------------------------------------------------------------
# Displayed text: {{expression}} filled in at the one presentation exit
# ---------------------------------------------------------------------------

_PIPED_QML = """
qmlVersion: "2.10"
questionnaire:
  title: Piped text
  codeInit: |
    x = 0
  blocks:
    - id: main
      kind: Group
      items:
        - id: q_name
          kind: Question
          title: Your name?
          input:
            control: Textarea
          codeBlock: |
            x = 1
        - id: q_activity
          kind: Question
          title: "Thanks {{q_name.outcome or \\"you\\"}}. Your activity?"
          input:
            control: Radio
            labels: {0: Student, 3: Retired, 4: Other}
          codeBlock: |
            x = 2
        - id: q_meals
          kind: Question
          title: "You said {{q_activity.outcome or \\"nothing\\"}}; x is {{x}}; {{(q_activity.outcome or 0) * 10}}"
          input:
            control: Checkbox
            labels: {1: Breakfast, 2: Lunch, 4: Dinner}
          codeBlock: |
            x = 3
        - id: q_rate
          kind: Question
          title: "<b>Meals:</b> {{q_meals.outcome or \\"none\\"}}"
          input:
            control: Slider
            min: 0
            max: 10
            left: "{{q_name.outcome or \\"you\\"}} disagrees"
            right: agrees
"""


def _jump(survey, target):
    return flow_service.compute_navigate_to_item(
        survey, None, target_item_id=target, source=SOURCE_RESPONDENT, channel=CHANNEL_WEB,
        external_input_resolver=None,
    )


def _piped_walk_to(target, answers, qml=_PIPED_QML):
    """A walk of ``qml`` answered in order from ``answers`` until ``target`` is presented."""
    survey = _FakeSurvey()
    step = _show(survey, qml)
    while step.item["id"] != target:
        assert _submit(survey, step.item["id"], answers[step.item["id"]]).outcome is FlowOutcome.ACCEPTED
        step = _show(survey)
    return survey, step.item


@pytest.mark.integration
@pytest.mark.flow
class TestDisplayedTextIsFilledIn:
    """Every presented item carries its ``{{…}}`` filled in from the walk, on
    a copy, against the context a condition sees (#2858)."""

    _ANSWERS = {"q_name": "Anna", "q_activity": 3, "q_meals": 5}

    def test_a_coded_read_shows_its_label_and_a_computation_its_code(self, clock):
        """AE1: a bare Radio read shows "Retired"; ``(… or 0) * 10`` shows 30."""
        _, item = _piped_walk_to("q_meals", self._ANSWERS)
        assert item["title"] == "You said Retired; x is 2; 30"

    def test_a_radio_answered_code_0_shows_that_codes_label(self, clock):
        _, item = _piped_walk_to("q_meals", {**self._ANSWERS, "q_activity": 0})
        assert item["title"] == "You said Student; x is 2; 0"

    def test_a_checkbox_shows_its_ticked_labels_in_code_order(self, clock):
        """AE2: keys 1 and 4 ticked read "Breakfast, Dinner"; nothing ticked, the fallback."""
        _, item = _piped_walk_to("q_rate", self._ANSWERS)
        assert item["title"] == "<b>Meals:</b> Breakfast, Dinner"
        _, item = _piped_walk_to("q_rate", {**self._ANSWERS, "q_meals": 0})
        assert item["title"] == "<b>Meals:</b> none"

    def test_a_hungarian_walk_shows_the_hungarian_label(self, clock):
        survey = _FakeSurvey()
        flow_service.materialize_walk_state(
            survey, _PIPED_QML, None, translation={"item:q_activity/labels/3": "Nyugdíjas"}
        )
        _show(survey)
        for item_id in ("q_name", "q_activity"):
            _submit(survey, item_id, self._ANSWERS[item_id])
        assert _show(survey).item["title"] == "You said Nyugdíjas; x is 2; 30"

    def test_a_typed_value_is_escaped_in_a_title_and_raw_in_a_caption(self, clock):
        """AE6: ``<b>Anna</b>`` reads as text in a title and as typed in ``left``."""
        _, item = _piped_walk_to("q_activity", {"q_name": "<b>Anna</b>"})
        assert item["title"] == "Thanks &lt;b&gt;Anna&lt;/b&gt;. Your activity?"
        _, item = _piped_walk_to("q_rate", {**self._ANSWERS, "q_name": "<b>Anna</b>"})
        assert item["input"]["left"] == "<b>Anna</b> disagrees"

    def test_a_typed_expression_is_shown_as_text_never_evaluated(self, clock):
        typed = '{{q_activity.outcome or "x"}}'
        survey, item = _piped_walk_to("q_activity", {"q_name": typed})
        assert item["title"] == "Thanks " + typed.replace('"', "&quot;") + ". Your activity?"
        titles = {entry["id"]: entry["title"] for entry in flow_service.stepper_items(survey)}
        assert titles["q_activity"] == f"Thanks {typed}. Your activity?"

    def test_presenting_again_shows_the_new_answer_and_the_stored_item_keeps_its_text(self, clock):
        survey, item = _piped_walk_to("q_rate", self._ANSWERS)
        assert item["input"]["left"] == "Anna disagrees"
        _jump(survey, "q_name")
        _submit(survey, "q_name", "Ben")
        for item_id in ("q_activity", "q_meals"):
            assert _show(survey).item["id"] == item_id
            _submit(survey, item_id, self._ANSWERS[item_id])

        item = _show(survey).item

        assert item["input"]["left"] == "Ben disagrees"
        stored = survey.qml_state.get_item("q_rate")
        assert stored["input"]["left"] == '{{q_name.outcome or "you"}} disagrees'
        assert stored["title"] == '<b>Meals:</b> {{q_meals.outcome or "none"}}'

    def test_a_variable_reads_the_state_the_item_runs_on_forward_and_after_back(self, clock):
        """q_meals' own codeBlock rebinds ``x`` (2, then 3): its title shows
        2 when reached and again after Back from the next item."""
        survey, item = _piped_walk_to("q_meals", self._ANSWERS)
        assert "x is 2" in item["title"]
        _submit(survey, "q_meals", 5)
        assert _show(survey).item["id"] == "q_rate"
        assert survey.qml_state.tail_state()["vars"]["x"] == 3

        assert "x is 2" in _back(survey).item["title"]

    def test_an_orphaned_answer_reads_as_empty_and_the_fallback_shows(self, clock):
        qml = """
qmlVersion: "2.10"
questionnaire:
  title: Orphan
  blocks:
    - id: main
      kind: Group
      items:
        - id: q_has_pet
          kind: Question
          title: Do you have a pet?
          input: {control: Radio, labels: {1: "Yes", 2: "No"}}
        - id: q_pet
          kind: Question
          title: Its name?
          precondition:
            - predicate: q_has_pet.outcome == 1
          input: {control: Textarea}
        - id: q_end
          kind: Comment
          title: "Say hi to {{q_pet.outcome or \\"nobody\\"}}"
"""
        survey, item = _piped_walk_to("q_end", {"q_has_pet": 1, "q_pet": "Rex"}, qml)
        assert item["title"] == "Say hi to Rex"
        _jump(survey, "q_has_pet")
        _submit(survey, "q_has_pet", 2)

        item = _show(survey).item

        assert item["id"] == "q_end"
        assert item["title"] == "Say hi to nobody"

    _RAISING_QML = """
qmlVersion: "2.10"
questionnaire:
  title: Raising
  blocks:
    - id: main
      kind: Group
      items:
        - id: q_name
          kind: Question
          title: Your name?
          input: {control: Textarea}
          codeBlock: |
            nm = q_name.outcome
        - id: q_end
          kind: Comment
          title: "{title}"
"""

    def _raising(self, title):
        qml = self._RAISING_QML.replace("{title}", title)
        return _piped_walk_to("q_end", {"q_name": "Jane"}, qml)

    def test_a_variable_read_that_raises_shows_the_text_without_it_and_one_warning(self, clock):
        survey, item = self._raising("Hello {{int(nm)}}!")

        assert item["title"] == "Hello !"
        _show(survey)
        warnings = [w for w in survey.qml_state.get_warnings() if w["type"] == "display_text"]
        assert len(warnings) == 1
        warning = warnings[0]
        assert warning["item_id"] == "q_end"
        assert warning["severity"] == "informational"
        assert warning["message_vars"] == {"field": "title", "error_type": "ValueError"}
        assert "Jane" not in str(warning)

    def test_an_expression_that_raises_shows_its_fallback(self, clock):
        survey, item = self._raising('Hello {{int(nm) or \\"friend\\"}}!')

        assert item["title"] == "Hello friend!"
        assert [w["type"] for w in survey.qml_state.get_warnings()] == ["display_text"]

    def test_an_unanswered_range_end_and_group_cell_show_the_fallback_unwarned(self, clock):
        qml = """
qmlVersion: "2.10"
questionnaire:
  title: Empty composite
  blocks:
    - id: main
      kind: Group
      items:
        - id: q_span
          kind: Question
          title: Hours?
          input: {control: Range, min: 0, max: 10}
        - id: q_rates
          kind: QuestionGroup
          title: Rate
          questions: [Price, Support]
          input: {control: Radio, labels: {1: Bad, 2: Good}}
        - id: q_end
          kind: Comment
          title: "{{q_span.outcome.low or \\"?\\"}} / {{q_rates.outcome[0] or \\"?\\"}}"
"""
        survey, item = _piped_walk_to("q_end", {"q_span": None, "q_rates": None}, qml)

        assert item["title"] == "? / ?"
        assert survey.qml_state.get_warnings() == []


# ---------------------------------------------------------------------------
# The refusal message: filled in for the respondent, written everywhere else
# ---------------------------------------------------------------------------

_REFUSAL_QML = """
qmlVersion: "2.10"
questionnaire:
  title: Household jobs
  blocks:
    - id: hh
      items:
        - {id: q_size, kind: Question, title: "How many people?", input: {control: Slider, min: 1, max: 3}}
    - id: people
      kind: Roster
      iterateOver: (1 << q_size.outcome) - 1
      labels: {1: Person 1, 2: Person 2, 4: Person 3}
      subjectFrom: q_name
      items:
        - {id: q_name, kind: Question, title: "Name of {{q_name.outcome}}?", input: {control: Textarea}}
        - {id: q_age, kind: Question, title: "How old is {{q_name.outcome}}?", input: {control: Slider, min: 0, max: 120}}
        - id: q_years
          kind: Question
          title: "For how many years has {{q_name.outcome}} had this job?"
          input: {control: Slider, min: 0, max: 80}
          postcondition:
            - predicate: q_years.outcome <= q_age.outcome - 15
              hint: "{{q_name.outcome}} would have started before age 15. Please check."
    - id: commute
      postcondition:
        - predicate: q_minutes.outcome <= 180
          hint: "<b>{{q_minutes.outcome or \\"That\\"}}</b> minutes is longer than {{q_size.outcome or 0}} people commute."
      items:
        - {id: q_minutes, kind: Question, title: "Minutes to work?", input: {control: Slider, min: 0, max: 600}}
"""

_WRITTEN_HINT = "{{q_name.outcome}} would have started before age 15. Please check."


@pytest.mark.integration
@pytest.mark.flow
class TestTheRefusalMessageIsFilledIn:
    """A refused answer shows its postcondition hint filled in against the
    context that holds the refused answer, while every internal reader keeps
    the hint as written, so no respondent value reaches a warning or a log
    (#2858)."""

    def _refused_years(self, name, caplog):
        survey, _ = _piped_walk_to(
            "q_years", {"q_size": 1, "q_name": name, "q_age": 41}, _REFUSAL_QML
        )
        with caplog.at_level("DEBUG"):
            step = _submit(survey, "q_years", 30)
        return survey, step

    def test_a_refused_answer_names_its_subject(self, clock, caplog):
        """F2: Anna (41) with 30 job years."""
        survey, step = self._refused_years("Anna", caplog)

        assert step.outcome is FlowOutcome.REJECTED
        assert step.message == "Anna would have started before age 15. Please check."
        assert step.written_message == _WRITTEN_HINT
        assert survey.qml_state.get_item("q_years")["postcondition"][0]["hint"] == _WRITTEN_HINT
        assert "Anna" not in caplog.text
        assert "Anna" not in str(survey.qml_state.get_warnings())

    def test_a_typed_name_is_escaped_in_the_message(self, clock, caplog):
        _, step = self._refused_years("<i>Zoltan</i>", caplog)

        assert step.message == "&lt;i&gt;Zoltan&lt;/i&gt; would have started before age 15. Please check."
        assert "Zoltan" not in caplog.text

    def test_a_block_refusal_message_resolves_the_same_way(self, clock, caplog):
        survey, _ = _piped_walk_to(
            "q_minutes", {"q_size": 1, "q_name": "Anna", "q_age": 41, "q_years": 10}, _REFUSAL_QML
        )
        with caplog.at_level("DEBUG"):
            step = _submit(survey, "q_minutes", 437)

        assert step.outcome is FlowOutcome.REJECTED
        assert step.message == "<b>437</b> minutes is longer than 1 people commute."
        assert step.written_message.startswith("<b>{{q_minutes.outcome")
        assert "437" not in caplog.text
        assert "437" not in str(survey.qml_state.get_warnings())


_SHOWCASE_QML = (Path(__file__).parent.parent / "fixtures" / "roster_household_showcase.qml").read_text()


@pytest.mark.integration
@pytest.mark.flow
class TestTheHouseholdShowcaseReadsAsWritten:
    """The household showcase (``roster_household_showcase.qml``, the QML
    guide's and the Roster story's questionnaire) walked for the story's
    household: every title names the person it asks about, each person takes
    their own path (Anna five questions, Ben two, Cara three), and a job tenure
    longer than the person's working life is refused with their name."""

    def test_the_storys_household_walked_by_name(self, clock):
        survey = _FakeSurvey()
        script = [
            ("q_household_size", "How many people live in this household, including you?", 3),
            ("q_name", "What is this person's first name?", "Anna"),
            ("q_age", "How old is Anna?", 41),
            ("q_activity", "What was Anna's main activity last week?", 1),
            ("q_hours", "How many hours does Anna usually work per week?", 40),
            ("q_job_years", "For how many years has Anna had this job?", 20),
            ("q_name", "What is this person's first name?", "Ben"),
            ("q_age", "How old is Ben?", 9),
            ("q_name", "What is this person's first name?", "Cara"),
            ("q_age", "How old is Cara?", 70),
            ("q_activity", "What was Cara's main activity last week?", 3),
        ]
        step = _show(survey, _SHOWCASE_QML)
        for item_id, title, answer in script:
            assert (step.item["id"], step.item["title"]) == (item_id, title)
            assert _submit(survey, item_id, answer).outcome is FlowOutcome.ACCEPTED
            step = _show(survey)

        assert survey.qml_state.get_history() == [item_id for item_id, _, _ in script]
        # Nothing is left: the recap is the last question asked, not one Cara skipped (#2863).
        assert (step.item["id"], step.item["title"]) == (
            "q_activity",
            "What was Cara's main activity last week?",
        )
        assert survey.current_item_id == "q_activity"

    def test_a_refused_tenure_names_its_subject(self, clock):
        """Anna, 41, cannot have had her job for 30 years."""
        survey, _ = _piped_walk_to(
            "q_job_years",
            {"q_household_size": 1, "q_name": "Anna", "q_age": 41, "q_activity": 1, "q_hours": 40},
            _SHOWCASE_QML,
        )
        step = _submit(survey, "q_job_years", 30)

        assert step.outcome is FlowOutcome.REJECTED
        assert step.message == "Anna would have started before age 15. Please check."


def test_a_previews_event_names_a_preview_run():
    """An event under ``survey`` with a preview's id names a survey that does not exist."""
    from askalot_common.repository.entities import DTO_PreviewRun

    recorded = []
    preview = DTO_PreviewRun(id="p-1", questionnaire_id="q-1")
    flow_service.emit_audit(lambda *event: recorded.append(event), preview, "started")

    assert recorded[0][:3] == ("preview_run", "p-1", "started")

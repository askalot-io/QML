"""
Integration tests for the flow_blueprint external-input resolver callback
(QML External Inputs plan, U5 — SirWay runtime wiring).

SirWay has no service-layer survey-init seam: its qml_state is built lazily
inside the shared flow_blueprint._initialize_survey_state. To keep askalot_qml
repository-free, the service passes an `external_input_resolver` callback into
create_flow_blueprint; the shared module calls it once at init, after the
FlowProcessor is constructed (codeInit run, items unvisited) and before the flow
is walked (KTD3).

These tests build the blueprint over a fake in-memory repository serving the
questionnaire's QML document, drive GET /api/flow/current-item, and assert:
- the resolver callback fires exactly once at survey init, receiving (survey,
  processor);
- a callback that injects an external item hides it from the first-item read
  (the item is pre-answered), matching the Portor runtime;
- absent a resolver callback, the external item is asked in the normal flow
  (backward-compatible default).
"""

import json

import pytest
from askalot_qml.api import create_flow_blueprint, flow_service
from askalot_qml.models.qml_state import SOURCE_RESPONDENT, QMLState
from flask import Flask

_QML = """
qmlVersion: "2.2"
questionnaire:
  title: External at init (blueprint)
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
        - id: q_followup
          kind: Question
          title: Follow-up
          input:
            control: Radio
            labels:
              1: A
              2: B
"""


class _FakeSurvey:
    def __init__(self, survey_id, questionnaire_id):
        self.id = survey_id
        self.questionnaire_id = questionnaire_id
        self.campaign_id = "camp-1"
        self.respondent_id = "r-1"
        self.qml_state = None
        self.status = "in_progress"
        self.current_item_id = None
        self.current_block_id = None
        # Read by the blueprint to tag timing events respondent vs interviewer.
        self.mode = "direct"


class _FakeQuestionnaire:
    def __init__(self, document_id="doc-1"):
        self.id = "q-1"
        self.document_id = document_id
        self.language = "en"


class _FakeVersion:
    def __init__(self, content):
        self.id = "v-1"
        self.document_id = "doc-1"
        self.content = content


class _FakeRepo:
    """Minimal repository the flow_blueprint touches during init + first read.

    QML content is canonical in the document store, so the fake serves it from
    ``get_document_content`` rather than a file.
    """

    def __init__(self, survey, questionnaire):
        self._survey = survey
        self._questionnaire = questionnaire

    def get_survey(self, survey_id):
        return self._survey if survey_id == self._survey.id else None

    def get_questionnaire(self, questionnaire_id):
        return self._questionnaire

    def get_campaign(self, campaign_id):
        """A fielding, unpinned campaign: every survey has one (``ck_surveys_campaign_present``)."""
        if not campaign_id:
            return None
        return type("C", (), {"id": campaign_id, "status": "active", "qml_version_id": None})()

    def get_document_content(self, document_id, *, version_id=None):
        return _FakeVersion(_QML) if document_id == "doc-1" else None

    def get_organization(self, org_id):
        return None

    def save_survey_walk(self, survey):
        return survey.id


def _make_app(repo, resolver=None) -> Flask:
    app = Flask(__name__)
    bp = create_flow_blueprint(
        repository=repo,
        url_prefix="/api/flow",
        external_input_resolver=resolver,
        # The flow API needs a credential (R37). These tests are about
        # external-input injection, so they present the smallest session that
        # authorizes them — the shape SirWay's signed cookie resolves to.
        # ``test_flow_session_binding.py`` asserts the refusals themselves.
        session_resolver=lambda: ("org-1", "org-slug", str(repo._survey.id)),
    )
    app.register_blueprint(bp)
    return app


@pytest.mark.integration
@pytest.mark.flow
class TestFlowBlueprintExternalInputs:
    def test_resolver_callback_fires_at_init(self):
        """The resolver is invoked exactly once at survey init with (survey,
        processor)."""
        survey = _FakeSurvey("s-1", "q-1")
        repo = _FakeRepo(survey, _FakeQuestionnaire())

        calls = []

        def resolver(survey_arg, processor_arg):
            calls.append((survey_arg, processor_arg))

        app = _make_app(repo, resolver=resolver)
        client = app.test_client()
        resp = client.get("/api/flow/current-item?survey_id=s-1")
        assert resp.status_code == 200

        assert len(calls) == 1
        called_survey, called_processor = calls[0]
        assert called_survey is survey
        assert hasattr(called_processor, "apply_external_inputs")

    def test_resolver_injection_hides_external_item(self):
        """A resolver that injects q_rotate_out auto-answers it, so the first
        presented item is the follow-up — matching the Portor runtime."""
        survey = _FakeSurvey("s-1", "q-1")
        repo = _FakeRepo(survey, _FakeQuestionnaire())

        def resolver(survey_arg, processor_arg):
            processor_arg.apply_external_inputs(survey_arg.qml_state, {"q_rotate_out": 1})

        app = _make_app(repo, resolver=resolver)
        resp = app.test_client().get("/api/flow/current-item?survey_id=s-1")
        assert resp.status_code == 200
        data = resp.get_json()

        # The external item was pre-answered and hidden; the follow-up is first.
        assert data["id"] == "q_followup"
        assert isinstance(survey.qml_state, QMLState)
        assert survey.qml_state.get_item("q_rotate_out")["outcome"] == 1
        assert survey.qml_state.is_externally_supplied("q_rotate_out")

    def test_no_resolver_asks_external_item(self):
        """Without a resolver callback (backward-compatible default), the
        external item is asked in the normal flow."""
        survey = _FakeSurvey("s-1", "q-1")
        repo = _FakeRepo(survey, _FakeQuestionnaire())

        app = _make_app(repo, resolver=None)
        resp = app.test_client().get("/api/flow/current-item?survey_id=s-1")
        assert resp.status_code == 200
        data = resp.get_json()

        assert data["id"] == "q_rotate_out"
        assert not survey.qml_state.is_externally_supplied("q_rotate_out")

    def test_reset_re_injects_external_item(self):
        """After POST /reset (which clears the sentinel + provenance), the
        resolver re-runs so the external item is re-prefilled and hidden again —
        a reset must not leave an external item to be asked directly."""
        survey = _FakeSurvey("s-1", "q-1")
        repo = _FakeRepo(survey, _FakeQuestionnaire())

        def resolver(survey_arg, processor_arg):
            processor_arg.apply_external_inputs(survey_arg.qml_state, {"q_rotate_out": 1})

        app = _make_app(repo, resolver=resolver)
        client = app.test_client()

        # First init: external item prefilled + hidden.
        first = client.get("/api/flow/current-item?survey_id=s-1").get_json()
        assert first["id"] == "q_followup"
        assert survey.qml_state.is_externally_supplied("q_rotate_out")

        # Reset: sentinel + provenance cleared, then the resolver re-runs.
        reset = client.post("/api/flow/reset", json={"survey_id": "s-1"})
        assert reset.status_code == 200
        item = reset.get_json()["item"]

        # The external item is auto-answered again (not presented) — the reset
        # re-prefilled it, so the first item post-reset is the follow-up.
        assert item["id"] == "q_followup"
        assert survey.qml_state.get_item("q_rotate_out")["outcome"] == 1
        assert survey.qml_state.is_externally_supplied("q_rotate_out")



_STEP = {"source": SOURCE_RESPONDENT, "channel": "web"}

_QML_WALK = """
qmlVersion: "2.2"
questionnaire:
  title: External items in a walk
  blocks:
    - id: main
      kind: Group
      items:
        - id: q_a
          kind: Question
          title: A
          input: {control: Radio, labels: {1: A, 2: B}}
        - id: q_ext
          kind: Question
          title: External
          external: true
          input: {control: Radio, labels: {1: A, 2: B}}
%s"""

_LAST_ITEM = """        - id: q_b
          kind: Question
          title: B
          input: {control: Radio, labels: {1: A, 2: B}}
"""


def _resolver(walk, processor):
    processor.apply_external_inputs(walk.qml_state, {"q_ext": 1})


@pytest.mark.integration
@pytest.mark.flow
class TestSuppliedAnswersAreStoredWithTheAnswerBeforeThem:
    """The flow service's writing steps give the supplied answers the walk
    reaches, so a step that only reads never changes the walk."""

    def _walk(self, last: str = _LAST_ITEM):
        walk = _FakeSurvey("s-1", "q-1")
        self.qml = _QML_WALK % last
        flow_service.compute_present_current_item(
            walk, self.qml, external_input_resolver=_resolver, **_STEP
        )
        return walk

    def _evaluate(self, walk, item_id, outcome):
        return flow_service.compute_evaluate_item(
            walk,
            self.qml,
            item_id=item_id,
            outcome=outcome,
            skip_postcondition=False,
            pick_token=flow_service.language_pick_token(walk.qml_state),
            external_input_resolver=_resolver,
            **_STEP,
        )

    def test_an_answer_stores_the_supplied_one_behind_it(self):
        walk = self._walk()
        step = self._evaluate(walk, "q_a", 1)

        assert step.persist
        assert walk.qml_state.get_history() == ["q_a", "q_ext"]
        before = json.dumps(walk.qml_state.get_item("q_ext"))
        read = flow_service.compute_current_state(walk, self.qml, external_input_resolver=_resolver)
        assert read.item["id"] == "q_b"
        assert json.dumps(walk.qml_state.get_item("q_ext")) == before

    def test_a_walk_whose_last_item_is_supplied_ends_at_the_answer_before_it(self):
        """Otherwise the page's Next would never offer the end of the survey."""
        walk = self._walk(last="")
        step = self._evaluate(walk, "q_a", 1)

        assert flow_service.has_next_item(walk, step.processor) is False
        assert walk.qml_state.get_history() == ["q_a", "q_ext"]

    def test_an_answer_past_a_supplied_item_after_back_keeps_the_order(self):
        """After Back, another tab may still show the item behind the supplied
        one; its answer is taken only on top of the supplied answer."""
        walk = self._walk()
        self._evaluate(walk, "q_a", 1)
        flow_service.compute_present_current_item(
            walk, self.qml, external_input_resolver=_resolver, **_STEP
        )
        flow_service.compute_previous_item(
            walk, self.qml, external_input_resolver=_resolver, **_STEP
        )
        assert walk.qml_state.get_history() == ["q_a"]

        self._evaluate(walk, "q_b", 2)

        assert walk.qml_state.get_history() == ["q_a", "q_ext", "q_b"]

    def test_a_survey_finished_early_and_resumed_still_has_its_values(self):
        walk = self._walk()
        flow_service.compute_finish(walk, at_end=False)

        flow_service.compute_resume(walk, self.qml, external_input_resolver=_resolver, **_STEP)
        self._evaluate(walk, "q_a", 1)

        assert walk.qml_state.is_externally_supplied("q_ext")

    def _navigate(self, walk, item_id):
        return flow_service.compute_navigate_to_item(
            walk, self.qml, target_item_id=item_id, external_input_resolver=_resolver, **_STEP
        )

    def _present(self, walk):
        return flow_service.compute_present_current_item(
            walk, self.qml, external_input_resolver=_resolver, **_STEP
        )

    def _previous(self, walk):
        return flow_service.compute_previous_item(
            walk, self.qml, external_input_resolver=_resolver, **_STEP
        )

    def test_a_jump_to_a_supplied_item_keeps_it_on_screen_and_back_leaves_it(self):
        walk = self._walk()
        self._evaluate(walk, "q_a", 1)
        self._present(walk)

        assert self._navigate(walk, "q_ext").item["id"] == "q_ext"
        assert self._present(walk).item["id"] == "q_ext"
        assert self._previous(walk).item["id"] == "q_a"

    def test_a_jump_past_a_supplied_item_after_back(self):
        walk = self._walk()
        self._evaluate(walk, "q_a", 1)
        self._present(walk)
        self._previous(walk)

        assert self._navigate(walk, "q_b").item["id"] == "q_b"
        assert walk.qml_state.get_history() == ["q_a", "q_ext", "q_b"]

    def test_an_answer_changed_after_the_end_is_followed_by_the_supplied_one(self):
        """A completed survey keeps its held values, so an answer changed there
        is followed as it was in the interview."""
        walk = self._walk()
        self._evaluate(walk, "q_a", 1)
        self._present(walk)
        self._evaluate(walk, "q_b", 1)
        flow_service.compute_finish(walk, at_end=True)

        self._evaluate(walk, "q_a", 2)

        assert walk.qml_state.get_history() == ["q_a", "q_ext"]
        assert self._present(walk).item["id"] == "q_b"
        self._navigate(walk, "q_a")
        assert self._navigate(walk, "q_b").item["id"] == "q_b"

    def test_a_changed_answer_the_respondent_went_back_past_is_not_supplied_on_resume(self):
        walk = self._walk()
        self._evaluate(walk, "q_a", 1)
        self._evaluate(walk, "q_ext", 2)
        self._navigate(walk, "q_a")
        flow_service.compute_finish(walk, at_end=False)

        step = flow_service.compute_resume(
            walk, self.qml, external_input_resolver=_resolver, **_STEP
        )

        assert step.item["id"] == "q_ext"
        assert step.item["outcome"] == 2

    def test_a_value_whose_item_the_path_leaves_out_stays_held(self):
        """The look ahead runs on a copy, where a codeBlock may draw another
        number; the item refused on the real path was not refused its value."""
        walk = _FakeSurvey("s-1", "q-1")
        self.qml = (_QML_WALK % _LAST_ITEM).replace(
            "          external: true\n",
            "          external: true\n          precondition:\n            - predicate: q_a.outcome == 2\n",
        )
        self._present(walk)
        self._evaluate(walk, "q_a", 1)
        processor = flow_service.processor_for(walk.qml_state)

        assert processor._answer_from_outside(walk.qml_state, "q_ext") is False
        assert walk.qml_state.held_external_value("q_ext") == [1, "q_ext"]
        assert not walk.qml_state["warnings"]

    def test_a_survey_that_never_started_can_be_finished(self):
        """Its stored state is an empty plain dict, not a walk's state."""
        walk = _FakeSurvey("s-1", "q-1")
        walk.qml_state = {}
        flow_service.compute_finish(walk, at_end=False)
        assert walk.status == "completed"

    def test_a_supplied_answer_waits_for_the_question_its_own_draw_opened(self):
        """Each look ahead starts from the state the walk really has: a drawn
        number the copy did not draw never sends a supplied answer ahead of a
        question the walk shows first."""
        self.qml = _QML_WALK % (
            "          codeBlock: |\n            coin = random.randint(0, 1)\n"
            + _LAST_ITEM.replace(
                "          title: B\n",
                "          title: B\n          precondition:\n            - predicate: coin == 1\n",
            )
            + _LAST_ITEM.replace("q_b", "q_ext2").replace(
                "          title: B\n", "          title: E2\n          external: true\n"
            )
        )

        def resolver(walk, processor):
            processor.apply_external_inputs(walk.qml_state, {"q_ext": 1, "q_ext2": 1})

        for _ in range(30):
            walk = _FakeSurvey("s-1", "q-1")
            flow_service.compute_present_current_item(
                walk, self.qml, external_input_resolver=resolver, **_STEP
            )
            self._evaluate(walk, "q_a", 1)
            drew = walk.qml_state.tail_state()["vars"]["coin"]
            assert walk.qml_state.is_externally_supplied("q_ext2") is (drew == 0)

    def test_a_supplied_answer_given_again_is_not_timed_as_the_visit_before_it(self):
        """A jump opened the item for the respondent, and another tab's earlier
        answer then gives the supplied one again: two events, not one."""
        walk = self._walk()
        self._evaluate(walk, "q_a", 1)
        self._navigate(walk, "q_ext")
        self._evaluate(walk, "q_a", 2)

        events = walk.qml_state.get_timing_events_for_item("q_ext")
        assert [(e["src"], e["c"]) for e in events] == [
            ("external_prefill", True),
            (SOURCE_RESPONDENT, False),
            ("external_prefill", True),
        ]

    def test_finishing_after_back_keeps_the_supplied_answer(self):
        """Back from the only question shown saves it and goes nowhere; the
        supplied answer behind it is still part of the finished survey."""
        walk = self._walk(last="")
        self._evaluate(walk, "q_a", 1)
        flow_service.compute_evaluate_item(
            walk,
            self.qml,
            item_id="q_a",
            outcome=1,
            skip_postcondition=True,
            pick_token=flow_service.language_pick_token(walk.qml_state),
            external_input_resolver=_resolver,
            **_STEP,
        )
        assert walk.qml_state.get_history() == ["q_a"]
        flow_service.compute_finish(walk, at_end=False)

        assert walk.qml_state.get_history() == ["q_a", "q_ext"]

    def test_a_value_refused_after_an_edit_is_cleared_with_the_edit(self):
        """No page read has to come between the edit and the next step."""
        walk = _FakeSurvey("s-1", "q-1")
        self.qml = (_QML_WALK % _LAST_ITEM).replace(
            "          external: true\n",
            "          external: true\n          postcondition:\n"
            "            - predicate: q_ext.outcome == q_a.outcome\n              hint: Mismatch\n",
        )
        self._present(walk)
        self._evaluate(walk, "q_a", 1)
        assert walk.qml_state.get_item("q_ext")["outcome"] == 1

        self._evaluate(walk, "q_a", 2)

        assert walk.qml_state.get_item("q_ext")["outcome"] is None
        assert not walk.qml_state.is_externally_supplied("q_ext")

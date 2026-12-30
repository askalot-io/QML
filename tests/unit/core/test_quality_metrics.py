"""
Unit tests for the Quality Scorecard metrics engine (core/quality_metrics.py).

Tests the D2-D8 mechanical quality dimensions computed over validation artifacts:
- D6 order coherence: inversions between file order and the dependency
  order when authoring fights the dependency graph (each offender naming the
  position it is written at and the one its conditions need), zero when it
  doesn't, and not_applicable for a cyclic questionnaire
- A file-order conflict withholds every verdict, so D3, D7 and D8 grade
  not_applicable with that cause
- D5/D7 complexity and path diversity: zero-branching questionnaires grade weak
- D3 quality-gate density: tautological postconditions and duplicate input
  bounds do not count as constraining gates
- D2 instrument economy: dead-weight variables (write-only, pass-through alias)
  are counted via the shared issue policy
- D4 verification coverage: runtime-degraded predicates (Subscript fallback)
  lower the coverage share
- D8 burden & balance: Roster worst-case multiplication vs zero-iteration
  guaranteed burden, the zero-guaranteed (spread None) branch, capped-Group
  top-count cost selection, and the item-cost table
- Positive-arm grades: STRONG/ADEQUATE bands pinned on well-designed fixtures
  so a band-constant regression cannot silently flip good instruments to weak
- Report shape and determinism: every dimension carries the same envelope and
  two runs over the same file return identical reports
- Undecided verdicts (#2832): a withheld or cut-short model grades D3, D7 and
  D8 not_applicable with the cause as reason, and an item a per-check timeout
  left undecided (its reachability or its postcondition) is left out of their
  counts and offenders, a dimension whose every item is undecided says so,
  and a decided model's report carries none of it

These unit tests build real ValidationProcessor pipelines over small synthetic
fixtures (tests/fixtures/quality_*.qml), so the metrics are exercised against
genuine StaticBuilder/QMLTopology/ItemClassifier artifacts rather than mocks —
the scorecard is a derivation over those artifacts, and mocking them would
test nothing.
"""

import unittest
from pathlib import Path

import pytest
from askalot_qml.core.qml_loader import QMLLoader
from askalot_qml.core.quality_metrics import (
    GRADE_ADEQUATE,
    GRADE_NA,
    GRADE_STRONG,
    GRADE_WEAK,
    REASON_ALL_UNDECIDED,
    REASON_CHECKS_CUT_SHORT,
    REASON_CHECKS_WITHHELD,
    REASON_ORDER_CONFLICT,
    UNGRADED_REASON_SENTENCES,
    _item_cost,
    _quality_gate_density,
)
from askalot_qml.core.validation_processor import ValidationProcessor
from askalot_qml.models.qml_state import QMLState

FIXTURES_DIR = Path(__file__).parent.parent.parent / "fixtures"

EXPECTED_DIMENSIONS = {
    "instrument_economy": "D2",
    "quality_gate_density": "D3",
    "verification_coverage": "D4",
    "structural_complexity": "D5",
    "order_coherence": "D6",
    "path_diversity": "D7",
    "burden_balance": "D8",
}


def quality_report(filename: str) -> dict:
    """Load a QML fixture, run the validation pipeline, return the scorecard."""
    loader = QMLLoader(schema_path=None)
    data = loader.load_from_path(str(FIXTURES_DIR / filename))
    processor = ValidationProcessor(QMLState(data))
    return processor.get_quality_report()


@pytest.mark.unit
class TestReportShape(unittest.TestCase):
    """Envelope contract: dimension set, per-dimension keys, determinism."""

    def test_all_dimensions_present_with_envelope(self):
        report = quality_report("quality_zero_branching.qml")
        self.assertEqual(set(report["dimensions"]), set(EXPECTED_DIMENSIONS))
        for name, dim_id in EXPECTED_DIMENSIONS.items():
            dim = report["dimensions"][name]
            self.assertEqual(dim["id"], dim_id)
            self.assertIn(dim["grade"], ("strong", "adequate", "weak", "not_applicable"))
            self.assertIsInstance(dim["metrics"], dict)
            self.assertIsInstance(dim["offenders"], list)
            self.assertIsInstance(dim["truncated"], bool)
        self.assertEqual(report["item_count"], 4)
        self.assertIsInstance(report["notes"], list)

    def test_determinism_same_file_same_report(self):
        # AE6: no LLM, no randomness — two independent pipelines over the same
        # file must produce byte-identical reports.
        self.assertEqual(
            quality_report("quality_roster_burden.qml"),
            quality_report("quality_roster_burden.qml"),
        )


@pytest.mark.unit
class TestOrderCoherence(unittest.TestCase):
    """D6: file order vs the dependency order (stable Kahn over what each
    condition waits for)."""

    def test_inverted_authoring_detected(self):
        report = quality_report("quality_inverted_order.qml")
        dim = report["dimensions"]["order_coherence"]
        self.assertGreater(dim["metrics"]["inversions"], 0)
        self.assertNotEqual(dim["grade"], GRADE_STRONG)
        offender_ids = {o["item_id"] for o in dim["offenders"]}
        # Both the displaced gate and the displaced dependent appear.
        self.assertIn("q_detail", offender_ids)
        self.assertIn("q_gate", offender_ids)
        self.assertTrue(all(o["detail"].startswith("written at position ") for o in dim["offenders"]))
        self.assertTrue(all(", its conditions need position " in o["detail"] for o in dim["offenders"]))

    def test_a_cyclic_questionnaire_is_not_graded(self):
        report = quality_report("defect_cycle.qml")
        dim = report["dimensions"]["order_coherence"]
        self.assertEqual(dim["grade"], GRADE_NA)
        self.assertIsNone(dim["metrics"]["inversions"])
        self.assertTrue(any("(D6) is not graded" in note for note in report["notes"]))

    def test_consistent_order_zero_inversions(self):
        # branching_flow.qml authors gates before their dependents, so the
        # stable sort reproduces the file order exactly.
        report = quality_report("branching_flow.qml")
        dim = report["dimensions"]["order_coherence"]
        self.assertEqual(dim["metrics"]["inversions"], 0)
        self.assertEqual(dim["grade"], GRADE_STRONG)
        self.assertEqual(dim["offenders"], [])


@pytest.mark.unit
class TestComplexityAndDiversity(unittest.TestCase):
    """D5 decision density and D7 path diversity on the branching extremes."""

    def test_zero_branching_grades_weak(self):
        report = quality_report("quality_zero_branching.qml")
        complexity = report["dimensions"]["structural_complexity"]
        diversity = report["dimensions"]["path_diversity"]
        self.assertEqual(complexity["metrics"]["decision_points"], 0)
        self.assertEqual(complexity["grade"], GRADE_WEAK)
        self.assertEqual(diversity["metrics"]["conditional_share"], 0.0)
        self.assertEqual(diversity["metrics"]["gate_source_count"], 0)
        self.assertEqual(diversity["grade"], GRADE_WEAK)

    def test_branching_flow_has_diversity_and_gate_sources(self):
        report = quality_report("branching_flow.qml")
        diversity = report["dimensions"]["path_diversity"]
        self.assertGreater(diversity["metrics"]["conditional_share"], 0.0)
        self.assertGreaterEqual(diversity["metrics"]["gate_source_count"], 1)
        # Pin the positive-arm band, not just "not weak" — a band-constant
        # regression must fail here.
        self.assertEqual(diversity["grade"], GRADE_STRONG)
        complexity = report["dimensions"]["structural_complexity"]
        self.assertGreater(complexity["metrics"]["decision_points"], 0)
        self.assertGreaterEqual(complexity["metrics"]["dependency_depth"], 2)
        self.assertEqual(complexity["grade"], GRADE_STRONG)


@pytest.mark.unit
class TestQualityGateDensity(unittest.TestCase):
    """D3: CONSTRAINING coverage over the items that can carry a bound."""

    def test_tautology_and_duplicate_bound_not_constraining(self):
        report = quality_report("quality_tautology_only.qml")
        dim = report["dimensions"]["quality_gate_density"]
        # AE2: the file validates (no errors) yet carries zero real gates.
        self.assertEqual(dim["metrics"]["bounded_items"], 0)
        self.assertEqual(dim["grade"], GRADE_WEAK)
        details = " ".join(o["detail"] for o in dim["offenders"])
        self.assertIn("TAUTOLOGICAL", details)
        self.assertIn("min/max", details)
        self.assertGreaterEqual(dim["metrics"]["duplicate_input_bounds"], 1)

    def test_bound_coverage_is_over_gateable_items_only(self):
        # The positive arm of the bands: 2 of 4 numeric inputs bounded is 0.5,
        # well clear of the strong floor. The eight choice items alongside them
        # are not gateable and must not appear in either side of the rate.
        report = quality_report("quality_bound_coverage.qml")
        dim = report["dimensions"]["quality_gate_density"]
        metrics = dim["metrics"]
        self.assertEqual(metrics["items_total"], 12)
        self.assertEqual(metrics["gateable_items"], 4)
        self.assertEqual(metrics["bounded_items"], 2)
        self.assertEqual(metrics["bound_coverage"], 0.5)
        self.assertEqual(dim["grade"], GRADE_STRONG)

    def test_consistency_gate_on_a_choice_item_is_reported_not_counted(self):
        # A CONSTRAINING postcondition tying one choice item to another is a
        # real rule and is surfaced — but folding it into the coverage rate
        # would credit the author for gating an item whose label set already
        # pins it, and would make the rate depend on how many choice items the
        # instrument happens to have.
        dim = quality_report("quality_bound_coverage.qml")["dimensions"][
            "quality_gate_density"
        ]
        self.assertEqual(dim["metrics"]["consistency_gates"], 1)
        self.assertEqual(dim["metrics"]["postcondition_invariants"]["CONSTRAINING"], 3)
        # Three constraining postconditions, but only two are bounds.
        self.assertEqual(dim["metrics"]["bounded_items"], 2)

    def test_unbounded_numeric_inputs_are_named_as_offenders(self):
        dim = quality_report("quality_bound_coverage.qml")["dimensions"][
            "quality_gate_density"
        ]
        unbounded = {
            o["item_id"]
            for o in dim["offenders"]
            if "no constraining postcondition" in o["detail"]
        }
        self.assertEqual(unbounded, {"q_household_size", "q_satisfaction"})

    def test_no_numeric_inputs_grades_not_applicable(self):
        # A questionnaire answered entirely by choosing was never asked to
        # bound anything. Under the old all-items denominator it took a `weak`
        # it could not escape by any amount of good authoring (#528).
        dim = quality_report("classification.qml")["dimensions"]["quality_gate_density"]
        self.assertEqual(dim["metrics"]["gateable_items"], 0)
        self.assertEqual(dim["grade"], GRADE_NA)
        self.assertIn("numeric", dim["metrics"]["reason"])
        # The gate it does carry is still reported rather than lost.
        self.assertGreaterEqual(dim["metrics"]["consistency_gates"], 1)

    def test_grade_does_not_move_when_the_instrument_only_gets_longer(self):
        """The #528 property, asserted directly rather than via a fixture pair.

        The old rule divided by every item, so appending choice items — which
        can carry no bound — drove the grade down until `adequate` was
        unreachable on a long instrument. Same gateable population, same
        grade, whatever the length.
        """
        gateable = [
            {"id": f"q_num{i}", "input": {"control": "Editbox"}} for i in range(4)
        ]
        bounded = {"postcondition": {"invariant": "CONSTRAINING"}}
        unbounded = {"postcondition": {"invariant": "NONE"}}

        def report_at(choice_count: int) -> dict:
            items = gateable + [
                {"id": f"q_pad{i}", "input": {"control": "Radio"}}
                for i in range(choice_count)
            ]
            classifications = {
                "q_num0": bounded,
                "q_num1": bounded,
                "q_num2": unbounded,
                "q_num3": unbounded,
            }
            classifications.update(
                {f"q_pad{i}": unbounded for i in range(choice_count)}
            )
            return _quality_gate_density(items, classifications, [])

        short, long = report_at(0), report_at(400)
        self.assertEqual(short["metrics"]["bound_coverage"], 0.5)
        self.assertEqual(long["metrics"]["bound_coverage"], 0.5)
        self.assertEqual(short["grade"], long["grade"])
        self.assertEqual(long["grade"], GRADE_STRONG)
        # The old denominator is what changed: 2/404 would have been weak.
        self.assertEqual(long["metrics"]["items_total"], 404)


@pytest.mark.unit
class TestInstrumentEconomy(unittest.TestCase):
    """D2: dead-weight variables via the shared hygiene-issue policy."""

    def test_dead_weight_variables_counted(self):
        report = quality_report("quality_tautology_only.qml")
        dim = report["dimensions"]["instrument_economy"]
        # unused_var (write-only) and alias_val (pass-through) are both dead
        # weight out of two censused variables.
        self.assertEqual(dim["metrics"]["total_variables"], 2)
        self.assertEqual(dim["metrics"]["dead_weight_variables"], 2)
        self.assertEqual(dim["grade"], GRADE_WEAK)

    def test_live_variable_grades_strong(self):
        # branching_flow's `score` is a self-accumulating live variable — zero
        # dead weight must pin the STRONG arm.
        report = quality_report("branching_flow.qml")
        dim = report["dimensions"]["instrument_economy"]
        self.assertEqual(dim["metrics"]["dead_weight_variables"], 0)
        self.assertEqual(dim["grade"], GRADE_STRONG)

    def test_no_variables_is_not_applicable(self):
        report = quality_report("quality_zero_branching.qml")
        dim = report["dimensions"]["instrument_economy"]
        self.assertEqual(dim["grade"], GRADE_NA)
        self.assertEqual(dim["metrics"]["total_variables"], 0)


@pytest.mark.unit
class TestVerificationCoverage(unittest.TestCase):
    """D4: runtime-degraded predicates lower the verified share."""

    def test_subscript_fallback_counts_as_degraded(self):
        report = quality_report("quality_subscript_degraded.qml")
        dim = report["dimensions"]["verification_coverage"]
        # AE4: one of two precondition predicates fell back to runtime.
        self.assertGreaterEqual(dim["metrics"]["degraded_predicates"], 1)
        self.assertLess(dim["metrics"]["coverage_share"], 1.0)
        offender_ids = {o["item_id"] for o in dim["offenders"]}
        self.assertIn("q_degraded", offender_ids)

    def test_fully_lowered_file_has_full_coverage(self):
        report = quality_report("branching_flow.qml")
        dim = report["dimensions"]["verification_coverage"]
        self.assertEqual(dim["metrics"]["degraded_predicates"], 0)
        self.assertEqual(dim["metrics"]["coverage_share"], 1.0)
        self.assertEqual(dim["grade"], GRADE_STRONG)


@pytest.mark.unit
class TestBurdenBalance(unittest.TestCase):
    """D8: cost-weighted burden bounds with construct-aware multipliers."""

    def test_roster_widens_worst_case(self):
        report = quality_report("quality_roster_burden.qml")
        dim = report["dimensions"]["burden_balance"]
        metrics = dim["metrics"]
        # Guaranteed: only q_vehicles (the Textarea is CONDITIONAL, roster
        # items can run zero iterations).
        self.assertEqual(metrics["guaranteed_burden"], 1.0)
        # Worst case: q_vehicles (1) + Textarea (3) + 2 roster items x 3 labels (6).
        self.assertEqual(metrics["worst_case_burden"], 10.0)
        self.assertEqual(metrics["burden_spread_ratio"], 10.0)
        self.assertEqual(dim["grade"], GRADE_WEAK)

    def test_zero_guaranteed_burden_spread_is_none(self):
        # Everything inside a Roster: zero iterations possible, so nothing is
        # guaranteed — spread must be None (never a ZeroDivisionError) and the
        # grade falls to the adequate-by-fiat branch.
        report = quality_report("quality_all_conditional.qml")
        dim = report["dimensions"]["burden_balance"]
        self.assertEqual(dim["metrics"]["guaranteed_burden"], 0.0)
        self.assertIsNone(dim["metrics"]["burden_spread_ratio"])
        self.assertEqual(dim["grade"], GRADE_ADEQUATE)

    def test_capped_group_takes_top_count_costs(self):
        # count: 2 over {Textarea(3), Radio(1), Radio(1)} — worst case must sum
        # the two costliest members (4), not all three (5), plus the ALWAYS
        # consent item (1).
        report = quality_report("quality_capped_group.qml")
        dim = report["dimensions"]["burden_balance"]
        self.assertEqual(dim["metrics"]["guaranteed_burden"], 1.0)
        self.assertEqual(dim["metrics"]["worst_case_burden"], 5.0)

    def test_item_cost_table(self):
        self.assertEqual(_item_cost({"kind": "Comment"}), 0.0)
        self.assertEqual(
            _item_cost({"kind": "Question", "input": {"control": "Textarea"}}), 3.0
        )
        self.assertEqual(
            _item_cost({"kind": "Question", "input": {"control": "Radio"}}), 1.0
        )
        # Matrix rows live under the top-level `rows` key (schema-required for
        # MatrixQuestion) — `questions` belongs to QuestionGroup and must not
        # be what the cost table reads.
        self.assertEqual(
            _item_cost({"kind": "MatrixQuestion", "rows": ["r1", "r2", "r3"]}), 3.0
        )
        self.assertEqual(
            _item_cost({"kind": "MatrixQuestion", "questions": [{}, {}, {}]}), 1.0
        )


#: Two Editboxes; ``kids`` is asked only of adults and carries a real bound.
#: Decided, D3 grades it bound and D7 conditional; every check withheld, the
#: classifier's defaults would read both postconditions CONSTRAINING and both
#: items CONDITIONAL.
_BOUNDED_EDITBOXES_QML = """
qmlVersion: "2.9"
questionnaire:
  title: Scorecard over undecided checks
  blocks:
    - id: b
      title: B
      items:
        - id: age
          kind: Question
          title: Age?
          input: {control: Editbox, min: 0, max: 120}
          postcondition:
            - predicate: age.outcome >= 0
              hint: Checked
        - id: kids
          kind: Question
          title: Children?
          precondition:
            - predicate: age.outcome >= 18
          input: {control: Editbox, min: 0, max: 20}
          postcondition:
            - predicate: kids.outcome <= 10
              hint: At most ten
"""

#: Two factoring problems (1000036000099 = 1000003 x 1000033) the per-check
#: timeout leaves undecided (#2561): ``r``'s gate (its reachability) and
#: ``q_b``'s postcondition (whether it always holds), on a numeric input. ``q_a``
#: decides.
_NONLINEAR_GATE_QML = """
qmlVersion: "2.9"
questionnaire:
  title: Solver budget
  blocks:
    - id: main
      kind: Group
      items:
        - id: q_a
          kind: Question
          title: First factor
          input: {control: Editbox, min: 2, max: 3000000}
        - id: q_b
          kind: Question
          title: Second factor
          input: {control: Editbox, min: 2, max: 3000000}
          postcondition:
            - predicate: q_a.outcome is None or q_b.outcome is None or q_a.outcome * q_b.outcome != 1000036000099
              hint: Not that product
        - id: r
          kind: Question
          title: Shown when the product matches
          precondition:
            - predicate: q_a.outcome * q_b.outcome == 1000036000099
          input: {control: Switch}
"""

_CLASSIFICATION_DIMENSIONS = ("quality_gate_density", "path_diversity", "burden_balance")


def _report_of(content: str) -> dict:
    """The scorecard of QML text, through the real validation pipeline."""
    data = QMLLoader(schema_path=None).load_from_string(content)
    return ValidationProcessor(QMLState(data)).get_quality_report()


@pytest.mark.unit
class TestUndecidedVerdictsAreNotGraded:
    """#2832: a check the solver budget left open claims nothing, so the
    classification-based dimensions never grade the classifier's defaults."""

    def test_a_decided_model_is_graded_as_before(self):
        report = _report_of(_BOUNDED_EDITBOXES_QML)

        dimensions = report["dimensions"]
        assert dimensions["quality_gate_density"]["metrics"]["postcondition_invariants"] == {
            "TAUTOLOGICAL": 1,
            "CONSTRAINING": 1,
        }
        assert dimensions["path_diversity"]["metrics"]["reachability_statuses"] == {
            "ALWAYS": 1,
            "CONDITIONAL": 1,
        }
        for name in _CLASSIFICATION_DIMENSIONS:
            assert "undecided_items" not in dimensions[name]["metrics"]
            assert "reason" not in dimensions[name]["metrics"]
        assert report["notes"] == []

    def test_a_withheld_model_grades_its_classification_dimensions_not_applicable(self, monkeypatch):
        # The builder withholds every check when its model was lowered out of
        # the walk's order (#2829); forced here through that same guard.
        from askalot_qml.z3.static_builder import StaticBuilder

        monkeypatch.setattr(StaticBuilder, "_lowered_out_of_walk_order", lambda self: True)
        report = _report_of(_BOUNDED_EDITBOXES_QML)

        for name in _CLASSIFICATION_DIMENSIONS:
            dimension = report["dimensions"][name]
            assert dimension["grade"] == GRADE_NA, (name, dimension)
            assert dimension["metrics"] == {"reason": REASON_CHECKS_WITHHELD}
            assert dimension["offenders"] == []
        assert REASON_CHECKS_WITHHELD in UNGRADED_REASON_SENTENCES
        assert any(REASON_CHECKS_WITHHELD in note for note in report["notes"])
        # Dimensions read off the text, not off verdicts, are still graded.
        assert report["dimensions"]["structural_complexity"]["grade"] != GRADE_NA

    def test_a_file_order_conflict_grades_its_classification_dimensions_not_applicable(self):
        # A condition written before what it reads: the walk reads that
        # answer as not given yet, so the model claims nothing.
        report = quality_report("quality_inverted_order.qml")

        for name in _CLASSIFICATION_DIMENSIONS:
            dimension = report["dimensions"][name]
            assert dimension["grade"] == GRADE_NA, (name, dimension)
            assert dimension["metrics"] == {"reason": REASON_ORDER_CONFLICT}
        assert REASON_ORDER_CONFLICT in UNGRADED_REASON_SENTENCES

    def test_a_model_cut_short_grades_its_classification_dimensions_not_applicable(self, monkeypatch):
        from askalot_qml.z3 import solver_budget

        # Work that is used up by the first check: nothing is decided.
        monkeypatch.setattr(solver_budget, "TOTAL_WORK", 1)
        report = _report_of(_BOUNDED_EDITBOXES_QML)

        for name in _CLASSIFICATION_DIMENSIONS:
            dimension = report["dimensions"][name]
            assert dimension["grade"] == GRADE_NA, (name, dimension)
            assert dimension["metrics"] == {"reason": REASON_CHECKS_CUT_SHORT}
        assert str(UNGRADED_REASON_SENTENCES[REASON_CHECKS_CUT_SHORT]) == "Not graded: the logic check did not finish."
        # The limit is not only one of time, and a stored report keeps the reason.
        assert REASON_CHECKS_CUT_SHORT == "the logic check did not finish"
        # A report stored under the reason's former wording reads as the same sentence.
        stored = "the logic check ran out of its time budget"
        assert UNGRADED_REASON_SENTENCES[stored] == UNGRADED_REASON_SENTENCES[REASON_CHECKS_CUT_SHORT]

    def test_an_item_whose_check_is_undecided_is_left_out_of_the_counts(self, monkeypatch):
        from askalot_qml.z3 import solver_budget

        monkeypatch.setattr(solver_budget, "SECOND_SECONDS", 0.3)
        report = _report_of(_NONLINEAR_GATE_QML)

        diversity = report["dimensions"]["path_diversity"]["metrics"]
        # ``r`` would read CONDITIONAL by default and make the flow look
        # tailored; only the decided item is counted.
        assert diversity["reachability_statuses"] == {"ALWAYS": 1}
        assert diversity["items_total"] == 1
        assert diversity["conditional_share"] == 0.0
        burden = report["dimensions"]["burden_balance"]["metrics"]
        assert burden["items_total"] == 1
        assert burden["worst_case_burden"] == 1.0
        # ``q_b``'s undecided postcondition would read CONSTRAINING and count
        # as a bound; it is left out of the denominator, the counts and the
        # offenders, so the one decided numeric input is unbounded.
        gates = report["dimensions"]["quality_gate_density"]
        assert gates["metrics"]["items_total"] == 1
        assert gates["metrics"]["gateable_items"] == 1
        assert gates["metrics"]["bounded_items"] == 0
        assert gates["metrics"]["local_postconditions"] == 0
        assert gates["metrics"]["relational_postconditions"] == 0
        assert gates["metrics"]["postcondition_invariants"] == {"NONE": 1}
        assert {o["item_id"] for o in gates["offenders"]} == {"q_a"}
        for name in _CLASSIFICATION_DIMENSIONS:
            assert report["dimensions"][name]["metrics"]["undecided_items"] == 2
        assert any(note.endswith("undecided: q_b, r") for note in report["notes"]), report["notes"]

    def test_a_dimension_whose_every_item_is_undecided_says_so(self):
        # The empty set's own reason ("no numeric inputs", "no items") would
        # be false of a questionnaire that has both. The budget's record is
        # written directly here, as the classifier writes it on a timeout,
        # because no small questionnaire times out on every item.
        processor = ValidationProcessor(
            QMLState(QMLLoader(schema_path=None).load_from_string(_BOUNDED_EDITBOXES_QML))
        )
        processor.get_item_classifications()
        budget = processor.engine.static_builder.solver_budget
        budget.undecided.update({"age": ["postcondition"], "kids": ["reachability"]})
        report = processor.get_quality_report()

        for name in _CLASSIFICATION_DIMENSIONS:
            dimension = report["dimensions"][name]
            assert dimension["grade"] == GRADE_NA, (name, dimension)
            assert dimension["metrics"] == {"reason": REASON_ALL_UNDECIDED, "undecided_items": 2}
        assert REASON_ALL_UNDECIDED in UNGRADED_REASON_SENTENCES

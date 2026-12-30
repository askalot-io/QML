#!/usr/bin/env python3
"""Integration tests for the validation hierarchy based on thesis examples.

This test suite verifies the three-level validation hierarchy from the thesis:
1. Per-item validation (ItemClassifier) - W_i = B ∧ P_i ∧ ¬Q_i
2. Global validation (GlobalFormula) - F = B ∧ ∧(P_i ⇒ Q_i)
3. Path-based validation (PathBasedValidator) - A_i = B ∧ ∧{j∈Pred(i)}(P_j ⇒ Q_j)

It also covers U2 frozen-gate reachability (constant propagation into the
reachability base):
- A frozen codeInit variable (initialized, never reassigned) makes a gate on it
  statically decidable: `has_partner == 1` classifies NEVER (unreachable_item
  error), `has_partner == 0` classifies ALWAYS.
- A produced variable (reassigned in a codeBlock) is NOT propagated, so a gate on
  it stays CONDITIONAL — no regression.
- The full base still carries the frozen constant, so a postcondition on a frozen
  variable still fires the INFEASIBLE / globally-false machinery.

And the solver budget (#2561, #2762), which asks in two steps: a linear check is
decided by counted work, with the same answer and the same count under real CPU
load; a nonlinear one goes on to a short second step on the clock, which still
proves an item no answer reaches, and whose copy leaves no work and no trace in
the analysis's own Z3 context; what neither step decides is an
``undecided_check`` warning and no verdict; a first step the clock ends goes on
to the second and is never an answer itself, and that clock counts the solving
thread's processor time and leaves a capped analysis time for second steps; used-up work, and used-up seconds,
which both steps share, block publication (``validation_incomplete``, which says so
when it can depend on load), and so do a level of the hierarchy that fails and a
check no thread can be started to time; a check past a caller's cap answers ``unknown`` unsolved; and
an undecided check never becomes an ``unreachable_item``, INFEASIBLE,
dead-code, unsafe-reference or conflicting-item finding. A gate Z3 itself
leaves undecided is solved once per analysis, in the classifier and in Level 4,
yet recorded for every item behind it, while an ``unknown`` the analysis's end
caused is asked again (#2629).

And Level 4's monotone prefix (#2041): an item's own implication is not in its
accumulated check, the prefix keeps every earlier implication and asserts each
once, and each distinct gate, decided or undecided, is solved once and an
undecided one recorded for every item behind it.

And Level 4's None tests (#3202): an item asked only where an earlier one was
left blank is dead code when that one refuses a blank, and not when it takes
one, may be skipped, is answered or emptied by code or is asked later, behind
a Roster too. And what can only warn: it is asked last, on an allowance of its
own, and what it does not get to is counted in one warning that blocks nothing.

Reference: askalot-io/docs thesis/chapters/comprehensive_validation.tex
"""

import copy
import os
import unittest
from pathlib import Path

import pytest
from askalot_qml.core.flow_processor import FlowProcessor
from askalot_qml.core.publish_gate import evaluate_publish_gate_content
from askalot_qml.core.qml_engine import QMLEngine
from askalot_qml.core.qml_loader import QMLLoader
from askalot_qml.core.validation_processor import ValidationProcessor
from askalot_qml.models.qml_state import SOURCE_RESPONDENT, QMLState
from askalot_qml.z3 import (
    GlobalFormula,
    ItemClassifier,
    PathBasedValidator,
)

# Path to fixture files
FIXTURES_DIR = Path(__file__).parent.parent / "fixtures"


def load_qml_fixture(filename: str) -> QMLState:
    """Load a QML fixture file and return QMLState."""
    loader = QMLLoader(schema_path=None)
    qml_path = FIXTURES_DIR / filename
    data = loader.load_from_path(str(qml_path))
    return QMLState(data)


def create_engine(filename: str) -> QMLEngine:
    """Load a QML fixture and create QMLEngine."""
    state = load_qml_fixture(filename)
    return QMLEngine(state)


@pytest.mark.integration
class TestTheoremLocalInvalidityNotGlobal(unittest.TestCase):
    """
    Theorem 2.2: Local Invalidity Does Not Imply Global Unsatisfiability.

    If SAT(W_i) for some i, it does not follow that UNSAT(F).

    Example: Driving experience survey
    - I_1: age ∈ [0, 120], P_1 = true, Q_1 = true
    - I_2: experience ∈ [0, 100], P_2 = (age >= 16), Q_2 = (exp <= age - 16)

    SAT(W_2) with S_1=20, S_2=10 (10 years at age 20 violates Q_2)
    But SAT(F) with S_1=30, S_2=5 (5 years at age 30 is valid)
    """

    def setUp(self):
        self.engine = create_engine("thesis_driving_experience.qml")

    def test_per_item_not_infeasible(self):
        """Postcondition should not be INFEASIBLE."""
        classifier = ItemClassifier(self.engine.static_builder)
        classifications = classifier.classify_all_items()

        q_exp = classifications.get("q_experience", {})
        postcond = q_exp.get("postcondition", {})

        self.assertNotEqual(
            postcond.get("invariant"),
            "INFEASIBLE",
            "q_experience postcondition should not be INFEASIBLE",
        )

    def test_global_formula_is_sat(self):
        """Global formula F should be SAT despite local constraint violations."""
        global_formula = GlobalFormula(self.engine.static_builder)
        result = global_formula.check()

        self.assertTrue(
            result.satisfiable, "Global formula should be SAT (valid completions exist)"
        )
        self.assertEqual(result.status, "SAT")

    def test_no_dead_code(self):
        """No items should be dead code."""
        validator = PathBasedValidator(self.engine.static_builder, self.engine.topology)
        result = validator.validate()

        self.assertFalse(result.has_dead_code, "No dead code should be detected")
        self.assertEqual(len(result.dead_code_items), 0)


@pytest.mark.integration
class TestTheoremAccumulatedConstraintsUnsatisfiable(unittest.TestCase):
    """
    Theorem 2.3: Accumulated Constraints Can Cause Global Unsatisfiability.

    There exist questionnaires where no item is INFEASIBLE, yet UNSAT(F).

    Example: Conflicting postconditions
    - I_1: rating ∈ [1, 100], P_1 = true, Q_1 = (rating > 50)
    - I_2: confirm ∈ {0, 1}, P_2 = true, Q_2 = (rating < 30)

    Per-item: Both are CONSTRAINING (not INFEASIBLE)
    Global: UNSAT(F) - no rating satisfies both > 50 AND < 30
    """

    def setUp(self):
        self.engine = create_engine("thesis_conflicting_postconditions.qml")

    def test_per_item_not_infeasible(self):
        """Neither item should be INFEASIBLE when checked independently."""
        classifier = ItemClassifier(self.engine.static_builder)
        classifications = classifier.classify_all_items()

        for item_id, classification in classifications.items():
            postcond = classification.get("postcondition", {})
            invariant = postcond.get("invariant", "UNKNOWN")

            self.assertNotEqual(
                invariant,
                "INFEASIBLE",
                f"{item_id} should not be INFEASIBLE when checked independently",
            )

    def test_global_formula_is_unsat(self):
        """Global formula F should be UNSAT due to conflicting postconditions."""
        global_formula = GlobalFormula(self.engine.static_builder)
        result = global_formula.check()

        self.assertFalse(
            result.satisfiable, "Global formula should be UNSAT (accumulated constraints conflict)"
        )
        self.assertEqual(result.status, "UNSAT")


@pytest.mark.integration
class TestTheoremGlobalNotSufficient(unittest.TestCase):
    """
    Theorem 2.5: Global Validity Does Not Guarantee All Items Reachable.

    There exist questionnaires where SAT(F) but some item is unreachable.

    Example: Dead code simple
    - I_1: rating ∈ [1, 100], P_1 = true, Q_1 = (rating > 80)
    - I_2: feedback ∈ {0, 1}, P_2 = (rating < 50), Q_2 = true

    Per-item: P_2 is CONDITIONAL (reachable for rating < 50)
    Global: SAT(F) with rating = 90 (implication P_2 => Q_2 vacuously true)
    Path-based: I_2 is DEAD CODE (rating > 80 AND rating < 50 is UNSAT)
    """

    def setUp(self):
        self.engine = create_engine("thesis_dead_code_simple.qml")

    def test_precondition_is_conditional(self):
        """q_feedback precondition should be CONDITIONAL (not NEVER)."""
        classifier = ItemClassifier(self.engine.static_builder)
        classifications = classifier.classify_all_items()

        q_feedback = classifications.get("q_feedback", {})
        precond = q_feedback.get("precondition", {})

        self.assertEqual(
            precond.get("status"),
            "CONDITIONAL",
            "q_feedback precondition should be CONDITIONAL per-item",
        )

    def test_global_formula_is_sat(self):
        """Global formula F should be SAT (vacuous truth of implication)."""
        global_formula = GlobalFormula(self.engine.static_builder)
        result = global_formula.check()

        self.assertTrue(
            result.satisfiable, "Global formula should be SAT (implication is vacuously true)"
        )

    def test_dead_code_detected(self):
        """q_feedback should be detected as dead code."""
        validator = PathBasedValidator(self.engine.static_builder, self.engine.topology)
        result = validator.validate()

        self.assertTrue(result.has_dead_code, "Dead code should be detected")
        self.assertIn(
            "q_feedback", result.dead_code_items, "q_feedback should be identified as dead code"
        )

    def test_dead_code_item_details(self):
        """Verify dead code item has correct classification details."""
        validator = PathBasedValidator(self.engine.static_builder, self.engine.topology)
        result = validator.validate()

        q_feedback_result = result.item_results.get("q_feedback")
        self.assertIsNotNone(q_feedback_result)

        # Should be CONDITIONAL per-item but not accumulated-reachable
        self.assertEqual(q_feedback_result.per_item_status, "CONDITIONAL")
        self.assertFalse(q_feedback_result.accumulated_reachable)
        self.assertTrue(q_feedback_result.is_dead_code)


@pytest.mark.integration
class TestAccumulatedReachabilityExample(unittest.TestCase):
    """
    Accumulated Reachability — sibling-mediated dead code (icai2026 ex:income).

    Example: Income survey where a tax-bracket postcondition smuggles a lower
    bound on income through an always-present sibling, killing a low-income branch.
    - I_1: income ∈ [0, 1M], P_1 = true, Q_1 = true
    - I_2: tax_bracket ∈ {1,2,3}, P_2 = true, Q_2 = (income >= tax_bracket * 10000)
    - I_3: low_income_assist ∈ {0,1}, P_3 = (income < 10000), Q_3 = true

    Dependency: I_1 → I_2 (Q_2 references income) and I_1 → I_3 (P_3 references
    income). I_2 and I_3 are independent siblings (no edge between them); stable
    topological order is I_1, I_2, I_3.

    Pred(3) = {1, 2} — every item earlier in the topological order. I_2 is
    always-present, so Q_2 is enforced on every execution reaching I_3.

    A_3 = B ∧ (true => true) ∧ (true => income >= tax_bracket * 10000)
    A_3 ∧ P_3 = B ∧ (income >= tax_bracket * 10000) ∧ (income < 10000) = UNSAT
    (since tax_bracket >= 1, income is forced >= 10000)

    I_3 is dead code despite being CONDITIONAL per-item.
    """

    def setUp(self):
        self.engine = create_engine("thesis_dead_code_income.qml")

    def test_topological_order(self):
        """Verify correct topological order."""
        topo_order = self.engine.get_topological_order()
        self.assertIsNotNone(topo_order)

        # q_income should come before q_low_income_assist (dependency)
        if "q_income" in topo_order and "q_low_income_assist" in topo_order:
            income_idx = topo_order.index("q_income")
            assist_idx = topo_order.index("q_low_income_assist")
            self.assertLess(
                income_idx,
                assist_idx,
                "q_income should come before q_low_income_assist in topological order",
            )

    def test_per_item_conditional(self):
        """q_low_income_assist precondition should be CONDITIONAL."""
        classifier = ItemClassifier(self.engine.static_builder)
        classifications = classifier.classify_all_items()

        q_assist = classifications.get("q_low_income_assist", {})
        precond = q_assist.get("precondition", {})

        self.assertEqual(
            precond.get("status"),
            "CONDITIONAL",
            "q_low_income_assist precondition should be CONDITIONAL per-item",
        )

    def test_global_formula_is_sat(self):
        """Global formula should be SAT."""
        global_formula = GlobalFormula(self.engine.static_builder)
        result = global_formula.check()

        self.assertTrue(result.satisfiable, "Global formula should be SAT")

    def test_dead_code_detected(self):
        """q_low_income_assist should be detected as dead code."""
        validator = PathBasedValidator(self.engine.static_builder, self.engine.topology)
        result = validator.validate()

        self.assertTrue(result.has_dead_code, "Dead code should be detected")
        self.assertIn(
            "q_low_income_assist",
            result.dead_code_items,
            "q_low_income_assist should be identified as dead code",
        )

    def test_always_present_sibling_not_dead_code(self):
        """q_tax_bracket is always-present (P_2 = true), so it is never dead code."""
        validator = PathBasedValidator(self.engine.static_builder, self.engine.topology)
        result = validator.validate()

        self.assertNotIn(
            "q_tax_bracket",
            result.dead_code_items,
            "q_tax_bracket is always-present and cannot be dead code",
        )

    def test_predecessor_relationship(self):
        """Verify Pred(3) includes every earlier item, not only data-flow ancestors."""
        validator = PathBasedValidator(self.engine.static_builder, self.engine.topology)
        result = validator.validate()

        q_assist_result = result.item_results.get("q_low_income_assist")
        self.assertIsNotNone(q_assist_result)

        # Both earlier items are predecessors: q_income (a data-flow ancestor) and
        # q_tax_bracket (a sibling whose postcondition makes q_low_income_assist
        # dead). The latter is the crux of sibling-mediated dead-code detection.
        self.assertIn(
            "q_income",
            q_assist_result.predecessors,
            "q_income should be a predecessor of q_low_income_assist",
        )
        self.assertIn(
            "q_tax_bracket",
            q_assist_result.predecessors,
            "q_tax_bracket should be a predecessor of q_low_income_assist",
        )


@pytest.mark.integration
class TestValidationHierarchyRelationships(unittest.TestCase):
    """
    Tests for the relationships between validation levels.

    From the thesis:
    - Per-item passes → Global passes (Theorem: Soundness)
    - Global fails → Path-based fails (Theorem: Global Necessary)
    - Global passes ↛ All paths valid (Theorem: Global Not Sufficient)
    """

    def test_soundness_all_tautological(self):
        """
        Soundness: If all W_i are UNSAT (all TAUTOLOGICAL), then SAT(F).

        Use basic.qml which has no postconditions (all TAUTOLOGICAL/NONE).
        """
        engine = create_engine("basic.qml")

        classifier = ItemClassifier(engine.static_builder)
        classifications = classifier.classify_all_items()

        # All items should have TAUTOLOGICAL or NONE postconditions
        all_safe = True
        for _item_id, classification in classifications.items():
            postcond = classification.get("postcondition", {})
            invariant = postcond.get("invariant", "UNKNOWN")
            if invariant not in ("TAUTOLOGICAL", "NONE"):
                all_safe = False
                break

        if all_safe:
            # Then global should be SAT (by Soundness theorem)
            global_formula = GlobalFormula(engine.static_builder)
            result = global_formula.check()

            self.assertTrue(
                result.satisfiable,
                "If all postconditions are TAUTOLOGICAL/NONE, global should be SAT",
            )

    def test_global_necessary_for_paths(self):
        """
        Global Necessary: If UNSAT(F), then no execution path is valid.

        Use conflicting_postconditions which has UNSAT(F).
        """
        engine = create_engine("thesis_conflicting_postconditions.qml")

        global_formula = GlobalFormula(engine.static_builder)
        global_result = global_formula.check()

        # If global is UNSAT, path-based should also find issues
        if not global_result.satisfiable:
            validator = PathBasedValidator(engine.static_builder, engine.topology)
            validator.validate()

            # When global is UNSAT, all items effectively become problematic
            # The path-based validator may detect this as dead code or other issues
            # At minimum, the questionnaire is not completable
            self.assertEqual(global_result.status, "UNSAT", "Global formula should be UNSAT")


@pytest.mark.integration
class TestFrozenGateReachability(unittest.TestCase):
    """U2: constant propagation of frozen codeInit variables into the
    reachability base (R10, AE4).

    A frozen variable — initialized in codeInit and never reassigned by any
    codeBlock — holds its initializer constant for the whole run. Its SSA
    constant constraint now contributes to the base the ItemClassifier's
    precondition-reachability check uses, so gates on it decide statically
    (NEVER / ALWAYS) instead of treating the variable as a free symbol
    (CONDITIONAL). Postcondition and global checks keep using the full base
    unchanged.
    """

    def _classifications(self, filename: str) -> dict:
        engine = create_engine(filename)
        return ItemClassifier(engine.static_builder).classify_all_items()

    def test_frozen_gate_equal_one_is_never(self):
        """AE4: `has_partner == 1` on a frozen `has_partner = 0` → NEVER."""
        classifications = self._classifications("lint_frozen_gate.qml")
        status = classifications["q_partner_age"]["precondition"]["status"]
        self.assertEqual(
            status,
            "NEVER",
            "A gate on frozen `has_partner == 1` must classify NEVER (dead code), "
            "not CONDITIONAL as a domain-only base would report.",
        )

    def test_frozen_gate_emits_unreachable_item_error(self):
        """AE4: the NEVER item surfaces the downstream unreachable_item ERROR, and
        (#169) the frozen variable ALSO surfaces its root cause.

        `has_partner = 0` is frozen and read by two gates — `has_partner == 1`
        (q_partner_age → NEVER) and `has_partner == 0` (q_living_alone → ALWAYS).
        The fixture therefore yields exactly two errors: the unreachable_item
        symptom on q_partner_age plus a single frozen_variable root-cause error
        naming `has_partner` and both gated locations (grouped, not replaced), and
        nothing incidental.
        """
        state = load_qml_fixture("lint_frozen_gate.qml")
        issues = ValidationProcessor(state).to_issues()
        unreachable = [
            i
            for i in issues
            if i["type"] == "unreachable_item" and i["item_id"] == "q_partner_age"
        ]
        self.assertEqual(
            len(unreachable),
            1,
            f"expected one unreachable_item error on q_partner_age, got {issues}",
        )
        self.assertEqual(unreachable[0]["severity"], "error")

        errors = [i for i in issues if i["severity"] == "error"]
        self.assertEqual(
            sorted(i["type"] for i in errors),
            ["frozen_variable", "unreachable_item"],
            f"frozen-gate fixture must yield the unreachable_item symptom plus the "
            f"frozen_variable root cause, got {errors}",
        )
        frozen = [i for i in errors if i["type"] == "frozen_variable"]
        self.assertEqual(len(frozen), 1, f"expected one frozen_variable error, got {frozen}")
        self.assertIn("has_partner", frozen[0]["message"])
        # Both gated locations are named so the fixer sees the full blast radius.
        self.assertIn("q_partner_age", frozen[0]["message"])
        self.assertIn("q_living_alone", frozen[0]["message"])

    def test_frozen_gate_equal_zero_is_always(self):
        """`has_partner == 0` on a frozen `has_partner = 0` → ALWAYS (so no
        unreachable_item; the frozen_variable root-cause lint fires separately —
        see test_frozen_gate_emits_unreachable_item_error)."""
        classifications = self._classifications("lint_frozen_gate.qml")
        status = classifications["q_living_alone"]["precondition"]["status"]
        self.assertEqual(
            status,
            "ALWAYS",
            "A gate on frozen `has_partner == 0` must classify ALWAYS — the "
            "constant satisfies it on every run.",
        )

    def test_produced_variable_gate_stays_conditional(self):
        """No regression: a gate on a codeBlock-produced variable stays
        CONDITIONAL. `scoring.qml`'s `risk_level` is initialized in codeInit but
        reassigned by three item codeBlocks, so it is NOT frozen — its
        initializer is not propagated and `q_result` (gated `risk_level >= 0`)
        keeps its CONDITIONAL classification under the domain-only base."""
        classifications = self._classifications("scoring.qml")
        status = classifications["q_result"]["precondition"]["status"]
        self.assertEqual(
            status,
            "CONDITIONAL",
            "A produced (reassigned) variable must not be constant-propagated; "
            "its gated item stays CONDITIONAL.",
        )

    def test_frozen_postcondition_infeasible_full_base_unchanged(self):
        """Full-base semantics unchanged: a postcondition on a frozen variable
        still fires the existing INFEASIBLE / globally-false machinery.

        The frozen constant lives in ``codeblock_constraints`` (hence the full
        base) — only the reachability base additionally carries a copy.
        An item reachable by a satisfiable outcome gate whose postcondition
        asserts `has_partner == 1` (impossible for the frozen `has_partner = 0`)
        must classify INFEASIBLE and flag q_globally_false."""
        state = QMLState(
            {
                "title": "Frozen Postcondition",
                "codeInit": "has_partner = 0",
                "blocks": [{"id": "b1", "kind": "Group", "title": "B"}],
                "items": [
                    {
                        "id": "q_income",
                        "blockId": "b1",
                        "kind": "Question",
                        "title": "Household income bracket?",
                        "input": {"control": "Editbox", "min": 0, "max": 100},
                        "postcondition": [
                            {
                                "predicate": "has_partner == 1",
                                "hint": "impossible for a frozen has_partner = 0",
                            }
                        ],
                    }
                ],
            }
        )
        engine = QMLEngine(state)
        classification = ItemClassifier(engine.static_builder).classify_all_items()["q_income"]

        # Reachable (ALWAYS) — the item itself is not gated away...
        self.assertEqual(classification["precondition"]["status"], "ALWAYS")
        # ...yet its postcondition can never hold under the frozen constant.
        self.assertEqual(classification["postcondition"]["invariant"], "INFEASIBLE")
        self.assertTrue(classification["postcondition"]["global"]["q_globally_false"])

    def test_item_outcome_gates_unchanged(self):
        """Scenario 5: fixtures whose gates reference item outcomes (not frozen
        variables) classify exactly as before — they carry no frozen codeInit
        variable, so the reachability base equals the domain base for them.

        `thesis_dead_code_simple` / `thesis_dead_code_income` gate on outcomes;
        their per-item precondition stays CONDITIONAL (dead code is a path-based
        finding, unchanged by U2)."""
        simple = self._classifications("thesis_dead_code_simple.qml")
        self.assertEqual(simple["q_feedback"]["precondition"]["status"], "CONDITIONAL")

        income = self._classifications("thesis_dead_code_income.qml")
        # The income fixture's outcome-gated item remains CONDITIONAL per-item.
        self.assertEqual(income["q_low_income_assist"]["precondition"]["status"], "CONDITIONAL")

    def test_non_name_rebinding_keeps_gate_conditional(self):
        """A codeInit variable rebound in a codeBlock ONLY through a tuple-unpack
        is produced, not frozen — so a gate on it stays CONDITIONAL and does not
        raise a false unreachable_item error.

        SSA registers only plain ``Name`` assignment targets, so the tuple-unpack
        ``x, y = q_a.outcome, q_b.outcome`` leaves ``version_history`` all
        ``__init__``. Freezing on that alone would pin the stale ``x = 0``
        constant into the reachability base, classify the ``x == 5`` gate NEVER,
        and block saving a valid questionnaire. Excluding any codeBlock-bound
        name from the frozen set keeps ``x`` free."""
        state = QMLState(
            {
                "title": "Tuple-unpack rebinding",
                "codeInit": "x = 0\ny = 0",
                "blocks": [{"id": "b1", "kind": "Group", "title": "B"}],
                "items": [
                    {
                        "id": "q_a",
                        "blockId": "b1",
                        "kind": "Question",
                        "title": "A?",
                        "input": {"control": "Editbox", "min": 0, "max": 10},
                    },
                    {
                        "id": "q_b",
                        "blockId": "b1",
                        "kind": "Question",
                        "title": "B?",
                        "input": {"control": "Editbox", "min": 0, "max": 10},
                    },
                    {
                        "id": "q_pair",
                        "blockId": "b1",
                        "kind": "Question",
                        "title": "Pair",
                        "input": {"control": "Editbox", "min": 0, "max": 10},
                        "codeBlock": "x, y = q_a.outcome, q_b.outcome",
                    },
                    {
                        "id": "q_gate",
                        "blockId": "b1",
                        "kind": "Question",
                        "title": "Gated on x",
                        "input": {"control": "Editbox", "min": 0, "max": 10},
                        "precondition": [{"predicate": "x == 5"}],
                    },
                ],
            }
        )
        engine = QMLEngine(state)
        classification = ItemClassifier(engine.static_builder).classify_all_items()["q_gate"]
        self.assertEqual(
            classification["precondition"]["status"],
            "CONDITIONAL",
            "a gate on a tuple-unpack-rebound variable must stay CONDITIONAL",
        )

        issues = ValidationProcessor(state).to_issues()
        unreachable = [
            i for i in issues if i["type"] == "unreachable_item" and i["item_id"] == "q_gate"
        ]
        self.assertEqual(
            unreachable, [], f"q_gate must not raise a false unreachable_item error, got {issues}"
        )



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
          input:
            control: Editbox
            min: 2
            max: 3000000
        - id: q_b
          kind: Question
          title: Second factor
          input:
            control: Editbox
            min: 2
            max: 3000000
        - id: r
          kind: Question
          title: Shown when the product matches
          precondition:
            - predicate: q_a.outcome * q_b.outcome == {target}
          input:
            control: Switch
"""


@pytest.mark.integration
class TestSolverBudget:
    """#2561: every validation check is bounded, and an undecided one is a
    visible warning that claims nothing (owner decision D163)."""

    @pytest.fixture(autouse=True)
    def _short_budget(self, monkeypatch):
        from askalot_qml.z3 import solver_budget

        monkeypatch.setattr(solver_budget, "SECOND_SECONDS", 0.3)

    @staticmethod
    def _gate(target: int):
        import time

        from askalot_qml.core.publish_gate import evaluate_publish_gate_content

        started = time.monotonic()
        result = evaluate_publish_gate_content(_NONLINEAR_GATE_QML.format(target=target))
        return result, time.monotonic() - started

    def test_a_nonlinear_gate_returns_within_the_budget(self):
        # 1000036000099 = 1000003 × 1000033: a factoring problem Z3 does not
        # finish; unbounded, the gate never returned.
        result, elapsed = self._gate(1000036000099)

        assert elapsed < 20.0, f"the gate took {elapsed:.1f}s"
        assert result.ok, [i for i in result.issues if i["severity"] == "error"]
        undecided = [i for i in result.issues if i["type"] == "undecided_check"]
        assert [i["item_id"] for i in undecided] == ["r"]
        assert undecided[0]["severity"] == "warning"
        assert "whether its precondition can hold" in undecided[0]["message"]
        # Nothing is claimed about r: no unreachable or dead-code finding.
        assert not [i for i in result.issues if i["item_id"] == "r" and i["type"] != "undecided_check"]

    def test_a_linear_gate_keeps_its_verdict(self):
        result, _ = self._gate(12)

        assert result.ok
        assert not [i for i in result.issues if i["type"] == "undecided_check"]
        engine = QMLEngine(QMLState(QMLLoader(schema_path=None).load_from_string(_NONLINEAR_GATE_QML.format(target=12))))
        assert ItemClassifier(engine.static_builder).classify_item("r")["precondition"]["status"] == "CONDITIONAL"

    #: One linear check of about a second (eight answers, all different, out of
    #: seven), solved by the budget in a process of its own: prints the answer
    #: and the work it took.
    _LINEAR_CHECK = """
from askalot_qml.z3 import solver_budget
from z3 import Context, Ints, Solver
ctx = Context()
answers = Ints(" ".join(f"q{i}" for i in range(8)), ctx)
solver = Solver(ctx=ctx)
solver.add(answers[0] <= 2, *[a >= 0 for a in answers], *[a <= 6 for a in answers])
solver.push()
solver.add(*[a != b for i, a in enumerate(answers) for b in answers[:i]])
budget = solver_budget.SolverBudget(first_seconds=600, second_seconds=0.001)
before = solver_budget._work_done(solver)
print(budget.check(solver, item_id="q", what="reachability"), solver_budget._work_done(solver) - before)
"""

    @pytest.mark.skipif(not hasattr(os, "sched_getaffinity"), reason="this system cannot bind a process to a core")
    @pytest.mark.slow  # solves for about a second, twice, once against three busy processes
    def test_a_linear_check_reads_the_same_under_cpu_load(self):
        """#2762: three busy processes on the same core leave the check a quarter
        of it. A limit in seconds would run out; one in work does not."""
        import subprocess
        import sys

        core = {min(os.sched_getaffinity(0))}

        def on_the_core():
            os.sched_setaffinity(0, core)
            os.nice(19)

        def start(code: str) -> subprocess.Popen:
            return subprocess.Popen(
                [sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, preexec_fn=on_the_core
            )

        quiet = start(self._LINEAR_CHECK).communicate(timeout=60)[0]
        busy: list = []
        try:
            for _ in range(3):
                busy.append(start("while True: pass"))
            loaded = start(self._LINEAR_CHECK).communicate(timeout=120)[0]
        finally:
            for process in busy:
                process.kill()
                process.communicate()

        assert quiet.startswith("unsat ")
        assert loaded == quiet

    @staticmethod
    def _gated_by(predicate: str, ranges=((2, 3_000_000), (2, 3_000_000), (2, 3_000_000))) -> str:
        """A questionnaire of three Editboxes and one item behind ``predicate``,
        which names their answers a, b and c."""
        import re

        items = "".join(
            f"""
        - id: q_{name}
          kind: Question
          title: {name}
          input: {{control: Editbox, min: {low}, max: {high}}}"""
            for name, (low, high) in zip("abc", ranges, strict=True)
        )
        gate = re.sub(r"\b([abc])\b", r"q_\1.outcome", predicate)
        return f"""
qmlVersion: "2.9"
questionnaire:
  title: Hard gate
  blocks:
    - id: main
      kind: Group
      items:{items}
        - id: r
          kind: Question
          title: Gated
          precondition:
            - predicate: "{gate}"
          input: {{control: Switch}}
"""

    @pytest.mark.parametrize(
        "never",
        [
            "(a+b+c)*(a+b+c) > 3*(a*a+b*b+c*c)",
            "a*a < 0",
            "(a-b)*(a-b) < 0",
            "a*a + b*b < 2*a*b",
            "a*b > 10000",
            "a*a == 50",
        ],
    )
    def test_a_nonlinear_gate_no_answer_satisfies_is_an_error(self, never):
        """The second step proves what counted work leaves open."""
        from askalot_qml.core.publish_gate import evaluate_publish_gate_content

        result = evaluate_publish_gate_content(self._gated_by(never, ((0, 100), (0, 100), (1, 100))))

        assert not result.ok
        assert [(i["item_id"], i["type"]) for i in result.errors] == [("r", "unreachable_item")]

    @pytest.mark.parametrize(
        "hard",
        ["a*a + b*b == 24000001", "a*b == 400000009", "a*a*a == b*b*b + 1"],
    )
    def test_a_gate_neither_step_decides_is_one_warning_soon(self, hard):
        """Each of these held the gate for a minute or more under a limit of
        counted work alone."""
        import time

        from askalot_qml.core.publish_gate import evaluate_publish_gate_content

        started = time.monotonic()
        result = evaluate_publish_gate_content(self._gated_by(hard))

        assert result.ok, result.errors
        assert [(i["item_id"], i["type"]) for i in result.issues] == [("r", "undecided_check")]
        assert "how busy the server is" in result.issues[0]["message"]
        assert time.monotonic() - started < 10.0

    def _hard_check(self):
        """A solver over two answers, and a gate neither step decides."""
        from z3 import Context, Ints, Solver

        ctx = Context()
        a, b = Ints("a b", ctx)
        solver = Solver(ctx=ctx)
        solver.add(a > 1, b > 1, a < 3_000_000, b < 3_000_000)
        return solver, a * b == 1000036000099, a

    def test_a_second_step_leaves_no_trace_in_the_analysis(self):
        """How long the second step runs changes nothing a later check of the
        analysis is counted by."""
        from askalot_qml.z3.solver_budget import SolverBudget, _work_done
        from z3 import sat, unknown

        used = []
        for seconds in (0.01, 0.5):
            solver, hard, a = self._hard_check()
            budget = SolverBudget(second_seconds=seconds)
            assert budget.check_gate(solver, hard, scope="s", item_id="r", what="reachability") == unknown
            assert budget.check_gate(solver, a > 5, scope="s", item_id="q", what="reachability") == sat
            used.append(_work_done(solver))

        assert used[0] == used[1]

    def test_a_check_past_the_shared_seconds_was_not_tried(self):
        """Past the seconds the analysis's checks share, none is made, an easy
        one included: the analysis is incomplete, and the unknown is not kept
        as the gate's."""
        from askalot_qml.z3.solver_budget import SolverBudget
        from z3 import unknown, unsat

        solver, hard, a = self._hard_check()
        b = hard.arg(0).arg(1)
        never = (a - b) * (a - b) < 0
        assert SolverBudget().check_gate(solver, never, scope="s", item_id="n", what="reachability") == unsat
        budget = SolverBudget(second_seconds=0.1, total_seconds=0.05)
        assert budget.check_gate(solver, hard, scope="s", item_id="r", what="reachability") == unknown
        assert budget.check_gate(solver, never, scope="s", item_id="n", what="reachability") == unknown
        assert budget.check_gate(solver, a > 5, scope="s", item_id="q", what="reachability") == unknown
        assert budget.undecided == {"r": ["reachability"], "n": ["reachability"], "q": ["reachability"]}
        assert budget.out_of_seconds and budget.cut_short and budget.load_dependent
        assert not budget.out_of_work
        assert budget._gate_answers == {}

    def test_both_steps_draw_on_one_total(self):
        """What a check's first step uses is taken from its second step too, so
        an analysis ends at the total and not at one total for each step."""
        from askalot_qml.z3.solver_budget import SolverBudget
        from z3 import unknown

        solver, slow = self._slow_check()
        budget = SolverBudget(first_seconds=0.3, second_seconds=0.3, total_seconds=0.4)

        assert budget.check_gate(solver, slow, scope="s", item_id="r", what="reachability") == unknown
        assert budget.out_of_seconds
        assert 0.4 <= budget._verdicts.spent < 0.55

    @pytest.mark.parametrize("used_up", ["seconds", "work"])
    def test_an_incomplete_analysis_blocks_and_says_whether_load_matters(self, monkeypatch, used_up):
        """Conditions never tried are refused; that checking again may help is
        said only where a clock had a part in it."""
        from askalot_qml.z3 import solver_budget

        limit, value = ("TOTAL_SECONDS", 0.1) if used_up == "seconds" else ("TOTAL_WORK", 1_000)
        monkeypatch.setattr(solver_budget, limit, value)
        result, _ = self._gate(1000036000099)

        assert not result.ok
        assert [i["type"] for i in result.errors] == ["validation_incomplete"]
        assert ("checking again may help" in result.errors[0]["message"]) == (used_up == "seconds")

    @pytest.mark.parametrize("pushed", [True, False])
    def test_a_first_step_never_turns_to_the_tactic_solver(self, pushed):
        """The tactic solver gives up by wall time. Z3 would ask it about a
        check without a push and about one its own search leaves open, and it
        would spend all of the check's work on this product."""
        from askalot_qml.z3.solver_budget import SolverBudget, _work_done
        from z3 import unknown

        solver, hard, _ = self._hard_check()
        if pushed:
            solver.push()
        solver.add(hard)
        before = _work_done(solver)

        assert SolverBudget()._first_step(solver, 4_000_000) == (unknown, True)
        assert _work_done(solver) - before < 100_000

    @staticmethod
    def _slow_check():
        """A solver over three answers, and a linear gate over numbers near
        10^18: Z3 spends seconds on it and hardly any counted work."""
        from z3 import Context, Ints, Or, Solver

        ctx = Context()
        a, b, c = Ints("a b c", ctx)
        solver = Solver(ctx=ctx)
        solver.add(*[x >= 2 for x in (a, b, c)], *[x <= 1_000_000_000 for x in (a, b, c)])
        solver.add(Or(6 + b * 953273 <= 599443834, c + c * 159063 <= 264493225))
        return solver, b + (b + a * 211307) * 788563 == 851231773618868532

    @pytest.mark.parametrize("second_step_decides", [True, False])
    def test_a_first_step_the_clock_ends_is_no_answer(self, second_step_decides):
        """What comes back is the second step's answer, or undecided."""
        from askalot_qml.z3.solver_budget import SolverBudget
        from z3 import unknown, unsat

        solver, slow = self._slow_check()
        budget = SolverBudget(first_seconds=0.2)
        first: list = []
        real = budget._first_step
        budget._first_step = lambda *args: first.append(real(*args)) or first[-1]
        answer = unsat if second_step_decides else unknown
        budget._second_step = lambda *args: (answer, True)

        assert budget.check_gate(solver, slow, scope="s", item_id="r", what="reachability") == answer
        assert first == [(unknown, True)] and budget._verdicts.gave_up
        assert 0.2 <= budget._verdicts.spent < 1.0
        assert budget.undecided == ({} if second_step_decides else {"r": ["reachability"]})
        assert not budget.cut_short

    def test_first_steps_share_the_analysis_seconds(self):
        """Counted work does not bound time, so first steps draw on the
        analysis's seconds too. Past them no check is made, an easy one
        included, and the unknown is not kept as the gate's."""
        from askalot_qml.z3.solver_budget import SolverBudget
        from z3 import Int, unknown

        solver, slow = self._slow_check()
        budget = SolverBudget(first_seconds=0.2, total_seconds=0.3)
        asked: list = []
        budget._second_step = lambda *args: asked.append(args) or (unknown, True)
        gates = (slow, slow.arg(0) == 851231773618868533, Int("a", solver.ctx) > 5)
        for item_id, gate in zip("rst", gates, strict=True):
            assert budget.check_gate(solver, gate, scope="s", item_id=item_id, what="reachability") == unknown

        assert len(asked) == 1, "a first step cut below its share is not followed by a second"
        assert budget.undecided == {"r": ["reachability"], "s": ["reachability"], "t": ["reachability"]}
        assert budget.out_of_seconds and budget.load_dependent and not budget.out_of_work
        assert len(budget._gate_answers) == 1

    def test_a_cap_leaves_hard_checks_their_second_step(self):
        """Under the editor's cap, first steps are short, so that four such
        gates are answered with a warning each inside its 40 seconds."""
        import time

        from askalot_qml.z3 import solver_budget
        from z3 import unknown

        solver, slow = self._slow_check()
        budget = solver_budget.SolverBudget(first_seconds=5.0)
        budget.end_by(time.monotonic() + 100)

        assert budget.check_gate(solver, slow, scope="s", item_id="r", what="reachability") == unknown
        both = solver_budget.CAPPED_FIRST_SECONDS + solver_budget.SECOND_SECONDS
        assert 0.95 * both <= budget._verdicts.spent < 2 * both
        assert not budget.cut_short

    def test_the_first_step_clock_stands_still_while_its_thread_waits(self):
        """Processor time, read from another thread: waiting for a busy machine
        uses none of a check's share."""
        import threading
        import time

        from askalot_qml.z3.solver_budget import _thread_clock

        if not hasattr(time, "pthread_getcpuclockid"):
            pytest.skip("this system has no clock of another thread's processor time")
        clock = _thread_clock()

        def read() -> float:
            seen: list = []
            reader = threading.Thread(target=lambda: seen.append(clock()))
            reader.start()
            reader.join()
            return seen[0]

        started = read()
        time.sleep(0.3)
        waited = read() - started
        until = time.thread_time() + 0.3
        while time.thread_time() < until:
            pass

        assert waited < 0.1
        assert read() - started >= 0.3

    def test_a_first_step_is_ended_by_that_clock(self, monkeypatch):
        """Not by the wall clock: here the thread gets the processor only at
        the fourth reading, long after the check's share has passed on the wall."""
        from askalot_qml.z3 import solver_budget
        from z3 import unknown

        readings: list = []

        def clock() -> float:
            readings.append(None)
            return 1.0 if len(readings) > 3 else 0.0

        monkeypatch.setattr(solver_budget, "_thread_clock", lambda: clock)
        solver, slow = self._slow_check()
        solver.push()
        solver.add(slow)

        assert solver_budget._check_within(solver, 0.05) == (unknown, 1.0, True)

    def test_a_check_no_thread_can_time_leaves_the_analysis_incomplete(self, monkeypatch):
        """At the system's thread limit nothing could end the check, so it is
        not made, and an item no answer reaches does not pass for that."""
        import threading

        from askalot_qml.core.publish_gate import evaluate_publish_gate_content

        never = self._gated_by("a + b < 0")
        assert [i["type"] for i in evaluate_publish_gate_content(never).errors] == ["unreachable_item"]
        real = threading.Thread.start

        def start(thread):
            if thread.name == "z3-step-1":
                raise RuntimeError("can't start new thread")
            real(thread)

        monkeypatch.setattr(threading.Thread, "start", start)
        result = evaluate_publish_gate_content(never)

        assert not result.ok
        assert [i["type"] for i in result.errors] == ["validation_incomplete"]
        assert "checking again may help" in result.errors[0]["message"]

    def test_the_watching_thread_ends_when_its_start_is_interrupted(self, monkeypatch):
        import threading

        from askalot_qml.z3.solver_budget import _check_within
        from z3 import Int, Solver

        real = threading.Thread.start

        def start(thread):
            real(thread)
            raise KeyboardInterrupt

        monkeypatch.setattr(threading.Thread, "start", start)
        solver = Solver()
        solver.add(Int("x") > 0)
        with pytest.raises(KeyboardInterrupt):
            _check_within(solver, 5.0)

        assert "z3-step-1" not in [thread.name for thread in threading.enumerate()]

    @pytest.mark.parametrize("level", ["ItemClassifier", "GlobalFormula", "QMLEngine", "PathBasedValidator"])
    def test_a_level_that_fails_blocks_publication(self, monkeypatch, level):
        """What the level would have found is missing, and an error among it
        must not pass as none."""
        from askalot_qml.core.publish_gate import evaluate_publish_gate_content
        from askalot_qml.z3.global_formula import GlobalFormula

        def fail(*args, **kwargs):
            raise RuntimeError("a fault in the checker")

        owner, method = {
            "ItemClassifier": (ItemClassifier, "classify_all_items"),
            "GlobalFormula": (GlobalFormula, "check"),
            "QMLEngine": (QMLEngine, "has_cycles"),
            "PathBasedValidator": (PathBasedValidator, "validate"),
        }[level]
        sound = self._gated_by("a > 5")
        assert evaluate_publish_gate_content(sound).ok
        monkeypatch.setattr(owner, method, fail)

        result = evaluate_publish_gate_content(sound)

        assert not result.ok
        assert [i["type"] for i in result.errors] == ["validation_incomplete"]

    def test_a_cap_that_passes_while_the_copy_is_built_leaves_the_check_undecided(self, monkeypatch):
        """The time left is read when the second search starts, so no answer is
        found past the cap."""
        import time

        from askalot_qml.z3 import solver_budget
        from z3 import Context, unknown

        solver, hard, _ = self._hard_check()
        easy = hard.arg(0) == 6
        budget = solver_budget.SolverBudget()
        budget._first_step = lambda *args: (unknown, True)
        budget.end_by(time.monotonic() + 0.2)
        monkeypatch.setattr(solver_budget, "Context", lambda: time.sleep(0.3) or Context())

        assert budget.check_gate(solver, easy, scope="s", item_id="r", what="reachability") == unknown
        assert budget.capped and not budget.out_of_seconds

    def test_a_model_is_read_before_the_next_check(self):
        """The budget keeps the last check's model only, and says so rather
        than read another solver's."""
        from askalot_qml.z3.solver_budget import SolverBudget
        from z3 import Int, Solver, sat, unknown

        x = Int("x")
        first, second = Solver(), Solver()
        first.add(x == 42)
        second.add(x == 7)
        budget = SolverBudget()
        budget._first_step = lambda *args: (unknown, True)
        assert budget.check(first, item_id=None, what="global") == sat
        assert budget.model(first).num_sorts() == 0 and "42" in str(budget.model(first))
        assert budget.check(second, item_id=None, what="global") == sat

        with pytest.raises(RuntimeError, match="before the next check"):
            budget.model(first)

    def test_no_solver_on_the_validation_path_tracks_an_assertion(self):
        """The second step copies assertions, and Z3 does not show the
        assumption behind a tracked one, so the budget cannot refuse such a
        solver itself: the copy would drop it and could answer ``sat``."""
        import ast

        import askalot_qml

        package = Path(askalot_qml.__file__).parent
        found = [
            f"{path.relative_to(package)}:{node.lineno}"
            for path in sorted(package.rglob("*.py"))
            for node in ast.walk(ast.parse(path.read_text()))
            if isinstance(node, ast.Attribute) and node.attr in ("assert_and_track", "unsat_core")
        ]

        assert found == []

    def test_the_witness_of_a_second_step_is_read(self):
        """A completion the second step finds lives in another Z3 context."""
        from askalot_qml.z3.global_formula import GlobalFormula
        from z3 import unknown

        processor = self._processor(
            {
                "id": "a",
                "input": {"control": "Editbox", "min": 1, "max": 100},
                "postcondition": [{"predicate": "a.outcome is not None"}, {"predicate": "a.outcome == 42"}],
            }
        )
        processor.engine.static_builder.solver_budget._first_step = lambda solver, work: (unknown, True)

        result = GlobalFormula(processor.engine.static_builder).check()

        assert result.status == "SAT"
        assert result.witness["a.outcome"] == 42

    def test_the_guard_tree_uses_none_of_the_analysis_work(self):
        """The tree's checks run by the clock, in a Z3 context of their own."""
        from askalot_qml.z3.solver_budget import _work_done
        from z3 import Solver

        def used(*, tree: bool) -> int:
            processor = ValidationProcessor(
                QMLState(QMLLoader(schema_path=None).load_from_string(_NONLINEAR_GATE_QML.format(target=1000036000099)))
            )
            processor.get_item_classifications()
            solver = Solver(ctx=processor.engine.static_builder.ctx)
            before = _work_done(solver)
            if tree:
                assert processor.get_guard_tree()["checks"]["run"] > 0
            return _work_done(solver) - before

        assert used(tree=True) - used(tree=False) < 1_000

    def test_a_check_past_the_cap_is_not_solved(self):
        import time

        from askalot_qml.z3.solver_budget import SolverBudget
        from z3 import Int, Solver, sat, unknown

        solver = Solver()
        solver.add(Int("x") > 0)
        budget = SolverBudget()
        assert budget.check(solver, item_id="q", what="reachability") == sat
        budget.end_by(time.monotonic())
        asked: list = []
        budget._first_step = budget._second_step = lambda *args: asked.append(args)

        assert budget.check(solver, item_id="q", what="dead_code") == unknown
        assert asked == []
        assert budget.undecided == {"q": ["dead_code"]}
        assert budget.capped and not budget.out_of_work

    def test_running_out_of_the_whole_budget_blocks_publication(self, monkeypatch):
        """Owner, 2026-11-27: one hard check is a warning, but an analysis whose
        whole budget ran out is unfinished, so it is a blocking error."""
        from askalot_qml.z3 import solver_budget

        monkeypatch.setattr(solver_budget, "TOTAL_WORK", 1_000)
        result, _ = self._gate(1000036000099)

        assert not result.ok
        assert [i["type"] for i in result.issues if i["severity"] == "error"] == ["validation_incomplete"]

    def test_level_4_claims_nothing_for_an_undecided_gate(self):
        engine = QMLEngine(QMLState(QMLLoader(schema_path=None).load_from_string(
            _NONLINEAR_GATE_QML.format(target=1000036000099)
        )))
        result = PathBasedValidator(engine.static_builder, engine.topology).validate()

        assert result.item_results["r"].per_item_status == "CONDITIONAL"
        assert not result.item_results["r"].is_dead_code

    @staticmethod
    def _processor(*items: dict, init: str = "") -> ValidationProcessor:
        doc = {
            **({"codeInit": init} if init else {}),
            "title": "budget",
            "blocks": [{"id": "b1", "kind": "Group", "title": "B"}],
            "items": [{"blockId": "b1", "kind": "Question", "title": i["id"], **i} for i in items],
        }
        return ValidationProcessor(QMLState(doc))

    _RADIO = {"control": "Radio", "labels": {1: "one", 2: "two"}}

    @staticmethod
    def _undecide(processor: ValidationProcessor, *, what: str, times: int) -> None:
        """Make the first ``times`` checks named ``what`` answer unknown, unsolved,
        as a check neither step decides would (not the analysis's end)."""
        from z3 import unknown

        budget = processor.engine.static_builder.solver_budget
        real = budget._check
        left = {"n": times}

        def _check(solver, *, item_id, what: str = what, _what=what):
            if what == _what and left["n"] > 0:
                left["n"] -= 1
                budget._record(item_id, what)
                return unknown, True
            return real(solver, item_id=item_id, what=what)

        budget._check = _check

    @staticmethod
    def _count_checks(processor: ValidationProcessor, *, what: str) -> list:
        """Every check named ``what`` the budget actually ran, by item id, in order."""
        budget = processor.engine.static_builder.solver_budget
        real = budget._check
        asked: list = []

        def _check(solver, *, item_id, what: str, _what=what):
            if what == _what:
                asked.append(item_id)
            return real(solver, item_id=item_id, what=what)

        budget._check = _check
        return asked

    def test_the_classifier_solves_an_undecided_gate_once(self):
        """Two items behind one gate Z3 cannot decide: the classifier solves
        its two reachability checks for the first item only, and both items
        record the undecided check (#2629)."""
        processor = self._processor(
            {"id": "a", "input": self._RADIO},
            {"id": "b", "input": self._RADIO, "precondition": [{"predicate": "a.outcome == 1"}]},
            {"id": "c", "input": self._RADIO, "precondition": [{"predicate": "a.outcome == 1"}]},
        )
        self._undecide(processor, what="reachability", times=10_000)
        asked = self._count_checks(processor, what="reachability")

        statuses = ItemClassifier(processor.engine.static_builder).classify_all_items()

        assert asked.count("b") == 2
        assert asked.count("c") == 0
        undecided = processor.engine.static_builder.solver_budget.undecided
        assert undecided.get("b") == ["reachability"]
        assert undecided.get("c") == ["reachability"]
        assert statuses["c"]["precondition"]["status"] == "CONDITIONAL"

    @pytest.mark.parametrize("end", ["cap", "work"])
    def test_a_gate_the_analysis_end_cut_short_is_not_remembered(self, end):
        """A gate the cap or the used-up work left open got less than its
        share, so its ``unknown`` is not kept as the gate's."""
        import time

        from askalot_qml.z3.solver_budget import SolverBudget
        from z3 import unknown

        solver, hard, _ = self._hard_check()
        budget = SolverBudget(second_seconds=30, total_work=250_000_000 if end == "cap" else 50)
        if end == "cap":
            budget.end_by(time.monotonic() + 0.2)

        assert budget.check_gate(solver, hard, scope="s", item_id="r", what="reachability") == unknown
        assert (budget.capped, budget.out_of_work) == (end == "cap", end == "work")
        assert budget._gate_answers == {}

    def test_a_withheld_budget_answers_a_remembered_gate_unknown(self):
        """A gate solved before the model was withheld (#2829) is not given
        its old answer again: the later ask is unknown, recorded undecided."""
        from askalot_qml.z3.solver_budget import WITHHELD_LOWERING, SolverBudget
        from z3 import Int, Solver, sat, unknown

        budget = SolverBudget()
        solver = Solver()
        assert budget.check_gate(solver, Int("x") > 0, scope="s", item_id="a", what="reachability") == sat
        budget.withhold(WITHHELD_LOWERING)

        assert budget.check_gate(solver, Int("x") > 0, scope="s", item_id="b", what="reachability") == unknown
        assert budget.undecided == {"b": ["reachability"]}

    def test_an_answer_is_not_shared_between_solvers(self):
        """The same gate over another solver (another base) is solved again."""
        from askalot_qml.z3.solver_budget import SolverBudget
        from z3 import Int, Solver, sat, unsat

        budget = SolverBudget()
        x = Int("x")
        wide, narrow = Solver(), Solver()
        narrow.add(x < 0)

        assert budget.check_gate(wide, x > 0, scope="s", item_id="b", what="reachability") == sat
        assert budget.check_gate(narrow, x > 0, scope="s", item_id="b", what="reachability") == unsat

    def test_an_answer_the_analysis_end_left_open_is_asked_again(self):
        """An ``unknown`` because the whole analysis ran out says nothing about
        the gate, so the next ask solves it."""
        from askalot_qml.z3.solver_budget import SolverBudget
        from z3 import Int, Solver, sat, unknown

        budget = SolverBudget()
        solver = Solver()
        x = Int("x")
        gate = x > 0
        real = budget._check
        answers = iter([(unknown, False)])

        def _check(solver, *, item_id, what):
            for answer in answers:
                budget._record(item_id, what)
                return answer
            return real(solver, item_id=item_id, what=what)

        budget._check = _check

        assert budget.check_gate(solver, gate, scope="s", item_id="b", what="reachability") == unknown
        assert budget.check_gate(solver, gate, scope="s", item_id="c", what="reachability") == sat
        assert budget.undecided == {"b": ["reachability"]}

    def test_an_undecided_code_answer_is_not_reported_unreachable(self):
        """#2259's exemption left undecided: no ``unreachable_item`` error."""
        processor = self._processor({"id": "a", "input": self._RADIO, "codeBlock": "b.outcome = 1"}, {"id": "b", "input": self._RADIO})
        self._undecide(processor, what="code_answered", times=1)

        issues = [(i["type"], i["severity"]) for i in processor.to_issues() if i["item_id"] == "b"]

        assert ("unreachable_item", "error") not in issues
        assert ("undecided_check", "warning") in issues

    def test_an_undecided_vacuity_check_claims_no_infeasible_postcondition(self):
        """UNSAT(B ∧ P ∧ Q) with P's satisfiability undecided may only mean P
        is impossible, so INFEASIBLE is not claimed."""
        items = (
            {"id": "a", "input": self._RADIO, "codeBlock": "v = 3"},
            {"id": "c", "input": self._RADIO, "postcondition": [{"predicate": "v > 5"}]},
        )
        decided = self._processor(*items)
        assert decided.get_item_classifications()["c"]["postcondition"]["invariant"] == "INFEASIBLE"

        processor = self._processor(*items)
        self._undecide(processor, what="postcondition", times=1)

        assert processor.get_item_classifications()["c"]["postcondition"]["invariant"] == "CONSTRAINING"

    def test_an_undecided_reference_check_reports_no_unsafe_reference(self):
        loader = QMLLoader(schema_path=None)
        doc = loader.load_from_path(str(FIXTURES_DIR / "lint_none_unsafe_reference.qml"))
        decided = ValidationProcessor(QMLState(copy.deepcopy(doc)))
        assert [i for i in decided.to_issues() if i["type"] == "none_unsafe_reference"]

        processor = ValidationProcessor(QMLState(doc))
        self._undecide(processor, what="reference_safety", times=10_000)

        assert not [i for i in processor.to_issues() if i["type"] == "none_unsafe_reference"]

    def test_an_undecided_accumulated_check_is_not_dead_code(self):
        """Level 4: an undecided accumulated check never reads as unreachable."""
        processor = self._processor(
            {"id": "a", "input": self._RADIO},
            {"id": "b", "input": self._RADIO, "precondition": [{"predicate": "a.outcome == 1"}]},
        )
        self._undecide(processor, what="dead_code", times=10_000)
        engine = processor.engine
        result = PathBasedValidator(engine.static_builder, engine.topology).validate()

        assert result.item_results["b"].per_item_status == "CONDITIONAL"
        assert not result.item_results["b"].is_dead_code

    def test_an_undecided_step_names_no_conflicting_item(self):
        items = (
            {"id": "a", "input": self._RADIO, "postcondition": [{"predicate": "a.outcome == 1"}]},
            {"id": "b", "input": self._RADIO},
            {"id": "c", "input": self._RADIO, "postcondition": [{"predicate": "a.outcome == 2"}]},
        )
        decided = self._processor(*items)
        assert GlobalFormula(decided.engine.static_builder).get_conflicting_items() == ["c"]

        processor = self._processor(*items)
        # The first undecided check is the whole formula's (it is not proven
        # satisfiable, so localization runs); the second is the first step.
        self._undecide(processor, what="global", times=2)

        assert GlobalFormula(processor.engine.static_builder).get_conflicting_items() == []


@pytest.mark.integration
class TestLevel4MonotonePrefix:
    """#2041(a): Level 4 asserts each item's implication once, into a prefix
    solver that only grows, and decides each distinct gate's per-item status
    once."""

    _RADIO3 = {"control": "Radio", "labels": {1: "one", 2: "two", 3: "three"}}

    @staticmethod
    def _run(processor: ValidationProcessor):
        engine = processor.engine
        return PathBasedValidator(engine.static_builder, engine.topology).validate()

    @classmethod
    def _validate(cls, *items: dict):
        return cls._run(TestSolverBudget._processor(*items))

    def test_an_items_own_implication_is_not_in_its_accumulated_check(self):
        """A_i holds the implications *before* i: an item whose postcondition
        no answer meets is INFEASIBLE, not dead code."""
        result = self._validate(
            {"id": "a", "input": self._RADIO3},
            {
                "id": "b",
                "input": self._RADIO3,
                "precondition": [{"predicate": "a.outcome == 1"}],
                "postcondition": [{"predicate": "b.outcome == 7"}],
            },
        )

        assert result.item_results["b"].per_item_status == "CONDITIONAL"
        assert result.dead_code_items == []

    def test_the_prefix_keeps_every_earlier_implication(self):
        """The postcondition that kills ``d`` was asserted two items earlier."""
        result = self._validate(
            {"id": "a", "input": self._RADIO3},
            {"id": "k", "input": self._RADIO3, "postcondition": [{"predicate": "a.outcome >= 2"}]},
            {"id": "f", "input": self._RADIO3, "precondition": [{"predicate": "a.outcome >= 1"}]},
            {"id": "d", "input": self._RADIO3, "precondition": [{"predicate": "a.outcome == 1"}]},
        )

        assert result.dead_code_items == ["d"]
        assert result.item_results["f"].accumulated_reachable

    def test_each_implication_is_asserted_once(self, monkeypatch):
        """Twelve items cost O(items) ``add`` calls, not one per predecessor
        per item (66 more for twelve items)."""
        from askalot_qml.z3 import path_based_validation
        from z3 import Solver

        adds = {"n": 0}

        class CountingSolver(Solver):
            def add(self, *args):
                adds["n"] += 1
                return super().add(*args)

        monkeypatch.setattr(path_based_validation, "Solver", CountingSolver)
        items = [{"id": "a", "input": self._RADIO3}] + [
            {"id": f"q{n}", "input": self._RADIO3, "postcondition": [{"predicate": "a.outcome >= 1"}]}
            for n in range(11)
        ]
        result = self._validate(*items)

        assert len(result.item_results) == 12
        # Two base adds, then per item at most: P (and ¬P, first gate only),
        # P for the accumulated check, and its implication.
        assert adds["n"] <= 2 + 3 * 12 + 1

    def test_each_distinct_gate_is_classified_once(self):
        """Two items behind one gate cost two per-item checks, not four; each
        gate keeps its own status."""
        processor = TestSolverBudget._processor(
            {"id": "a", "input": self._RADIO3},
            {"id": "b", "input": self._RADIO3, "precondition": [{"predicate": "a.outcome == 1"}]},
            {"id": "c", "input": self._RADIO3, "precondition": [{"predicate": "a.outcome == 1"}]},
            {"id": "n", "input": self._RADIO3, "precondition": [{"predicate": "a.outcome == 9"}]},
        )
        budget = processor.engine.static_builder.solver_budget
        real = budget._check
        asked: list[tuple[str, str]] = []

        def _check(solver, *, item_id, what):
            asked.append((item_id, what))
            return real(solver, item_id=item_id, what=what)

        budget._check = _check
        result = self._run(processor)

        per_item = [item for item, what in asked if what == "reachability"]
        assert per_item.count("b") == 2
        assert per_item.count("c") == 0
        statuses = {k: v.per_item_status for k, v in result.item_results.items()}
        assert statuses == {"a": "ALWAYS", "b": "CONDITIONAL", "c": "CONDITIONAL", "n": "NEVER"}

    def test_an_undecided_gate_is_solved_once_and_recorded_for_each_item(self):
        """#2629: a gate Z3 cannot decide costs one solver call, not one per
        item behind it, and every item behind it records the undecided check."""
        processor = TestSolverBudget._processor(
            {"id": "a", "input": self._RADIO3},
            {"id": "b", "input": self._RADIO3, "precondition": [{"predicate": "a.outcome == 1"}]},
            {"id": "c", "input": self._RADIO3, "precondition": [{"predicate": "a.outcome == 1"}]},
        )
        TestSolverBudget._undecide(processor, what="reachability", times=10_000)
        asked = TestSolverBudget._count_checks(processor, what="reachability")
        result = self._run(processor)

        assert asked.count("b") == 1
        assert asked.count("c") == 0
        undecided = processor.engine.static_builder.solver_budget.undecided
        assert undecided.get("b") == ["reachability"]
        assert undecided.get("c") == ["reachability"]
        assert result.item_results["c"].per_item_status == "CONDITIONAL"

    def test_an_undecided_always_check_is_solved_once(self):
        """``a.outcome == 1`` can hold, but whether it always holds is left
        open: both items read CONDITIONAL and both record the open check, and
        the second item solves neither check again (#2629)."""
        from z3 import unknown

        processor = TestSolverBudget._processor(
            {"id": "a", "input": self._RADIO3},
            {"id": "b", "input": self._RADIO3, "precondition": [{"predicate": "a.outcome == 1"}]},
            {"id": "c", "input": self._RADIO3, "precondition": [{"predicate": "a.outcome == 1"}]},
        )
        budget = processor.engine.static_builder.solver_budget
        real = budget._check
        calls: dict[str, int] = {}

        def _check(solver, *, item_id, what):
            # Per item, the second per-item check is the ALWAYS check.
            if what == "reachability" and item_id in ("b", "c"):
                calls[item_id] = calls.get(item_id, 0) + 1
                if calls[item_id] == 2:
                    budget._record(item_id, what)
                    return unknown, True
            return real(solver, item_id=item_id, what=what)

        budget._check = _check
        result = self._run(processor)

        assert calls == {"b": 2}
        assert result.item_results["b"].per_item_status == "CONDITIONAL"
        assert result.item_results["c"].per_item_status == "CONDITIONAL"
        assert budget.undecided.get("b") == ["reachability"]
        assert budget.undecided.get("c") == ["reachability"]


class TestLevel4TiesNoneTestsToTheWalk:
    """#3202: an item asked only where an earlier one was left blank is dead code
    when that one refuses a blank. The accumulated check reads a None test as
    whether the walk left the item unanswered; the per-item verdict does not."""

    _RADIO = {"control": "Radio", "labels": {1: "one", 2: "two"}}

    @classmethod
    def _item(cls, item_id: str, *, gate: str = "", check: str = "", code: str = "") -> dict:
        return {
            "id": item_id,
            "input": cls._RADIO,
            **({"precondition": [{"predicate": gate}]} if gate else {}),
            **({"postcondition": [{"predicate": check}]} if check else {}),
            **({"codeBlock": code} if code else {}),
        }

    @staticmethod
    def _dead(*items: dict, init: str = "") -> list[str]:
        processor = TestSolverBudget._processor(*items, init=init)
        assert not any(i["severity"] == "error" for i in processor.to_issues())
        return [i["item_id"] for i in processor.to_issues(deep=True) if i["type"] == "accumulated_dead_code"]

    @staticmethod
    def _shown(*items: dict, init: str = "") -> set[str]:
        """Every item some walk over 1, 2 and a blank shows."""
        shown: set[str] = set()

        def walk(state: QMLState) -> None:
            item = FlowProcessor.from_cached_state(state).get_current_item(state)
            if item is None or item["id"] in state.get("walked", ()):
                return
            shown.add(item["id"])
            for answer in (1, 2, None):
                after = QMLState(copy.deepcopy(dict(state)))
                done = FlowProcessor.from_cached_state(after).process_item(after, item["id"], answer, source=SOURCE_RESPONDENT)
                if done["success"]:
                    after["walked"] = [*state.get("walked", ()), item["id"]]
                    walk(after)

        start = TestSolverBudget._processor(*items, init=init).state
        FlowProcessor(start)
        walk(start)
        return shown

    @pytest.mark.parametrize(
        ("check", "dead"),
        [("s.outcome is not None", True), ("s.outcome > 0", True), ("", False), ("s.outcome != 7", False)],
    )
    def test_a_blank_the_earlier_item_refuses_is_dead(self, check, dead):
        items = self._item("s", check=check), self._item("r", gate="s.outcome is None")
        assert self._dead(*items) == (["r"] if dead else [])
        assert ("r" in self._shown(*items)) is not dead
        verdicts = TestSolverBudget._processor(*items).get_item_classifications()
        assert verdicts["r"]["precondition"]["status"] == "CONDITIONAL"

    def test_a_later_check_on_the_answer_counts_too(self):
        """``s`` takes a blank, but ``m`` lets nobody past who left it."""
        items = self._item("s"), self._item("m", check="s.outcome is not None"), self._item("r", gate="s.outcome is None")
        assert self._dead(*items) == ["r"]
        assert "r" not in self._shown(*items)

    def test_the_publish_gate_reports_it_and_stays_open(self):
        qml = (
            "qmlVersion: '2.0'\nquestionnaire:\n  title: t\n  blocks:\n    - id: b\n      title: B\n      items:\n"
            "        - {id: s, kind: Question, title: s, input: {control: Radio, labels: {1: a, 2: b}},"
            " postcondition: [{predicate: s.outcome is not None}]}\n"
            "        - {id: r, kind: Question, title: r, input: {control: Radio, labels: {1: a, 2: b}},"
            " precondition: [{predicate: s.outcome is None}]}\n"
        )
        result = evaluate_publish_gate_content(qml)
        assert result.ok
        assert [(i["type"], i["item_id"]) for i in result.issues] == [("accumulated_dead_code", "r")]

    def test_code_that_empties_the_answer_keeps_the_item(self):
        items = (
            self._item("s", check="s.outcome is not None"),
            self._item("c", code="s.outcome = None"),
            self._item("r", gate="s.outcome is None"),
        )
        assert self._dead(*items) == []
        assert "r" in self._shown(*items)

    def test_code_that_answers_it_between_two_conditions_keeps_the_item(self):
        """``m`` finds ``s`` blank, then stores a number into it, and ``r`` finds
        it answered."""
        items = self._item("s"), self._item("m", check="s.outcome is None", code="s.outcome = 1"), self._item("r", gate="s.outcome is not None")
        assert self._dead(*items) == []
        assert "r" in self._shown(*items)

    def test_an_item_its_gate_may_skip_keeps_the_item(self):
        items = (
            self._item("a"),
            self._item("s", gate="a.outcome == 1", check="s.outcome is not None"),
            self._item("r", gate="s.outcome is None"),
        )
        assert self._dead(*items) == []
        assert "r" in self._shown(*items)

    def test_an_item_the_walk_asks_later_is_unanswered_and_then_answered(self):
        """``x`` is skipped, ``m`` finds it unanswered, ``k`` opens its gate, and
        ``r`` finds it answered: one state per walk would call ``r`` dead."""
        items = (
            self._item("s", code="v += 1"),
            self._item("x", gate="v == 2", code="v += 10"),
            self._item("m", check="x.outcome is None"),
            self._item("k", gate="v < 9", code="v += 1"),
            self._item("r", gate="x.outcome is not None"),
        )
        assert self._dead(*items, init="v = 0") == []
        assert "r" in self._shown(*items, init="v = 0")

    def test_an_item_behind_a_roster_that_opens_later_keeps_the_item(self):
        """The Roster asks nobody at its place, so ``x`` is skipped; ``m`` changes
        its mask, and the walk asks ``p`` and ``x`` after it."""
        doc = {
            "title": "t",
            "blocks": [
                {"id": "b1", "kind": "Group", "title": "B"},
                {"id": "team", "kind": "Roster", "title": "R", "iterateOver": "s.outcome", "labels": {1: "one"}},
                {"id": "b3", "kind": "Group", "title": "C"},
            ],
            "items": [
                {**self._item("s"), "blockId": "b1", "input": {"control": "Editbox", "min": 0, "max": 1}},
                {**self._item("p"), "blockId": "team", "_roster_block_id": "team", "_roster_iterate_over": "s.outcome", "_roster_labels": {1: "one"}},
                {**self._item("x", gate="p.outcome is not None"), "blockId": "b3"},
                {**self._item("m", check="x.outcome is None", code="s.outcome = 1"), "blockId": "b3"},
                {**self._item("r", gate="x.outcome is not None"), "blockId": "b3"},
            ],
        }
        doc["items"] = [{"kind": "Question", "title": i["id"], **i} for i in doc["items"]]
        processor = ValidationProcessor(QMLState(copy.deepcopy(doc)))
        assert [i["item_id"] for i in processor.to_issues(deep=True) if i["type"] == "accumulated_dead_code"] == []
        state = QMLState(doc)
        FlowProcessor(state)
        for item_id, answer in (("s", 0), ("m", 1), ("p", 1), ("x", 1)):
            current = FlowProcessor.from_cached_state(state).get_current_item(state)
            assert current["id"] == item_id
            assert FlowProcessor.from_cached_state(state).process_item(state, item_id, answer, source=SOURCE_RESPONDENT)["success"]
        assert FlowProcessor.from_cached_state(state).get_current_item(state)["id"] == "r"


class TestAWarningNeverCostsAVerdict:
    """The checks that can only warn run last, on an allowance of their own."""

    @staticmethod
    def _solver():
        from z3 import Context, Int, Solver

        ctx = Context()
        a = Int("a", ctx)
        solver = Solver(ctx=ctx)
        solver.add(a > 1, a < 9)
        return ctx, solver, a

    def test_neither_allowance_pays_for_the_other(self):
        from askalot_qml.z3.solver_budget import SolverBudget, _work_done
        from z3 import sat, unknown

        ctx, solver, _ = self._solver()
        budget = SolverBudget(total_work=10_000, warning_work=10_000)
        assert budget.check(solver, item_id="a", what="reachability") == sat
        with budget.for_warnings(ctx):
            before = _work_done(solver)
            while not budget.warnings_ended:
                budget.check(solver, item_id="a", what="uninitialized_read")
            assert _work_done(solver) - before >= 9_000
            assert budget.check(solver, item_id="a", what="uninitialized_read") == unknown
        assert budget.check(solver, item_id="b", what="reachability") == sat
        assert not budget.cut_short and budget.undecided == {}

    def test_a_cap_that_passes_in_a_warning_check_refuses_nothing(self):
        import time

        from askalot_qml.z3.solver_budget import SolverBudget
        from z3 import unknown

        ctx, solver, _ = self._solver()
        budget = SolverBudget()
        budget.end_by(time.monotonic() - 1)
        with budget.for_warnings(ctx):
            assert budget.check(solver, item_id="a", what="blank_answer") == unknown
        assert budget.warnings_ended and not budget.capped

    #: One thing for each check that only warns to ask, beside a real error.
    _ITEMS = (
        {"id": "s", "input": {"control": "Radio", "labels": {1: "one", 2: "two"}}},
        {
            "id": "o",
            "input": {"control": "Radio", "labels": {1: "one", 2: "two"}},
            "precondition": [{"predicate": "s.outcome == 1"}],
            "codeBlock": "v = s.outcome + 1",
        },
        {
            "id": "y",
            "input": {"control": "Radio", "labels": {1: "one", 2: "two"}},
            "precondition": [{"predicate": "o.outcome > 1"}, {"predicate": "v == 1"}],
            "postcondition": [{"predicate": "y.outcome + 1 > 0"}],
        },
        {
            "id": "never",
            "input": {"control": "Radio", "labels": {1: "one", 2: "two"}},
            "precondition": [{"predicate": "s.outcome == 7"}],
        },
    )

    def test_they_come_after_every_check_that_can_block(self, monkeypatch):
        from askalot_qml.z3.solver_budget import SolverBudget

        asked: list[tuple[str, bool]] = []
        real = SolverBudget._check

        def noting(budget, solver, *, item_id, what):
            asked.append((what, budget._allowance is budget._warnings))
            return real(budget, solver, item_id=item_id, what=what)

        monkeypatch.setattr(SolverBudget, "_check", noting)
        TestSolverBudget._processor(*self._ITEMS).to_issues(deep=True)
        only_warn = {"reference_safety", "uninitialized_read", "blank_answer"}
        assert {what for what, _ in asked} >= only_warn | {"reachability", "global", "dead_code"}
        assert all(apart == (what in only_warn) for what, apart in asked)
        first = min(i for i, (what, _) in enumerate(asked) if what in only_warn)
        assert all(what in only_warn for what, _ in asked[first:])

    def test_what_they_did_not_get_to_is_counted_once_and_blocks_nothing(self, monkeypatch):
        from askalot_qml.z3 import solver_budget

        whole = TestSolverBudget._processor(*self._ITEMS).to_issues(deep=True)
        monkeypatch.setattr(solver_budget, "WARNING_WORK", 1)
        short = TestSolverBudget._processor(*self._ITEMS).to_issues(deep=True)

        [said] = [i for i in short if i["type"] == "check_not_run"]
        assert said["severity"] == "warning" and said["item_id"] is None
        assert "1 read of a variable, 1 read of another item's answer and 1 test of a blank answer" in said["message"]
        errors = [i for i in whole if i["severity"] == "error"]
        assert errors and errors == [i for i in short if i["severity"] == "error"]
        assert not [i for i in short if i["type"] in ("validation_incomplete", "undecided_check")]


if __name__ == "__main__":
    pytest.main([__file__, "-v"])

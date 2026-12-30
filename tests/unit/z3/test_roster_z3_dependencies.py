#!/usr/bin/env python3
"""Unit tests for Roster Z3: iterateOver dependency wiring + U3 bit-guarded unroll.

This suite covers two coordinated Roster Z3 concerns:

## iterateOver dependency wiring (pre-U3, unchanged by U3)

StaticBuilder Pass 3 walks each Roster inner item's `_roster_iterate_over`
AST and registers the referenced items / variables as dependencies of the
inner item, so topology places roster items after their iterateOver source.
U3 is purely ADDITIVE — these dependency edges must remain byte-identical:

- Numeric-driven roster (Canonical Example B): inner items depend on the
  variable `family_mask` (set by q_family_count's codeBlock) AND
  transitively on q_family_count.
- Multiselect-driven roster (Canonical Example A): inner items depend
  directly on q_meals_eaten via the `q_meals_eaten.outcome` reference.
- Inner items keep their own precondition deps alongside iterateOver deps.
- The canonical scalar var per inner item is unchanged (one `item_{id}`
  Int); U3's per-iteration vars are ADDITIONAL, never a replacement.

## U3 bit-guarded unroll (this unit)

StaticBuilder Pass 3.5 emits exactly `len(labels)` bit-guarded copies of
each Roster inner item's domain/pre/post via the U2 conditionally-present
primitive:

- AE3: 4 label keys with an iterateOver that can set ≤2 bits → 4 copies
  emitted; the impossible iterations contribute constraints, no error.
- A typing error present per labelled iteration is caught under each
  iteration's `present` gate (single-pass would alias it to one var).
- Bits of iterateOver beyond `len(labels)` are silently ignored.
- `len(labels) == 1` → exactly one guarded copy.
- Bit-guard keying: `present(item, K) ⇔ (E / K) % 2 == 1` (literal
  power-of-2 mask K — linear int, no BitVec).
- Classification-safety: a bit-unset iteration is NOT NEVER / dead-code.
- A mask the model cannot lower (``2 ** n - 1`` where ``n`` takes more than 16
  values or a negative one, a comprehension whose length depends on an
  answer, a variable a loop computes) claims no ALWAYS and gives
  one warning naming the Roster (#2942); one it lowers gives none, and an
  impossible inner gate stays NEVER under either.
- Timing-shape: constraint count scales ~linearly with `len(labels)`.
- A Range inner item binds its own ``[low, high]`` pair per iteration
  (``item_{id}@iter{K}@lo`` / ``@hi``, #1474): each iteration's ends are
  bounded, and a contradiction is found in iteration 2.

These exercise the same pipeline ValidationProcessor uses, so a green suite
means roster questionnaires validate kind-aware without a worse-than-linear
constraint blow-up.
"""

import unittest
from pathlib import Path

import pytest
import yaml
from askalot_qml.core.qml_engine import QMLEngine
from askalot_qml.core.qml_loader import QMLLoader
from askalot_qml.core.validation_processor import ValidationProcessor
from askalot_qml.models.qml_state import QMLState
from askalot_qml.z3.static_builder import StaticBuilder

FIXTURES_DIR = Path(__file__).parent.parent.parent / "fixtures"


def _build_static(fixture_name: str) -> StaticBuilder:
    """Build a StaticBuilder directly from a fixture (loader → state →
    builder) — the construction ValidationProcessor uses for classification."""
    loader = QMLLoader(qml_dir=FIXTURES_DIR)
    return StaticBuilder(QMLState(loader.load_from_file(fixture_name)))


def _build_engine(fixture_name: str) -> QMLEngine:
    """Drive the full pipeline (loader → engine: builder and topology) the
    same way FlowProcessor / ValidationProcessor do at runtime."""
    loader = QMLLoader(qml_dir=FIXTURES_DIR)
    questionnaire = loader.load_from_file(fixture_name)
    return QMLEngine(QMLState(questionnaire))


class TestRosterIterateOverDependencies(unittest.TestCase):
    def test_numeric_roster_inner_items_depend_on_iter_var_and_outer_item(self):
        """Example B: iterateOver=family_mask. Each inner roster item should
        transitively depend on q_family_count (via the var:family_mask edge
        that's resolved through the codeBlock writing it)."""
        engine = _build_engine("roster_numeric.qml")
        topology = engine.topology
        deps_by_id = topology.dependencies  # already var-resolved to item ids

        for inner_id in ("q_member_name", "q_member_age"):
            self.assertIn(
                "q_family_count",
                deps_by_id.get(inner_id, set()),
                f"Roster inner item {inner_id} should depend on q_family_count "
                f"(transitively via var:family_mask)",
            )

        # Topological order places q_family_count BEFORE the inner roster
        # items, since family_mask is defined in q_family_count's codeBlock.
        topo = topology.get_topological_order()
        self.assertLess(topo.index("q_family_count"), topo.index("q_member_name"))
        self.assertLess(topo.index("q_family_count"), topo.index("q_member_age"))

    def test_var_node_present_in_raw_dependency_graph(self):
        """The raw dependency_graph (pre-resolution) carries the var:family_mask edge.
        This is what pre-/post-condition rendering and other downstream consumers
        that need un-resolved deps should see."""
        engine = _build_engine("roster_numeric.qml")
        raw = engine.static_builder.get_dependency_graph()
        for inner_id in ("q_member_name", "q_member_age"):
            self.assertIn("var:family_mask", raw.get(inner_id, set()))

    def test_multiselect_roster_inner_items_depend_directly_on_outer_item(self):
        """Example A: iterateOver=q_meals_eaten.outcome. Inner items should
        depend directly on q_meals_eaten."""
        engine = _build_engine("roster_multiselect.qml")
        topology = engine.topology
        deps_by_id = topology.dependencies

        for inner_id in ("q_satisfaction", "q_notes"):
            self.assertIn(
                "q_meals_eaten",
                deps_by_id.get(inner_id, set()),
                f"Roster inner item {inner_id} should carry q_meals_eaten dep",
            )

        topo = topology.get_topological_order()
        self.assertLess(topo.index("q_meals_eaten"), topo.index("q_satisfaction"))
        self.assertLess(topo.index("q_meals_eaten"), topo.index("q_notes"))

    def test_inner_precondition_dep_combines_with_iterate_over_dep(self):
        """If an inner item has its own precondition referencing an outer item,
        BOTH the iterateOver dep and the precondition dep contribute. The
        resolved view collapses both edges to the same item (q_family_count),
        and the raw graph keeps the var: edge separately."""
        engine = _build_engine("roster_inner_precondition.qml")
        topology = engine.topology
        deps_by_id = topology.dependencies

        # Resolved (post var:): both edges converge on q_family_count.
        age_deps = deps_by_id.get("q_member_age", set())
        self.assertIn("q_family_count", age_deps)

        # Raw graph keeps the iterateOver var: edge AND the precondition edge.
        raw = engine.static_builder.get_dependency_graph()
        age_raw = raw.get("q_member_age", set())
        self.assertIn("var:family_mask", age_raw)  # from iterateOver
        self.assertIn("q_family_count", age_raw)  # from precondition

    def test_single_canonical_z3_var_per_inner_item(self):
        """No unrolling: each inner item gets one Int variable, not one per label."""
        engine = _build_engine("roster_numeric.qml")

        # The static builder is the source-of-truth for item Z3 vars.
        # 3 items in roster_numeric.qml: q_family_count + 2 inner roster items.
        # We expect 3 Z3 vars, NOT 3 + (4 labels × 2 inner items) = 11.
        self.assertEqual(
            len(engine.static_builder.item_vars),
            3,
            "Expected one Z3 var per source item (no per-iteration unrolling)",
        )

    def test_no_cycle_introduced_by_iterate_over_dependency(self):
        """U1 loader rejects self-cycles. The Z3/topology layer should never
        see one, so cycle detection should agree."""
        engine = _build_engine("roster_numeric.qml")
        topology = engine.topology
        self.assertFalse(topology.has_cycles)


@pytest.mark.unit
@pytest.mark.z3
class TestRosterBitGuardedUnroll(unittest.TestCase):
    """U3: Roster bit-guarded unroll via the U2 conditionally-present
    primitive, exercised through the real loader → state → StaticBuilder
    pipeline ValidationProcessor uses.

    U3 makes the primitive's Roster caller fire: each inner item is
    re-emitted once per label-key, gated by the literal-power-of-2-mask
    bit-test. The emission is purely ADDITIVE — the canonical scalar var,
    item_order, item_details and the dependency graph are untouched (those
    invariants are pinned by the dependency-wiring class above and by
    test_static_builder's classification fingerprint)."""

    def test_ae3_four_labels_emit_four_bit_guarded_copies(self):
        """AE3: roster_numeric.qml has 4 label keys (1,2,4,8) and
        iterateOver=family_mask where family_mask = 2**count-1, count∈[1,4]
        — so at most 4 bits can ever be set. U3 emits exactly 4 bit-guarded
        copies per inner item regardless of how few bits a given respondent
        sets; the 'impossible' iterations contribute constraints (the
        present-definition) and raise no error."""
        builder = _build_static("roster_numeric.qml")
        for inner_id in ("q_member_name", "q_member_age"):
            # Every label key registered conditionally-present.
            for k in (1, 2, 4, 8):
                self.assertIn(
                    (inner_id, k),
                    builder._conditionally_present,
                    f"{inner_id} iteration k={k} must be conditionally-present",
                )
            # is_conditionally_present (classification-safety) reports True.
            self.assertTrue(builder.is_conditionally_present(inner_id))
            # Exactly 4 distinct per-iteration present Bools were created.
            iter_bools = {
                k for (iid, k) in builder._present_vars if iid == inner_id
            }
            self.assertEqual(iter_bools, {1, 2, 4, 8})

    def test_bit_guard_uses_literal_power_of_two_mask(self):
        """The present Bool is DEFINED by `(E / K) % 2 == 1` with K the
        literal power-of-2 label key — a div/mod-by-constant linear int test,
        never a BitVec. We assert structurally: for each label key K there is
        a constraint equating present(item,K) to a Boolean built from `/ K`
        and `% 2`, and no Z3 BitVec sort appears anywhere in the model."""
        from z3 import is_bv_sort

        builder = _build_static("roster_numeric.qml")
        # No constraint anywhere uses a bit-vector sort (integer model only).
        for c in builder.constraints + builder.domain_constraints:
            for sub in _walk_z3(c):
                self.assertFalse(
                    is_bv_sort(sub.sort()) if hasattr(sub, "sort") else False,
                    "U3 must stay in linear integer arithmetic (no BitVec)",
                )
        # For label key K=4 (the 3rd iteration), the present-definition
        # constraint mentions division by the literal 4 and mod by 2.
        present_4 = builder._present_var("q_member_name", 4)
        defs = [
            c
            for c in builder.constraints
            if _mentions(c, present_4.get_id())
        ]
        self.assertTrue(
            defs, "expected a present(q_member_name, 4) definition constraint"
        )
        joined = " ".join(str(c) for c in defs)
        self.assertIn("4", joined)  # literal mask K
        self.assertIn("2", joined)  # % 2 bit isolation

    def test_per_iteration_typing_error_detected(self):
        """A postcondition INFEASIBLE against the inner item's own domain is
        re-emitted under EVERY label-key's present gate. The single-canonical
        model aliases all iterations to one var; U3 binds a fresh per-iteration
        var per key, so the infeasibility is independently provable for each
        labelled iteration (the whole point of the unit). We assert the
        per-iteration postcondition constraints exist for every key and that
        each is jointly UNSAT with its present gate + domain."""
        from z3 import And, Solver, sat

        builder = _build_static("roster_typing_error.qml")
        for k in (1, 2, 4, 8):
            self.assertIn(("q_rating", k), builder._conditionally_present)
            present_k = builder._present_var("q_rating", k)
            # Domain (0..5) + postcondition (>100) for THIS iteration, forced
            # present — must be UNSAT (the typing error, per iteration).
            iter_constraints = [
                c
                for c in builder.constraints + builder.domain_constraints
                if _mentions(c, present_k.get_id())
            ]
            self.assertTrue(
                iter_constraints,
                f"iteration k={k} must contribute present-gated constraints",
            )
            s = Solver(ctx=builder.ctx)
            s.add(present_k)  # force this iteration drawn
            for c in iter_constraints:
                s.add(c)
            self.assertNotEqual(
                s.check(),
                sat,
                f"iteration k={k}: domain∧postcondition must be UNSAT "
                f"(rating∈[0,5] ∧ rating>100)",
            )

    def test_bits_beyond_labels_silently_ignored(self):
        """R8: the unroll universe is EXACTLY the declared label keys. An
        iterateOver that can set bits beyond len(labels) (family_mask up to
        2**4-1 = 15 vs only 4 labels) emits exactly len(labels) copies — the
        high bits are never magnitude-validated, capped, or errored."""
        builder = _build_static("roster_numeric.qml")
        for inner_id in ("q_member_name", "q_member_age"):
            keys = {k for (iid, k) in builder._conditionally_present if iid == inner_id}
            self.assertEqual(
                keys,
                {1, 2, 4, 8},
                "exactly the declared label keys — no bit beyond len(labels)",
            )

    def test_single_label_emits_exactly_one_copy(self):
        """Edge: len(labels) == 1 → exactly one guarded copy (lower bound of
        the linear-in-len(labels) unroll)."""
        builder = _build_static("roster_single_label.qml")
        keys = {k for (iid, k) in builder._conditionally_present if iid == "q_detail"}
        self.assertEqual(keys, {1})
        self.assertTrue(builder.is_conditionally_present("q_detail"))

    def test_dependency_edges_unchanged_by_unroll(self):
        """U3 is additive: the iterateOver dependency edges and topo order
        are byte-identical to the pre-U3 (dependency-wiring) expectation."""
        engine = _build_engine("roster_numeric.qml")
        topology = engine.topology
        deps = topology.dependencies
        for inner_id in ("q_member_name", "q_member_age"):
            self.assertIn("q_family_count", deps.get(inner_id, set()))
        topo = topology.get_topological_order()
        self.assertLess(topo.index("q_family_count"), topo.index("q_member_name"))
        self.assertFalse(topology.has_cycles)
        # Canonical scalar var count unchanged (per-iteration vars are NOT in
        # item_vars — they are local Ints): 3 source items, 3 item_vars.
        self.assertEqual(len(engine.static_builder.item_vars), 3)

    def test_classification_safety_no_never_or_dead_code(self):
        """A bit-unset iteration is sampling-absent, NOT NEVER / dead-code
        (the U2 classification-safety tag, now actually exercised because U3
        registers the keys). Roster inner items must not regress to NEVER or
        appear in dead-code output."""
        from askalot_qml.z3.item_classifier import ItemClassifier
        from askalot_qml.z3.path_based_validation import PathBasedValidator

        engine = _build_engine("roster_numeric.qml")
        topology = engine.topology
        builder = engine.static_builder
        classifier = ItemClassifier(builder)
        for inner_id in ("q_member_name", "q_member_age"):
            status = classifier.classify_item(inner_id)["precondition"]["status"]
            self.assertNotEqual(status, "NEVER", f"{inner_id} must not be NEVER")
        dead = PathBasedValidator(builder, topology).validate().dead_code_items
        self.assertNotIn("q_member_name", dead)
        self.assertNotIn("q_member_age", dead)

    def test_constraint_count_scales_linearly_with_label_count(self):
        """Timing-shape guard (plan EXECUTION NOTE): U3 deliberately trades
        the prior flat single-pass for linear-in-len(labels) work. We assert
        the constraint delta is ~linear in len(labels) and flag an
        UNEXPECTED super-linear (e.g. quadratic) blow-up.

        roster_numeric.qml has 4 labels and 2 inner items with NO
        pre/postconditions, so the U3 delta is exactly the bit-guard
        present-definitions: 2 inner × 4 labels = 8. The point is the SHAPE
        (≈ inner_items × len(labels)), not an exact pin — a quadratic bug
        would land at ~inner × labels² and trip the upper bound."""
        builder = _build_static("roster_numeric.qml")
        inner_items = ("q_member_name", "q_member_age")
        n_labels = 4
        # Count present-definition constraints (the per-iteration bit-guard).
        present_ids = {
            builder._present_var(iid, k).get_id()
            for iid in inner_items
            for k in (1, 2, 4, 8)
        }
        defs = [
            c
            for c in builder.constraints
            if any(_mentions(c, pid) for pid in present_ids)
        ]
        n = len(defs)
        linear = len(inner_items) * n_labels  # = 8
        # Lower bound: at least one bit-guard per (item, label) — linear.
        self.assertGreaterEqual(n, linear)
        # Upper bound: stay well below quadratic-in-labels. A quadratic bug
        # (inner × labels²) would be 2*16 = 32; allow generous linear slack
        # (pre/post would add O(inner×labels) too, still linear) but trip
        # anything approaching the quadratic regime.
        self.assertLess(
            n,
            len(inner_items) * n_labels * n_labels,
            f"constraint count {n} is super-linear in len(labels)={n_labels} "
            f"— suspected accidental quadratic unroll",
        )


def _walk_z3(expr):
    """Yield expr and all its sub-expressions (Z3 AST DFS)."""
    stack = [expr]
    seen = set()
    while stack:
        e = stack.pop()
        try:
            eid = e.get_id()
        except Exception:
            continue
        if eid in seen:
            continue
        seen.add(eid)
        yield e
        try:
            stack.extend(e.children())
        except Exception:
            pass


def _mentions(expr, target_id: int) -> bool:
    """True iff the Z3 AST `expr` contains a sub-expression with `target_id`."""
    return any(
        sub.get_id() == target_id
        for sub in _walk_z3(expr)
        if hasattr(sub, "get_id")
    )


@pytest.mark.unit
@pytest.mark.z3
class TestRosterRangeInnerItem(unittest.TestCase):
    """A Range inner item is a ``[low, high]`` pair per iteration (#1474): the
    unroll binds ``item_{id}@iter{K}@lo`` / ``@hi`` under each key's present
    gate, bounded by the pair domain, and re-lowers ``outcome.low`` /
    ``outcome.high`` (#1755) onto that iteration's ends."""

    def _iteration(self, builder: StaticBuilder, k: int) -> list:
        present_k = builder._present_var("q_span", k)
        return [
            c
            for c in builder.constraints + builder.domain_constraints
            if _mentions(c, present_k.get_id())
        ]

    def test_each_iteration_binds_its_own_bounded_ends(self):
        from z3 import Int, Solver, unsat

        builder = _build_static("range_roster.qml")
        self.assertNotIn("q_span", builder.item_vars)
        for k in (1, 2):
            lo = Int(f"item_q_span@iter{k}@lo", builder.ctx)
            hi = Int(f"item_q_span@iter{k}@hi", builder.ctx)
            domain = [
                c
                for c in builder.domain_constraints
                if _mentions(c, builder._present_var("q_span", k).get_id())
            ]
            for escape in (lo < 0, hi > 10, lo > hi):
                s = Solver(ctx=builder.ctx)
                s.add(builder._present_var("q_span", k), *domain, escape)
                self.assertEqual(s.check(), unsat, f"k={k}: {escape}")

    def test_the_contradiction_is_found_in_the_second_iteration(self):
        from z3 import Solver, unsat

        builder = _build_static("range_roster.qml")
        constraints = self._iteration(builder, 2)
        self.assertTrue(any("item_q_span@iter2@lo" in str(c) for c in builder.constraints))
        s = Solver(ctx=builder.ctx)
        s.add(builder._present_var("q_span", 2), *constraints)
        self.assertEqual(s.check(), unsat)


def _driven_by(
    mask: str, driver: dict, *, gate: str | None = None, code: str | None = None, item: dict | None = None
) -> ValidationProcessor:
    """``n`` (its input ``driver``, or the whole ``item``), then a Roster ``people`` over ``mask`` with
    one Radio ``q``, then ``z``."""
    radio = {"control": "Radio", "labels": {1: "yes", 2: "no"}}
    n = item or {"id": "n", "kind": "Question", "title": "n", "input": driver}
    q = {"id": "q", "kind": "Question", "title": "q", "input": radio}
    if code:
        n["codeBlock"] = code
    if gate:
        q["precondition"] = [{"predicate": gate}]
    questionnaire = {
        "title": "t",
        "codeInit": "m = 0",
        "blocks": [
            {"id": "b1", "kind": "Group", "title": "B", "items": [n]},
            {"id": "people", "kind": "Roster", "title": "R", "iterateOver": mask,
             "labels": {1: "one", 2: "two", 4: "three"}, "items": [q]},
            {"id": "b2", "kind": "Group", "title": "E",
             "items": [{"id": "z", "kind": "Question", "title": "z", "input": radio}]},
        ],
    }
    source = yaml.safe_dump({"qmlVersion": "2.0", "questionnaire": questionnaire}, sort_keys=False)
    return ValidationProcessor(QMLState(QMLLoader().load_from_string(source)))


_COUNT = {"control": "Editbox", "min": 0, "max": 3}
_FLAG = {"control": "Radio", "labels": {0: "no", 1: "yes"}}


def _roster_warnings(processor: ValidationProcessor) -> list[tuple[str, str]]:
    return [(i["type"], i["severity"]) for i in processor.to_issues() if i["item_id"] == "people"]


@pytest.mark.unit
@pytest.mark.z3
@pytest.mark.parametrize(
    ("mask", "driver", "code", "construct"),
    [
        # One case per early exit of the unroll: an operator (a power by an
        # answer with more values than it is written out for), and a
        # comprehension whose length depends on an answer.
        ("2 ** n.outcome - 1", {"control": "Editbox", "min": 0, "max": 16}, None, "the operator '**'"),
        ("2 ** n.outcome - 1", {"control": "Editbox", "min": -1, "max": 3}, None, "the operator '**'"),
        ("sum([k for k in [1, 2, 4] if n.outcome == 1])", _FLAG, None, "a call (sum)"),
        # Lowered as an Int, but no code form the model verifies made it.
        ("m", _COUNT, "for i in range(3):\n    m += 1", "'m' (computed with a for loop)"),
    ],
)
def test_a_mask_the_model_cannot_lower_claims_no_always(mask, driver, code, construct):
    """#2942: a respondent may skip the whole Roster, so its ungated item is
    CONDITIONAL, and one warning names the Roster and what it uses."""
    processor = _driven_by(mask, driver, code=code)

    assert processor.get_item_classifications()["q"]["precondition"]["status"] == "CONDITIONAL"
    warnings = [i for i in processor.to_issues() if i["item_id"] == "people"]
    assert [(w["type"], w["severity"]) for w in warnings] == [
        ("inexact_condition" if code else "skipped_condition", "warning")
    ]
    assert "Roster 'people' has an iterateOver" in warnings[0]["message"]
    assert construct in warnings[0]["message"]
    assert processor.get_item_classifications()["z"]["precondition"]["status"] == "ALWAYS"


@pytest.mark.unit
@pytest.mark.z3
@pytest.mark.parametrize(
    ("mask", "driver", "code"),
    [
        ("n.outcome", {"control": "Checkbox", "labels": {1: "a", 2: "b", 4: "c"}}, None),
        ("n.outcome * 2 + 1", _COUNT, None),
        # A count's mask, written out per value (#3090): off the answer, at the
        # widest range it is written out for, and through a variable.
        ("2 ** n.outcome - 1", _COUNT, None),
        ("2 ** n.outcome - 1", {"control": "Editbox", "min": 0, "max": 15}, None),
        ("m", _COUNT, "m = 2 ** n.outcome - 1"),
        ("m", _COUNT, "m = 1 if n.outcome == 1 else 3 if n.outcome == 2 else 7 if n.outcome == 3 else 0"),
    ],
)
def test_a_mask_the_model_lowers_gives_no_warning(mask, driver, code):
    """The last case spells a count's mask out by hand."""
    processor = _driven_by(mask, driver, code=code)

    # Lowered, not merely unreported.
    assert processor.engine.static_builder._roster_presence["people"] is not None
    assert _roster_warnings(processor) == []
    assert processor.get_item_classifications()["q"]["precondition"]["status"] == "CONDITIONAL"


@pytest.mark.unit
@pytest.mark.z3
def test_a_mask_is_tested_once_per_run_of_consecutive_keys():
    """One test per key made a Roster of 20 keys and 20 checked items take 16 s, not 1 s."""
    processor = _driven_by("n.outcome", {"control": "Checkbox", "labels": {1: "a", 2: "b", 4: "c"}})
    presence = processor.engine.static_builder._roster_presence["people"]

    assert str(presence).count("%") == 1


@pytest.mark.unit
@pytest.mark.z3
@pytest.mark.parametrize(
    ("mask", "shape", "named"),
    [
        ("n.outcome[7]", {"kind": "QuestionGroup", "questions": ["a", "b"]}, "Subscript"),
        ("n.outcome", {"kind": "QuestionGroup", "questions": ["a", "b"]}, "the QuestionGroup 'n'"),
        ("n.outcome[0]", {"kind": "MatrixQuestion", "rows": ["a"], "columns": ["b"]}, "Subscript, the MatrixQuestion 'n'"),
    ],
)
def test_a_mask_inside_the_grammar_names_what_did_not_lower(mask, shape, named):
    """The warning names the cause as a condition's ``skipped_condition`` does."""
    processor = _driven_by(mask, {}, item={"id": "n", "title": "n", "input": _FLAG, **shape})

    (warning,) = [i for i in processor.to_issues() if i["item_id"] == "people"]
    assert warning["type"] == "skipped_condition"
    assert f"because it uses {named}, which" in warning["message"]


@pytest.mark.unit
@pytest.mark.z3
@pytest.mark.parametrize(
    "scope",
    [
        {"kind": "Roster", "iterateOver": "x.outcome", "labels": {1: "one", 2: "two"}},
        {"kind": "Group", "count": 1},
    ],
    ids=["roster_item", "capped_member"],
)
def test_a_none_test_of_a_scoped_answer_is_verified(scope):
    """#2784: a None test of a Roster item's or a capped member's answer finds
    an impossible gate after the block and an impossible check inside it, and
    a gate that holds with and without an answer is always open."""
    radio = {"control": "Radio", "labels": {1: "yes", 2: "no"}}

    def ask(item: str, **extra) -> dict:
        return {"id": item, "kind": "Question", "title": item, "input": radio, **extra}

    def when(predicate: str) -> list[dict]:
        return [{"predicate": predicate}]

    blocks = [
        {"id": "b1", "kind": "Group", "title": "B", "items": [
            ask("x", input={"control": "Checkbox", "labels": {1: "one", 2: "two"}})
        ]},
        {"id": "s", "title": "S", **scope, "items": [
            ask("p"), ask("q", postcondition=when("q.outcome is not None and q.outcome == 9"))
        ]},
        {"id": "b2", "kind": "Group", "title": "E", "items": [
            ask("never", precondition=when("p.outcome is not None and p.outcome == 9")),
            ask("always", precondition=when("p.outcome is None or p.outcome <= 2")),
            ask("some", precondition=when("p.outcome is None or p.outcome == 1")),
        ]},
    ]
    source = yaml.safe_dump({"qmlVersion": "2.0", "questionnaire": {"title": "t", "blocks": blocks}}, sort_keys=False)
    processor = ValidationProcessor(QMLState(QMLLoader().load_from_string(source)))

    classes = processor.get_item_classifications()
    assert {i: classes[i]["precondition"]["status"] for i in ("never", "always", "some")} == {
        "never": "NEVER", "always": "ALWAYS", "some": "CONDITIONAL"
    }
    assert classes["q"]["postcondition"]["invariant"] == "INFEASIBLE"
    assert "skipped_condition" not in {i["type"] for i in processor.to_issues()}


@pytest.mark.unit
@pytest.mark.z3
@pytest.mark.parametrize("mask", ["2 ** n.outcome - 1", "n.outcome"])
def test_an_impossible_inner_gate_is_never_under_any_mask(mask):
    processor = _driven_by(mask, _COUNT, gate="n.outcome == 9")

    assert processor.get_item_classifications()["q"]["precondition"]["status"] == "NEVER"

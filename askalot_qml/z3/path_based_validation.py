"""
PathBasedValidator - Path-Based Validation for QML Questionnaires

Implements accumulated reachability analysis from the thesis:
    A_i := B ∧ ∧{j∈Pred(i)}(P_j ⇒ Q_j)

Where:
- B: Base constraints (domain constraints for all outcome variables)
- Pred(i): Set of predecessor items in the topological order
- P_j, Q_j: Precondition and postcondition for predecessor item I_j

An item is accumulated-reachable if SAT(A_i ∧ P_i).
If UNSAT(A_i ∧ P_i) for a CONDITIONAL item, it is dead code.

This is the third and most thorough level of the validation hierarchy:
1. Per-item validation - checks each item independently
2. Global validation - checks if any valid completion exists
3. Path-based validation - detects dead code from accumulated constraints

Reference: askalot-io/docs thesis/chapters/comprehensive_validation.tex, Definition 2.5
"""

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from z3 import BoolRef, Not, Solver, unknown, unsat

from askalot_qml.z3.solver_budget import pushed
from askalot_qml.z3.static_builder import StaticBuilder

#: The base the per-item checks run over (``base_solver``: B only), for the budget's per-gate memory.
_GATE_SCOPE = "path_based.per_item"

if TYPE_CHECKING:
    from askalot_qml.core.qml_topology import QMLTopology


@dataclass
class ItemReachabilityResult:
    """Result of accumulated reachability check for a single item."""

    item_id: str
    per_item_status: str  # ALWAYS, CONDITIONAL, NEVER (from per-item check)
    accumulated_reachable: bool
    is_dead_code: bool  # True if CONDITIONAL per-item but not accumulated-reachable
    predecessors: list[str] = field(default_factory=list)
    message: str = ""


@dataclass
class PathValidationResult:
    """Result of path-based validation for entire questionnaire."""

    has_dead_code: bool
    dead_code_items: list[str] = field(default_factory=list)
    item_results: dict[str, ItemReachabilityResult] = field(default_factory=dict)
    message: str = ""


class PathBasedValidator:
    """
    Path-based validation for detecting dead code in questionnaires.

    Detects items that are CONDITIONAL per-item (precondition can be satisfied
    in isolation) but become unreachable due to accumulated postconditions
    from predecessor items.

    Example from thesis:
        I_1: postcondition Q_1 = (S_1 > 50)
        I_2: precondition P_2 = (S_1 < 30)

        Per-item: P_2 is CONDITIONAL (SAT for S_1 < 30)
        Accumulated: A_2 ∧ P_2 = B ∧ (S_1 > 50) ∧ (S_1 < 30) is UNSAT
        Result: I_2 is dead code

    Theorem (Global Necessary): If UNSAT(F), then all paths are invalid.
    Theorem (Global Not Sufficient): SAT(F) doesn't guarantee all items reachable.
    """

    def __init__(self, builder: StaticBuilder, topology: QMLTopology):
        """
        Initialize path-based validator.

        Args:
            builder: StaticBuilder with compiled constraints and item details
            topology: QMLTopology with dependency graph and topological order
        """
        self.logger = logging.getLogger(__name__)
        self.builder = builder
        self.topology = topology
        self.ctx = builder.ctx

    def validate(self) -> PathValidationResult:
        """
        Perform path-based validation on all items.

        For each item with CONDITIONAL precondition:
        1. Compute Pred(i) = predecessors in topological order
        2. Build A_i = B ∧ ∧{j∈Pred(i)}(P_j ⇒ Q_j)
        3. Check SAT(A_i ∧ P_i)
        4. If UNSAT, item is dead code

        Returns:
            PathValidationResult with dead code detection results
        """
        item_results = {}
        dead_code_items = []
        topological_order = self.topology.get_topological_order() or []

        # Pre-compile each item's (P_i, P_i ⇒ Q_i) once, so an item that is a
        # predecessor of M others is not recompiled M times. After the build a
        # compile depends only on its item and conditions, so the formula held
        # here is the one a per-check compile would answer, up to the names of
        # the symbols a compile mints fresh (StaticBuilder._compile_conditions).
        # The implication is left out when P_i did not lower whole
        # (StaticBuilder.item_implication): a wider P_i would assume Q_i where
        # the real gate is false and report a reachable item as dead code.
        base = self.builder.get_domain_base()
        gates: dict[str, BoolRef] = {
            iid: self.builder.compile_conditions(iid, details["preconditions"], kind="precondition")
            for iid, details in self.builder.item_details.items()
        }

        # A None test of an earlier item X is a free choice of its own condition
        # (``answered@X#n``). The accumulated check ties it to whether the walk
        # left X unanswered, so an item asked only where X was left blank is
        # dead when X refuses a blank. An item the walk may skip and ask later
        # is left out: a condition run between the two finds it unanswered and a
        # later one answered, which one choice per walk cannot hold.
        position = {
            iid: place for place, iid in enumerate(topological_order) if not self.builder.may_be_asked_later(iid)
        }

        implications = {iid: self.builder.item_implication(iid) for iid in gates}
        # Searching a formula for its None tests costs as much as reading it, so
        # only the items that have one are searched.
        none_tested = self.builder.items_with_none_tests()

        def by_world(iid: str, formula: BoolRef) -> BoolRef:
            if iid not in none_tested:
                return formula
            return self.builder.none_tests_by_world(formula, position, skippable=True)

        #: item id -> (P_i, P_i as the accumulated check reads it, P_i ⇒ Q_i)
        compiled_conditions: dict[str, tuple[BoolRef, BoolRef, BoolRef]] = {
            iid: (gate, by_world(iid, gate), by_world(iid, implications[iid])) for iid, gate in gates.items()
        }

        # Two solvers, each asserting B once. ``base_solver`` holds only B and
        # answers the per-item checks inside push()/pop(). ``prefix_solver``
        # holds the accumulated prefix: Pred(i) is the topological prefix, so
        # Pred(i+1) = Pred(i) ∪ {i} and each item's implication is asserted
        # once, after its own check, and never popped (#2041): O(items)
        # solver.add calls for the pass, where re-asserting each item's
        # predecessors inside its own scope would be O(items²).
        #
        # Pred(i) is every item earlier in the topological order, not only
        # I_i's data-flow ancestors. Accumulating a non-ancestor's implication
        # is sound: when P_j is unsatisfiable it is vacuous, and when P_j is
        # always true (an always-present sibling) Q_j constrains every
        # execution reaching I_i — which is how a tax-bracket postcondition on
        # a sibling makes a low-income item dead. Dead code therefore depends
        # on the order; QMLTopology's stable-Kahn order (by QML file index, the
        # one FlowProcessor follows) makes it reproducible.
        base_solver = Solver(ctx=self.ctx)
        base_solver.add(base)
        prefix_solver = Solver(ctx=self.ctx)
        prefix_solver.add(base)
        # Per-item checks are solved once per distinct precondition formula
        # (the budget's ``check_gate``). A block's gate is composed into each
        # member, so a 786-item questionnaire holds only a few hundred
        # distinct P_i; Z3 hash-conses ASTs, so equal formulas share an id
        # within the builder's context.

        for idx, item_id in enumerate(topological_order):
            result = self._check_item_reachability(
                item_id,
                topological_order[:idx],
                base_solver,
                prefix_solver,
                compiled_conditions,
            )
            item_results[item_id] = result

            if result.is_dead_code:
                dead_code_items.append(item_id)

            compiled = compiled_conditions.get(item_id)
            if compiled is not None:
                prefix_solver.add(compiled[2])

        has_dead_code = len(dead_code_items) > 0
        message = (
            f"Found {len(dead_code_items)} dead code items."
            if has_dead_code
            else "No dead code found."
        )

        return PathValidationResult(
            has_dead_code=has_dead_code,
            dead_code_items=dead_code_items,
            item_results=item_results,
            message=message,
        )

    def _check_item_reachability(
        self,
        item_id: str,
        predecessors: list[str],
        base_solver: Solver,
        prefix_solver: Solver,
        compiled_conditions: dict[str, tuple[BoolRef, BoolRef, BoolRef]],
    ) -> ItemReachabilityResult:
        """
        Check accumulated reachability for a single item.

        Args:
            item_id: The item to check
            predecessors: Pred(i), every item before this one in the
                topological order
            base_solver: Solver holding only the domain base B; every check
                here is wrapped in ``push()`` / ``pop()``.
            prefix_solver: Solver holding B and the implications of every
                item before this one in the topological order, i.e. A_i. The
                caller adds this item's implication after the check.
            compiled_conditions: Per item, P_i, P_i with its None tests tied to
                the walk (``none_tests_by_world``) and P_i ⇒ Q_i.

        Returns:
            ItemReachabilityResult for this item
        """
        details = self.builder.item_details.get(item_id)
        if not details:
            return ItemReachabilityResult(
                item_id=item_id,
                per_item_status="UNKNOWN",
                accumulated_reachable=True,
                is_dead_code=False,
                message="Item not found in builder details",
            )

        # First, get per-item precondition status (pre-compiled in validate()).
        P_i, P_i_by_world, _ = compiled_conditions[item_id]

        per_item_status = self._per_item_status(item_id, P_i, base_solver)
        if per_item_status is None:
            # Whether P_i can hold at all is undecided (#2561): no accumulated
            # finding can then blame earlier answers, so nothing is claimed.
            return ItemReachabilityResult(
                item_id=item_id,
                per_item_status="CONDITIONAL",
                accumulated_reachable=True,
                is_dead_code=False,
                predecessors=predecessors,
                message="Reachability was not decided within the solver budget",
            )

        # If per-item is NEVER, no need to check accumulated (already unreachable)
        if per_item_status == "NEVER":
            return ItemReachabilityResult(
                item_id=item_id,
                per_item_status=per_item_status,
                accumulated_reachable=False,
                is_dead_code=False,  # NEVER is a per-item issue, not dead code
                predecessors=predecessors,
                message="Item is NEVER reachable (per-item check)",
            )

        # If per-item is ALWAYS, check accumulated reachability for completeness
        # but it cannot be dead code (ALWAYS items are always reachable)
        if per_item_status == "ALWAYS" and not predecessors:
            return ItemReachabilityResult(
                item_id=item_id,
                per_item_status=per_item_status,
                accumulated_reachable=True,
                is_dead_code=False,
                predecessors=predecessors,
                message="Item is ALWAYS reachable with no dependencies",
            )

        # Check SAT(A_i ∧ P_i): the prefix solver already holds A_i.
        with pushed(prefix_solver):
            prefix_solver.add(P_i_by_world)
            accumulated_result = self.builder.solver_budget.check(prefix_solver, item_id=item_id, what="dead_code")
        accumulated_reachable = accumulated_result != unsat
        accumulated_undecided = accumulated_result == unknown

        # Dead code: CONDITIONAL per-item but not accumulated-reachable.
        #
        # Classification-safety: an item registered as conditionally-present
        # (capped-Group draw / Roster bit) is selection-absent by design, not
        # dead code. Accumulated predecessor postconditions
        # making its precondition unsatisfiable just means it is not drawn on
        # those paths — legitimate, never a design error. Exclude it from
        # dead-code regardless of accumulated reachability (the core C4
        # regression guard: a reachable-but-never-drawn item is not dead).
        is_conditionally_present = self.builder.is_conditionally_present(item_id)
        is_dead_code = (
            per_item_status == "CONDITIONAL"
            and not accumulated_reachable
            and not is_conditionally_present
        )

        if is_dead_code:
            message = (
                f"Dead code: Precondition is CONDITIONAL but becomes "
                f"unreachable due to accumulated postconditions from: "
                f"{', '.join(predecessors)}"
            )
        elif not accumulated_reachable and per_item_status == "ALWAYS":
            message = (
                "Warning: ALWAYS reachable per-item but accumulated constraints "
                "make it unreachable. This may indicate conflicting postconditions."
            )
        elif accumulated_undecided:
            message = "Accumulated reachability was not decided within the solver budget"
        else:
            message = "Item is reachable under accumulated constraints"

        return ItemReachabilityResult(
            item_id=item_id,
            per_item_status=per_item_status,
            accumulated_reachable=accumulated_reachable,
            is_dead_code=is_dead_code,
            predecessors=predecessors,
            message=message,
        )

    def _per_item_status(self, item_id: str, P_i: BoolRef, base_solver: Solver) -> str | None:
        """NEVER, ALWAYS or CONDITIONAL for P_i over B; ``None`` if undecided.

        Each check is solved once per distinct P_i: the budget's
        ``check_gate`` remembers its answer by P_i's AST id, and an undecided
        one is still recorded as an ``undecided_check`` for every item behind
        the gate (#2629). An undecided ALWAYS check answers CONDITIONAL: it
        claims only that P_i can hold.
        """
        budget = self.builder.solver_budget
        # SAT(B ∧ P_i)? Not ``== sat``: an undecided check claims nothing, so
        # it must not read as NEVER.
        reachable = budget.check_gate(base_solver, P_i, scope=_GATE_SCOPE, item_id=item_id, what="reachability")
        if reachable == unknown:
            return None
        if reachable == unsat:
            return "NEVER"
        # UNSAT(B ∧ ¬P_i)?
        always = budget.check_gate(base_solver, Not(P_i), scope=_GATE_SCOPE, item_id=item_id, what="reachability")
        return "ALWAYS" if always == unsat else "CONDITIONAL"

    def get_dead_code_items(self) -> list[str]:
        """
        Get list of dead code items.

        Convenience method that returns only the dead code item IDs.

        Returns:
            List of item IDs that are dead code
        """
        result = self.validate()
        return result.dead_code_items

    def debug_dump(self) -> str:
        """Generate debug output."""
        result = self.validate()

        lines = []
        lines.append("=" * 60)
        lines.append("PATH-BASED VALIDATION (Accumulated Reachability)")
        lines.append("=" * 60)
        lines.append(
            f"\nStatus: {'DEAD CODE DETECTED' if result.has_dead_code else 'ALL REACHABLE'}"
        )
        lines.append(f"Message: {result.message}")

        if result.dead_code_items:
            lines.append("\nDead Code Items:")
            for item_id in result.dead_code_items:
                item_result = result.item_results.get(item_id)
                if item_result:
                    lines.append(f"  - {item_id}: {item_result.message}")

        lines.append("\nItem Reachability Summary:")
        for item_id, item_result in result.item_results.items():
            status = "DEAD" if item_result.is_dead_code else "OK"
            acc = "✓" if item_result.accumulated_reachable else "✗"
            preds = (
                f" (deps: {', '.join(item_result.predecessors)})"
                if item_result.predecessors
                else ""
            )
            lines.append(
                f"  {item_id}: per-item={item_result.per_item_status}, "
                f"accumulated={acc}, status={status}{preds}"
            )

        return "\n".join(lines)

import logging
from typing import Any

from askalot_common.profiling import profile_block
from z3 import (
    Not,
    Solver,
    sat,
    unsat,
)

from askalot_qml.z3.static_builder import StaticBuilder

#: The base the precondition checks run over (the reachability base), for the budget's per-gate memory.
_GATE_SCOPE = "item_classifier.reachability"


class ItemClassifier:
    """
    Computes separate classifications for each item:
    - Precondition reachability: ALWAYS | CONDITIONAL | NEVER
    - Postcondition invariant (relative to P): TAUTOLOGICAL | CONSTRAINING | INFEASIBLE
    - Global Q flags: q_globally_true | q_globally_false
    """

    def __init__(self, builder: StaticBuilder):
        self.logger = logging.getLogger(__name__)
        self.builder = builder
        self.ctx = builder.ctx

    def classify_item(
        self,
        item_id: str,
        *,
        reachability_solver: Solver | None = None,
        full_solver: Solver | None = None,
    ) -> dict[str, Any]:
        """Classify a single item using Z3 SMT solver.

        ``reachability_solver`` / ``full_solver`` are optional persistent solvers
        with the reachability / full base already asserted. When classifying every item
        (``classify_all_items``) they are built once and shared, and each
        per-item check is wrapped in ``push()`` / ``pop()`` so the base — one
        constraint per item — is asserted a single time total rather than
        re-asserted for every item. That is the difference between O(items) and
        O(items^2) Z3 work. When omitted (standalone single-item use) they are
        built on demand, so the public API is unchanged.
        """
        with profile_block("z3_classify_item", {"item_id": item_id}):
            if item_id not in self.builder.item_details:
                return {
                    "precondition": {"status": "UNKNOWN"},
                    "postcondition": {
                        "invariant": "UNKNOWN",
                        "vacuous": False,
                        "global": {"q_globally_true": False, "q_globally_false": False},
                    },
                    "coverage_gaps": [],
                }

            details = self.builder.item_details[item_id]

            def check(solver: Solver, what: str):
                # Every check is bounded (#2561). An ``unknown`` answer claims
                # nothing: each verdict below needs ``unsat``, so an undecided
                # check leaves ALWAYS/NEVER/TAUTOLOGICAL/INFEASIBLE unclaimed,
                # and the budget records it for the ``undecided_check`` finding.
                return self.builder.solver_budget.check(solver, item_id=item_id, what=what)

            # Check if item has postconditions
            has_postconditions = bool(details["postconditions"])

            # Compile precondition and postcondition using the shared helper
            with profile_block("z3_compile_conditions", {"item_id": item_id}):
                # ``*_exact`` is False when a condition could not be lowered and
                # was left out: the formula is then wider than the real one, so
                # only the verdicts a wider formula still proves are claimed below
                # (#1164).
                P_form, P_exact = self.builder.compile_conditions_exactly(
                    item_id, details["preconditions"], kind="precondition"
                )
                Q_form, Q_exact = self.builder.compile_conditions_exactly(
                    item_id, details["postconditions"], kind="postcondition"
                )
                # Read after Q is compiled, which mints the empty-cell choices.
                answered_whole = self.builder.answered_whole(item_id) if has_postconditions else None
                # Q_form is the postconditions' ACCEPTANCE: a leaf reading a
                # blank answer, or a raise, waives them, but for a raise on the
                # item's own missing answer, which refuses (#3005). TAUTOLOGICAL and
                # globally-true need them to hold, so they read the TRUTH
                # formula instead (#1784): a check true only by waiver is not
                # one every answer satisfies. Its exactness is Q_exact, and
                # both verdicts need it, so it is built only for an exact Q.
                Q_true = (
                    self.builder.compile_postcondition_truth(item_id, details["postconditions"])
                    if has_postconditions and Q_exact
                    else None
                )

            # Persistent base solvers. The reachability base B := ∧_i D_i(S_i)
            # (min/max, enumeration) PLUS frozen-variable constants — a variable
            # initialized in codeInit and never reassigned holds its constant, so
            # a gate on it is statically decidable (U2). The full base (B ∧
            # codeBlock SSA constraints) drives postcondition and global checks,
            # so computed variables like var1 = q1 + q2 are properly bounded.
            # Per-check constraints go in under push()/pop() so the base is
            # asserted once, never per item (see the docstring).
            if reachability_solver is None:
                reachability_solver = Solver(ctx=self.ctx)
                reachability_solver.add(self.builder.get_reachability_base())
            if full_solver is None:
                full_solver = Solver(ctx=self.ctx)
                full_solver.add(self.builder.get_full_base())

            # ------------------------------
            # Precondition reachability
            # ALWAYS  iff  UNSAT(base ∧ ¬P)
            # NEVER   iff  UNSAT(base ∧ P)
            # else CONDITIONAL
            # ------------------------------
            with profile_block("z3_precondition_check", {"item_id": item_id}):
                # A gate shared by many items (a block gate in every member) is
                # solved once, decided or not (#2629); each item behind an
                # undecided gate still records its own undecided check.
                budget = self.builder.solver_budget
                precondition_always = budget.check_gate(
                    reachability_solver, Not(P_form), scope=_GATE_SCOPE, item_id=item_id, what="reachability"
                ) == unsat
                precondition_never = budget.check_gate(
                    reachability_solver, P_form, scope=_GATE_SCOPE, item_id=item_id, what="reachability"
                ) == unsat

            # Classification-safety: an item registered as
            # conditionally-present (capped-Group draw / Roster bit) is
            # *selection-absent*, not dead code. Its precondition being
            # unsatisfiable in isolation only means "this item is not drawn",
            # which is legitimate — the validation question for such items is
            # "IF drawn, is it well-typed and are its conditions SAT", never
            # "is it always reachable". So NEVER is demoted to CONDITIONAL:
            # the item is drawn on some selections and absent on others. An
            # ALWAYS result is likewise impossible for a conditionally-present
            # item (it can always be skipped), so clamp that too.
            if self.builder.is_conditionally_present(item_id):
                pre_status = "CONDITIONAL"
            elif precondition_always and P_exact:
                pre_status = "ALWAYS"
            elif precondition_never:
                pre_status = "NEVER"
            else:
                pre_status = "CONDITIONAL"

            # ------------------------------
            # Postcondition invariants (relative to P)
            # Only items with postconditions can have TAUTOLOGICAL/INFEASIBLE/CONSTRAINING classifications
            # TAUTOLOGICAL: UNSAT(base ∧ P ∧ ¬T(Q))  i.e., B ∧ P ⊨ Q holds, not merely accepted
            # INFEASIBLE:   UNSAT(base ∧ P ∧ Q ∧ W), W: no cell of the answer left empty (``answered_whole``)
            # CONSTRAINING: otherwise (both SAT for P∧Q and P∧¬Q)
            # ------------------------------
            vacuous = pre_status == "NEVER"

            # Compute postcondition classification only for items with postconditions
            if not has_postconditions:
                # Items without postconditions should not have these classifications
                post_invariant = "NONE"
            elif not vacuous:
                # Item has postconditions and is reachable
                # Use full_base to include behavioral constraints from codeBlocks
                with profile_block("z3_postcondition_check", {"item_id": item_id}):
                    # A gate the full base refutes is as vacuous as a NEVER one
                    # (an inexact Q withholds TAUTOLOGICAL, which must not turn
                    # the vacuous label into an INFEASIBLE error).
                    full_solver.push()
                    full_solver.add(P_form)
                    vacuous_result = check(full_solver, "postcondition")
                    full_solver.pop()
                    vacuous_under_base = vacuous_result == unsat
                    # The gate is proven able to hold only on ``sat``; when that
                    # was left undecided (#2561) an UNSAT(B ∧ P ∧ Q) below may
                    # only mean P is impossible, so INFEASIBLE is not claimed.
                    gate_can_hold = vacuous_result == sat
                    tautological_under_P = vacuous_under_base
                    if Q_true is not None and gate_can_hold:
                        full_solver.push()
                        full_solver.add(P_form, Not(Q_true))
                        tautological_under_P = check(full_solver, "postcondition") == unsat
                        full_solver.pop()

                    full_solver.push()
                    full_solver.add(P_form, Q_form, answered_whole)
                    infeasible_under_P = check(full_solver, "postcondition") == unsat
                    full_solver.pop()

                if tautological_under_P:
                    post_invariant = "TAUTOLOGICAL"
                elif infeasible_under_P and gate_can_hold:
                    post_invariant = "INFEASIBLE"
                else:
                    post_invariant = "CONSTRAINING"
            else:
                # Vacuous w.r.t. P (NEVER reachable); keep label informative
                post_invariant = "TAUTOLOGICAL"

            # ------------------------------
            # Global Q flags (only meaningful for items with postconditions)
            # q_globally_false: UNSAT(full_base ∧ Q ∧ W)
            # q_globally_true:  UNSAT(full_base ∧ ¬T(Q)), the truth formula as for TAUTOLOGICAL
            # Use full_base to include behavioral constraints from codeBlocks
            # ------------------------------
            if has_postconditions:
                with profile_block("z3_global_flags_check", {"item_id": item_id}):
                    full_solver.push()
                    full_solver.add(Q_form, answered_whole)
                    q_globally_false = check(full_solver, "postcondition") == unsat
                    full_solver.pop()

                    q_globally_true = False
                    if Q_true is not None:
                        full_solver.push()
                        full_solver.add(Not(Q_true))
                        q_globally_true = check(full_solver, "postcondition") == unsat
                        full_solver.pop()
            else:
                # Items without postconditions have no global Q flags
                q_globally_false = False
                q_globally_true = False

            # R13: surface coverage gaps recorded by the static builder so the
            # human author — not just application logs — sees which conditions
            # fell back to runtime enforcement.
            coverage_gaps = list(self.builder.coverage_gaps.get(item_id, []))

            precondition: dict[str, Any] = {"status": pre_status}
            if pre_status == "NEVER":
                code_answered = self.builder.answered_by_code_only(item_id)
                if code_answered:
                    # Never asked because code answers it first on every walk
                    # (#2259): its answer exists, so it is no dead item.
                    precondition["code_answered"] = True
                elif code_answered is None:
                    # Whether code answers it was left undecided (#2561): the
                    # item is not reported unreachable on a check never made.
                    precondition["code_answered_undecided"] = True
            return {
                "precondition": precondition,
                "postcondition": {
                    "invariant": post_invariant,
                    "vacuous": vacuous,
                    "global": {
                        "q_globally_true": q_globally_true,
                        "q_globally_false": q_globally_false,
                    },
                },
                "coverage_gaps": coverage_gaps,
            }

    def classify_all_items(self) -> dict[str, Any]:
        """Classify all items using Z3 SMT solver.

        Block-level coverage gaps (keyed by a block_id, not an item_id) are
        surfaced ONCE here as a synthetic result entry keyed by the block_id.
        Such a block has no per-item classification of its own; the synthetic
        entry carries only its ``coverage_gaps`` list so authors (diagram /
        validation report) see exactly which block was flagged and why. The
        loud WARNING is emitted once at record time by the gap recorder.
        """
        with profile_block("z3_classify_all_items", {"item_count": len(self.builder.item_order)}):
            # Build the two base solvers once and share them across every item.
            # classify_item adds its per-item constraints under push()/pop(), so
            # the base (one domain constraint per item) is asserted a single time
            # rather than rebuilt and re-asserted for each item — turning an
            # O(items^2) classification pass into an O(items) one.
            reachability_solver = Solver(ctx=self.ctx)
            reachability_solver.add(self.builder.get_reachability_base())
            full_solver = Solver(ctx=self.ctx)
            full_solver.add(self.builder.get_full_base())

            results: dict[str, Any] = {}
            for item_id in self.builder.item_order:
                results[item_id] = self.classify_item(
                    item_id, reachability_solver=reachability_solver, full_solver=full_solver
                )

            # Surface block-level gaps (keys in builder.coverage_gaps that are
            # NOT real items — block_id-keyed entries). Emit once per block;
            # never overwrites a real item classification because block_id is
            # disjoint from item_order.
            # `results` is keyed exactly by `item_order` at this point, so
            # `key in results` is a subset of `key in item_keys` — the latter
            # alone is sufficient to skip real-item keys.
            item_keys = set(self.builder.item_order)
            for key, gaps in self.builder.coverage_gaps.items():
                if key in item_keys:
                    continue
                results[key] = {
                    "precondition": {"status": "UNKNOWN"},
                    "postcondition": {
                        "invariant": "UNKNOWN",
                        "vacuous": False,
                        "global": {"q_globally_true": False, "q_globally_false": False},
                    },
                    "coverage_gaps": list(gaps),
                }
            return results

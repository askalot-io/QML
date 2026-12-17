"""One solver budget per analysis: every validation check is bounded (#2561).

A Z3 check over nonlinear arithmetic can run without end (one precondition
``q_a.outcome * q_b.outcome == 1000036000099`` over two Editboxes held the
publish gate for minutes), and the validation path is reachable by anyone who
can save a questionnaire. So every check the validation path makes goes
through :meth:`SolverBudget.check`, which bounds it twice:

- a per-check timeout (``CHECK_TIMEOUT_MS``), and
- a whole-analysis deadline (``TOTAL_SECONDS``), started at the first check;
  past it, a check is not solved at all and answers ``unknown``.

``unknown`` is never a verdict (owner decision D163, 2026-11-27): callers read
it as "claims nothing" (the precondition stays CONDITIONAL, the postcondition
CONSTRAINING, no dead-code or unsafe-read finding), and the budget records
which item it was undecided for, so ``ValidationProcessor`` reports an
``undecided_check`` warning that names it. Publication is not blocked by it.

Z3 timeouts are wall-clock, so both bounds sit far above what real
questionnaires need: the slowest single check on a 1,284-item dev head takes
milliseconds, and the whole gate on the largest heads well under the deadline.
A bound near real check times would make verdicts depend on machine load.

The budget belongs to a ``StaticBuilder`` (``builder.solver_budget``), which is
already the one owner of an analysis's Z3 context, so every solver owner
(``ItemClassifier``, ``GlobalFormula``, ``PathBasedValidator``, the lint
solvers in ``ValidationProcessor``, the builder's own code-answered check)
shares one deadline without a new argument.

A precondition gate is solved once per base (#2629). One block gate is
composed into every member item, so asking it per item repeats the same work,
and an undecided one spends a per-check timeout per member, which can run the
whole deadline out (100 members x 2 s > 180 s). :meth:`SolverBudget.check_gate`
remembers the answer for that exact formula over that base and gives it again
without solving; an ``unknown`` is recorded again for each item that asks, so
every item behind the gate gets its own warning. An ``unknown`` the deadline
caused says nothing about the gate and is not remembered.
"""

from __future__ import annotations

import time

from z3 import BoolRef, CheckSatResult, Solver, unknown

#: Per-check bound, in milliseconds. Real checks take milliseconds.
CHECK_TIMEOUT_MS = 2_000

#: Whole-analysis bound, in seconds, from the first check.
TOTAL_SECONDS = 180.0

#: Why a budget withholds every verdict: the model was lowered in another
#: order than its walk asks (#2829), a fault of the checker.
WITHHELD_LOWERING = "lowering_order"
#: Why a budget withholds every verdict: the walk asks a condition before an
#: item it waits for (a file-order conflict), a fault of the questionnaire.
WITHHELD_READS_AHEAD = "reads_ahead"


class SolverBudget:
    """Bounds every solver check of one analysis and remembers what it left undecided."""

    def __init__(self, *, check_timeout_ms: int | None = None, total_seconds: float | None = None):
        # The module constants are read here, not bound as defaults, so a test
        # can shorten them for every builder an analysis creates.
        check_timeout_ms = CHECK_TIMEOUT_MS if check_timeout_ms is None else check_timeout_ms
        total_seconds = TOTAL_SECONDS if total_seconds is None else total_seconds
        if check_timeout_ms < 1 or total_seconds <= 0:
            raise ValueError("a solver budget needs a positive per-check timeout and deadline")
        self.check_timeout_ms = check_timeout_ms
        self.total_seconds = total_seconds
        self._deadline: float | None = None
        #: item id (``None`` for a whole-questionnaire check) -> names of the checks left undecided, in order.
        self.undecided: dict[str | None, list[str]] = {}
        #: Whether the whole-analysis deadline, not the per-check bound, left a
        #: check undecided: a capped caller then refuses the answer, because its
        #: undecided findings would be the cap's, not the questionnaire's.
        self.cut_short = False
        #: (scope, solver id, formula AST id) -> (the solver, the formula, its
        #: answer) for every gate asked, except an ``unknown`` the deadline
        #: caused. The solver and the formula are held so neither id can be
        #: reused by another object while it is a key here.
        self._gate_answers: dict[tuple[str, int, int], tuple[Solver, BoolRef, CheckSatResult]] = {}
        #: Set by ``withhold``: why the model itself cannot be stood behind
        #: (``WITHHELD_LOWERING`` or ``WITHHELD_READS_AHEAD``), so every check
        #: answers ``unknown`` unsolved and nothing is claimed.
        self.withheld_reason: str | None = None

    @property
    def withheld(self) -> bool:
        """Whether ``withhold`` was called."""
        return self.withheld_reason is not None

    def withhold(self, reason: str) -> None:
        """Answer every later check ``unknown`` without solving it.

        The builder calls it when its model was lowered in an order its own
        walk does not follow (#2829), or when the walk asks a condition
        before an item it waits for (a file-order conflict): what a read sees
        is then not the walk's, so any verdict, error or proof, could be
        wrong. Each check is still recorded as undecided, so the finding says
        what was withheld. ``reason`` says which of the two it was.
        """
        self.withheld_reason = reason

    def end_by(self, deadline: float) -> None:
        """Bring the whole-analysis deadline forward to ``deadline`` (``time.monotonic``).

        The editor's validation route has its own time cap (#2399): past it,
        every remaining check answers ``unknown`` unsolved, so the solver work
        ends within the cap plus one check's timeout, and the route refuses the
        answer (``503 validation_over_time``) rather than report a validation
        that ran out of time. A later deadline than the budget's own is ignored.
        """
        self._deadline = min(self._started_deadline(), deadline)

    def _started_deadline(self) -> float:
        """The whole-analysis deadline, started now if no check has started it."""
        if self._deadline is None:
            self._deadline = time.monotonic() + self.total_seconds
        return self._deadline

    def check(self, solver: Solver, *, item_id: str | None, what: str) -> CheckSatResult:
        """``solver.check()`` under the budget: ``sat``, ``unsat`` or ``unknown``.

        ``what`` names the check (``"reachability"``, ``"dead_code"``, …) so the
        finding can say which question was left open. An ``unknown`` from Z3
        itself is recorded the same way as one from the budget: either way the
        solver produced no evidence.
        """
        result, _ = self._check(solver, item_id=item_id, what=what)
        return result

    def check_gate(
        self, solver: Solver, gate: BoolRef, *, scope: str, item_id: str | None, what: str
    ) -> CheckSatResult:
        """Whether ``gate`` can hold over ``solver``'s assertions, solved once per gate and scope.

        ``gate`` is pushed onto ``solver``, checked under the budget and
        popped. An answer is shared only by asks with the same ``scope`` (the
        caller's name for its base) on the same solver object, whose
        assertions must not change between asks outside push/pop. A later such
        ask of the same gate gets the remembered answer without solving; an
        ``unknown`` is recorded against the asking item each time.
        """
        if self.withheld:
            self._record(item_id, what)
            return unknown
        key = (scope, id(solver), gate.get_id())
        if key in self._gate_answers:
            result = self._gate_answers[key][2]
            if result == unknown:
                self._record(item_id, what)
            return result
        solver.push()
        try:
            solver.add(gate)
            result, by_deadline = self._check(solver, item_id=item_id, what=what)
        finally:
            solver.pop()
        if not by_deadline:
            self._gate_answers[key] = (solver, gate, result)
        return result

    def _check(self, solver: Solver, *, item_id: str | None, what: str) -> tuple[CheckSatResult, bool]:
        """``(result, by_deadline)``: ``by_deadline`` when the whole-analysis deadline, not Z3, left it undecided."""
        if self.withheld:
            self._record(item_id, what)
            return unknown, False
        remaining_ms = int((self._started_deadline() - time.monotonic()) * 1000)
        if remaining_ms <= 0:
            self.cut_short = True
            self._record(item_id, what)
            return unknown, True
        timeout_ms = max(1, min(self.check_timeout_ms, remaining_ms))
        solver.set("timeout", timeout_ms)
        result = solver.check()
        by_deadline = False
        if result == unknown:
            if timeout_ms < self.check_timeout_ms:
                self.cut_short = True
                by_deadline = True
            self._record(item_id, what)
        return result, by_deadline

    def _record(self, item_id: str | None, what: str) -> None:
        checks = self.undecided.setdefault(item_id, [])
        if what not in checks:
            checks.append(what)

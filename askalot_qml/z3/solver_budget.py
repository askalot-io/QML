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
"""

from __future__ import annotations

import time

from z3 import Solver, unknown

#: Per-check bound, in milliseconds. Real checks take milliseconds.
CHECK_TIMEOUT_MS = 2_000

#: Whole-analysis bound, in seconds, from the first check.
TOTAL_SECONDS = 180.0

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

    def check(self, solver: Solver, *, item_id: str | None, what: str):
        """``solver.check()`` under the budget: ``sat``, ``unsat`` or ``unknown``.

        ``what`` names the check (``"reachability"``, ``"dead_code"``, …) so the
        finding can say which question was left open. An ``unknown`` from Z3
        itself is recorded the same way as one from the budget: either way the
        solver produced no evidence.
        """
        remaining_ms = int((self._started_deadline() - time.monotonic()) * 1000)
        if remaining_ms <= 0:
            self.cut_short = True
            self._record(item_id, what)
            return unknown
        timeout_ms = max(1, min(self.check_timeout_ms, remaining_ms))
        solver.set("timeout", timeout_ms)
        result = solver.check()
        if result == unknown:
            if timeout_ms < self.check_timeout_ms:
                self.cut_short = True
            self._record(item_id, what)
        return result

    def _record(self, item_id: str | None, what: str) -> None:
        checks = self.undecided.setdefault(item_id, [])
        if what not in checks:
            checks.append(what)

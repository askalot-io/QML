"""One solver budget per analysis: every validation check is bounded (#2561, #2762).

A Z3 check over nonlinear arithmetic can run without end (one precondition
``q_a.outcome * q_b.outcome == 1000036000099`` over two Editboxes held the
publish gate for minutes), and the validation path is reachable by anyone who
can save a questionnaire. So every check the validation path makes goes
through :meth:`SolverBudget.check`, which asks in two steps.

**Step 1 counts work, not time.** It is limited in Z3's own resource units
(``rlimit``): ``CHECK_WORK`` per check, ``TOTAL_WORK`` per analysis. Z3 is
deterministic, so the same checks in the same order use the same units on a
busy machine and on an idle one, and the answer comes from the content alone.
A limit in seconds would let a questionnaire pass the publish gate on a quiet
machine and be refused on a loaded one. Two parts of Z3 would bring a clock
back in, so step 1 runs without them:

- the tactic solver, to which Z3's combined solver turns for a check with no
  ``push`` before it and for one its incremental core leaves ``unknown``; it
  gives up by wall time. A check with an assumption never reaches it, so step 1
  assumes ``true``;
- the stages that reason about products (``_NONLINEAR_STAGES``). nlsat's work
  is not counted, and the lemma stages can go on for minutes on few units.

So step 1 decides linear arithmetic, and a product only where it is easy. Every
check over the template library and the evaluation corpus ends there; the
costliest uses 2.5 million units (0.24 s) and the costliest analysis 133 million.

A unit has no fixed duration: integers near 10^18 make Z3 spend minutes on what
other checks do in a second. So step 1 is bounded in time as well, but in
processor time of the thread that solves (Z3 solves in the calling thread),
which hardly moves when other programs compete for the machine:
``FIRST_SECONDS`` per check, eight times the costliest real one. A check given up
this way goes on to step 2; being given up is never an answer. Python cannot read another thread's processor time
on every system (macOS and Windows have no ``pthread_getcpuclockid``); there the
same limits count wall time, and a loaded machine can reach them sooner.

A check that uses up ``CHECK_WORK`` goes on to step 2 too, a linear one
included, and is then as dependent on the clock as a product. The limit is
1.6 times the costliest real check.

**Step 2 is on the clock, and only for a check step 1 leaves open**: the whole
of Z3, nlsat and tactics included, for ``SECOND_SECONDS``. It proves nonlinear
conditions step 1 cannot, an item no answer reaches among them. How far it gets
in its time can depend on the machine's load, so whether such a condition is
decided or left undecided can too; what it decides is a proof either way. It
works on a copy in a Z3 context of its own: an interrupted search in the
analysis's context would leave a state that depends on the clock behind for
every later step 1.

**Both steps draw on one total**, ``TOTAL_SECONDS`` per analysis: step 1 by the
processor time it uses, step 2 by the clock. A check that comes after it is used
up, or gets less than its share of either step, was not tried, and the analysis
is incomplete. The costliest real analysis uses about a tenth of it.

Under a caller's cap (``end_by``, the editor's) step 1 gets only
``CAPPED_FIRST_SECONDS``, so that hard checks leave the cap's time to step 2 and
the author sees which conditions stay undecided, not a refusal.

Step 2 copies the solver's assertions, and a copy loses what is not one: the
assumption behind ``assert_and_track``, or one passed to ``check``. Z3 offers no
way to see either on a solver, so nothing on the validation path may use them
(a test reads the package for it).

``unknown`` is never a verdict (owner decision D163, 2026-11-27): callers read
it as "claims nothing" (the precondition stays CONDITIONAL, the postcondition
CONSTRAINING, no dead-code or unsafe-read finding), and the budget records
which item it was undecided for, so ``ValidationProcessor`` reports an
``undecided_check`` warning that names it. Publication is not blocked by a check
that was tried; on a loaded machine that can let a nonlinear condition no answer
satisfies pass with the warning. An analysis that left a check untried, because
it used up ``TOTAL_WORK`` or ``TOTAL_SECONDS``, is incomplete and does block
(``validation_incomplete``; owner, 2026-11-27). Whether a clock had a part
in that is ``load_dependent``, and the finding says so.

**A check that can only warn never costs a verdict.** A lint asks its checks
inside :meth:`SolverBudget.for_warnings`, on an allowance of its own
(``WARNING_WORK``, counted like the rest; ``WARNING_SECONDS`` bounds what the
count does not). ``ValidationProcessor.to_issues`` makes them after every check
that can block. When that allowance ends (``warnings_ended``), or a caller's cap
passes, a check answers ``unknown`` unsolved, the analysis stays complete, and
the lint counts what it did not get to for one ``check_not_run`` warning. Neither
allowance is charged for the work the other does.

The budget belongs to a ``StaticBuilder`` (``builder.solver_budget``), which is
already the one owner of an analysis's Z3 context, so every solver owner
(``ItemClassifier``, ``GlobalFormula``, ``PathBasedValidator``, the lint
solvers in ``ValidationProcessor``, the builder's own code-answered check)
shares one limit without a new argument. Z3 counts work per context, so what
the analysis does between two checks (asserting, simplifying) counts too, and
nothing that runs by a clock may work in this context (the guard tree solves in
its own).

A precondition gate is solved once per base (#2629). One block gate is
composed into every member item, so asking it per item repeats the same work,
and an undecided one spends both steps per member, which can use the analysis's
work and its seconds up (100 members x 2 s > 180 s). :meth:`SolverBudget.check_gate`
remembers the answer for that exact formula over that base and gives it again
without solving; an ``unknown`` is recorded again for each item that asks, so
every item behind the gate gets its own warning. An ``unknown`` from the
analysis's end (its work used up, or a caller's cap) says nothing about the gate
and is not remembered.
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from z3 import BoolRef, BoolVal, CheckSatResult, Context, ModelRef, Solver, sat, unknown

#: Solver work step 1 of one check may use, in Z3's resource units.
CHECK_WORK = 4_000_000

#: Solver work the analysis may use, in the same units, from its first check.
TOTAL_WORK = 250_000_000

#: Processor time step 1 of one check may use, in seconds.
FIRST_SECONDS = 2.0

#: ``FIRST_SECONDS`` under a caller's cap: twice the costliest real check.
CAPPED_FIRST_SECONDS = 0.5

#: Z3's stages for products of answers, which step 1 runs without.
_NONLINEAR_STAGES = ("nra", "tangents", "order", "horner", "grobner")

#: Wall-clock bound on step 2 of one check, in seconds.
SECOND_SECONDS = 2.0

#: What both steps of all checks of one analysis may use together, in seconds:
#: processor time of step 1 and wall-clock time of step 2.
TOTAL_SECONDS = 180.0

#: Solver work the checks that can only warn may use together, in the same units:
#: seven times what the costliest real questionnaire needs for them.
WARNING_WORK = 40_000_000

#: What both steps of those checks may use together, in seconds, as ``TOTAL_SECONDS``.
WARNING_SECONDS = 20.0

#: Why a budget withholds every verdict: the model was lowered in another
#: order than its walk asks (#2829), a fault of the checker.
WITHHELD_LOWERING = "lowering_order"
#: Why a budget withholds every verdict: the walk asks a condition before an
#: item it waits for (a file-order conflict), a fault of the questionnaire.
WITHHELD_READS_AHEAD = "reads_ahead"
#: Why a budget withholds every verdict: whether the walk reads ahead could not
#: be told, because the check of it failed.
WITHHELD_ORDER_UNCHECKED = "order_unchecked"


@contextmanager
def pushed(solver: Solver) -> Iterator[None]:
    """A ``push`` that is always popped: what is added inside must not stay on
    a shared solver when the check raises and the analysis goes on."""
    solver.push()
    try:
        yield
    finally:
        solver.pop()


def _work_done(solver: Solver) -> int:
    """Units of work Z3 has done so far in ``solver``'s context."""
    return solver.statistics().get_key_value("rlimit count")


def _milliseconds(seconds: float) -> int:
    """``seconds`` as a Z3 timeout, rounded up so Z3's timer never fires before
    the instant the caller compares with."""
    return max(1, math.ceil(seconds * 1000) + 1)


def _thread_clock() -> Callable[[], float]:
    """A clock of the calling thread's processor time that any thread can read;
    wall time where the system has none (module docstring)."""
    if not hasattr(time, "pthread_getcpuclockid"):
        return time.monotonic
    clock = time.pthread_getcpuclockid(threading.get_ident())
    return lambda: time.clock_gettime(clock)


def _check_within(solver: Solver, seconds: float) -> tuple[CheckSatResult, float, bool] | None:
    """``(answer, processor seconds used, whether it was given up)`` of one check
    without the tactic solver, ended after ``seconds`` of processor time.

    ``None``, unsolved, when the system refuses the thread that would end it:
    the check would then have no limit in time."""
    clock = _thread_clock()
    started = clock()
    done = threading.Event()
    interrupted = threading.Event()

    def watch() -> None:
        # Processor time never runs faster than wall time, so the rest of the
        # allowance is the longest wait that cannot miss its end.
        left = seconds
        while not done.wait(max(left, 0.01)):
            left = seconds - (clock() - started)
            if left <= 0:
                # One that lands after the search has ended does nothing: Z3
                # keeps no interrupt for the next search.
                interrupted.set()
                solver.ctx.interrupt()

    watcher = threading.Thread(target=watch, name="z3-step-1", daemon=True)
    try:
        try:
            watcher.start()
        except RuntimeError:
            return None
        result = solver.check(BoolVal(True, solver.ctx))
    finally:
        done.set()
        if watcher.ident is not None:
            watcher.join()
    return result, clock() - started, interrupted.is_set() and result == unknown


@dataclass
class _Allowance:
    """What one kind of check may use, and how far it got."""

    work: int
    seconds: float
    #: The context's work count at which the share is used up; set by the first check.
    work_end: int | None = None
    #: The context's work count when the other allowance took over, if it has.
    paused_at: int | None = None
    #: Seconds used so far, by both steps.
    spent: float = 0.0
    #: Whether a step 1 was given up on the clock.
    gave_up: bool = False
    out_of_work: bool = False
    out_of_seconds: bool = False
    capped: bool = False

    @property
    def cut_short(self) -> bool:
        """Whether a check was left untried, whatever used up its share."""
        return self.out_of_work or self.out_of_seconds or self.capped


class SolverBudget:
    """Bounds every solver check of one analysis and remembers what it left undecided."""

    def __init__(
        self,
        *,
        check_work: int | None = None,
        total_work: int | None = None,
        first_seconds: float | None = None,
        second_seconds: float | None = None,
        total_seconds: float | None = None,
        warning_work: int | None = None,
        warning_seconds: float | None = None,
    ):
        # The module constants are read here, not bound as defaults, so a test
        # can shorten them for every builder an analysis creates.
        self.check_work = CHECK_WORK if check_work is None else check_work
        self.first_seconds = FIRST_SECONDS if first_seconds is None else first_seconds
        self.second_seconds = SECOND_SECONDS if second_seconds is None else second_seconds
        self._verdicts = _Allowance(
            TOTAL_WORK if total_work is None else total_work,
            TOTAL_SECONDS if total_seconds is None else total_seconds,
        )
        self._warnings = _Allowance(
            WARNING_WORK if warning_work is None else warning_work,
            WARNING_SECONDS if warning_seconds is None else warning_seconds,
        )
        works = (self.check_work, self._verdicts.work, self._warnings.work)
        seconds = (self.first_seconds, self.second_seconds, self._verdicts.seconds, self._warnings.seconds)
        if min(works) < 1 or min(seconds) <= 0:
            raise ValueError("a solver budget needs positive limits")
        #: The allowance the next check draws on (``for_warnings``).
        self._allowance = self._verdicts
        #: The instant a caller capped the analysis at (``end_by``), if any.
        self._deadline: float | None = None
        #: The solver checked last, and its model when step 2 found one.
        self._last_checked: Solver | None = None
        self._second_model: ModelRef | None = None
        #: item id (``None`` for a whole-questionnaire check) -> names of the checks left undecided, in order.
        self.undecided: dict[str | None, list[str]] = {}
        #: (scope, solver id, formula AST id) -> (the solver, the formula, its
        #: answer) for every gate asked, except an ``unknown`` the analysis's
        #: end caused. The solver and the formula are held so neither id can be
        #: reused by another object while it is a key here.
        self._gate_answers: dict[tuple[str, int, int], tuple[Solver, BoolRef, CheckSatResult]] = {}
        #: Set by ``withhold``: why the model itself cannot be stood behind
        #: (one of the ``WITHHELD_`` reasons), so every check
        #: answers ``unknown`` unsolved and nothing is claimed.
        self.withheld_reason: str | None = None

    @property
    def withheld(self) -> bool:
        """Whether ``withhold`` was called."""
        return self.withheld_reason is not None

    @property
    def total_work(self) -> int:
        """Solver work the checks that can block may use together."""
        return self._verdicts.work

    @property
    def total_seconds(self) -> float:
        """Seconds the checks that can block may use together."""
        return self._verdicts.seconds

    @property
    def warning_work(self) -> int:
        """Solver work the checks that can only warn may use together."""
        return self._warnings.work

    @property
    def warning_seconds(self) -> float:
        """Seconds the checks that can only warn may use together."""
        return self._warnings.seconds

    @property
    def out_of_work(self) -> bool:
        """Whether the analysis used up its work, so later checks were not made."""
        return self._verdicts.out_of_work

    @property
    def out_of_seconds(self) -> bool:
        """Whether a check did not get its share of seconds for one of its steps,
        because the analysis's other checks had used them, or was not made
        because no thread could be started to time it."""
        return self._verdicts.out_of_seconds

    @property
    def capped(self) -> bool:
        """Whether a caller's cap (``end_by``) left a check undecided. The
        caller then refuses the answer, because its undecided findings would
        be the cap's, not the questionnaire's."""
        return self._verdicts.capped

    @property
    def cut_short(self) -> bool:
        """Whether a check that can block was left untried, whatever used up its share."""
        return self._verdicts.cut_short

    @property
    def load_dependent(self) -> bool:
        """Whether a clock had a part in how far the analysis got, so that the
        same content can get further on a less busy machine."""
        verdicts = self._verdicts
        return verdicts.out_of_seconds or verdicts.capped or verdicts.gave_up

    @property
    def warnings_ended(self) -> bool:
        """Whether the checks that can only warn have no allowance left: a
        caller stops asking, and counts what it leaves out."""
        return self._warnings.cut_short

    @contextmanager
    def for_warnings(self, ctx: Context) -> Iterator[None]:
        """Checks made inside can only warn: they draw on an allowance of their
        own, never leave the analysis incomplete, and none of the work done
        inside is charged to the checks that can block. ``ctx`` is the
        analysis's context."""
        outer = self._allowance
        self._draw_on(self._warnings, ctx)
        try:
            yield
        finally:
            self._draw_on(outer, ctx)

    def _draw_on(self, allowance: _Allowance, ctx: Context) -> None:
        """Make ``allowance`` the one in use. Z3 counts work per context, so the
        end of an allowance moves on by what was done while the other was in use."""
        if allowance is self._allowance:
            return
        now = _work_done(Solver(ctx=ctx))
        self._allowance.paused_at = now
        if allowance.work_end is not None and allowance.paused_at is not None:
            allowance.work_end += now - allowance.paused_at
        self._allowance = allowance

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
        """Make no check past ``deadline`` (``time.monotonic``).

        The editor's validation route has its own time cap (#2399): past it,
        every remaining check answers ``unknown`` unsolved and one under way is
        ended, so the solver work ends with the cap, and the route refuses the
        answer (``503 validation_over_time``) rather than report a validation
        that ran out of time. Of two deadlines the earlier holds.
        """
        self._deadline = deadline if self._deadline is None else min(self._deadline, deadline)

    def _seconds_left(self) -> float:
        """Seconds until the caller's cap; infinite without one."""
        return math.inf if self._deadline is None else self._deadline - time.monotonic()

    def model(self, solver: Solver) -> ModelRef:
        """The model of ``solver``'s last check, which answered ``sat`` and is
        the last this budget made: a later one drops the model step 2 found.

        One step 2 found lives in another Z3 context (``model.ctx``): an
        expression is translated there before it is evaluated.
        """
        if solver is not self._last_checked:
            raise RuntimeError("the budget has checked another solver since: read a model before the next check")
        return solver.model() if self._second_model is None else self._second_model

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
        with pushed(solver):
            solver.add(gate)
            result, finished = self._check(solver, item_id=item_id, what=what)
        if finished:
            self._gate_answers[key] = (solver, gate, result)
        return result

    def _check(self, solver: Solver, *, item_id: str | None, what: str) -> tuple[CheckSatResult, bool]:
        """``(result, finished)``: not ``finished`` when the analysis's end, not
        this check's own difficulty, left it undecided."""
        self._last_checked = solver
        self._second_model = None
        if self.withheld:
            self._record(item_id, what)
            return unknown, True
        mine = self._allowance
        if mine is self._warnings and mine.cut_short:
            return unknown, False
        before = _work_done(solver)
        if mine.work_end is None:
            mine.work_end = before + mine.work
        work = min(self.check_work, mine.work_end - before)
        finished = work > 0 and self._seconds_left() > 0
        if finished:
            result, tried = self._first_step(solver, work)
            if result == unknown and tried and work < self.check_work and _work_done(solver) - before >= work:
                # The analysis's last units, less than a check's share.
                finished = False
            elif result == unknown:
                if tried:
                    result, tried = self._second_step(solver)
                if not tried and self._seconds_left() > 0:
                    mine.out_of_seconds = True
                    self._record_untried(item_id, what)
                    return unknown, False
            if result != unknown:
                return result, True
        if self._seconds_left() <= 0:
            mine.capped = True
            finished = False
        elif not finished:
            mine.out_of_work = True
        if finished:
            self._record(item_id, what)
        else:
            self._record_untried(item_id, what)
        return unknown, finished

    def _record_untried(self, item_id: str | None, what: str) -> None:
        """A check that can only warn is counted by its lint, not named per item."""
        if self._allowance is self._verdicts:
            self._record(item_id, what)

    def _first_step(self, solver: Solver, work: int) -> tuple[CheckSatResult, bool]:
        """``(answer, tried)`` within ``work`` units, without the parts of Z3 that run
        by a clock (module docstring); not ``tried`` when the analysis's
        seconds, not this check's own share, ended it, or no thread could time it."""
        share = self.first_seconds
        if self._deadline is not None:
            share = min(share, CAPPED_FIRST_SECONDS)
        seconds = min(share, self._allowance.seconds - self._allowance.spent)
        if seconds <= 0:
            return unknown, False
        for stage in _NONLINEAR_STAGES:
            solver.set(f"arith.nl.{stage}", False)
        solver.set("rlimit", work)
        if self._deadline is not None:
            solver.set("timeout", _milliseconds(self._seconds_left()))
        outcome = _check_within(solver, seconds)
        if outcome is None:
            return unknown, False
        result, used, given_up = outcome
        self._allowance.spent += used
        self._allowance.gave_up |= given_up
        return result, not (given_up and seconds < share)

    def _second_step(self, solver: Solver) -> tuple[CheckSatResult, bool]:
        """``(answer, tried)`` of the whole of Z3, on a copy (module docstring); not
        ``tried`` when it stayed open on less than a check's share of seconds."""
        started = time.monotonic()
        seconds = min(self.second_seconds, self._allowance.seconds - self._allowance.spent)
        if min(seconds, self._seconds_left()) <= 0:
            return unknown, False
        ctx = Context()
        copy = Solver(ctx=ctx)
        *base, asked = solver.assertions().translate(ctx)
        copy.add(*base)
        if solver.num_scopes():
            # A check inside a push is one more assertion over a base, and Z3
            # searches it as such: its incremental core first.
            copy.push()
        copy.add(asked)
        # Building the copy took time, so what the cap leaves is read here.
        left = min(seconds, self._seconds_left())
        result = unknown
        if left > 0:
            copy.set("timeout", _milliseconds(left))
            result = copy.check()
        self._allowance.spent += time.monotonic() - started
        if result == sat:
            self._second_model = copy.model()
        return result, result != unknown or seconds >= self.second_seconds

    def _record(self, item_id: str | None, what: str) -> None:
        checks = self.undecided.setdefault(item_id, [])
        if what not in checks:
            checks.append(what)

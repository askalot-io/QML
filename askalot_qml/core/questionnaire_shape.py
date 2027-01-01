"""
Questionnaire shape: five measures of what an interview asks, read off the analysis.

Validation says whether a questionnaire's logic is sound. This module says what
shape it has, as plain numbers with the blocks that contribute most. A number
is never a grade: whether it is too high or too low depends on a target, which
this package does not know. Two more dimensions, ``depth`` and ``focus``, need
the item inventory and live in ``askalot_qml.inventory.shape``.

- **length**: the answers on the longest path one respondent can take, an answer
  in free text counted as three (``answer_cost``).
- **tailoring**: the share of questions asked only of some respondents. A
  question of a Roster or a capped Group that everyone is asked is not.
- **own_words**: the share of questions answered in free text.
- **typed_numbers**: the share of questions that ask for a number.
- **cross_checks**: the checks that compare one answer with another, per 100
  questions: each that reads two answers or more, and can both refuse and accept.

A question is an item that is not a Comment; a group or a matrix is one question
here, and its answers count in the length.

**A measure can be explained.** It carries the whole numbers behind it (``count``
of ``of``) and up to ``EXAMPLE_CAP`` questions it counted, in file order; the length
names its costliest ones.

**A measure never guesses.** One that cannot be computed is ``None`` with a
``reason``, an English msgid a page translates. ``exact`` is ``False`` where a
check the solver left undecided, or a condition it does not hold, leaves the
number open.

**Length is two numbers, and neither is a guess.** ``value`` is a proven upper
bound: no interview asks more. ``found`` is the longest interview the solver
produced: a model in which every tie below holds and every check it holds is
passed. ``exact`` says they meet.

- *One world.* Both are taken over the full base (``get_full_base``), with each
  item's skip tied to its gate (``skipped@X == Not(P_X)``), so questions on
  branches nobody can both take are not added together.
- *What is left out of the ties, and why.* A tie claims that the gate decides
  the skip, once. It does not for an item whose gate did not lower whole, one
  code answers, one the walk may ask later, and a member of a Roster or a
  capped Group. An item whose gate reads a Roster's answer from outside it, or an
  item the walk may ask later, reads different values at different times, which
  one world cannot hold: it counts as shown.
- *Apart where nothing connects them.* Questions under one gate are one term,
  and formulas that share no name are solved apart (``_islands``): a
  questionnaire of many short branches is many small problems, not a large one.
  Within one, the bound is maximised over ``CHUNK_GATES`` gates at a time and the
  maxima are added. Exclusive branches in two chunks are therefore both in the
  bound, while ``found``, which is one world over all of them, is not misled.
- *Undecided.* A chunk with an undecided check is halved, and contributes the
  less of its halves' sum and what was proven of it. The number of a model is a
  lower bound and never reported as the maximum.

**Work, not time.** The solver runs in a Z3 context of its own, so nothing here
can use up the analysis's budget or leave it undecided, and it is limited in Z3's
resource units only, so two runs agree. Units bound no seconds where the analysis
itself had to stop a check by the clock (numbers near 10^18 do that): there nothing
is solved, and the length is the plain sum.
"""

from __future__ import annotations

import ast
import functools
import math
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from z3 import (
    Z3_APP_AST,
    Z3_OP_UNINTERPRETED,
    And,
    AtMost,
    Bool,
    BoolRef,
    BoolVal,
    CheckSatResult,
    Context,
    Implies,
    Not,
    Or,
    PbGe,
    Solver,
    is_and,
    is_const,
    is_eq,
    is_false,
    is_int_value,
    is_true,
    sat,
    unsat,
    z3core,
)

from askalot_qml.core.controls import answer_shape
from askalot_qml.core.qml_topology import QMLTopology
from askalot_qml.messages import N_
from askalot_qml.models.qml_state import QMLState
from askalot_qml.z3.solver_budget import (
    _NONLINEAR_STAGES,
    WITHHELD_READS_AHEAD,
    _work_done,
    pushed,
)
from askalot_qml.z3.static_builder import StaticBuilder

#: Names the rules the numbers were made by. A stored report with another id is
#: out of date, so it changes with every change that can move a number.
SHAPE_RULES: str = "shape/2"

#: The dimensions of a shape, in the order a chart shows them.
DIMENSIONS = ("length", "tailoring", "own_words", "typed_numbers", "cross_checks", "depth", "focus")

#: The dimensions this report holds; the other two need an item inventory.
REPORT_DIMENSIONS = DIMENSIONS[:5]

REASON_NOT_LOADED = N_("Not available: the questionnaire could not be loaded.")
REASON_FAILED = N_("Not available: the measurement failed.")
REASON_ORDER_CONFLICT = N_(
    "Not available: an item is asked before what its conditions read, so the logic check could not follow the interview."
)
REASON_WITHHELD = N_("Not available: the logic check could not follow the order an interview asks the items in.")
REASON_CUT_SHORT = N_("Not available: the logic check did not finish.")
REASON_UNDECIDED = N_("Not available: the logic check could not decide who is asked any of the questions.")
REASON_NO_QUESTIONS = N_("Not available: the questionnaire asks no questions.")

#: How many contributing blocks a measure names.
BLOCK_CAP = 5

#: How many questions a measure names as examples of what it counts.
EXAMPLE_CAP = 2

#: What one answer in free text counts as, in answers chosen from a list.
FREE_TEXT_COST = 3

#: The controls that ask for a number.
NUMBER_CONTROLS = frozenset({"Editbox", "Slider", "Range"})

#: How many distinct gates the bound is maximised over at a time, before a
#: chunk left undecided is halved, and how many the search takes in at a time.
CHUNK_GATES = 120
PART_GATES = 60

#: Z3 resource units one check may use, and the first check of a world, which
#: takes in the whole questionnaire where a later one only adds to it.
CHECK_WORK = 400_000
WORLD_WORK = 2_000_000
#: The units all checks of the bound, and all of the search for the longest
#: interview, may use together. Both add seconds to every publication of a large
#: questionnaire, so they are far under the analysis's own (``TOTAL_WORK``).
BOUND_WORK = 3_000_000
FOUND_WORK = 3_000_000
#: The units the single questions of tailoring and the cross-checks may use together.
PROBE_WORK = 1_500_000

#: The checks whose answer says whether an item is asked of everyone.
_REACH_CHECKS = frozenset({"reachability", "code_answered"})


def measure(
    value: int | float | None,
    *,
    exact: bool = True,
    reason: str | None = None,
    blocks: list[dict[str, Any]] | None = None,
    count: int | None = None,
    of: int | None = None,
    examples: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """One measure: a value, or ``None`` with the reason there is none.

    ``count`` and ``of`` are the whole numbers a share or a rate is made of, and
    ``examples`` names questions behind it, so a page can say what was counted in
    this questionnaire's own words.
    """
    return {
        "value": value,
        "exact": exact and value is not None,
        "reason": reason,
        "blocks": blocks or [],
        "count": count,
        "of": of,
        "examples": examples or [],
    }


def name_examples(items: Iterable[Mapping[str, Any]], chosen: Iterable[str]) -> list[dict[str, Any]]:
    """The first of ``items`` that are ``chosen``, in the order of ``items``, with
    their wording as plain text, since a sentence quotes it."""
    # The inventory package measures two dimensions with this module.
    from askalot_qml.inventory.model import plain_text

    wanted = set(chosen)
    found = [item for item in items if item.get("id") in wanted][:EXAMPLE_CAP]
    return [{"id": item["id"], "title": plain_text(str(item.get("title") or ""))} for item in found]


def top_blocks(blocks: Iterable[Mapping[str, Any]], amounts: Mapping[str | None, int | float]) -> list[dict[str, Any]]:
    """The blocks that contribute most, largest first and in file order among
    equals, ``BLOCK_CAP`` at most and none that contributes nothing."""
    named = [
        {"id": block["id"], "title": block.get("title") or "", "value": amounts.get(block["id"], 0)}
        for block in blocks
        if block.get("id")
    ]
    return sorted((entry for entry in named if entry["value"] > 0), key=lambda entry: -entry["value"])[:BLOCK_CAP]


def unavailable_shape_report(reason: str) -> dict[str, Any]:
    """The report of a questionnaire nothing could be measured of."""
    measures = {name: measure(None, reason=reason) for name in REPORT_DIMENSIONS}
    measures["length"]["found"] = None
    return {"rules": SHAPE_RULES, "item_count": 0, "measures": measures}


def answer_cost(item: Mapping[str, Any]) -> int:
    """The answers ``item`` asks for, one in free text counted as
    ``FREE_TEXT_COST``: none for a Comment, one per question of a group and one
    per cell of a matrix."""
    if item.get("kind") == "Comment":
        return 0
    answers = math.prod(answer_shape(dict(item)) or (1,))
    return answers * (FREE_TEXT_COST if _control(item) == "Textarea" else 1)


def compute_shape_report(
    state: QMLState,
    topology: QMLTopology,
    builder: StaticBuilder,
    classifications: Mapping[str, Any],
    postcondition_records: list[dict[str, Any]],
) -> dict[str, Any]:
    """Measure the five dimensions the questionnaire alone decides.

    ``classifications`` are the analysis's per-item verdicts, empty when they
    could not be finished; ``postcondition_records`` are
    ``StaticBuilder.analyze_postconditions()``. ``item_count`` counts every item,
    Comments included.
    """
    items = [item for item in state.get_all_items() if item.get("id")]
    questions = [item for item in items if item.get("kind") != "Comment"]
    blocks = state.get_blocks()
    if not questions:
        report = unavailable_shape_report(REASON_NO_QUESTIONS)
        return {**report, "item_count": len(items)}

    budget = builder.solver_budget
    undecided = {item_id for item_id, checks in budget.undecided.items() if item_id and _REACH_CHECKS.intersection(checks)}
    missing = _why_no_verdicts(builder, classifications)
    probe = _Probe(builder)
    if missing is not None:
        length = {**measure(None, reason=missing), "found": None}
        tailoring = measure(None, reason=missing)
    else:
        statuses = {item_id: (verdict.get("precondition") or {}).get("status") for item_id, verdict in classifications.items()}
        length = _length(items, blocks, topology, builder, statuses, undecided)
        decided = [item for item in questions if item["id"] not in undecided]
        tailoring = (
            _tailoring(decided, blocks, builder, statuses, probe, exact=len(decided) == len(questions))
            if decided
            else measure(None, reason=REASON_UNDECIDED)
        )
    return {
        "rules": SHAPE_RULES,
        "item_count": len(items),
        "measures": {
            "length": length,
            "tailoring": tailoring,
            "own_words": _share(questions, lambda item: _control(item) == "Textarea", blocks),
            "typed_numbers": _share(questions, lambda item: _control(item) in NUMBER_CONTROLS, blocks),
            "cross_checks": _cross_checks(
                questions, blocks, topology, builder, classifications if missing is None else {}, postcondition_records, probe
            ),
        },
    }


def _control(item: Mapping[str, Any]) -> str | None:
    return (item.get("input") or {}).get("control")


def _why_no_verdicts(builder: StaticBuilder, classifications: Mapping[str, Any]) -> str | None:
    """Why the item verdicts say nothing, or ``None`` when they do."""
    budget = builder.solver_budget
    if budget.withheld_reason == WITHHELD_READS_AHEAD:
        return REASON_ORDER_CONFLICT
    if budget.withheld:
        return REASON_WITHHELD
    if budget.cut_short or not classifications:
        return REASON_CUT_SHORT
    return None


def _share(questions: list[Any], counts: Any, blocks: Iterable[Mapping[str, Any]], *, exact: bool = True) -> dict[str, Any]:
    """The percentage of ``questions`` that ``counts`` holds of. A block's value is
    the part of it that the block's own questions make up."""
    counted = [item for item in questions if counts(item)]
    found = Counter(item.get("blockId") for item in counted)
    return _rate(found, questions, blocks, [item["id"] for item in counted], exact=exact)


def _rate(
    found: Mapping[Any, int],
    questions: list[Any],
    blocks: Iterable[Mapping[str, Any]],
    counted: Iterable[str],
    *,
    exact: bool = True,
) -> dict[str, Any]:
    """What was ``found`` per block, per 100 questions; ``counted`` are the items
    it was found at."""
    total = len(questions)
    return measure(
        round(100 * sum(found.values()) / total, 1),
        exact=exact,
        blocks=top_blocks(blocks, {block: round(100 * count / total, 1) for block, count in found.items()}),
        count=sum(found.values()),
        of=total,
        examples=name_examples(questions, counted),
    )


class _Probe:
    """Single questions to the solver over the full base, in a context and on an
    allowance of their own. Nothing is solved where ``_length`` solves nothing."""

    def __init__(self, builder: StaticBuilder):
        self._builder = builder
        #: The formula is held beside its answer: its id is its own only while it lives.
        self._answers: dict[int, tuple[BoolRef, bool | None]] = {}

    @functools.cached_property
    def _world(self) -> tuple[Solver, _Work]:
        ctx = Context()
        world = Solver(ctx=ctx)
        world.add(self._builder.get_full_base().translate(ctx))
        return world, _Work(ctx, PROBE_WORK)

    def can(self, formula: BoolRef) -> bool | None:
        """Whether ``formula`` can hold; ``None`` where that was left undecided."""
        if self._builder.solver_budget.load_dependent:
            return None
        key = formula.get_id()
        if key not in self._answers:
            world, work = self._world
            with pushed(world):
                world.add(formula.translate(world.ctx))
                answer = work.ask(world)
            self._answers[key] = (formula, None if answer not in (sat, unsat) else answer == sat)
        return self._answers[key][1]


# ---------------------------------------------------------------------------
# Tailoring
# ---------------------------------------------------------------------------


def _tailoring(
    questions: list[Any],
    blocks: list[Any],
    builder: StaticBuilder,
    statuses: Mapping[str, str | None],
    probe: _Probe,
    *,
    exact: bool,
) -> dict[str, Any]:
    """The share of questions asked only of some respondents, exact where each
    one counted is known to be."""
    verdicts = {
        item["id"]: _asked_of_some(item["id"], builder, probe) if statuses.get(item["id"]) == "CONDITIONAL" else (False, True)
        for item in questions
    }
    return _share(
        questions, lambda item: verdicts[item["id"]][0], blocks, exact=exact and all(sure for _, sure in verdicts.values())
    )


def _asked_of_some(item_id: str, builder: StaticBuilder, probe: _Probe) -> tuple[bool, bool]:
    """``(whether a conditional item is asked only of some, whether that is sure)``.

    A Roster's item and a capped Group's member are called conditional whatever
    their gate says, since their mask or cap can leave them out. So they are
    asked about apart: one every respondent gets, or none, is not tailored.
    """
    gate, whole = _gate(builder, item_id)
    if not builder.is_conditionally_present(item_id):
        return True, whole
    presence = builder._presence(item_id)
    if presence is None or not whole:
        return True, False
    shown = And(gate, presence)
    left_out = probe.can(Not(shown))
    if left_out is False:
        return False, True
    rivals = builder._cap_rivals.get(item_id, ((), 0))[0]
    if any(builder._re_askable(rival) or not _gate(builder, rival)[1] for rival in rivals):
        # A rival's gate is taken at its widest, so a lost slot may not be lost.
        return True, False
    asked = probe.can(shown)
    return asked is not False, None not in (left_out, asked)


def _gate(builder: StaticBuilder, item_id: str) -> tuple[BoolRef, bool]:
    """The item's gate, and whether the model holds it whole."""
    return builder.compile_conditions_exactly(
        item_id, builder.item_details[item_id]["preconditions"], kind="precondition", record_gaps=False
    )


# ---------------------------------------------------------------------------
# Cross-checks
# ---------------------------------------------------------------------------


def _cross_checks(
    questions: list[Any],
    blocks: list[Any],
    topology: QMLTopology,
    builder: StaticBuilder,
    classifications: Mapping[str, Any],
    records: list[dict[str, Any]],
    probe: _Probe,
) -> dict[str, Any]:
    """The checks that compare one answer with another, per 100 questions.

    One written twice on an item or a block is one check. One that always holds,
    or that no answer passes, compares nothing; a block's is left out where that
    is so for every member. Without verdicts every check counts and the number
    is not exact.
    """
    invariants = {item_id: (verdict.get("postcondition") or {}).get("invariant") for item_id, verdict in classifications.items()}
    counted = {item["id"]: item.get("blockId") for item in questions}
    open_items = {item_id for item_id, checks in builder.solver_budget.undecided.items() if "postcondition" in checks}
    bindings = topology.asking.census.bindings
    exact = bool(classifications)

    def compares(tree: ast.Expression) -> bool:
        """Whether a check reads two answers or more, a variable read as the
        answers it is computed from: one answer alone is compared with nothing."""
        answers: set[str] = set()
        seen: set[str] = set()
        stack = list(builder._extract_dependencies_from_ast(tree.body))
        while stack:
            node = stack.pop()
            if node in seen:
                continue
            seen.add(node)
            if node.startswith("var:"):
                stack.extend(read for _, reads in bindings.get(node.removeprefix("var:"), ()) for read in reads)
            else:
                answers.add(node)
        return len(answers) > 1

    def works(item_id: str, predicate: str) -> bool | None:
        """Whether the check can refuse an answer and accept one; ``None`` when
        that was left undecided."""
        if not classifications:
            return None
        if invariants.get(item_id) == "TAUTOLOGICAL":
            return False
        checks = builder.item_details[item_id]["postconditions"]
        if len({condition.get("predicate") for condition in checks}) == 1:
            # The item's verdict is this check's.
            return None if item_id in open_items else invariants.get(item_id) != "INFEASIBLE"
        alone = [{"predicate": predicate}]
        gate = _gate(builder, item_id)[0]
        accepted, whole = builder.compile_conditions_exactly(item_id, alone, kind="postcondition", record_gaps=False)
        passed = probe.can(And(gate, accepted, builder.answered_whole(item_id)))
        refused = probe.can(And(gate, Not(builder.compile_postcondition_truth(item_id, alone)))) if whole else True
        return False if False in (passed, refused) else None if None in (passed, refused) else True

    def distinct(predicates: Iterable[str]) -> dict[str, str]:
        """The comparing checks among ``predicates``, by what they say."""
        found = {}
        for predicate in predicates:
            tree = builder._parsed(predicate, "eval")
            if isinstance(tree, ast.Expression) and compares(tree):
                found.setdefault(ast.unparse(tree), predicate)
        return found

    written: dict[str, list[str]] = {}
    for record in records:
        if record["item_id"] in counted:
            written.setdefault(record["item_id"], []).append(record["predicate"])
    owners = [(counted[item_id], [item_id], predicates) for item_id, predicates in written.items()]
    for block in blocks:
        members = [item_id for item_id, block_id in counted.items() if block_id == block.get("id")]
        owners.append((block.get("id"), members, [c.get("predicate") or "" for c in block.get("postcondition") or []]))

    found: Counter[Any] = Counter()
    places: set[str] = set()
    for block_id, members, predicates in owners:
        for predicate in distinct(predicates).values():
            # A block's check is found at the first member it works for, or else
            # at the first it may work for.
            verdicts: dict[bool | None, str] = {}
            for item_id in members:
                verdicts.setdefault(works(item_id, predicate), item_id)
                if True in verdicts:
                    break
            place = verdicts.get(True, verdicts.get(None))
            if place is not None:
                found[block_id] += 1
                places.add(place)
            exact = exact and (True in verdicts or None not in verdicts)
    return _rate(found, questions, blocks, places, exact=exact)


# ---------------------------------------------------------------------------
# Length
# ---------------------------------------------------------------------------


class _Work:
    """An allowance of Z3 resource units for checks in one context."""

    def __init__(self, ctx: Context, units: int):
        self._ctx = ctx
        self._left = units

    @property
    def spent(self) -> bool:
        return self._left <= 0

    def ask(self, solver: Solver, units: int | None = None) -> CheckSatResult:
        """``solver.check()`` within the allowance, without the parts of Z3 that
        run by a clock (``z3/solver_budget.py``); ``unknown`` once it is used up."""
        for stage in _NONLINEAR_STAGES:
            solver.set(f"arith.nl.{stage}", False)
        solver.set("rlimit", max(1, min(units or CHECK_WORK, self._left)))
        before = _work_done(solver)
        answer = solver.check(BoolVal(True, self._ctx))
        self._left -= _work_done(solver) - before
        return answer


@dataclass(frozen=True)
class _Unit:
    """What is added to the length as one: an item, or a capped Group."""

    #: Each question's ``(item id, cost)``.
    members: tuple[tuple[str, int], ...]
    #: How many of them one respondent is asked, for a capped Group.
    cap: int | None = None

    @property
    def most(self) -> int:
        """The unit's cost where nothing keeps its members apart but the cap."""
        return sum(sorted((cost for _, cost in self.members), reverse=True)[: self.cap])


class _Walk:
    """What the analysis knows of each item's showing, as formulas over one world.

    ``gate`` holds the formula an item is shown under: the constant for a proven
    verdict, ``None`` where no formula stands for it in one world, so that the
    item counts as shown. ``tied`` are the items whose gate decides their skip.
    """

    def __init__(
        self,
        items: list[Any],
        topology: QMLTopology,
        builder: StaticBuilder,
        statuses: Mapping[str, str | None],
        undecided: set[str],
    ):
        self.builder = builder
        self.items = {item["id"]: item for item in items if item["id"] in builder.item_details}
        self._census = topology.asking.census
        self._dependencies = topology.dependencies
        written = builder._code_written_items()
        late = {item_id for item_id in self.items if builder.may_be_asked_later(item_id)}
        rosters = {item_id: item["_roster_block_id"] for item_id, item in self.items.items() if item.get("_roster_block_id")}
        coded = {rosters[item_id] for item_id in rosters if self.items[item_id].get("codeBlock")}
        self._place = {item_id: index for index, item_id in enumerate(topology.topological_order)}
        # An item the walk may ask later has no fixed place, so no None test of
        # its answer is settled by the place of the item that makes it.
        self.place = {item_id: index for item_id, index in self._place.items() if item_id not in late}
        self._names: dict[int, tuple[BoolRef, set[str]]] = {}
        self.gate: dict[str, BoolRef | None] = {}
        self.tied: set[str] = set()
        # What the model leaves free is named for the code unit that left it so:
        # an ``if`` it does not hold, or what a statement it does not hold marked.
        free = {
            name.partition("@")[2].partition("#")[0]
            for name in _names_in(builder.get_full_base())
            if name.startswith(("branch@", "marked@"))
        }
        self._rosters: dict[str, list[str]] = {}
        for item_id, roster in rosters.items():
            self._rosters.setdefault(roster, []).append(item_id)
        # In a Roster with code a variable may hold another value in each pass,
        # so a check that reads one may pass the first and refuse the next.
        unlike = {
            roster
            for roster in coded
            if any(
                name.startswith("var:")
                for item_id in self._rosters[roster]
                for name in self._check_reads(item_id)
            )
        }
        loose = set(rosters) | ((written | free) & self.items.keys()) | {i for i in self.items if self._reads_ahead(i)}
        for item_id in self.items:
            gate, exact = builder.compile_conditions_exactly(
                item_id, builder.item_details[item_id]["preconditions"], kind="precondition", record_gaps=False
            )
            waits = self._waits_for(item_id)
            many_valued = item_id in late or bool(waits & late) or any(
                other in rosters and (rosters[other] != rosters.get(item_id) or rosters[other] in coded) for other in waits
            )
            held = exact and item_id not in undecided and not many_valued
            if statuses.get(item_id) in ("NEVER", "ALWAYS"):
                self.gate[item_id] = BoolVal(statuses[item_id] == "ALWAYS", builder.ctx)
                held = item_id not in late
            else:
                if held and item_id in builder.items_with_none_tests():
                    gate = builder.none_tests_by_world(gate, self.place, skippable=True)
                self.gate[item_id] = gate if held else None
            if held and item_id not in written and builder._plain_writer(item_id):
                self.tied.add(item_id)
            if not held:
                loose.add(item_id)
        #: The items whose showing in a found interview rests on something a
        #: world leaves open. One code answers first is not asked, and where the
        #: store is in a form the model does not hold, its gate does not say so.
        self.open = {
            item_id
            for item_id in self.items
            if self.gate[item_id] is None
            or item_id in written
            or rosters.get(item_id) in unlike
            or (rosters.get(item_id) in coded and not self.always(item_id))
            or (not self.always(item_id) and self._waits_for(item_id) & loose)
            or self._left_open(self.gate[item_id], init_free=not free <= self.items.keys())
        }

    def _check_reads(self, item_id: str) -> set[str]:
        """What the item's checks read, a variable as ``var:name``."""
        trees = [
            self.builder._parsed(condition.get("predicate") or "", "eval")
            for condition in self.builder.item_details[item_id]["postconditions"]
        ]
        return {
            name
            for tree in trees
            if isinstance(tree, ast.Expression)
            for name in self.builder._extract_dependencies_from_ast(tree.body)
        }

    def _reads_ahead(self, item_id: str) -> bool:
        """Whether the item's codeBlock reads an answer the walk has not asked
        for yet: where it stops then, and so what it leaves, is open."""
        here = self._place[item_id]
        return any(self._place.get(other, -1) > here for other in self._direct[item_id])

    def always(self, item_id: str) -> bool:
        gate = self.gate[item_id]
        return gate is not None and is_true(gate)

    def names(self, formula: BoolRef) -> set[str]:
        """What ``formula`` reads, looked up once: one block gate stands in every
        member. The formula is held too: its id is its own only while it lives."""
        key = formula.get_id()
        if key not in self._names:
            self._names[key] = (formula, _names_in(formula))
        return self._names[key][1]

    def _left_open(self, formula: BoolRef | None, *, init_free: bool = False) -> bool:
        """Whether ``formula`` rests on something a world leaves open: a None
        test that no place in the walk settles, a variable read later than its
        place, or any variable where codeInit itself is not held whole."""
        if formula is None:
            return True
        free = ("answered@", "open@", "late@", "var@") if init_free else ("answered@", "open@", "late@")
        return any(name.startswith(free) for name in self.names(formula))

    @functools.cached_property
    def _direct(self) -> dict[str, set[str]]:
        """Per item, the items it waits for and the ones its codeBlock reads."""
        found = {}
        for item_id in self.items:
            reads = set(self._dependencies.get(item_id, ()))
            for node in self._census.code_reads.get(item_id, ()):
                reads.update(self._census.code_binders(node[len("var:") :]) if node.startswith("var:") else [node])
            found[item_id] = reads - {item_id}
        return found

    def _waits_for(self, item_id: str) -> set[str]:
        """Every item the showing of ``item_id`` rests on, through any number of
        conditions and codeBlocks."""
        seen: set[str] = set()
        stack = list(self._dependencies.get(item_id, ()))
        while stack:
            current = stack.pop()
            if current not in seen:
                seen.add(current)
                stack.extend(self._direct.get(current, ()))
        return seen

    def ties(self) -> list[BoolRef]:
        """Each tied item is skipped, and its codeBlock left out, exactly where
        its gate does not hold."""
        return [tie for item_id in self.items if item_id in self.tied for tie in self.settled(item_id, self.gate[item_id])]

    def settled(self, item_id: str, shown: BoolRef) -> list[BoolRef]:
        ctx = self.builder.ctx
        # The builder's own constants: whether the item reads as skipped
        # (``_skipped_choice``) and whether its codeBlock ran (``_writer_ran``).
        return [Bool(f"skipped@{item_id}", ctx) == Not(shown), Bool(f"ran@{item_id}", ctx) == shown]

    @functools.cached_property
    def _passes(self) -> dict[str, list[BoolRef] | None]:
        """Per Roster, when each of its labels is ticked; ``None`` for one whose
        mask the model does not hold."""
        found: dict[str, list[BoolRef] | None] = {}
        for roster, members in self._rosters.items():
            item = self.items[members[0]]
            mask = item["_roster_iterate_over"]
            # Judged where the walk reaches the Roster's first item.
            ticks = [
                self.builder.compile_conditions_exactly(
                    members[0],
                    [{"predicate": f"({mask}) >= 0 and ({mask}) // {key} % 2 != 0"}],
                    kind="precondition",
                    record_gaps=False,
                )
                for key in self.builder._roster_label_keys(item["_roster_labels"])
            ]
            held = all(exact and not self._left_open(ticked) for ticked, exact in ticks)
            found[roster] = [ticked for ticked, _ in ticks] if held else None
        return found

    def askings(self, item_id: str) -> list[BoolRef] | None:
        """When ``item_id`` is asked in a found interview, once per time it can be:
        per label for a Roster's item and never for one proven unreachable. ``None``
        where the model does not say."""
        builder, item = self.builder, self.items[item_id]
        gate = self.gate[item_id]
        if gate is not None and is_false(gate):
            return []
        if item_id in self.open or gate is None:
            return None
        if item.get("_roster_block_id"):
            passes = self._passes[item["_roster_block_id"]]
            return None if passes is None else [And(gate, ticked) for ticked in passes]
        if item.get("_group_block_id"):
            presence = builder._presence(item_id)
            return None if presence is None else [And(gate, presence)]
        return [gate]


def _length(
    items: list[Any],
    blocks: list[Any],
    topology: QMLTopology,
    builder: StaticBuilder,
    statuses: Mapping[str, str | None],
    undecided: set[str],
) -> dict[str, Any]:
    """The length measure, with ``found`` beside its value."""
    units = _units(items, builder, statuses)
    amounts: Counter[Any] = Counter()
    block_of = {item["id"]: item.get("blockId") for item in items}
    for unit in units:
        amounts[block_of[unit.members[0][0]]] += unit.most
    plain = sum(unit.most for unit in units)

    found: int | None = plain
    bound = plain
    checked = any(builder.item_details[item["id"]]["postconditions"] for item in items if item["id"] in builder.item_details)
    if checked or any(statuses.get(item_id) != "ALWAYS" for unit in units for item_id, _ in unit.members):
        found = None
        if not builder.solver_budget.load_dependent:
            walk = _Walk(items, topology, builder, statuses, undecided)
            bound, found = _solve(walk, units)
    price = {item_id: cost for unit in units for item_id, cost in unit.members}
    costliest = sorted((item for item in items if item["id"] in price), key=lambda item: -price[item["id"]])
    return {
        **measure(
            bound,
            exact=found == bound,
            blocks=top_blocks(blocks, amounts),
            examples=name_examples(costliest, price),
        ),
        "found": found,
    }


def _units(items: list[Any], builder: StaticBuilder, statuses: Mapping[str, str | None]) -> list[_Unit]:
    """What can be asked, in file order: every item with a cost that is not
    proven to be asked of nobody."""
    groups: dict[str, list[tuple[str, int]]] = {}
    units: list[_Unit | str] = []
    caps: dict[str, int] = {}
    for item in items:
        cost = answer_cost(item)
        if item.get("_roster_block_id"):
            cost *= len(builder._roster_label_keys(item["_roster_labels"]))
        if not cost or statuses.get(item["id"]) == "NEVER":
            continue
        group = item.get("_group_block_id")
        if group is None:
            units.append(_Unit(((item["id"], cost),)))
            continue
        if group not in groups:
            units.append(group)
        groups.setdefault(group, []).append((item["id"], cost))
        caps[group] = item["_group_count"]
    return [_Unit(tuple(groups[unit]), caps[unit]) if isinstance(unit, str) else unit for unit in units]


def _solve(walk: _Walk, units: list[_Unit]) -> tuple[int, int | None]:
    """``(proven bound, longest interview found or None)``, solved in a context
    of its own."""
    terms = _Terms(walk, units)
    world = _conjuncts([walk.builder.get_full_base(), *walk.ties()])
    world += _one_value_each(gate for gate in walk.gate.values() if gate is not None)
    ctx = Context()
    bound = _bound(walk, terms, world, _Work(ctx, BOUND_WORK), ctx)
    return bound, _longest_found(walk, units, world, _Work(ctx, FOUND_WORK), ctx, bound)


def _conjuncts(formulas: Iterable[BoolRef]) -> list[BoolRef]:
    """What ``formulas`` say together, one thing each."""
    found = []
    stack = list(formulas)[::-1]
    while stack:
        formula = stack.pop()
        if is_and(formula):
            stack.extend(formula.children()[::-1])
        elif not is_true(formula):
            found.append(formula)
    return found


@dataclass
class _Island:
    """Formulas that share no name with any other, so what holds in one says
    nothing of the rest, and the terms they decide, by place."""

    formulas: list[BoolRef]
    terms: list[int]

    def solver(self, ctx: Context) -> Solver:
        solver = Solver(ctx=ctx)
        solver.add([formula.translate(ctx) for formula in self.formulas])
        return solver


def _islands(walk: _Walk, formulas: list[BoolRef], terms: list[set[str]]) -> list[_Island]:
    """``formulas`` and the terms with these ``names``, apart where they share
    nothing. Each island is a small problem where the whole questionnaire is a
    hard one. One that is false of itself belongs to every island."""
    false = [formula for formula in formulas if is_false(formula)]
    found = []
    for group in _related([*(walk.names(formula) for formula in formulas), *terms]):
        places = [index - len(formulas) for index in group if index >= len(formulas)]
        found.append(_Island([formulas[index] for index in group if index < len(formulas)] + false, places))
    return found


def _names_in(formula: BoolRef) -> set[str]:
    """The names ``formula`` reads, over Z3's own functions: the wrappers of the
    Python package cost more here than all the solving."""
    ref = formula.ctx_ref()
    found: set[str] = set()
    seen: set[int] = set()
    stack = [formula.as_ast()]
    while stack:
        node = stack.pop()
        key = z3core.Z3_get_ast_id(ref, node)
        if key in seen or z3core.Z3_get_ast_kind(ref, node) != Z3_APP_AST:
            continue
        seen.add(key)
        app = z3core.Z3_to_app(ref, node)
        count = z3core.Z3_get_app_num_args(ref, app)
        if count:
            stack.extend(z3core.Z3_get_app_arg(ref, app, place) for place in range(count))
            continue
        decl = z3core.Z3_get_app_decl(ref, app)
        if z3core.Z3_get_decl_kind(ref, decl) == Z3_OP_UNINTERPRETED:
            found.add(z3core.Z3_get_symbol_string(ref, z3core.Z3_get_decl_name(ref, decl)))
    return found


class _Terms:
    """What the conditional units add to the length, by what decides it.

    Items under one gate are one term, so a block of questions behind one answer
    is as small a problem as one question. A capped Group is one term of its
    own, since its cap spans its members.
    """

    def __init__(self, walk: _Walk, units: list[_Unit]):
        #: What is asked whatever the gates say.
        self.constant = 0
        #: Each term as ``({when: cost}, what limits it, its plain sum)``.
        self.terms: list[tuple[dict[BoolRef, int], list[BoolRef], int]] = []
        #: What each term reads.
        self.names: list[set[str]] = []
        shared: dict[BoolRef, int] = {}
        for number, unit in enumerate(units):
            gates = [walk.gate[item_id] for item_id, _ in unit.members]
            # An item without a formula counts as shown, and a Group is added up
            # whole unless a condition keeps one of its members away.
            if all(gate is None or is_true(gate) for gate in gates):
                self.constant += unit.most
            elif unit.cap is None:
                shown, cost = gates[0], unit.most
                if shown in shared:
                    costs, limits, plain = self.terms[shared[shown]]
                    self.terms[shared[shown]] = ({shown: costs[shown] + cost}, limits, plain + cost)
                else:
                    shared[shown] = len(self.terms)
                    self.terms.append(({shown: cost}, [], cost))
                    self.names.append(walk.names(shown))
            else:
                # Any members up to the cap: the costliest whose gate holds are
                # among the choices, whichever the interview draws.
                ctx = walk.builder.ctx
                picks = {Bool(f"pick@{number}@{item_id}", ctx): cost for item_id, cost in unit.members}
                limits = [Implies(pick, gate) for pick, gate in zip(picks, gates, strict=True) if gate is not None]
                self.terms.append((picks, [*limits, AtMost(*picks, unit.cap)], unit.most))
                self.names.append(set().union(*(walk.names(limit) for limit in limits)))


def _related(names: list[set[str]]) -> list[list[int]]:
    """The places of ``names``, those that share a name together, directly or
    through others. Questions behind unrelated answers cannot keep each other
    away, so adding up what each group can reach loses nothing, and each is a
    small problem where one over all of them is a hard one. For the bound it only
    chooses what is asked together: a relation it misses leaves the sum too high,
    never too low."""
    parent = list(range(len(names)))

    def root(index: int) -> int:
        while parent[index] != index:
            parent[index] = index = parent[parent[index]]
        return index

    first: dict[str, int] = {}
    for index, held in enumerate(names):
        for name in sorted(held):
            parent[root(index)] = root(first.setdefault(name, index))
    groups: dict[int, list[int]] = {}
    for index in range(len(names)):
        groups.setdefault(root(index), []).append(index)
    return list(groups.values())


def _one_value_each(formulas: Iterable[BoolRef]) -> list[BoolRef]:
    """That a number has one value, said of each that ``formulas`` compares with
    several. It holds in every world; the solver would otherwise find it out pair
    by pair, which for an answer with many codes uses up the work."""
    values: dict[Any, dict[Any, BoolRef]] = {}
    seen: set[int] = set()
    stack: list[Any] = list(formulas)
    while stack:
        node = stack.pop()
        if node.get_id() in seen:
            continue
        seen.add(node.get_id())
        if is_eq(node):
            sides = sorted(node.children(), key=is_int_value)
            if is_const(sides[0]) and not is_int_value(sides[0]) and is_int_value(sides[1]):
                values.setdefault(sides[0], {})[sides[1].as_long()] = node
        stack.extend(node.children())
    return [AtMost(*atoms.values(), 1) for atoms in values.values() if len(atoms) > 2]


def _bound(walk: _Walk, terms: _Terms, world: list[BoolRef], work: _Work, ctx: Context) -> int:
    """The maxima of what is solved together, added up. Where the formulas
    themselves were not shown to hold, the plain sum: every maximum over an
    impossible world would be nought."""
    total = terms.constant
    for island in _islands(walk, world, terms.names):
        mine = [terms.terms[index] for index in island.terms]
        solver = island.solver(ctx) if mine else None
        if solver is None or work.ask(solver, WORLD_WORK) != sat:
            total += sum(plain for _, _, plain in mine)
            continue
        # Terms can be tied through a variable alone. Where the island is too
        # large for one chunk, those that read something in common stay together.
        whole = [list(range(len(mine)))]
        for group in whole if len(mine) <= CHUNK_GATES else _related([terms.names[index] for index in island.terms]):
            for start in range(0, len(group), CHUNK_GATES):
                total += _chunk_maximum([mine[index] for index in group[start : start + CHUNK_GATES]], solver, work)
    return total


def _chunk_maximum(chunk: list[tuple[dict[BoolRef, int], list[BoolRef], int]], world: Solver, work: _Work) -> int:
    """A proven bound on what ``chunk`` can add in one world: its maximum, or where
    that was left undecided, the less of what was proven and its halves' sum."""
    costs = {shown.translate(world.ctx): cost for term, _, _ in chunk for shown, cost in term.items()}
    low, high = 0, sum(plain for _, _, plain in chunk)
    target = high
    with pushed(world):
        world.add([limit.translate(world.ctx) for _, limits, _ in chunk for limit in limits])
        while low < high:
            with pushed(world):
                world.add(PbGe(list(costs.items()), target))
                answer = work.ask(world)
                if answer == sat:
                    low = max(target, _reached(world, costs))
            if answer == unsat:
                high = target - 1
            elif answer != sat:
                break
            target = (low + high + 1) // 2
    if low >= high or len(chunk) == 1 or work.spent:
        return high
    middle = len(chunk) // 2
    return min(high, _chunk_maximum(chunk[:middle], world, work) + _chunk_maximum(chunk[middle:], world, work))


def _reached(solver: Solver, costs: Mapping[BoolRef, int]) -> int:
    """What the model of the last check adds up to."""
    model = solver.model()
    return sum(cost for shown, cost in costs.items() if is_true(model.eval(shown, model_completion=True)))


def _longest_found(
    walk: _Walk, units: list[_Unit], world: list[BoolRef], work: _Work, ctx: Context, bound: int
) -> int | None:
    """The longest interview the solver produces, as far as the work goes.

    It adds to ``world`` what makes a model an interview: the answers pass the
    checks the model holds (one it does not hold is taken as passable), nothing
    raises, and no answer is left blank. An item whose showing the model leaves
    open adds nothing, so the number is never more than the interview it stands
    for asks.
    """
    builder = walk.builder
    source = [Not(Bool(f"blank@{item_id}", builder.ctx)) for item_id in walk.items]
    source += [Not(choice) for choice in builder._slot_choices.values()]
    costs: Counter[BoolRef] = Counter()
    price = {item_id: cost for unit in units for item_id, cost in unit.members}
    for item_id, item in walk.items.items():
        askings = walk.askings(item_id)
        for asked in askings or ():
            if item_id in price:
                costs[asked] += price[item_id] // len(askings)
        if item.get("_group_block_id") and askings:
            source.extend(walk.settled(item_id, askings[0]))
        checks = builder.item_details[item_id]["postconditions"]
        if checks and askings != []:
            passed = builder.none_tests_by_world(
                builder.compile_conditions(item_id, checks, kind="postcondition"), walk.place, skippable=True
            )
            # Its check tests the answer it was just given. A Roster's passes
            # may all be answered alike, so one world speaks for each.
            source.extend(answered for answered, read in builder.answered_reads(passed) if read == item_id)
            # Its check then reads no skip of its own either. One that may or may
            # not be asked has to pass as if it were.
            passed = And(Not(Bool(f"skipped@{item_id}", builder.ctx)), passed)
            source.append(passed if askings is None else Implies(Or(*askings), passed))
    formulas = [*world, *_conjuncts(source)]
    formulas += [
        builder.cannot_raise(choice)
        for formula in [*formulas, *costs]
        if any(name.startswith(("raised@", "unbound@", "none@")) for name in walk.names(formula))
        for choice in builder.raise_choices(formula)
    ]
    priced = [(asked, cost) for asked, cost in costs.items() if not is_true(asked)]
    fixed = sum(costs.values()) - sum(cost for _, cost in priced)

    searches, rest = [], _Island([], [])
    for island in _islands(walk, formulas, [walk.names(asked) for asked, _ in priced]):
        if island.terms:
            searches.append(_Search(walk, island, [priced[index] for index in island.terms], work, ctx))
        else:
            rest.formulas += island.formulas
    # One interview has to hold everywhere, so each is asked about before the
    # work goes into making any of them longer.
    if work.ask(rest.solver(ctx), WORLD_WORK) != sat or any(not search.holds() for search in searches):
        return None
    for search in searches:
        others = fixed + sum(other.best for other in searches if other is not search)
        search.lengthen(bound - others)
    # Nothing vouched for is no interview found.
    return fixed + sum(search.best for search in searches) or None


class _Search:
    """The search for the longest interview on one island."""

    def __init__(self, walk: _Walk, island: _Island, priced: list[tuple[BoolRef, int]], work: _Work, ctx: Context):
        self._world = island.solver(ctx)
        self._work = work
        self._costs = [(asked.translate(ctx), cost) for asked, cost in priced]
        self._names = [walk.names(asked) for asked, _ in priced]
        #: The most a model added up to.
        self.best = 0

    def holds(self) -> bool:
        """Whether the solver produced an interview at all."""
        found = self._work.ask(self._world, WORLD_WORK) == sat
        if found:
            self.best = _reached(self._world, dict(self._costs))
        return found

    def lengthen(self, high: int) -> None:
        """Look for a longer one, up to ``high``.

        Part by part first, each kept at what it reached: many small questions
        get far where one over everything would use up the work. What the order
        of the parts costs (an early short branch taken for good), the search
        over everything then makes up for, as far as the work goes.
        """
        parts = [
            dict(self._costs[index] for index in group[start : start + PART_GATES])
            for group in _related(self._names)
            for start in range(0, len(group), PART_GATES)
        ]
        if len(parts) > 1:
            with pushed(self._world):
                for part in parts:
                    reached = self._climb(part, 0, sum(part.values()))
                    self._world.add(PbGe(list(part.items()), reached))
        costs = dict(self._costs)
        self._climb(costs, self.best, min(high, sum(costs.values())))

    def _climb(self, costs: Mapping[BoolRef, int], low: int, high: int) -> int:
        """The most ``costs`` was seen to add up to between ``low``, which was
        seen, and ``high``; every model on the way may be the best so far."""
        # The top first, which is often reached; then from below in growing
        # steps, since a question with room to spare costs little.
        target, step = high, 1
        while low < high and not self._work.spent:
            with pushed(self._world):
                self._world.add(PbGe(list(costs.items()), target))
                reached = self._work.ask(self._world) == sat
                if reached:
                    low = max(target, _reached(self._world, costs))
                    self.best = max(self.best, _reached(self._world, dict(self._costs)))
            if reached:
                step *= 2
            else:
                high, step = target - 1, max(1, step // 2)
            target = min(high, low + step)
        return low

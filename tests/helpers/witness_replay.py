"""
Witness replay: drive the runtime with the solver's own answers for a gate.

For each item the validator calls CONDITIONAL on an exactly lowered
precondition, Z3 is asked for a model in which the gate holds and one in
which it does not. Each model is decoded to the answers it gives the items
before that one and walked through ``FlowProcessor``: the item must be
presented in the first walk and skipped in the second. A walk that disagrees
is a mismatch between the model and the runtime, found on a real
questionnaire without enumerating its answers.

Two rules make a raw model a walk (both measured on the template library):

- an earlier gated item is skipped exactly when its own gate is false in the
  model, so ``skipped@Y == Not(P_Y)`` is asserted for every gated item;
- a predicate's own ``answered@X#n`` symbol is replaced by the item's world
  state (``answered_by_world``), as the guard tree does, so one model speaks
  of one answer per item. That holds where X is asked before the item the
  gate belongs to; a gate that tests its own item's answer is left out.

The first rule ties a skip only where a gate states it. A skip no gate states
stays the solver's free choice: an item whose gate did not lower whole, and a
member of a Roster or of a ``count``-capped Group, which is asked by ticked
key or by draw. A gate whose showing rests on such an item (the item itself,
or one its conditions read, through any number of gates) is left out: its
model need not be a walk.

A blank and a skip are read off the model by their named constants; a Comment
is answered None, and an item with no Z3 value is answered some text in its
own shape (one string, one per question of a QuestionGroup). A Roster on the
way is walked once per ticked key, each iteration given the item's one
answer. A walk the runtime stops before the item (an answer the model gives
is refused: the base formula leaves postconditions out; or a place is
presented a second time) is "not drivable" and claims nothing.
"""

from __future__ import annotations

import copy
import logging
from dataclasses import dataclass
from typing import Any

from askalot_qml.core.controls import answer_shape
from askalot_qml.core.flow_processor import FlowProcessor
from askalot_qml.core.validation_processor import ValidationProcessor
from askalot_qml.models.qml_state import SOURCE_RESPONDENT, QMLState
from askalot_qml.z3.global_formula import GlobalFormula
from askalot_qml.z3.static_builder import StaticBuilder
from z3 import Bool, BoolRef, Not, Solver, is_true, sat, substitute

#: What a text item is answered with when the model says it is answered.
_SOME_TEXT = "x"

#: The outcomes of one replay.
REALIZED = "realized"
MISMATCH = "mismatch"
NOT_DRIVABLE = "not drivable"
NO_MODEL = "no model"


@dataclass(frozen=True)
class Replay:
    """One gate, one polarity: ``want`` is whether the model has the gate
    true, ``outcome`` what the walk showed, ``answers`` what it was given."""

    item_id: str
    want: bool
    outcome: str
    answers: tuple[tuple[str, Any], ...] = ()
    detail: str = ""


def _constants(expression: Any) -> dict[str, Any]:
    """The uninterpreted constants of ``expression`` by name."""
    found: dict[str, Any] = {}
    seen: set[int] = set()
    stack = [expression]
    while stack:
        node = stack.pop()
        if node.get_id() in seen:
            continue
        seen.add(node.get_id())
        if node.num_args() == 0 and "@" in node.decl().name():
            found[node.decl().name()] = node
        stack.extend(node.children())
    return found


def exact_gate(builder: StaticBuilder, item_id: str, position: dict[str, int]) -> BoolRef | None:
    """The precondition of ``item_id`` over world state, or None when it did
    not lower whole or still holds a per-predicate symbol with no world
    reading (the replay claims nothing about such a gate). ``position`` is
    each item's place in the walk: the world says whether X is answered only
    once the walk is past X, so a gate that tests its own item's answer, or
    one asked later, has no world reading."""
    conditions = builder.item_details[item_id].get("preconditions")
    if not conditions:
        return None
    gate, exact = builder.compile_conditions_exactly(item_id, conditions, kind="precondition")
    if not exact:
        return None
    replacements = []
    for name, symbol in _constants(gate).items():
        minted = builder.answered_mint(name)
        if minted is None:
            continue
        read, context = minted
        if read not in position or context not in position or position[read] >= position[context]:
            return None
        world = builder.answered_by_world(read, skippable=True)
        if world is None:
            return None
        replacements.append((symbol, world))
    return substitute(gate, *replacements) if replacements else gate  # type: ignore[return-value]


def _some_text(item: dict[str, Any]) -> Any:
    """Some text in the shape ``item`` is answered in: one string, a list of
    one per question of a QuestionGroup, rows of cells of a MatrixQuestion
    (the runtime refuses a bare string there as out of the item's domain)."""
    answer: Any = _SOME_TEXT
    for size in reversed(answer_shape(item) or ()):
        answer = [copy.deepcopy(answer) for _ in range(size)]
    return answer


def _answers(builder: StaticBuilder, model: Any) -> dict[str, Any]:
    """Every item's answer in ``model``: None for a blank or a skip."""
    witness = GlobalFormula(builder)._extract_witness(model)
    answers: dict[str, Any] = {}
    for item_id in builder.item_order:
        unanswered = any(
            is_true(model.eval(Bool(f"{mark}@{item_id}", builder.ctx), model_completion=True))
            for mark in ("blank", "skipped")
        )
        if unanswered:
            answers[item_id] = None
        elif f"{item_id}.outcome" in witness:
            answers[item_id] = witness[f"{item_id}.outcome"]
        else:
            # An item with no Z3 value (free text) is answered with some text.
            answers[item_id] = _some_text(builder.state.get_item(item_id) or {})
    return answers


def _walk_to(state: QMLState, target: str, answers: dict[str, Any], limit: int = 2000) -> tuple[bool, str, list[tuple[str, Any]]]:
    """Walk ``state`` answering from ``answers`` until ``target`` is
    presented or the walk ends: whether it was presented, why the walk
    stopped early if it did, and what was answered."""
    given: list[tuple[str, Any]] = []
    presented: set[tuple[str, Any]] = set()
    for _ in range(limit):
        item = FlowProcessor.from_cached_state(state).get_current_item(state, backward=False)
        if item is None or item.get("isLast"):
            return False, "", given
        if item["id"] == target:
            return True, "", given
        # A place in a walk is an item in one iteration: a Roster presents its
        # items once per ticked key. A place presented again is a walk that
        # neither reached the target nor ended, so it vouches for nothing.
        place = (item["id"], item.get("_roster_current_key"))
        if place in presented:
            return False, f"{item['id']} presented again", given
        presented.add(place)
        answer = None if item.get("kind") == "Comment" else copy.deepcopy(answers.get(item["id"]))
        given.append((item["id"], answer))
        result = FlowProcessor.from_cached_state(state).process_item(
            state, item["id"], answer, source=SOURCE_RESPONDENT
        )
        if not result.get("success"):
            return False, f"{item['id']} refused: {result.get('reason') or 'postcondition'}", given
    return False, "walk limit", given


def replayable(doc: dict[str, Any]) -> bool:
    """Whether the replay speaks about ``doc``: a questionnaire with author
    code is left out, because a gate over a variable is decided by what the
    code computes along the walk, which the answers of one model do not
    reproduce."""
    return not doc.get("codeInit") and not any(item.get("codeBlock") for item in doc["items"])


def _settled_with(depends: dict[str, set[str]], item_id: str) -> set[str]:
    """``item_id`` and every item its showing rests on: the items its
    conditions read, and theirs, through any number of gates."""
    found: set[str] = set()
    stack = [item_id]
    while stack:
        current = stack.pop()
        if current not in found:
            found.add(current)
            stack.extend(depends.get(current, ()))
    return found


def _free_skips(builder: StaticBuilder, gates: dict[str, BoolRef | None]) -> set[str]:
    """The items whose skip no tie states, so the solver chooses it freely:
    one whose gate did not lower whole, and a member of a Roster or of a
    ``count``-capped Group, which the runtime asks by ticked key or by draw
    whatever its gate says."""
    free: set[str] = set()
    for item_id in builder.item_order:
        item = builder.state.get_item(item_id) or {}
        drawn = item.get("_roster_block_id") or item.get("_group_block_id")
        if drawn or (builder.item_details[item_id].get("preconditions") and gates[item_id] is None):
            free.add(item_id)
    return free


def replay_gates(doc: dict[str, Any]) -> list[Replay]:
    """Both witnesses of the exact CONDITIONAL gate of every item of the loaded
    questionnaire ``doc``, replayed through the runtime. Nothing for a
    questionnaire that is not ``replayable`` or whose file order asks a
    condition before what it waits for (a dependency cycle or a file-order
    conflict: the walk reads that answer as not given yet, the model as
    given), and nothing for a gate whose
    showing rests on a skip the model leaves free (``_free_skips``)."""
    replays: list[Replay] = []
    if not replayable(doc):
        return replays
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        processor = ValidationProcessor(QMLState(copy.deepcopy(doc)))
        if any(issue["type"] in {"dependency_cycle", "file_order_conflict"} for issue in processor.to_issues()):
            return replays
        classes = processor.get_item_classifications()
        builder = processor.engine.static_builder
        start = QMLState(copy.deepcopy(doc))
        FlowProcessor(start)
        position = {item_id: place for place, item_id in enumerate(start.get_navigation_path())}
        gates = {item_id: exact_gate(builder, item_id, position) for item_id in builder.item_order}
        ties = [
            Bool(f"skipped@{item_id}", builder.ctx) == Not(gate) for item_id, gate in gates.items() if gate is not None
        ]
        free = _free_skips(builder, gates)
        depends = builder.topology.dependencies
        for item_id in builder.item_order:
            gate = gates[item_id]
            if gate is None or (classes[item_id].get("precondition") or {}).get("status") != "CONDITIONAL":
                continue
            if _settled_with(depends, item_id) & free:
                continue
            for want, formula in ((True, gate), (False, Not(gate))):
                solver = Solver(ctx=builder.ctx)
                solver.add(builder.get_reachability_base(), formula, *ties)
                # Asked of Z3 itself, not through the analysis's budget: the
                # replay wants a model, not a verdict, and the share of models
                # the runtime stops was measured on the ones this call picks.
                solver.set("timeout", 10_000)
                if solver.check() != sat:
                    replays.append(Replay(item_id, want, NO_MODEL))
                    continue
                answers = _answers(builder, solver.model())
                shown, stopped, given = _walk_to(copy.deepcopy(start), item_id, answers)
                outcome = NOT_DRIVABLE if stopped else REALIZED if shown == want else MISMATCH
                replays.append(Replay(item_id, want, outcome, tuple(given), stopped))
        return replays
    finally:
        logging.disable(previous)

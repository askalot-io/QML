"""The two dimensions of a questionnaire's shape that need its item inventory.

The other five are measured from the QML alone
(``askalot_qml.core.questionnaire_shape``, whose measure dict both use). These
two are computed when they are read, because saving an inventory makes no new
version of the questionnaire. Nothing is judged and no model is asked: the
numbers are counts of what the entries state.

A question is counted here as the inventory describes it: each row of a group
or a matrix is one question with its own facts laid over its item's (as
``coverage.covering_links`` counts), because a battery of five statements
measures its construct with five questions. A question without an entry
measures nothing stated and serves no KPI.

- ``depth_measure``: questions per construct, over the questions whose kind of
  measure is in ``DEPTH_KINDS``. A fact or a behaviour is asked once and needs
  no second question, so those would only pull the number down. A block's value
  is its number of such questions. The examples are of the construct with the
  fewest questions, where one more would help most.
- ``focus_measure``: the percentage of questions that name a KPI. Any KPI an
  entry names counts, whether or not the project's paper numbers it, so that
  the same two versions always give the same number. A block's value is the part
  of the percentage its own questions make up. The examples are items
  that name none in any row, since those are the ones to look at, and items
  linked in part only where there is no such item.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from typing import Any

from askalot_qml.core.questionnaire_shape import (
    REASON_NO_QUESTIONS,
    measure,
    name_examples,
    top_blocks,
)
from askalot_qml.inventory.model import (
    ItemEntry,
    ItemInventory,
    construct_key,
    plain_text,
    row_texts,
)
from askalot_qml.inventory.warnings import asking_items, effective_facts, is_stated
from askalot_qml.messages import N_

#: The kinds of measure one question alone does not capture well.
DEPTH_KINDS = frozenset({"opinion", "feeling", "evaluation", "intention", "knowledge"})

REASON_NO_INVENTORY = N_("Not available: the questionnaire has no item inventory.")
REASON_NO_CONSTRUCTS = N_(
    "Not available: the item inventory names no construct that is an opinion, a feeling, an evaluation, "
    "an intention or knowledge."
)


def depth_measure(qml: dict[str, Any], inventory: ItemInventory | None) -> dict[str, Any]:
    """Questions per construct, one decimal, with ``smallest``: how many questions
    the construct with the fewest has, whose wording the examples give."""
    if inventory is None:
        return {**measure(None, reason=REASON_NO_INVENTORY), "smallest": None}
    constructs: dict[str, list[dict[str, Any]]] = {}
    blocks: Counter[Any] = Counter()
    for item, facts in _questions(qml, inventory):
        if facts["kind"] in DEPTH_KINDS and is_stated(facts["construct"]):
            constructs.setdefault(construct_key(facts["construct"]), []).append(item)
            blocks[item.get("blockId")] += 1
    if not constructs:
        return {**measure(None, reason=REASON_NO_CONSTRUCTS), "smallest": None}
    smallest = min(constructs.values(), key=len)
    # A battery stands here once per row, and two items can share a wording.
    worded = {plain_text(str(item.get("title") or "")): item for item in reversed(smallest)}
    return {
        **measure(
            round(blocks.total() / len(constructs), 1),
            blocks=top_blocks(qml.get("blocks") or [], blocks),
            count=blocks.total(),
            of=len(constructs),
            examples=name_examples(asking_items(qml), (item["id"] for item in worded.values())),
        ),
        "smallest": len(smallest),
    }


def focus_measure(qml: dict[str, Any], inventory: ItemInventory | None) -> dict[str, Any]:
    """The percentage of questions that serve a KPI, one decimal."""
    if inventory is None:
        return measure(None, reason=REASON_NO_INVENTORY)
    asked = list(_questions(qml, inventory))
    if not asked:
        return measure(None, reason=REASON_NO_QUESTIONS)
    serving = Counter(item.get("blockId") for item, facts in asked if facts["kpis"])
    linked = {item["id"] for item, facts in asked if facts["kpis"]}
    return measure(
        round(100 * serving.total() / len(asked), 1),
        blocks=top_blocks(
            qml.get("blocks") or [], {block: round(100 * count / len(asked), 1) for block, count in serving.items()}
        ),
        count=serving.total(),
        of=len(asked),
        # A battery with one linked row is no example of a question without a KPI.
        examples=name_examples(asking_items(qml), {item["id"] for item, _ in asked} - linked),
    )


def _questions(qml: dict[str, Any], inventory: ItemInventory) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
    """Each question's item and facts, a battery row by row."""
    for item in asking_items(qml):
        entry = inventory.items.get(item["id"]) or ItemEntry()
        for position in range(1, len(row_texts(item)) + 1) or [None]:
            yield item, effective_facts(entry, position)

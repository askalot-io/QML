"""The living item inventory of a questionnaire: what each item is meant to measure.

``model`` is the closed ``item-inventory/v1`` schema with its patch operations
and the row rules of a battery; ``warnings`` compares an inventory with a
loaded QML and answers the disagreements; ``coverage`` reads goal coverage off
the KPIs the entries name; ``view`` joins the two into the plain facts a
readable document is drawn from; ``shape`` measures the two dimensions of a
questionnaire's shape that need an inventory. All are pure functions over
content the caller holds.
"""

from askalot_qml.inventory.coverage import collection_modes, covering_links, goal_coverage
from askalot_qml.inventory.model import (
    INVENTORY_SCHEMA,
    MEASURE_KINDS,
    ORIGIN_MODES,
    PURPOSES,
    QML_OWNED_KEYS,
    ItemEntry,
    ItemInventory,
    Origin,
    PatchResult,
    RowFacts,
    apply_patch,
    construct_key,
    empty_inventory,
    parse_inventory,
    plain_text,
    row_texts,
    rows_digest,
    serialize_inventory,
    without_kpis,
)
from askalot_qml.inventory.shape import depth_measure, focus_measure
from askalot_qml.inventory.view import inventory_view_facts, item_hints
from askalot_qml.inventory.warnings import (
    ENTRY_ITEM_KINDS,
    INVENTORY_FACTS,
    asking_items,
    inventory_warnings,
    warning_counts,
)

__all__ = [
    "ENTRY_ITEM_KINDS",
    "INVENTORY_FACTS",
    "INVENTORY_SCHEMA",
    "MEASURE_KINDS",
    "ORIGIN_MODES",
    "PURPOSES",
    "QML_OWNED_KEYS",
    "ItemEntry",
    "ItemInventory",
    "Origin",
    "PatchResult",
    "RowFacts",
    "apply_patch",
    "asking_items",
    "collection_modes",
    "construct_key",
    "covering_links",
    "depth_measure",
    "empty_inventory",
    "focus_measure",
    "goal_coverage",
    "inventory_view_facts",
    "inventory_warnings",
    "item_hints",
    "parse_inventory",
    "plain_text",
    "row_texts",
    "rows_digest",
    "serialize_inventory",
    "warning_counts",
    "without_kpis",
]

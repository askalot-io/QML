"""
QMLDiagramIR - Positions-free structural IR for QML questionnaires.

Emits a typed intermediate representation consumed by the React + React Flow
webview in the QML Explorer extension. The webview runs ELK.js client-side
for layout — this module never computes positions.

IR shape (top-level arrays, no flat `nodes[]` with a `type` discriminator):

    {
      "blocks":     [{id, title, kind, iterate_over?, labels?, label_count?,
                      count?,
                      classification?, precondition_count, postcondition_count}, ...],
                      # Roster: iterate_over/labels/label_count.
                      # Group (capped): count (the N draw cap) — drives the
                      #         count badge in the diagram-viewer. An uncapped
                      #         Group omits count entirely.
      "items":      [{id, block_id, title, kind, control_type, classification}, ...],
      "conditions": [{id, owner_id, owner_kind, kind, predicate_label,
                      predicate, source_index,
                      references: [{kind, target_id}]}, ...],  # kind: "pre"|"post"
                      # references: "item_outcome" → item_id;
                      #             "variable_read" → the var_<name>_v<n> current
                      #             where the condition is read (_VariableVersions)
      "variables":  [{id, name, version, anchor_item_id}, ...],
      "edges":      [{source, target, kind}],
                    # kind: "topology"|"cycle"|"version_chain"|"condition_ref"
                    #       |"bitmask_source"|"code_ref"
                    # condition_ref edges connect a condition chiclet to each
                    # item/variable its predicate reads — one edge per reference.
                    # bitmask_source edges run from a Roster block id to the
                    # item/variable supplying its `iterateOver` bitmask (one
                    # edge per resolved reference). Source is the block id;
                    # target is an item id (item-outcome read) or the
                    # var_<name>_v<n> current at the Roster (variable read).
                    # code_ref edges run from an item whose codeBlock reads
                    # another item's answer, or a variable it does not set
                    # itself, to that item or variable version. ref_kind on
                    # the last three: "item_outcome"|"variable_read".
      "metadata":   {has_cycles, topological_order, cycle_nodes, cycle_edges}
    }

The guard tree (#1970) is not part of this IR: the branching structure the
tree view draws (items grouped by effective guard and nested by Z3-proven
implication) is built on demand by `ValidationProcessor.get_guard_tree()`
(`core/qml_guard_tree.py`), served by `POST /guard-tree`, and placed at
`metadata.guard_tree` by QML Explorer once it arrives. Its shape:

    {"trunk": [item_id, ...],
     "nodes": [{id, predicates, label, parent (node id | null = trunk), items,
                depth, exact,
                status ("conditional"|"always"|"never"|"undecided"),
                exclusive_with, overlaps_with, undecided_with,
                undecided_parents, also_under}, ...],
     "budget_exhausted": bool, "checks": {run, undecided}}
    # or {"error": "..."} when it could not be built

`apply_validation_coloring()` inlines classification onto block/item entries
directly (no separate `classes` map) — single-pass consumption for the client.
"""

import ast
import logging
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Sequence
from typing import Any

from askalot_qml.core.asking_order import VARIABLE
from askalot_qml.core.qml_topology import QMLTopology
from askalot_qml.models.qml_state import QMLState
from askalot_qml.predicate_ast import certainly_binds
from askalot_qml.z3.static_builder import StaticBuilder


class QMLDiagramIR:
    """Generate positions-free structural IR for QML questionnaires."""

    def __init__(self, topology: QMLTopology, static_builder: StaticBuilder, questionnaire_state: QMLState):
        self.topology = topology
        # The SSA versions the variable nodes are drawn from; the topology is
        # the text's alone and holds none.
        self.static_builder = static_builder
        self.state = questionnaire_state
        self.logger = logging.getLogger(__name__)
        self.items_by_id = {
            item["id"]: item for item in self.state.get_all_items() if item.get("id")
        }
        # Pre-group items by their owning block. Without this, _emit_blocks
        # and _emit_conditions both call self.state.get_items_by_block(id)
        # for every block, which is a full-list scan each time — O(blocks ×
        # items) on a flat questionnaire.
        self.items_by_block: dict[str, list[dict]] = {}
        for item in self.state.get_items():
            block_id = item.get("blockId")
            if block_id:
                self.items_by_block.setdefault(block_id, []).append(item)

    # ------------------------------------------------------------------
    # Base IR — cacheable structure, no classification.
    # ------------------------------------------------------------------

    def generate_base_graph(self) -> dict:
        """Build the positions-free IR from the current topology and state."""
        topological_order: list[str] = list(self.topology.topological_order or [])
        has_cycles = bool(self.topology.has_cycles)
        topology_items = set(self.topology.items or [])

        blocks = self._emit_blocks(topology_items)
        items = self._emit_items(topology_items, topological_order)
        variables = self._emit_variables()
        versions = _VariableVersions(
            variables, self.topology.items or [], self._roster_passes(topology_items), self._always_sets
        )
        item_ids = set(self.items_by_id.keys())
        conditions = self._emit_conditions(topology_items, item_ids=item_ids, versions=versions)

        chain = topological_order if topological_order else list(topology_items)
        edges = self._emit_topology_edges(chain)
        edges.extend(self._emit_version_chain_edges())
        edges.extend(self._emit_condition_ref_edges(conditions))
        edges.extend(self._emit_bitmask_source_edges(topology_items, item_ids=item_ids, versions=versions))
        edges.extend(self._emit_code_ref_edges(versions))
        cycle_edges, cycle_members = self._emit_cycle_edges(chain)
        edges.extend(cycle_edges)

        # Mark topology edges that straddle cycle membership — the React layer
        # uses this to style them as in-cycle even though the edge kind stays
        # "topology" (the edge itself is not a cycle-closing arc).
        for edge in edges:
            if edge["kind"] == "topology":
                if edge["source"] in cycle_members and edge["target"] in cycle_members:
                    edge["in_cycle"] = True

        return {
            "blocks": blocks,
            "items": items,
            "conditions": conditions,
            "variables": variables,
            "edges": edges,
            "metadata": {
                "has_cycles": has_cycles,
                "topological_order": topological_order,
                "cycle_nodes": sorted(cycle_members),
                "cycle_edges": [
                    {"source": e["source"], "target": e["target"]} for e in cycle_edges
                ],
            },
        }

    def _emit_blocks(self, topology_items: set) -> list[dict]:
        """Emit one entry per block that contains at least one topology item."""
        out: list[dict] = []
        for block in self.state.get_blocks():
            block_id = block.get("id", "")
            if not block_id:
                continue
            block_items = self.items_by_block.get(block_id, [])
            if not any(item.get("id") in topology_items for item in block_items):
                continue

            kind = block.get("kind", "Group")
            entry: dict[str, Any] = {
                "id": block_id,
                "title": block.get("title", block_id),
                "kind": kind,
                "precondition_count": len(block.get("precondition", []) or []),
                "postcondition_count": len(block.get("postcondition", []) or []),
            }
            if kind == "Roster":
                labels = block.get("labels", {}) or {}
                entry["iterate_over"] = block.get("iterateOver", "")
                entry["labels"] = labels
                entry["label_count"] = len(labels)
            elif kind == "Group" and "count" in block:
                # A `count`-capped Group asks at most N of its inner items in
                # canonical order (the loader validates `count` as a positive
                # int — see qml_loader). `count` surfaces in the Group block
                # header in the diagram-viewer so authors see the draw cap.
                # An uncapped Group omits `count` entirely, so the badge only
                # renders when the block actually caps its draw.
                entry["count"] = block.get("count")
            out.append(entry)
        return out

    def _emit_items(
        self,
        topology_items: set,
        topological_order: list[str],
    ) -> list[dict]:
        """Emit item entries in topological order."""
        order = topological_order if topological_order else list(topology_items)
        out: list[dict] = []
        for item_id in order:
            item = self.items_by_id.get(item_id)
            if not item:
                continue
            kind = item.get("kind", "") or ""
            input_config = item.get("input", {}) if isinstance(item.get("input"), dict) else {}
            control_type = input_config.get("control", "") or ""
            out.append(
                {
                    "id": item_id,
                    "block_id": item.get("blockId", ""),
                    "title": item.get("title", "No title"),
                    "kind": kind,
                    "control_type": control_type,
                }
            )
        return out

    def _emit_conditions(
        self,
        topology_items: set,
        *,
        item_ids: set,
        versions: _VariableVersions,
    ) -> list[dict]:
        """Emit chiclet entries for block-level AND item-level pre/postconditions.

        Block-level conditions own ``owner_kind='block'`` and reference the
        block id. Item-level conditions reference the item id. Each scope's
        conditions live ONLY on their owner (R25, 2026-05-14) — the QML
        loader no longer prepends block conditions onto items at load time.
        The Z3 builder and runtime FlowProcessor compose block + item at
        evaluation time; the diagram renders them at their natural scope.

        Each condition also carries a `references` list — `{kind, target_id}`
        entries derived from the predicate AST. `kind='item_outcome'` points at
        the item whose answer is read; `kind='variable_read'` points at the
        variable version current where the condition is read. See
        `_extract_predicate_references` for the parser.

        A block's condition is read at each of its members, and a member's
        codeBlock can set the variable for the next: it points at the version
        its first member reads and at the one its last does, not at one per
        member, which for a counter would be an arrow per item. A condition read
        in a Roster also points at what the iteration before left
        (`_VariableVersions.read`).
        """
        out: list[dict] = []

        # Block-level conditions — emitted once per block. R24/R25 (2026-05-14):
        # the loader no longer merges block conds into items, so the diagram
        # simply walks block.precondition / block.postcondition here and the
        # item-level branch below walks the item's own lists directly. Full
        # predicate text is used as the label — no truncation, no AND-split.
        for block in self.state.get_blocks():
            block_id = block.get("id", "")
            if not block_id:
                continue
            members = self._members(block_id, topology_items)
            if not members:
                continue
            self._emit_condition_list(
                owner=block,
                owner_id=block_id,
                owner_kind="block",
                id_prefix=f"block_{block_id}",
                item_ids=item_ids,
                versions=versions,
                readers=(members[0], members[-1]),
                out=out,
            )

        # Item-level conditions — these are ONLY the item's own conds (the
        # loader no longer prepends block conds into the item lists, so no
        # skip-slicing is required).
        for item_id in self.topology.items or []:
            item = self.items_by_id.get(item_id)
            if not item:
                continue
            self._emit_condition_list(
                owner=item,
                owner_id=item_id,
                owner_kind="item",
                id_prefix=item_id,
                item_ids=item_ids,
                versions=versions,
                readers=(item_id,),
                out=out,
            )

        return out

    def _roster_passes(self, topology_items: set) -> list[list[str]]:
        """Each Roster's items, in the order one iteration asks them; a Roster
        that runs once at most has no iteration before another."""

        def runs(block: dict) -> int:
            labels = block.get("labels") or {}
            try:
                mask = ast.literal_eval(str(block.get("iterateOver", "")).strip())
            except (ValueError, SyntaxError):
                return len(labels)
            return sum(1 for bit in labels if int(bit) & mask) if isinstance(mask, int) else len(labels)

        return [
            self._members(block["id"], topology_items)
            for block in self.state.get_blocks()
            if block.get("kind") == "Roster" and block.get("id") and runs(block) > 1
        ]

    def _always_sets(self, item_id: str, name: str) -> bool:
        """Whether every iteration that passes Roster item ``item_id`` sets
        ``name`` there: it has no gate, no other item of the Roster answers it by
        code (it is then not asked, and its codeBlock does not run), and its
        codeBlock cannot stop first."""
        item = self.items_by_id[item_id]
        block = self.state.get_block(item.get("blockId")) or {}
        if item.get("precondition") or block.get("precondition") or not item.get("codeBlock"):
            return False
        stores = self.topology.asking.census.stores
        if any(
            item_id in stores.get(other["id"], ())
            for other in self.items_by_block.get(item.get("blockId"), [])
            if other["id"] != item_id
        ):
            return False
        try:
            tree = ast.parse(item["codeBlock"])
        except SyntaxError:
            return False
        return certainly_binds(tree, name, None, ())

    def _members(self, block_id: str, topology_items: set) -> list[str]:
        """The block's items in file order, those the topology holds."""
        return [item["id"] for item in self.items_by_block.get(block_id, []) if item.get("id") in topology_items]

    @staticmethod
    def _emit_condition_list(
        owner: dict,
        owner_id: str,
        owner_kind: str,
        id_prefix: str,
        item_ids: set,
        versions: _VariableVersions,
        readers: Sequence[str],
        out: list[dict],
    ) -> None:
        """Append one chiclet entry per pre/postcondition declared on ``owner``.

        Shared by the block-level and item-level passes of ``_emit_conditions``
        — the two differ only in ``owner_kind`` and the chiclet ``id`` prefix
        (``block_<id>`` vs the bare item id). Chiclet id is
        ``f"{id_prefix}_{kind}_{idx}"`` (pre/post + source index), matching the
        pre-extraction format exactly.
        """
        for field, kind in (("precondition", "pre"), ("postcondition", "post")):
            for idx, cond in enumerate(owner.get(field, []) or []):
                predicate = cond.get("predicate", "") or ""
                out.append(
                    {
                        "id": f"{id_prefix}_{kind}_{idx}",
                        "owner_id": owner_id,
                        "owner_kind": owner_kind,
                        "kind": kind,
                        "predicate": predicate,
                        "predicate_label": predicate,
                        "source_index": idx,
                        "references": _extract_predicate_references(
                            predicate,
                            item_ids,
                            lambda name: [v for reader in readers for v in versions.read(name, reader)],
                        ),
                    }
                )

    def _emit_variables(self) -> list[dict]:
        """Emit one entry per (variable_name, version) from SSA history.

        Each entry carries `anchor_item_id` (the item whose codeBlock defined
        this version, or the literal `'__init__'` for codeInit-defined versions).
        The React layer renders `__init__` versions adjacent to the first block.

        Silent-drop guard: if `version_history` refers to a context_id that is
        not a known item and is not `'__init__'`, emit a WARNING (not an
        exception) and skip the entry — follows the `_record_coverage_gap`
        discipline used elsewhere in this module family.
        """
        out: list[dict] = []
        history = self.static_builder.version_history or {}
        item_ids = set(self.items_by_id.keys())
        for var_name in sorted(history.keys()):
            for version, context_id in history[var_name]:
                if context_id != "__init__" and context_id not in item_ids:
                    self.logger.warning(
                        "variable %s version %d anchored to unknown context %r — skipping",
                        var_name,
                        version,
                        context_id,
                    )
                    continue
                out.append(
                    {
                        "id": f"var_{var_name}_v{version}",
                        "name": var_name,
                        "version": version,
                        "anchor_item_id": context_id,
                    }
                )
        return out

    def _emit_condition_ref_edges(self, conditions: list[dict]) -> list[dict]:
        """Emit one edge per condition→reference pair.

        Source is the condition chiclet id; target is the item id (for
        `item_outcome` refs) or the version-node id (for `variable_read` refs).
        Edges with no resolved target are skipped silently — only references
        that landed in `conditions[i].references` are emitted here.

        Carries ``source_kind`` (``'pre'``/``'post'``) and ``ref_kind``
        (``'item_outcome'``/``'variable_read'``) so the diagram front-end
        can pick the right ``sourceHandle`` / ``targetHandle`` for each
        edge — PRE chiclets emit from their right side, POST chiclets from
        the side facing the target. Without these the React Flow default
        picks the first declared handle which makes arrows land on the
        item's top edge instead of its side.
        """
        out: list[dict] = []
        for cond in conditions:
            for ref in cond.get("references", []) or []:
                target = ref.get("target_id")
                if not target:
                    continue
                out.append(
                    {
                        "source": cond["id"],
                        "target": target,
                        "kind": "condition_ref",
                        "source_kind": cond.get("kind"),
                        "ref_kind": ref.get("kind"),
                    }
                )
        return out

    def _emit_bitmask_source_edges(
        self,
        topology_items: set,
        item_ids: set,
        versions: _VariableVersions,
    ) -> list[dict]:
        """Emit one ``bitmask_source`` edge per Roster block → iterateOver reference (R11).

        The Roster ``iterateOver`` expression resolves to the integer bitmask
        driving the block's repeated iterations. This edge makes the data
        provenance visible: the block node points at the item whose
        ``.outcome`` (a Checkbox feeding the mask) or the variable (a
        codeBlock-computed mask) supplies that bitmask.

        Source is the block id; target resolution reuses the same predicate
        AST walker the condition chiclets use (`_extract_predicate_references`)
        so ``q_meals.outcome`` → the item id and bare ``family_mask`` → the
        ``var_family_mask_v<N>`` current at the Roster's first item, where the
        expression is evaluated. A reference that resolves to
        neither (Python builtin, not-yet-emitted variable) yields no edge —
        same silent-skip discipline as ``_emit_condition_ref_edges``. Blocks
        with no topology items, non-Roster blocks, and empty/blank
        ``iterateOver`` contribute nothing.
        """
        out: list[dict] = []
        for block in self.state.get_blocks():
            if block.get("kind") != "Roster":
                continue
            block_id = block.get("id", "")
            if not block_id:
                continue
            members = self._members(block_id, topology_items)
            if not members:
                continue
            iterate_over = block.get("iterateOver", "") or ""
            # Evaluated once, as the Roster starts: no iteration has set anything yet.
            for ref in _extract_predicate_references(
                iterate_over, item_ids, lambda name, start=members[0]: [versions.current(name, start)]
            ):
                target = ref.get("target_id")
                if not target:
                    continue
                out.append(
                    {
                        "source": block_id,
                        "target": target,
                        "kind": "bitmask_source",
                        "ref_kind": ref.get("kind"),
                    }
                )
        return out

    def _emit_code_ref_edges(self, versions: _VariableVersions) -> list[dict]:
        """Emit one ``code_ref`` edge per read of a codeBlock.

        What a block reads is the census's (``Census.code_reads``): not its own
        item's answer, nor an answer or a variable it sets itself, whose earlier
        value the version chain shows. A read of a variable names what it holds
        as the block starts (``_VariableVersions.read``).
        """
        code_reads = self.topology.asking.census.code_reads
        place = {item_id: i for i, item_id in enumerate(self.topology.items or [])}
        out: list[dict] = []
        for item_id in self.topology.items or []:
            reads = code_reads.get(item_id, frozenset())
            answers = sorted((read for read in reads if not read.startswith(VARIABLE)), key=place.__getitem__)
            variables = sorted(read.removeprefix(VARIABLE) for read in reads if read.startswith(VARIABLE))
            targets = [("item_outcome", answer) for answer in answers]
            targets += [("variable_read", version) for name in variables for version in versions.read(name, item_id)]
            out.extend(
                {"source": item_id, "target": target, "kind": "code_ref", "ref_kind": ref_kind}
                for ref_kind, target in targets
            )
        return out

    def _emit_topology_edges(self, chain: list[str]) -> list[dict]:
        """Pairwise topology edges along the stable Kahn ordering."""
        if not chain or len(chain) < 2:
            return []
        return [
            {"source": chain[i], "target": chain[i + 1], "kind": "topology"}
            for i in range(len(chain) - 1)
        ]

    def _emit_version_chain_edges(self) -> list[dict]:
        """Emit v_n → v_{n+1} edges for every (name, version) pair."""
        out: list[dict] = []
        history = self.static_builder.version_history or {}
        for var_name, versions in history.items():
            sorted_versions = sorted(v for v, _ in versions)
            for i in range(len(sorted_versions) - 1):
                out.append(
                    {
                        "source": f"var_{var_name}_v{sorted_versions[i]}",
                        "target": f"var_{var_name}_v{sorted_versions[i + 1]}",
                        "kind": "version_chain",
                    }
                )
        return out

    def _emit_cycle_edges(self, chain: list[str]) -> tuple[list[dict], set]:
        """Emit cycle edges + collect member set.

        Overlapping cycles merge (union-find) into a single group. Members are
        sorted by their position in the stable Kahn chain; forward edges
        connect consecutive members; one backward arc closes the group.

        Every edge carries ``cycle_group``, the ring it belongs to (#760), so
        the front end can lay independent rings in separate corridor lanes
        instead of drawing them on top of each other. Rings are numbered by
        the questionnaire-file position of their earliest member — not in the
        order the merge produces them (it iterates the topology's cycle list)
        and not by the Kahn chain (an unrelated dependency reorders it) —
        because either would move a ring to another lane on a recompute that
        did not change the ring.
        """
        cycle_members: set = set()
        cycle_edges: list[dict] = []
        if not self.topology.has_cycles:
            return cycle_edges, cycle_members

        chain_index = {item_id: i for i, item_id in enumerate(chain)}
        chain_pairs = {(chain[i], chain[i + 1]) for i in range(len(chain) - 1)}

        cycle_sets = [set(c[:-1]) for c in (self.topology.cycles or [])]
        groups = []
        for group in self._merge_overlapping_sets(cycle_sets):
            cycle_members.update(group)
            if len(group) >= 2:
                groups.append(sorted(group, key=lambda x: (chain_index.get(x, 0), x)))
        # Numbered by FILE position, not by the Kahn chain: the chain moves when
        # an unrelated dependency is added, and the number picks a lane.
        file_index = {item_id: i for i, item_id in enumerate(self.items_by_id)}
        groups.sort(key=lambda members: min((file_index.get(m, len(file_index)), m) for m in members))
        for ring, sorted_members in enumerate(groups):
            for j in range(len(sorted_members) - 1):
                pair = (sorted_members[j], sorted_members[j + 1])
                if pair not in chain_pairs:
                    cycle_edges.append(
                        {
                            "source": sorted_members[j],
                            "target": sorted_members[j + 1],
                            "kind": "cycle",
                            "cycle_group": ring,
                        }
                    )
            cycle_edges.append(
                {
                    "source": sorted_members[-1],
                    "target": sorted_members[0],
                    "kind": "cycle",
                    "cycle_group": ring,
                }
            )
        return cycle_edges, cycle_members

    # ------------------------------------------------------------------
    # Validation coloring — inline classifications onto item/block entries.
    # ------------------------------------------------------------------

    def apply_validation_coloring(
        self,
        base_graph: dict,
        classifications: dict[str, Any] | None = None,
    ) -> dict:
        """Inline per-item classification into the IR.

        Three fields are written onto each item entry:

        * ``classification`` – the single semantic label used by the legacy
          renderer and the icon resolver (``always`` / ``conditional`` /
          ``never`` / ``code_answered`` / ``tautological`` / ``infeasible`` / ``visited`` /
          ``pending`` / ``cycle``).
        * ``precondition_status`` – the raw Z3 reachability axis
          (``ALWAYS`` / ``CONDITIONAL`` / ``NEVER``) or ``None`` when no
          classification is available. Used by the diagram front-end to
          colour the item border independently of postcondition.
        * ``postcondition_invariant`` – the raw Z3 postcondition axis
          (``TAUTOLOGICAL`` / ``CONSTRAINING`` / ``INFEASIBLE`` / ``NONE``)
          or ``None``. Used to colour the item fill.

        Items inside a detected cycle keep their raw axes but the semantic
        ``classification`` is forced to ``cycle`` — Z3 classification is
        unreliable for cycle-involved items, and the cycle is the primary
        issue to fix.
        """
        cycle_nodes = set(base_graph.get("metadata", {}).get("cycle_nodes", []) or [])
        for item in base_graph.get("items", []):
            item_id = item["id"]
            pre_status, post_invariant = self._raw_axes(item_id, classifications)
            item["precondition_status"] = pre_status
            item["postcondition_invariant"] = post_invariant
            if item_id in cycle_nodes:
                item["classification"] = "cycle"
            else:
                item["classification"] = self._classify(item_id, classifications)
        return base_graph

    @staticmethod
    def _raw_axes(
        item_id: str,
        classifications: dict[str, Any] | None,
    ) -> tuple[str | None, str | None]:
        """Return the raw (precondition.status, postcondition.invariant) for ``item_id``.

        Either component may be ``None`` when classifications are unavailable
        or the item has no postcondition. The diagram front-end uses these
        directly to drive the two orthogonal colour axes (border = pre,
        fill = post) without re-deriving them from the collapsed semantic
        label.
        """
        if not classifications:
            return None, None
        entry = classifications.get(item_id)
        if not entry:
            return None, None
        pre = (entry.get("precondition") or {}).get("status")
        post = (entry.get("postcondition") or {}).get("invariant")
        return pre, post

    def _classify(
        self,
        item_id: str,
        classifications: dict[str, Any] | None,
    ) -> str:
        """Map a single item's Z3 classification to a semantic class name."""
        if not classifications:
            return "pending"
        classification = classifications.get(item_id)
        if not classification:
            return "pending"

        precond = classification.get("precondition", {}) or {}
        postcond = classification.get("postcondition", {}) or {}
        pre_status = precond.get("status", "UNKNOWN")
        post_invariant = postcond.get("invariant", "UNKNOWN")
        is_vacuous = postcond.get("vacuous", False)

        if pre_status == "ALWAYS":
            if post_invariant == "CONSTRAINING" and not is_vacuous:
                return "always"
            if post_invariant in ("TAUTOLOGICAL", "INFEASIBLE"):
                return post_invariant.lower()
            if post_invariant == "NONE":
                return "always"
            return "visited"
        if pre_status == "CONDITIONAL":
            if post_invariant in ("TAUTOLOGICAL", "INFEASIBLE"):
                return post_invariant.lower()
            return "conditional"
        if pre_status == "NEVER":
            # Code answers it before the walk reaches it (#2259): a warning,
            # not a dead item, so it is not drawn as one.
            return "code_answered" if precond.get("code_answered") else "never"
        return "pending"

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _merge_overlapping_sets(sets: list[set]) -> list[set]:
        """Union-find merge: sets sharing any element fuse into one group."""
        merged: list[set] = []
        for s in sets:
            overlapping = [i for i, m in enumerate(merged) if m & s]
            if not overlapping:
                merged.append(s.copy())
            else:
                target = merged[overlapping[0]]
                target.update(s)
                for i in reversed(overlapping[1:]):
                    target.update(merged.pop(i))
        return merged

    # ------------------------------------------------------------------
    # Validation report — text output, unchanged contract for callers.
    # ------------------------------------------------------------------

    def generate_validation_report(self) -> str:
        """Generate a concise text report of the validation."""
        lines = []
        lines.append("=" * 60)
        lines.append("QML VALIDATION REPORT")
        lines.append("=" * 60)

        lines.append("\n📊 Summary:")
        lines.append(f"  Items: {len(self.items_by_id)}")

        precond_count = sum(
            len(item.get("precondition", []) or []) for item in self.items_by_id.values()
        )
        postcond_count = sum(
            len(item.get("postcondition", []) or []) for item in self.items_by_id.values()
        )
        if precond_count > 0:
            lines.append(f"  Preconditions: {precond_count}")
        if postcond_count > 0:
            lines.append(f"  Postconditions: {postcond_count}")

        used_vars = {
            name: count
            for name, count in (self.static_builder.version_map or {}).items()
            if count > 0
        }
        if used_vars:
            lines.append(f"  Variables: {len(used_vars)}")

        if self.topology:
            if self.topology.has_cycles:
                lines.append(f"  ⚠️  Cycles: {len(self.topology.cycles)}")
            else:
                lines.append("  ✅ No cycles")

            lines.append("\n🔄 Flow:")
            if self.topology.topological_order:
                preview = " → ".join(self.topology.topological_order[:3])
                lines.append(f"  Order: {preview}...")

            components = self.topology.get_components()
            if len(components) > 1:
                lines.append(f"  Components: {len(components)}")

        interesting_items = []
        for item_id in self.topology.items or []:
            item = self.items_by_id.get(item_id)
            if not item:
                continue
            has_preconds = bool(item.get("precondition"))
            has_postconds = bool(item.get("postcondition"))
            has_code = "codeBlock" in item
            if has_preconds or has_postconds or has_code:
                interesting_items.append((item_id, item, has_preconds, has_postconds, has_code))

        if interesting_items:
            lines.append("\n📦 Key Items:")
            for item_id, item, has_preconds, has_postconds, has_code in interesting_items:
                title = item.get("title", "No title")
                props = []
                if has_preconds:
                    props.append(f"{len(item.get('precondition', []))} preconds")
                if has_postconds:
                    props.append(f"{len(item.get('postcondition', []))} postconds")
                if has_code:
                    props.append("code")
                prop_str = f" ({', '.join(props)})" if props else ""
                lines.append(f"  {item_id}: {title}{prop_str}")

        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Module-level helpers: predicate reference extraction.
#
# Kept at module scope (not on QMLDiagramIR) so the parser is pure and easy to
# test in isolation. The condition emitter passes `item_ids` and the variable
# versions so the parser doesn't need to know about QMLDiagramIR's internal
# state shape.
# ---------------------------------------------------------------------------


class _VariableVersions:
    """Which emitted version of a variable an item reads.

    Versions are numbered in file order, the order the interview asks in, so
    the version current at an item is the last one an earlier item's codeBlock,
    or codeInit, set: an item's conditions and the start of its own codeBlock
    come before what that codeBlock sets. A Roster asks its items again in each
    iteration, so an item in one also reads what the iteration before left,
    unless an item before it in the Roster always sets the variable anew
    (``always_sets``).
    """

    def __init__(
        self,
        variables: list[dict],
        file_order: Sequence[str],
        rosters: Sequence[Sequence[str]],
        always_sets: Callable[[str, str], bool],
    ) -> None:
        self._always_sets = always_sets
        #: Per Roster item, the items one iteration asks before it.
        self._before = {item: members[:i] for members in rosters for i, item in enumerate(members)}
        self._place = {item_id: i for i, item_id in enumerate(file_order)}
        #: Per Roster item, the place of the last item of its Roster.
        self._pass_end = {item: self._place[members[-1]] for members in rosters for item in members}
        #: Per name, where each version is set and its node id, by version.
        self._places: dict[str, list[int]] = {}
        self._ids: dict[str, list[str]] = {}
        for variable in sorted(variables, key=lambda v: v["version"]):
            # codeInit is no item: it runs before the first one.
            self._places.setdefault(variable["name"], []).append(self._place.get(variable["anchor_item_id"], -1))
            self._ids.setdefault(variable["name"], []).append(variable["id"])

    def current(self, name: str, reader: str) -> str | None:
        """The node id of the version of ``name`` current at item ``reader``.

        A variable set only later (a ``file_order_conflict`` or a
        ``code_reads_later`` finding) reads as its first version: the arrow then
        shows the author what the reader waits for. None for a name that is no
        emitted variable."""
        ids = self._ids.get(name)
        if ids is None:
            return None
        earlier = bisect_left(self._places[name], self._place[reader])
        return ids[max(earlier - 1, 0)]

    def read(self, name: str, reader: str) -> list[str]:
        """The node ids of the versions of ``name`` item ``reader`` can read: the
        one current there and, in a Roster, the last one its items set from
        ``reader`` on, which the next iteration reads."""
        current = self.current(name, reader)
        if current is None:
            return []
        versions = [current]
        if reader in self._pass_end and not any(self._always_sets(item, name) for item in self._before[reader]):
            places = self._places[name]
            last = bisect_right(places, self._pass_end[reader]) - 1
            if last >= 0 and places[last] >= self._place[reader] and self._ids[name][last] != current:
                versions.append(self._ids[name][last])
        return versions


def _extract_predicate_references(
    predicate: str,
    item_ids: set,
    versions_read: Callable[[str], Sequence[str | None]],
) -> list[dict]:
    """Walk the predicate AST and collect references to items and variables.

    Returns a deduped list of `{kind, target_id}` dicts:
      - kind='item_outcome', target_id=<item_id>     for `item_id.outcome`, and
        `item_id.outcomes` (a Roster item's answers by iteration)
      - kind='variable_read', target_id=<var_x_vN>   for bare `Name(x)` where
        `x` is an emitted variable: each version `versions_read` gives for it
        (none for any other name)

    Names that match neither an item id nor a known variable are ignored —
    they're typically Python builtins (`max`, `len`, `True`) or references to
    names not yet realised in the IR (e.g. a not-yet-emitted variable in a
    cycle-broken graph). Unparseable predicates also return an empty list
    rather than raising — the diagram should still render around them.
    """
    if not predicate or not predicate.strip():
        return []
    try:
        tree = ast.parse(predicate, mode="eval")
    except SyntaxError:
        return []

    seen: set = set()
    refs: list[dict] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in ("outcome", "outcomes"):
            if isinstance(node.value, ast.Name) and node.value.id in item_ids:
                key = ("item_outcome", node.value.id)
                if key not in seen:
                    seen.add(key)
                    refs.append({"kind": "item_outcome", "target_id": node.value.id})
        elif isinstance(node, ast.Name):
            for target_id in versions_read(node.id):
                key = ("variable_read", target_id)
                if target_id is not None and key not in seen:
                    seen.add(key)
                    refs.append({"kind": "variable_read", "target_id": target_id})
    return refs

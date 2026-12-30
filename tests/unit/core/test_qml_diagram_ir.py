"""
Unit tests for the positions-free structural IR emitted by QMLDiagramIR.

Tests the IR shape and key invariants introduced by the 2026-05-13
diagram-viewer rewrite:

- Typed top-level arrays (blocks, items, conditions, variables, edges)
  replace the legacy flat {nodes, edges} with `type` discriminator.
- Per-(variable, version) nodes anchor to the defining item via SSA
  `version_history`, replacing the collapsed `var_<name>` single node.
- Version-chain edges (v_n -> v_{n+1}) emit for every consecutive pair.
- Block-kind coloring axis (Group/Roster) is declarative — the IR reports
  `kind`, the client decides visual encoding.
- No positions: x/y/width/height/bend_points/arrow_end/arrow_start and
  the top-level `layout` key never appear on any IR entry.
- apply_validation_coloring inlines `classification` onto item entries
  (no separate `classes` map).
- A condition points at every answer it reads, `.outcomes` included, and at the
  version of a variable current where it is read: never one set later, unless
  no earlier one exists; a block's at its first and its last member (#3193).
- What a codeBlock reads from other items is a `code_ref` edge of its own.
- Cycle edges carry `cycle_group`: independent rings get distinct indices in
  file order of their earliest member, stable when the topology lists its
  cycles in another order or an unrelated dependency reorders the chain (#760).

Most tests construct minimal QMLState instances directly — they exercise
the emission logic without needing full-size reference questionnaires, which
do not live in this repo. `TestRosterEmission` is the exception: Roster and
capped-Group emission is asserted against a multi-block fixture file, because
those fields only mean something where several block kinds coexist.
"""

from pathlib import Path

import pytest
from askalot_qml.core.qml_diagram_ir import QMLDiagramIR
from askalot_qml.core.qml_engine import QMLEngine
from askalot_qml.models.qml_state import QMLState


def _make_state(items_data, code_init="", blocks_data=None):
    """Build a QMLState for a single-block questionnaire (unless blocks_data provided)."""
    default_blocks = [{"id": "b1", "title": "Block 1", "kind": "Group"}]
    return QMLState(
        {
            "title": "Test",
            "codeInit": code_init,
            "blocks": blocks_data or default_blocks,
            "items": [
                {
                    "id": i["id"],
                    "blockId": i.get("blockId", "b1"),
                    "kind": i.get("kind", "Question"),
                    "title": i.get("title", f"Item {i['id']}"),
                    **{k: v for k, v in i.items() if k not in ("id", "blockId", "kind", "title")},
                }
                for i in items_data
            ],
        }
    )


def _build_ir(state):
    engine = QMLEngine(state)
    return QMLDiagramIR(engine.topology, engine.static_builder, state).generate_base_graph()


class TestIRShape:
    def test_top_level_arrays_present(self):
        ir = _build_ir(_make_state([{"id": "q1"}]))
        for key in ("blocks", "items", "conditions", "variables", "edges", "metadata"):
            assert key in ir, f"missing IR top-level key {key!r}"
        # Legacy shape must not leak through
        assert "nodes" not in ir
        assert "classes" not in ir
        assert "layout" not in ir

    def test_no_positions_anywhere(self):
        """IR is positions-free — no layout coords on any entry."""
        state = _make_state(
            [
                {"id": "q1", "input": {"control": "Editbox", "min": 1, "max": 5}},
                {"id": "q2", "precondition": [{"predicate": "q1.outcome > 0"}]},
            ]
        )
        ir = _build_ir(state)
        forbidden = {"x", "y", "width", "height", "bend_points", "arrow_end", "arrow_start"}
        for bucket in ("blocks", "items", "conditions", "variables", "edges"):
            for entry in ir[bucket]:
                assert not (forbidden & set(entry.keys())), f"position leak in {bucket}: {entry}"

    def test_item_entries_carry_block_id_and_kind(self):
        ir = _build_ir(
            _make_state(
                [
                    {"id": "q1", "kind": "Question"},
                    {"id": "note1", "kind": "Comment"},
                ]
            )
        )
        by_id = {i["id"]: i for i in ir["items"]}
        assert by_id["q1"]["block_id"] == "b1"
        assert by_id["q1"]["kind"] == "Question"
        assert by_id["note1"]["kind"] == "Comment"


class TestSSAVersions:
    def test_one_node_per_version(self):
        """A variable assigned in three item codeBlocks emits three version nodes."""
        state = _make_state(
            [
                {"id": "q1", "codeBlock": "score = 0"},
                {"id": "q2", "codeBlock": "score = score + 1"},
                {"id": "q3", "codeBlock": "score = score + 2"},
            ]
        )
        ir = _build_ir(state)
        score_versions = [v for v in ir["variables"] if v["name"] == "score"]
        assert len(score_versions) == 3, ir["variables"]
        versions = sorted(v["version"] for v in score_versions)
        # Each assignment produces a new version; exact values depend on
        # StaticBuilder's _get_next_version, but all three must be distinct.
        assert len(set(versions)) == 3
        anchors = {v["version"]: v["anchor_item_id"] for v in score_versions}
        # Each version anchored to a known item (not __init__, no codeInit here)
        assert set(anchors.values()) <= {"q1", "q2", "q3"}

    def test_version_chain_edges_emitted(self):
        state = _make_state(
            [
                {"id": "q1", "codeBlock": "score = 0"},
                {"id": "q2", "codeBlock": "score = score + 1"},
            ]
        )
        ir = _build_ir(state)
        chain_edges = [e for e in ir["edges"] if e["kind"] == "version_chain"]
        # Two versions -> one chain edge between them
        assert len(chain_edges) == 1
        assert chain_edges[0]["source"].startswith("var_score_v")
        assert chain_edges[0]["target"].startswith("var_score_v")
        assert chain_edges[0]["source"] != chain_edges[0]["target"]

    def test_codeinit_variable_anchors_to_init(self):
        state = _make_state(
            [{"id": "q1"}],
            code_init="flag = 1",
        )
        ir = _build_ir(state)
        flags = [v for v in ir["variables"] if v["name"] == "flag"]
        assert len(flags) == 1
        assert flags[0]["anchor_item_id"] == "__init__"

    def test_zero_variables_no_error(self):
        ir = _build_ir(_make_state([{"id": "q1"}]))
        assert ir["variables"] == []
        # No version-chain edges when there are no versions.
        assert all(e["kind"] != "version_chain" for e in ir["edges"])


class TestBlockKind:
    def test_group_and_roster_kinds_reported_declaratively(self):
        state = QMLState(
            {
                "title": "Mixed",
                "codeInit": "",
                "blocks": [
                    {"id": "b_group", "title": "Group", "kind": "Group"},
                    {
                        "id": "b_roster",
                        "title": "Roster",
                        "kind": "Roster",
                        "iterateOver": "q_count.outcome",
                        "labels": {1: "A", 2: "B", 4: "C"},
                    },
                ],
                "items": [
                    {
                        "id": "q_count",
                        "blockId": "b_group",
                        "kind": "Question",
                        "title": "Count",
                        "input": {"control": "Editbox", "min": 0, "max": 7},
                    },
                    {
                        "id": "q_name",
                        "blockId": "b_roster",
                        "kind": "Question",
                        "title": "Name",
                        "input": {"control": "Textarea"},
                    },
                ],
            }
        )
        ir = _build_ir(state)
        by_id = {b["id"]: b for b in ir["blocks"]}
        assert by_id["b_group"]["kind"] == "Group"
        # An uncapped Group carries no `count` field.
        assert "count" not in by_id["b_group"]
        assert by_id["b_roster"]["kind"] == "Roster"
        assert by_id["b_roster"]["label_count"] == 3
        assert by_id["b_roster"]["iterate_over"] == "q_count.outcome"

    def test_capped_group_reports_count(self):
        """A `count`-capped Group surfaces the draw cap; an uncapped one omits it."""
        state = QMLState(
            {
                "title": "Capped",
                "codeInit": "",
                "blocks": [
                    {"id": "b_cap", "title": "Capped", "kind": "Group", "count": 2},
                ],
                "items": [
                    {
                        "id": "q_a",
                        "blockId": "b_cap",
                        "kind": "Question",
                        "title": "A",
                        "input": {"control": "Editbox", "min": 0, "max": 9},
                    },
                    {
                        "id": "q_b",
                        "blockId": "b_cap",
                        "kind": "Question",
                        "title": "B",
                        "input": {"control": "Editbox", "min": 0, "max": 9},
                    },
                ],
            }
        )
        ir = _build_ir(state)
        cap = next(b for b in ir["blocks"] if b["id"] == "b_cap")
        assert cap["kind"] == "Group"
        assert cap["count"] == 2
        # No Sample/randomization residue from the 2.0.0 collapse.
        assert "is_random" not in cap
        assert "sample_count" not in cap


class TestConditionChiclets:
    def test_item_precondition_becomes_chiclet(self):
        state = _make_state(
            [
                {"id": "q1", "input": {"control": "Editbox", "min": 0, "max": 10}},
                {"id": "q2", "precondition": [{"predicate": "q1.outcome > 5"}]},
            ]
        )
        ir = _build_ir(state)
        q2_preconds = [c for c in ir["conditions"] if c["owner_id"] == "q2" and c["kind"] == "pre"]
        assert len(q2_preconds) == 1
        assert q2_preconds[0]["owner_kind"] == "item"
        assert q2_preconds[0]["predicate"] == "q1.outcome > 5"

    def test_item_outcome_reference_emitted_in_references_and_edges(self):
        """`q1.outcome > 5` on q2 → q2_pre_0 carries a ref to q1, and the IR
        emits a `condition_ref` edge from the chiclet to q1."""
        state = _make_state(
            [
                {"id": "q1", "input": {"control": "Editbox", "min": 0, "max": 10}},
                {"id": "q2", "precondition": [{"predicate": "q1.outcome > 5"}]},
            ]
        )
        ir = _build_ir(state)
        q2_pre = next(c for c in ir["conditions"] if c["owner_id"] == "q2" and c["kind"] == "pre")
        assert q2_pre["references"] == [{"kind": "item_outcome", "target_id": "q1"}]
        cond_ref_edges = [e for e in ir["edges"] if e["kind"] == "condition_ref"]
        # R26: edges now carry source_kind + ref_kind for handle routing.
        matching = [
            e for e in cond_ref_edges if e["source"] == q2_pre["id"] and e["target"] == "q1"
        ]
        assert len(matching) == 1
        assert matching[0]["source_kind"] == "pre"
        assert matching[0]["ref_kind"] == "item_outcome"

    def test_variable_read_reference_targets_the_version_an_earlier_item_set(self):
        """A bare `is_adult` reference resolves to the version q1's codeBlock
        set, which replaces the one codeInit gave it."""
        state = _make_state(
            [
                {
                    "id": "q1",
                    "input": {"control": "Editbox", "min": 0, "max": 99},
                    "codeBlock": "is_adult = 1 if q1.outcome >= 18 else 0",
                },
                {"id": "q2", "precondition": [{"predicate": "is_adult == 1"}]},
            ],
            code_init="is_adult = 0",
        )
        ir = _build_ir(state)
        # Variables: is_adult has two versions (v0 from codeInit, v1 from q1's codeBlock).
        var_ids = sorted(v["id"] for v in ir["variables"] if v["name"] == "is_adult")
        assert var_ids == ["var_is_adult_v0", "var_is_adult_v1"]
        q2_pre = next(c for c in ir["conditions"] if c["owner_id"] == "q2" and c["kind"] == "pre")
        # Reference points at v1, which q2 reads, not v0.
        assert {"kind": "variable_read", "target_id": "var_is_adult_v1"} in q2_pre["references"]
        cond_ref_edges = [e for e in ir["edges"] if e["kind"] == "condition_ref"]
        assert any(
            e["source"] == q2_pre["id"] and e["target"] == "var_is_adult_v1" for e in cond_ref_edges
        )

    def test_unparseable_predicate_yields_empty_references(self):
        """Garbage predicates must not crash the emitter — references just
        come back empty for that condition."""
        state = _make_state(
            [
                {"id": "q1", "input": {"control": "Editbox", "min": 0, "max": 10}},
                {"id": "q2", "precondition": [{"predicate": "not valid python @"}]},
            ]
        )
        ir = _build_ir(state)
        q2_pre = next(c for c in ir["conditions"] if c["owner_id"] == "q2" and c["kind"] == "pre")
        assert q2_pre["references"] == []

    def test_block_level_precondition_pinned_to_block_not_items(self):
        """Block-level preconditions emit ONCE per block. R25: items only
        carry their OWN preconditions (loader no longer merges)."""
        state = QMLState(
            {
                "title": "Block pre",
                "codeInit": "",
                "blocks": [
                    {
                        "id": "b1",
                        "title": "Gate",
                        "kind": "Group",
                        "precondition": [{"predicate": "True"}],
                    },
                ],
                "items": [
                    {
                        "id": "q1",
                        "blockId": "b1",
                        "kind": "Question",
                        "title": "q1",
                        "precondition": [{"predicate": "q1.outcome > 0"}],
                    },
                    {"id": "q2", "blockId": "b1", "kind": "Question", "title": "q2"},
                ],
            }
        )
        ir = _build_ir(state)
        block_preconds = [
            c for c in ir["conditions"] if c["owner_kind"] == "block" and c["kind"] == "pre"
        ]
        # One block-level pre, not two (one per item).
        assert len(block_preconds) == 1
        assert block_preconds[0]["owner_id"] == "b1"

        # Item-level chiclets reflect ONLY the items' own preconditions —
        # not a duplicated block prefix.
        q1_preconds = [
            c
            for c in ir["conditions"]
            if c["owner_kind"] == "item" and c["owner_id"] == "q1" and c["kind"] == "pre"
        ]
        q2_preconds = [
            c
            for c in ir["conditions"]
            if c["owner_kind"] == "item" and c["owner_id"] == "q2" and c["kind"] == "pre"
        ]
        assert len(q1_preconds) == 1
        assert q1_preconds[0]["predicate"] == "q1.outcome > 0"
        assert q2_preconds == []


def _question(item_id, **extra):
    return {"id": item_id, "input": {"control": "Editbox", "min": 0, "max": 10}, **extra}


def _reads(ir, source, kind):
    """What ``source`` points at with edges of ``kind``: (target, ref_kind)."""
    return [(e["target"], e["ref_kind"]) for e in ir["edges"] if e["kind"] == kind and e["source"] == source]


class TestWhatIsRead:
    """#3193: an arrow for every read, to the source that is read there."""

    ROSTER = [
        {"id": "b1", "title": "B", "kind": "Group"},
        {"id": "people", "title": "P", "kind": "Roster", "iterateOver": "3", "labels": {1: "A", 2: "B"}},
        {"id": "b2", "title": "C", "kind": "Group"},
    ]

    def test_a_condition_on_a_rosters_answers_points_at_the_item(self):
        state = _make_state(
            [
                _question("age", blockId="people"),
                _question("z", blockId="b2", precondition=[{"predicate": "age.outcomes.get(1, 0) > 5"}]),
            ],
            blocks_data=self.ROSTER,
        )
        assert _reads(_build_ir(state), "z_pre_0", "condition_ref") == [("age", "item_outcome")]

    def test_a_condition_points_at_the_version_set_before_it(self):
        """q3 sets ``score`` again after q2 has read it: no source of q2's gate.
        An item's own check runs before its own codeBlock."""
        state = _make_state(
            [
                _question("q1", codeBlock="score = q1.outcome"),
                _question("q2", precondition=[{"predicate": "score > 5"}]),
                _question("q3", codeBlock="score = 0", postcondition=[{"predicate": "score > 1"}]),
                _question("q4", precondition=[{"predicate": "score > 7"}]),
            ],
        )
        ir = _build_ir(state)
        anchor = {v["id"]: v["anchor_item_id"] for v in ir["variables"]}
        read_from = {
            condition: [anchor[target] for target, _ in _reads(ir, condition, "condition_ref")]
            for condition in ("q2_pre_0", "q3_post_0", "q4_pre_0")
        }
        assert read_from == {"q2_pre_0": ["q1"], "q3_post_0": ["q1"], "q4_pre_0": ["q3"]}

    def test_a_variable_set_only_later_points_at_its_first_version(self):
        """The arrow shows what the reader waits for (a ``file_order_conflict``)."""
        state = _make_state(
            [
                _question("q1", precondition=[{"predicate": "score > 5"}]),
                _question("q2", codeBlock="score = 1"),
                _question("q3", codeBlock="score = 2"),
            ]
        )
        ir = _build_ir(state)
        [(target, _)] = _reads(ir, "q1_pre_0", "condition_ref")
        assert next(v["anchor_item_id"] for v in ir["variables"] if v["id"] == target) == "q2"

    def test_a_block_condition_points_at_what_its_first_and_its_last_item_read(self):
        """Every member adds to the counter the block's gate reads: two arrows,
        not one per member. The mask of a Roster is read once, at its start."""
        blocks = [
            {"id": "b1", "title": "B", "kind": "Group"},
            {"id": "gated", "title": "G", "kind": "Group", "precondition": [{"predicate": "n < 3"}]},
            {"id": "people", "title": "P", "kind": "Roster", "iterateOver": "n", "labels": {1: "A", 2: "B"}},
        ]
        members = [_question(f"m{i}", blockId="gated", codeBlock="n = n + 1") for i in range(4)]
        inside = [_question(f"p{i}", blockId="people", codeBlock="n = n + 1") for i in range(2)]
        ir = _build_ir(_make_state([_question("q0"), *members, *inside], code_init="n = 0", blocks_data=blocks))
        anchor = {v["id"]: v["anchor_item_id"] for v in ir["variables"]}
        assert [anchor[t] for t, _ in _reads(ir, "block_gated_pre_0", "condition_ref")] == ["__init__", "m2"]
        assert [anchor[t] for t, _ in _reads(ir, "people", "bitmask_source")] == ["m3"]

    def test_a_roster_item_also_reads_what_the_iteration_before_left(self):
        """p0 is asked again after p1 set the counter; the item after the Roster
        reads only the last value."""
        gate = {"precondition": [{"predicate": "n < 5"}]}
        state = _make_state(
            [
                _question("q1", codeBlock="n = q1.outcome"),
                _question("p0", blockId="people", codeBlock="n = n + p0.outcome", **gate),
                _question("p1", blockId="people", codeBlock="n = n + p1.outcome", **gate),
                _question("p2", blockId="people", codeBlock="seen = n"),
                _question("z", blockId="b2", **gate),
            ],
            blocks_data=self.ROSTER,
        )
        ir = _build_ir(state)
        anchor = {v["id"]: v["anchor_item_id"] for v in ir["variables"]}
        read_from = {
            condition: [anchor[target] for target, _ in _reads(ir, condition, "condition_ref")]
            for condition in ("p0_pre_0", "p1_pre_0", "z_pre_0")
        }
        assert read_from == {"p0_pre_0": ["q1", "p1"], "p1_pre_0": ["p0", "p1"], "z_pre_0": ["p1"]}
        assert [anchor[t] for t, _ in _reads(ir, "p2", "code_ref")] == ["p1"]

    @pytest.mark.parametrize(
        "first, labels, sources",
        [
            ({"codeBlock": "n = 0"}, {1: "A", 2: "B"}, ["p0"]),
            ({"codeBlock": "n = 0", "precondition": [{"predicate": "q1.outcome > 3"}]}, {1: "A", 2: "B"}, ["p0", "p2"]),
            ({"codeBlock": "n = p0.outcome + 1"}, {1: "A", 2: "B"}, ["p0", "p2"]),
            ({}, {1: "A"}, ["q1"]),
        ],
        ids=["always reset first", "reset behind a gate", "a reset a blank stops", "one iteration"],
    )
    def test_a_value_no_iteration_can_see_is_not_read(self, first, labels, sources):
        """p2 sets ``n`` last; p1 of the next iteration reads that only where
        p0 did not surely set it anew."""
        blocks = [self.ROSTER[0], {**self.ROSTER[1], "labels": labels}]
        items = [
            _question("q1", codeBlock="n = 1"),
            _question("p0", blockId="people", **first),
            _question("p1", blockId="people", precondition=[{"predicate": "n < 5"}]),
            _question("p2", blockId="people", codeBlock="n = 9"),
        ]
        ir = _build_ir(_make_state(items, blocks_data=blocks))
        anchor = {v["id"]: v["anchor_item_id"] for v in ir["variables"]}
        assert [anchor[t] for t, _ in _reads(ir, "p1_pre_0", "condition_ref")] == sources

    @pytest.mark.parametrize("mask, sources", [("1", ["q1"]), ("0b11", ["q1", "p2"]), ("q1.outcome", ["q1", "p2"])])
    def test_a_fixed_mask_says_how_often_the_roster_runs(self, mask, sources):
        """A mask that ticks one of two labels leaves no iteration before another."""
        items = [
            _question("q1", codeBlock="n = 1"),
            _question("p1", blockId="people", precondition=[{"predicate": "n < 5"}]),
            _question("p2", blockId="people", codeBlock="n = 9"),
        ]
        blocks = [self.ROSTER[0], {**self.ROSTER[1], "iterateOver": mask}]
        ir = _build_ir(_make_state(items, blocks_data=blocks))
        anchor = {v["id"]: v["anchor_item_id"] for v in ir["variables"]}
        assert [anchor[t] for t, _ in _reads(ir, "p1_pre_0", "condition_ref")] == sources

    def test_a_reset_of_an_item_code_answers_is_no_sure_reset(self):
        """p0 answers p1 by code, so p1 is not asked and does not set ``n``
        anew: p2 can read what p3 left in the iteration before."""
        items = [
            _question("q1", codeBlock="n = 1"),
            _question("p0", blockId="people", codeBlock="p1.outcome = 2"),
            _question("p1", blockId="people", codeBlock="n = 0"),
            _question("p2", blockId="people", precondition=[{"predicate": "n < 5"}]),
            _question("p3", blockId="people", codeBlock="n = 9"),
        ]
        ir = _build_ir(_make_state(items, blocks_data=self.ROSTER))
        anchor = {v["id"]: v["anchor_item_id"] for v in ir["variables"]}
        assert [anchor[t] for t, _ in _reads(ir, "p2_pre_0", "condition_ref")] == ["p1", "p3"]

    def test_what_a_codeblock_reads_is_an_edge_from_its_item(self):
        """Its own answer, a variable it sets itself and a comprehension's own
        name are no reads of another item."""
        code = "total = q1.outcome + age.outcomes.get(1, 0) + base\nown = q3.outcome + total + sum([x for x in [1, 2]])"
        state = _make_state(
            [
                _question("q1", codeBlock="base = 1\nx = 2"),
                _question("age", blockId="people"),
                _question("q3", blockId="b2", codeBlock=code),
                _question("q4", blockId="b2", codeBlock="base = 5"),
            ],
            blocks_data=self.ROSTER,
        )
        ir = _build_ir(state)
        base = next(v["id"] for v in ir["variables"] if v["name"] == "base" and v["anchor_item_id"] == "q1")
        assert _reads(ir, "q3", "code_ref") == [
            ("q1", "item_outcome"), ("age", "item_outcome"), (base, "variable_read"),
        ]
        assert [e["source"] for e in ir["edges"] if e["kind"] == "code_ref"] == ["q3"] * 3


class TestValidationColoringInlined:
    def test_classification_added_to_items_not_as_separate_map(self):
        state = _make_state([{"id": "q1"}])
        engine = QMLEngine(state)
        diagram = QMLDiagramIR(engine.topology, engine.static_builder, state)
        base = diagram.generate_base_graph()
        classifications = {
            "q1": {
                "precondition": {"status": "ALWAYS"},
                "postcondition": {"invariant": "NONE", "vacuous": False},
            },
        }
        colored = diagram.apply_validation_coloring(base, classifications=classifications)
        assert "classes" not in colored
        q1 = next(i for i in colored["items"] if i["id"] == "q1")
        assert q1["classification"] == "always"

    def test_items_without_classifications_get_pending(self):
        state = _make_state([{"id": "q1"}])
        engine = QMLEngine(state)
        diagram = QMLDiagramIR(engine.topology, engine.static_builder, state)
        base = diagram.generate_base_graph()
        colored = diagram.apply_validation_coloring(base, classifications=None)
        q1 = next(i for i in colored["items"] if i["id"] == "q1")
        assert q1["classification"] == "pending"
        # No classifications → both raw axes are None so the front-end falls
        # back to the default border/fill instead of leaving stale colours.
        assert q1["precondition_status"] is None
        assert q1["postcondition_invariant"] is None

    def test_raw_precondition_and_postcondition_axes_inlined(self):
        """The two-axis colour scheme needs raw precondition.status and
        postcondition.invariant on each item — apply_validation_coloring should
        forward them verbatim so the diagram front-end can pick border (pre)
        and fill (post) independently."""
        state = _make_state([{"id": "q1"}, {"id": "q2"}])
        engine = QMLEngine(state)
        diagram = QMLDiagramIR(engine.topology, engine.static_builder, state)
        base = diagram.generate_base_graph()
        classifications = {
            "q1": {
                "precondition": {"status": "CONDITIONAL"},
                "postcondition": {"invariant": "INFEASIBLE", "vacuous": False},
            },
            "q2": {
                "precondition": {"status": "NEVER"},
                "postcondition": {"invariant": "TAUTOLOGICAL", "vacuous": False},
            },
        }
        colored = diagram.apply_validation_coloring(base, classifications=classifications)
        q1 = next(i for i in colored["items"] if i["id"] == "q1")
        q2 = next(i for i in colored["items"] if i["id"] == "q2")
        assert q1["precondition_status"] == "CONDITIONAL"
        assert q1["postcondition_invariant"] == "INFEASIBLE"
        assert q2["precondition_status"] == "NEVER"
        assert q2["postcondition_invariant"] == "TAUTOLOGICAL"


class TestTopologyAndCycles:
    def test_topology_edges_follow_kahn_order(self):
        state = _make_state(
            [
                {"id": "q1"},
                {"id": "q2", "precondition": [{"predicate": "q1.outcome > 0"}]},
                {"id": "q3", "precondition": [{"predicate": "q2.outcome > 0"}]},
            ]
        )
        ir = _build_ir(state)
        topology = [e for e in ir["edges"] if e["kind"] == "topology"]
        # Two edges along the 3-item chain: q1 -> q2 -> q3
        assert len(topology) == 2

    def test_cycle_metadata_populated_when_cycles_exist(self):
        state = _make_state(
            [
                {
                    "id": "q1",
                    "input": {"control": "Editbox", "min": 0, "max": 10},
                    "precondition": [{"predicate": "q2.outcome > 0"}],
                },
                {
                    "id": "q2",
                    "input": {"control": "Editbox", "min": 0, "max": 10},
                    "precondition": [{"predicate": "q1.outcome > 0"}],
                },
            ]
        )
        ir = _build_ir(state)
        assert ir["metadata"]["has_cycles"] is True
        assert ir["metadata"]["cycle_nodes"]  # non-empty


class TestCycleGroups:
    """#760: each ring's edges carry one stable index, numbered in file order."""

    @staticmethod
    def _two_rings():
        def item(item_id, reads):
            return {
                "id": item_id,
                "input": {"control": "Editbox", "min": 0, "max": 10},
                "precondition": [{"predicate": f"{reads}.outcome > 0"}],
            }

        # Ring one: q1 <-> q2. Ring two: q3 <-> q4. Disjoint, so they never merge.
        return _make_state([item("q1", "q2"), item("q2", "q1"), item("q3", "q4"), item("q4", "q3")])

    def test_independent_rings_get_distinct_indices_in_file_order(self):
        ir = _build_ir(self._two_rings())
        rings = {}
        for e in (e for e in ir["edges"] if e["kind"] == "cycle"):
            rings.setdefault(e["cycle_group"], set()).update({e["source"], e["target"]})
        assert rings == {0: {"q1", "q2"}, 1: {"q3", "q4"}}

    def test_an_unrelated_dependency_does_not_renumber_the_rings(self):
        """q3 ahead of q1 in the dependency chain still leaves q1's ring first: numbering is by file."""

        def item(item_id, predicate):
            return {
                "id": item_id,
                "input": {"control": "Editbox", "min": 0, "max": 10},
                "precondition": [{"predicate": predicate}],
            }

        # q1 also reads q3, so the chain may place the q3/q4 ring before q1's.
        state = _make_state(
            [
                item("q1", "q2.outcome > 0 and q3.outcome > 0"),
                item("q2", "q1.outcome > 0"),
                item("q3", "q4.outcome > 0"),
                item("q4", "q3.outcome > 0"),
            ]
        )
        rings = {}
        for e in (e for e in _build_ir(state)["edges"] if e["kind"] == "cycle"):
            rings.setdefault(e["cycle_group"], set()).update({e["source"], e["target"]})
        assert rings == {0: {"q1", "q2"}, 1: {"q3", "q4"}}

    def test_the_index_does_not_follow_the_order_cycles_are_listed_in(self):
        state = self._two_rings()
        engine = QMLEngine(state)
        forward = QMLDiagramIR(engine.topology, engine.static_builder, state).generate_base_graph()
        engine.topology.cycles = list(reversed(engine.topology.cycles))
        reversed_ir = QMLDiagramIR(engine.topology, engine.static_builder, state).generate_base_graph()

        def groups(ir):
            return sorted((e["source"], e["target"], e["cycle_group"]) for e in ir["edges"] if e["kind"] == "cycle")

        assert groups(forward) == groups(reversed_ir)


FIXTURES_DIR = Path(__file__).parents[2] / "fixtures"


def _ir_from_fixture(filename: str):
    """Load a fixture questionnaire through the production pipeline into base IR."""
    from askalot_qml.core.qml_loader import QMLLoader

    questionnaire = QMLLoader(qml_dir=FIXTURES_DIR).load_from_file(filename)
    return _build_ir(QMLState(questionnaire))


class TestRosterEmission:
    """Roster + capped-Group emission, pinned on a multi-block questionnaire.

    The other roster_*.qml fixtures each isolate one construct. This one runs
    two Rosters alongside Groups, block preconditions, and a capped Group, so
    the block-kind fields the QML Explorer's renderer reads are asserted where
    they have to coexist rather than standing alone.
    """

    FIXTURE = "roster_household_labour.qml"

    def test_roster_blocks_carry_kind_and_label_count(self):
        """Both Rosters emit kind + label_count — the ×N badge's inputs."""
        ir = _ir_from_fixture(self.FIXTURE)
        rosters = {b["id"]: b for b in ir["blocks"] if b.get("kind") == "Roster"}
        assert set(rosters) == {"member_demographics", "member_labour"}
        for block in rosters.values():
            assert block["label_count"] == 4
            assert block["iterate_over"] == "q_members_present.outcome"

    def test_bitmask_source_edge_resolves_to_the_checkbox_item(self):
        """Checkbox forward-tightening: iterateOver reaches the item directly.

        The Checkbox's power-of-2 label keys make its outcome the bitmask, so
        the provenance edge lands on the item itself. A decode codeBlock in
        between would make this a variable_read against an intermediate name.
        """
        ir = _ir_from_fixture(self.FIXTURE)
        edges = [e for e in ir["edges"] if e["kind"] == "bitmask_source"]
        assert {(e["source"], e["target"]) for e in edges} == {
            ("member_demographics", "q_members_present"),
            ("member_labour", "q_members_present"),
        }

    def test_capped_group_emits_count_and_uncapped_groups_do_not(self):
        """`count` appears only on the capped Group — the badge's gate."""
        ir = _ir_from_fixture(self.FIXTURE)
        by_id = {b["id"]: b for b in ir["blocks"]}
        assert by_id["rotating_module"]["count"] == 2
        for block_id in ("screening", "composition", "household_totals", "closing"):
            assert "count" not in by_id[block_id], block_id

    def test_roster_inner_items_carry_their_block_id(self):
        """Inner items resolve to their Roster, so the renderer can group them."""
        ir = _ir_from_fixture(self.FIXTURE)
        labour_items = {i["id"] for i in ir["items"] if i["block_id"] == "member_labour"}
        assert {"q_activity_status", "q_usual_hours", "q_search_duration"} <= labour_items

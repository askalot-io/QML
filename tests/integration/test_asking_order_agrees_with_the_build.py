"""
The text-only asking order covers every read the build's lowering performs.

Tests ``askalot_qml.core.asking_order``, the one description of what each
condition waits for, against what ``StaticBuilder``'s lowering read (its
``dependency_graph`` record):
- over the questionnaires of ``tests/fixtures/`` and ``tests/fixtures/b390/``
  that load, every edge the lowering records (an item's condition and
  ``iterateOver`` reads and answer stores, each variable's binders and what
  their values read) is an edge of the census too, the census's resolution
  and D91 rule run over the lowering's record give dependencies inside the
  census's, and the same accumulators; the walk and the build both follow
  file order, so the order guard never withholds a verdict, and only a
  file-order conflict does
- the same over the soundness fuzzer's CI seeds of every lane (``fuzz``)
- each edge the census adds to an item beyond the builder's is a known
  widening: a Textarea's gate, a read of a Textarea answer, or a variable
  read before the build had lowered any of its binders, or a read in displayed
  text ({{expression}}), which the build never lowers; the Textarea widenings
  and the text read are each drawn by a questionnaire made for them
- the four shapes whose builds asked for each other's orders (#2827, #2829:
  read again, lowered next, the back-and-forth, the chain) each get one
  dependency order from the text, the order their hard edges leave
- a census that leaves ``for`` targets out misses a binder the build sees,
  and the guard says so
- a read of a ``for`` loop's own target inside its body makes no edge in
  either, wherever another codeBlock's loop over the same name sits
- on every fixture and fuzz seed, an acyclic questionnaire has a file-order
  conflict exactly when its dependency order is not file order, and the file rewritten in its proposed
  order has none, unless its blocks wait for each other, when it gets no
  proposed order

These integration tests build the real ``StaticBuilder`` beside the census on
the same questionnaire, because the census may never be narrower than the
lowering: a reader the census misses would be asked before what it reads.
"""

import ast
import copy
import logging
from pathlib import Path

import askalot_qml.core.asking_order as asking_order_module
import pytest
import yaml
from askalot_qml.core.asking_order import (
    VARIABLE,
    Census,
    _block_order,
    accumulators_of,
    asking_order,
    file_order_conflicts,
    file_order_dependencies,
    proposed_order,
    resolved_dependencies,
)
from askalot_qml.core.qml_engine import QMLEngine
from askalot_qml.core.qml_loader import QMLLoader
from askalot_qml.models.qml_state import QMLState

from tests.helpers.soundness_fuzz import (
    blank_case,
    block_case,
    case,
    checkbox_case,
    code_value_case,
    compound_case,
    controls_case,
    fold_case,
    outside_case,
    roster_case,
)

pytestmark = [pytest.mark.integration, pytest.mark.z3]

_FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"

#: The fuzz lanes, each drawn over the CI seeds.
_LANES = (case, outside_case, code_value_case, checkbox_case, compound_case, fold_case, block_case, controls_case, roster_case, blank_case)
_SEEDS = range(200)

#: Why the census may hold an edge the builder does not.
TEXTAREA_GATE = "a Textarea's gate, which the build does not lower"
TEXTAREA_READ = "a read of a Textarea answer, which has no model"
READ_BEFORE_BINDER = "a variable read before the build lowered any of its binders"
STATEMENT_READ = "a read elsewhere in a statement binding the variable, which the build widens over"
TEXT_READ = "a read in displayed text, which the build does not lower"
BINDER = "a unit that may bind the variable where the build lowers a store instead"


def _fixture_states() -> list[tuple[str, dict]]:
    found = []
    for path in sorted([*_FIXTURES.glob("*.qml"), *(_FIXTURES / "b390").glob("*.qml")]):
        try:
            found.append((path.name, QMLLoader().load_from_string(path.read_text(encoding="utf-8"))))
        except Exception:  # a defect fixture the loader refuses has no graph to compare
            continue
    return found


def _read_where_bound(state: QMLState, variable: str, name: str) -> bool:
    """Whether some statement of a unit that may bind ``variable`` also reads
    ``name`` outside its targets: the provenance an added edge of the
    variable must have, so a widening is never taken on its category alone."""
    for _, tree in asking_order_module._code_units(state, state.get_all_items()):
        for statement in ast.walk(tree):
            if not isinstance(statement, ast.stmt) or variable not in asking_order_module._may_bind(statement):
                continue
            targets = {id(node) for target in asking_order_module._all_targets(statement) for node in ast.walk(target)}
            if any(isinstance(node, ast.Name) and node.id == name and id(node) not in targets for node in ast.walk(statement)):
                return True
    return False


def _text_reads(state: QMLState, item: dict, name: str) -> bool:
    """Whether some displayed-text expression of ``item`` (or of its block, for
    postcondition hints) names ``name``: the provenance a text-read widening
    must have."""
    block = state.get_block(item["blockId"]) if item.get("blockId") else None
    return any(
        isinstance(node, ast.Name) and node.id == name
        for owner in (block, item)
        for entry in (owner or {}).get("_text_expressions") or []
        for expression in entry["expressions"]
        for node in ast.walk(ast.parse(expression["expression"], mode="eval"))
    )


def _disagreements(doc: dict) -> tuple[list[str], dict[str, int]]:
    """What the census misses of the builder's graph on ``doc``, and the edges
    it adds, counted by the widening that explains each one (an added edge of
    a variable must also show where it is read, ``_read_where_bound``). Any
    other addition is a miss too: an unexplained widening is a rule nobody
    wrote. The census's resolution and D91 rule, run over what the lowering
    read, must give dependencies inside the census's and the same
    accumulators; with no widening at all, the very same dependencies."""
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        engine = QMLEngine(QMLState(copy.deepcopy(doc)))
        builder = engine.static_builder
        state = QMLState(copy.deepcopy(doc))
        computed = asking_order(state)
    finally:
        logging.disable(previous)
    if engine.topology.get_topological_order() != list(computed.census.items):
        return ["the walk is not asked in file order"], {}
    if builder._lowered_order != list(computed.census.items) or builder._lowered_out_of_walk_order():
        return ["the model was not lowered in file order"], {}
    if builder.solver_budget.withheld != bool(file_order_conflicts(computed)):
        return ["the verdicts are withheld other than exactly on a file-order conflict"], {}
    graph, items = computed.census.graph, set(computed.census.items)
    textareas = {i for i in items if builder.item_details[i]["control"] == "Textarea"}
    misses: list[str] = []
    widenings = dict.fromkeys((TEXTAREA_GATE, TEXTAREA_READ, READ_BEFORE_BINDER, STATEMENT_READ, BINDER, TEXT_READ), 0)
    for node, deps in builder.dependency_graph.items():
        # The builder can name an item with a model it widens over as a
        # variable; no condition reads that node, since such an item's name
        # reads its answer. A Textarea's name can be a variable to both.
        if node.startswith(VARIABLE) and node[len(VARIABLE):] in items - textareas:
            continue
        for dep in sorted(set(deps) - graph.get(node, frozenset())):
            misses.append(f"{node} -> {dep}: the build records it, the census does not")
    by_id = {entry["id"]: entry for entry in state.get_all_items() if entry.get("id")}
    for item in computed.census.items:
        for dep in sorted(graph[item] - builder.dependency_graph.get(item, set())):
            if _text_reads(state, by_id[item], dep[len(VARIABLE):] if dep.startswith(VARIABLE) else dep):
                widenings[TEXT_READ] += 1
            elif item in textareas:
                widenings[TEXTAREA_GATE] += 1
            elif dep in textareas:
                widenings[TEXTAREA_READ] += 1
            elif dep.startswith(VARIABLE):
                widenings[READ_BEFORE_BINDER] += 1
            else:
                misses.append(f"{item} -> {dep}: an item edge the census adds for no known reason")
    for node in sorted(n for n in graph if n.startswith(VARIABLE)):
        variable = node[len(VARIABLE):]
        for dep in sorted(graph[node] - builder.dependency_graph.get(node, set())):
            name = dep[len(VARIABLE):] if dep.startswith(VARIABLE) else dep
            if dep in computed.census.binders.get(variable, ()):
                widenings[BINDER] += 1
            elif not _read_where_bound(state, variable, name):
                misses.append(f"{node} -> {dep}: read by no statement binding {variable}")
            elif dep in textareas:
                widenings[TEXTAREA_READ] += 1
            elif dep.startswith(VARIABLE):
                widenings[READ_BEFORE_BINDER] += 1
            else:
                widenings[STATEMENT_READ] += 1
    # The D91 rule and the variable resolution run over what the lowering
    # read, with the lowering's own bindings, must land inside the census's.
    lowered = Census(
        items=computed.census.items,
        graph={node: frozenset(deps) for node, deps in builder.dependency_graph.items()},
        bindings={name: tuple(bound) for name, bound in builder._variable_writers.items()},
        # The lowering records no codeBlock reads apart and no in-place
        # additions; the order uses neither.
        code_reads={},
        augmented=frozenset(),
        binds={},
        unmovable={},
        stores={},
        blocks={},
    )
    lowered_resolved = resolved_dependencies(lowered)
    lowered_accumulators = accumulators_of(lowered, lowered_resolved)
    resolved = file_order_dependencies(lowered, lowered_accumulators) if lowered_accumulators else lowered_resolved
    for item, deps in resolved.items():
        for dep in sorted(set(deps) - computed.dependencies.get(item, frozenset())):
            misses.append(f"{item} waits for {dep} in the build, not in the census")
    if lowered_accumulators != set(computed.accumulators):
        misses.append(f"accumulators {sorted(lowered_accumulators)} != {sorted(computed.accumulators)}")
    if not misses and not any(widenings.values()):
        if {i: set(d) for i, d in resolved.items()} != {i: set(d) for i, d in computed.dependencies.items() if i in resolved}:
            misses.append("the same graph resolves to other dependencies in the census")
    return misses, widenings


@pytest.mark.parametrize(("name", "doc"), _fixture_states(), ids=lambda value: value if isinstance(value, str) else "")
def test_the_census_covers_the_builds_graph_on_every_fixture(name, doc):
    misses, _ = _disagreements(doc)
    assert misses == [], name


@pytest.mark.fuzz
@pytest.mark.parametrize("lane", _LANES, ids=lambda lane: lane.__name__)
def test_the_census_covers_the_builds_graph_on_every_fuzz_seed(lane):
    found = {seed: misses for seed in _SEEDS if (misses := _disagreements(lane(seed).doc)[0])}
    assert found == {}


def test_the_textarea_widenings_are_drawn():
    text = (_FIXTURES / "b390" / "2003-textarea-codeblock.qml").read_text(encoding="utf-8")
    doc = QMLLoader().load_from_string(text)
    gated_note = {
        "id": "late",
        "blockId": doc["items"][0]["blockId"],
        "kind": "Question",
        "title": "Late?",
        "input": {"control": "Textarea"},
        "precondition": [{"predicate": f"{doc['items'][0]['id']}.outcome is not None"}],
    }
    reader = {
        "id": "after",
        "blockId": gated_note["blockId"],
        "kind": "Question",
        "title": "After?",
        "input": {"control": "Editbox", "min": 0, "max": 5},
        "precondition": [{"predicate": "late.outcome is not None"}],
    }
    doc["items"] += [gated_note, reader]
    misses, widenings = _disagreements(doc)
    assert misses == []
    assert widenings[TEXTAREA_GATE] >= 1
    assert widenings[TEXTAREA_READ] >= 1


def test_a_read_in_displayed_text_is_a_widening_the_build_does_not_have():
    doc = QMLLoader().load_from_string(
        'qmlVersion: "2.0"\nquestionnaire:\n  title: T\n  codeInit: |\n    x = 1\n  blocks:\n    - id: b\n      title: B\n'
        "      postcondition:\n        - predicate: \"a.outcome >= 0\"\n          hint: \"Not {{x or 0}}\"\n      items:\n"
        '        - id: a\n          kind: Question\n          title: "A?"\n          input: {control: Editbox, min: 0, max: 5}\n'
        '        - id: r\n          kind: Question\n          title: "{{a.outcome or 0}} then?"\n          input: {control: Editbox, min: 0, max: 5}\n'
    )
    misses, widenings = _disagreements(doc)
    assert misses == []
    assert widenings[TEXT_READ] >= 2


def _shape(items: list[tuple[str, str, str]], code_init: str) -> QMLState:
    """A one-block questionnaire of Radio items ``(id, codeBlock, check)``."""
    body = ""
    for item_id, code, check in items:
        body += f"        - id: {item_id}\n          kind: Question\n          title: \"{item_id}?\"\n"
        body += "          input: {control: Radio, labels: {1: 'Yes', 2: 'No'}}\n"
        if check:
            body += f"          postcondition:\n            - predicate: '{check}'\n              hint: h\n"
        if code:
            body += "          codeBlock: |\n" + "".join(f"            {line}\n" for line in code.splitlines())
    text = 'qmlVersion: "2.0"\nquestionnaire:\n  title: T\n  codeInit: |\n'
    text += "".join(f"    {line}\n" for line in code_init.splitlines())
    text += "  blocks:\n    - id: b\n      title: B\n      items:\n" + body
    return QMLState(QMLLoader().load_from_string(text))


@pytest.mark.parametrize(
    ("items", "code_init", "order"),
    [
        pytest.param(
            [
                ("q", "pass", "b.outcome == x"),
                ("b", "t = x if w.outcome else 0", ""),
                ("a", "if q.outcome:\n    early = 1", ""),
                ("w", "x = 1", ""),
                ("g", "", "early == 0"),
            ],
            "early = 0",
            ("b", "a", "w", "q", "g"),
            id="read again",
        ),
        pytest.param(
            [
                ("q", "y = x", "b.outcome == x"),
                ("b", "t = x if w.outcome else 0", ""),
                ("w", "x = 1", ""),
                ("g", "", "y == 1"),
            ],
            "y = 0",
            ("b", "w", "q", "g"),
            id="lowered next",
        ),
        pytest.param(
            [
                ("b", "z = len([1]) if b.outcome == 1 else x", "p.outcome == 1"),
                ("p", "z = 1\nt = x if p.outcome == 2 else 1", ""),
                ("q", "flag = v", "z == 1"),
                ("w", "v = 1\nx = 1\np.outcome = z", ""),
                ("g", "", "flag == 1"),
            ],
            "v = 0\nflag = 0",
            ("p", "b", "w", "q", "g"),
            id="back and forth",
        ),
        pytest.param(
            [
                ("r", "pass", "q.outcome == h"),
                ("q", "flag = v", "b.outcome == x"),
                ("b", "t = x if b.outcome == 2 else 1", ""),
                ("w", "v = 1\nx = 1\ns = h if w.outcome == 2 else 1", ""),
                ("u", "h = 1", ""),
                ("g", "", "flag == 1"),
            ],
            "v = 0\nflag = 0",
            ("b", "w", "q", "u", "r", "g"),
            id="chain",
        ),
    ],
)
def test_the_shapes_whose_builds_moved_the_order_get_one_order(items, code_init, order):
    first = asking_order(_shape(items, code_init))
    assert first.dependency_order == order
    assert asking_order(_shape(items, code_init)).dependency_order == order
    position = {item: index for index, item in enumerate(first.dependency_order)}
    assert all(position[dep] < position[item] for item, deps in first.dependencies.items() for dep in deps)


def test_a_census_without_for_targets_fails_the_guard(monkeypatch):
    doc = QMLLoader().load_from_string(
        'qmlVersion: "2.0"\nquestionnaire:\n  title: T\n  codeInit: |\n    v = 0\n  blocks:\n'
        "    - id: b\n      title: B\n      items:\n"
        "        - id: r\n          kind: Question\n          title: r?\n          input: {control: Editbox, min: 0, max: 5}\n"
        "          precondition:\n            - predicate: v > 0\n"
        "        - id: w\n          kind: Question\n          title: w?\n          input: {control: Editbox, min: 0, max: 5}\n"
        "          codeBlock: |\n            for v in range(w.outcome):\n              pass\n"
    )
    assert _disagreements(doc)[0] == []
    bound_names = asking_order_module.bound_names

    def without_for_targets(node):
        loops = {
            name.id
            for child in ast.walk(node)
            if isinstance(child, ast.For)
            for name in ast.walk(child.target)
            if isinstance(name, ast.Name)
        }
        return bound_names(node) - loops

    all_targets = asking_order_module._all_targets

    def without_loop_targets(tree):
        return [target for target in all_targets(tree) if not any(
            child.target is target for child in ast.walk(tree) if isinstance(child, ast.For)
        )]

    monkeypatch.setattr(asking_order_module, "bound_names", without_for_targets)
    monkeypatch.setattr(asking_order_module, "_all_targets", without_loop_targets)
    misses = _disagreements(doc)[0]
    assert "var:v -> w: the build records it, the census does not" in misses


def _doc(items: list[tuple[str, str, str, str]], code_init: str = "") -> dict:
    """A loaded one-block questionnaire of ``(id, control, precondition, codeBlock)``
    items, Editbox (0 to 5) or Textarea."""
    block_items = []
    for item_id, control, pre, code in items:
        item = {"id": item_id, "kind": "Question", "title": f"{item_id}?"}
        item["input"] = {"control": "Textarea"} if control == "Textarea" else {"control": "Editbox", "min": 0, "max": 5}
        if pre:
            item["precondition"] = [{"predicate": pre}]
        if code:
            item["codeBlock"] = code
        block_items.append(item)
    questionnaire = {"title": "T", **({"codeInit": code_init} if code_init else {}), "blocks": [{"id": "b", "title": "B", "items": block_items}]}
    return QMLLoader().load_from_string(yaml.safe_dump({"qmlVersion": "2.0", "questionnaire": questionnaire}, sort_keys=False))


@pytest.mark.parametrize(
    ("items", "code_init", "order", "cyclic"),
    [
        pytest.param(
            [("a", "Editbox", "n < 5", "n += 1"), ("b", "Editbox", "n < 5", "n += 1"),
             ("c", "Editbox", "n < 5", "n += z.outcome"), ("z", "Editbox", "", "")],
            "n = 0", ("a", "b", "c", "z"), False, id="a counter reader waits only for the earlier writers' reads",
        ),
        pytest.param(
            [("a", "Editbox", "x < 3", "x = b.outcome"), ("r", "Editbox", "x < 3", ""), ("b", "Editbox", "x < 3", "x += 1")],
            "x = 0", ("a", "r", "b"), True, id="a writer reading a later writer's answer keeps its cycle",
        ),
        pytest.param(
            [("r", "Editbox", "x[0] == 1", ""), ("w", "Editbox", "", "for x[0] in range(w.outcome):\n    pass")],
            "x = [0]", ("w", "r"), False, id="a loop over a container cell binds the container",
        ),
        pytest.param(
            [("r", "Editbox", "x < 3", ""), ("x", "Textarea", "", ""), ("w", "Editbox", "", "x = 1")],
            "x = 0", ("x", "w", "r"), False, id="a variable named like a Textarea keeps its writer",
        ),
        pytest.param(
            [("s", "Editbox", "", "m.outcome[t.outcome]: int"), ("t", "Editbox", "", ""), ("m", "Editbox", "", "")],
            "", ("t", "s", "m"), False, id="a bare annotation of an answer cell waits for its index",
        ),
        pytest.param(
            [("r", "Editbox", "x > 0", ""), ("w", "Editbox", "", "for k in range(2):\n    x = 1\n    z = 2"),
             ("t", "Editbox", "r.outcome == 1", "z = 1")],
            "x = 0", ("w", "r", "t"), False, id="a target in the same loop is no read",
        ),
        pytest.param(
            [("r1", "Editbox", "", "c = 0\nfor i in range(3):\n    if r1.outcome == i:\n        c = c + 1"),
             ("g", "Editbox", "c > 0", ""), ("t1", "Editbox", "", "d = 0\nfor i in range(3):\n    d = d + t1.outcome")],
            "", ("r1", "g", "t1"), False, id="a loop target read in its own body waits for no other loop",
        ),
        pytest.param(
            [("t1", "Editbox", "", "d = 0\nfor i in range(3):\n    d = d + t1.outcome"),
             ("r1", "Editbox", "", "c = 0\nfor i in range(3):\n    if r1.outcome == i:\n        c = c + 1"),
             ("g", "Editbox", "c > 0", "")],
            "", ("t1", "r1", "g"), False, id="a loop lowered after another loop over its name reads its own target",
        ),
    ],
)
def test_the_shapes_the_review_found_agree_with_the_build(items, code_init, order, cyclic):
    doc = _doc(items, code_init)
    assert _disagreements(doc)[0] == []
    computed = asking_order(QMLState(copy.deepcopy(doc)))
    # A cyclic questionnaire has no dependency order; it is asked as written.
    assert (computed.dependency_order or computed.census.items, computed.has_cycles) == (order, cyclic)


def test_each_cycle_is_reported_along_its_own_edges():
    # ``a`` waits for ``b`` and ``d``; the Textarea edges close a -> b -> c -> a,
    # and ``d`` lies on another cycle with ``e``. Each set of items waiting for
    # each other is reported once, as a closed path along real edges, and
    # nothing orders the walk around them.
    doc = _doc(
        [
            ("a", "Editbox", "b.outcome == 1 and d.outcome == 1", ""),
            ("b", "Editbox", "c.outcome is not None", ""),
            ("c", "Textarea", "a.outcome == 1", ""),
            ("d", "Editbox", "e.outcome == 1", ""),
            ("e", "Editbox", "d.outcome == 1", ""),
        ]
    )
    computed = asking_order(QMLState(doc))
    assert computed.dependency_order is None
    assert [cycle[0] for cycle in computed.cycles] == ["a", "d"]
    for cycle in computed.cycles:
        for here, after in zip(cycle, cycle[1:], strict=False):
            assert after in computed.dependencies[here]


def test_a_long_chain_of_copies_resolves():
    code_init = "x0 = 1\n" + "".join(f"x{i} = x{i - 1}\n" for i in range(1, 1006))
    computed = asking_order(QMLState(_doc([("note", "Textarea", "x1005 > 0", ""), ("q", "Editbox", "", "")], code_init)))
    assert computed.dependency_order == ("note", "q")


def _order_mismatches(doc: dict) -> list[str]:
    """How ``doc``'s file-order conflicts disagree with its order: an acyclic
    questionnaire in file order has none, and its proposed order must clear
    every one once adopted, unless its blocks wait for each other so that no
    order keeping every block whole exists, and then it proposes none."""
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        computed = asking_order(QMLState(copy.deepcopy(doc)))
    finally:
        logging.disable(previous)
    if computed.has_cycles:
        return []
    found = []
    conflicts = file_order_conflicts(computed)
    if bool(conflicts) != (computed.dependency_order != computed.census.items):
        found.append(f"conflicts {conflicts} disagree with whether the dependency order is file order")
    proposal = proposed_order(computed)
    if not proposal.clears and not (proposal.advice is None and _block_order(computed.census, computed.dependencies) is None):
        found.append("the proposed order cannot be adopted although the blocks can be moved whole")
    return found


@pytest.mark.parametrize(("name", "doc"), _fixture_states(), ids=lambda value: value if isinstance(value, str) else "")
def test_file_order_conflicts_and_their_proposal_hold_on_every_fixture(name, doc):
    assert _order_mismatches(doc) == [], name


@pytest.mark.fuzz
@pytest.mark.parametrize("lane", _LANES, ids=lambda lane: lane.__name__)
def test_file_order_conflicts_and_their_proposal_hold_on_every_fuzz_seed(lane):
    found = {seed: mismatches for seed in _SEEDS if (mismatches := _order_mismatches(lane(seed).doc))}
    assert found == {}

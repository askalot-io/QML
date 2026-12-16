"""
The asking order of a questionnaire, computed from its text alone.

The interview asks items in a dependency order: a condition is evaluated only
after the answers it reads and the codeBlocks that may bind the variables it
reads, and every tie goes to file order. This module derives that order from
the loaded questionnaire without building any solver model, so the order
depends on nothing but the text (no SSA version, no verified/unverified
judgement, no build order).

It walks the questionnaire once and records, per unit (codeInit, each item's
conditions, each codeBlock), what the unit reads and what it may bind or store
(``census``). A name is classified without build state: an item id is an item,
and any other name some code unit may bind is a variable. A unit may bind a
name if the name appears as any binding target anywhere in it, an assignment
inside an ``if``, a ``for`` target, a walrus or a statement outside the code
grammar alike; a wider census only delays a reader.

The graph (``asking_order``) follows the edges a condition needs:

- a condition (an item's own or its block's) or a Roster ``iterateOver`` that
  reads an answer waits for that item, a Textarea's included;
- one that reads a variable waits for every item whose codeBlock may bind it,
  wherever the binder sits in the file, and through each binding for what its
  value, the ``if`` tests enclosing it and its store indices read (codeInit's
  bindings add those reads but no item);
- an item whose codeBlock stores into an answer waits for the items the
  stored value reads;
- an item never waits for itself: its conditions see the value before its own
  codeBlock runs (precondition, answer, postcondition, codeBlock).

A variable that an item both reads in a condition and writes, on a common
cycle with a writer later in the file, is an accumulator (the block counter):
its readers see only the writers before them in the file, and its writers keep
file order among its participants. A Textarea's gate takes part like any other, so a
Textarea that reads and writes a counter makes it an accumulator even where
the builder, which lowers no Textarea gate, sees none. The order is a stable Kahn order that
always asks the earliest-in-file item whose dependencies are met; a cycle is
broken at its edge from the last member in file order to the first, so the
order stays total and cycle members keep file order at their natural place.

A read of a ``for`` loop's own target inside the loop's body reads that
loop's binding, so it makes no edge to the name's other binders
(``loop_local_reads``); the builder's lowering applies the same rule.

What a codeBlock reads orders nothing here, since moving an item away from
where the author wrote it is itself a risk. Those reads are soft edges
(``soft_edges``): ``proposed_order`` adds the ones that close no cycle to the
order's dependencies and reports the reads the asking order runs before the
item that answers or binds what they read (``late_reads``), as advice for an
author who reorders the file. An accumulator's reads, and a codeBlock's read
of a variable it binds itself, are none: those accumulate in file order. A
read of a running sum some codeBlock builds (``x += …``) waits only for the
binders before it, so a subtotal copied midway stays one.

This is the only source of the order: ``QMLTopology`` wraps it, the walk
freezes it into a survey's navigation path, and ``StaticBuilder`` lowers its
conditions and codeBlocks in it.
``tests/integration/test_asking_order_agrees_with_the_build.py`` holds the
census to cover every read the lowering performs, with the same
accumulators, on every fixture and fuzz seed. It imports no solver.
"""

from __future__ import annotations

import ast
import heapq
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from askalot_qml.predicate_ast import outcome_ref_name

#: The context name of codeInit, which runs before any item.
CODE_INIT = "__init__"

#: The prefix of a variable node in the census graph: ``var:score``.
VARIABLE = "var:"


@dataclass(frozen=True)
class Census:
    """What each unit of one questionnaire reads and may bind, from its text.

    ``items`` are the item ids in file order. ``graph`` maps each item to what
    its conditions and ``iterateOver`` read (item ids and ``var:`` nodes) and
    the items its codeBlock's answer stores read; it maps each ``var:`` node
    to what every binding of the variable reads, plus each item whose codeBlock
    binds it. ``bindings`` lists, per variable, each binding apart as
    ``(context, reads)``: the code unit (``CODE_INIT`` or an item id) and what
    that one binding's value, enclosing ``if`` tests and indices read, since
    the accumulator rule follows only the bindings before a reader.
    ``code_reads`` feeds only the proposed order, never the asking order.
    """

    items: tuple[str, ...]
    graph: Mapping[str, frozenset[str]]
    bindings: Mapping[str, tuple[tuple[str, frozenset[str]], ...]]
    #: Per item with a codeBlock, what the block reads from other units
    #: (item ids and ``var:`` nodes; ``_Walker.code_reads``).
    code_reads: Mapping[str, frozenset[str]]
    #: The variables some item's codeBlock adds to in place (``x += …``,
    #: anywhere in the block): a running sum built in code.
    augmented: frozenset[str]
    #: Per item with a codeBlock, the variables it binds for certain by name
    #: (``bound_names``): a store into ``d[k]`` binds neither ``d`` nor ``k``,
    #: whatever the order's wider census assumes.
    binds: Mapping[str, frozenset[str]]

    @property
    def binders(self) -> dict[str, tuple[str, ...]]:
        """Per variable, each code unit that may bind it, once, in the order bound."""
        return {
            variable: tuple(dict.fromkeys(context for context, _ in bound))
            for variable, bound in self.bindings.items()
        }

    def readers(self, variable: str) -> set[str]:
        """Items whose own or block conditions (or ``iterateOver``) read ``variable``."""
        node = VARIABLE + variable
        return {item for item in self.items if node in self.graph.get(item, ())}

    def code_binders(self, variable: str) -> list[str]:
        """The items whose codeBlock binds ``variable`` by name, in file order."""
        return [item for item in self.items if variable in self.binds.get(item, ())]

    def item_binders(self, variable: str) -> list[str]:
        """The items whose codeBlock may bind ``variable`` (codeInit left out)."""
        return list(dict.fromkeys(context for context, _ in self.bindings.get(variable, ()) if context != CODE_INIT))


@dataclass(frozen=True)
class AskingOrder:
    """The order the items are asked in, and what decides it.

    ``dependencies`` maps every item to the items it waits for, after the
    accumulator rule. ``cycles`` holds one closed path per cycle the order
    broke (``[a, b, a]``), so ``has_cycles`` is whether the graph is cyclic.
    """

    census: Census
    dependencies: Mapping[str, frozenset[str]]
    order: tuple[str, ...]
    cycles: tuple[tuple[str, ...], ...]
    accumulators: frozenset[str]

    @property
    def has_cycles(self) -> bool:
        return bool(self.cycles)

    @property
    def in_file_order(self) -> bool:
        return self.order == self.census.items


def bound_names(node: ast.AST) -> set[str]:
    """Every name ``node`` may bind where it runs: a store-context name (any
    assignment or loop target, ``with … as``, a walrus), an ``except … as``
    name, a ``match`` capture, and a nested definition's own name. A
    comprehension's variable is its own scope's and binds nothing."""
    local = {
        id(name)
        for child in ast.walk(node)
        if isinstance(child, ast.comprehension)
        for name in ast.walk(child.target)
    }
    names: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store) and id(child) not in local:
            names.add(child.id)
        elif isinstance(child, ast.ExceptHandler) and child.name:
            names.add(child.name)
        elif isinstance(child, (ast.MatchAs, ast.MatchStar)) and child.name:
            names.add(child.name)
        elif isinstance(child, ast.MatchMapping) and child.rest:
            names.add(child.rest)
        elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(child.name)
    return names


def _parse(source: str, mode: str) -> ast.AST | None:
    """``source`` parsed, or ``None`` when it does not parse: such a unit is
    reported by the validator's own checks and reads or binds nothing here,
    as it lowers nothing in the build."""
    try:
        return ast.parse(source.strip() if mode == "eval" else source, mode=mode)
    except SyntaxError:
        return None


def _stored_answer(target: ast.AST) -> tuple[str | None, list[ast.expr]]:
    """``(X, indices)`` for a target storing into ``X``'s answer (``X.outcome``,
    or one cell or row of it), else ``(None, [])``."""
    indices: list[ast.expr] = []
    while isinstance(target, ast.Subscript):
        indices.insert(0, target.slice)
        target = target.value
    answer = outcome_ref_name(target)
    return (answer, indices) if answer is not None else (None, [])


def _targets(node: ast.Assign | ast.AnnAssign | ast.AugAssign) -> list[ast.expr]:
    """The targets of one assignment, plain, annotated or augmented."""
    return node.targets if isinstance(node, ast.Assign) else [node.target]


#: The assignment statements, whose targets bind or store.
_ASSIGNMENTS = (ast.Assign, ast.AnnAssign, ast.AugAssign)


def _target_names(target: ast.AST) -> set[str]:
    """Every name in an assignment or loop target: the names it binds and,
    for a store into a container or an answer's cell, the container's and the
    index's (``d[k] = v``, ``for x[0] in …``, ``m.outcome[k] = v``), which the
    builder widens a store it does not lower over."""
    return bound_names(target) | {node.id for node in ast.walk(target) if isinstance(node, ast.Name)}


def _all_targets(tree: ast.AST) -> list[ast.expr]:
    """Every assignment, loop and ``with … as`` target in ``tree``."""
    found: list[ast.expr] = []
    for node in ast.walk(tree):
        if isinstance(node, _ASSIGNMENTS):
            found += _targets(node)
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            found.append(node.target)
        elif isinstance(node, ast.withitem) and node.optional_vars is not None:
            found.append(node.optional_vars)
    return found


def loop_local_reads(tree: ast.AST) -> frozenset[int]:
    """The ``id`` of every name in ``tree`` that reads a ``for`` loop's own
    target inside that loop's body (``for i in …: … i …``). There the name
    holds the loop's binding, whose value is what the iterable reads, never
    another unit's binding of the same name, so such a read makes no edge to
    the name's other binders. The iterable and the ``else`` clause read the
    name from outside (the loop may run zero times)."""
    local: set[int] = set()
    for loop in ast.walk(tree):
        if not isinstance(loop, (ast.For, ast.AsyncFor)):
            continue
        # Only the names the target binds: ``for d[k] in …`` binds neither
        # ``d`` nor ``k``, so a body read of ``k`` reads its other binders.
        targets = bound_names(loop.target)
        for statement in loop.body:
            local.update(
                id(node)
                for node in ast.walk(statement)
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in targets
            )
    return frozenset(local)


def code_read_names(tree: ast.AST) -> list[ast.Name]:
    """The names a code unit reads: every loaded name except what an
    assignment, loop or ``with`` target names (a store into ``d[k]`` or
    ``m.outcome[k]`` still reads its index), a ``for`` loop's own target
    read in its body, a name a comprehension or
    ``lambda`` binds where its own binding is what is read (a comprehension's
    first iterable and a ``lambda``'s defaults are evaluated outside, so they
    read the outer name), and an annotation, which is never evaluated."""
    skipped: set[int] = set()
    for target in _all_targets(tree):
        skipped |= {id(node) for node in ast.walk(target)}
        skipped -= {
            id(node) for sub in ast.walk(target) if isinstance(sub, ast.Subscript) for node in ast.walk(sub.slice)
        }
    # A ``for`` target read in its body is the loop's value, even where it
    # spells an item's id.
    skipped |= loop_local_reads(tree)
    for node in ast.walk(tree):
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            local = {name.id for gen in node.generators for name in ast.walk(gen.target) if isinstance(name, ast.Name)}
            inner = [getattr(node, field) for field in ("elt", "key", "value") if hasattr(node, field)]
            inner += [part for gen in node.generators for part in gen.ifs]
            inner += [gen.iter for gen in node.generators[1:]]
        elif isinstance(node, ast.Lambda):
            local = {arg.arg for arg in ast.walk(node.args) if isinstance(arg, ast.arg)}
            inner = [node.body]
        elif isinstance(node, ast.AnnAssign):
            skipped |= {id(name) for name in ast.walk(node.annotation)}
            continue
        else:
            continue
        skipped |= {
            id(name) for part in inner for name in ast.walk(part) if isinstance(name, ast.Name) and name.id in local
        }
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and id(node) not in skipped
    ]


def _may_bind(tree: ast.AST) -> set[str]:
    """Every name a code unit may bind (``_Walker`` binds exactly these)."""
    names = bound_names(tree)
    for target in _all_targets(tree):
        names |= _target_names(target)
    return names


class _Walker:
    """One questionnaire's census, built unit by unit (``census``)."""

    def __init__(self, items: tuple[str, ...], textareas: set[str], variables: set[str]) -> None:
        self.items = items
        self.known_items = set(items)
        # A Textarea holds no number, so a code unit may bind its name as a
        # variable, and a read of the name is then a read of both.
        self.textareas = textareas
        self.variables = variables
        self.graph: dict[str, set[str]] = {item: set() for item in items}
        self.bindings: dict[str, list[tuple[str, frozenset[str]]]] = {}
        # A block's conditions are read once per member: parse each text once.
        self._condition_reads: dict[str, frozenset[str]] = {}

    def reads(self, node: ast.AST | None) -> set[str]:
        """What ``node`` reads: the items it names (``X`` or ``X.outcome``) and
        a ``var:`` node for each variable it names."""
        found: set[str] = set()
        if node is None:
            return found
        for child in ast.walk(node):
            if isinstance(child, ast.Name):
                if child.id in self.known_items:
                    found.add(child.id)
                if child.id in self.variables:
                    found.add(VARIABLE + child.id)
        return found

    def condition(self, item: str, predicate: str) -> None:
        reads = self._condition_reads.get(predicate)
        if reads is None:
            tree = _parse(predicate, "eval")
            reads = self._condition_reads[predicate] = frozenset(self.reads(tree) if tree is not None else ())
        self.graph[item].update(reads - {item})

    def bind(self, variable: str, context: str, reads: set[str]) -> None:
        """``context`` may bind ``variable`` to a value reading ``reads``."""
        if variable not in self.variables:
            return
        node = self.graph.setdefault(VARIABLE + variable, set())
        node.update(reads)
        if context != CODE_INIT:
            node.add(context)
        self.bindings.setdefault(variable, []).append((context, frozenset(reads)))

    def store(self, context: str, reads: set[str]) -> None:
        """``context``'s codeBlock stores into an answer a value reading ``reads``."""
        if context != CODE_INIT:
            self.graph[context].update(read for read in reads if not read.startswith(VARIABLE) and read != context)

    def code(self, context: str, tree: ast.Module) -> None:
        self.statements(tree.body, context, set())

    def code_reads(self, context: str, tree: ast.Module) -> frozenset[str]:
        """What ``context``'s codeBlock reads from other units
        (``code_read_names``): not its own item, not an answer it stores into
        itself (the read is then of its own store), not a variable it binds
        itself (it reads its own or the running value), and an item named
        for anything but its answer (``w.max`` is the item's fixed limit)
        only as the variable of that name, if any."""
        not_answers = {
            id(node.value)
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute)
            and node.attr not in ("outcome", "outcomes")
            and isinstance(node.value, ast.Name)
        }
        names = code_read_names(tree)
        reads: set[str] = set()
        for name in names:
            found = self.reads(name)
            reads |= {read for read in found if read.startswith(VARIABLE)} if id(name) in not_answers else found
        own = {VARIABLE + name for name in bound_names(tree)}
        # An answer the block stores into before it reads it is read from
        # that store; a read before the first store is of the item's answer.
        first_store: dict[str, tuple[int, int]] = {}
        for target in _all_targets(tree):
            answer = _stored_answer(target)[0]
            if answer is not None:
                at = (target.lineno, target.col_offset)
                first_store[answer] = min(first_store.get(answer, at), at)
        read_first = {
            name.id for name in names if name.id in first_store and (name.lineno, name.col_offset) < first_store[name.id]
        }
        stored = set(first_store) - read_first
        return frozenset(reads - own - stored - {context})

    def statements(self, statements: list[ast.stmt], context: str, tests: set[str]) -> None:
        """Each statement of a unit under the reads of its enclosing ``if`` tests."""
        for statement in statements:
            for walrus in self._own_walruses(statement):
                self.bind(walrus.target.id, context, self.reads(walrus.value) | tests)
            if isinstance(statement, ast.If):
                inner = tests | self.reads(statement.test)
                self.statements(statement.body, context, inner)
                self.statements(statement.orelse, context, inner)
            elif isinstance(statement, _ASSIGNMENTS):
                self.assignment(statement, context, tests)
            else:
                self.compound(statement, context, tests)

    @staticmethod
    def _own_walruses(statement: ast.stmt) -> list[ast.NamedExpr]:
        """The walruses in ``statement``'s own expressions; a nested
        statement's are its own."""
        own = [
            child
            for field, value in ast.iter_fields(statement)
            if field not in ("body", "orelse", "finalbody", "handlers", "cases")
            for child in (value if isinstance(value, list) else [value])
            if isinstance(child, ast.AST)
        ]
        return [
            node
            for expression in own
            for node in ast.walk(expression)
            if isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name)
        ]

    def assignment(self, node: ast.Assign | ast.AnnAssign | ast.AugAssign, context: str, tests: set[str]) -> None:
        """One assignment: a name target binds the value's reads (an augmented
        one its own old value too); a store into an answer makes the storing
        item wait for what the value and the indices read (and, augmented, the
        answer itself). A later target of a chain reads the first one. Every
        name in a target binds, a container's and an index's too
        (``d[k] = v``, ``m.outcome[k] = v``), as the builder widens a store it
        does not lower; a bare annotation (``x: int``) binds to, and stores,
        only what its tests and indices read."""
        targets = _targets(node)
        value = (self.reads(node.value) if node.value is not None else set()) | tests
        augmented = isinstance(node, ast.AugAssign)
        for position, target in enumerate(targets):
            reads = value | (self.reads(targets[0]) if position else set())
            answer, indices = _stored_answer(target)
            if answer is not None:
                stored = reads | {read for index in indices for read in self.reads(index)}
                self.store(context, stored | ({answer} if augmented else set()))
            for name in _target_names(target):
                self.bind(name, context, reads | ({VARIABLE + name} if augmented else set()))

    def compound(self, statement: ast.stmt, context: str, tests: set[str]) -> None:
        """A statement outside the plain assignment and ``if`` forms (a loop,
        ``with``, ``try``, ``match``, a definition, an expression): every name
        it may bind, and every name in an assignment target inside it, binds
        what the whole statement reads, and every store into an answer inside
        it is a store of the same, with the indices it stores at. A target is
        what the statement binds, not a read: counted as one, every binding in
        the statement would wait for each other unit binding a name of the
        same spelling, and two bindings in one loop for each other. Nor is a
        read of a loop's own target inside its body (``loop_local_reads``)."""
        targets = _all_targets(statement)
        in_targets = {id(name) for target in targets for name in ast.walk(target)}
        in_targets |= loop_local_reads(statement)
        reads = set(tests)
        for node in ast.walk(statement):
            if isinstance(node, ast.Name) and id(node) not in in_targets:
                reads |= self.reads(node)
        for name in sorted(_may_bind(statement)):
            self.bind(name, context, reads)
        augmented = {id(node.target) for node in ast.walk(statement) if isinstance(node, ast.AugAssign)}
        for target in targets:
            answer, indices = _stored_answer(target)
            if answer is not None:
                stored = reads | {read for index in indices for read in self.reads(index)}
                # ``+=`` into an answer reads the answer it updates, as a plain
                # augmented store does (``assignment``).
                self.store(context, stored | ({answer} if id(target) in augmented else set()))


def _code_units(state: Any, items: list[dict[str, Any]]) -> list[tuple[str, ast.Module]]:
    """``(context, tree)`` of codeInit and every codeBlock that parses, in file order."""
    sources = [(CODE_INIT, state.get_code_init())]
    sources += [(item["id"], item.get("codeBlock")) for item in items if item.get("id")]
    return [(context, tree) for context, source in sources if source and (tree := _parse(source, "exec")) is not None]


def census(state: Any) -> Census:
    """What every unit of the loaded questionnaire ``state`` (a ``QMLState``)
    reads and may bind (``Census``)."""
    loaded = state.get_all_items()
    items = tuple(item["id"] for item in loaded if item.get("id"))
    textareas = {item["id"] for item in loaded if item.get("id") and (item.get("input") or {}).get("control") == "Textarea"}
    units = _code_units(state, loaded)
    variables = set().union(*(_may_bind(tree) for _, tree in units)) - (set(items) - textareas)
    walker = _Walker(items, textareas, variables)
    for item in loaded:
        item_id = item.get("id")
        if not item_id:
            continue
        block = state.get_block(item["blockId"]) if item.get("blockId") else None
        for owner in (block, item):
            for kind in ("precondition", "postcondition"):
                for condition in (owner or {}).get(kind) or []:
                    if isinstance(condition, dict) and condition.get("predicate"):
                        walker.condition(item_id, str(condition["predicate"]))
        if item.get("_roster_iterate_over"):
            walker.condition(item_id, str(item["_roster_iterate_over"]))
    code_reads: dict[str, frozenset[str]] = {}
    augmented: set[str] = set()
    binds: dict[str, frozenset[str]] = {}
    for context, tree in units:
        walker.code(context, tree)
        if context != CODE_INIT:
            code_reads[context] = code_reads.get(context, frozenset()) | walker.code_reads(context, tree)
            binds[context] = binds.get(context, frozenset()) | (bound_names(tree) & variables)
            augmented |= {
                node.target.id
                for node in ast.walk(tree)
                if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name)
            }
    return Census(
        items=items,
        graph={node: frozenset(reads) for node, reads in walker.graph.items()},
        bindings={variable: tuple(bound) for variable, bound in walker.bindings.items()},
        code_reads=code_reads,
        augmented=frozenset(augmented & variables),
        binds=binds,
    )


def _resolve(graph: Mapping[str, Iterable[str]], node: str) -> set[str]:
    """The items ``node`` depends on, through every ``var:`` node it reaches.
    Iterative: a chain of variables copied from one another can be longer
    than Python's recursion limit."""
    found: set[str] = set()
    visited = {node}
    stack = [node]
    while stack:
        for dep in graph.get(stack.pop(), ()):
            if not dep.startswith(VARIABLE):
                found.add(dep)
            elif dep not in visited:
                visited.add(dep)
                stack.append(dep)
    return found


def resolved_dependencies(found: Census) -> dict[str, set[str]]:
    """Every item's dependencies with each variable read through all its binders."""
    result: dict[str, set[str]] = {}
    for item in found.items:
        deps = _resolve(found.graph, item)
        deps.discard(item)
        result[item] = deps
    return result


def strongly_connected_components(graph: Mapping[str, Iterable[str]]) -> dict[str, int]:
    """Tarjan's algorithm, iterative: each node's component number. Only
    nodes on a component of two or more get one, so a node missing from the
    result sits on no cycle."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    component: dict[str, int] = {}
    counter = components = 0
    for root in sorted(graph):
        if root in index:
            continue
        work = [(root, iter(sorted(graph.get(root, ()))))]
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            node, successors = work[-1]
            advanced = False
            for nxt in successors:
                if nxt not in graph:
                    continue
                if nxt not in index:
                    index[nxt] = low[nxt] = counter
                    counter += 1
                    stack.append(nxt)
                    on_stack.add(nxt)
                    work.append((nxt, iter(sorted(graph.get(nxt, ())))))
                    advanced = True
                    break
                if nxt in on_stack:
                    low[node] = min(low[node], index[nxt])
            if advanced:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index[node]:
                members = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    members.append(member)
                    if member == node:
                        break
                if len(members) > 1:
                    for member in members:
                        component[member] = components
                    components += 1
    return component


def accumulators_of(found: Census, resolved: Mapping[str, Iterable[str]]) -> set[str]:
    """The variables read in file order (accumulators): an item reads one in
    a condition and writes it in its codeBlock, and lies on a common cycle of
    ``resolved`` with an item writing it later in the file. Two items each
    reading what only the other writes are no accumulator: that cycle stays
    one."""
    if not found.bindings:
        return set()
    component = strongly_connected_components(resolved)
    position = {item: index for index, item in enumerate(found.items)}
    accumulators: set[str] = set()
    for variable in found.bindings:
        writers = found.item_binders(variable)
        node = VARIABLE + variable
        for reader in (writer for writer in writers if node in found.graph.get(writer, ())):
            here = position.get(reader)
            if here is None or reader not in component:
                continue
            if any(
                position.get(writer, -1) > here and component.get(writer) == component.get(reader)
                for writer in writers
            ):
                accumulators.add(variable)
                break
    return accumulators


def file_order_dependencies(found: Census, accumulators: set[str]) -> dict[str, set[str]]:
    """Item dependencies when ``accumulators`` are read in file order: a reader
    of one waits only for its binders before it in the file (codeInit always
    runs first), a binding's own reads resolve at the binder's position, and
    every other variable resolves through all its binders. Each item binder of
    an accumulator also waits for every earlier item reading or binding it, so
    the order keeps file order among them."""
    position = {item: index for index, item in enumerate(found.items)}
    last = len(position)
    result: dict[str, set[str]] = {}
    for item in found.items:
        here = position.get(item, last)
        deps: set[str] = set()
        seen: set[tuple[str, int]] = set()
        stack = [(dep, here) for dep in found.graph.get(item, ())]
        while stack:
            dep, bound = stack.pop()
            if (dep, bound) in seen:
                continue
            seen.add((dep, bound))
            if not dep.startswith(VARIABLE):
                deps.add(dep)
                continue
            variable = dep[len(VARIABLE):]
            ordered = variable in accumulators
            for context, reads in found.bindings.get(variable, ()):
                at = -1
                if context != CODE_INIT:
                    at = position.get(context, last)
                    if ordered and at >= bound:
                        continue
                    deps.add(context)
                stack.extend((read, at) for read in reads)
        deps.discard(item)
        result[item] = deps
    for variable in sorted(accumulators):
        participants = found.readers(variable) | set(found.item_binders(variable))
        for writer in found.item_binders(variable):
            at = position.get(writer, last)
            result.setdefault(writer, set()).update(
                other for other in participants if position.get(other, last) < at
            )
    return result


def stable_order(items: tuple[str, ...], dependencies: Mapping[str, Iterable[str]]) -> tuple[list[str], list[list[str]]]:
    """``(order, cycles)``: the cycle-tolerant Kahn order that always takes
    the earliest-in-file item whose dependencies are met. When none is, one
    cycle among the rest is found (depth first, from the earliest item) and
    broken where its first member in file order waits for its last, or, when
    it does not, at the first member's own edge along the cycle, so only an
    edge of the cycle is ever dropped; each cycle is recorded as a closed
    path."""
    position = {item: index for index, item in enumerate(items)}
    deps = {item: {d for d in dependencies.get(item, ()) if d in position} for item in items}
    dependents: dict[str, set[str]] = {item: set() for item in items}
    for item, wanted in deps.items():
        for dep in wanted:
            dependents[dep].add(item)
    in_degree = {item: len(deps[item]) for item in items}
    heap = [(position[item], item) for item in items if in_degree[item] == 0]
    heapq.heapify(heap)
    remaining = set(items)
    order: list[str] = []
    cycles: list[list[str]] = []
    while remaining:
        while heap:
            _, current = heapq.heappop(heap)
            if current not in remaining:
                continue
            order.append(current)
            remaining.remove(current)
            for dependent in dependents[current]:
                if dependent in remaining:
                    in_degree[dependent] -= 1
                    if in_degree[dependent] == 0:
                        heapq.heappush(heap, (position[dependent], dependent))
        if not remaining:
            break
        cycle = _find_cycle(items, remaining, deps)
        cycles.append([*cycle, cycle[0]])
        ranked = sorted(cycle, key=position.__getitem__)
        source, target = ranked[-1], ranked[0]
        if source not in deps[target]:
            # A member waits for the next one along the found path.
            source = cycle[(cycle.index(target) + 1) % len(cycle)]
        deps[target].discard(source)
        dependents[source].discard(target)
        in_degree[target] -= 1
        if in_degree[target] == 0:
            heapq.heappush(heap, (position[target], target))
    return order, cycles


def _find_cycle(items: tuple[str, ...], remaining: set[str], deps: Mapping[str, set[str]]) -> list[str]:
    """One cycle among ``remaining``, every one of which waits for another of
    them, found depth first from the earliest remaining item in file order."""
    visited: set[str] = set()
    for start in items:
        if start not in remaining or start in visited:
            continue
        path: list[str] = []
        on_path: set[str] = set()
        work = [(start, iter(sorted(deps[start])))]
        visited.add(start)
        path.append(start)
        on_path.add(start)
        while work:
            node, successors = work[-1]
            for nxt in successors:
                if nxt not in remaining:
                    continue
                if nxt in on_path:
                    return path[path.index(nxt):]
                if nxt not in visited:
                    visited.add(nxt)
                    path.append(nxt)
                    on_path.add(nxt)
                    work.append((nxt, iter(sorted(deps[nxt]))))
                    break
            else:
                work.pop()
                on_path.discard(path.pop())
    raise AssertionError("every remaining item waits for another, so a cycle exists")


def asking_order(state: Any) -> AskingOrder:
    """The order the loaded questionnaire ``state`` is asked in (``AskingOrder``)."""
    found = census(state)
    resolved = resolved_dependencies(found)
    accumulators = accumulators_of(found, resolved)
    dependencies = file_order_dependencies(found, accumulators) if accumulators else resolved
    order, cycles = stable_order(found.items, dependencies)
    return AskingOrder(
        census=found,
        dependencies={item: frozenset(deps) for item, deps in dependencies.items()},
        order=tuple(order),
        cycles=tuple(tuple(cycle) for cycle in cycles),
        accumulators=frozenset(accumulators),
    )


@dataclass(frozen=True)
class SoftEdge:
    """A codeBlock read the asking order does not honour: ``reader``'s
    codeBlock reads ``name`` (an answer, or with ``variable`` a variable),
    which ``supplier`` answers or may bind. ``conditions`` are the items
    whose conditions read a variable ``reader`` binds from this read, in file
    order: the read then reaches a condition (a conditioned binder)."""

    reader: str
    name: str
    variable: bool
    supplier: str
    conditions: tuple[str, ...]


@dataclass(frozen=True)
class LateRead:
    """A codeBlock read the asking order runs before its supplier: ``reader``
    is asked before ``suppliers`` (in asking order), so its block reads
    ``name`` unanswered, or a variable's earlier value. ``conditions`` as on
    ``SoftEdge``, over every supplier."""

    reader: str
    name: str
    variable: bool
    suppliers: tuple[str, ...]
    conditions: tuple[str, ...]


@dataclass(frozen=True)
class ProposedOrder:
    """The order that also honours codeBlock reads where they close no cycle.

    ``order`` is the stable order of the asking order's dependencies plus the
    soft edges that fit, ``skipped`` the ``(reader, supplier)`` edges left
    out because they would close a cycle, and ``late_reads`` the reads the
    asking order itself runs before their supplier. Nothing at runtime reads
    it: an author who writes the file in this order gets it asked so.
    """

    order: tuple[str, ...]
    asking: tuple[str, ...]
    late_reads: tuple[LateRead, ...]
    skipped: frozenset[tuple[str, str]]

    @property
    def differs(self) -> bool:
        return self.order != self.asking

    @property
    def advice(self) -> list[str] | None:
        """The order as the validation answer's ``proposed_order``, or
        ``None`` when it is the asking order (the key is then left out)."""
        return list(self.order) if self.differs else None


def running_sums(computed: AskingOrder) -> set[str]:
    """The variables a codeBlock accumulates into, outside the D91 rule: one
    some item's codeBlock adds to in place (``x += …``) or binds from its own
    value (``x = x + …``). A read of one is of the sum so far."""
    found = computed.census
    return (
        {
            variable
            for variable, bound in found.bindings.items()
            if any(
                variable in found.binds.get(context, ()) and VARIABLE + variable in reads_of
                for context, reads_of in bound
            )
        }
        | found.augmented
    ) - computed.accumulators


def soft_edges(computed: AskingOrder) -> list[SoftEdge]:
    """Every codeBlock read as an edge from its reader to a supplier, in file
    order of the reader, then of the supplier: an answer read waits for its
    item, a variable read for every item that may bind the variable. An
    accumulator's reads are left out: its participants keep file order on
    purpose (D91), so its own reads are neither a finding nor a reason to
    move an item. A variable some codeBlock accumulates into (it reads the
    variable while binding it, a running sum) is read in file order too: a
    read of it waits only for the binders before it in the file."""
    found = computed.census
    position = {item: index for index, item in enumerate(found.items)}
    # Which items' conditions read each variable; which variables each (code
    # unit, read) binds; and which variables are bound from each variable,
    # so the conditions a read reaches, through copies too, are lookups.
    condition_readers: dict[str, set[str]] = {}
    for item in found.items:
        for node in found.graph.get(item, ()):
            if node.startswith(VARIABLE):
                condition_readers.setdefault(node[len(VARIABLE):], set()).add(item)
    bound_from: dict[tuple[str, str], set[str]] = {}
    derived: dict[str, set[str]] = {}
    for variable, bound in found.bindings.items():
        if variable in computed.accumulators:
            continue
        for context, reads_of in bound:
            for read in reads_of:
                bound_from.setdefault((context, read), set()).add(variable)
                if read.startswith(VARIABLE) and context != CODE_INIT:
                    derived.setdefault(read[len(VARIABLE):], set()).add(variable)
    accumulating = running_sums(computed)
    edges: list[SoftEdge] = []
    for reader in found.items:
        reads = found.code_reads.get(reader, frozenset())
        for read in sorted(reads):
            variable = read.startswith(VARIABLE)
            name = read[len(VARIABLE):] if variable else read
            if variable and name in computed.accumulators:
                continue
            suppliers = found.code_binders(name) if variable else [name]
            if variable and name in accumulating:
                suppliers = [binder for binder in suppliers if position[binder] < position[reader]]
            reached = set(bound_from.get((reader, read), ()))
            frontier = list(reached)
            while frontier:
                for copy in derived.get(frontier.pop(), ()):
                    if copy not in reached:
                        reached.add(copy)
                        frontier.append(copy)
            conditions = {
                condition
                for bound in reached
                for condition in condition_readers.get(bound, ())
                if condition != reader
            }
            ordered = tuple(sorted(conditions, key=position.__getitem__))
            for supplier in sorted(set(suppliers) - {reader}, key=position.__getitem__):
                edges.append(SoftEdge(reader, name, variable, supplier, ordered))
    return edges


def _waits_for(dependencies: Mapping[str, Iterable[str]], start: str, target: str) -> bool:
    """Whether ``start`` waits, directly or through others, for ``target``."""
    seen = {start}
    stack = [start]
    while stack:
        for dep in dependencies.get(stack.pop(), ()):
            if dep == target:
                return True
            if dep not in seen:
                seen.add(dep)
                stack.append(dep)
    return False


def proposed_order(computed: AskingOrder) -> ProposedOrder:
    """The proposed order of ``computed``'s questionnaire (``ProposedOrder``):
    each soft edge is added to a copy of the asking order's dependencies in
    file order of its reader, unless its supplier already waits for its
    reader, so of two contradicting reads the earlier reader's is kept."""
    edges = soft_edges(computed)
    dependencies = {item: set(deps) for item, deps in computed.dependencies.items()}
    found = computed.census
    position = {item: index for index, item in enumerate(found.items)}
    # A sum built in file order (an accumulator, a running sum) keeps file
    # order among the items that read it in code and the items that bind it,
    # as the D91 rule keeps it among its participants: a reader sees the sum
    # so far, and no other soft edge may carry it past a later binder, or a
    # binder past an earlier one.
    for name in sorted(running_sums(computed) | computed.accumulators):
        binders = set(found.code_binders(name))
        readers = {item for item in found.items if VARIABLE + name in found.code_reads.get(item, ())}
        participants = sorted(binders | readers, key=position.__getitem__)
        for index, later in enumerate(participants):
            for earlier in participants[:index]:
                if later not in binders and earlier not in binders:
                    continue
                if not _waits_for(dependencies, earlier, later):
                    dependencies.setdefault(later, set()).add(earlier)
    skipped: set[tuple[str, str]] = set()
    for edge in edges:
        if edge.supplier in dependencies.get(edge.reader, ()):
            continue
        if _waits_for(dependencies, edge.supplier, edge.reader):
            skipped.add((edge.reader, edge.supplier))
            continue
        dependencies.setdefault(edge.reader, set()).add(edge.supplier)
    order, _ = stable_order(computed.census.items, dependencies)
    place = {item: index for index, item in enumerate(computed.order)}
    late: dict[tuple[str, str, bool], list[SoftEdge]] = {}
    for edge in edges:
        if place[edge.supplier] > place[edge.reader]:
            late.setdefault((edge.reader, edge.name, edge.variable), []).append(edge)
    return ProposedOrder(
        order=tuple(order),
        asking=computed.order,
        late_reads=tuple(
            LateRead(
                reader=reader,
                name=name,
                variable=variable,
                suppliers=tuple(sorted((edge.supplier for edge in group), key=place.__getitem__)),
                conditions=tuple(dict.fromkeys(c for edge in group for c in edge.conditions)),
            )
            for (reader, name, variable), group in sorted(
                late.items(), key=lambda entry: (place[entry[0][0]], entry[0][1])
            )
        ),
        skipped=frozenset(skipped),
    )

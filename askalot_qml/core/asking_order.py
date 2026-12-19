"""
What a questionnaire's conditions wait for, computed from its text alone.

The interview asks items in file order (owner decision 2026-12-16): the walk
and the solver model follow the order the author wrote, so an author reading
the file sees what respondents get. A condition must therefore come after
the answers it reads and the codeBlocks that may bind the variables it
reads. This module derives what each condition waits for from the loaded
questionnaire without building any solver model, so the result depends on
nothing but the text (no SSA version, no verified/unverified judgement, no
build order), and reports where the file breaks it.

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
- an expression in displayed text (an item's title, captions and hint, and
  its or its block's postcondition hints) that reads an answer or a variable
  waits like a condition, since the text is filled in when the item is
  presented; a fixed attribute (``q.max``) is no read;
- an item whose codeBlock stores into an answer waits for the items the
  stored value reads;
- an item never waits for itself: its conditions see the value before its own
  codeBlock runs (precondition, answer, postcondition, codeBlock).

A variable that an item both reads in a condition and writes, on a common
cycle with a writer later in the file, is an accumulator (the block counter):
its readers see only the writers before them in the file, and its writers keep
file order among its participants. A Textarea's gate takes part like any other, so a
Textarea that reads and writes a counter makes it an accumulator even where
the builder, which lowers no Textarea gate, sees none. The dependency order
(``AskingOrder.dependency_order``) is the stable Kahn order that always takes
the earliest-in-file item whose dependencies are met: the order the file
would satisfy every condition in. It orders nothing at runtime. A cyclic
questionnaire has none; each set of items that wait for each other is
reported with one closed path (``dependency_cycles``, the
``dependency_cycle`` error).

A read of a ``for`` loop's own target inside the loop's body reads that
loop's binding, so it makes no edge to the name's other binders
(``loop_local_reads``); the builder's lowering applies the same rule.

An item that waits for an item written later in the file is a file-order
conflict (``file_order_conflicts``, the blocking ``file_order_conflict``
error): the author must write what a condition reads before the condition
(owner decision 2026-12-17), a read between two writers of a variable
included. An acyclic questionnaire has none exactly when its dependency
order is file order. An accumulator's reads of its later writers are no
conflict, and neither is an edge inside a dependency cycle, which has its
own error.

What a codeBlock reads orders nothing here (owner decision 2026-12-17,
"warnings only"), since moving an item away from where the author wrote it
is itself a risk. Those reads are soft edges (``soft_edges``): every read
written before the item that answers or binds what it reads is a late read
(``late_reads``, the ``code_reads_later`` warning), and ``proposed_order``
is the order that clears every file-order conflict and asks those suppliers
first where it safely can (``_try_edges``), checked by rewriting the file in
it, as advice for an author who reorders the file. A cyclic questionnaire
gets no proposal. An accumulator's reads, and a
codeBlock's read of a variable it binds itself, are none: those accumulate
in file order. A read of a running sum some codeBlock builds (``x += …``)
waits only for the binders before it, so a subtotal copied midway stays
one.

``QMLTopology`` wraps it: its ``topological_order`` is file order, which the
walk freezes into a survey's navigation path and ``StaticBuilder`` lowers
its conditions and codeBlocks in; its ``dependency_order`` is this one.
``tests/integration/test_asking_order_agrees_with_the_build.py`` holds the
census to cover every read the lowering performs, with the same
accumulators, on every fixture and fuzz seed. It imports no solver.
"""

from __future__ import annotations

import ast
import heapq
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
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
    ``code_reads`` feeds only the late reads and the proposed order, never
    the dependencies.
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
    #: The items the proposed order may not move for a codeBlock read, and
    #: why (``_simple_block``): every other item has no codeBlock or a
    #: simple one.
    unmovable: Mapping[str, str]
    #: Per item with a codeBlock, the answers it stores into, whole or a cell.
    stores: Mapping[str, frozenset[str]]
    #: Each item's block, so a proposal keeps every block's items together.
    blocks: Mapping[str, str | None]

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
    """What a questionnaire's conditions wait for. The items are asked in
    file order (``census.items``); this is the diagnosis of that order.

    ``dependencies`` maps every item to the items it waits for, after the
    accumulator rule. ``dependency_order`` is their stable Kahn order, the
    order the file would have to be written in for every condition to come
    after what it reads; ``None`` for a cyclic questionnaire, which no order
    satisfies. ``cycles`` holds one closed path per set of items that wait
    for each other (``[a, b, a]``), so ``has_cycles`` is whether the graph
    is cyclic.
    """

    census: Census
    dependencies: Mapping[str, frozenset[str]]
    dependency_order: tuple[str, ...] | None
    cycles: tuple[tuple[str, ...], ...]
    accumulators: frozenset[str]

    @property
    def has_cycles(self) -> bool:
        return bool(self.cycles)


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

    def reads(self, node: ast.AST | None, *, only: set[int] | None = None) -> set[str]:
        """What ``node`` reads: the items whose answer it names (``X``,
        ``X.outcome``, a Roster's ``X.outcomes``) and a ``var:`` node for each
        variable it names. An item named for anything else (``X.max``) reads
        its fixed configuration, which no answer sets. ``only`` limits it to
        the name nodes with those ids (a displayed text's code reads)."""
        found: set[str] = set()
        if node is None:
            return found
        fixed = {
            id(child.value)
            for child in ast.walk(node)
            if isinstance(child, ast.Attribute)
            and child.attr not in ("outcome", "outcomes")
            and isinstance(child.value, ast.Name)
        }
        for child in ast.walk(node):
            if isinstance(child, ast.Name) and (only is None or id(child) in only):
                if child.id in self.known_items and id(child) not in fixed:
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

    def text(self, item: str, expression: str) -> None:
        """``item``'s displayed text reads ``expression``: what it reads as
        code reads it (``code_read_names``), so a comprehension's own
        variable is no read of an item that shares its name."""
        tree = _parse(expression, "eval")
        if tree is None:
            return
        read_ids = {id(name) for name in code_read_names(tree)}
        self.graph[item].update(self.reads(tree, only=read_ids) - {item})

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
        # A read after a store into the answer that every run of the
        # statements around it makes is a read of that store
        # (``_reads_after_a_store``); any other is of the item's answer.
        after_store = _reads_after_a_store(tree.body, {}, set())
        reads: set[str] = set()
        for name in names:
            found = self.reads(name)
            if id(name) in not_answers:
                found = {read for read in found if read.startswith(VARIABLE)}
            elif id(name) in after_store:
                found = {read for read in found if read.startswith(VARIABLE)}
            reads |= found
        own = {VARIABLE + name for name in bound_names(tree)}
        return frozenset(reads - own - {context})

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


def _reads_after_a_store(statements: list[ast.stmt], stored: dict[str, bool], found: set[int]) -> set[int]:
    """The ``id`` of every answer name in ``statements`` read after a store
    into that answer every run of the enclosing statements makes
    (``_sure_stores``): in the same list, or in a list enclosing it. A read
    in the storing statement's own value or indices is before the store."""
    stored = dict(stored)
    for statement in statements:
        nested = {"body", "orelse", "finalbody", "handlers", "cases"}
        for field, value in ast.iter_fields(statement):
            if field in nested:
                continue
            for child in value if isinstance(value, list) else [value]:
                if isinstance(child, ast.AST):
                    found |= {id(node) for node in ast.walk(child) if isinstance(node, ast.Name) and node.id in stored}
        for field in ("body", "orelse", "finalbody"):
            inner = getattr(statement, field, None)
            if isinstance(inner, list) and inner and isinstance(inner[0], ast.stmt):
                _reads_after_a_store(inner, stored, found)
        for handler in getattr(statement, "handlers", None) or []:
            _reads_after_a_store(handler.body, stored, found)
        for case in getattr(statement, "cases", None) or []:
            _reads_after_a_store(case.body, stored, found)
        stored.update(dict.fromkeys(_sure_stores([statement]), True))
    return found


def _sure_stores(statements: list[ast.stmt]) -> dict[str, tuple[int, int]]:
    """Per answer, where the first store into it that every run of
    ``statements`` makes ends: a top-level assignment with a value, or an
    ``if`` whose branches each make one (it ends with the ``if``). A store in
    a loop, a ``try`` or one branch only may not run, and a bare annotation
    (``w.outcome: int``) stores nothing. The end, not the target, is where
    the value is in place: the statement's own value and indices read before
    it."""
    found: dict[str, tuple[int, int]] = {}
    for statement in statements:
        end = (statement.end_lineno or statement.lineno, statement.end_col_offset or 0)
        stored: set[str] = set()
        if isinstance(statement, _ASSIGNMENTS) and getattr(statement, "value", None) is not None:
            stored = {answer for target in _targets(statement) if (answer := _stored_answer(target)[0]) is not None}
        elif isinstance(statement, ast.If) and statement.orelse:
            stored = set(_sure_stores(statement.body)) & set(_sure_stores(statement.orelse))
        for answer in stored:
            found.setdefault(answer, end)
    return found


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
        for owner in (block, item):
            for entry in (owner or {}).get("_text_expressions") or []:
                for expression in entry["expressions"]:
                    walker.text(item_id, str(expression["expression"]))
    code_reads: dict[str, frozenset[str]] = {}
    augmented: set[str] = set()
    binds: dict[str, frozenset[str]] = {}
    stores: dict[str, frozenset[str]] = {}
    init_trees = [tree for context, tree in units if context == CODE_INIT]
    unsure = _unsure_init(init_trees[0]) if init_trees else set()
    parsed = {context: tree for context, tree in units if context != CODE_INIT}
    unmovable = {
        item["id"]: (
            _simple_block(parsed[item["id"]], set(items), unsure) if item["id"] in parsed else GIVE_WAY_CODE
        )
        for item in loaded
        if item.get("id") and item.get("codeBlock")
    }
    unmovable = {item: why for item, why in unmovable.items() if why is not None}
    blocks = {item["id"]: item.get("blockId") for item in loaded if item.get("id")}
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
            stores[context] = stores.get(context, frozenset()) | {
                answer for target in _all_targets(tree) if (answer := _stored_answer(target)[0]) is not None
            }
    return Census(
        items=items,
        graph={node: frozenset(reads) for node, reads in walker.graph.items()},
        bindings={variable: tuple(bound) for variable, bound in walker.bindings.items()},
        code_reads=code_reads,
        augmented=frozenset(augmented & variables),
        binds=binds,
        unmovable=unmovable,
        stores=stores,
        blocks=blocks,
    )


def _unsure_init(tree: ast.Module) -> set[str]:
    """The names codeInit may bind other than by a plain top-level
    assignment (under an ``if``, in a loop, a ``try``, a walrus): they may be
    unset when an item runs."""
    unsure = {name for statement in tree.body if not isinstance(statement, ast.Assign) for name in _may_bind(statement)}
    for statement in tree.body:
        if isinstance(statement, ast.Assign):
            unsure |= _may_bind(statement) - {t.id for t in statement.targets if isinstance(t, ast.Name)}
    return unsure


#: The expression nodes a simple codeBlock's values may hold.
_SIMPLE_NODES = (
    ast.BinOp,
    ast.UnaryOp,
    ast.BoolOp,
    ast.Compare,
    ast.IfExp,
    ast.Constant,
    ast.operator,
    ast.unaryop,
    ast.boolop,
    ast.cmpop,
    ast.expr_context,
    ast.Attribute,
    ast.Name,
)


def _simple_block(tree: ast.Module, items: set[str], unsure: set[str]) -> str | None:
    """Whether a codeBlock is one the proposed order may move for a read (a
    conservative whitelist): every statement a plain
    assignment to names, each value built only from constants, whole answers
    (``X.outcome``) and the block's own earlier assignments; no store into an
    answer or a subscript, no other variable read, and no name codeInit may
    leave unset. Anything else may raise, store or read what another block
    sets, so moving it could change what it does. ``None`` when simple, else
    why not (``GIVE_WAY_CODE``, or ``GIVE_WAY_INIT`` for a name codeInit may
    leave unset)."""
    own: set[str] = set()
    for statement in tree.body:
        if not isinstance(statement, ast.Assign) or not all(isinstance(t, ast.Name) for t in statement.targets):
            return GIVE_WAY_CODE
        answers: set[int] = set()
        for node in ast.walk(statement.value):
            if not isinstance(node, _SIMPLE_NODES):
                return GIVE_WAY_CODE
            if isinstance(node, ast.Attribute):
                if node.attr != "outcome" or not isinstance(node.value, ast.Name) or node.value.id not in items:
                    return GIVE_WAY_CODE
                answers.add(id(node.value))
        for node in ast.walk(statement.value):
            if isinstance(node, ast.Name) and id(node) not in answers and node.id not in own:
                return GIVE_WAY_CODE
        names = {target.id for target in statement.targets}
        if names & items:
            return GIVE_WAY_CODE
        if names & unsure:
            return GIVE_WAY_INIT
        own |= names
    return None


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


def cyclic_components(graph: Mapping[str, Iterable[str]]) -> list[set[str]]:
    """The sets of nodes that wait for each other (each a strongly
    connected component of two or more), in no particular order."""
    members: dict[int, set[str]] = {}
    for node, number in strongly_connected_components(graph).items():
        members.setdefault(number, set()).add(node)
    return list(members.values())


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


def _waited_for(
    found: Census,
    accumulators: set[str] | frozenset[str],
    roots: Iterable[str],
    here: int,
    position: Mapping[str, int],
    own: str | None = None,
) -> set[str]:
    """The items the census nodes ``roots``, read at file position ``here``,
    wait for: an item node itself, and a variable through each of its
    bindings, an accumulator's only before the position reading it (codeInit
    always runs first), each binding's own reads resolving at the binder's
    position. With ``own``, that item's bindings are left out with what they
    read: its conditions run before its own codeBlock, so they never see
    what it binds."""
    last = len(position)
    deps: set[str] = set()
    seen: set[tuple[str, int]] = set()
    stack = [(root, here) for root in roots]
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
            if context == own:
                continue
            at = -1
            if context != CODE_INIT:
                at = position.get(context, last)
                if ordered and at >= bound:
                    continue
                deps.add(context)
            stack.extend((read, at) for read in reads)
    return deps


def file_order_dependencies(found: Census, accumulators: set[str]) -> dict[str, set[str]]:
    """Item dependencies when ``accumulators`` are read in file order: a reader
    of one waits only for its binders before it in the file (codeInit always
    runs first), a binding's own reads resolve at the binder's position, and
    every other variable resolves through all its binders (``_waited_for``).
    Each item binder of an accumulator also waits for every earlier item
    reading or binding it, so the order keeps file order among them."""
    position = {item: index for index, item in enumerate(found.items)}
    last = len(position)
    result: dict[str, set[str]] = {}
    for item in found.items:
        deps = _waited_for(found, accumulators, found.graph.get(item, ()), position.get(item, last), position)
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


def stable_order(items: tuple[str, ...], dependencies: Mapping[str, Iterable[str]]) -> list[str] | None:
    """The Kahn order of ``items`` that always takes the earliest-in-file
    item whose dependencies are met, or ``None`` when some of them wait for
    each other in a cycle (no order then satisfies every edge)."""
    position = {item: index for index, item in enumerate(items)}
    deps = {item: {d for d in dependencies.get(item, ()) if d in position} for item in items}
    dependents: dict[str, set[str]] = {item: set() for item in items}
    for item, wanted in deps.items():
        for dep in wanted:
            dependents[dep].add(item)
    in_degree = {item: len(deps[item]) for item in items}
    heap = [(position[item], item) for item in items if in_degree[item] == 0]
    heapq.heapify(heap)
    order: list[str] = []
    while heap:
        _, current = heapq.heappop(heap)
        order.append(current)
        for dependent in dependents[current]:
            in_degree[dependent] -= 1
            if in_degree[dependent] == 0:
                heapq.heappush(heap, (position[dependent], dependent))
    return order if len(order) == len(items) else None


def dependency_cycles(items: tuple[str, ...], dependencies: Mapping[str, Iterable[str]]) -> list[list[str]]:
    """One closed path (``[a, b, a]``) per set of items that wait for each
    other (a strongly connected component of ``dependencies``), in file
    order of each set's earliest member: the witness the ``dependency_cycle``
    error names."""
    position = {item: index for index, item in enumerate(items)}
    deps = {item: {d for d in dependencies.get(item, ()) if d in position} for item in items}
    cycles = []
    for group in sorted(cyclic_components(deps), key=lambda group: min(position[item] for item in group)):
        cycle = _find_cycle(items, group, deps)
        cycles.append([*cycle, cycle[0]])
    return cycles


def _find_cycle(items: tuple[str, ...], members: set[str], deps: Mapping[str, set[str]]) -> list[str]:
    """One cycle among ``members``, every one of which waits for another of
    them (one strongly connected component), found depth first from its
    earliest item in file order."""
    visited: set[str] = set()
    for start in items:
        if start not in members or start in visited:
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
                if nxt not in members:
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
    raise AssertionError("every member waits for another, so a cycle exists")


def asking_order(state: Any) -> AskingOrder:
    """What the loaded questionnaire ``state``'s conditions wait for (``AskingOrder``)."""
    return _ordered(census(state))


def _ordered(found: Census) -> AskingOrder:
    """The ``AskingOrder`` of the questionnaire ``found`` is the census of."""
    resolved = resolved_dependencies(found)
    accumulators = accumulators_of(found, resolved)
    dependencies = file_order_dependencies(found, accumulators) if accumulators else resolved
    order = stable_order(found.items, dependencies)
    cycles = dependency_cycles(found.items, dependencies) if order is None else []
    return AskingOrder(
        census=found,
        dependencies={item: frozenset(deps) for item, deps in dependencies.items()},
        dependency_order=None if order is None else tuple(order),
        cycles=tuple(tuple(cycle) for cycle in cycles),
        accumulators=frozenset(accumulators),
    )


@dataclass(frozen=True)
class OrderConflict:
    """An item written before what it reads: ``reader``'s conditions (its
    own, its block's, a Roster's ``iterateOver``) or its codeBlock's answer
    stores read the answers ``answers`` and the variables ``variables``,
    whose values wait for ``suppliers``, every one of them later in the
    file. ``feeders`` are the suppliers that neither answer a read nor bind
    a read variable, but feed what a binder of one reads; ``setters`` are
    those binders. Each tuple is in file order (variables by name)."""

    reader: str
    answers: tuple[str, ...]
    variables: tuple[str, ...]
    suppliers: tuple[str, ...]
    feeders: tuple[str, ...]
    setters: tuple[str, ...]


def file_order_conflicts(computed: AskingOrder) -> tuple[OrderConflict, ...]:
    """One ``OrderConflict`` per item that waits for an item later in the
    file, in file order of the reader. Its dependencies are resolved as
    ``AskingOrder.dependencies`` are, after the accumulator rule, so an accumulator's
    reads of its later writers are none. The reader's own codeBlock is left
    out (``_waited_for``'s ``own``): its conditions run before it, so what
    that codeBlock reads is a codeBlock read, which never blocks. A
    dependency on a name that is no item of the questionnaire is not one
    (``undefined_name`` reports it), and an edge inside a dependency cycle
    is left to the cycle's own finding. An acyclic questionnaire has none
    exactly when its dependency order is file order."""
    found = computed.census
    position = {item: index for index, item in enumerate(found.items)}
    component = strongly_connected_components(computed.dependencies)
    conflicts: list[OrderConflict] = []
    for reader in found.items:
        here = position[reader]
        cycle = component.get(reader)
        roots = found.graph.get(reader, ())
        waited = _waited_for(found, computed.accumulators, roots, here, position, own=reader)
        later = {
            dep
            for dep in waited
            if dep != reader
            and dep in position
            and position[dep] > here
            and (cycle is None or component.get(dep) != cycle)
        }
        if not later:
            continue
        reaching = [
            root
            for root in roots
            if _waited_for(found, computed.accumulators, (root,), here, position, own=reader) & later
        ]
        variables = sorted(r[len(VARIABLE):] for r in reaching if r.startswith(VARIABLE))
        direct = {r for r in reaching if not r.startswith(VARIABLE)}
        binders = {binder for variable in variables for binder in found.item_binders(variable) if binder != reader}
        feeders = later - direct - binders
        conflicts.append(
            OrderConflict(
                reader=reader,
                answers=tuple(sorted(direct, key=position.__getitem__)),
                variables=tuple(variables),
                suppliers=tuple(sorted(later, key=position.__getitem__)),
                feeders=tuple(sorted(feeders, key=position.__getitem__)),
                setters=tuple(sorted(binders, key=position.__getitem__)) if feeders else (),
            )
        )
    return tuple(conflicts)


#: Why the proposed order leaves a read early: asking its supplier first
#: would close a cycle.
GIVE_WAY_CYCLE = "cycle"
#: Why the proposed order leaves a read early: the reader's or the
#: supplier's codeBlock is not simple (``_simple_block``), so moving it could
#: change what it does.
GIVE_WAY_CODE = "code"
#: Why the proposed order leaves a read early: it would reorder two items
#: whose code shares a variable or an answer (``_coupled_pairs``).
GIVE_WAY_SHARED = "shared"
#: Why the proposed order leaves a read early: a codeBlock it would move
#: sets a name codeInit may leave unset (``_unsure_init``).
GIVE_WAY_INIT = "init"
#: Why the proposed order leaves a read early: the same codeBlock reads
#: something else that cannot be asked first, and a block is moved for all
#: its reads or none (``_try_group``).
GIVE_WAY_WITH = "with"
#: Why the proposed order leaves a read early: the reader and its source are
#: on a dependency cycle, which decides their order.
GIVE_WAY_ON_CYCLE = "on_cycle"
#: Why the proposed order leaves a read early: asking its source first would
#: move an item out of its block's run of items.
GIVE_WAY_BLOCK = "block"


def _try_edges(
    found: Census, dependencies: dict[str, set[str]], edges: Iterable[tuple[str, str]], base: list[str]
) -> dict[tuple[str, str], str]:
    """Add each ``(reader, supplier)`` soft edge to a copy of the asking
    order's ``dependencies`` that is safe to honour in the proposed order,
    and answer the others with why each gave way (the reason the
    ``code_reads_later`` warning names).

    The rule is a whitelist, not a list of known hazards (cross-model
    reviews found a new hazard in every list): an edge is honoured only when
    the reader's and the supplier's codeBlocks are both simple
    (no ``Census.unmovable`` entry), it closes no cycle, and the order it gives keeps
    every pair of items whose code shares a variable or an answer
    (``_coupled_pairs``) in the order ``base`` asks them, except the pairs an
    honoured edge reverses on purpose. A reader's edges go in all or none
    (``_try_group``).

    The edges that keep file order go first, then the others, each group in
    file order of the reader, then of the supplier; a group that gave way is
    tried again once the others are in, since they may have moved the items
    so it fits."""
    position = {item: index for index, item in enumerate(found.items)}
    place = {item: index for index, item in enumerate(base)}
    # Each coupled pair is held in the order ``base`` asks it, whichever way
    # the file has it.
    pairs = [((a, b) if place[a] < place[b] else (b, a), via) for a, b, via in _coupled_pairs(found)]
    groups: dict[str, list[tuple[str, str]]] = {}
    for reader, supplier in sorted(
        set(edges), key=lambda edge: (position[edge[1]] > position[edge[0]], position[edge[0]], position[edge[1]])
    ):
        groups.setdefault(reader, []).append((reader, supplier))
    pending = list(groups.values())
    honoured: set[tuple[str, str]] = set()
    while True:
        given: list[list[tuple[str, str]]] = []
        give_way: dict[tuple[str, str], str] = {}
        for group in pending:
            reasons = _try_group(found, dependencies, group, pairs, honoured)
            if reasons:
                given.append(group)
                give_way.update(reasons)
            else:
                honoured.update(group)
        if len(given) == len(pending):
            return give_way
        pending = given


def _try_group(
    found: Census,
    dependencies: dict[str, set[str]],
    group: list[tuple[str, str]],
    pairs: list[tuple[tuple[str, str], str]],
    honoured: set[tuple[str, str]],
) -> dict[tuple[str, str], str]:
    """Add every edge of one reader's ``group`` to ``dependencies``, or none:
    nothing when all went in, else each edge's reason: the edge that failed
    has its own, the others ``GIVE_WAY_WITH``. All or none, because a block
    asked after some of what it reads but before the rest reads a mix no
    order of the file gives (one answer given, another still ``None``)."""

    def failed(edge: tuple[str, str], why: str) -> dict[tuple[str, str], str]:
        return {other: (why if other == edge else GIVE_WAY_WITH) for other in group}

    reader = group[0][0]
    if reader in found.unmovable:
        return dict.fromkeys(group, found.unmovable[reader])
    for edge in group:
        if edge[1] in found.unmovable:
            return failed(edge, found.unmovable[edge[1]])
    added: list[tuple[str, str]] = []
    culprit: tuple[tuple[str, str], str] | None = None
    for reader, supplier in group:
        if supplier in dependencies.get(reader, ()):
            continue
        if _waits_for(dependencies, supplier, reader):
            culprit = ((reader, supplier), GIVE_WAY_CYCLE)
            break
        dependencies.setdefault(reader, set()).add(supplier)
        added.append((reader, supplier))
    if culprit is None:
        # The pair an edge reverses on purpose is its reader's read of the
        # supplier's answer against the item that gives it, this group's or
        # one already honoured; a variable the two share is still held.
        meant = set(group) | honoured
        held = [
            pair
            for pair, via in pairs
            if not any(via == supplier and set(pair) == {reader, supplier} for reader, supplier in meant)
        ]
        if held and _breaks_a_pair(found.items, dependencies, held):
            culprit = (group[0], GIVE_WAY_SHARED)
        elif not _keeps_blocks(found, dependencies):
            culprit = (group[0], GIVE_WAY_BLOCK)
    if culprit is None:
        return {}
    for reader, supplier in added:
        dependencies[reader].discard(supplier)
    edge, why = culprit
    return failed(edge, why) if why == GIVE_WAY_CYCLE else dict.fromkeys(group, why)


def _keeps_blocks(found: Census, dependencies: Mapping[str, Iterable[str]]) -> bool:
    """Whether the order of ``dependencies`` keeps every block's items in one
    run (``_contiguous``)."""
    order = stable_order(found.items, dependencies)
    return order is not None and _contiguous(found, order)


def _block_order(found: Census, dependencies: Mapping[str, Iterable[str]]) -> tuple[str, ...] | None:
    """The items with every block moved whole: the blocks in the stable
    order of what their items wait for in other blocks, and each block's
    items in the stable order of what they wait for inside it; ``None``
    when the blocks wait for each other in a cycle."""
    keys = {block: str(index) for index, block in enumerate(dict.fromkeys(found.blocks.get(i) for i in found.items))}
    members: dict[str, list[str]] = {key: [] for key in keys.values()}
    waits: dict[str, set[str]] = {key: set() for key in keys.values()}
    for item in found.items:
        key = keys[found.blocks.get(item)]
        members[key].append(item)
        waits[key].update(keys[found.blocks.get(dep)] for dep in dependencies.get(item, ()) if dep in found.blocks)
        waits[key].discard(key)
    order = stable_order(tuple(members), waits)
    if order is None:
        return None
    result: list[str] = []
    for key in order:
        inside = tuple(members[key])
        within = stable_order(inside, {item: set(dependencies.get(item, ())) & set(inside) for item in inside})
        if within is None:
            return None
        result.extend(within)
    return tuple(result)


def _contiguous(found: Census, order: Iterable[str]) -> bool:
    """Whether ``order`` keeps every block's items in one run, so the file
    can be rewritten in it without moving an item into another block (where
    it would take that block's conditions)."""
    seen: set[str | None] = set()
    previous: object = object()
    for item in order:
        block = found.blocks.get(item)
        if block != previous:
            if block in seen:
                return False
            seen.add(block)
            previous = block
    return True


def _coupled_pairs(found: Census) -> list[tuple[str, str, str]]:
    """``(earlier, later, via)`` in file order for every two items whose code
    shares a variable (at least one may bind it, the other binds or reads it
    in code) or an answer (one stores into it or is its item, the other
    stores into it, reads it in code or is its item): their relative order
    decides what each reads, so a codeBlock read may not swap them. ``via``
    is the ``var:`` node or the answer the two share."""
    position = {item: index for index, item in enumerate(found.items)}
    pairs: set[tuple[str, str, str]] = set()

    def couple(writers: set[str], others: set[str], via: str) -> None:
        participants = sorted(writers | others, key=position.__getitem__)
        for index, later in enumerate(participants):
            for earlier in participants[:index]:
                if earlier in writers or later in writers:
                    pairs.add((earlier, later, via))

    for variable in found.bindings:
        writers = set(found.item_binders(variable))
        readers = {item for item in found.items if VARIABLE + variable in found.code_reads.get(item, ())}
        couple(writers, readers, VARIABLE + variable)
    read_answers = {read for reads in found.code_reads.values() for read in reads if not read.startswith(VARIABLE)}
    for answer in read_answers | {answer for stored in found.stores.values() for answer in stored}:
        # Asking the item writes its answer, as a store into it does.
        writers = {item for item, stored in found.stores.items() if answer in stored}
        writers |= {answer} if answer in position else set()
        readers = {item for item in found.items if answer in found.code_reads.get(item, ())}
        couple(writers, readers, answer)
    return sorted(pairs, key=lambda pair: (position[pair[0]], position[pair[1]], pair[2]))


def _breaks_a_pair(
    items: tuple[str, ...], dependencies: Mapping[str, Iterable[str]], pairs: list[tuple[str, str]]
) -> bool:
    """Whether the order of ``dependencies`` asks some ``(earlier, later)``
    pair's ``later`` first."""
    order = stable_order(items, dependencies)
    if order is None:
        return True
    place = {item: index for index, item in enumerate(order)}
    return any(place[later] < place[earlier] for earlier, later in pairs)


@dataclass(frozen=True)
class SoftEdge:
    """A codeBlock read, which never orders anything: ``reader``'s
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
    """A codeBlock read written before its supplier: ``reader`` is written
    before ``suppliers`` (in file order), so its block reads
    ``name`` unanswered, or a variable's earlier value. ``conditions`` as on
    ``SoftEdge``, over every supplier."""

    reader: str
    name: str
    variable: bool
    suppliers: tuple[str, ...]
    conditions: tuple[str, ...]


@dataclass(frozen=True)
class ProposedOrder:
    """The order to rewrite the file in: one with no file-order conflict
    that also honours the codeBlock reads it safely can.

    ``order`` is the stable order of the dependencies plus the
    soft edges that fit, ``skipped`` the ``(reader, supplier)`` edges left
    out (``_try_edges``), and ``late_reads`` the codeBlock reads written
    before their supplier. ``written`` is the file order the proposal is
    measured against, and ``clears`` whether an author can adopt ``order``:
    it reorders distinct items, keeps every block in one run, and the file
    rewritten in it has no file-order conflict (``file_order_conflicts``). A cyclic
    questionnaire gets no proposal (``order`` is ``written``): no order
    satisfies a cycle. Nothing at runtime reads it: the file is asked in the
    order it is written, so an author who writes it in this order gets it
    asked so.
    """

    order: tuple[str, ...]
    written: tuple[str, ...]
    late_reads: tuple[LateRead, ...]
    skipped: frozenset[tuple[str, str]]
    #: Why each skipped edge gave way (``GIVE_WAY_CYCLE``, ``GIVE_WAY_CODE``,
    #: ``GIVE_WAY_SHARED``).
    give_way: Mapping[tuple[str, str], str]
    clears: bool

    @property
    def differs(self) -> bool:
        return self.order != self.written

    @property
    def advice(self) -> list[str] | None:
        """The order as the validation answer's ``proposed_order``, or
        ``None`` when it is file order or adopting it would not clear every
        file-order conflict (the key is then left out)."""
        return list(self.order) if self.differs and self.clears else None


def running_sums(found: Census, accumulators: frozenset[str]) -> set[str]:
    """The variables a codeBlock accumulates into, outside the D91 rule
    (``accumulators``): one some item's codeBlock adds to in place
    (``x += …``) or binds from its own value (``x = x + …``). A read of one
    is of the sum so far."""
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
    ) - accumulators


def soft_edges(found: Census, accumulators: frozenset[str]) -> list[SoftEdge]:
    """Every codeBlock read as an edge from its reader to a supplier, in file
    order of the reader, then of the supplier: an answer read waits for its
    item, a variable read for every item that may bind the variable. An
    accumulator's reads are left out: its participants keep file order on
    purpose (D91), so its own reads are neither a finding nor a reason to
    move an item. A variable some codeBlock accumulates into (it reads the
    variable while binding it, a running sum) is read in file order too: a
    read of it waits only for the binders before it in the file. It needs
    only the census and its ``accumulators``."""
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
        if variable in accumulators:
            continue
        for context, reads_of in bound:
            for read in reads_of:
                bound_from.setdefault((context, read), set()).add(variable)
                if read.startswith(VARIABLE) and context != CODE_INIT:
                    derived.setdefault(read[len(VARIABLE):], set()).add(variable)
    accumulating = running_sums(found, accumulators)
    edges: list[SoftEdge] = []
    for reader in found.items:
        reads = found.code_reads.get(reader, frozenset())
        for read in sorted(reads):
            variable = read.startswith(VARIABLE)
            name = read[len(VARIABLE):] if variable else read
            if variable and name in accumulators:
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


def _proposal(computed: AskingOrder, base: tuple[str, ...]) -> tuple[list[str], dict[tuple[str, str], str]]:
    """The dependencies of the acyclic ``computed`` plus each soft edge
    ``_try_edges`` honours over them, ordered; and why each other edge was
    skipped. ``base`` is its dependency order. Every honoured edge closes no
    cycle, so the order always exists."""
    found = computed.census
    edges = soft_edges(found, computed.accumulators)
    dependencies = {item: set(deps) for item, deps in computed.dependencies.items()}
    wanted = [(edge.reader, edge.supplier) for edge in edges if edge.supplier not in dependencies.get(edge.reader, ())]
    skipped = _try_edges(found, dependencies, wanted, list(base)) if wanted else {}
    order = stable_order(found.items, dependencies)
    if order is None:
        raise AssertionError("an honoured soft edge closed a cycle")
    return order, skipped


def _rewritten(found: Census, order: Iterable[str]) -> Census:
    """``found`` as the census of the same questionnaire with its items
    written in ``order``: only the file positions move."""
    items = tuple(order)
    position = {item: index for index, item in enumerate(items)}
    bindings = {
        variable: tuple(sorted(bound, key=lambda entry: -1 if entry[0] == CODE_INIT else position[entry[0]]))
        for variable, bound in found.bindings.items()
    }
    return replace(found, items=items, bindings=bindings)


#: Why a read stays early in the proposed order: every order that asks its
#: supplier first is asked otherwise once the file is rewritten in it.
GIVE_WAY_UNSTABLE = "unstable"


#: Why a read stays early when the questionnaire has a dependency cycle:
#: no order is proposed until the cycle is broken.
GIVE_WAY_CYCLIC = "cyclic"


def proposed_order(computed: AskingOrder) -> ProposedOrder:
    """The proposed order of ``computed``'s questionnaire (``ProposedOrder``):
    the dependencies plus each soft edge ``_try_edges`` honours over them.
    The proposal is advice to rewrite the file, so it is checked by
    rewriting: the census with its items in the proposed order must have
    that order as its own dependency order and propose it again. A proposal
    that is not is replaced by the order that rewrite gives or proposes, a
    few times at most; if none holds, the proposal is the dependency order,
    which keeps every hard edge, and the skipped reads say so
    (``GIVE_WAY_UNSTABLE``). The check compares dependency orders, never
    file order: the rewritten file is asked in its own file order whatever
    it waits for. A cyclic questionnaire gets none: a late read
    on the cycle gives way to it (``GIVE_WAY_ON_CYCLE``), every other one to
    the cycle being there at all (``GIVE_WAY_CYCLIC``)."""
    found = computed.census
    edges = soft_edges(found, computed.accumulators)
    # The census of the file rewritten in the proposal, once the check by
    # rewriting has built it.
    converged: AskingOrder | None = None
    if computed.has_cycles:
        candidate = found.items
        component = strongly_connected_components(computed.dependencies)
        skipped = {
            (edge.reader, edge.supplier): (
                GIVE_WAY_ON_CYCLE
                if edge.reader in component and component.get(edge.supplier) == component[edge.reader]
                else GIVE_WAY_CYCLIC
            )
            for edge in edges
        }
    else:
        base = computed.dependency_order
        if base is None:
            raise AssertionError("an acyclic questionnaire has no dependency order")
        order, skipped = _proposal(computed, base)
        candidate = tuple(order)
        for _ in range(4):
            if candidate == base:
                break
            adopted = _ordered(_rewritten(found, candidate))
            if adopted.dependency_order is None:
                # Rewritten, the file waits in a cycle: no proposal holds.
                candidate = base
                break
            again, _ = _proposal(adopted, adopted.dependency_order)
            if adopted.dependency_order == candidate and tuple(again) == candidate:
                converged = adopted
                break
            # Follow the rewrite: its dependency order, or, when that is the
            # candidate itself, what it proposes in turn.
            candidate = adopted.dependency_order if adopted.dependency_order != candidate else tuple(again)
        else:
            candidate = base
        if candidate == base and tuple(order) != base:
            skipped = {
                **{(edge.reader, edge.supplier): GIVE_WAY_UNSTABLE for edge in edges},
                **skipped,
            }
    if not computed.has_cycles and not _contiguous(found, candidate):
        # An order that interleaves two blocks cannot be written; the blocks
        # moved whole, each ordered within, can be when that clears.
        whole = _block_order(found, computed.dependencies)
        if whole is not None:
            candidate = whole
    # Only the reads the final proposal still leaves early keep a reason.
    final = {item: index for index, item in enumerate(candidate)}
    skipped = {edge: why for edge, why in skipped.items() if final[edge[1]] > final[edge[0]]}
    if candidate == found.items:
        rewritten = computed
    elif converged is not None and converged.dependency_order == candidate:
        rewritten = converged
    else:
        rewritten = _ordered(_rewritten(found, candidate))
    # Advice an author can adopt: a complete reordering of distinct items
    # that keeps every block in one run and leaves no file-order conflict.
    clears = (
        not computed.has_cycles
        and len(set(found.items)) == len(found.items) == len(candidate)
        and _contiguous(found, candidate)
        and not file_order_conflicts(rewritten)
    )
    place = {item: index for index, item in enumerate(found.items)}
    late: dict[tuple[str, str, bool], list[SoftEdge]] = {}
    for edge in edges:
        if place[edge.supplier] > place[edge.reader]:
            late.setdefault((edge.reader, edge.name, edge.variable), []).append(edge)
    return ProposedOrder(
        order=candidate,
        written=found.items,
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
        give_way=skipped,
        clears=clears,
    )

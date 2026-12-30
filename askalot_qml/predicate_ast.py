"""
AST shape primitives for reading a QML predicate, shared by the runtime and
the validator.

Two layers have to agree about what a predicate says about an item's outcome:
the ``none_unsafe_reference`` lint tells an author which ``None`` guard to
write, and ``FlowProcessor`` has to honour that same guard when an item was
left unanswered (#1023). Defining "reads ``X.outcome``" and "tests ``X.outcome``
against ``None``" once is what keeps the advice and the engine from drifting.

They also have to agree about what a fold means (#3004). ``parse_condition``
unfolds ``sum([...])``, ``all([...])``, ``any([...])`` and
``len(set([...])) == N`` over listed values, or over a list comprehension on
``range()``, into the cell-by-cell rule they stand for. The interview evaluates
that tree and the validator proves it, so no verdict rests on a difference
between ``all([A, B])``, which evaluates every element, and ``A and B``, which
stops at the first false one.
"""

from __future__ import annotations

import ast
import math
import operator
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from itertools import combinations
from typing import Any, NamedTuple

#: Operators that TEST for None rather than raising on it. An operand compared
#: with a None literal under one of these is the author's own acknowledgement
#: that the item may have no answer.
NONE_TEST_OPS = (ast.Is, ast.IsNot, ast.Eq, ast.NotEq)


def outcome_ref_name(node: ast.AST) -> str | None:
    """The base name X iff ``node`` is exactly ``X.outcome``; else None."""
    if (
        isinstance(node, ast.Attribute)
        and node.attr == "outcome"
        and isinstance(node.value, ast.Name)
    ):
        return node.value.id
    return None


def is_none_literal(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def none_tested_outcomes(tree: ast.AST) -> set[str]:
    """Items whose ``.outcome`` the tree compares directly with ``None``.

    Walked operator by operator along a chained comparison, so only the
    operand adjacent to the ``None`` under an ``is`` / ``is not`` / ``==`` /
    ``!=`` counts — ``a.outcome == b.outcome == None`` guards ``b`` alone.
    """
    return _none_tested(tree, outcome_ref_name)


def none_tested_names(tree: ast.AST) -> set[str]:
    """Bare names (variables) the tree compares directly with ``None`` —
    ``none_tested_outcomes``' rule applied to ``v`` instead of ``X.outcome``."""
    return _none_tested(tree, lambda node: node.id if isinstance(node, ast.Name) else None)


def _none_tested(tree: ast.AST, ref: Callable[[ast.AST], str | None]) -> set[str]:
    return {owner for probe in none_test_operands(tree) if (owner := ref(probe))}


def none_test_operands(tree: ast.AST) -> list[ast.AST]:
    """Every operand the tree compares directly with a ``None`` literal under
    ``is`` / ``is not`` / ``==`` / ``!=``, either side, operator by operator."""
    operands: list[ast.AST] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        chain = [node.left, *node.comparators]
        for index, op in enumerate(node.ops):
            if not isinstance(op, NONE_TEST_OPS):
                continue
            left, right = chain[index], chain[index + 1]
            for probe, other in ((left, right), (right, left)):
                if is_none_literal(other):
                    operands.append(probe)
    return operands


def none_test_of(node: ast.AST) -> tuple[str, bool] | None:
    """``(X, tests_answered)`` iff ``node`` is a one-operator None test on
    ``X.outcome`` (``is not None`` / ``!= None`` test that X is answered)."""
    if not (isinstance(node, ast.Compare) and len(node.ops) == 1):
        return None
    op = node.ops[0]
    if not isinstance(op, NONE_TEST_OPS):
        return None
    left, right = node.left, node.comparators[0]
    if is_none_literal(left):
        left, right = right, left
    name = outcome_ref_name(left)
    if name is None or not is_none_literal(right):
        return None
    return name, isinstance(op, (ast.IsNot, ast.NotEq))


def none_guarded_outcomes(tree: ast.AST) -> set[str]:
    """Items whose None test in ``tree`` is the guard of every other read the
    predicate makes.

    X qualifies when it has a one-operator None test and each other
    ``X.outcome`` read, and each variable read (a variable may hold X's
    value: ``v = X.outcome``), sits in a later operand of an ``and`` that holds
    ``X is not None`` or of an ``or`` that holds ``X is None``, so Python
    reaches the read only while X is answered. A read anywhere else (before
    the test, or under ``X is None and …``) may read an unanswered X.
    """
    tested = {found[0] for node in ast.walk(tree) if (found := none_test_of(node)) is not None}
    if not tested:
        return set()

    parents: dict[int, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[id(child)] = node
    test_operands = {
        id(operand)
        for node in ast.walk(tree)
        if none_test_of(node) is not None
        for operand in (node.left, *node.comparators)
    }

    def guarded(read: ast.AST, name: str) -> bool:
        child, parent = read, parents.get(id(read))
        while parent is not None:
            if isinstance(parent, ast.BoolOp):
                wanted = isinstance(parent.op, ast.And)
                index = next(i for i, value in enumerate(parent.values) if value is child)
                if any(
                    none_test_of(value) == (name, wanted) for value in parent.values[:index]
                ):
                    return True
            child, parent = parent, parents.get(id(parent))
        return False

    def is_variable_read(node: ast.AST) -> bool:
        if not (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)):
            return False
        parent = parents.get(id(node))
        # ``X.outcome`` / ``math.floor`` bases and called names are not values.
        if isinstance(parent, ast.Attribute) or (isinstance(parent, ast.Call) and parent.func is node):
            return False
        return True

    qualified = set(tested)
    for node in ast.walk(tree):
        if id(node) in test_operands:
            continue
        owner = outcome_ref_name(node)
        readers = {owner} & tested if owner else (tested if is_variable_read(node) else set())
        for name in readers:
            if not guarded(node, name):
                qualified.discard(name)
    return qualified


def name_reads(tree: ast.AST) -> set[str]:
    """Every bare name the tree loads — variables, and item ids used as ``X.outcome`` bases."""
    return {
        node.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    }


def surely_read_names(tree: ast.AST) -> set[str]:
    """The bare names Python loads whenever it evaluates *tree*: not one a
    short-circuit, a ternary, a comprehension, a ``lambda`` or the body of a
    compound statement may leave out."""
    if isinstance(tree, ast.Name):
        return {tree.id} if isinstance(tree.ctx, ast.Load) else set()
    parts: list[ast.AST]
    match tree:
        case ast.BoolOp():
            parts = [tree.values[0]]
        case ast.IfExp() | ast.If() | ast.While() | ast.Assert():
            parts = [tree.test]
        case ast.Compare():
            parts = [tree.left, tree.comparators[0]]
        case ast.ListComp() | ast.SetComp() | ast.DictComp() | ast.GeneratorExp():
            parts = [tree.generators[0].iter]
        case ast.For():
            parts = [tree.iter]
        case ast.Match():
            parts = [tree.subject]
        case ast.AnnAssign():
            parts = [] if tree.value is None else [tree.value]
        case ast.Lambda() | ast.FunctionDef() | ast.With() | ast.Try() | ast.TryStar():
            parts = []
        case _:
            parts = list(ast.iter_child_nodes(tree))
    return {name for part in parts for name in surely_read_names(part)}


def outcome_reads(tree: ast.AST) -> set[str]:
    """Every item whose ``.outcome`` the tree reads."""
    return {name for node in ast.walk(tree) if (name := outcome_ref_name(node))}


#: The most values one condition's folds may unfold to, and one codeBlock
#: ``sum()`` over a comprehension may unroll to (#2765): the steps of every
#: ``range()`` taken, plus the pairs of a ``len(set([...])) == N``. A longer fold
#: stays a call, which the validator reports and the interview evaluates as written.
MAX_UNFOLDED_VALUES = 1000

#: The declared list of an item each kind exposes to a condition (``ItemProxy``),
#: whose length a ``range()`` bound may name: ``range(len(m.rows))``.
_DECLARED_LISTS = {"MatrixQuestion": ("rows", "columns"), "QuestionGroup": ("questions",)}

_FOLDS = frozenset({"sum", "all", "any", "len"})

#: The built-ins an unfolded fold calls: a loop variable of the same name hides one.
_BUILTINS = _FOLDS | {"set", "range"}

#: Nodes that open a scope of their own or bind a name in one: a loop variable
#: is not substituted through them, so a fold holding one is not unfolded.
_SCOPES = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.Lambda, ast.NamedExpr)


class Condition(NamedTuple):
    """A parsed condition: its unfolded ``tree``, and whether a fold in it is
    longer than ``MAX_UNFOLDED_VALUES`` (the tree is then as written)."""

    tree: ast.Expression
    too_long: bool


def declared_lengths(items: Iterable[Mapping[str, Any]]) -> dict[tuple[str, str], int]:
    """``(item id, list name) -> length`` of the rows, columns and questions
    the items declare."""
    return {
        (item["id"], name): len(declared)
        for item in items
        if item.get("id")
        for name in _DECLARED_LISTS.get(item.get("kind") or "", ())
        if isinstance(declared := item.get(name) or [], (list, tuple))
    }


def parse_condition(
    source: str, lengths: Mapping[tuple[str, str], int], *, truth: bool = True
) -> Condition:
    """``source`` parsed, with every fold in it that can be unfolded written out.
    ``truth=False`` is for an expression whose value counts, a Roster's
    ``iterateOver``.

    ``lengths`` is ``declared_lengths`` of the questionnaire's items. A fold
    is unfolded when it takes one listed value (a list, a tuple or a list
    comprehension) and each ``for`` binds one name over a ``range()`` whose
    bounds, like every ``if``, read only whole numbers, outer loop variables and
    declared lengths. ``all`` and ``any`` are unfolded only where their truth is
    what counts, since ``and`` returns an operand; ``len(set([...])) == N`` only
    where N is the number of values listed and no value calls anything, since a
    value is read once per pair. A name codeInit or a codeBlock binds hides no
    built-in here: a fold is syntax, for the interview and the validator alike. Anything else stays the call it is.
    Every node of an unfolded part is new: the static builder keys tables by node.

    Raises ``SyntaxError`` when ``source`` does not parse.
    """
    tree = ast.parse(source, mode="eval")
    if not any(
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FOLDS
        for node in ast.walk(tree)
    ):
        return Condition(tree, False)
    try:
        body = _Unfolder(lengths).visit(tree.body, {}, truth=truth)
    except _TooLong:
        return Condition(tree, True)
    return Condition(ast.fix_missing_locations(ast.Expression(body)), False)


def range_steps(bounds: Sequence[int]) -> int:
    """How many whole numbers ``range()`` of one or two bounds takes: ``len()``
    of it raises past the machine's word size."""
    start, stop = (0, *bounds)[-2:]
    return max(0, stop - start)


class _TooLong(Exception):
    """The condition's folds hold more than ``MAX_UNFOLDED_VALUES`` values."""


class _Stays(Exception):
    """A fold holds something that cannot be unfolded, so it stays a call."""


class _Unfolder:
    """One condition's rewrite. ``env`` holds the loop variables' values and
    ``truth`` says that only the truth of the node counts where it stands."""

    def __init__(self, lengths: Mapping[tuple[str, str], int]) -> None:
        self._lengths = lengths
        self._values = 0

    def visit(self, node: ast.AST, env: dict[str, int], *, truth: bool = False) -> Any:
        if isinstance(node, ast.Name):
            return _int_node(env[node.id], node) if node.id in env else ast.copy_location(ast.Name(node.id, node.ctx), node)
        if env and isinstance(node, (ast.BinOp, ast.UnaryOp)):
            value = self._constant(node, env)
            if type(value) is int:
                return _int_node(value, node)  # an index such as ``k + 1``
        if isinstance(node, ast.Call):
            return self._call(node, env, truth)
        if isinstance(node, _SCOPES):
            if env:
                raise _Stays
            return node
        if isinstance(node, ast.Compare) and (listed := _set_length_operand(node)) is not None:
            try:
                return self._distinct(node, listed, env)
            except _Stays:
                if env:
                    raise
                return node
        if isinstance(node, ast.BoolOp):
            values = [self.visit(value, env, truth=truth) for value in node.values]
            return ast.copy_location(ast.BoolOp(node.op, values), node)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return ast.copy_location(ast.UnaryOp(node.op, self.visit(node.operand, env, truth=True)), node)
        if isinstance(node, ast.IfExp):
            test = self.visit(node.test, env, truth=True)
            branches = [self.visit(branch, env, truth=truth) for branch in (node.body, node.orelse)]
            return ast.copy_location(ast.IfExp(test, *branches), node)
        fields = {
            name: [self.visit(part, env) if isinstance(part, ast.AST) else part for part in value]
            if isinstance(value, list)
            else self.visit(value, env)
            if isinstance(value, ast.AST)
            else value
            for name, value in ast.iter_fields(node)
        }
        return ast.copy_location(type(node)(**fields), node)

    def _call(self, node: ast.Call, env: dict[str, int], truth: bool) -> ast.AST:
        if not _BUILTINS.isdisjoint(env):
            raise _Stays  # a loop variable hides the built-in a call may name
        name = node.func.id if isinstance(node.func, ast.Name) else None
        if name == "len" and env and (length := self._constant(node, env)) is not None:
            return _int_node(length, node)
        try:
            if len(node.args) != 1 or node.keywords or not (name == "sum" or (truth and name in ("all", "any"))):
                raise _Stays
            elements = [self.visit(part, scope, truth=name != "sum") for part, scope in self._elements(node.args[0], env)]
        except _Stays:
            # Inside another fold the loop variables it reads would be lost.
            if env:
                raise
            return node
        if name == "sum":
            return self._total(elements, node)
        if not elements:
            return _verdict(name == "all", node)
        if len(elements) == 1:
            return elements[0]
        return ast.copy_location(ast.BoolOp(ast.And() if name == "all" else ast.Or(), elements), node)

    @staticmethod
    def _total(elements: list[ast.expr], node: ast.AST) -> ast.AST:
        """``0 + a + b + ...``, as ``sum()`` computes it: the 0 makes one empty
        answer raise and refuses text. Paired up rather than chained, so a long
        sum does not nest as deep as it is long."""
        terms: list[ast.expr] = [_int_node(0, node), *elements]
        while len(terms) > 1:
            terms = [
                ast.copy_location(ast.BinOp(pair[0], ast.Add(), pair[1]), node) if len(pair) == 2 else pair[0]
                for pair in (terms[i : i + 2] for i in range(0, len(terms), 2))
            ]
        return terms[0]

    def _distinct(self, node: ast.Compare, listed: ast.AST, env: dict[str, int]) -> ast.AST:
        """``len(set([a, b, c])) == 3`` as ``a != b and a != c and b != c``. An
        empty answer counts as a value in both. One value or none has no pair to
        read, so it stays a call, as does a count other than the values listed."""
        if not _BUILTINS.isdisjoint(env):
            raise _Stays
        elements = list(self._elements(listed, env))
        if len(elements) < 2 or self._constant(node.comparators[0], env) != len(elements):
            raise _Stays
        self._count(math.comb(len(elements), 2))
        if any(isinstance(part, ast.Call) for element in elements for part in ast.walk(self.visit(*element))):
            raise _Stays
        pairs = [
            ast.copy_location(ast.Compare(self.visit(*left), [ast.NotEq()], [self.visit(*right)]), node)
            for left, right in combinations(elements, 2)
        ]
        return pairs[0] if len(pairs) == 1 else ast.copy_location(ast.BoolOp(ast.And(), pairs), node)

    def _elements(self, node: ast.AST, env: dict[str, int]) -> Iterator[tuple[ast.expr, dict[str, int]]]:
        """Each listed value, with the loop variables it is read under."""
        if isinstance(node, (ast.List, ast.Tuple)):
            for element in node.elts:
                if isinstance(element, ast.Starred):
                    raise _Stays
                self._count(1)
                yield element, env
        elif isinstance(node, ast.ListComp):
            for scope in self._scopes(node.generators, env):
                yield node.elt, scope
        else:
            raise _Stays

    def _scopes(self, generators: list[ast.comprehension], env: dict[str, int]) -> Iterator[dict[str, int]]:
        if not generators:
            yield env
            return
        head, *rest = generators
        source = head.iter
        if (
            not _BUILTINS.isdisjoint(env)
            or head.is_async
            or not isinstance(head.target, ast.Name)
            or not (isinstance(source, ast.Call) and isinstance(source.func, ast.Name) and source.func.id == "range")
            or source.keywords
            or not 1 <= len(source.args) <= 3
        ):
            raise _Stays
        bounds = [self._constant(argument, env) for argument in source.args]
        if any(type(bound) is not int for bound in bounds) or (len(bounds) == 3 and bounds[2] == 0):
            raise _Stays
        for value in range(*bounds):  # type: ignore[arg-type]
            self._count(1)
            scope = {**env, head.target.id: value}
            kept = [self._constant(test, scope) for test in head.ifs]
            if None in kept:
                raise _Stays
            if all(kept):
                yield from self._scopes(rest, scope)

    def _count(self, values: int) -> None:
        self._values += values
        if self._values > MAX_UNFOLDED_VALUES:
            raise _TooLong

    def _constant(self, node: ast.AST, env: dict[str, int]) -> int | None:
        """What a loop bound, a filter or an index is before the interview:
        whole numbers, loop variables, declared lengths, and arithmetic,
        comparisons and ``and`` / ``or`` / ``not`` over them; else None."""
        if isinstance(node, ast.Constant):
            return node.value if type(node.value) is int else None
        if isinstance(node, ast.Name):
            return env.get(node.id)
        if isinstance(node, ast.Call):
            argument = node.args[0] if len(node.args) == 1 and not node.keywords else None
            if (
                isinstance(node.func, ast.Name)
                and node.func.id == "len"
                and "len" not in env
                and isinstance(argument, ast.Attribute)
                and isinstance(argument.value, ast.Name)
                and argument.value.id not in env
            ):
                return self._lengths.get((argument.value.id, argument.attr))
            return None
        if isinstance(node, ast.UnaryOp):
            return _applied(_CONSTANT_UNARY.get(type(node.op)), [self._constant(node.operand, env)])
        if isinstance(node, ast.BinOp):
            values = [self._constant(node.left, env), self._constant(node.right, env)]
            if isinstance(node.op, (ast.FloorDiv, ast.Mod)) and values[1] == 0:
                return None
            return _applied(_CONSTANT_BINARY.get(type(node.op)), values)
        if isinstance(node, ast.BoolOp):
            stops = isinstance(node.op, ast.Or)  # the truth that ends the walk, as Python returns an operand
            return _applied(
                lambda *parts: next((part for part in parts[:-1] if bool(part) is stops), parts[-1]),
                [self._constant(value, env) for value in node.values],
            )
        if isinstance(node, ast.Compare):
            chain = [self._constant(operand, env) for operand in (node.left, *node.comparators)]
            clauses = [
                _applied(_CONSTANT_COMPARE.get(type(op)), chain[index : index + 2]) for index, op in enumerate(node.ops)
            ]
            return _applied(lambda *parts: all(parts), clauses)
        return None


def _applied(operation: Callable[..., int] | None, values: list[int | None]) -> int | None:
    """``operation`` on ``values``; None when it or one of them is not known."""
    return None if operation is None or None in values else operation(*values)

_CONSTANT_UNARY: dict[type[ast.unaryop], Callable[[Any], int]] = {ast.USub: operator.neg, ast.UAdd: operator.pos, ast.Not: operator.not_}
_CONSTANT_BINARY: dict[type[ast.operator], Callable[[Any, Any], int]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}
_CONSTANT_COMPARE: dict[type[ast.cmpop], Callable[[Any, Any], bool]] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}


def _set_length_operand(node: ast.Compare) -> ast.AST | None:
    """The ``xs`` of ``len(set(xs)) == N``, else None."""
    outer = node.left
    if not (len(node.ops) == 1 and isinstance(node.ops[0], ast.Eq)):
        return None
    for name in ("len", "set"):
        if not (
            isinstance(outer, ast.Call)
            and isinstance(outer.func, ast.Name)
            and outer.func.id == name
            and len(outer.args) == 1
            and not outer.keywords
        ):
            return None
        outer = outer.args[0]
    return outer


def _int_node(value: int, at: ast.AST) -> ast.expr:
    """The literal ``value`` as Python parses it: a negative one is negated."""
    literal = ast.copy_location(ast.Constant(abs(int(value))), at)
    return literal if value >= 0 else ast.copy_location(ast.UnaryOp(ast.USub(), literal), at)


def _verdict(value: bool, at: ast.AST) -> ast.expr:
    """``0 == 0`` or ``0 == 1``: a truth the condition grammar holds, which has
    no boolean literal."""
    return ast.copy_location(ast.Compare(_int_node(0, at), [ast.Eq()], [_int_node(0 if value else 1, at)]), at)


def definitely_assigned(statements: list[ast.stmt]) -> set[str]:
    """Names every path through *statements* assigns (#1024).

    Classic definite assignment over the shapes a codeBlock uses: an
    assignment binds its targets, an ``if`` binds what BOTH branches bind, a
    loop binds nothing (its body may not run), and ``with`` / ``try`` bind what
    their body binds. Anything else binds nothing.
    """
    bound: set[str] = set()
    for st in statements:
        if isinstance(st, (ast.Assign, ast.AugAssign)) or (
            isinstance(st, ast.AnnAssign) and st.value is not None
        ):
            targets = st.targets if isinstance(st, ast.Assign) else [st.target]
            for target in targets:
                bound |= {
                    n.id
                    for n in ast.walk(target)
                    if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
                }
        elif isinstance(st, ast.If):
            bound |= definitely_assigned(st.body) & definitely_assigned(st.orelse)
        elif isinstance(st, (ast.With, ast.Try)):
            bound |= definitely_assigned(st.body)
    return bound


def certainly_binds(tree: ast.Module, name: str, answered: str | None, numbers: Collection[str]) -> bool:
    """Whether a codeBlock certainly binds *name*: every statement is a plain
    assignment that cannot raise, so none stops the block. A value is an
    integer, a whole answer as it stands (a ``None`` too), an end of the
    ``answered`` item's Range, or a sum, difference or product of integers and
    the ``answered`` item's answer when that is a number (``numbers``). Any
    other answer in arithmetic may be missing; ``answered`` is ``None`` when
    the block's own item may have been left blank."""

    def is_number(node: ast.expr) -> bool:
        if isinstance(node, ast.BinOp):
            return isinstance(node.op, (ast.Add, ast.Sub, ast.Mult)) and is_number(node.left) and is_number(node.right)
        if isinstance(node, ast.Constant):
            return type(node.value) is int
        return answered in numbers and outcome_ref_name(node) == answered

    def cannot_raise(node: ast.expr) -> bool:
        if isinstance(node, ast.Attribute) and node.attr in ("low", "high"):
            return answered is not None and outcome_ref_name(node.value) == answered
        return outcome_ref_name(node) is not None or is_number(node)

    return name in definitely_assigned(tree.body) and all(
        isinstance(st, ast.Assign)
        and all(isinstance(target, ast.Name) for target in st.targets)
        and cannot_raise(st.value)
        for st in tree.body
    )

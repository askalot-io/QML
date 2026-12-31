"""
StaticBuilder - Z3-Driven Static Analysis for QML Questionnaires

This module provides Static Single Assignment (SSA) versioning and Z3 constraint
generation for questionnaire analysis. It builds formal models from preconditions,
postconditions, and code blocks to enable verification.

Moved from processor/ to z3/ as it belongs with other Z3 constraint solving utilities.
"""

import ast
import copy
import functools
import itertools
import logging
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass, replace
from typing import Any, Literal

from z3 import (
    Z3_OP_UNINTERPRETED,
    And,
    Bool,
    BoolRef,
    BoolVal,
    Context,
    ExprRef,
    If,
    Implies,
    Int,
    IntVal,
    Not,
    Or,
    Solver,
    Sum,
    is_bool,
    is_const,
    is_false,
    is_true,
    substitute,
    unknown,
    unsat,
)

from askalot_qml.instrumentation import profile_block
from askalot_qml.models.qml_state import QMLState
from askalot_qml.predicate_ast import (
    NONE_TEST_OPS,
    Condition,
    declared_lengths,
    is_none_literal,
    name_reads,
    none_guarded_outcomes,
    none_test_of,
    none_test_operands,
    none_tested_names,
    none_tested_outcomes,
    outcome_reads,
    outcome_ref_name,
    parse_condition,
    surely_read_names,
    unbound_reads,
)
from askalot_qml.z3.grammar import (
    FOLD_TOO_LONG,
    NONE_VALUE,
    TUPLE_UNPACKING,
    WALRUS,
    exponent_values,
    outside_code_grammar,
    outside_grammar,
    power_base,
)
from askalot_qml.z3.solver_budget import (
    WITHHELD_LOWERING,
    WITHHELD_ORDER_UNCHECKED,
    WITHHELD_READS_AHEAD,
    SolverBudget,
    pushed,
)

#: The prefix of the Bool a None test mints per predicate (``_lower_none_test``):
#: ``answered@{item_id}#{n}``; ``StaticBuilder.answered_mint`` says what each was minted for.
ANSWERED_PREFIX = "answered@"


#: How a condition inside the verified grammar that did not lower, and that no
#: specific cause names, is reported (``StaticBuilder._record_unlowered``).
UNMODELLED_FORM = "a form the static validator could not model"

#: Builtins that answer a whole number or raise, whatever they are given
#: (``StaticBuilder._value_kind``).
_NUMERIC_CALLS = frozenset({"abs", "bool", "int", "len", "round", "sum"})

#: How an ``inexact_condition`` warning names a value the model does not
#: verify where no construct outside the code grammar names it
#: (``grammar.outside_code_grammar``): a name no code assigns, a variable a
#: store goes into, an answer codeInit stores, a value of the grammar the
#: model could not lower.
_UNASSIGNED_NAME = "a name no codeInit or codeBlock assigns"
_CONTAINER_VALUE = "a container or an object"
_INIT_STORE = "a value codeInit stores"
_SCOPED_STORE = "a codeBlock's store into an answer of a Roster or a capped Group"
_UNHELD_VALUE = "an expression the static model does not hold"

#: The longest whole-number literal the model holds (``StaticBuilder._ast_to_z3``).
_MAX_LITERAL_BITS = 4096
_COMMENT_ANSWER = "a Comment's answer, which is never given"
_MAYBE_UNBOUND = "a name that may not be bound where it is read"

#: What a stored value may be (``StaticBuilder._value_kind``), widest last: a
#: whole number, that or ``None``, or anything else (text, a list, an item, a
#: function).
_NUMBER, _MAYBE_NONE, _NO_NUMBER = 0, 1, 2


def _int_literal(node: ast.AST) -> int | None:
    """The value of an integer literal (not a bool), else ``None``."""
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    return None


def _whole_literal(node: ast.AST) -> bool:
    """Whether ``node`` is a whole-number literal, a negated one included."""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        node = node.operand
    return _int_literal(node) is not None


def _z3_division_agrees(op: ast.operator, divisor: ast.AST) -> bool:
    """Whether Z3's Int reading of ``op`` agrees with Python's (#1767).

    Python's ``//`` / ``%`` floor toward the divisor's sign while Z3's div /
    mod are Euclidean (``1 // -2`` is -1 in Python, 0 in Z3); the two agree
    only for a positive divisor, so they lower only by a positive integer
    literal. ``/`` never lowers: the loader refuses it (#1813), and a model
    built without the loader reports it as a gap rather than reading it as
    Int division. Every other operator is no division and agrees.
    """
    if isinstance(op, ast.Div):
        return False
    if isinstance(op, (ast.FloorDiv, ast.Mod)):
        value = _int_literal(divisor)
        return value is not None and value > 0
    return True



def _masked(value: ExprRef, mask: int) -> ExprRef:
    """``value & mask`` for a non-negative ``mask``, as linear arithmetic
    (#2037): the sum over the mask's set bits ``j`` of
    ``((value / 2**j) % 2) * 2**j``. Z3's div / mod by a positive literal
    floor as Python does, so each term reads the bit Python's two's-complement
    ``&`` reads, also for a negative ``value``."""
    weights = [1 << j for j in range(mask.bit_length()) if mask >> j & 1]
    return Sum([((value / w) % 2) * w for w in weights]) if weights else IntVal(0, value.ctx)


def _gated_write(
    current: ExprRef, value: ExprRef | None, before: ExprRef | None, ran: BoolRef
) -> list[BoolRef]:
    """One codeBlock write of SSA version ``current`` as the walk sees it
    (#1994): ``value`` where the block ran, ``before`` (the version it found)
    where it did not. A side the model does not know (an unlowered value, no
    earlier version) is left free; an ungated writer (``ran`` True) always
    writes. Shared by the full base and ``_accumulator_reachability``."""
    if is_true(ran):
        return [current == value] if value is not None else []
    if value is not None and before is not None:
        return [current == If(ran, value, before)]
    if value is not None:
        return [Implies(ran, current == value)]
    if before is not None:
        return [Implies(Not(ran), current == before)]
    return []


#: A code-written answer's key (#2257): an item id (a scalar or Range
#: Question's answer) or ``(matrix id, cell)``.
_AnswerKey = str | tuple[str, tuple[int, ...]]


def _scoped_name(item_id: str, *scope: object) -> str:
    """Z3 name of one part of an item's answer: ``item_{id}@{scope…}``.

    ``@`` cannot appear in a Python identifier, and the loader refuses any
    other item id (``_validate_reserved_item_ids``). Separating the id and
    every scope part with it keeps every derived name apart from every item's
    own scalar ``item_{id}`` and from every other item's derived names: a
    matrix ``m``'s cell ``item_m@0@0`` cannot alias a Question ``m_0_0``
    (``item_m_0_0``), nor a Roster ``q``'s iteration
    ``item_q@iter2`` a Question ``q_iter2`` (#1783). The forms are
    ``item_m@{r}@{c}`` (matrix cell), ``item_qg@{i}`` (QuestionGroup answer),
    ``item_q@iter{K}`` (Roster iteration) and ``item_q@group0`` (capped Group).
    """
    return "@".join(["item_" + item_id, *(str(part) for part in scope)])


#: One condition's gap from a lowering (``_lower_conditions``): its index,
#: whether its lowering failed, and the variables it read whose value a
#: codeBlock computed in a form the model does not lower (#2492).
_ConditionGap = tuple[int, bool, list[str] | None]


def _merge_gaps(*gap_lists: tuple[_ConditionGap, ...]) -> tuple[_ConditionGap, ...]:
    """Conditions' gaps (``_lower_conditions``) from several lowerings of the
    same conditions, one per condition: the union of its unverified reads,
    failed if any lowering failed."""
    merged: dict[int, tuple[bool, list[str]]] = {}
    for gaps in gap_lists:
        for idx, failed, unverified in gaps:
            fault, unlowered = merged.get(idx, (False, []))
            unlowered += [v for v in unverified or [] if v not in unlowered]
            merged[idx] = (fault or failed, unlowered)
    return tuple((idx, fault, unlowered or None) for idx, (fault, unlowered) in sorted(merged.items()))


def _is_name(node: ast.AST, name: str) -> bool:
    return isinstance(node, ast.Name) and node.id == name


def _climbing_write(node: ast.AST, name: str) -> bool:
    """Whether ``node`` binds ``name`` by adding a non-negative whole literal
    to it (``x = x + 2``, ``x = 2 + x``, ``x += 2``) and nothing else (#2839).
    An ``int`` literal is never negative: ``-2`` parses as a ``UnaryOp``."""
    if isinstance(node, ast.AugAssign):
        return _is_name(node.target, name) and isinstance(node.op, ast.Add) and _int_literal(node.value) is not None
    if not (isinstance(node, ast.Assign) and len(node.targets) == 1 and _is_name(node.targets[0], name)):
        return False
    value = node.value
    return (
        isinstance(value, ast.BinOp)
        and isinstance(value.op, ast.Add)
        and (
            (_is_name(value.left, name) and _int_literal(value.right) is not None)
            or (_int_literal(value.left) is not None and _is_name(value.right, name))
        )
    )


def _binds_otherwise(tree: ast.AST, name: str) -> bool:
    """Whether ``tree`` binds, unbinds or rebinds ``name`` in any way but a
    ``_climbing_write``: any other assignment or target (a loop, a walrus, an
    unpacking, ``del``), a definition, parameter, import alias, ``except`` or
    ``match`` capture of that name, or a ``global`` / ``nonlocal`` that lets a
    function reach it. Wider than Python's scoping on purpose (a
    comprehension's own target counts too): it only has to be safe."""
    allowed: set[int] = set()
    for node in ast.walk(tree):
        if _climbing_write(node, name):
            allowed.add(id(node.target if isinstance(node, ast.AugAssign) else node.targets[0]))
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == name and isinstance(node.ctx, (ast.Store, ast.Del)):
            if id(node) not in allowed:
                return True
        elif isinstance(node, ast.alias) and name in (node.asname, node.name):
            return True
        elif name in StaticBuilder._declared_names(node):
            return True
    return False


def _climbing_bound(node: ast.AST, name: str) -> bool:
    """Whether the condition ``node`` is nothing but ``and`` / ``or`` over
    upper bounds of the counter ``name`` by whole literals (``x < 3``,
    ``x <= 3``, ``3 > x``, ``3 >= x``; #2839). Such a gate can only turn from
    false to true when the counter falls, so once closed it stays closed.
    Any other part (a second counter, which may be unbound or hold no number
    and raise where a short circuit later skips it; a ``not``, a lower bound,
    an equality, a chained comparison, a call, an answer read, a constant)
    may raise, be unknown, change with no write (``random``) or decide the
    gate on a short circuit the counter's rise brings about
    (``_climbing_counters``)."""
    if isinstance(node, ast.Expression):
        node = node.body
    if isinstance(node, ast.BoolOp):
        return all(_climbing_bound(value, name) for value in node.values)
    if not (isinstance(node, ast.Compare) and len(node.ops) == 1):
        return False
    left, op, right = node.left, node.ops[0], node.comparators[0]
    if isinstance(op, (ast.Lt, ast.LtE)):
        return _is_name(left, name) and _whole_literal(right)
    if isinstance(op, (ast.Gt, ast.GtE)):
        return _whole_literal(left) and _is_name(right, name)
    return False


def _bound_in_scope(node: ast.Name, parents: dict[ast.AST, ast.AST], *, functions: bool = True) -> bool:
    """Whether the name ``node`` reads is bound by a comprehension, lambda
    or function around it (#2258), so it is that scope's local, not a
    variable; by a comprehension alone without ``functions``. A
    comprehension binds the names its targets store everywhere in it but its
    first iterable, which Python evaluates in the enclosing scope."""
    child, parent = node, parents.get(node)
    through_iter: ast.comprehension | None = None
    while parent is not None:
        if isinstance(parent, ast.comprehension):
            through_iter = parent if child is parent.iter else None
        elif isinstance(parent, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            if through_iter is not parent.generators[0]:
                # Only a name the target stores is bound: in ``for x.attr in …``
                # ``x`` is read from the enclosing scope.
                bound = {
                    n.id
                    for generator in parent.generators
                    for n in ast.walk(generator.target)
                    if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
                }
                if node.id in bound:
                    return True
            through_iter = None
        elif functions and isinstance(parent, (ast.Lambda, ast.FunctionDef, ast.AsyncFunctionDef)):
            arguments = parent.args
            if node.id in {a.arg for a in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]}:
                return True
        child, parent = parent, parents.get(parent)
    return False


@functools.cache
def _sandbox_names() -> frozenset[str]:
    """The builtin and module names every condition and codeBlock has bound
    (``python_runner.sandbox_names``), imported here: ``askalot_qml.core``
    imports the engine, which imports this module."""
    from askalot_qml.core.python_runner import sandbox_names

    return sandbox_names()


#: The name the runner itself writes into the variables of every code unit
#: (``PythonRunner.run_code``: the captured output) and the walk removes again
#: (``FlowProcessor``): no value an author assigns to it survives the unit, so
#: the code grammar holds it as a name the sandbox binds.
_RUNNER_NAMES = frozenset({"__output__"})


def _constants(expr: ExprRef) -> dict[str, ExprRef]:
    """The uninterpreted constants ``expr`` mentions, by name."""
    found: dict[str, ExprRef] = {}
    seen: set[int] = set()
    stack = [expr]
    while stack:
        node = stack.pop()
        if node.get_id() in seen:
            continue
        seen.add(node.get_id())
        if is_const(node) and node.decl().kind() == Z3_OP_UNINTERPRETED:
            found[node.decl().name()] = node
        stack.extend(node.children())
    return found


def _constant_names(expr: ExprRef) -> set[str]:
    """The names of the uninterpreted constants ``expr`` mentions."""
    return set(_constants(expr))


def _ssa_symbol(var_name: str, version: int) -> str:
    """Z3 name of one SSA version of a codeInit / codeBlock variable:
    ``var@{name}@{n}``.

    Z3 ``Int``s of one name are one variable, and a variable may be named
    anything an identifier can be, ``item_q`` included, so ``{name}_{n}`` would
    make version 0 of a variable ``item_q`` Question ``q_0``'s answer
    ``item_q_0`` (#1798). ``@`` cannot occur in an identifier. ``z3_vars``
    stays keyed ``{name}_{n}``, the name a witness shows the author.
    """
    return f"var@{var_name}@{version}"


def _store_base(node: ast.AST) -> ast.AST:
    """The object a subscript or attribute target stores into, through
    every subscript and attribute (``a[0].b[1]`` -> ``a``)."""
    while isinstance(node, (ast.Subscript, ast.Attribute)):
        node = node.value
    return node


def _as_answer_reads(node: ast.expr, copies: dict[int, str]) -> ast.expr:
    """``node`` with every name read in ``copies`` (by node id) replaced by a
    read of the answer it copies, ``X.outcome`` (#2774), as a new tree;
    ``node`` itself when there is none. Only the nodes above a replaced read
    are new: every other subtree is the original object, because the
    lowering looks reads up by node id (``_predicate_held``,
    ``_predicate_slot_safe``), and a copy of ``w.outcome`` held after the
    block's own store would lose that and read as possibly ``None``."""
    if not copies:
        return node
    # Every node with a replaced read at or below it: only these are rebuilt.
    above: set[int] = set()

    def mark(part: ast.AST) -> bool:
        hit = id(part) in copies
        for child in ast.iter_child_nodes(part):
            hit = mark(child) or hit
        if hit:
            above.add(id(part))
        return hit

    mark(node)

    def rebuilt(part: Any) -> Any:
        if isinstance(part, list):
            return [rebuilt(item) for item in part]
        if not isinstance(part, ast.AST) or id(part) not in above:
            return part
        if id(part) in copies:
            answer = ast.Attribute(value=ast.Name(id=copies[id(part)], ctx=ast.Load()), attr="outcome", ctx=ast.Load())
            return ast.copy_location(answer, part)
        return ast.copy_location(type(part)(**{field: rebuilt(getattr(part, field, None)) for field in part._fields}), part)

    return ast.fix_missing_locations(rebuilt(node))


def _ssa_key(var_name: str, version: int) -> str:
    """``z3_vars`` key of one SSA version, ``{name}_{n}``: what a witness
    shows the author, never a Z3 name (``_ssa_symbol``)."""
    return f"{var_name}_{version}"


def _range_end_names(item_id: str, *scope: object) -> tuple[str, str]:
    """Z3 names of a Range pair's two ends: ``item_{id}@{scope…}@lo`` / ``@hi``.

    The pair of ``_scoped_name``: ``item_q@lo`` (Question), ``item_q@iter2@lo``
    (Roster iteration), ``item_q@group0@lo`` (capped Group), ``item_m@1@2@lo``
    (matrix cell), so a Range end aliases neither an independent item ``q_lo``
    nor the ends of another Range shape.
    """
    base = _scoped_name(item_id, *scope)
    return f"{base}@lo", f"{base}@hi"


class _UnplacedRaise(RuntimeError):
    """A condition inside the verified grammar holding a raise the lowering
    cannot place on a condition leaf (``StaticBuilder._lower_predicate``).
    The grammar rules this out, so it is a fault: the condition is left out
    and reported as one that failed to lower, never lowered wider or narrower
    than the runtime evaluates it."""

    def __init__(self, context: str, kind: str) -> None:
        super().__init__(f"a raise in the {kind} lowered for {context} is not placed on a condition leaf")


class _CodeReads:
    """How one item's codeBlock reads the items that may be ``None`` when it
    runs (#1776): a gated or scoped Question it was skipped
    (``_skipped_choice``), any Question left blank (``_blank_choice``, the
    block's own item included: it runs after the item was submitted). Both
    read Python's ``None`` there, but the runtime marks a variable computed
    from a blank item unknown (#1044, ``_unknown_after``), so a later leaf
    reading it is unknown: under the blank choice such a variable is a fresh
    unconstrained Int (``guarded``, #1848), and the mark itself is modelled
    by ``_UnknownMarks`` (#1844). A world with both choices true is blank, as in
    conditions. A Textarea's text is opaque here (no Int holds it), but it is
    ``None`` when blank or skipped, so its reads are classed too, under a free
    choice: ``len(t.outcome)`` may stop the block. A Range Question's pair is
    read like a scalar: ``r.outcome.low`` raises on a skipped or blank one.
    An annotation
    (``x: <expr> = v``) is never evaluated (deferred on Python 3.14, stripped
    by the runner), so it reads nothing.

    Each read of such an item is classed by what Python does with its
    ``None`` (``_effect``):

    - ``safe``: ``==`` / ``!=`` / ``in`` a literal list / a truth test, which
      the value's lowering answers with the item's None choice
      (``choices``, read by ``_skip_aware_equality`` / ``_skipped_operand``);
    - ``copy``: the read is (a ternary branch of) the assigned value, so the
      target may hold ``None``;
    - ``raise``: an ordering or arithmetic read, an attribute or a
      subscript of the value (``None.low``), which raises
      ``CodeExecutionError``; the block stops there and keeps what it
      assigned before (``FlowProcessor._execute_code_block``);
    - ``other``: the ``None`` flows into a call, a container, a subscript or
      a comprehension, which may raise or not; a ternary branch whose value
      is read the ``safe`` way is ``other`` too, since only a direct read's
      ``None`` is lowered Python's way (#1847).
    - ``flow``: a variable this block assigned a ``None`` (``_none_vars``)
      read the ``safe`` way: Python compares the ``None`` (``None == None``
      holds), the model an unconstrained Int, so the value is not trusted.

    A variable assigned a ``copy`` / ``other`` read may hold ``None``
    (``_none_vars``, #1847), so a later read of it in this block is classed
    like an item read, under the choices that put the ``None`` there.

    An assignment then lowers as ``If(stop, old, If(flows, unknown, value))``
    (``guarded``), inside ``If(tainted, unknown, ...)`` for a variable target:
    ``tainted`` is a blank choice of an item its value or an enclosing
    ``if`` / ``while`` / ``for`` test reads, what ``_unknown_after`` marks
    (a mark is set even when the assignment raised). ``stop`` is a raise in an earlier top-level statement or
    in its own; ``flows`` a ``copy`` / ``other`` read in its value, whose
    ``None`` no Int holds, so the target is a fresh unconstrained Int there.
    A raise is exact (its Bool is the reads' None choices) only for a read in
    a simple top-level statement that is certainly evaluated
    (``_certainly_evaluated``); anywhere else its statement gets a free Bool
    bounded by the choices that may cause it, wider and never narrower. A
    raise is ordered by the top-level statement holding it; which branch of a
    compound statement ran is the builder's path condition (#1843,
    ``_lower_code_statements``), not this class's.

    A subscript of a MatrixQuestion's or QuestionGroup's answer (read or
    stored into) raises on the list's ``None`` (``_read_answer_lists``), so a
    block that subscripts a blank, skipped or unasked list stops there too.
    One cell or answer of an answered list (a Range cell's ``.low`` /
    ``.high`` included) is ``None`` where it was left unanswered, under the
    slot choice conditions read (``_slot_choice``; never for a written
    matrix's cell a store may reach, #2300). Its reads are classed under that
    choice (#2315): an ordering or arithmetic read raises as a scalar's does,
    and any other is ``copy`` or ``other``, since the cell lowers in-domain
    and only a scalar's ``None`` is lowered Python's way: the target is a
    fresh Int there and a variable it fills may hold ``None``
    (``_none_vars``).

    codeInit reads no answer (none is given when it runs), so it gets none of
    the above: only a statement the model does not hold may stop it
    (``note_unheld``).
    """

    _COMPOUND = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try, ast.Match)
    _TRUTH_STATEMENTS = (ast.If, ast.While, ast.Assert)

    def __init__(self, builder: StaticBuilder, tree: ast.Module, context_id: str, parents: dict):
        self._builder = builder
        self._context = context_id
        self._parents = parents
        self.choices: dict[str, BoolRef] = {}
        self._blank: dict[str, BoolRef] = {}
        # Answer lists (matrix, QuestionGroup) this block subscripts -> when
        # their ``None`` makes the subscript raise (``_read_answer_lists``).
        self._list_none: dict[str, BoolRef] = {}
        # Whether this block reads a cell or answer that may be unanswered (#2315).
        self.cell_reads = False
        # Variables whose read raises in this block (#2258, ``_read_variables``).
        self._var_none: dict[str, BoolRef] = {}
        # id(statement) -> [(read, effect, certainly evaluated, None choice)]
        self._reads: dict[int, list[tuple[ast.AST, str, bool, BoolRef]]] = {}
        # Variables this block assigned a value that may be ``None`` -> when.
        self._none_vars: dict[str, BoolRef] = {}
        # The answer reads after a store of a number into the same answer
        # (``_reads_after_a_stored_number``, #2773), or evaluated only where
        # a None test found it answered (``_under_its_none_test``, #2786): they
        # hold a number.
        self.held_reads: set[int] = set()
        # Variables marked as the block starts (``_carry_copied_nones``),
        # until a top-level assignment replaces the mark, and whether any was.
        self._carried: set[str] = set()
        self.carries_in = False
        # The reads whose ``None`` the runtime does not mark unknown (a skipped
        # item's, an unanswered cell's, an unverified answer's, a blank one's
        # its own expression None-tests: any but another blank answer's, #1044), by node id, and the items and the variables
        # of this block that carry one (``stores_none``).
        self._unmarked: set[int] = set()
        self._unmarked_items: set[str] = set()
        self._unmarked_vars: set[str] = set()
        # id(nested marking statement) -> the Bool its branch path is tied to.
        self._mark_ran: dict[int, BoolRef] = {}
        # The reads of a variable holding exactly a top-level copy of one
        # answer (``k = q.outcome``, not assigned again since): ``None``
        # exactly where the answer is (``raises_exactly``).
        self.exact_copy_reads: set[int] = set()
        # Those reads by node id -> the answer the variable copies (#2774).
        self.exact_copy_items: dict[int, str] = {}
        self._tree = tree
        self._untrusted: set[str] | None = None
        self._held: bool | None = None
        self._top: dict[int, int] = {}
        self._raised: dict[int, BoolRef | None] = {}
        # id(compound statement) -> whether it raised (``_top_level_raise``).
        self._compound_raised: dict[int, BoolRef | None] = {}
        self._top_level = {id(statement) for statement in tree.body}
        self._body = tree.body
        # Statements that may raise where the model cannot tell (``note_unheld``),
        # and those of them no formula stands for at all.
        self._unheld: set[int] = set()
        self._formula_free: set[int] = set()
        # ``_halts[i]``: whether a top-level statement before the i-th stopped
        # the block, filled as the lowering reaches them (``_halted_before``).
        self._halts: list[BoolRef | None] = [None]
        for index, statement in enumerate(tree.body):
            for node in ast.walk(statement):
                self._top[id(node)] = index
        if context_id == "__init__":
            return
        none_tested = {id(operand) for operand in none_test_operands(tree)}
        loads = [
            (node, item_id)
            for node in ast.walk(tree)
            if (item_id := outcome_ref_name(node)) is not None
            and isinstance(node.ctx, ast.Load)
            and (item_id in builder.item_vars or item_id in builder.item_pairs or builder._is_textarea(item_id))
            and id(node) not in none_tested
            and not self._in_annotation(node)
        ]
        for item_id in sorted({item_id for _, item_id in loads}):
            choice = self._none_choice(item_id)
            if choice is not None:
                self.choices[item_id] = choice
        # The answers this block tests against ``None`` -> when each is
        # (``none_test``, #2786); such a test reads no value, so it is no load.
        self._none_tests: dict[str, BoolRef] = {}
        for item_id in sorted({outcome_ref_name(node) for node in none_test_operands(tree)} - {None}):
            choice = self._none_tested_choice(item_id)
            if choice is not None:
                self._none_tests[item_id] = choice
        self.held_reads = self._reads_after_a_stored_number(tree, loads) | {
            id(node) for node, item_id in loads if self._under_its_none_test(node, item_id)
        }
        for node, item_id in loads:
            if item_id not in self.choices or id(node) in self.held_reads:
                continue
            statement = self._statement_of(node)
            self._reads.setdefault(id(statement), []).append(
                (node, self._effect(node), self._certainly_evaluated(node), self.choices[item_id])
            )
            # The runtime marks nothing computed by an expression that itself
            # tests the answer against ``None`` (``_unknown_after``): a blank
            # it hands on is a plain ``None`` too.
            value = getattr(statement, "value", None)
            if item_id in self._unmarked_items or (value is not None and item_id in none_tested_outcomes(value)):
                self._unmarked.add(id(node))
        self._read_answer_lists(tree, none_tested)
        self._read_variables(tree)
        self._carry_copied_nones(tree)
        if self.choices or self.cell_reads or self._none_vars:
            self._read_none_vars(tree, none_tested)

    def _under_its_none_test(self, node: ast.AST, item_id: str) -> bool:
        """Whether ``node``, a read of ``item_id``'s answer, is evaluated only
        where a None test found the answer given: in a branch of an ``if`` or
        a ternary, or behind an ``and`` / ``or`` operand, that says so
        (``_found_answered``). Only for an answer no code stores into: a store
        after the test could empty it before the read."""
        builder = self._builder
        if item_id in builder._code_written_items() or item_id in builder._unverified_answers:
            return False
        child, parent = node, self._parents.get(node)
        while parent is not None:
            if isinstance(parent, ast.If) and child is not parent.test:
                taken = any(child is statement for statement in parent.body)
                if self._found_answered(parent.test, item_id, taken):
                    return True
            elif isinstance(parent, ast.IfExp) and child is not parent.test:
                if self._found_answered(parent.test, item_id, child is parent.body):
                    return True
            elif isinstance(parent, ast.BoolOp):
                for operand in parent.values:
                    if operand is child:
                        break
                    if self._found_answered(operand, item_id, isinstance(parent.op, ast.And)):
                        return True
            child, parent = parent, self._parents.get(parent)
        return False

    @classmethod
    def _found_answered(cls, test: ast.expr, item_id: str, truth: bool) -> bool:
        """Whether ``test`` coming out ``truth`` says ``item_id``'s answer is
        not ``None``, by its None tests under ``and`` / ``or`` / ``not`` alone."""
        if (found := none_test_of(test)) is not None:
            return found == (item_id, truth)
        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            return cls._found_answered(test.operand, item_id, not truth)
        if isinstance(test, ast.BoolOp):
            # A true ``and`` has every operand true, a false one only some.
            settled = any if isinstance(test.op, ast.And) == truth else all
            return settled(cls._found_answered(value, item_id, truth) for value in test.values)
        return False

    def _none_tested_choice(self, item_id: str) -> BoolRef | None:
        """When ``item_id``'s whole answer is ``None`` as this block reads it:
        where its other reads here say so. ``None`` for an item that takes no
        answer (a Comment): its test stays unlowered."""
        builder = self._builder
        if item_id in self.choices:
            return self.choices[item_id]
        if builder._answerable(item_id):
            return self._none_choice(item_id)
        if item_id in builder.matrices or builder._is_question_group(item_id):
            return self._list_none_choice(item_id)
        return None

    def none_test(self, item_id: str) -> BoolRef | None:
        """When ``item_id.outcome is None`` holds in this block (#2786);
        ``None`` when the model has no choice for it. An answer some code
        stores into takes a fresh free Bool per test: a store between two
        tests changes what the second sees (``if b.outcome is None: b.outcome
        = 1``), which one choice for the block would deny."""
        if item_id in self._none_tests and item_id in self._builder._code_written_items():
            return self._builder._not_asked_yet_choice(item_id)
        return self._none_tests.get(item_id)

    def note_unheld(self, statement: ast.stmt, *, formula_free: bool) -> None:
        """``statement`` may raise where the model cannot tell
        (``StaticBuilder._lower_code_statements``): the block may stop at it,
        so nothing after it certainly ran. ``formula_free``: it is outside the
        code grammar, so what it reads says nothing of when it raises either
        (``"%s" % None`` does not). Told as the lowering reaches the
        statement, before it asks for any raise at or after it."""
        self._unheld.add(id(statement))
        if formula_free:
            self._formula_free.add(id(statement))

    def _halted_before(self, statement: ast.stmt) -> BoolRef | None:
        """Whether a top-level statement before the one holding
        ``statement`` stopped the block. Read as the lowering walks the
        block in order, so every earlier statement was already judged
        (``note_unheld``)."""
        index = self._top[id(statement)]
        while len(self._halts) <= index:
            before = self._halts[-1]
            raised = self._top_level_raise(self._body[len(self._halts) - 1])
            self._halts.append(before if raised is None else raised if before is None else Or(before, raised))
        return self._halts[index]

    def _read_answer_lists(self, tree: ast.Module, none_tested: set[int]) -> None:
        """Record each subscript of a MatrixQuestion's or QuestionGroup's answer
        (``m.outcome[0][0]`` read or stored into, ``qg.outcome[1]``) as a read
        that raises on the list's ``None``: subscripting ``None`` raises
        ``TypeError``, so the block stops there and keeps what it assigned
        before, as for a scalar's ordering read. The list is ``None`` where it
        was skipped (another item's, gated or scoped), left blank (the block's
        own included: it runs after the submission), or not asked yet;
        ``_list_none`` holds when, per item."""
        builder = self._builder
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute)):
                continue
            item_id = outcome_ref_name(node.value)
            if item_id is None or not (item_id in builder.matrices or builder._is_question_group(item_id)):
                continue
            if self._in_annotation(node):
                continue
            if item_id not in self._list_none:
                self._list_none[item_id] = self._list_none_choice(item_id)
            self._reads.setdefault(id(self._statement_of(node)), []).append(
                (node, "raise", self._certainly_evaluated(node), self._list_none[item_id])
            )
        for node in ast.walk(tree):
            if not (isinstance(node, (ast.Subscript, ast.Attribute)) and isinstance(node.ctx, ast.Load)):
                continue
            found = builder._answer_read(node)
            if found is None or id(node) in none_tested or self._in_annotation(node):
                continue
            slots = [slot for slot in builder._slots_a_read_may_take(node) if not is_false(slot)]
            if not slots:
                continue
            self.cell_reads = True
            # An unanswered cell is ``None`` with no mark on what reads it.
            self._unmarked.add(id(node))
            # ``None.low`` raises however it is read; a cell's own ``None``
            # raises only under an ordering or arithmetic read.
            effect = "raise" if isinstance(node, ast.Attribute) else self._effect(node)
            if effect not in ("raise", "copy"):
                effect = "other"
            # One literal slot is exact; a slot an index picks at run time is not.
            exact = len(slots) == 1 and all(builder._resolve_int_const(i, {}) is not None for i in found[1])
            self._reads.setdefault(id(self._statement_of(node)), []).append(
                (node, effect, exact and self._certainly_evaluated(node), builder._disjoin(slots))
            )

    def _read_variables(self, tree: ast.Module) -> None:
        """Record each read of a variable that raises at runtime (#2258), as
        an item read that raises is: any read of one that may be unbound
        here (``StaticBuilder._may_be_unbound``, unless a top-level statement
        before it in this block assigns it), and an ordering or arithmetic
        read of one some code may leave holding no whole number: ``None``,
        text, a list (``_non_number_variables``). Each variable takes one
        free choice per block (``_var_none``)."""
        builder = self._builder
        assigned_at: dict[str, int] = {}
        for index, statement in enumerate(tree.body):
            if isinstance(statement, (ast.Assign, ast.AnnAssign)):
                targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
                for target in targets:
                    if isinstance(target, ast.Name):
                        assigned_at.setdefault(target.id, index)
        none_tested = {id(operand) for operand in none_test_operands(tree)}
        none_names, other_names = builder._non_number_variables()
        none_vars = none_names | other_names
        # ``v += 1`` reads ``v`` first (its target is a Store node): unbound
        # it raises ``NameError``, ``None`` it raises ``TypeError``.
        aug_targets = {
            id(node.target) for node in ast.walk(tree) if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name)
        }
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Name) and (isinstance(node.ctx, ast.Load) or id(node) in aug_targets)):
                continue
            name = node.id
            if (
                _bound_in_scope(node, self._parents)
                or name in builder.item_details
                or name in _sandbox_names()
                or id(node) in none_tested
                or self._in_annotation(node)
            ):
                continue
            statement = self._statement_of(node)
            effect = None
            if assigned_at.get(name, len(tree.body)) >= self._top[id(statement)] and builder._may_be_unbound(
                name, self._context
            ):
                effect = ("unbound", True)
            elif name in none_vars and (id(node) in aug_targets or self._effect(node) == "raise"):
                effect = ("none", self._certainly_evaluated(node))
            if effect is None:
                continue
            key = f"{effect[0]}:{name}"
            if key not in self._var_none:
                self._var_none[key] = builder._variable_raise_choice(effect[0], name)
            self._reads.setdefault(id(statement), []).append(
                (node, "raise", effect[1] and self._certainly_evaluated(node), self._var_none[key])
            )

    def _list_none_choice(self, item_id: str) -> BoolRef:
        """When answer list ``item_id`` is ``None`` as this block reads it
        (``_read_answer_lists``): its skip choice where another item's gate
        or scope may skip it, its blank choice (a free Bool where the item has
        none modelled), and a free Bool where the walk has not asked it yet."""
        builder = self._builder
        details = builder.item_details.get(item_id, {})
        parts: list[BoolRef] = []
        if item_id != self._context and (details.get("preconditions") or builder._is_scoped(item_id)):
            parts.append(builder._skipped_choice(item_id))
        if builder._blank_candidate(item_id):
            parts.append(builder._blank_choice(item_id))
        if not builder._blank_candidate(item_id) or (
            item_id != self._context
            and (item_id not in builder._submission_versions or builder._gate_may_reopen(item_id))
        ):
            # Not asked yet, or skipped here and asked after a store opens
            # its gate (#2806).
            parts.append(builder._not_asked_yet_choice(item_id))
        return builder._disjoin(parts)

    def _reads_after_a_stored_number(self, tree: ast.Module, loads: list[tuple[ast.AST, str]]) -> set[int]:
        """The ids of the answer reads that hold a number for certain (#2773):
        in a top-level statement whose last earlier store of this block into
        the same answer is a top-level ``X.outcome = <value>`` of a value
        that cannot be ``None`` (``StaticBuilder._value_kind`` with blanks
        counted), and whose own statement stores into that answer, or
        through an alias, only after the read (a plain assignment's value),
        if at all. Such a read records no ``None`` read and lowers with no
        ``None`` choice (``StaticBuilder._predicate_held``). Any other read
        of an answer the block stores into needs nothing of its own: a
        code-written answer's choice is a fresh free one per block
        (``_none_choice``), which already covers whatever a store left."""
        builder = self._builder
        nones, others = builder._blank_non_number_variables()
        # Per top-level statement: the answers it may store into (None: every
        # one, as a store through an alias, ``p.outcome = v``, may be) and the
        # answer it holds a number in afterwards.
        stores: list[tuple[set[str | None], str | None]] = []
        for statement in tree.body:
            stored = {name if name in builder.item_details else None for name in builder._stored_outcomes(statement)}
            holds = None
            if (
                isinstance(statement, ast.Assign)
                and len(statement.targets) == 1
                and isinstance(statement.targets[0], ast.Attribute)
                and stored == {outcome_ref_name(statement.targets[0])}
                and builder._value_kind(statement.value, nones, others, blank=True) == _NUMBER
            ):
                holds = outcome_ref_name(statement.targets[0])
            stores.append((stored, holds))
        held: set[int] = set()
        for node, item_id in loads:
            index = self._top[id(node)]
            if self._stored_before_within(tree.body[index], node, item_id):
                continue
            last = next(
                (entry for entry in reversed(stores[:index]) if item_id in entry[0] or None in entry[0]),
                None,
            )
            if last is not None and last[1] == item_id:
                held.add(id(node))
        return held

    def _stored_before_within(self, own: ast.stmt, read: ast.AST, item_id: str) -> bool:
        """Whether a store into ``item_id`` (or through an alias) inside the
        read's own top-level statement ``own`` may run before ``read``: one
        in a statement earlier in source order (``if c: q.outcome = None``
        then ``y = q.outcome + 1`` in the same branch), or any one in a loop,
        which a later pass runs before the read. An assignment's value is
        read before its own store."""
        builder = self._builder
        reader = self._statement_of(read)
        for node in ast.walk(own):
            if isinstance(node, ast.Attribute) and node.attr == "outcome" and isinstance(node.ctx, ast.Store):
                name = outcome_ref_name(node)
            elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
                name = builder._outcome_subscript(node)[0]
            else:
                continue
            if name is not None and name in builder.item_details and name != item_id:
                continue
            writer = self._statement_of(node)
            looped = any(
                isinstance(loop, (ast.For, ast.AsyncFor, ast.While)) and self._within(writer, loop)
                for loop in ast.walk(own)
            )
            if looped or (writer is not reader and (writer.lineno, writer.col_offset) < (reader.lineno, reader.col_offset)):
                return True
        return False

    def _carry_copied_nones(self, tree: ast.Module) -> None:
        """Mark, as this block starts, every variable it reads that code may
        have left ``None`` by copying an answer (#2772): one the variable
        judgement finds only with a blank or never-answered answer counted
        (``StaticBuilder._copied_none_variables``), copied in another block
        or this one on an earlier walk step. The runtime marks a copied blank
        unknown for conditions (#1044), but a codeBlock reads plain ``None``.
        The mark is a free choice, ``None`` on entry or not
        (``_read_none_vars`` reads it as a mark the block made); a top-level
        assignment that does not read the variable replaces it. A variable
        the plain judgement already finds is ``_read_variables``' and the
        unverified-value report's, as before."""
        builder = self._builder
        # A plain None from a copied answer (#2818) is carried into every
        # block but one that copies it from an answer before any read of it,
        # which reads its own copy (``_read_none_vars``); a read in a
        # top-level statement before that copy's still sees what another
        # block left. The runtime marks no such None unknown (the answer it
        # came from was skipped or rewritten), so the mark is unmarked: a
        # value copied from it is unverified (``stores_none``).
        first_read: dict[str, int] = {}
        copied_at: dict[str, int] = {}
        for index, statement in enumerate(tree.body):
            for node in ast.walk(statement):
                if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None and outcome_reads(node.value):
                    for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                        if isinstance(target, ast.Name):
                            copied_at.setdefault(target.id, index)
            for node in ast.walk(statement):
                if isinstance(node, ast.Name) and (
                    isinstance(node.ctx, ast.Load) or isinstance(self._parents.get(node), ast.AugAssign)
                ):
                    first_read.setdefault(node.id, index)
        copies = {name for name, index in copied_at.items() if index < first_read.get(name, len(tree.body))}
        answer_nones = builder._answer_derived_nones() - copies
        nones = builder._copied_none_variables() | answer_nones
        if not nones:
            return
        aug_targets = {
            id(node.target) for node in ast.walk(tree) if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name)
        }
        read = {
            node.id
            for node in ast.walk(tree)
            if isinstance(node, ast.Name)
            and node.id in nones
            and (isinstance(node.ctx, ast.Load) or id(node) in aug_targets)
            and node.id not in builder.item_details
            and not _bound_in_scope(node, self._parents)
            and not self._in_annotation(node)
        }
        for name in sorted(read):
            self._none_vars[name] = builder._variable_raise_choice("carried", name)
            self._carried.add(name)
            if name in answer_nones:
                self._unmarked_vars.add(name)
        self.carries_in = bool(read)

    def _read_none_vars(self, tree: ast.Module, none_tested: set[int]) -> None:
        """Record, in source order, the variables a statement assigns a value
        that may be ``None`` (a ``copy`` / ``other`` read in it), and every
        later read of one in this block as a read under the choices that put
        the ``None`` there (#1847), a nested one only on the path it ran
        (``mark_ran``). A top-level reassignment from a value that
        carries no ``None`` clears the mark (it always runs once reached, and a
        block that raised before it runs nothing later); one nested in a
        branch or loop keeps it, since which branch ran is not tracked here.
        A marked variable assigned again without clearing the mark (``stale``)
        may hold a number where the mark still says ``None`` (``if not
        q.outcome: k = 0``), so a later read of it is not certain to raise
        there: its raise is bounded by the mark, never exact
        (``_statement_raise``). An augmented assignment reads its target: a
        raise where it may be ``None``, and the mark stays."""
        statements = sorted(
            (n for n in ast.walk(tree) if isinstance(n, ast.stmt)), key=lambda n: (n.lineno, n.col_offset)
        )
        stale: set[str] = set()
        # The variables holding exactly a top-level copy of one answer
        # (``exact_copy_reads``), each to the answer it copies.
        exact: dict[str, str] = {}
        for statement in statements:
            if self._none_vars:
                for node in ast.walk(statement):
                    if (
                        isinstance(node, ast.Name)
                        and isinstance(node.ctx, ast.Load)
                        and node.id in self._none_vars
                        and id(node) not in none_tested
                        and self._statement_of(node) is statement
                        and not self._in_annotation(node)
                    ):
                        if node.id in exact:
                            self.exact_copy_reads.add(id(node))
                            self.exact_copy_items[id(node)] = exact[node.id]
                        effect = self._effect(node)
                        self._reads.setdefault(id(statement), []).append(
                            (
                                node,
                                "flow" if effect == "safe" else effect,
                                node.id not in stale and self._certainly_evaluated(node),
                                self._none_vars[node.id],
                            )
                        )
                        if node.id in self._unmarked_vars:
                            self._unmarked.add(id(node))
            bound = {
                node.id
                for node in ast.walk(statement)
                if isinstance(node, ast.Name)
                and isinstance(node.ctx, (ast.Store, ast.Del))
                and self._statement_of(node) is statement
            }
            for name in bound:
                exact.pop(name, None)
            if (
                isinstance(statement, ast.Assign)
                and id(statement) in self._top_level
                and all(isinstance(target, ast.Name) for target in statement.targets)
                and self.exactly_none_under_its_choice(statement.value)
            ):
                exact.update(dict.fromkeys(bound, outcome_ref_name(statement.value)))
            if not isinstance(statement, (ast.Assign, ast.AnnAssign, ast.AugAssign)) or statement.value is None:
                continue
            if isinstance(statement, ast.AugAssign):
                # ``x += 1`` reads ``x``: on a ``None`` it raises (the block
                # stops), and on success ``x`` is a number again only where it
                # was one, so the mark stays.
                target = statement.target
                if isinstance(target, ast.Name) and target.id in self._none_vars:
                    self._reads.setdefault(id(statement), []).append(
                        (target, "raise", target.id not in stale, self._none_vars[target.id])
                    )
                continue
            carried = [
                (node, choice)
                for node, effect, _, choice in self._reads.get(id(statement), [])
                if effect in ("copy", "other") and self._within(node, statement.value)
            ]
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            names = [name.id for target in targets for name in ast.walk(target) if isinstance(name, ast.Name)]
            if id(statement) in self._top_level:
                # A top-level assignment replaces what the variable carried in
                # (``_carry_copied_nones``): it always runs once reached. One
                # that reads the variable (``x = x if t else 0``) keeps the
                # mark, which then may be stale.
                value_reads = {node.id for node in ast.walk(statement.value) if isinstance(node, ast.Name)}
                for name in self._carried.intersection(names) - value_reads:
                    self._none_vars.pop(name, None)
                self._carried.difference_update(names)
            if not carried:
                if id(statement) in self._top_level:
                    for name in names:
                        self._none_vars.pop(name, None)
                        self._unmarked_vars.discard(name)
                        stale.discard(name)
                else:
                    stale.update(name for name in names if name in self._none_vars)
                continue
            mark = self._builder._disjoin([choice for _, choice in carried])
            if any(id(node) in self._unmarked for node, _ in carried):
                self._unmarked_vars.update(names)
            if id(statement) not in self._top_level:
                # Nested: the mark holds only where the assignment ran, its
                # branch path, which the lowering ties to ``ran`` once it is
                # known (``mark_ran``); never lowered (inside a loop), ``ran``
                # stays free, wider.
                self._builder._code_raise_count += 1
                ran = Bool(f"marked@{self._context}#{self._builder._code_raise_count}", self._builder.ctx)
                self._mark_ran[id(statement)] = ran
                mark = And(ran, mark)
            for name in names:
                earlier = self._none_vars.get(name)
                if earlier is not None:
                    # The earlier mark outlives a value this assignment replaced.
                    stale.add(name)
                self._none_vars[name] = mark if earlier is None else Or(earlier, mark)

    def exactly_none_under_its_choice(self, node: ast.AST) -> bool:
        """Whether ``node`` is a read ``X.outcome`` of one answer that is a whole
        number or, exactly where its choice says (``_none_choice``), ``None``,
        whenever this block runs: a Question with a whole-number control
        (``StaticBuilder._whole_number_questions``; no Comment, Textarea, Range,
        Checkbox, Switch or answer list), that no code stores into anywhere
        (a block that writes an answer reads its own write, and one another
        block writes is read at a version the walk may not hold), and that
        is the block's own item: the block runs right after its submission,
        while another item may be asked later in the walk than the build
        passes it (a condition reading a later answer moves it), and is then
        ``None`` here whatever it is answered."""
        builder = self._builder
        item_id = outcome_ref_name(node)
        return (
            item_id is not None
            and item_id in builder._whole_number_questions()
            and item_id in builder.item_vars
            and item_id not in builder._unverified_answers
            and item_id not in builder._code_written_items()
            and item_id == self._context
        )

    def _untrusted_names(self) -> set[str]:
        """The variables whose value in this block the model may not hold:
        one that may hold a ``None`` or no whole number
        (``StaticBuilder._possibly_none_names``, ``_non_number_variables``), one
        another item's code binds (read at a version the walk may not hold,
        ``_binding_units``), one the sandbox or the runner binds, and, to a
        fixed point, one a
        top-level assignment computes from anything but whole-number
        literals, arithmetic and variables outside this set."""
        if self._untrusted is None:
            builder = self._builder
            none_names, other_names = builder._non_number_variables()
            untrusted = (
                set(builder._possibly_none_names())
                | set(none_names)
                | set(other_names)
                | {name for name, units in builder._binding_units().items() if not units <= {None, self._context}}
                # A name the sandbox or the runner binds is theirs, whatever code assigns it.
                | _sandbox_names()
                | _RUNNER_NAMES
            )
            plain = (ast.Constant, ast.Name, ast.BinOp, ast.UnaryOp, ast.operator, ast.unaryop, ast.expr_context)
            changed = True
            while changed:
                changed = False
                for statement in self._tree.body:
                    if not isinstance(statement, (ast.Assign, ast.AnnAssign, ast.AugAssign)) or statement.value is None:
                        continue
                    targets = {
                        node.id
                        for node in ast.walk(statement)
                        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
                    }
                    if targets <= untrusted:
                        continue
                    if any(
                        not isinstance(node, plain)
                        or (isinstance(node, ast.Constant) and type(node.value) is not int)
                        or (isinstance(node, ast.Name) and (node.id in untrusted or node.id in builder.item_details))
                        for node in ast.walk(statement.value)
                    ):
                        untrusted |= targets
                        changed = True
            self._untrusted = untrusted
        return self._untrusted

    def raises_exactly(self) -> bool:
        """Whether an ``if`` test of this block that holds a read that may
        raise lowers exactly beside that raise
        (``StaticBuilder._code_branch_test``): the model holds every
        statement of the block (``_held_body``). The free Bool such a test
        otherwise gets covers more than the test. It keeps the branch from
        being taken for certain, so anything in the block the model reads
        otherwise than the runtime claims nothing through it: what the
        branch does, a test around it, a statement before it that stops the
        block where the model does not. Only a block held whole may lose
        that cover. None may while some code of the questionnaire does not
        compile (``StaticBuilder._code_compiles``: a unit Python refuses binds
        nothing at runtime, whatever it parses to) or codeInit may stop
        before its end (``_unbound_init_names``: a name it leaves unbound is
        read as bound by any condition) or some codeBlock of the
        questionnaire is not simple (``_all_code_simple``: a variable carries
        what another block read otherwise than the runtime into this one)."""
        if self._held is None:
            builder = self._builder
            self._held = (
                builder._code_compiles()
                and not builder._unbound_init_names()
                and builder._all_code_simple()
                and self._held_body(self._tree.body)
            )
        return self._held

    def _held_body(self, statements: list[ast.stmt]) -> bool:
        """Whether the model holds every one of ``statements`` whole: each is
        inside the code grammar and is ``pass``, a plain or augmented
        assignment of a held expression (``_held_expression``) to variables
        (never into an answer), or an ``if`` whose test is a held expression
        and whose branches are held in turn."""
        builder = self._builder
        for statement in statements:
            if builder._code_outside(statement) is not None:
                return False
            # A dunder name may be the interpreter's own (dropped between
            # blocks, or not assignable at all), wherever it stands.
            if any(isinstance(node, ast.Name) and node.id.startswith("__") for node in ast.walk(statement)):
                return False
            if isinstance(statement, ast.Pass):
                continue
            if isinstance(statement, ast.If):
                if not (
                    self._held_expression(statement.test)
                    and self._held_body(statement.body)
                    and self._held_body(statement.orelse)
                ):
                    return False
            elif isinstance(statement, ast.Assign):
                if not all(isinstance(target, ast.Name) for target in statement.targets):
                    return False
                if not self._held_expression(statement.value):
                    return False
            elif isinstance(statement, ast.AugAssign):
                if not isinstance(statement.target, ast.Name) or statement.target.id in self._untrusted_names():
                    return False
                if not self._held_expression(statement.value):
                    return False
            else:
                return False
        return True

    def _held_expression(self, expression: ast.expr) -> bool:
        """Whether every read in ``expression`` is a number wherever its
        statement does not raise: it is built only of comparisons, ``and`` /
        ``or`` / ``not``, arithmetic and whole-number literals over the block's
        own answer where that is ``None`` exactly under its choice
        (``exactly_none_under_its_choice``), variables that hold exactly a
        copy of it (``exact_copy_reads``), and variables the model holds for
        certain (none of ``_untrusted_names``). Anything else (a cell, a
        call, a ternary, another item's answer, an answer code writes, a
        variable another block binds) may be read as a number the runtime
        does not hold there."""
        builder = self._builder
        answers: set[int] = set()
        for node in ast.walk(expression):
            if isinstance(node, ast.Attribute):
                if not self.exactly_none_under_its_choice(node):
                    return False
                answers.add(id(node.value))
            elif isinstance(node, ast.Name):
                if id(node) in answers or id(node) in self.exact_copy_reads:
                    continue
                # A dunder name may be the interpreter's own, dropped between blocks.
                if node.id in builder.item_details or node.id in self._untrusted_names() or node.id.startswith("__"):
                    return False
            elif isinstance(node, ast.Constant):
                if type(node.value) is not int:
                    return False
            elif not isinstance(
                node,
                (
                    ast.BoolOp, ast.UnaryOp, ast.BinOp, ast.Compare, ast.List, ast.Tuple,
                    ast.boolop, ast.unaryop, ast.operator, ast.cmpop, ast.expr_context,
                ),
            ):
                return False
        return True

    def mark_ran(self, statement: ast.stmt, path: BoolRef | None) -> None:
        """Tie a nested statement's ``None`` mark to the path it ran on
        (``_lower_code_statements``): ``if False: x = q.outcome`` marks nothing."""
        ran = self._mark_ran.get(id(statement))
        if ran is not None:
            self._builder.codeblock_constraints.append(ran == (path if path is not None else BoolVal(True, self._builder.ctx)))

    def _none_choice(self, item_id: str) -> BoolRef | None:
        """When ``item_id`` reads ``None`` in this block: skipped or blank. A
        Textarea's text is opaque (no Int stands for it, ``_ast_to_z3``), so only
        its raises need the choice: a free Bool, the block's own Textarea
        included (it may be submitted blank). An answer code leaves unverified
        (``StaticBuilder._unverified_answers``) may hold text too, and reads
        the same way."""
        builder = self._builder
        if builder._is_textarea(item_id) or item_id in builder._unverified_answers:
            self._unmarked_items.add(item_id)
            return builder._not_asked_yet_choice(item_id)
        parts = []
        if builder._may_be_skipped(item_id, self._context):
            self._unmarked_items.add(item_id)
            parts.append(builder._skipped_choice(item_id))
        if builder._blank_candidate(item_id):
            self._blank[item_id] = builder._blank_choice(item_id)
            parts.append(self._blank[item_id])
        if builder._asked_after(item_id, self._context) or (
            item_id != self._context and builder._gate_may_reopen(item_id)
        ):
            # Not asked yet when this block runs (#2775): ``None`` whatever the
            # respondent answers afterwards, and no blank, so the runtime marks
            # nothing (``_unknown_after`` marks a presented item's ``None`` only).
            # So too an item skipped at its place that a codeBlock store may
            # open (#2806, ``_gate_may_reopen``): its one skip choice cannot be
            # ``None`` here and answered for a later reader.
            self._unmarked_items.add(item_id)
            parts.append(builder._not_asked_yet_choice(item_id))
        return builder._disjoin(parts) if parts else None

    def _in_annotation(self, node: ast.AST) -> bool:
        """Whether ``node`` is inside an ``AnnAssign`` annotation."""
        child, parent = node, self._parents.get(node)
        while parent is not None:
            if isinstance(parent, ast.AnnAssign) and parent.annotation is child:
                return True
            child, parent = parent, self._parents.get(parent)
        return False

    def _statement_of(self, node: ast.AST) -> ast.stmt:
        while not isinstance(node, ast.stmt):
            node = self._parents[node]
        return node

    def _effect(self, node: ast.AST) -> str:
        """``safe`` / ``copy`` / ``raise`` / ``other``: what Python does with
        ``node``'s ``None`` (see the class docstring)."""
        parent = self._parents.get(node)
        if isinstance(parent, ast.BinOp) or (isinstance(parent, ast.UnaryOp) and not isinstance(parent.op, ast.Not)):
            return "raise"
        if isinstance(parent, (ast.Attribute, ast.Subscript)) and parent.value is node:
            # ``None.low`` and ``None[0]`` raise as arithmetic on ``None`` does.
            return "raise"
        if isinstance(parent, ast.AugAssign):
            return "raise" if parent.value is node else "other"
        if isinstance(parent, (ast.Assign, ast.AnnAssign)):
            return "copy" if parent.value is node else "other"
        if isinstance(parent, self._TRUTH_STATEMENTS):
            return "safe" if parent.test is node else "other"
        if isinstance(parent, ast.IfExp) and parent.test is not node:
            # A branch's value is the ternary's; only a direct read's None is
            # lowered Python's way, so one compared or truth-tested through
            # the ternary is not (#1847).
            effect = self._effect(parent)
            return "other" if effect == "safe" else effect
        if isinstance(parent, ast.BoolOp):
            # ``a or b`` yields an operand's value unless its truth is all that is read.
            top = parent
            while isinstance(self._parents.get(top), ast.BoolOp):
                top = self._parents[top]
            holder = self._parents.get(top)
            truth = (
                (isinstance(holder, (ast.IfExp, *self._TRUTH_STATEMENTS)) and holder.test is top)
                or (isinstance(holder, ast.UnaryOp) and isinstance(holder.op, ast.Not))
            )
            return "safe" if truth else "other"
        if isinstance(parent, ast.stmt):
            return "other"
        if StaticBuilder._none_safe_read(node, self._parents):
            return "safe"
        if isinstance(parent, ast.Compare):
            chain = [parent.left, *parent.comparators]
            position = next(i for i, operand in enumerate(chain) if operand is node)
            touching = parent.ops[max(position - 1, 0) : position + 1]
            if all(isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)) for op in touching):
                return "raise"
        return "other"

    def _certainly_evaluated(self, node: ast.AST) -> bool:
        """Whether Python evaluates ``node`` whenever its statement runs: not
        in a ternary branch, a later ``and`` / ``or`` operand, a later link of
        a comparison chain, a comprehension or a lambda."""
        child, parent = node, self._parents.get(node)
        while parent is not None and not isinstance(parent, ast.stmt):
            if isinstance(parent, ast.IfExp) and parent.test is not child:
                return False
            if isinstance(parent, ast.BoolOp) and parent.values[0] is not child:
                return False
            if isinstance(parent, ast.Compare) and child is not parent.left and child is not parent.comparators[0]:
                return False
            if isinstance(
                parent, (ast.comprehension, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.Lambda)
            ):
                return False
            child, parent = parent, self._parents.get(parent)
        return True

    def _bounded_raise(
        self, certain: list[BoolRef], possible: list[BoolRef], *, unheld: bool = False
    ) -> BoolRef | None:
        """A raise that holds whenever ``certain`` does and only when one of
        ``certain + possible`` does: their disjunction when ``possible`` is
        empty (exact), else a fresh Bool between the two. ``unheld``: the
        model cannot tell when it raises (``note_unheld``), so the Bool has
        no upper bound."""
        builder = self._builder
        if not possible and not unheld:
            return builder._disjoin(certain) if certain else None
        builder._code_raise_count += 1
        # ``@`` cannot occur in an item id, so no item or variable shares the name.
        raised = Bool(f"raised@{self._context}#{builder._code_raise_count}", builder.ctx)
        if certain:
            builder.codeblock_constraints.append(Implies(builder._disjoin(certain), raised))
        if not unheld:
            bound = builder._disjoin(certain + possible)
            builder.codeblock_constraints.append(Implies(raised, bound))
            builder._raise_bounds[str(raised)] = bound
        return raised

    def _statement_raise(self, statement: ast.stmt) -> BoolRef | None:
        """Whether a simple statement raised on a ``None`` read."""
        if id(statement) not in self._raised:
            certain_ok = id(statement) in self._top_level
            certain, possible = [], []
            own = [] if id(statement) in self._formula_free else self._reads.get(id(statement), [])
            for _, effect, evaluated, choice in own:
                if effect == "raise" and evaluated and certain_ok:
                    certain.append(choice)
                elif effect in ("raise", "other"):
                    possible.append(choice)
            self._raised[id(statement)] = self._bounded_raise(
                certain, possible, unheld=id(statement) in self._unheld
            )
        return self._raised[id(statement)]

    def _top_level_raise(self, statement: ast.stmt) -> BoolRef | None:
        """Whether top-level ``statement`` stopped the block: its own raise for
        a simple one; for a compound one, a free Bool bounded by every read
        inside it that may raise (which of its statements ran is not
        modelled) and held by a raise of a top-level ``if``'s own test."""
        if not isinstance(statement, self._COMPOUND):
            return self._statement_raise(statement)
        if id(statement) not in self._compound_raised:
            possible = [
                choice
                for node_statement in ast.walk(statement)
                if isinstance(node_statement, ast.stmt)
                for _, effect, _, choice in self._reads.get(id(node_statement), [])
                if effect in ("raise", "other")
            ]
            # A top-level ``if`` always evaluates its test, so a raise there
            # stops the block whatever its branches hold.
            certain = []
            if isinstance(statement, ast.If) and id(statement) in self._top_level:
                tested = self._statement_raise(statement)
                certain = [] if tested is None else [tested]
            self._compound_raised[id(statement)] = self._bounded_raise(
                certain, possible, unheld=any(id(inner) in self._unheld for inner in ast.walk(statement))
            )
        return self._compound_raised[id(statement)]

    def _halted_within(self, statement: ast.stmt) -> list[BoolRef]:
        """The raises of the statements that run before ``statement`` inside the
        compound statements holding it: its earlier siblings in each enclosing
        body (a raise aborts the whole block, ``CodeExecutionError``, so a
        statement after a raising one in the same branch does not run). The
        enclosing ``if`` test's own raise needs nothing here: the branch
        paths exclude it (``_lower_code_statements``)."""
        raises: list[BoolRef] = []
        child, parent = statement, self._parents.get(statement)
        while isinstance(parent, ast.stmt):
            for field in ("body", "orelse", "finalbody", "handlers"):
                siblings = getattr(parent, field, None)
                if isinstance(siblings, list) and any(sibling is child for sibling in siblings):
                    for sibling in siblings:
                        if sibling is child:
                            break
                        if isinstance(sibling, ast.stmt):
                            raised = self._top_level_raise(sibling)
                            if raised is not None:
                                raises.append(raised)
                    break
            child, parent = parent, self._parents.get(parent)
        return raises

    def old_value(self, var_name: str) -> ExprRef | None:
        """The value variable ``var_name`` keeps when the assignment is not
        reached: its current version, or a fresh Int when it has none yet (an
        unbound name; no version is created, so the numbering stays).
        ``None`` when the block reads no item that may be ``None``."""
        builder = self._builder
        if not self._may_hold_back():
            return None
        if var_name in builder.version_map:
            return builder._get_current_z3_var(var_name)
        return self._unknown()

    def _may_hold_back(self) -> bool:
        """Whether this block reads something that may be ``None`` (an item,
        an answer list, a variable, one carried in: ``carries_in``) or may
        stop where the model cannot tell, so an assignment may not happen or
        may store an unknown (``old_value``, ``guarded``)."""
        return bool(self.choices or self._list_none or self._var_none or self.carries_in or self._unheld)

    def _unknown(self) -> ExprRef:
        builder = self._builder
        builder._code_raise_count += 1
        return Int(f"unknown@{self._context}#{builder._code_raise_count}", builder.ctx)

    def stop_before(self, statement: ast.stmt) -> BoolRef | None:
        """When the block stops before it reaches ``statement``; ``None`` when
        it never does here."""
        stops = [part for part in (self._halted_before(statement), *self._halted_within(statement)) if part is not None]
        return self._builder._disjoin(stops) if stops else None

    def stop(self, statement: ast.stmt) -> BoolRef | None:
        """When the block stops at or before ``statement`` (a raise in it
        or before it, ``guarded``); ``None`` when it never does here.
        codeInit, which reads no answer, stops only at a statement the model
        does not hold (``note_unheld``) and keeps what it bound before, as a
        codeBlock does."""
        stops = [
            part
            for part in (
                self._halted_before(statement),
                *self._halted_within(statement),
                self._statement_raise(statement),
            )
            if part is not None
        ]
        return self._builder._disjoin(stops) if stops else None

    def guarded(
        self, statement: ast.stmt, value: ExprRef | None, old: ExprRef | None, *, variable: bool = True
    ) -> ExprRef | None:
        """``value`` as the assignment ``statement`` leaves its target:
        ``old`` where the block stopped before it or at it, a fresh Int where
        its value reads a ``None`` no Int holds or, for a ``variable`` target
        (an outcome write carries no #1044 mark), where it is computed from a
        blank item; ``value`` itself when none can happen."""
        if value is None or old is None or not self._may_hold_back():
            return value
        stops = [
            part
            for part in (
                self._halted_before(statement),
                *self._halted_within(statement),
                self._statement_raise(statement),
            )
            if part is not None
        ]
        stop = self._builder._disjoin(stops) if stops else None
        value_node = statement.value
        flowing = [
            choice
            for node, effect, _, choice in self._reads.get(id(statement), [])
            if effect in ("copy", "other", "flow") and self._within(node, value_node)
        ]
        tainted = self._tainting_blanks(statement) if variable else []
        if (stop is not None or flowing or tainted) and value.sort() != old.sort():
            return None
        if flowing:
            value = If(self._builder._disjoin(flowing), self._unknown(), value)
        if stop is not None:
            value = If(stop, old, value)
        if tainted:
            value = If(self._builder._disjoin(tainted), self._unknown(), value)
        return value

    def stores_none(self, statement: ast.stmt) -> bool:
        """Whether the value ``statement`` assigns may be a ``None`` the
        runtime does not mark unknown: a copy of a skipped item's answer, of
        an unanswered cell, or of a variable of this block that carries one.
        No Int stands for it (``None`` is falsy and equals no number), so
        the version it fills is unverified. A blank answer's ``None`` is
        marked (#1044), and every leaf reading the variable is then unknown
        whatever it holds."""
        value = getattr(statement, "value", None)
        return value is not None and any(
            effect in ("copy", "other") and id(node) in self._unmarked and self._within(node, value)
            for node, effect, _, _ in self._reads.get(id(statement), [])
        )

    def _tainting_blanks(self, statement: ast.stmt) -> list[BoolRef]:
        """The blank choices that make ``statement``'s target unknown at
        runtime (``_unknown_after``): of the items its value reads, and those
        the test of an enclosing ``if`` / ``while`` (or a ``for`` iterable)
        reads."""
        sources = [(statement, statement.value)]
        child, parent = statement, self._parents.get(statement)
        while parent is not None:
            if isinstance(parent, (ast.If, ast.While)) and child is not parent.test:
                sources.append((parent, parent.test))
            elif isinstance(parent, (ast.For, ast.AsyncFor)) and child is not parent.iter:
                sources.append((parent, parent.iter))
            child, parent = parent, self._parents.get(parent)
        items = {
            outcome_ref_name(node)
            for holder, root in sources
            for node, _, _, _ in self._reads.get(id(holder), [])
            if self._within(node, root)
        }
        return [self._blank[item_id] for item_id in sorted(items - {None}) if item_id in self._blank]

    def _within(self, node: ast.AST, root: ast.AST) -> bool:
        while node is not None:
            if node is root:
                return True
            node = self._parents.get(node)
        return False


def _any(*parts: BoolRef | None) -> BoolRef | None:
    """Disjunction with ``None`` as False (``_UnknownMarks``)."""
    kept = [part for part in parts if part is not None and not is_false(part)]
    for part in kept:
        if is_true(part):
            return part
    if not kept:
        return None
    return kept[0] if len(kept) == 1 else Or(*kept)


def _all(*parts: BoolRef | None) -> BoolRef | None:
    """Conjunction with ``None`` as False (``_UnknownMarks``)."""
    if any(part is None or is_false(part) for part in parts):
        return None
    kept = [part for part in parts if not is_true(part)]
    if not kept:
        return parts[0]
    return kept[0] if len(kept) == 1 else And(*kept)


class _UnknownMarks:
    """Which variables one item's codeBlock marks unknown (#1044, #1844), as
    formulas: ``FlowProcessor``'s ``_unknown_after`` rule for rule, each of
    its sets replaced by a formula over the world's blank choices and the
    marks the variables carry into the block (``None`` is False, so a block
    that reads nothing that may be blank builds no formula at all).

    The runtime walks the statements statically, in order: a name assigned
    from an expression reading a blank item's ``.outcome`` or a marked
    variable (neither tested against None) is marked, any other assignment
    clears it; an assignment under an ``if`` / ``while`` test or a ``for``
    iterable reading such data is marked too; the bodies of an ``if`` /
    ``while`` / ``for`` / ``try`` are walked from the same marks and merged, a
    mark in ANY body staying whichever ran; a container mutated with such data
    is marked, never cleared. ``marked`` / ``cleared`` are the block's result;
    the caller keeps an incoming mark unless the block cleared it AND changed
    the value (``StaticBuilder._settle_marks``), as the runtime does.
    """

    def __init__(
        self,
        tree: ast.Module,
        entry: Callable[[str], BoolRef | None],
        blank: Callable[[str], BoolRef | None],
        true: BoolRef,
    ):
        self._entry = entry
        self._blank = blank
        self._true = true
        self.current: dict[str, BoolRef | None] = {}
        self.marked: dict[str, BoolRef | None] = {}
        self.cleared: dict[str, BoolRef | None] = {}
        self._walk(tree.body, None)

    def _not(self, part: BoolRef | None) -> BoolRef | None:
        if part is None or is_false(part):
            return self._true
        return None if is_true(part) else Not(part)

    def _current(self, name: str) -> BoolRef | None:
        return self.current[name] if name in self.current else self._entry(name)

    def _tainted(self, expr: ast.AST) -> BoolRef | None:
        items = outcome_reads(expr) - none_tested_outcomes(expr)
        names = name_reads(expr) - none_tested_names(expr)
        return _any(*(self._blank(item) for item in sorted(items)), *(self._current(n) for n in sorted(names)))

    @staticmethod
    def _stores(node: ast.AST) -> set[str]:
        return {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}

    @staticmethod
    def _mutated(node: ast.AST) -> set[str]:
        while isinstance(node, (ast.Subscript, ast.Attribute)):
            node = node.value
        return {node.id} if isinstance(node, ast.Name) else set()

    def _assign(self, names: set[str], tainted: BoolRef | None) -> None:
        for name in names:
            self.current[name] = tainted
            self.marked[name] = tainted
            self.cleared[name] = self._not(tainted)

    def _mutate(self, names: set[str], tainted: BoolRef | None) -> None:
        if tainted is None:
            return
        for name in names:
            self.current[name] = _any(self._current(name), tainted)
            self.marked[name] = _any(self.marked.get(name), tainted)
            self.cleared[name] = _all(self.cleared.get(name), self._not(tainted))

    def _alternatives(self, bodies: list[list[ast.stmt]], under: BoolRef | None) -> None:
        start = (dict(self.current), dict(self.marked), dict(self.cleared))
        results = []
        for body in bodies:
            self.current, self.marked, self.cleared = dict(start[0]), dict(start[1]), dict(start[2])
            self._walk(body, under)
            results.append((self.current, self.marked, self.cleared))
        names = set().union(*(set(r[0]) | set(r[1]) | set(r[2]) for r in results))
        current, marked, cleared = {}, {}, {}
        for name in names:
            current[name] = _any(*(r[0][name] if name in r[0] else self._entry(name) for r in results))
            marked[name] = _any(*(r[1].get(name) for r in results))
            cleared[name] = _all(_any(*(r[2].get(name) for r in results)), self._not(marked[name]))
        self.current, self.marked, self.cleared = current, marked, cleared

    def _walk(self, statements: list[ast.stmt], under: BoolRef | None) -> None:
        for st in statements:
            if isinstance(st, (ast.Assign, ast.AnnAssign)):
                targets = st.targets if isinstance(st, ast.Assign) else [st.target]
                tainted = _any(under, self._tainted(st.value) if st.value is not None else None)
                self._assign(set().union(*(self._stores(t) for t in targets)), tainted)
                self._mutate(set().union(*(self._mutated(t) for t in targets)), tainted)
            elif isinstance(st, ast.AugAssign):
                names = self._stores(st.target)
                self._assign(names, _any(under, *(self._current(n) for n in sorted(names)), self._tainted(st.value)))
                self._mutate(self._mutated(st.target), _any(under, self._tainted(st.value)))
            elif isinstance(st, ast.Expr) and isinstance(st.value, ast.Call) and isinstance(st.value.func, ast.Attribute):
                self._mutate(self._mutated(st.value.func.value), _any(under, self._tainted(st.value)))
            elif isinstance(st, (ast.If, ast.While)):
                self._alternatives([st.body, st.orelse], _any(under, self._tainted(st.test)))
            elif isinstance(st, ast.For):
                branch = _any(under, self._tainted(st.iter))
                self._assign(self._stores(st.target), branch)
                self._alternatives([st.body, st.orelse], branch)
            elif isinstance(st, ast.With):
                self._walk(st.body, under)
            elif isinstance(st, ast.Try):
                self._alternatives([st.body + st.orelse, *(handler.body for handler in st.handlers)], under)
                self._walk(st.finalbody, under)


def _safe_eval_names() -> frozenset[str]:
    """The builtin + module names the ``PythonRunner`` sandbox exposes, so the
    undefined-name lint's known names never drift from what the runner binds."""
    # Local import avoids a core↔z3 import cycle at module load; by the time
    # a build runs, both packages are fully imported.
    from askalot_qml.core.python_runner import sandbox_names

    return sandbox_names()


# The two named ends of a Range answer, in pair order (#1755): the fields of
# ``core.controls.RangeValue``, which this module cannot import at load time
# (``askalot_qml.core`` imports the engine, which imports this builder).
# ``TestRangeNamedEnds`` holds the two in step.
_RANGE_ENDS = ("low", "high")

# A condition's kind decides how a raise on a skipped item's None counts:
# False for a precondition, waived for a postcondition (#1775), where a raise on
# the item's own missing answer refuses instead (``_Outcome.admitted``, #3005).
ConditionKind = Literal["precondition", "postcondition"]


_ORDERING_OPS = (ast.Lt, ast.LtE, ast.Gt, ast.GtE)


#: One read that raises, on the condition leaf it stops (``_place_raises``): the
#: operand of the comparison that holds it (None for a truth-tested leaf),
#: whether evaluating that operand raises, the choice under which it is
#: ``None``, and whether it reads the answer of the condition's own item.
_PlacedRaise = tuple[int | None, bool, BoolRef, bool]


@dataclass(frozen=True)
class _Outcome:
    """How one node of a condition evaluates at runtime, two-valued (#1779).

    The runtime (``FlowProcessor._evaluate_three_valued``) gives each node one
    of four results: True, False, unknown (a leaf reads a blank item, #1784)
    or a raise (a read of a skipped item's None, #1775). ``true`` and
    ``accepted`` (not False: True, unknown or a raise) say which, with
    ``raises`` the raise itself (``None``: the node cannot raise). A part
    reached only after an unknown sibling does not raise there, it is unknown
    too, so a junction that may raise also carries ``lenient``: its
    ``(true, accepted)`` evaluated that way; ``None`` when it equals the strict
    pair (a leaf, or nothing below can raise).

    The kind applies once, at the root: a precondition holds on ``true``
    (unknown and a raise fail it), a postcondition on ``admitted`` (both waive
    it, but a raise on the item's own missing answer, ``refuses``, which the
    runtime refuses with the hint, #3005).
    """

    true: BoolRef
    accepted: BoolRef
    raises: BoolRef | None = None
    lenient: tuple[BoolRef, BoolRef] | None = None
    refuses: BoolRef | None = None
    #: Never unknown, and raising only where it ``refuses``: either True or
    #: turned down, so ``admitted`` is ``true`` itself.
    settled: bool = False

    @property
    def admitted(self) -> BoolRef:
        if self.settled:
            return self.true
        return self.accepted if self.refuses is None else And(self.accepted, Not(self.refuses))

    @property
    def lenient_true(self) -> BoolRef:
        return self.true if self.lenient is None else self.lenient[0]

    @property
    def lenient_accepted(self) -> BoolRef:
        return self.accepted if self.lenient is None else self.lenient[1]


def _outcome_not(operand: _Outcome) -> _Outcome:
    """``not A``: True and False swap, a raise passes through."""
    lenient = None
    if operand.lenient is not None:
        lenient = (Not(operand.lenient_accepted), Not(operand.lenient_true))
    return _Outcome(Not(operand.accepted), Not(operand.true), operand.raises, lenient, operand.refuses, operand.settled)


def _outcome_junction(is_and: bool, parts: list[_Outcome]) -> _Outcome:
    """``and`` / ``or`` over ``parts``, left to right as the runtime
    short-circuits: a raise ends the evaluation, a part reached after an
    unknown one is evaluated leniently (its raise is unknown too), and
    ``and`` is settled by a False part, ``or`` by a True one, after an
    unknown part as well (Kleene)."""
    if all(part.raises is None and part.lenient is None for part in parts):
        join = And if is_and else Or
        return _Outcome(
            join(*[p.true for p in parts]),
            join(*[p.accepted for p in parts]),
            settled=all(part.settled for part in parts),
        )
    acc = parts[0]
    for part in parts[1:]:
        acc = _outcome_pair(is_and, acc, part)
    if is_and:
        # The same formula without the nesting: a rule over every cell of a
        # large grid is undecided in time when each cell sits one level deeper.
        acc = replace(acc, true=And(*[part.true for part in parts]))
    return acc


def _outcome_pair(is_and: bool, a: _Outcome, b: _Outcome) -> _Outcome:
    """``a and b`` / ``a or b`` (``_outcome_junction``). With F = not accepted
    and U = neither True, False nor a raise: ``and`` is True on T(a) ∧ T(b),
    False on F(a) ∨ (T(a) ∧ F(b)) ∨ (U(a) ∧ lenient F(b)), and raises on
    R(a) ∨ (T(a) ∧ R(b)); ``or`` is the dual (True on T(a) ∨ (F(a) ∧ T(b)) ∨
    (U(a) ∧ lenient T(b)), False on F(a) ∧ F(b), raising on R(a) ∨ (F(a) ∧ R(b)))."""
    ctx = a.true.ctx
    a_raises = a.raises if a.raises is not None else BoolVal(False, ctx)
    a_unknown = And(Not(a.true), a.accepted, Not(a_raises))
    if is_and:
        true = And(a.true, b.true)
        false = Or(Not(a.accepted), And(a.true, Not(b.accepted)), And(a_unknown, Not(b.lenient_accepted)))
        accepted = Not(false)
        continued = a.true
        lenient = (And(a.lenient_true, b.lenient_true), And(a.lenient_accepted, b.lenient_accepted))
    else:
        true = Or(a.true, And(Not(a.accepted), b.true), And(a_unknown, b.lenient_true))
        accepted = Or(a.accepted, b.accepted)
        continued = Not(a.accepted)
        lenient = (Or(a.lenient_true, b.lenient_true), Or(a.lenient_accepted, b.lenient_accepted))

    def reached(first: BoolRef | None, second: BoolRef | None) -> BoolRef | None:
        parts = [p for p in (first, None if second is None else And(continued, second)) if p is not None]
        return None if not parts else parts[0] if len(parts) == 1 else Or(*parts)

    return _Outcome(
        true,
        accepted,
        reached(a.raises, b.raises),
        lenient,
        reached(a.refuses, b.refuses),
        a.settled and b.settled,
    )


def _require_condition_kind(kind: str) -> None:
    """Refuse an unknown condition kind. Called outside the lowering's
    ``except Exception`` guards, which would turn it into a silent drop."""
    if kind not in ("precondition", "postcondition"):
        raise ValueError(f"unknown condition kind {kind!r}")


def _is_call_to(node: ast.Call, names: tuple[str, ...]) -> bool:
    """Whether ``node`` calls one of the builtins ``names`` by its bare name."""
    return isinstance(node.func, ast.Name) and node.func.id in names and not node.keywords


def _is_boolean_valued(node: ast.AST) -> bool:
    """Whether Python evaluates ``node`` to a bool: a comparison, a ``not``, a
    bool literal, or ``and`` / ``or`` over those (which otherwise return an operand)."""
    if isinstance(node, ast.Compare) or (
        isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not)
    ):
        return True
    if isinstance(node, ast.Constant):
        return isinstance(node.value, bool)
    if isinstance(node, ast.BoolOp):
        return all(_is_boolean_valued(value) for value in node.values)
    return False


class StaticBuilder:
    """
    Manages Static Single Assignment versioning and Z3 constraint generation.

    This class provides the foundation for Z3-driven questionnaire analysis by:
    1. Creating SSA versions for all variable assignments
    2. Building Z3 constraints from preconditions, postconditions, and code blocks
    3. Lowering them in the asking order its ``topology`` gives (file
       order), the order the interview asks
    4. Providing compatibility interface for ItemClassifier
    """

    def __init__(self, questionnaire_state: QMLState):
        """Initialize StaticBuilder with questionnaire state and build constraints."""
        self.logger = logging.getLogger(__name__)
        self.state = questionnaire_state
        # Author code parsed once (``_parsed``): it depends on the
        # questionnaire alone, so it outlives a rebuild (``_reset_build_state``).
        self._parse_cache: dict[tuple[str, str], ast.AST | None] = {}
        # Each condition with its folds unfolded (``condition_tree``), by its text.
        self._conditions: dict[str, Condition | None] = {}
        self._fold_lengths: dict[tuple[str, str], int] | None = None
        # Each condition's judgement against the verified grammar
        # (``_outside_grammar``), by its text, and the item ids (all, then the
        # Textarea, Checkbox and Range ones) the judgement needs, and each Checkbox's declared bits
        # (``_checkbox_masks``); all depend on the questionnaire alone.
        self._grammar_verdicts: dict[str, str | None] = {}
        self._grammar_kinds: tuple[Any, ...] | None = None
        self._exponents: dict[str, tuple[int, ...]] | None = None
        # Each code statement's judgement against the code grammar
        # (``_code_outside``), by node, kept with the parse cache that pins it.
        self._code_verdicts: dict[int, tuple[ast.AST, str | None]] = {}
        self._rebound: frozenset[str] | None = None
        self._checkbox_mask_cache: dict[str, int] | None = None
        # A chained assignment's read of its first target, per target node
        # (``_read_back``), kept with the parse cache that pins the target.
        self._read_backs: dict[int, tuple[ast.expr, ast.expr]] = {}
        self._runner: Any = None
        # The items whose answer some code may leave outside the verified
        # whole-number forms, each with the construct that did
        # (``_unfollowed_answer_stores``, ``_judge_answer_store``). It only
        # grows, and a build that adds to it runs again (``_build``), so the
        # build that stands read every such answer as unverified from its
        # first statement. ``_outside_stores``: per codeBlock, the items it
        # may store into where the lowering does not follow.
        self._outside_stores: dict[str, frozenset[str]] = {}
        # The items a statement of codeInit outside the code grammar reaches.
        self._init_reaches: frozenset[str] = frozenset()
        self._aliased_items: frozenset[str] = frozenset()
        self._unverified_answers: dict[str, str] = self._unfollowed_answer_stores()
        # A Comment takes no answer (#2778): the runtime reads its outcome as
        # None, unknown where it was presented and plain Python None where a
        # gate skipped it, which no answer version holds. Every read of it is
        # unverified, so a condition reading it is left out with a finding.
        for item in self.state.get_all_items():
            if item.get("kind") == "Comment" and item.get("id"):
                self._unverified_answers.setdefault(item["id"], _COMMENT_ANSWER)
        # Each (codeBlock's item, item whose answer it reads) pair a build
        # met, and those of them some build's walk asked in that order: the
        # read item after the block's own (``_asked_after``,
        # ``_note_walk_order``, #2775; ``_build`` says when a build runs again).
        self._code_answer_reads: set[tuple[str, str]] = set()
        # Per (Roster, variable), why a version its own codeBlocks write is no
        # verified whole number: the next iteration's code may read it at its
        # first statement (``_version_constructs``). Grows as those above do.
        self._carried_constructs: dict[tuple[str, str], tuple[str, ...]] = {}
        self._code_roster: str | None = None
        self._entering_roster = False
        self._later_reads: set[tuple[str, str]] = set()
        self._possibly_none: frozenset[str] | None = None
        self._whole_number_items: frozenset[str] | None = None
        self._compiles: bool | None = None
        self._init_unbound: frozenset[str] | None = None
        self._code_simple: bool | None = None
        self._bound_by: dict[str, set[str | None]] | None = None
        # The asking order depends on the text alone, so it outlives a rebuild.
        self._topology = None
        self._reset_build_state()
        self._build()

    def _reset_build_state(self) -> None:
        """Every field one build fills, empty. ``_build`` calls it again before
        a build in the same order that knows more unverified answers or later
        reads, so nothing of the first build (its Z3 context, versions,
        constraints, graph) survives into it."""
        # Isolated Z3 context for thread safety.
        # Z3's global context (main_ctx) is not thread-safe — background threads
        # (watchdog, IPC) can trigger Python GC which corrupts shared AST state.
        # Each StaticBuilder gets its own context so all Z3 objects are isolated.
        self.ctx = Context()
        # Bounds every solver check of this analysis, and records what it left
        # undecided (#2561, z3/solver_budget.py).
        self.solver_budget = SolverBudget()

        # SSA version tracking: variable_name -> current_version
        self.version_map: dict[str, int] = {}

        # SSA variable history: variable_name -> [(version, context_item_id)]
        self.version_history: dict[str, list[tuple[int, str]]] = {}

        # Z3 variables for SSA versions
        self.z3_vars: dict[str, ExprRef] = {}  # "var_name_version" -> z3_var

        # Item outcome variables (special handling)
        self.item_vars: dict[str, ExprRef] = {}  # item_id -> z3_var

        # Per-answer variables of a list outcome; such an item has NO scalar in
        # self.item_vars. A MatrixQuestion holds one Z3 Int per (row, col),
        # read by ``X.outcome[j][k]``; a QuestionGroup one per question,
        # ``item_{id}@{i}`` keyed (i,), read by ``X.outcome[i]`` (#184). A
        # Range answer is a [low, high] pair (#1474), so a Range matrix cell is
        # keyed (row, col, end) and a Range group answer (i, end), with end
        # 0 / 1 named by ``_range_end_names``; a read that stops at the pair
        # finds no cell, which is what makes a bare Range cell (or a fold over
        # Range cells) a coverage gap.
        self.item_cells: dict[str, dict[tuple[int, ...], ExprRef]] = {}
        self.question_groups: set[str] = set()
        # MatrixQuestion ids, so ``_unlowered_matrix_reads`` walks only when one exists.
        self.matrices: set[str] = set()

        # Range Question ends (#1474). A Range answer is a ``[low, high]``
        # pair, so a Range Question holds two Ints, ``item_{id}@lo`` and
        # ``item_{id}@hi`` (see ``_range_end_names``), here instead of a scalar in ``item_vars``. Only
        # ``X.outcome.low`` / ``X.outcome.high`` lower onto them (#1755); a bare
        # ``X.outcome`` has no number to stand for and stays unlowered.
        self.item_pairs: dict[str, tuple[ExprRef, ExprRef]] = {}


        # The visited-sentinel floor of each Range Question: ``lo >= min``
        # when the control declares a numeric ``min`` (see _visited_sentinel).
        self._pair_floor: dict[str, int | float] = {}

        # Answeredness (#1250), see ``_lower_none_test``: the items the predicate
        # being lowered may None-test, and its answered Bool per item.
        self._none_guarded: set[str] = set()
        # The reads of the codeBlock being lowered (``_process_code_block``).
        self._code_reads: _CodeReads | None = None
        self._predicate_answered: dict[str, BoolRef] = {}
        self._predicate_reads_variables = False
        self._answered_count = 0
        # Each minted ``answered@X#n``: (X, the item whose condition minted it),
        # for ``answered_mint``; and ``answered_by_world`` per (item, skippable).
        self._answered_minted: dict[str, tuple[str, str]] = {}
        self._answered_by_world: dict[tuple[str, bool], BoolRef | None] = {}
        # The item whose condition ``_lower_predicate`` is lowering.
        self._predicate_context = ""
        # Skipped reads (#1769), see ``_lower_predicate``: the items whose
        # unasked ``None`` the predicate being lowered can see, with their skip
        # choice, and the one choice per item (``_skipped_choice``).
        self._predicate_skipped: dict[str, BoolRef] = {}
        # #184 / #1780: whether a predicate is being lowered (a QuestionGroup
        # answer lowers only there, ``_group_cells``); the answer-list reads
        # of the predicate that are None-safe on an unanswered slot; the
        # QuestionGroups and matrices its None tests may model, with their
        # None choice; and the one unanswered choice per group answer or
        # matrix cell (``_slot_choice``).
        self._lowering_predicate = False
        self._predicate_slot_safe: set[int] = set()
        # The codeBlock answer reads that hold a number for certain, read
        # after the block stored one there (``_CodeReads.held_reads``, #2773).
        self._predicate_held: set[int] = set()
        self._predicate_list_none: dict[str, BoolRef] = {}
        self._slot_choices: dict[tuple[str | int, ...], BoolRef] = {}
        self._skip_choices: dict[str, BoolRef] = {}
        self._skipped_count = 0
        # #2258: the variable versions an assignment that certainly runs made
        # (``_binds_for_certain``), the variables some code may leave holding
        # no whole number (``_non_number_variables``, computed once), the
        # names any code assigns (``_assigned_names``, computed once), and the
        # per-predicate choices of a variable read raising (``_unbound_reads``).
        self._binding_versions: set[tuple[str, int]] = set()
        # Per (item, variable), when the walk through its codeBlock takes the
        # branches that hold each assignment and each read of the variable, and
        # when the assignment runs, no statement having stopped the block; None
        # where the model cannot tell (``binds_when``, ``reads_when``).
        self._assignment_runs: dict[tuple[str, str], list[tuple[BoolRef | None, BoolRef | None]]] = {}
        self._code_read_paths: dict[tuple[str, str], list[BoolRef | None]] = {}
        # The names each statement of the block being lowered may read before
        # the block has bound them (``unbound_reads``).
        self._unbound_names: dict[ast.stmt, set[str]] = {}
        self._non_numbers: tuple[frozenset[str], frozenset[str]] | None = None
        self._blank_non_numbers: tuple[frozenset[str], frozenset[str]] | None = None
        self._answer_nones: frozenset[str] | None = None
        self._reopenable: frozenset[str] | None = None
        self._copied_nones: frozenset[str] | None = None
        self._variable_stores: list[tuple[str, ast.AST | None, str]] = []
        self._assigned: frozenset[str] | None = None
        self._deleted: frozenset[str] | None = None
        self._init_bound: frozenset[str] | None = None
        self._variable_raise_count = 0
        # What each ``raised@`` Bool with an upper bound holds only under
        # (``_CodeReads._bounded_raise``, ``cannot_raise``).
        self._raise_bounds: dict[str, BoolRef] = {}
        self._fresh_skip_choices: dict[str, list[BoolRef]] = {}
        self._code_written: set[str] | None = None
        # #2300: per code-written matrix, the cells no code may reach
        # (``_unwritten_cells``), computed once.
        self._unwritten_cell_census: dict[str, frozenset[tuple[int, int]]] | None = None
        # Blank answers (#1784), see ``_blank_choice``: the one choice per item,
        # a code-written item's per-predicate choices, the choices of the
        # predicate being lowered, and whether that predicate models a blank at
        # all (a codeBlock ``if`` guard runs plain Python and does not).
        self._blank_choices: dict[str, BoolRef] = {}
        self._fresh_blank_choices: dict[str, list[BoolRef]] = {}
        self._blank_count = 0
        self._predicate_blank: dict[str, BoolRef] = {}
        self._model_blank = True
        # Admissibility of a blank (``_blank_acceptance``): the item whose own
        # postconditions are being lowered with its outcome ``None``, and each
        # item's acceptance formula (``None`` while it is being computed).
        self._own_none: str | None = None
        self._blank_acceptances: dict[str, BoolRef | None] = {}
        # Each item's ``version_map`` at its submission, before its own
        # codeBlock runs: the variable versions its postconditions read, at
        # the build and in its acceptance. Acceptance is computed only once the
        # build is complete.
        self._submission_versions: dict[str, dict[str, int]] = {}
        # Code-written answers (#2257, D122): every codeBlock write into a
        # scalar or Range Question's answer or a matrix cell, made once the
        # walk has asked the item, is a version of its own
        # (``_version_answer``), in build order with its writer, keyed by the
        # item id or ``(matrix id, cell)`` (``_AnswerKey``); ``_answer_now``
        # is the version a read sees now (no entry: the submitted answer,
        # ``_submitted_answer``).
        self._answer_versions: dict[_AnswerKey, list[tuple[ExprRef | tuple[ExprRef, ExprRef], str]]] = {}
        self._answer_now: dict[_AnswerKey, ExprRef | tuple[ExprRef, ExprRef]] = {}
        # Their write constraints, which both bases take where the walk keeps
        # the build's order (``_held_answer_constraints``, computed once).
        self._answer_constraints: list[BoolRef] = []
        self._held_answers: list[BoolRef] | None = None
        # Variables an own-condition compile reads as a fresh Int, and the
        # navigation order it judges against (``_runtime_versions``).
        self._open_reads: dict[str, ExprRef] = {}
        self._navigation_positions: dict[str, int] | None = None
        # Per item, computed once: an open variable is one Int for every
        # compile of that item's conditions (its pre- and postcondition alike).
        self._runtime_version_cache: dict[
            str, tuple[dict[str, int], dict[str, ExprRef], dict[_AnswerKey, ExprRef | tuple[ExprRef, ExprRef]]]
        ] = {}
        # The same with what a later codeBlock may write read free (#2260,
        # ``_late_versions``), per item.
        self._late_written_cache: dict[
            str, tuple[set[str], dict[_AnswerKey, list[ExprRef | tuple[ExprRef, ExprRef]]], dict[str, list[int]]]
        ] = {}
        self._re_askable_items: dict[bool, frozenset[str]] = {}
        self._climbing: frozenset[str] | None = None
        # #2259: per item, when each codeBlock store before the walk asks it
        # happened (``_note_pre_store``), by statement; and whether the block
        # being lowered may have raised where the model cannot tell.
        self._pre_stores: dict[str, dict[int, BoolRef]] = {}
        self._block_unheld = False
        # Whether the statement being lowered gets no formula (``_lower_code_statements``).
        self._formula_free = False
        self._place_gates: dict[
            str, tuple[BoolRef, bool, tuple[_ConditionGap, ...]]
        ] = {}
        # The same gates without the code-answered conjunct (#2259,
        # ``answered_by_code_only``).
        self._place_gates_uncoded: dict[str, BoolRef] = {}
        self._uncoded_gates: dict[str, BoolRef] = {}
        # Whether the predicate being lowered reads the later state (#2260).
        self._lowering_late = False
        # Whether the conditions being compiled are an item's own
        # postconditions read for their truth (``compile_postcondition_truth``).
        self._lowering_truth = False
        # Per item, what its later state's accumulators may be (``_late_versions``).
        self._late_candidates: dict[str, BoolRef] = {}
        self._late_version_cache: dict[
            str, tuple[dict[str, int], dict[str, ExprRef], dict[_AnswerKey, ExprRef | tuple[ExprRef, ExprRef]]]
        ] = {}
        # Each compile after the build (``_compile_conditions``), keyed by what
        # it reads: ``(item_id, predicates in order, kind, blank, whether a
        # postcondition's truth)`` -> ``(formula, exact, each condition's gap,
        # what the lowering minted fresh with its makers)``.
        self._compiled_conditions: dict[
            tuple[str, tuple[str, ...], str, bool, bool],
            tuple[BoolRef, bool, tuple[_ConditionGap, ...], tuple[tuple[Any, Callable[[], Any]], ...]],
        ] = {}
        # The fresh symbols a cached compile's lowering mints (``_mint``), while
        # one is recording; ``None`` otherwise.
        self._minting: list[tuple[Any, Callable[[], Any]]] | None = None
        self._built = False
        # The names a widened statement reads as its own loop's target
        # (``_widen_code_statement``), which make no dependency.
        self._loop_local: frozenset[int] = frozenset()
        # #1844: per SSA version (``_ssa_key``), when the runtime may mark it
        # unknown (computed from a blank answer, #1044), as ``_UnknownMarks``
        # builds it; a version missing here is never marked.
        self._marks: dict[str, BoolRef] = {}
        # Fresh raise Bools and unknown Ints of codeBlock reads (#1776, ``_CodeReads``).
        self._code_raise_count = 0
        # #2492: per SSA version (``_ssa_key``), why it is no verified whole
        # number: the construct a codeBlock or codeInit computed it with that
        # the model does not lower (a loop, an unpacking, a call such as
        # ``bool()`` or ``len()``, text, ``None``), or that a version, an
        # answer or an ``if`` test it was computed from or under carries
        # (``_register_variable_assignment``). A version is trusted to be the
        # whole number the model gives it only when it was written in a form
        # the lowering holds, over verified versions and answers. No Int
        # stands for anything else: text is falsy and equals no number, an
        # ordering on it raises, and ``None`` likewise. So a condition reading
        # an unverified version or answer is left out of every formula whole
        # (``_unverified_condition_reads``); ``_unverified_reads`` collects
        # what the condition being compiled read that way, and its gap names
        # them (``inexact_condition``).
        self._unverified_versions: dict[str, tuple[str, ...]] = {}
        self._unverified_reads: list[str] | None = None
        # Whether the predicate being compiled failed (``_compile_predicate``).
        self._compile_failed = False
        # Whether the last ``_compile_predicate`` failed, and the variables it
        # read at a version the model does not lower.
        self._last_compile: tuple[bool, list[str]] = (False, [])

        # Domain constraints D_i(S_i) - only min/max and enumeration constraints
        # These define the valid value space for each item variable
        # This is B as defined in the thesis: B := ∧_i D_i(S_i)
        self.domain_constraints: list[BoolRef] = []

        # CodeBlock constraints - SSA assignments from codeBlock execution
        # These define relationships between computed variables and item outcomes
        # e.g., var1 = q1.outcome + q2.outcome
        self.codeblock_constraints: list[BoolRef] = []

        # U2: per-variable codeInit constant constraints (``var_i == literal``),
        # keyed by variable name. A subset of ``codeblock_constraints`` — the
        # unconditional codeInit assignments only (never the ``Implies(item >= 0,
        # …)``-guarded codeBlock ones). ``get_reachability_base`` conjoins the
        # entries of *frozen* variables (assigned only in codeInit, never in a
        # codeBlock) into the precondition-reachability base so a gate on a
        # never-reassigned constant is statically decidable (NEVER / ALWAYS)
        # instead of a free symbol (CONDITIONAL). Populated in
        # ``_register_variable_assignment``; frozen-ness resolved lazily against
        # ``version_history`` at accessor time (a later codeBlock assignment to
        # the same name un-freezes it).
        self.codeinit_constant_constraints: dict[str, list[BoolRef]] = {}

        # The gated writes of plain items' codeBlocks (``_gated_write``), keyed
        # by variable name: ``(version, current, before, ran, constraints)``,
        # the constraints a subset of ``codeblock_constraints``.
        # ``get_full_base`` leaves out those of an accumulator the walk may
        # write out of file order (``_reordered_accumulators``) and frees the
        # value of a write that may read a later state (``_late_valued_writes``,
        # #2835).
        self._variable_write_constraints: dict[
            str, list[tuple[int, ExprRef, ExprRef | None, BoolRef, list[BoolRef]]]
        ] = {}
        self._reordered: frozenset[str] | None = None
        self._late_valued: frozenset[tuple[str, int]] | None = None

        # Behavioral constraints from preconditions and postconditions,
        # used for constraint verification
        # NOTE: These are kept separate from codeblock_constraints for validation
        self.constraints: list[BoolRef] = []

        # What the lowering read (items and variables as nodes; keys an item
        # id or "var:variable_name"): each condition's and iterateOver's reads,
        # each answer store's, and each variable version's value reads. Nothing
        # orders by it, the asking order is the text census's (``topology``);
        # it is the record ``test_asking_order_agrees_with_the_build.py``
        # holds the census to, and the versions' construct inheritance reads it.
        self.dependency_graph: dict[str, set[str]] = {}

        # The same ``var:`` edges split by writer (#1891): per variable, each
        # assignment's context (``"__init__"`` or the item id) and the
        # dependencies of the value it assigns, which tells the model which
        # writers it lowered (``_unmodelled_writers``).
        self._variable_writers: dict[str, list[tuple[str, frozenset[str]]]] = {}
        self._assignment_values: list[tuple[str, int, str, ExprRef | None, frozenset[str]]] = []
        self._accumulator_constraints: list[BoolRef] | None = None

        # Track which item defines each variable version
        self.variable_definitions: dict[tuple[str, int], str] = {}

        # ItemClassifier compatibility - item details and order
        self.item_details: dict[str, dict[str, Any]] = {}  # Maps item_id to item details
        self.item_order: list[str] = []  # Processing order for ItemClassifier

        # R13: coverage gaps. When ``_ast_to_z3_bool`` returns ``None`` on a
        # condition whose AST contains a clearly-intended-as-constraint node
        # (Call / ListComp / GeneratorExp / Subscript), we record the gap so
        # ``ItemClassifier`` can surface it in its per-item classification and
        # ``validate_qml_file`` can pass it through to authors.
        # Shape: ``{item_id: [{"kind": str, "condition_idx": int, "unsupported_nodes": List[str]}, ...]}``
        #
        # The U1 undefined-name lint reuses this same channel (as
        # ``group_dependency`` already does): a phantom identifier is recorded as
        # ``{"kind": "undefined_name", "identifier": str, "condition_kind":
        # "precondition"|"postcondition"|"codeBlock", "suggested_outcome":
        # str | None}`` under the owning item_id (or block_id for block-level
        # conditions), so it flows builder → ItemClassifier → to_issues unchanged.
        self.coverage_gaps: dict[str, list[dict[str, Any]]] = {}

        # U1 → U3 handoff: per-variable read/write census, keyed by variable name
        # (codeInit/codeBlock assignment targets; never item ids or phantom
        # names). Populated by the ``_detect_undefined_names_and_census`` post-pass.
        # Shape per variable:
        #   {"assignments": [{"context": "codeInit"|item_id,
        #                     "bare_outcome_item": item_id | None}, ...],
        #    "reads": int}   # Load references across predicates + code
        # ``bare_outcome_item`` is the item X when the assignment is exactly
        # ``var = X.outcome`` (the pass-through-alias signal U3 keys on); any
        # transformation or a second assignment leaves it None / exempts the var.
        self.variable_census: dict[str, dict[str, Any]] = {}

        # ------------------------------------------------------------------
        # U2: shared conditionally-present Z3 primitive.
        #
        # ``present(item, k)`` is a per-(item, selection/iteration-index ``k``)
        # Bool that gates that (item, k)'s domain/precondition/postcondition
        # constraints. It models *item absence* — "this item may or may not be
        # asked for selection index k" — which is a strictly different
        # question from ``_visited_sentinel`` (which gates conditions on
        # *visitation*, i.e. "given the item was reached, its conditions
        # hold"). Both gates compose: an item that is present AND visited
        # carries its conditions; an absent item carries none.
        #
        # **Sort decision (deferred-to-implementation, settled here against
        # the ``_visited_sentinel`` precedent):** ``_visited_sentinel``
        # returns a single ``BoolRef`` for both scalar and matrix items —
        # ``item_var >= 0`` for scalars, ``BoolVal(True)`` for matrices — and
        # does *not* split into two sorts. It splits *values* only because its
        # antecedent is *derived from the item's scalar outcome var*, which
        # matrix items lack. ``present`` is an INDEPENDENT gating Bool, not
        # derived from any outcome var, so the scalar/matrix distinction is
        # irrelevant to it. We therefore use ONE Bool sort across scalar and
        # matrix items: ``Bool(f"present_{item_id}_k{k}", ctx)``. This is the
        # cleaner choice and introduces zero sort-mixing surface (consistent
        # with the no-BitVec / Int-only decision in the plan).
        #
        # ``_present_vars`` is the lazily-populated cache of these Bools.
        # ``_conditionally_present`` is the classification-safety tag set:
        # any (item_id, k) registered here may be "absent because not drawn / bit
        # unset" — ItemClassifier MUST NOT call it ALWAYS, nor
        # PathBasedValidator dead code. With no registrations (every path off a capped Group /
        # Roster, i.e. all of U2 standalone) the antecedent degrades to the
        # literal True and the primitive is a proven no-op.
        #
        # ``k is None`` is the canonical "single, unconditional selection"
        # key — used by the dedicated wrapping pass below so Group and Roster
        # items share one code path. The Roster bit-guard unroll calls
        # ``mark_conditionally_present(item_id, k)`` with a concrete int
        # ``k`` to wire per-iteration constraints; off that path this is
        # inert.
        self._present_vars: dict[tuple[str, int | None], BoolRef] = {}
        self._conditionally_present: set[tuple[str, int | None]] = set()
        # Fast O(1) item_id-only lookup for is_conditionally_present. Kept in
        # sync with _conditionally_present by mark_conditionally_present.
        self._conditionally_present_item_ids: set[str] = set()
        # #2792: per Roster block, when its pass asks at least one iteration
        # (``_lower_roster_masks``), ``None`` where the model does not hold its
        # mask; per item, that or its capped Group's (``_presence``); per Roster
        # block, whether every walk that reaches it enters it, and per item,
        # whether every walk its gate lets through presents it
        # (``_always_presented``); and how many items' implications the solver
        # of that proof holds (``_entry_solver``).
        self._roster_presence: dict[str, BoolRef | None] = {}
        # Per Roster block whose mask the model does not hold, the finding that
        # says so (#2942) and what it names: ``inexact_condition`` and the
        # unverified values the mask reads, or ``skipped_condition`` and the
        # constructs that did not lower. Apart from ``coverage_gaps``, whose block entries the
        # classifier lists beside the items.
        self.unmodelled_masks: dict[str, tuple[str, list[str]]] = {}
        self._presences: dict[str, BoolRef | None] = {}
        self._always_entered: dict[str, bool] = {}
        self._entered: dict[str, bool] = {}
        self._entry_prefix = 0

        # Per-item domain constraints, collected during pass-1 and flushed
        # (present-gated) into ``self.domain_constraints`` by the dedicated
        # ``_emit_present_gated_domain`` pass. See that method for why this is
        # a separate pass rather than an inline append.
        #
        # U3: the bucket value is a list of *var-parameterized builders*, not
        # pre-bound ``BoolRef``s. Each builder is ``(var) -> BoolRef`` so the
        # SAME domain spec can be re-emitted against the canonical
        # ``item_var`` (``k is None`` — the U2 no-op path, byte-equivalent
        # logically to pre-U2) AND against per-iteration Roster vars
        # (``item_{id}@iter{K}``) without re-extracting min/max/enum from the
        # input spec. The single extraction site stays
        # ``_extract_domain_constraints``; only the binding target varies.
        self._pending_domain_constraints: dict[
            str, list[Callable[[ExprRef], BoolRef]]
        ] = {}
        # The pair form of the same bucket, for Range Questions:
        # ``(lo, hi) -> BoolRef``. A separate map, so a scalar control can
        # never be bound to a pair or a pair to one variable.
        self._pending_pair_domain_constraints: dict[
            str, list[Callable[[ExprRef, ExprRef], BoolRef]]
        ] = {}

    def _domain_constraint_builders(
        self, item_id: str, item: dict[str, Any]
    ) -> list[Callable[[ExprRef], BoolRef]]:
        """Extract domain constraints D_i(S_i) as *var-parameterized builders*.

        Domain constraints define the valid value space for each item:
        - For Editbox/Slider: min <= S_i <= max
        - For Radio/Dropdown: S_i ∈ {v1, v2, ...}
        - For Checkbox: S_i is a sum of distinct label keys (a bitmask, 0 included)

        These constraints form B (base constraint) as defined in the thesis:
        B := ∧_i D_i(S_i)

        Returns builders ``(var) -> BoolRef`` rather than pre-bound
        ``BoolRef``s so the SAME spec can be bound to the canonical scalar
        ``item_var`` (U2 ``k is None`` path), to each Roster per-iteration var
        ``item_{id}@iter{K}`` (U3), or to a matrix cell var — without
        re-reading min/max/enum from the input spec at every binding site.
        This is the single domain-extraction site; only the bind target and
        the present-gate vary across callers.
        """
        input_spec = item.get("input", {})
        control = input_spec.get("control", "")
        builders: list[Callable[[ExprRef], BoolRef]] = []

        if control in ("Editbox", "Slider"):
            # Min/max constraints for numeric controls. Range is not here: its
            # answer is a pair, bound by ``_pair_domain_builders``.
            min_val, max_val = self._numeric_bounds(item_id, input_spec)
            if min_val is not None:
                builders.append(lambda v, _m=min_val: v >= _m)
            if max_val is not None:
                builders.append(lambda v, _m=max_val: v <= _m)

        elif control == "Checkbox":
            # A Checkbox answers the SUM of its ticked keys (the loader holds
            # every key to a positive power of 2), not one key: labels
            # {1, 2, 4} answer any of 0..7, and 0 is "nothing ticked", which
            # the control submits as its initial value. Modelled as
            # 0 <= S <= mask with every UNDECLARED bit below the top key clear,
            # tested by constant division and modulus as the Roster unroll
            # does, so it stays linear integer arithmetic (no BitVec). An
            # enumeration of the keys (the Radio branch) would classify a gate
            # on a real combination, ``q.outcome == 3``, NEVER.
            # Imported here, not at module level: ``askalot_qml.core``'s
            # package __init__ imports the engine, which imports this module,
            # so a top-level import breaks ``import askalot_qml.z3`` whenever
            # it runs before ``askalot_qml.core``.
            from askalot_qml.core.controls import checkbox_mask

            mask = checkbox_mask(input_spec)
            if mask:
                # One ``(S / lo) % 2**run == 0`` per RUN of undeclared bits,
                # not per bit: keys {1, 2**20} cost one term, not nineteen.
                clear: list[tuple[int, int]] = []
                bit = 0
                while (1 << bit) <= mask:
                    if mask >> bit & 1:
                        bit += 1
                        continue
                    run = bit
                    while (1 << run) <= mask and not mask >> run & 1:
                        run += 1
                    clear.append((1 << bit, 1 << (run - bit)))
                    bit = run
                builders.append(
                    lambda v, _mask=mask, _clear=tuple(clear): And(
                        v >= 0,
                        v <= _mask,
                        *[(v / lo) % span == 0 for lo, span in _clear],
                    )
                )

        elif control in ("Radio", "Dropdown", "Switch"):
            # Enumeration constraint for choice controls
            # labels = {1: "Yes", 2: "No"} → valid values are integer keys
            # and a Switch without labels answers 0 or 1 (#2787). Imported here
            # for the cycle the Checkbox branch names.
            from askalot_qml.core.controls import answer_codes

            valid_values = answer_codes(input_spec)
            if valid_values:
                # D_i(S_i) = S_i ∈ {v1, v2, ...}
                builders.append(
                    lambda v, _vals=tuple(valid_values): Or(*[v == val for val in _vals])
                )

        return builders

    def _numeric_bounds(
        self, item_id: str, input_spec: dict[str, Any]
    ) -> tuple[int | float | None, int | float | None]:
        """The control's numeric ``(min, max)``; a missing or non-numeric bound is None.

        A non-numeric bound is logged and left out of the domain rather than
        guessed at.
        """
        return (
            self._numeric_bound(item_id, input_spec, "min"),
            self._numeric_bound(item_id, input_spec, "max"),
        )

    def _numeric_bound(
        self, item_id: str, input_spec: dict[str, Any], key: str
    ) -> int | float | None:
        """One numeric bound of the control, or None when missing or non-numeric."""
        value = input_spec.get(key)
        if value is not None and not isinstance(value, (int, float)):
            self.logger.warning(f"Unsupported {key} value type for {item_id}: {type(value).__name__}")
            return None
        return value

    def _pair_domain_builders(
        self, item_id: str, item: dict[str, Any]
    ) -> list[Callable[[ExprRef, ExprRef], BoolRef]]:
        """The domain of a Range answer, ``min <= lo <= hi <= max``, as pair builders.

        A Range answer is a ``[low, high]`` pair (#1474), so its domain binds
        two variables. ``lo <= hi`` holds whether or not the control declares
        bounds: the engine refuses a pair whose low end exceeds its high end.
        Same ``(lo, hi) -> BoolRef`` shape for the canonical pair, a Roster
        iteration's pair, a capped-Group pair and a Range matrix cell.
        """
        min_val, max_val = self._numeric_bounds(item_id, item.get("input", {}))
        builders: list[Callable[[ExprRef, ExprRef], BoolRef]] = [lambda lo, hi: lo <= hi]
        if min_val is not None:
            builders.append(lambda lo, hi, _m=min_val: lo >= _m)
        if max_val is not None:
            builders.append(lambda lo, hi, _m=max_val: hi <= _m)
        return builders

    def _range_cell(
        self, item_id: str, pair_builders: list[Callable[[ExprRef, ExprRef], BoolRef]], *scope: int
    ) -> tuple[ExprRef, ExprRef]:
        """A Range cell's two ends (``_range_end_names``), bound unconditionally
        by *pair_builders*: a matrix cell or a QuestionGroup answer."""
        lo_name, hi_name = _range_end_names(item_id, *scope)
        lo, hi = Int(lo_name, self.ctx), Int(hi_name, self.ctx)
        for build in pair_builders:
            self.domain_constraints.append(build(lo, hi))
        return lo, hi

    def _question_group_cells(
        self, item_id: str, item: dict[str, Any], questions_len: int, control: str
    ) -> dict[tuple[int, ...], ExprRef]:
        """One variable per answer of a QuestionGroup (#184), bound by the
        group's one control domain: ``item_{id}@{i}`` keyed ``(i,)``, or for a
        Range group the pair ``_range_end_names(id, i)`` keyed ``(i, 0)`` /
        ``(i, 1)``. The ``@`` keeps a cell from aliasing the scalar of an item
        named ``{id}_{i}``."""
        cells: dict[tuple[int, ...], ExprRef] = {}
        if control == "Range":
            pair_builders = self._pair_domain_builders(item_id, item)
            for i in range(questions_len):
                cells[(i, 0)], cells[(i, 1)] = self._range_cell(item_id, pair_builders, i)
            return cells
        for i in range(questions_len):
            cell = cells[(i,)] = Int(_scoped_name(item_id, i), self.ctx)
            self._extract_domain_constraints(item_id, cell, item, is_cell=True)
        return cells

    def _extract_domain_constraints(
        self,
        item_id: str,
        item_var: ExprRef,
        item: dict[str, Any],
        is_cell: bool = False,
    ):
        """Bind this item's domain builders to ``item_var`` and emit them.

        Two distinct callers, two distinct emission policies:

        - **Matrix cells (pass-1, one call per cell, ``is_cell=True``):** the
          cell var is concrete and matrix cells are NEVER conditionally-
          present in U3/U4 scope, so bind immediately and append straight to
          ``self.domain_constraints`` (unconditional — exactly the pre-U2
          behavior for matrices). ``is_cell`` is an explicit flag rather than
          an ``item_id in self.item_cells`` probe because pass-1 calls this
          per-cell *before* ``self.item_cells[item_id]`` is populated.
        - **Scalar items (pass-1, one call per item, ``is_cell=False``):**
          stash the *builders* in ``self._pending_domain_constraints`` so the
          dedicated ``_emit_present_gated_domain`` pass can bind them
          present-gated against the canonical var, and
          ``_emit_roster_bit_guarded_unroll`` can re-bind them against
          per-iteration vars. The scalar bucket key is ``item_id``; matrix
          items never populate it.
        """
        builders = self._domain_constraint_builders(item_id, item)
        if is_cell:
            # Matrix cell binding — concrete cell var, unconditional emit.
            for build in builders:
                self.domain_constraints.append(build(item_var))
        else:
            # Scalar item — defer to the present-gated flush pass.
            self._pending_domain_constraints.setdefault(item_id, []).extend(builders)

    def _emit_present_gated_domain(self) -> None:
        """Dedicated U2 pass: flush per-item domain constraints into the flat
        ``self.domain_constraints`` list, each gated by ``_wrap_present``.

        A SEPARATE pass (not inline append in ``_extract_domain_constraints``)
        for the same reason Pass-3 is separate (see the roster learning): the
        gate key for an item is only knowable after every item is registered,
        and a dedicated pass keeps the gating uniform across scalar / matrix /
        Textarea-adjacent items without threading the present-key through the
        domain extractor. With nothing marked conditionally-present the
        antecedent is the literal True, so ``Implies(True, c) ≡ c`` and the
        flat list is logically identical to the pre-U2 model — the proven
        no-op the plan mandates.

        U3: this emits ONLY the canonical (``k is None``) binding against the
        item's own scalar var. Roster per-iteration domain re-binding (one
        copy per label-key, gated by the bit-guard ``present``) is done
        additively by ``_emit_roster_bit_guarded_unroll`` — keeping this pass
        a pure no-op for every non-Roster item."""
        for item_id, builders in self._pending_domain_constraints.items():
            item_var = self.item_vars.get(item_id)
            if item_var is None:
                # Matrix / Textarea items have no scalar var; their cell-level
                # domain (matrix) was already emitted inline in pass-1 and
                # Textarea has no numeric domain. Nothing to bind here.
                continue
            for build in builders:
                self.domain_constraints.append(
                    self._wrap_present(item_id, None, build(item_var))
                )
        for item_id, pair_builders in self._pending_pair_domain_constraints.items():
            lo, hi = self.item_pairs[item_id]
            for build in pair_builders:
                self.domain_constraints.append(
                    self._wrap_present(item_id, None, build(lo, hi))
                )

    def _visited_sentinel(self, item_id: str) -> BoolRef:
        """Return the antecedent for 'item has been visited' in pre/postcondition implications.

        For scalar items (Editbox, Slider, Radio, …) the visit signal is
        ``item_var >= 0`` — the same antecedent the codebase has used since the
        Z3 work began. For MatrixQuestion items there is no single scalar
        outcome to compare against, so the antecedent collapses to BoolVal(True):
        the implication degenerates to its consequent, which matches the
        runtime semantics that a matrix's pre/postcondition is checked once at
        item processing time, not once per cell.

        A Range Question (#1474) is visited when its low end sits on the
        scale, ``lo >= min``; with no numeric ``min`` there is nothing to
        compare, so it is unconditional like a matrix.
        """
        if item_id in self.item_vars:
            return self.item_vars[item_id] >= 0
        if item_id in self.item_pairs and item_id in self._pair_floor:
            return self.item_pairs[item_id][0] >= self._pair_floor[item_id]
        # Matrix and QuestionGroup items (cells) and a Range Question without
        # a min: unconditional.
        return BoolVal(True, self.ctx)

    def _answerable(self, item_id: str) -> bool:
        """Whether a None test on ``item_id`` can be modelled (#1250): a
        Question, whose answer is one value, a Range's pair or a Textarea's
        text, or ``None`` whole. A matrix or QuestionGroup has choices of its
        own (``_answer_list_none``). A Roster item or a capped-Group member
        counts too: a predicate reads one state of its answer whichever
        iteration or draw left it, and the test's Bool is free
        (``_lower_none_test``), so nothing is claimed of which."""
        details = self.item_details.get(item_id)
        if details is None or details.get("kind") != "Question":
            return False
        return (
            item_id in self.item_vars or item_id in self.item_pairs or details.get("control") == "Textarea"
        )

    def _lower_none_test(self, node: ast.Compare) -> BoolRef | None:
        """``X.outcome is None`` / ``is not None`` (and ``== None`` / ``!= None``,
        either operand order) as ``Not(answered)`` / ``answered``, #1250.

        ``answered`` is a fresh Bool per predicate (``_lower_predicate``),
        shared by that predicate's tests on X and tied to nothing else. A
        predicate is evaluated at one moment, so its tests agree with each
        other; across predicates X's answeredness can change (code sets it, an
        undecided gate lets an answer through, X's own gate runs before it is
        answered and its postcondition after), so nothing is carried over. Nor
        is ``answered ⇒ P_X`` (#1768): an out-of-order API answer to an item
        P_X reads can falsify it after X was answered, without taking X off
        the path.

        ``None`` when the comparison is not one such test, when the predicate
        reads X's value, or any variable, where X may be unanswered
        (``none_guarded_outcomes``: the model holds an unanswered X, and a
        variable computed from it, as an in-domain number), or when X is not
        ``_answerable``.

        A codeBlock runs at one moment of the walk, so there the test is the
        choice under which the block reads the answer ``None``
        (``_CodeReads.none_test``, #2786), guarding or not.
        """
        found = none_test_of(node)
        if self._code_reads is not None and not self._lowering_predicate:
            # A codeBlock's test: the choice its block reads the answer by.
            none = self._code_reads.none_test(found[0]) if found is not None else None
            return none if none is None or not found[1] else Not(none)
        if found is not None and found[0] == self._own_none:
            # The item whose blank is being admitted reads ``None`` for certain.
            return BoolVal(not found[1], self.ctx)
        if found is None or found[0] not in self._none_guarded:
            return None
        item_id, tests_answered = found
        list_none = self._predicate_list_none.get(item_id)
        if list_none is not None:
            # A QuestionGroup or matrix is None when skipped or left blank
            # (``_answer_list_none``).
            return Not(list_none) if tests_answered else list_none
        if not self._answerable(item_id):
            return None
        # A variable may hold the text or a value computed from it, which the
        # model does not tie to the Textarea's answeredness (#1250), so a
        # predicate reading a variable keeps the None test unlowered.
        if self._is_textarea(item_id) and self._predicate_reads_variables:
            return None
        answered = self._predicate_answered.get(item_id)
        if answered is None:
            context = self._predicate_context

            def mint() -> BoolRef:
                self._answered_count += 1
                # ``@`` cannot occur in an item id, so no item or variable shares the name.
                symbol = Bool(f"{ANSWERED_PREFIX}{item_id}#{self._answered_count}", self.ctx)
                self._answered_minted[symbol.decl().name()] = (item_id, context)
                return symbol

            answered = self._predicate_answered[item_id] = self._mint(mint)
        return answered if tests_answered else Not(answered)

    def _has_outcome_model(self, item_id: str) -> bool:
        """Whether the model holds ``item_id``'s outcome in any form.

        True for a scalar item, a Range Question's pair, and a matrix's or a
        QuestionGroup's cells. Only Textarea items and
        non-items are left out. Every site that once asked ``item_id in
        self.item_vars`` to decide whether an item's conditions, codeBlock or
        dependency edges count asks this instead, so a Range item's
        conditions and codeBlock never vanish from the model.
        """
        return item_id in self.item_vars or item_id in self.item_pairs or item_id in self.item_cells

    def _is_range_item(self, item_id: str) -> bool:
        """Whether ``item_id`` is a Range item of any kind (Question, matrix, group)."""
        details = self.item_details.get(item_id)
        return details is not None and details.get("control") == "Range"

    # ------------------------------------------------------------------
    # U2: shared conditionally-present primitive
    #
    # Public API consumed by U3 (Roster bit-guarded unroll) and U4 (capped-Group
    # conditional-presence + ordering). U2 itself only wires the always-True
    # degrade path, proving the primitive is a no-op off a capped Group/Roster.
    # ------------------------------------------------------------------

    def _present_var(self, item_id: str, k: int | None) -> BoolRef:
        """Return the per-(item, k) ``present`` Z3 Bool, creating it lazily.

        One Bool sort across scalar and matrix items (see ``__init__`` for the
        sort rationale vs the ``_visited_sentinel`` precedent). Stable
        identity: the same ``(item_id, k)`` always yields the same Bool, so
        repeated wiring (domain, every precondition, every postcondition)
        shares one gate. ``k is None`` is the unconditional-selection key.
        """
        key = (item_id, k)
        var = self._present_vars.get(key)
        if var is None:
            suffix = "all" if k is None else str(k)
            var = Bool(f"present_{item_id}_k{suffix}", self.ctx)
            self._present_vars[key] = var
        return var

    def mark_conditionally_present(self, item_id: str, k: int | None = None) -> None:
        """Register ``(item_id, k)`` as conditionally-present (R5/R7).

        Called by U3/U4 for items whose presence is gated by a Roster bit or
        a capped-Group draw. Two effects:

        1. ``_present_antecedent`` stops degrading to True for this key — the
           gating Bool becomes the real antecedent, so domain/pre/post
           constraints only bind when the item is actually drawn.
        2. ``is_conditionally_present`` reports True, the tag that keeps
           ItemClassifier from claiming ALWAYS and PathBasedValidator from
           flagging a not-drawn item as dead code. An item whose own gate no
           answer satisfies stays NEVER (#2856).
        """
        self._conditionally_present.add((item_id, k))
        self._conditionally_present_item_ids.add(item_id)

    def is_conditionally_present(self, item_id: str) -> bool:
        """True iff ANY (item_id, k) was marked conditionally-present.

        Such an item (a Roster's, a capped Group's) can be left out although its
        gate holds, so ItemClassifier never calls it ALWAYS,
        PathBasedValidator never calls it accumulated dead code, and its check
        applies only where it is presented (``item_implication``). Keyed on
        item_id only.
        """
        return item_id in self._conditionally_present_item_ids

    def _present_antecedent(self, item_id: str, k: int | None) -> BoolRef:
        """Return the presence antecedent for an (item, k) constraint.

        - If ``(item_id, k)`` was marked conditionally-present → the gating
          ``present`` Bool: the constraint binds only when the item is drawn.
        - Otherwise → ``BoolVal(True)``: ``Implies(True, C) ≡ C``, so the
          model is byte-identical to the unconditional one. This is the
          proven no-op for every uncapped-Group path — the only kind that
          registers no presence keys.
        """
        if (item_id, k) in self._conditionally_present:
            return self._present_var(item_id, k)
        return BoolVal(True, self.ctx)

    def _wrap_present(
        self, item_id: str, k: int | None, constraint: BoolRef
    ) -> BoolRef:
        """Gate ``constraint`` behind the (item, k) presence antecedent.

        ``Implies(present(item, k), constraint)``. When the antecedent
        degrades to True (no registration) this is logically just
        ``constraint`` — the primitive contributes nothing off a capped Group/Roster.
        """
        return Implies(self._present_antecedent(item_id, k), constraint)

    def _emit_pre_post_under_present(
        self,
        item_id: str,
        k: int,
        effective_pre: list,
        effective_post: list,
        scoped: ExprRef | tuple[ExprRef, ExprRef],
    ) -> None:
        """Emit per-iteration pre/postcondition constraints, present-gated.

        Roster bit-guarded unroll (Pass 3.5) and capped-Group conditional-presence
        (Pass 3.6) both re-emit each inner item's preconditions and
        postconditions per (item, k) selection, swapping ``self.item_vars[item_id]``
        to a per-iteration var so ``self.outcome`` references in predicates
        lower to the right Z3 variable, and gating the resulting ``Implies``
        behind the presence antecedent. The two call sites were verbatim
        duplicates of each other; this helper holds the shared body.

        ``scoped`` is the per-iteration outcome to swap in for the duration of
        the emit: one variable for a scalar item (swapped into ``item_vars``),
        a ``(lo, hi)`` pair for a Range Question (swapped into ``item_pairs``,
        so ``self.outcome.low`` / ``.high`` lower to this iteration's ends). The
        canonical entry is restored in ``finally`` so the canonical
        single-pass model the caller's outer loop assumes is unchanged on exit.
        """
        outcomes: dict[str, Any] = self.item_pairs if item_id in self.item_pairs else self.item_vars
        canonical = outcomes[item_id]
        outcomes[item_id] = scoped
        try:
            for idx, cond in enumerate(effective_pre):
                predicate = cond.get("predicate", "")
                if not predicate:
                    continue
                constraint, _deps = self._build_precondition_constraint(
                    predicate, item_id, idx
                )
                if constraint is not None:
                    self.constraints.append(
                        self._wrap_present(
                            item_id,
                            k,
                            Implies(self._visited_sentinel(item_id), constraint),
                        )
                    )
            for idx, cond in enumerate(effective_post):
                predicate = cond.get("predicate", "")
                if not predicate:
                    continue
                constraint, _deps = self._build_postcondition_constraint(
                    predicate, item_id, idx
                )
                if constraint is not None:
                    self.constraints.append(
                        self._wrap_present(
                            item_id,
                            k,
                            Implies(self._visited_sentinel(item_id), constraint),
                        )
                    )
        finally:
            outcomes[item_id] = canonical

    def _extract_dependencies_from_ast(self, node: ast.AST) -> set[str]:
        """Extract all dependency references (items AND variables) from AST.

        Returns a set of dependency node names:
        - item_id for item outcome references (e.g., q1.outcome, q1)
        - "var:variable_name" for variable references
        """
        dependencies = set()
        for child in ast.walk(node):
            if isinstance(child, ast.Attribute):
                # Handle q1.outcome pattern (scalar items AND matrix items)
                if isinstance(child.value, ast.Name) and child.attr == "outcome":
                    name = child.value.id
                    if self._has_outcome_model(name):
                        dependencies.add(name)
            elif isinstance(child, ast.Name):
                name = child.id
                if self._has_outcome_model(name):
                    # Direct item reference (scalar, Range, or matrix)
                    dependencies.add(name)
                elif name in self.version_map and id(child) not in self._loop_local:
                    # Variable reference - track as var: node
                    dependencies.add(f"var:{name}")
        return dependencies

    @staticmethod
    def _compose_effective_conditions(
        block: dict[str, Any] | None, item: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Compose block + item pre/postconditions into ``(effective_pre, effective_post)``.

        R25: the loader no longer prepends block conditions onto items, so each
        constraint-emitting pass composes them here at build time — block
        conditions take effect BEFORE item conditions, mirroring the historical
        merge order. Shared by Pass-2, the Roster bit-guarded unroll, and the
        capped-Group conditional-presence pass (all three resolve their block
        differently, then hand it here). ``block`` may be ``None`` (no enclosing
        block / block lookup miss), in which case only the item's own conditions
        are returned.
        """
        block_pre = list((block.get("precondition") if block else None) or [])
        block_post = list((block.get("postcondition") if block else None) or [])
        effective_pre = block_pre + list(item.get("precondition", []) or [])
        effective_post = block_post + list(item.get("postcondition", []) or [])
        return effective_pre, effective_post

    def condition_owner(self, item_id: str, kind: str, condition_idx: int) -> tuple[str, str]:
        """``(owner id, "block" | "item")`` of condition ``condition_idx`` of
        ``item_id``'s composed ``kind`` list (#1817).

        Block conditions come first in every composed list
        (``_compose_effective_conditions``), so an index below the block's own
        count is the block's condition, shared by each of its items: a finding
        about it belongs to the block, once. ``kind`` is ``"precondition"`` or
        ``"postcondition"``; anything else is the item's.
        """
        if kind not in ("precondition", "postcondition"):
            return item_id, "item"
        item = self.state.get_item(item_id) or {}
        block_id = item.get("blockId")
        block = self.state.get_block(block_id) if block_id else None
        if block is not None and condition_idx < len(block.get(kind) or []):
            return block_id, "block"
        return item_id, "item"

    def block_condition_reads(self) -> dict[tuple[str, str, int], dict[str, list[str]]]:
        """``{(block id, kind, condition_idx): {field: items}}``: for each block
        condition with a coverage gap, the union over its items of the
        variables each gap names in ``unverified_reads`` (#1817, #2492).

        The block predicate lowers in each item's own context, where the
        versions it reads may differ, so each item's gap names a different
        subset. The one finding reported against the block names them all.
        """
        merged: dict[tuple[str, str, int], dict[str, list[str]]] = {}
        for item_id, gaps in self.coverage_gaps.items():
            for gap in gaps:
                idx = gap.get("condition_idx", 0)
                owner, scope = self.condition_owner(item_id, gap.get("kind", ""), idx)
                if scope != "block":
                    continue
                reads = merged.setdefault((owner, gap["kind"], idx), {})
                names = reads.setdefault("unverified_reads", [])
                names.extend(n for n in gap.get("unverified_reads") or [] if n not in names)
        return merged

    def _build(self):
        """Build SSA versioning and Z3 constraints from questionnaire state.

        Conditions and codeBlocks are lowered in the walk's order, file order
        (``topology``): SSA versions are numbered in the order the build
        lowers assignments, and a read sees the version current at that
        point, so the lowering must ask what the interview asks, in the order
        it asks it. The order needs no solver model, so it is known before
        the first lowering and no build can move it.

        A build that finds an answer some code leaves unverified
        (``_judge_answer_store``) read that answer as a number in everything
        it lowered before the store, and one that finds a codeBlock reading
        an answer the walk asks later (``_note_walk_order``) lowered that
        read as of an answer already given. So it runs again, in the same
        order, with both known from the start; the sets only grow, so the
        builds end.

        The lowering order is still compared with the walk's afterwards
        (``_lowered_out_of_walk_order``): an invariant that holds by
        construction, kept because a model lowered in another order than its
        walk would claim verdicts no walk shows (#2829). A questionnaire with
        a file-order conflict withholds every verdict the same way
        (``_walk_reads_ahead``).
        """
        with profile_block("z3_static_builder_build"):
            held = len(self._unverified_answers)
            order = self._lowered_order = self._lowering_order()
            self._build_internal(order)
            later = self._note_walk_order() | self._note_carried_constructs()
            if len(self._unverified_answers) != held or later:
                self._build_until_settled(order)
            if self._lowered_out_of_walk_order():
                self.solver_budget.withhold(WITHHELD_LOWERING)
            elif reason := self._walk_reads_ahead():
                self.solver_budget.withhold(reason)

    def _lowering_order(self) -> list[str]:
        """The item order the build lowers conditions and codeBlocks in: the
        walk's (``topology``)."""
        return self.topology.get_topological_order()

    def _build_until_settled(self, order: list[str]) -> None:
        """Build in ``order`` again until a build makes no answer newly
        unverified and finds no new later read (see ``_build``)."""
        while True:
            held = len(self._unverified_answers)
            self._reset_build_state()
            self._build_internal(order)
            later = self._note_walk_order() | self._note_carried_constructs()
            if len(self._unverified_answers) == held and not later:
                return

    def _lowered_out_of_walk_order(self) -> bool:
        """Whether the build lowered the code-state items in another order
        than the walk asks them (#2829). SSA versions follow the lowering, so
        a read would then see a version no walk gives it, and the model must
        claim nothing. Both orders are the topology's, so this never holds;
        it is checked because nothing else would notice if it did."""
        code_state = self._code_state_items()
        if len(code_state) < 2:
            return False
        members = set(code_state)
        walk = self.topology.get_topological_order()
        return [i for i in self._lowered_order if i in members] != [i for i in walk if i in members]

    def _walk_reads_ahead(self) -> str | None:
        """Why nothing may be claimed, or None: the walk asks a condition before
        an item it waits for (a ``file_order_conflict``, which blocks publishing). It
        reads that item's answer as not given yet, while the model reads it
        as the answer submitted, so the model must claim nothing. A
        conflict check that fails withholds the verdicts too, for a reason of
        its own: no ``file_order_conflict`` then says what is wrong."""
        try:
            return WITHHELD_READS_AHEAD if self.topology.file_order_conflicts else None
        except Exception:
            self.logger.exception("File-order conflict check failed; withholding every verdict")
            return WITHHELD_ORDER_UNCHECKED

    def _note_walk_order(self) -> bool:
        """Add the codeBlock reads this build's walk asks after the block's
        own item to ``_later_reads``, and say whether any is new, which calls
        for another build (#2775).

        The order is the one ``FlowProcessor`` walks (``topological_order``,
        file order), which the build lowers in too; a read
        is recorded only as the build reaches it, so the pairs are known
        after a build."""
        place = self._navigation_index()
        later = {
            (context, item_id)
            for context, item_id in self._code_answer_reads
            if context in place and item_id in place and place[item_id] > place[context]
        }
        if later <= self._later_reads:
            return False
        self._later_reads |= later
        return True

    def _note_carried_constructs(self) -> bool:
        """Record what each Roster's codeBlocks leave unverified in a variable
        (``_carried_constructs``), and say whether any is new, which calls for
        another build."""
        grew = False
        for name, history in self.version_history.items():
            for version, context in history:
                if (roster := self._roster_of(context)) is None:
                    continue
                known = self._carried_constructs.get((roster, name), ())
                new = [c for c in self._unverified_versions.get(_ssa_key(name, version), ()) if c not in known]
                if new:
                    self._carried_constructs[roster, name] = (*known, *new)
                    grew = True
        return grew

    def _version_constructs(self, name: str, version: int) -> tuple[str, ...]:
        """Why ``version`` of variable ``name`` is no verified whole number, as
        the code being lowered reads it: in a Roster, it may be what an earlier
        iteration left instead."""
        held = self._unverified_versions.get(_ssa_key(name, version), ())
        carried = self._carried_constructs.get((self._code_roster, name), ()) if self._code_roster else ()
        return tuple(dict.fromkeys((*held, *carried)))

    def _asked_after(self, item_id: str, context_id: str) -> bool:
        """Whether some build's walk asked ``item_id`` after ``context_id``,
        whose codeBlock reads its answer: the block then reads ``None`` on a
        first pass whatever is answered later (#2775). Records the read so
        ``_note_walk_order`` can judge it against this build's walk."""
        if item_id == context_id:
            return False
        self._code_answer_reads.add((context_id, item_id))
        return (context_id, item_id) in self._later_reads

    def _not_asked_yet_choice(self, item_id: str) -> BoolRef:
        """A fresh free Bool: one codeBlock's read of ``item_id`` is ``None``
        for a reason no other choice of the model stands for."""
        self._code_raise_count += 1
        # ``@`` cannot occur in an item id, so no item or variable shares the name.
        return Bool(f"none@{item_id}#{self._code_raise_count}", self.ctx)

    def _code_state_items(self) -> list[str]:
        """The items, in file order, whose relative order numbers SSA
        versions: a codeBlock, a condition reading a variable, or an answer
        code stores into, whose submission orders its versions (#2257)."""
        graph = self.topology.asking.census.graph
        return [
            item_id
            for item_id in self.item_order
            if self.item_details[item_id].get("code_block")
            or any(dep.startswith("var:") for dep in graph.get(item_id, ()))
            or item_id in self._code_written_items()
        ]

    def _build_internal(self, order: list[str]):
        """Internal build implementation; ``order`` is the item order of the
        condition and codeBlock pass (the walk's, see ``_build``)."""
        # First pass: create item outcome variables, extract domain constraints, populate item details
        # Textarea controls have string outcomes — no Z3 integer variable is created for them.
        for item in self.state.get_all_items():
            item_id = item.get("id")
            if item_id:
                # Check if this is a Textarea control (string outcome, not integer)
                input_spec = item.get("input", {})
                control = input_spec.get("control", "")
                kind = item.get("kind", "")

                rows_len: int | None = None
                cols_len: int | None = None
                questions_len: int | None = None

                if control == "Textarea":
                    # Text items have string outcomes — skip Z3 variable creation
                    self.dependency_graph[item_id] = set()
                elif kind == "MatrixQuestion":
                    # Matrix outcome is List[List[Any]] — one Z3 Int per cell.
                    # No scalar item_var: the matrix has no single outcome to constrain.
                    # rows/columns are top-level item keys, not under input_spec.
                    rows = item.get("rows", []) or []
                    columns = item.get("columns", []) or []
                    rows_len = len(rows)
                    cols_len = len(columns)
                    cells: dict[tuple[int, ...], ExprRef] = {}
                    pair_builders = (
                        self._pair_domain_builders(item_id, item) if control == "Range" else []
                    )
                    for r in range(rows_len):
                        for c in range(cols_len):
                            if control == "Range":
                                # A Range cell is a [low, high] pair: two
                                # Ints keyed (r, c, end), bound unconditionally
                                # like every matrix cell.
                                cells[(r, c, 0)], cells[(r, c, 1)] = self._range_cell(
                                    item_id, pair_builders, r, c
                                )
                                continue
                            cell_var = Int(_scoped_name(item_id, r, c), self.ctx)
                            cells[(r, c)] = cell_var
                            # Apply cell-level domain constraints (min/max or labels)
                            self._extract_domain_constraints(
                                item_id, cell_var, item, is_cell=True
                            )
                    self.item_cells[item_id] = cells
                    self.matrices.add(item_id)
                    self.dependency_graph[item_id] = set()
                elif kind == "QuestionGroup":
                    # A list with one answer per question (#184): one Int per
                    # answer, or a Range pair, bound unconditionally like a
                    # matrix cell. Whether the group or one answer is None is
                    # a choice of the predicate that reads it (skip, blank or
                    # slot, ``_answer_list_reads``), never a value of the cell.
                    # Imported here, like ``checkbox_mask``: ``askalot_qml.core``
                    # imports the engine, which imports this module.
                    from askalot_qml.core.controls import answer_shape

                    shape = answer_shape(item)
                    questions_len = shape[0] if shape else 0
                    self.item_cells[item_id] = self._question_group_cells(
                        item_id, item, questions_len, control
                    )
                    self.question_groups.add(item_id)
                    self.dependency_graph[item_id] = set()
                elif control == "Range":
                    # A Range answer is a [low, high] pair (#1474): two Ints in
                    # item_pairs, bound by the pair domain in the present-gated
                    # flush, and no scalar in item_vars.
                    lo_name, hi_name = _range_end_names(item_id)
                    self.item_pairs[item_id] = (Int(lo_name, self.ctx), Int(hi_name, self.ctx))
                    self.dependency_graph[item_id] = set()
                    self._pending_pair_domain_constraints[item_id] = self._pair_domain_builders(
                        item_id, item
                    )
                    floor, _ = self._numeric_bounds(item_id, input_spec)
                    if floor is not None:
                        self._pair_floor[item_id] = floor
                else:
                    # Item outcomes are integers (representing selected option/value)
                    item_var = Int(f"item_{item_id}", self.ctx)
                    self.item_vars[item_id] = item_var
                    self.dependency_graph[item_id] = set()

                    # Extract domain constraints D_i(S_i) from input specification
                    self._extract_domain_constraints(item_id, item_var, item)

                # R25: item_details feeds ItemClassifier (per-item Z3 W_i
                # formulas). The classifier needs the SAME composed view
                # the constraint emitter uses — block + item conditions —
                # otherwise items inheriting a block precondition would
                # be classified ALWAYS even when the block precondition
                # never holds. Compose here at population time.
                block_id_for_details = item.get("blockId")
                block_for_details = (
                    self.state.get_block(block_id_for_details) if block_id_for_details else None
                )
                composed_pre = list(
                    (block_for_details.get("precondition") if block_for_details else None) or []
                ) + list(item.get("precondition", []) or [])
                composed_post = list(
                    (block_for_details.get("postcondition") if block_for_details else None) or []
                ) + list(item.get("postcondition", []) or [])

                # Store item details for ItemClassifier compatibility
                self.item_details[item_id] = {
                    "preconditions": composed_pre,
                    "postconditions": composed_post,
                    "code_block": item.get("codeBlock", ""),
                    "control": control,
                    "kind": kind,
                    "rows_len": rows_len,
                    "cols_len": cols_len,
                    "questions_len": questions_len,
                }
                self.item_order.append(item_id)

        # U2 dedicated pass: flush per-item domain constraints into the flat
        # list, each present-gated. Runs after pass-1 (every item registered)
        # and before init/pass-2 so ``get_domain_base()`` already reflects the
        # gating when constraints are emitted.
        self._emit_present_gated_domain()

        # Process initialization code
        init_code = self.state.get_code_init()
        if init_code:
            self._process_code_block("__init__", init_code)

        # Process each item in the build order (``_build``; Textarea items
        # have no Z3 variable to constrain).
        by_id = {item["id"]: item for item in self.state.get_all_items() if item.get("id")}
        items = [by_id[item_id] for item_id in order]
        for item in items:
            item_id = item.get("id")
            if not item_id:
                continue

            # Textarea controls have string outcomes: no Z3 constraint for their
            # conditions. Their codeBlock still runs at runtime, so it is
            # lowered (#2003), every Textarea's text opaque in it. MatrixQuestion
            # and QuestionGroup items (item_cells) and Range Questions
            # (item_pairs) hold no scalar in item_vars but still need
            # precondition/postcondition/codeBlock processing.
            if not self._has_outcome_model(item_id):
                # Its conditions are still classified at this point of the walk.
                self._submission_versions[item_id] = dict(self.version_map)
                if item.get("codeBlock"):
                    self._process_code_block(item_id, item["codeBlock"])
                continue

            # R25: block-level pre/postconditions are no longer prepended to
            # items by the loader. Compose them here at constraint-build time
            # — block conditions take effect BEFORE item conditions, mirroring
            # the historical merge order. ``idx`` indexes the composed list
            # so block-vs-item conds within the same item get distinct
            # constraint identifiers downstream.
            block_id = item.get("blockId")
            block = self.state.get_block(block_id) if block_id else None
            effective_pre, effective_post = self._compose_effective_conditions(block, item)

            # Process preconditions (path constraints)
            for idx, cond in enumerate(effective_pre):
                predicate = cond.get("predicate", "")
                if predicate:
                    constraint, deps = self._build_precondition_constraint(predicate, item_id, idx)
                    if constraint is not None:
                        # Precondition implies item can be reached.
                        # U2: outer-gated by ``present`` — Implies(present,
                        # Implies(visited, P)). present composes with the
                        # existing visited sentinel; off a capped Group/Roster present
                        # degrades to True so this is exactly the pre-U2
                        # ``Implies(visited, P)``.
                        self.constraints.append(
                            self._wrap_present(
                                item_id,
                                None,
                                Implies(
                                    self._visited_sentinel(item_id),  # Item is visited
                                    constraint,  # Precondition must be true
                                ),
                            )
                        )
                        # Dependencies are already added to dependency_graph in _build_precondition_constraint

            # Process postconditions BEFORE code blocks to match the runtime
            # lifecycle: precondition → collect outcome → postcondition → codeBlock.
            # This ensures postconditions reference variable versions from PRIOR
            # items' code blocks, not from the current item's code block (which
            # hasn't executed yet at postcondition evaluation time).
            for idx, cond in enumerate(effective_post):
                predicate = cond.get("predicate", "")
                if predicate:
                    constraint, deps = self._build_postcondition_constraint(predicate, item_id, idx)
                    if constraint is not None:
                        # If item is completed, postcondition must hold.
                        # U2: outer-gated by ``present`` (see precondition
                        # site above for the composition rationale).
                        self.constraints.append(
                            self._wrap_present(
                                item_id,
                                None,
                                Implies(
                                    self._visited_sentinel(item_id),  # Item has outcome
                                    constraint,  # Postcondition must be true
                                ),
                            )
                        )

            self._submission_versions[item_id] = dict(self.version_map)
            self._merge_pre_stores(item_id)

            # Process code blocks (state transitions) — AFTER postconditions
            if "codeBlock" in item and item["codeBlock"]:
                self._process_code_block(item_id, item["codeBlock"])

        # ------------------------------------------------------------------
        # Pass 3: Roster iterateOver dependency wiring.
        #
        # Done as a SEPARATE post-pass — after pass 2's per-item loop — for
        # two reasons:
        #
        # 1. Pass 2 lowers no condition of a Textarea-controlled item (no Z3
        #    var to constrain). But roster inner items can still be Textarea (see
        #    Canonical Example A's `q_notes`), and they need their iterateOver
        #    dependency registered for topology to order them correctly.
        # 2. Doing the walk after the full pass 2 guarantees `version_map`
        #    contains every variable defined by any codeBlock in the
        #    questionnaire — even codeBlocks that live later in source order
        #    than the roster (the plan's "forward reference" requirement).
        # ------------------------------------------------------------------
        for item in self.state.get_all_items():
            item_id = item.get("id")
            iterate_over = item.get("_roster_iterate_over") if item_id else None
            if not iterate_over:
                continue
            expr_tree = self._parsed(iterate_over, "eval")
            if expr_tree is None:
                # Malformed iterateOver — surface elsewhere; don't poison the
                # dep graph silently. FlowProcessor's runtime eval will surface
                # the same error via the roster_iterate_over warning channel.
                continue
            iter_deps = self._extract_dependencies_from_ast(expr_tree)
            self.dependency_graph.setdefault(item_id, set()).update(iter_deps)

        # ------------------------------------------------------------------
        # Pass 3.5 (U3): Roster bit-guarded unroll.
        #
        # Runs AFTER Pass 3 so ``version_map`` / ``item_vars`` are fully
        # populated (the iterateOver expression may reference a variable
        # written by a codeBlock that lives later in source order than the
        # roster). Purely ADDITIVE: it appends per-iteration domain/pre/post
        # copies gated by the bit-guard ``present`` Bool, and leaves the
        # canonical single-pass emission, ``item_order``, ``item_details``,
        # ``item_vars[item_id]`` and the dependency graph byte-identical — so
        # ItemClassifier / PathBasedValidator and topology see exactly what
        # they saw pre-U3 (only the constraint *set* grows). With no Roster
        # blocks present, nothing here fires (the U2 no-op invariant holds).
        # ------------------------------------------------------------------
        self._emit_roster_bit_guarded_unroll()

        # ------------------------------------------------------------------
        # Pass 3.6: capped-Group conditional-presence.
        #
        # SIBLING of Pass 3.5 — runs immediately after it, over the same
        # fully-built dependency graph / item_vars. Pass 3.5 keys solely on
        # ``_roster_*`` tags; this pass keys solely on ``_group_*`` tags (a
        # ``count``-capped Group; an uncapped Group carries no tag and is
        # modeled unconditionally by the canonical single-pass emission). The
        # two tag families are mutually exclusive (a block has exactly one
        # kind), so no item is processed by both. Purely additive: appends
        # one conditional-presence-gated domain/pre/post copy per inner item,
        # leaving the canonical single-pass emission, item_order, item_details,
        # item_vars and the dependency graph byte-identical. With no capped
        # Group present nothing fires (the U2 no-op invariant holds).
        # ------------------------------------------------------------------
        self._emit_capped_group_conditional_presence()

        # ------------------------------------------------------------------
        # Pass 4 (U8): capped-Group inner-item independence check.
        #
        # Runs LAST, after every dependency edge is wired (Pass 2 pre/post
        # references + Pass 3 roster iterateOver + codeBlock variable
        # assignments), so the resolved item-to-item graph it reads is
        # complete. It is the validation-time half of the two-layer R10
        # enforcement: the loader catches DIRECT sibling references
        # (``_validate_group_independence``); this pass catches the transitive /
        # variable-mediated edges the loader's AST name-match cannot see (item
        # A writes a var in its codeBlock, item B's precondition reads it).
        # Records a structured ``group_dependency`` coverage gap per offending
        # edge — surfaced loudly through the same block-id-keyed
        # ``coverage_gaps`` channel ``ItemClassifier.classify_all_items``
        # already reads. With no capped Group present nothing fires.
        # ------------------------------------------------------------------
        self._emit_capped_group_independence_gaps()

        # ------------------------------------------------------------------
        # Pass 5 (U1): undefined-name lint + variable read/write census.
        #
        # Runs LAST, after SSA is complete: ``version_history`` only holds every
        # real assignment target once every codeInit/codeBlock has been
        # processed, and definedness is file-scoped (a name assigned by a
        # codeBlock LATER in source order than the predicate that reads it is
        # still defined — ordering is the topology pass's concern, not this
        # one's). A purely additive walk of stored predicate / codeBlock ASTs:
        # it records ``undefined_name`` coverage gaps and fills
        # ``variable_census``, touching no constraint, dependency edge, or
        # existing classification.
        # ------------------------------------------------------------------
        self._detect_undefined_names_and_census()

        # Pass 6 (#1784): a blank answer is admitted only where the item's own
        # postconditions accept its None, read at its submission versions
        # (recorded per item in pass 2), so it runs once the build is done.
        self._built = True
        self._emit_blank_admissibility()
        self._lower_roster_masks()

    def _roster_label_keys(self, raw_labels: Any) -> list[int]:
        """Return the sorted power-of-2 label-key universe for a Roster item.

        ``_roster_labels`` is a ``{power-of-2 int : display str}`` map. YAML/
        JSON round-trips may stringify integer keys (the same coercion the
        FlowProcessor roster pass does — see ``_decorate_with_roster_progress``
        / ``_enter_roster_pass``), so keys are coerced to ``int`` here. Keys
        that are not positive powers of 2 are dropped silently: the U1 loader
        already loud-rejects malformed Roster ``labels``, so by Pass 3.5 the
        universe is well-formed; this is defence-in-depth for callers that
        bypass schema/loader validation. Sorted ascending so iteration order
        is deterministic (low bit first), matching the runtime walk.
        """
        keys: list[int] = []
        if isinstance(raw_labels, dict):
            for k in raw_labels:
                try:
                    ki = int(k)
                except (TypeError, ValueError):
                    continue
                # Positive power of two (1, 2, 4, …): n > 0 and n & (n-1) == 0.
                if ki > 0 and (ki & (ki - 1)) == 0:
                    keys.append(ki)
        return sorted(set(keys))

    def _emit_roster_bit_guarded_unroll(self) -> None:
        """U3: emit ``len(labels)`` bit-guarded copies of each Roster inner
        item's domain/pre/post constraints (R4, R7, R8).

        For a Roster inner item with label-key universe ``{2^j ...}`` and
        iterateOver expression ``E``:

        - For each label-key ``K`` (a compile-time literal power of 2) a
          per-iteration outcome var ``item_{id}@iter{K}`` is created and
          ``(item_id, K)`` is registered conditionally-present (U2 primitive
          — keeps ItemClassifier from calling the item ALWAYS and
          PathBasedValidator from calling a bit-unset iteration dead code).
        - The presence Bool is *defined* by the *literal power-of-2 mask*
          bit-test ``present(item, K)  ⇔  (E / K) % 2 == 1``. ``K`` is a
          compile-time constant, so ``/`` and ``%`` are div/mod-by-constant —
          decidable linear integer arithmetic, NO BitVec (plan Key Technical
          Decision: integer model retained).
        - The item's domain builders and its composed (block+item)
          precondition / postcondition predicates are re-emitted bound to the
          per-iteration var, each wrapped ``Implies(present(item,K), …)`` via
          ``_wrap_present``. Self ``.outcome`` references inside the
          predicates resolve to the per-iteration var by a scoped swap of
          ``self.item_vars[item_id]`` (restored in a ``finally``), mirroring
          how comprehension unrolling scopes ``local_bindings``.

        R8: bits of ``E`` beyond ``len(labels)`` are silently ignored — the
        unroll universe is exactly the declared label keys; ``E`` is never
        magnitude-validated or capped (matches runtime behavior).

        This deliberately makes the constraint count scale linearly with
        ``len(labels)`` (vs the prior flat single-pass) — that linear growth
        is the whole point of the unit; a worse-than-linear blow-up would be
        a bug (see the timing-shape assertion in the test suite).
        """
        # Track (block_id, iterate_over) pairs whose non-negativity constraint
        # has already been emitted — one constraint per Roster block is enough;
        # the expression is identical for every inner item in the same block.
        _roster_nonneg_emitted: set[tuple[str, str]] = set()

        for item in self.state.get_all_items():
            item_id = item.get("id")
            if not item_id:
                continue
            block_id = item.get("_roster_block_id")
            iterate_over = item.get("_roster_iterate_over")
            if not block_id:
                continue

            label_keys = self._roster_label_keys(item.get("_roster_labels"))
            if not label_keys:
                # No key to ask an iteration under, so nobody is ever asked
                # and there is nothing to unroll.
                self.mark_conditionally_present(item_id, None)
                continue

            # Register every (item, k) presence gate before the mask is
            # lowered (#2942): the mask can leave the item out whether or not
            # the model holds it. This flips ``_present_antecedent`` from True
            # to the real Bool for each key and tags the item, so ALWAYS is
            # never claimed for it.
            for k in label_keys:
                self.mark_conditionally_present(item_id, k)

            # Lower the iterateOver expression to a Z3 int ONCE. ``E`` may be
            # a bare variable (``family_mask``) or an item outcome
            # (``q_meals_eaten.outcome``); both lower via _ast_to_z3. One that
            # does not lower gets no unroll; ``_lower_roster_masks`` names it
            # in a warning.
            try:
                expr_tree = parse_condition(iterate_over, self.fold_lengths, truth=False).tree
            except SyntaxError:
                continue
            if any(isinstance(node, ast.ListComp) for node in ast.walk(expr_tree)):
                continue
            iter_z3 = self._ast_to_z3(expr_tree.body, item_id)
            if iter_z3 is None:
                continue

            # Non-negativity invariant: the bit-guard formula (E / K) % 2 == 1
            # relies on T-division semantics matching floor-division for
            # non-negative E. A codeBlock-computed iterateOver could be
            # negative; assert >= 0 explicitly so Z3 never explores that
            # branch and produces wrong bit interpretations.
            # Emitted once per (block_id, iterate_over) — every inner item in
            # the same block re-parses the same expression, so one constraint
            # is sufficient.
            nonneg_key = (block_id, iterate_over)
            if nonneg_key not in _roster_nonneg_emitted:
                self.constraints.append(iter_z3 >= IntVal(0, self.ctx))
                _roster_nonneg_emitted.add(nonneg_key)

            # Composed (block + item) conditions — same composition order
            # Pass-2 uses (block conditions take effect BEFORE item
            # conditions). Recomputed here rather than threaded from Pass-2
            # because Pass-2's loop scope does not persist.
            block = self.state.get_block(block_id) if block_id else None
            effective_pre, effective_post = self._compose_effective_conditions(block, item)

            for k in label_keys:
                # Bit-guard definition via the LITERAL power-of-2 mask ``k``.
                # ``(E / k) % 2 == 1`` is exactly "bit log2(k) of E is set":
                # integer division by the constant ``k`` shifts that bit to
                # the units position, ``% 2`` isolates it. Div/mod by a
                # compile-time constant stays in linear integer arithmetic
                # (decidable, cheap) — the explicit no-BitVec decision.
                bit_set = ((iter_z3 / k) % 2) == 1
                self.constraints.append(self._present_var(item_id, k) == bit_set)

                # Per-iteration outcome, its domain re-emitted present-gated:
                # a fresh Int for a scalar item, a fresh (lo, hi) pair for a
                # Range Question. Textarea / matrix / QuestionGroup inner
                # roster items have neither (no self-outcome predicate
                # lowering) — the presence gate + dependency edges still
                # apply, but there is nothing to bind, so skip the emit.
                iter_outcome = self._bind_scoped_outcome(item_id, k, f"iter{k}")
                if iter_outcome is None:
                    continue

                # Re-emit pre/post for this iteration via the shared helper:
                # scoped swap of the canonical outcome → ``self.outcome``
                # references lower to THIS iteration's var(s); restored in
                # ``finally`` so Pass-3.5 leaves the canonical model untouched.
                self._emit_pre_post_under_present(
                    item_id, k, effective_pre, effective_post, iter_outcome
                )

    def _lower_roster_masks(self) -> None:
        """When each Roster asks at least one iteration (``_roster_presence``),
        and ``unmodelled_masks`` for each one whose mask the model does not hold.

        The mask is judged as the runtime judges it (``_enter_roster_pass``):
        once, where the walk reaches the Roster's first item, whatever that
        item's gate says, and a value that is no whole number from 0 up (a
        ``None`` from an answer that was skipped or left blank) asks nobody. So
        it is lowered as a condition of the first item at its place, under the
        precondition rule, where a read that raises is not True. One outside
        the condition grammar, or reading a value code computes in a form the
        model does not verify, has no presence: the Roster is then reported
        (#2942) and no implication of its items is assumed
        (``item_implication``).
        """
        for item in self.state.get_all_items():
            block_id, mask = item.get("_roster_block_id"), item.get("_roster_iterate_over")
            if not item.get("id") or not block_id or not mask or block_id in self._roster_presence:
                continue
            keys = self._roster_label_keys(item.get("_roster_labels"))
            if not keys:
                self._roster_presence[block_id] = BoolVal(False, self.ctx)
                continue
            # One test per run of consecutive keys, not one per key: a disjunction
            # over many keys costs the solver seconds an item.
            runs: list[list[int]] = []
            for key in keys:
                if runs and key == runs[-1][1]:
                    runs[-1][1] = key * 2
                else:
                    runs.append([key, key * 2])
            ticked = " or ".join(f"({mask}) // {low} % {end // low} != 0" for low, end in runs)
            predicate = f"({mask}) >= 0 and ({ticked})"
            held = self._runtime_version_cache.pop(item["id"], None)
            self._entering_roster = True
            try:
                presence, exact, gaps = self._lower_conditions_at(
                    item["id"], (predicate,), "precondition", True, late=False
                )
            finally:
                self._entering_roster = False
                self._runtime_version_cache.pop(item["id"], None)
                if held is not None:
                    self._runtime_version_cache[item["id"]] = held
            self._roster_presence[block_id] = presence if exact else None
            if exact:
                continue
            if unverified := [name for _, _, reads in gaps for name in reads or []]:
                self.unmodelled_masks[block_id] = ("inexact_condition", unverified)
            else:
                self.unmodelled_masks[block_id] = ("skipped_condition", self._unlowered_mask_constructs(predicate))

    def _unlowered_mask_constructs(self, predicate: str) -> list[str]:
        """What kept a Roster's mask, tested by ``predicate``, out of the model:
        the construct outside the grammar, else the causes a condition's
        coverage gap names (``_unlowered_causes``)."""
        tree = self.condition_tree(predicate)
        if tree is None:
            return [UNMODELLED_FORM]
        if (construct := self._outside_grammar(predicate)) is not None:
            return [construct]
        nodes, ranges, groups, matrices = self._unlowered_causes(tree.body)
        return [
            *nodes,
            *(f"the Range answer of '{item_id}'" for item_id in ranges),
            *(f"the QuestionGroup '{item_id}'" for item_id in groups),
            *(f"the MatrixQuestion '{item_id}'" for item_id in matrices),
        ]

    def _capped_group_blocks(self) -> dict[str, list[dict[str, Any]]]:
        """Group ``count``-capped Group inner items by their block, in stable
        file order.

        Returns ``{block_id: [item, ...]}``. Items are collected in
        ``get_all_items()`` order for determinism. A capped-Group item carries
        the ``_group_block_id`` tag (set by the loader only when the Group
        declares ``count``); an uncapped Group adds no tag, so its items never
        appear here and stay on the canonical unconditional path. Group tags
        are mutually exclusive with Roster tags (a block has exactly one
        kind), so a Roster item never appears here.
        """
        blocks: dict[str, list[dict[str, Any]]] = {}
        for item in self.state.get_all_items():
            item_id = item.get("id")
            if not item_id:
                continue
            block_id = item.get("_group_block_id")
            if not block_id:
                continue
            blocks.setdefault(block_id, []).append(item)
        return blocks

    def _emit_capped_group_conditional_presence(self) -> None:
        """Validate ``count``-capped Group blocks via the shared U2
        conditional-presence primitive — single-presence-per-item, no ordering
        enumeration (R12, R14).

        A capped Group asks at most ``count`` of its inner items in canonical
        order; any inner item can be left undrawn (precondition-skipped, or
        beyond the cap). Each inner item is therefore modeled as
        **conditionally present**: never ALWAYS and never dead code (a not-drawn
        item is neither), and its domain/pre/post bind only when it is drawn.

        There is exactly ONE presence variable per inner item (``k = 0``): the
        item is marked conditionally-present once, and its domain/pre/post bind
        only under that present var. No ordering enumeration and no component
        permutation — a single presence var per item, emitted in canonical
        order; the inner-item independence rule is enforced in U8, out of this
        pass's scope.

        An **uncapped** Group carries no ``_group_*`` tag, so its items never
        reach this pass — they stay on the canonical unconditional single-pass
        emission, which is what keeps a genuinely unreachable item in an
        uncapped Group classifying NEVER / dead-code rather than masking it as
        CONDITIONAL (R13).

        Composition mirrors Pass-2 and the Roster unroll: the block
        precondition gates the whole block (prepended to each item's
        precondition, block-before-item order); the block postcondition
        applies to drawn items only (prepended to each item's postcondition).
        Both compose with the visited sentinel and are wrapped under the
        ``present`` gate.

        Selection-index ``k`` is always ``0`` — a single presence per item.
        Roster uses power-of-2 label keys; capped-Group items never carry
        Roster tags, so the keyspaces never collide.
        """
        for block_id, items in self._capped_group_blocks().items():
            block = self.state.get_block(block_id)

            for item in items:
                item_id = item["id"]

                # Register (item, 0) conditionally-present: flips the U2
                # antecedent from True to the real present Bool AND tags the
                # item as one the cap may leave out (never ALWAYS, never dead
                # code). Called exactly once per inner item.
                self.mark_conditionally_present(item_id, 0)

                effective_pre, effective_post = self._compose_effective_conditions(block, item)

                # Per-item presence-scoped outcome (one var, or a Range pair)
                # so the drawn item's typing/feasibility check is independent
                # of its unconditional canonical-pass outcome.
                sel_outcome = self._bind_scoped_outcome(item_id, 0, "group0")
                if sel_outcome is None:
                    # Textarea / matrix / QuestionGroup capped-Group
                    # item: nothing to bind. The presence registration above
                    # still tags it classification-safe; self.outcome-free
                    # predicates lower without a per-selection var, so skip
                    # the emit (mirrors the Roster Textarea branch in Pass 3.5).
                    continue

                # Re-emit pre/post present-gated via the shared helper. Block
                # precondition gates the whole block; composed with the item
                # precondition and the visited sentinel under the present gate
                # — block postcondition applies to drawn items only by the same
                # gate (``effective_pre``/``effective_post`` already include the
                # block-level conditions per the composition above).
                self._emit_pre_post_under_present(
                    item_id, 0, effective_pre, effective_post, sel_outcome
                )

    def _bind_scoped_outcome(
        self, item_id: str, k: int, suffix: str
    ) -> ExprRef | tuple[ExprRef, ExprRef] | None:
        """Create the ``(item, k)``-scoped copy of an item's outcome and emit
        its domain gated by ``present(item, k)``.

        Shared by the Roster unroll (``suffix`` ``iter{K}``) and the
        capped-Group pass (``group0``). A scalar item gets one Int,
        ``item_{id}@{suffix}``, bound by its scalar domain builders; a Range
        Question gets a pair, ``item_{id}@{suffix}@lo`` / ``@hi``, bound by its
        pair builders. Anything else (Textarea, matrix, QuestionGroup) has no
        scoped outcome and returns None: a condition that reads a scoped
        QuestionGroup is a coverage gap instead (``_unlowered_group_reads``).
        """
        if item_id in self.item_pairs:
            lo_name, hi_name = _range_end_names(item_id, suffix)
            pair = (Int(lo_name, self.ctx), Int(hi_name, self.ctx))
            for build in self._pending_pair_domain_constraints.get(item_id, []):
                self.domain_constraints.append(self._wrap_present(item_id, k, build(*pair)))
            return pair
        if item_id in self.item_vars:
            var = Int(_scoped_name(item_id, suffix), self.ctx)
            for build in self._pending_domain_constraints.get(item_id, []):
                self.domain_constraints.append(self._wrap_present(item_id, k, build(var)))
            return var
        return None

    def _emit_capped_group_independence_gaps(self) -> None:
        """U8 validation-time layer: flag intra-Group dependency edges in
        ``count``-capped Groups as ``group_dependency`` coverage gaps (R10).

        A capped Group asks at most ``count`` of its inner items; the draw can
        evict any of them. If one inner item depends on a SIBLING inner item of
        the same Group, the dependant's precondition / postcondition / codeBlock
        may evaluate against the undrawn sibling's ``None`` outcome at runtime.
        The runtime ``FlowProcessor`` never validates, so this — together with
        the loader's direct-reference check — is the rule's only enforcement.

        Soundness over the loader's name-match: this reads the REAL resolved
        item-to-item dependency graph (the asking order's ``topology.dependencies``
        resolves transitive / variable-mediated edges — q_b → var:x → q_a
        collapses to q_b → q_a), so it catches the variable-mediated case the loader's AST
        name view structurally cannot. Cross-block edges are allowed: an edge is
        flagged ONLY when BOTH endpoints are inner items of the SAME capped
        Group (the dependant's ``_group_block_id`` equals the dependency's).

        Surfacing follows the existing block-level coverage-gap mechanism: the
        gap is recorded under the BLOCK id key in ``self.coverage_gaps`` (a key
        disjoint from ``item_order``), which ``ItemClassifier.classify_all_items``
        surfaces once as a synthetic block-keyed result entry. ``validate_qml_file``
        reads those gaps from ``issues[]`` (the ``group_dependency`` → issue
        mapping is wired in U10's Portor tool). No swallowed ``None`` — each
        offending edge is recorded explicitly and a loud WARNING is emitted, per
        the silent-drop learning that governs this module.

        Gap shape (one per offending edge)::

            {"kind": "group_dependency", "block_id": <id>,
             "item_id": <dependant inner item>, "depends_on": <sibling inner item>}
        """
        capped_blocks = self._capped_group_blocks()
        if not capped_blocks:
            # No capped Group → nothing to check (the common case). Avoid the
            # cost of resolving the full transitive dependency graph.
            return

        # Map every capped-Group inner item id to its block id so an edge's
        # endpoints can be tested for same-Group membership in O(1).
        item_to_block: dict[str, str] = {}
        for block_id, items in capped_blocks.items():
            for item in items:
                item_id = item.get("id")
                if item_id:
                    item_to_block[item_id] = block_id

        # Resolved item-to-item dependencies (transitive through variables).
        resolved_deps = self.topology.dependencies

        for item_id, block_id in item_to_block.items():
            for dep_id in sorted(resolved_deps.get(item_id, set())):
                # Flag only intra-Group edges: the dependency must be a SIBLING
                # inner item of the SAME capped Group. Cross-block edges (and
                # edges into items of a *different* capped Group) are allowed.
                if item_to_block.get(dep_id) != block_id:
                    continue
                # The asking order already discards self-edges, but guard
                # defensively — a self-reference is not an independence breach.
                if dep_id == item_id:
                    continue
                self._record_group_dependency_gap(block_id, item_id, dep_id)

    def _record_group_dependency_gap(
        self, block_id: str, item_id: str, depends_on: str
    ) -> None:
        """Record one capped-Group intra-dependency gap (U8) and WARN once.

        Keyed by ``block_id`` (disjoint from ``item_order``) so
        ``ItemClassifier.classify_all_items`` surfaces it as a synthetic
        block-level entry. Duplicate ``(item_id, depends_on)`` edges under the
        same block are a no-op so a re-resolved graph never double-reports.
        """
        gaps = self.coverage_gaps.setdefault(block_id, [])
        for existing in gaps:
            if (
                existing.get("kind") == "group_dependency"
                and existing.get("item_id") == item_id
                and existing.get("depends_on") == depends_on
            ):
                return
        gaps.append(
            {
                "kind": "group_dependency",
                "block_id": block_id,
                "item_id": item_id,
                "depends_on": depends_on,
            }
        )
        self.logger.warning(
            "capped Group '%s' inner item '%s' depends on sibling inner item "
            "'%s' — inner items of a count-capped Group must be independent "
            "(the draw can leave '%s' undrawn, so its outcome may be None at "
            "evaluation time). Move the dependency to a separate block or remove "
            "the count cap.",
            block_id,
            item_id,
            depends_on,
            depends_on,
        )

    def _process_code_block(self, context_id: str, code: str):
        """Process code block and create SSA versions for assignments.

        Handles ast.Assign, ast.AugAssign, and ast.Attribute targets, in
        statement order under the path of the branches holding them (#1843,
        ``_lower_code_statements``). Tracks Variable → Item/Variable
        dependencies in the dependency graph, including those from enclosing
        if-conditions for nested assignments.

        An item's codeBlock reads an item that may be ``None`` the way Python
        does (#1776, ``_CodeReads``): each assigned value is lowered with the
        item's None choice, and an assignment the block may not reach (a read
        raised first) keeps its target's old value.
        """
        tree = self._parsed(code, "exec")
        if tree is None:
            self.logger.error(f"Syntax error in code block for {context_id}")
            return
        # Build parent map so we can find enclosing if-conditions
        parent_map = self._build_parent_map(tree)
        outer_blank, self._predicate_blank = self._predicate_blank, {}
        outer_reads = self._code_reads
        try:
            reads = self._code_reads = _CodeReads(self, tree, context_id, parent_map)
            entry = dict(self.version_map)
            marks = None
            if context_id != "__init__":
                marks = _UnknownMarks(
                    tree, self._version_mark, lambda item_id: self._code_blank(item_id, reads), BoolVal(True, self.ctx)
                )
            self._lower_code_assignments(tree, context_id, parent_map, reads)
            if marks is not None:
                self._settle_marks(marks, entry)
        finally:
            self._predicate_skipped, self._predicate_blank = {}, outer_blank
            self._code_reads = outer_reads
        self._note_outside_stores(context_id, tree)

        for item_id in self._stored_outcomes(tree):
            if item_id is not None and self._is_question_group(item_id):
                self._record_group_write(item_id, context_id)

    def _code_blank(self, item_id: str, reads: _CodeReads) -> BoolRef | None:
        """When ``item_id`` is blank as a codeBlock reads it, for the #1044
        mark (``_UnknownMarks``): the choice the block's values read (a scalar
        Question, ``_CodeReads``), else the item's blank choice when it may be
        left blank at all (``_blank_candidate``)."""
        choice = reads._blank.get(item_id)
        if choice is None and self._blank_candidate(item_id):
            choice = self._blank_choice(item_id)
        return choice

    def _version_mark(self, var_name: str) -> BoolRef | None:
        """When the version of ``var_name`` the build reads now is marked
        unknown (``_marks``), ``None`` when never."""
        version = self.version_map.get(var_name)
        return None if version is None else self._marks.get(_ssa_key(var_name, version))

    def _settle_marks(self, marks: _UnknownMarks, entry: dict[str, int]) -> None:
        """Record the marks one codeBlock leaves (#1844), as the runtime
        settles ``_unknown_after``'s result: a variable it marked is marked;
        one it cleared keeps its incoming mark unless its value changed (the
        runtime compares the value before and after the block). A mark on a
        variable the block gave no new version (a container it mutated) joins
        that version's mark: wider for a read before the block, never
        narrower. A new version the walk neither marked nor cleared (a
        ``match`` body, a walrus: ``_unknown_after`` does not walk them, so
        the runtime keeps the mark) carries its incoming mark on."""
        versioned = {name for name, version in self.version_map.items() if entry.get(name) != version}
        for name in sorted(set(marks.marked) | set(marks.cleared) | versioned):
            before, after = entry.get(name), self.version_map.get(name)
            incoming = None if before is None else self._marks.get(_ssa_key(name, before))
            if after is None:
                continue
            if after == before:
                mark = _any(incoming, marks.marked.get(name))
            else:
                changed: BoolRef | None = BoolVal(True, self.ctx)
                if before is not None:
                    old, new = self.z3_vars.get(_ssa_key(name, before)), self.z3_vars.get(_ssa_key(name, after))
                    # Values of two sorts cannot be compared; keeping the
                    # incoming mark is the wider reading.
                    changed = None if old is None or new is None or old.sort() != new.sort() else old != new
                cleared = marks.cleared.get(name)
                kept = _all(incoming, marks._not(_all(cleared, changed)))
                mark = _any(marks.marked.get(name), kept)
            if mark is not None:
                self._marks[_ssa_key(name, after)] = mark

    def _variable_mark(self, var_name: str) -> BoolRef | None:
        """Whether a condition leaf reading ``var_name`` now reads a value the
        runtime marked unknown (#1044, #1844): a fresh ``mark@`` Bool under the
        version's mark formula, or ``None`` when it is never marked.

        The fresh Bool makes the mark a possibility, never a certainty, so a
        world without it always remains: the mark only withholds ALWAYS /
        TAUTOLOGICAL (the runtime may skip the item, or waive the check), and
        never produces NEVER / INFEASIBLE where the model without it had none.
        An open read (``_runtime_versions``) may be any version, so it takes
        any version's mark."""
        if var_name in self._open_reads:
            upper = _any(
                *(self._marks.get(_ssa_key(var_name, version)) for version, _ in self.version_history.get(var_name, []))
            )
            label = f"{var_name}@{self._open_reads[var_name]}"
        else:
            version = self.version_map.get(var_name)
            if version is None:
                return None
            upper = self._marks.get(_ssa_key(var_name, version))
            label = f"{var_name}@{version}"
        if upper is None:
            return None
        # ``@`` cannot occur in an item id, so no item or variable shares the name.
        return And(Bool(f"mark@{label}", self.ctx), upper)

    def _lower_code_assignments(
        self, tree: ast.Module, context_id: str, parent_map: dict, reads: _CodeReads
    ) -> None:
        """Lower one codeBlock's assignments in statement order, each under the
        path condition of the ``if`` / ``elif`` / ``else`` branches holding it
        (#1843), its value read through ``reads`` (#1776)."""
        outer, self._block_unheld = self._block_unheld, False
        self._unbound_names = unbound_reads(tree)
        try:
            self._code_roster = self._roster_of(context_id)
            try:
                self._lower_code_statements(tree.body, None, context_id, parent_map, reads, ())
            finally:
                self._code_roster = None
        finally:
            self._block_unheld = outer

    def _lower_code_statements(
        self,
        statements: list[ast.stmt],
        path: BoolRef | None,
        context_id: str,
        parent_map: dict,
        reads: _CodeReads,
        guards: tuple[str, ...],
    ) -> None:
        """Lower ``statements`` in order under ``path`` (``None``: always run).
        ``guards`` names why each enclosing ``if`` test that is no verified
        form is none (``_unverified_test``): what is written under one is
        unverified with it.

        An assignment under a path is ``new == If(path, value, old)``: where the
        path is not taken the variable keeps its version, so an ``if`` / ``else``
        pair needs no join (the ``else`` assignment's ``old`` is the ``if``
        one's, equal to the version before both off its path) and ``if False:``
        changes nothing. A branch test is lowered as the codeBlock reads it
        (``_code_branch_test``).

        The code grammar is judged first (``_code_outside``). A statement
        outside it gets no formula: every name it may bind takes a fresh
        unconstrained version named by the construct
        (``_widen_code_statement``, or the assignment's own target), the
        items it reaches are unverified (``_unfollowed_answer_stores``),
        and, unless it only binds a constant to a name, it may raise where
        the model cannot tell, so nothing after it in the unit certainly ran
        (``_CodeReads.note_unheld``). An ``if`` is judged by its test, and its
        branches statement by statement. A statement inside the grammar that
        reads what no number stands for (``_unheld_read``) gets no formula
        either, binds unverified versions and may stop its unit."""
        for statement in statements:
            self._widen_walrus_targets(statement, context_id, parent_map)
            self._note_reads(statement, path, context_id, reads)
            outside = self._code_outside(statement)
            # No formula stands for a statement outside the grammar, nor for
            # one inside it that reads what no number stands for.
            unheld = outside or self._unheld_read(statement, context_id, reads)
            if unheld is not None and not (outside is not None and self._binds_a_constant(statement)):
                reads.note_unheld(statement, formula_free=outside is not None)
                self._block_unheld = True
            elif not isinstance(statement, (ast.If, ast.Pass)) and not self._lowers_whole(statement, context_id):
                # A value the model does not hold whole may raise where it
                # cannot tell (#2259, ``_note_pre_store``).
                self._block_unheld = True
            if isinstance(statement, ast.If):
                test, unverified = self._code_branch_test(statement, context_id, reads, unheld)
                inner = guards if unverified is None or unverified in guards else (*guards, unverified)
                if str(test).startswith("branch@"):
                    # A test that does not lower may raise where the model cannot tell.
                    self._block_unheld = True
                # A test that raises runs neither branch (the block stops,
                # ``CodeExecutionError``); later statements see it through
                # ``_CodeReads`` (``_halted_within`` / ``_halted_before``).
                raised = reads._statement_raise(statement)
                ran = [p for p in (path, Not(raised) if raised is not None else None) if p is not None]
                taken = And(*ran, test) if ran else test
                skipped = And(*ran, Not(test)) if ran else Not(test)
                self._lower_code_statements(statement.body, taken, context_id, parent_map, reads, inner)
                self._lower_code_statements(statement.orelse, skipped, context_id, parent_map, reads, inner)
                continue
            outer, self._formula_free = self._formula_free, unheld is not None
            try:
                if isinstance(statement, ast.Assign) or (
                    isinstance(statement, ast.AnnAssign) and statement.value is not None
                ):
                    self._lower_code_assign(statement, path, context_id, parent_map, reads, guards, unheld)
                elif isinstance(statement, ast.AugAssign):
                    self._lower_code_aug_assign(statement, path, context_id, parent_map, reads, guards, unheld)
                elif outside is not None:
                    self._widen_code_statement(statement, context_id, parent_map, outside)
            finally:
                self._formula_free = outer

    def _code_outside(self, statement: ast.stmt) -> str | None:
        """The first construct of one codeInit or codeBlock statement outside
        the verified code grammar (``grammar.outside_code_grammar``), named
        for an author, or ``None``. An ``if`` is judged by its test alone:
        its branches are statements of their own."""
        held = self._code_verdicts.get(id(statement))
        if held is None or held[0] is not statement:
            items, textareas, checkboxes, ranges, cells = self._grammar_item_kinds()
            verdict = outside_code_grammar(
                statement.test if isinstance(statement, ast.If) else statement,
                items=items,
                textareas=textareas,
                checkboxes=checkboxes,
                ranges=ranges,
                cells=cells,
                reserved=_sandbox_names() | _RUNNER_NAMES,
                rebound=self._rebound_builtins(),
                exponents=self._exponent_values(),
            )
            held = self._code_verdicts[id(statement)] = (statement, verdict)
        return held[1]

    def _code_compiles(self) -> bool:
        """Whether Python compiles codeInit and every codeBlock. A unit can
        parse and still be refused whole when it runs (a top-level
        ``return``, an assignment to ``__debug__``): the build follows its
        statements, the runtime runs none of them."""
        if self._compiles is None:
            self._compiles = True
            for code in [self.state.get_code_init(), *(item.get("codeBlock") for item in self.state.get_all_items())]:
                if not code:
                    continue
                try:
                    compile(code, "<code>", "exec", dont_inherit=True)
                except (SyntaxError, ValueError, OverflowError, RecursionError):
                    self._compiles = False
                    break
        return self._compiles

    def _all_code_simple(self) -> bool:
        """Whether every codeBlock of the questionnaire is simple: only
        ``pass``, assignments to variables and ``if``s, over comparisons,
        ``and`` / ``or`` / ``not``, arithmetic, whole-number literals, variables
        and the answer of the block's own item, which is a whole-number
        Question; no other item's name and no dunder name anywhere. Any
        other block may hold what the model reads otherwise than the
        runtime (another item's answer before it is asked, a Comment's
        answer, a name the runner drops), and a variable carries that into
        every block after it. No condition may reach into an item past its
        answer, store into one or name a Comment either."""
        if self._code_simple is None:
            plain = (
                ast.Module, ast.Pass, ast.If, ast.Assign, ast.AugAssign, ast.Name, ast.Attribute, ast.Constant,
                ast.BoolOp, ast.UnaryOp, ast.BinOp, ast.Compare, ast.List, ast.Tuple,
                ast.boolop, ast.unaryop, ast.operator, ast.cmpop, ast.expr_context,
            )
            whole = self._whole_number_questions()
            simple = True
            for item in self.state.get_all_items():
                code, owner = item.get("codeBlock"), item.get("id")
                tree = self._parsed(code, "exec") if code else None
                if not code:
                    continue
                if tree is None:
                    simple = False
                    break
                own_reads: set[int] = set()
                for node in ast.walk(tree):
                    if not isinstance(node, plain):
                        simple = False
                    elif isinstance(node, ast.Attribute):
                        own = isinstance(node.value, ast.Name) and node.value.id == owner
                        if not (own and node.attr == "outcome" and isinstance(node.ctx, ast.Load) and owner in whole):
                            simple = False
                        own_reads.add(id(node.value))
                    elif isinstance(node, ast.Constant) and type(node.value) is not int:
                        simple = False
                for node in ast.walk(tree):
                    if isinstance(node, ast.Name) and id(node) not in own_reads:
                        if node.id in self.item_details or node.id.startswith("__"):
                            simple = False
                if not simple:
                    break
            # A condition that reaches into an item past its answer, or stores
            # into one (a comprehension target), may change it with no code
            # store; a Comment has no answer, which the model reads as a number.
            comments = {item.get("id") for item in self.state.get_all_items() if item.get("kind") == "Comment"}
            for details in self.item_details.values():
                for condition in [*details["preconditions"], *details["postconditions"]]:
                    predicate = condition.get("predicate") if isinstance(condition, dict) else None
                    tree = self.condition_tree(predicate) if isinstance(predicate, str) else None
                    if tree is None or any(
                        (isinstance(node, ast.Attribute) and (node.attr != "outcome" or not isinstance(node.ctx, ast.Load)))
                        or (isinstance(node, ast.Name) and node.id in comments)
                        for node in ast.walk(tree)
                    ):
                        simple = False
            self._code_simple = simple
        return self._code_simple

    def _unbound_init_names(self) -> frozenset[str]:
        """The names codeInit binds that may be unbound afterwards: none
        when every statement of it is a plain assignment of whole-number
        literals, ``+`` / ``-`` / ``*`` and names it bound before to names, which
        the sandbox admits and Python cannot stop; every name it binds
        otherwise (the sandbox refuses a unit whole for one statement, and
        a statement that raises leaves the later ones unrun)."""
        if self._init_unbound is None:
            code = self.state.get_code_init()
            tree = self._parsed(code, "exec") if code else None
            bound: set[str] = set()
            plain = tree is not None
            for statement in tree.body if tree is not None else []:
                safe = (
                    isinstance(statement, ast.Assign)
                    and all(
                        isinstance(target, ast.Name) and not target.id.startswith("__") for target in statement.targets
                    )
                    and all(
                        (isinstance(node, ast.Constant) and type(node.value) is int)
                        or (isinstance(node, ast.Name) and node.id in bound)
                        or (isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult)))
                        or (isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)))
                        or isinstance(node, (ast.operator, ast.unaryop, ast.expr_context))
                        for node in ast.walk(statement.value)
                    )
                )
                if not safe:
                    plain = False
                    break
                bound |= {target.id for target in statement.targets}
            self._init_unbound = (
                frozenset()
                if plain or tree is None and not code
                else frozenset(name for name, units in self._binding_units().items() if None in units)
            )
        return self._init_unbound

    def _whole_number_questions(self) -> frozenset[str]:
        """The Questions whose answer is one whole number at runtime: a
        Radio, Dropdown, Editbox or Slider (``_CodeReads.raises_exactly``)."""
        if self._whole_number_items is None:
            self._whole_number_items = frozenset(
                item["id"]
                for item in self.state.get_all_items()
                if item.get("id")
                and item.get("kind") == "Question"
                and (item.get("input") or {}).get("control") in ("Radio", "Dropdown", "Editbox", "Slider")
            )
        return self._whole_number_items

    def _binding_units(self) -> dict[str, set[str | None]]:
        """Per name, the code units that bind it in any form
        (``_bound_identifiers``): the item whose codeBlock does, ``None`` for
        codeInit. Read off the code once."""
        if self._bound_by is None:
            bound_by: dict[str, set[str | None]] = {}
            units = [(None, self.state.get_code_init()), *((item.get("id"), item.get("codeBlock")) for item in self.state.get_all_items())]
            for unit, code in units:
                tree = self._parsed(code, "exec") if code else None
                if tree is not None:
                    for name in self._bound_identifiers(tree):
                        bound_by.setdefault(name, set()).add(unit)
            self._bound_by = bound_by
        return self._bound_by

    def _possibly_none_names(self) -> frozenset[str]:
        """The variables some codeInit or codeBlock may leave holding a
        ``None`` an answer gave it, read off the code once, wider than any
        walk: a name assigned from a value that reads an answer or another
        such name in any form (``x = q.outcome``, ``y = x if c else 1``), and
        a name bound in any way but a plain, annotated or augmented
        assignment to it (a loop or ``with`` target, an unpacking, a walrus,
        a ``match`` capture, a parameter). A blank answer copied this way is
        Python's ``None`` to every later codeBlock, whatever mark the runtime
        puts on the variable for conditions (``_CodeReads.raises_exactly``)."""
        if self._possibly_none is None:
            assigned: list[tuple[set[str], ast.expr]] = []
            names: set[str] = set()
            for code in [self.state.get_code_init(), *(item.get("codeBlock") for item in self.state.get_all_items())]:
                tree = self._parsed(code, "exec") if code else None
                if tree is None:
                    continue
                plain: set[int] = set()
                for node in ast.walk(tree):
                    if isinstance(node, ast.Assign):
                        targets = [target for target in node.targets if isinstance(target, ast.Name)]
                    elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and node.value is not None:
                        targets = [node.target] if isinstance(node.target, ast.Name) else []
                    else:
                        continue
                    plain.update(id(target) for target in targets)
                    assigned.append(({target.id for target in targets}, node.value))
                names |= {
                    node.id
                    for node in ast.walk(tree)
                    if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)) and id(node) not in plain
                }
                names |= {
                    arg.arg
                    for node in ast.walk(tree)
                    if isinstance(node, ast.arguments)
                    for arg in [*node.posonlyargs, *node.args, *node.kwonlyargs, node.vararg, node.kwarg]
                    if arg is not None
                }
                names |= {
                    name
                    for node in ast.walk(tree)
                    for name in (
                        [node.name] if isinstance(node, (ast.MatchAs, ast.MatchStar, ast.ExceptHandler, ast.FunctionDef)) and node.name
                        else [node.rest] if isinstance(node, ast.MatchMapping) and node.rest
                        else []
                    )
                }
            changed = True
            while changed:
                changed = False
                for targets, value in assigned:
                    if targets <= names:
                        continue
                    if any(
                        outcome_ref_name(node) is not None
                        or (isinstance(node, ast.Name) and (node.id in names or node.id in self.item_details))
                        for node in ast.walk(value)
                    ):
                        names |= targets
                        changed = True
            self._possibly_none = frozenset(names)
        return self._possibly_none

    def _rebound_builtins(self) -> frozenset[str]:
        """The names the sandbox binds that some codeInit or codeBlock binds
        too, in any form and any scope (``_bound_identifiers``): a call of one
        is then no call of the built-in. Read off the code once."""
        if self._rebound is None:
            bound: set[str] = set()
            for code in [self.state.get_code_init(), *(item.get("codeBlock") for item in self.state.get_all_items())]:
                tree = self._parsed(code, "exec") if code else None
                if tree is not None:
                    bound |= self._bound_identifiers(tree)
            self._rebound = frozenset(bound & _sandbox_names())
        return self._rebound

    @staticmethod
    def _bound_identifiers(node: ast.AST) -> set[str]:
        """Every identifier ``node`` binds or declares, in any scope: a name
        stored into or deleted (a comprehension's variable included), a
        parameter, a ``match`` capture, an ``except … as`` name, a definition's
        own name, a ``global`` / ``nonlocal`` name."""
        names: set[str] = set()
        for child in ast.walk(node):
            if isinstance(child, ast.Name) and not isinstance(child.ctx, ast.Load):
                names.add(child.id)
            names.update(StaticBuilder._declared_names(child))
        return names

    @staticmethod
    def _declared_names(node: ast.AST) -> list[str]:
        """The identifiers one node names other than as an ``ast.Name``: a
        parameter, a ``match`` capture, an ``except … as`` name, a
        definition's own name, a ``global`` / ``nonlocal`` name."""
        if isinstance(node, ast.arg):
            return [node.arg]
        if isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
            return [node.name] if node.name else []
        if isinstance(node, ast.MatchMapping):
            return [node.rest] if node.rest else []
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return [node.name]
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            return list(node.names)
        return []

    def _outside_code(self, statements: list[ast.stmt]) -> Iterator[tuple[ast.AST, str]]:
        """``(the part judged, construct)`` of each statement outside the code
        grammar (``_code_outside``), in order: the statement, or the test of
        an ``if``, whose branches are walked."""
        for statement in statements:
            construct = self._code_outside(statement)
            if construct is not None:
                yield (statement.test if isinstance(statement, ast.If) else statement), construct
            if isinstance(statement, ast.If):
                yield from self._outside_code(statement.body)
                yield from self._outside_code(statement.orelse)

    @staticmethod
    def _binds_a_constant(statement: ast.stmt) -> bool:
        """Whether ``statement`` only binds a literal to plain names
        (``v = "a"``, ``v = None``): outside the code grammar or not, it
        cannot raise."""
        return (
            isinstance(statement, ast.Assign)
            and isinstance(statement.value, ast.Constant)
            and all(isinstance(target, ast.Name) for target in statement.targets)
        )

    def _unheld_read(self, statement: ast.stmt, context_id: str, reads: _CodeReads) -> str | None:
        """Why a statement inside the code grammar reads what no number
        stands for (in its value, or in its ``if`` or ternary test), named
        for an author, or ``None``: a variable at a version that is no
        verified whole number (``_read_constructs``), an answer code leaves
        unverified, and in codeInit any answer (none is given yet) and a name
        no assignment that certainly ran has bound (one first bound under an
        ``if``, or after a statement that may stop). Python may raise on such
        a read where the model cannot tell, so the statement may stop its
        unit, gets no formula and binds unverified versions.

        One read is held instead: a ``None`` the block's own model accounts
        for (``_CodeReads``), of a variable whose only construct is being
        possibly ``None``. A codeBlock models a name that may be unbound
        itself (#2258, ``_read_variables``)."""
        own = statement.test if isinstance(statement, ast.If) else statement
        init = context_id == "__init__"
        held = {id(node) for node, _, _, _ in reads._reads.get(id(statement), [])}
        parents = reads._parents
        for part in ast.walk(own):
            owner = outcome_ref_name(part)
            if owner is not None and isinstance(part.ctx, ast.Load):
                if init:
                    return NONE_VALUE
                if owner in self._unverified_answers:
                    return self._unverified_answers[owner]
                continue
            if not isinstance(part, ast.Name) or part.id in self.item_details:
                continue
            parent = parents.get(part)
            updated = isinstance(parent, ast.AugAssign) and parent.target is part
            if not (isinstance(part.ctx, ast.Load) or updated):
                continue
            if (
                (isinstance(parent, ast.Attribute) and parent.value is part)
                or (isinstance(parent, ast.Call) and parent.func is part)
                or _bound_in_scope(part, parents)
            ):
                continue
            constructs = self._read_constructs(part.id)
            if constructs and not (id(part) in held and set(constructs) <= {NONE_VALUE}):
                return constructs[0]
            if init and not any(
                (part.id, version) in self._binding_versions for version, _ in self.version_history.get(part.id, [])
            ):
                return _MAYBE_UNBOUND
        return None

    def _lowers_whole(self, statement: ast.stmt, context_id: str) -> bool:
        """Whether the model holds an assignment's value whole (#2259): it
        lowers to a number, so no raise it cannot tell hides in it
        (``_note_pre_store``). A ``None`` literal stores nothing."""
        value = getattr(statement, "value", None)
        if value is None or is_none_literal(value):
            return value is not None
        self._predicate_skipped = {}
        try:
            lowered = self._ast_to_z3(value, context_id)
        except Exception:
            lowered = None
        return lowered is not None

    def _code_branch_test(
        self, statement: ast.If, context_id: str, reads: _CodeReads, outside: str | None
    ) -> tuple[BoolRef, str | None]:
        """An ``if`` test as the codeBlock reads it, and why it is no verified
        form (``outside``, the construct of it outside the code grammar, else
        ``_unverified_test``; ``None`` when it is one): lowered with the
        items' None choices (``_skip_aware_equality``), so ``if q.outcome !=
        1:`` is taken for everyone who skipped ``q``. A read in it that only
        may raise on a ``None`` (``_CodeReads``: ``raise``) leaves the test
        exact where the model holds every statement
        of the block (``_CodeReads.raises_exactly``): where it raises the
        block stops and
        neither branch runs, which the caller's paths say
        (``_statement_raise``, D188). A free Bool where the test is no
        verified form, where a read in it carries a ``None`` the lowering
        does not hold (``other`` / ``flow``), or where a read that may raise
        sits beside one the model may read as a number while it is ``None``
        (a cell, an answer this block writes, a variable another block may
        have left ``None``): either branch may then be taken, wider than the
        runtime."""
        in_test = [
            (node, effect) for node, effect, _, _ in reads._reads.get(id(statement), []) if reads._within(node, statement.test)
        ]
        # A comparison or truth test on a variable holding exactly a copy of
        # the block's own answer (``exact_copy_items``, #2774) is that test on
        # the answer, which the lowering reads None-aware
        # (``_skip_aware_equality``): the copy is ``None`` exactly where the
        # answer is, and no code stores into that answer. Read as the
        # variable it would be a fresh Int on a blank, which ``not k and k !=
        # 0`` (both true of a ``None``) could never satisfy.
        copies = {
            id(node): reads.exact_copy_items[id(node)]
            for node, effect in in_test
            if effect == "flow" and id(node) in reads.exact_copy_items
        }
        effects = {effect for node, effect in in_test if id(node) not in copies}
        unheld = bool(effects & {"other", "flow"}) or (
            "raise" in effects and not reads.raises_exactly()
        )
        unverified = outside or self._unverified_test(statement.test, context_id, reads, held=not unheld)
        test = None
        if not unheld and unverified is None:
            self._predicate_skipped, self._predicate_held = reads.choices, reads.held_reads
            try:
                test = self._ast_to_z3_bool(_as_answer_reads(statement.test, copies), context_id)
            except Exception:
                # A test the lowering faults on is one it does not hold.
                test = None
            finally:
                self._predicate_skipped, self._predicate_held = {}, set()
            if test is None:
                unverified = _UNHELD_VALUE
        if test is None:
            self._code_raise_count += 1
            # ``@`` cannot occur in an item id, so no item or variable shares the name.
            test = Bool(f"branch@{context_id}#{self._code_raise_count}", self.ctx)
        return test, unverified

    def _unverified_test(self, test: ast.expr, context_id: str, reads: _CodeReads, *, held: bool) -> str | None:
        """Why a codeBlock ``if`` test inside the code grammar is no verified
        form, named for an author, or ``None``: it reads an answer or a
        variable version that is unverified, or does not lower. Which branch ran is then not known, and
        neither is what the test let through, so everything written under it
        is unverified (``_lower_code_statements``). A test the caller lowers
        itself (``held``) is judged on that lowering; one it leaves a free
        Bool for a raise is lowered here on trial, leaving no version behind."""
        answer = self._unverified_answer_in(test)
        if answer is not None:
            return answer
        name = self._unverified_name_in(test, reads._parents)
        if name is not None:
            return name[1]
        if held:
            return None
        versions, symbols = dict(self.version_map), set(self.z3_vars)
        try:
            lowered = self._ast_to_z3_bool(test, context_id)
        except Exception:
            lowered = None
        finally:
            # A trial lowering seeds no version (an unbound name's version 0).
            for stale in set(self.version_map) - set(versions):
                del self.version_map[stale]
            for stale in set(self.z3_vars) - symbols:
                del self.z3_vars[stale]
        return None if lowered is not None else _UNHELD_VALUE

    @staticmethod
    def _on_path(path: BoolRef | None, value: ExprRef | None, old: ExprRef) -> ExprRef | None:
        """``value`` where ``path`` holds, ``old`` elsewhere (``_lower_code_statements``);
        ``None`` (unconstrained) when the two cannot be one variable's value."""
        if path is None or value is None:
            return value
        if value.sort() != old.sort():
            return None
        return If(path, value, old)

    def _path_old_value(self, var_name: str, context_id: str) -> ExprRef:
        """What ``var_name`` holds off an assignment's path: its current version,
        or a fresh Int when it has none (unbound there; no version 0 is seeded,
        so the SSA numbering does not move)."""
        if var_name in self.version_map:
            return self._get_current_z3_var(var_name)
        self._code_raise_count += 1
        return Int(f"unbound@{context_id}#{self._code_raise_count}", self.ctx)

    def _lower_code_assign(
        self,
        node: ast.Assign | ast.AnnAssign,
        path: BoolRef | None,
        context_id: str,
        parent_map: dict,
        reads: _CodeReads,
        guards: tuple[str, ...] = (),
        outside: str | None = None,
    ) -> None:
        """One ``=`` statement of a codeBlock under ``path`` (an annotated one,
        ``x: int = v``, binds like ``x = v``; its annotation is never
        evaluated): a variable target gets a new SSA version, an
        ``item.outcome`` target a write constraint, and each name an unpacking
        target binds is widened. ``outside`` names why the statement
        gets no formula (the construct of it outside the code grammar,
        ``_code_outside``, or what it reads, ``_unheld_read``): no value of
        it is lowered (``_lower_code_value``), and each variable and answer
        it writes is unverified by that name.

        Python evaluates the value once and assigns it to each target left to
        right, so in a chained assignment (``a.outcome = b.outcome = v``) every
        target after the first takes what the first now holds
        (``_read_back``), not ``v`` lowered again over the first's new version."""
        enclosing_deps = self._get_enclosing_if_deps(node, parent_map)
        if outside is not None:
            guards = (outside, *(guard for guard in guards if guard != outside))
        reads.mark_ran(node, path)
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        value_node = node.value
        for position, target in enumerate(targets):
            if position == 1 and (read_back := self._read_back(targets[0])) is not None:
                value_node = read_back
                # The value's own reads stay its dependencies.
                enclosing_deps = enclosing_deps | self._extract_dependencies_from_ast(node.value)
            if isinstance(target, ast.Name):
                var_name = target.id
                if var_name not in self.item_vars:
                    # A later target of a chain reads the first one, and is
                    # unverified with it.
                    rhs_deps = self._extract_dependencies_from_ast(node.value) | self._extract_dependencies_from_ast(
                        value_node
                    )
                    rhs_deps.update(enclosing_deps)
                    self._assignment_runs.setdefault((context_id, var_name), []).append(
                        (self._held_path(path), None if self._block_unheld else self._runs_when(path, reads.stop(node)))
                    )
                    old = reads.old_value(var_name)
                    value = self._lower_code_value(value_node, context_id, reads)
                    z3_value = reads.guarded(node, value, old)
                    if path is not None:
                        z3_value = self._on_path(path, z3_value, self._path_old_value(var_name, context_id))
                    self._register_variable_assignment(
                        var_name,
                        z3_value,
                        rhs_deps,
                        context_id,
                        binds=self._binds_for_certain(node, path, context_id, reads),
                        unverified=outside
                        or (_UNHELD_VALUE if value is None else None)
                        or self._unverified_read(value_node, context_id, reads, node),
                        guards=guards,
                        none_from=self._none_flows(node, value_node, reads),
                        # Off its path, or where the block stopped first
                        # (``_CodeReads.guarded``), the old value stands.
                        keeps_old=path is not None or reads.stop(node) is not None,
                    )
            elif isinstance(target, ast.Attribute) and target.attr == "outcome":
                # Handle item.outcome = expr (e.g., q_total.outcome = q1.outcome + q2.outcome)
                if isinstance(target.value, ast.Name):
                    self._judge_answer_store(target.value.id, [], value_node, context_id, reads, guards)
                    self._register_outcome_assignment(
                        target.value.id, value_node, enclosing_deps, context_id, reads, node, path
                    )
                self._note_container_store(target)
            elif isinstance(target, ast.Subscript):
                # One cell or row of a matrix answer (``m.outcome[0][1] = v``):
                # the writer depends on what the value and the indices read, as
                # for a whole-answer store (#2301).
                item_id, indices = self._outcome_subscript(target)
                if item_id is not None:
                    self._judge_answer_store(item_id, indices, value_node, context_id, reads, guards)
                    self._add_code_write_dependencies(
                        context_id, self._cell_store_dependencies(value_node, indices, enclosing_deps)
                    )
                    self._register_cell_assignment(item_id, indices, value_node, context_id, reads, node, path)
                self._note_container_store(target)
            elif isinstance(target, ast.Attribute):
                self._note_container_store(target)
            elif isinstance(target, (ast.Tuple, ast.List)):
                # Unpacking is not lowered: each name it binds is widened.
                deps = self._extract_dependencies_from_ast(node.value) | enclosing_deps
                for name in ast.walk(target):
                    if isinstance(name, ast.Name) and name.id not in self.item_vars:
                        self._assignment_runs.setdefault((context_id, name.id), []).append((None, None))
                        self._register_variable_assignment(
                            name.id, None, set(deps), context_id, unverified=outside or TUPLE_UNPACKING
                        )

    def _unverified_read(
        self, value_node: ast.AST, context_id: str, reads: _CodeReads, statement: ast.stmt
    ) -> str | None:
        """Why a value that lowered is still no verified whole number, or
        ``None``: it reads an answer code leaves unverified
        (``_unverified_answers``) or a name no code assigns (a sandbox
        builtin: ``len * 0``), or it may be a ``None`` the runtime does not
        mark unknown (``_CodeReads.stores_none``). codeInit runs before any
        answer, so a value reading one there is ``None``. What it reads of a
        variable's unverified version the new version inherits by its
        dependencies (``_register_variable_assignment``)."""
        answer = self._unverified_answer_in(value_node)
        if answer is not None:
            return answer
        name = self._unverified_name_in(value_node, reads._parents, unassigned_only=True)
        if name is not None:
            return name[1]
        if context_id == "__init__":
            return NONE_VALUE if outcome_reads(value_node) else None
        return NONE_VALUE if reads.stores_none(statement) else None

    @staticmethod
    def _none_flows(statement: ast.stmt, value_node: ast.AST, reads: _CodeReads) -> frozenset[str]:
        """The variables whose ``None`` leaves a stored value unverified:
        those it reads as the value itself or a part of it (a copy, a ternary
        branch, an ``or`` operand, a call argument; ``_CodeReads._effect``),
        and those it compares for equality or tests for truth, where Python
        reads the ``None`` (falsy, equal to no number) and the model an Int,
        unless the block put the ``None`` there itself and the value is a
        fresh Int under it (``_CodeReads``: ``flow``). An arithmetic or
        ordering read raises on ``None``: the statement stores nothing
        there, and a number elsewhere."""
        held = {id(node) for node, effect, _, _ in reads._reads.get(id(statement), []) if effect == "flow"}
        names = {
            part.id
            for part in ast.walk(value_node)
            if isinstance(part, ast.Name)
            and isinstance(part.ctx, ast.Load)
            and id(part) not in held
            and reads._effect(part) != "raise"
        }
        if isinstance(value_node, ast.Name):
            # A chained assignment's read of its first target (``_read_back``).
            names.add(value_node.id)
        return frozenset(names)

    def _unverified_answer_in(self, node: ast.AST, *, own: str | None = None) -> str | None:
        """The construct of the first answer ``node`` reads that code leaves
        unverified (``_unverified_answers``), or ``None``; never ``own``'s."""
        if not self._unverified_answers:
            return None
        for part in ast.walk(node):
            owner = outcome_ref_name(part)
            if owner is not None and owner != own and owner in self._unverified_answers:
                return self._unverified_answers[owner]
        return None

    def _unverified_name_in(
        self, node: ast.AST, parents: dict[ast.AST, ast.AST], *, unassigned_only: bool = False
    ) -> tuple[str, str] | None:
        """``(name, construct)`` of the first variable ``node`` reads at a
        version that is no verified whole number (``_read_constructs``), or
        ``None``; with ``unassigned_only``, only a name no code assigns. An
        item id, the base of an attribute, a called name and a name the
        expression binds itself (a comprehension's) are no variable reads."""
        for part in ast.walk(node):
            if not (isinstance(part, ast.Name) and isinstance(part.ctx, ast.Load)) or part.id in self.item_details:
                continue
            parent = parents.get(part)
            if (isinstance(parent, ast.Attribute) and parent.value is part) or (
                isinstance(parent, ast.Call) and parent.func is part
            ):
                continue
            if _bound_in_scope(part, parents):
                continue
            if unassigned_only:
                if part.id not in self._assigned_names():
                    return part.id, _UNASSIGNED_NAME
                continue
            constructs = self._read_constructs(part.id)
            if constructs:
                return part.id, constructs[0]
        return None

    def _note_container_store(self, target: ast.expr) -> None:
        """A store into what a variable holds (``arr[0] = v``, an attribute
        of an alias): the variable's current version is a container or an
        object, no whole number."""
        base: ast.AST = target
        while isinstance(base, (ast.Subscript, ast.Attribute)):
            base = base.value
        if not isinstance(base, ast.Name) or base.id in self.item_details:
            return
        version = self.version_map.get(base.id)
        if version is None:
            return
        key = _ssa_key(base.id, version)
        held = self._unverified_versions.get(key, ())
        if _CONTAINER_VALUE not in held:
            self._unverified_versions[key] = (*held, _CONTAINER_VALUE)

    def _judge_answer_store(
        self,
        item_id: str,
        indices: list[ast.expr],
        value_node: ast.AST,
        context_id: str,
        reads: _CodeReads,
        guards: tuple[str, ...],
    ) -> None:
        """Record ``item_id``'s answer as unverified (``_unverified_answers``)
        unless this store, of a statement inside the code grammar, is one the
        model holds: by an item's codeBlock, of a value in a verified
        whole-number form, under verified ``if`` tests only. An answer
        left unverified by any store is unverified everywhere: the walk may
        read it at any point after."""
        if item_id in self._unverified_answers or not self._has_outcome_model(item_id):
            return
        construct = guards[0] if guards else None
        if construct is None and context_id == "__init__":
            construct = _INIT_STORE
        if construct is None:
            if self._lower_code_value(value_node, context_id, reads) is None:
                construct = _UNHELD_VALUE
            else:
                construct = self._unverified_answer_in(value_node)
            if construct is None and (name := self._unverified_name_in(value_node, reads._parents)) is not None:
                construct = name[1]
        if construct is not None:
            self._unverified_answers[item_id] = construct

    def _read_back(self, target: ast.expr) -> ast.expr | None:
        """A read of what assignment target ``target`` holds (a name, an
        ``X.outcome``, a subscript of one), for the later targets of a chained
        assignment (``_lower_code_assign``); ``None`` for an unpacking target,
        which changes only the names it widens, so the later targets lower the
        value itself (over those widened versions). One per target for
        the builder's lifetime, so every lowering of a target reads one node."""
        if not isinstance(target, (ast.Name, ast.Attribute, ast.Subscript)):
            return None
        held = self._read_backs.get(id(target))
        if held is None or held[0] is not target:
            read = copy.deepcopy(target)
            for part in ast.walk(read):
                if hasattr(part, "ctx"):
                    part.ctx = ast.Load()
            held = self._read_backs[id(target)] = (target, read)
        return held[1]

    def _lower_code_aug_assign(
        self,
        node: ast.AugAssign,
        path: BoolRef | None,
        context_id: str,
        parent_map: dict,
        reads: _CodeReads,
        guards: tuple[str, ...] = (),
        outside: str | None = None,
    ) -> None:
        """One augmented assignment (``score += q1.outcome``) under ``path``;
        ``outside`` as for ``_lower_code_assign``."""
        enclosing_deps = self._get_enclosing_if_deps(node, parent_map)
        if outside is not None:
            guards = (outside, *(guard for guard in guards if guard != outside))
        target = node.target
        if isinstance(target, ast.Name):
            var_name = target.id
            if var_name not in self.item_vars:
                # It reads the variable first, so it never binds an unset one.
                never = BoolVal(False, self.ctx)
                self._assignment_runs.setdefault((context_id, var_name), []).append((never, never))
                # Dependencies: RHS + current variable value + enclosing conditions
                rhs_deps = self._extract_dependencies_from_ast(node.value)
                rhs_deps.update(enclosing_deps)
                if var_name in self.version_map:
                    rhs_deps.add(f"var:{var_name}")
                # Build Z3 value: old_value OP rhs
                rhs_z3 = self._lower_code_value(node.value, context_id, reads)
                old_z3 = self._get_current_z3_var(var_name)
                applied = self._apply_aug_op(node.op, old_z3, rhs_z3, node.value)
                z3_value = reads.guarded(node, applied, old_z3)
                z3_value = self._on_path(path, z3_value, old_z3)
                unverified = (
                    outside
                    or (_UNHELD_VALUE if applied is None else None)
                    or self._unverified_read(node.value, context_id, reads, node)
                )
                # ``v += 1`` on a ``None`` raises and leaves it there.
                self._register_variable_assignment(
                    var_name,
                    z3_value,
                    rhs_deps,
                    context_id,
                    unverified=unverified,
                    guards=guards,
                    none_from=self._none_flows(node, node.value, reads) | {var_name},
                )
        elif isinstance(target, ast.Subscript):
            # ``m.outcome[0][1] += v`` reads and writes one cell.
            item_id, indices = self._outcome_subscript(target)
            self._note_container_store(target)
            if item_id is not None:
                self._judge_answer_store(item_id, indices, node.value, context_id, reads, guards)
                deps = self._cell_store_dependencies(node.value, indices, enclosing_deps)
                deps.add(item_id)
                self._add_code_write_dependencies(context_id, deps)
                self._register_cell_assignment(
                    item_id, indices, node.value, context_id, reads, node, path, aug_op=node.op
                )
        elif isinstance(target, ast.Attribute) and target.attr == "outcome":
            # Handle item.outcome += expr
            self._note_container_store(target)
            if isinstance(target.value, ast.Name):
                item_id = target.value.id
                self._judge_answer_store(item_id, [], node.value, context_id, reads, guards)
                if self._has_outcome_model(item_id):
                    rhs_deps = self._extract_dependencies_from_ast(node.value)
                    rhs_deps.update(enclosing_deps)
                    rhs_deps.add(item_id)
                    self._add_code_write_dependencies(context_id, rhs_deps)
                self._register_outcome_aug_assignment(item_id, node, context_id, reads, path)

    def _register_outcome_aug_assignment(
        self, item_id: str, node: ast.AugAssign, context_id: str, reads: _CodeReads, path: BoolRef | None
    ) -> None:
        """``q.outcome += v`` as a version of the answer, as ``=`` makes one
        (#2257, ``_version_answer``): a scalar's is its current version with
        the operator applied, free where it does not lower (text, #2048); a
        Range answer's (list arithmetic on the pair) is free; a
        matrix's is its cells' (``_register_cell_assignment``)."""
        if item_id in self.matrices:
            self._register_cell_assignment(item_id, [], node.value, context_id, reads, node, path, aug_op=node.op)
            return
        if item_id not in self.item_vars and item_id not in self.item_pairs:
            return
        if item_id in self.item_pairs:
            self._record_range_write(item_id, context_id)
        if not self._versions_answer(item_id, context_id):
            return
        value = None
        if item_id in self.item_vars:
            before = self._answer_value(item_id)
            rhs = self._lower_code_value(node.value, context_id, reads)
            value = reads.guarded(node, self._apply_aug_op(node.op, before, rhs, node.value), before, variable=False)
        # ``+=`` on an answer not asked yet raises on its ``None``: it may store nothing.
        self._version_answer(item_id, value, context_id, path, store=(node, reads, None))

    def _cell_store_dependencies(
        self, value_node: ast.AST | None, indices: list[ast.expr], enclosing_deps: set[str]
    ) -> set[str]:
        """What a store into a cell or row of an answer reads: its value, its
        indices (``m.outcome[q1.outcome][0] = 1`` reads ``q1``) and the
        enclosing tests, the edges a whole-answer store of the same value adds
        (#2301)."""
        deps = self._extract_dependencies_from_ast(value_node) if value_node is not None else set()
        for index in indices:
            deps |= self._extract_dependencies_from_ast(index)
        return deps | enclosing_deps

    def _add_code_write_dependencies(self, context_id: str, deps: set[str]) -> None:
        """The item whose codeBlock writes an outcome depends on the items the
        written value reads."""
        if context_id in self.dependency_graph:
            self.dependency_graph[context_id].update(
                d for d in deps if not d.startswith("var:") and d != context_id
            )

    def _widen_code_statement(self, statement: ast.stmt, context_id: str, parent_map: dict, construct: str) -> None:
        """Every variable ``statement``, one outside the code grammar by
        ``construct``, may bind (an assignment, augmented assignment or loop
        target anywhere in it, a ``match`` capture, an ``except ... as`` name)
        gets one fresh unconstrained version named by the construct, in place
        of what it computes (#1843); an outcome it writes keeps only its
        dependency edges."""
        # Local import: ``askalot_qml.core`` imports the engine, which imports this module.
        from askalot_qml.core.asking_order import bound_names, loop_local_reads

        widened: dict[str, set[str]] = {}
        # A loop's own target read in its body is the loop's binding, no read
        # of another unit's (the census's rule, ``loop_local_reads``).
        self._loop_local = loop_local_reads(statement)
        try:
            self._widen_code_targets(statement, context_id, parent_map, widened)
        finally:
            self._loop_local = frozenset()
        for name in bound_names(statement):
            widened.setdefault(name, set())
        for var_name, deps in widened.items():
            if var_name not in self.item_vars:
                self._assignment_runs.setdefault((context_id, var_name), []).append((None, None))
                self._register_variable_assignment(var_name, None, deps, context_id, unverified=construct)

    def _widen_code_targets(
        self, statement: ast.stmt, context_id: str, parent_map: dict, widened: dict[str, set[str]]
    ) -> None:
        """What each target ``statement`` assigns or loops over reads, into
        ``widened`` (``_widen_code_statement``); a store into an answer adds
        the storing item's edges."""
        for node in ast.walk(statement):
            if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                value_deps = (
                    self._extract_dependencies_from_ast(node.value) if node.value is not None else set()
                ) | self._get_enclosing_if_deps(node, parent_map)
                for target in targets:
                    if isinstance(target, ast.Attribute) and target.attr == "outcome" and isinstance(target.value, ast.Name):
                        self._add_code_write_dependencies(context_id, value_deps)
                    elif isinstance(target, ast.Subscript) and (cell := self._outcome_subscript(target))[0] is not None:
                        # ``value_deps`` holds the value's reads already; ``+=``
                        # also reads the cell it writes.
                        deps = self._cell_store_dependencies(None, cell[1], value_deps)
                        if isinstance(node, ast.AugAssign):
                            deps.add(cell[0])
                        self._add_code_write_dependencies(context_id, deps)
                    for name in ast.walk(target):
                        if isinstance(name, ast.Name):
                            widened.setdefault(name.id, set()).update(value_deps)
            elif isinstance(node, (ast.For, ast.AsyncFor)):
                widened_deps = self._extract_dependencies_from_ast(node.iter)
                for name in ast.walk(node.target):
                    if isinstance(name, ast.Name):
                        widened.setdefault(name.id, set()).update(widened_deps)

    def _widen_walrus_targets(self, statement: ast.stmt, context_id: str, parent_map: dict) -> None:
        """A walrus (``(y := v)``) in a statement's own expressions binds ``y``
        before the statement completes; it is not lowered, so ``y`` gets a
        fresh unconstrained version. Expressions of nested statements are
        theirs (``_lower_code_statements`` reaches them)."""
        own = [
            child
            for field, value in ast.iter_fields(statement)
            if field not in ("body", "orelse", "finalbody", "handlers", "cases")
            for child in (value if isinstance(value, list) else [value])
            if isinstance(child, ast.AST)
        ]
        names = {
            node.target.id
            for expression in own
            for node in ast.walk(expression)
            if isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name)
        }
        for name in sorted(names - set(self.item_vars)):
            self._assignment_runs.setdefault((context_id, name), []).append((None, None))
            self._register_variable_assignment(name, None, set(), context_id, unverified=WALRUS)

    def _lower_code_value(self, node: ast.AST, context_id: str, reads: _CodeReads) -> ExprRef | None:
        """Lower one codeBlock value with the None choices of the items it
        reads (#1776): ``==`` / ``!=`` / ``in`` / truth tests see ``None``
        under them (``_skip_aware_equality``, ``_skipped_operand``). Text has
        no Int, so a value holding a string literal does not lower, and nor
        does one reading an item itself rather than its answer
        (``_reads_a_bare_item``)."""
        if self._formula_free or self._reads_a_bare_item(node):
            return None
        self._predicate_skipped, self._predicate_held = reads.choices, reads.held_reads
        try:
            return self._ast_to_z3(node, context_id)
        finally:
            self._predicate_skipped, self._predicate_held = {}, set()

    def _reads_a_bare_item(self, node: ast.AST) -> bool:
        """Whether ``node`` reads an item id other than as the base of an
        attribute (``x = q`` rather than ``x = q.outcome``): the runtime value
        is the item's proxy object, no number, and Python raises on ordering
        or arithmetic with it, so a codeBlock value reading one does not lower."""
        bases = {id(sub.value) for sub in ast.walk(node) if isinstance(sub, ast.Attribute)}
        return any(
            isinstance(sub, ast.Name)
            and isinstance(sub.ctx, ast.Load)
            and sub.id in self.item_details
            and id(sub) not in bases
            for sub in ast.walk(node)
        )

    def _runs_when(self, path: BoolRef | None, stop: BoolRef | None) -> BoolRef:
        """An assignment runs on its branch, unless the block stopped first."""
        return self._conjoin([part for part in (path, None if stop is None else Not(stop)) if part is not None])

    def _held_path(self, path: BoolRef | None) -> BoolRef | None:
        """The branches a statement sits on, or ``None`` when a test of theirs is
        a free choice (``branch@``), which says nothing of when they are taken."""
        if path is None:
            return BoolVal(True, self.ctx)
        return None if any(name.startswith("branch@") for name in _constant_names(path)) else path

    def _any_known(self, held: list[BoolRef | None]) -> tuple[BoolRef, bool]:
        known = [formula for formula in held if formula is not None]
        return self._disjoin(known) if known else BoolVal(False, self.ctx), bool(held) and len(known) == len(held)

    def binds_when(self, item_id: str, name: str, *, stops: bool = True) -> tuple[BoolRef, bool]:
        """``(when item_id's codeBlock certainly binds variable name, whether
        that is every time it does)``, once the block runs, over the world's skip
        and blank choices. The second is False when a statement the model does
        not hold whole may stop the block before an assignment, or binds the
        name itself. Without ``stops``, only the branches count: a statement
        that raises on a missing answer is taken as having run."""
        return self._any_known([run if stops else path for path, run in self._assignment_runs.get((item_id, name), [])])

    def reads_when(self, item_id: str, name: str) -> tuple[BoolRef, bool]:
        """``(when item_id's codeBlock certainly reads variable name without having
        set it itself, whether that is every time it does)``, by the branches
        holding the reads, those holding its own assignments before them, and the
        statements before them that may stop the block. The second is False when
        a read sits where Python may not evaluate it, or the model does not hold
        an own assignment before it."""
        return self._any_known(self._code_read_paths.get((item_id, name), []))

    def _note_reads(self, statement: ast.stmt, path: BoolRef | None, context_id: str, reads: _CodeReads) -> None:
        """Record on which branches ``statement`` reads each variable the block
        has not set yet, no statement before it having stopped the block. The
        branches of an ``if`` are statements of their own."""
        names = sorted(self._unbound_names.get(statement, set()) - set(self.item_details))
        if not names or context_id == "__init__":
            return
        sure = surely_read_names(statement.test if isinstance(statement, ast.If) else statement)
        held = self._held_path(path)
        if held is not None:
            held = self._runs_when(held, reads.stop_before(statement))
        for name in names:
            # The block's own assignments up to here, each on a branch: one on
            # every way to this read leaves the name out of ``_unbound_names``.
            own = [taken for taken, _ in self._assignment_runs.get((context_id, name), [])]
            unset = None
            if held is not None and name in sure and None not in own:
                unset = And(held, *(Not(taken) for taken in own)) if own else held
            self._code_read_paths.setdefault((context_id, name), []).append(unset)

    def _binds_for_certain(
        self, statement: ast.stmt, path: BoolRef | None, context_id: str, reads: _CodeReads
    ) -> bool:
        """Whether an assignment certainly runs once its block is reached
        (#2258, ``_may_be_unbound``): a top-level statement of codeInit, or of
        an ungated plain item's codeBlock, that no modelled raise stops and
        that, in a codeBlock, no statement the model does not hold whole
        precedes or is (``_block_unheld``: it may raise where the model cannot
        tell). In codeInit every statement that may stop it is told to the
        raise model (``_CodeReads.note_unheld``), so a top-level statement
        none stops binds for certain."""
        if path is not None or reads.stop(statement) is not None:
            return False
        if context_id == "__init__":
            return True
        return not self._block_unheld and self._plain_writer(context_id) and is_true(self._writer_ran(context_id))

    def _register_variable_assignment(
        self,
        var_name: str,
        z3_value: ExprRef | None,
        deps: set[str],
        context_id: str,
        *,
        binds: bool = False,
        unverified: str | None = None,
        guards: tuple[str, ...] = (),
        none_from: Collection[str] | None = None,
        keeps_old: bool = False,
    ):
        """Register an SSA variable assignment with dependencies and Z3
        constraint; ``binds`` when it certainly runs once its block is reached
        (``_binds_for_certain``); ``unverified`` names why the value is no
        verified whole number (the construct the model did not lower, #2492,
        or what it read, ``_unverified_read``), and ``guards`` why an
        enclosing ``if`` test is none (``_unverified_test``).

        The new version carries that construct, and every construct of the
        versions its value reads (its ``var:`` dependencies, the target's own
        version before this write for ``v = v + 1``), so ``w = v + 1`` after
        ``v = bool(k)`` is reported as unverified too, and a later exact
        write (``v = 0``) is not. ``keeps_old``: the new version is the
        version before this write where the write is not reached (under an
        ``if``, or where an earlier read raises), so it carries that
        version's constructs too: ``if k > 9: v = 0`` after ``v = bool(k)``
        still leaves ``v`` unverified off the branch. ``none_from`` names
        the variables whose ``None`` the value may hand on (``_none_flows``;
        every one when not given): being possibly ``None`` is inherited from
        those alone, since any other read of a ``None`` raises or answers a
        truth value, and the new version is a number either way."""
        before_version = self.version_map.get(var_name)
        constructs: list[str] = [unverified] if unverified else []
        constructs.extend(guard for guard in guards if guard not in constructs)
        # A codeBlock that may not run at all (its item gated, drawn or
        # answered by code first) leaves the old value too.
        runs = context_id == "__init__" or (self._plain_writer(context_id) and is_true(self._writer_ran(context_id)))
        if (keeps_old or not runs) and before_version is not None:
            constructs.extend(
                c for c in self._version_constructs(var_name, before_version) if c not in constructs
            )
        for dep in sorted(deps):
            if not dep.startswith("var:"):
                continue
            name = dep[4:]
            version = before_version if name == var_name else self.version_map.get(name)
            if version is not None:
                inherited = self._version_constructs(name, version)
                if none_from is not None and name not in none_from:
                    inherited = tuple(c for c in inherited if c != NONE_VALUE)
                constructs.extend(c for c in inherited if c not in constructs)
        new_version = self._get_next_version(var_name)
        if binds:
            self._binding_versions.add((var_name, new_version))
        versioned_name = _ssa_key(var_name, new_version)
        if constructs:
            self._unverified_versions[versioned_name] = tuple(constructs)
        var_node = f"var:{var_name}"

        # Create Z3 variable for this version
        z3_var = Int(_ssa_symbol(var_name, new_version), self.ctx)
        self.z3_vars[versioned_name] = z3_var

        # Initialize variable node in dependency graph if needed
        if var_node not in self.dependency_graph:
            self.dependency_graph[var_node] = set()

        # Add dependencies from RHS to the variable node
        self.dependency_graph[var_node].update(deps)
        self._variable_writers.setdefault(var_name, []).append((context_id, frozenset(deps)))
        self._assignment_values.append((var_name, new_version, context_id, z3_value, frozenset(deps)))

        # Track definition source
        self.variable_definitions[(var_name, new_version)] = context_id

        # Variable depends on the item that defines it
        # (if defined in an item's codeBlock, not in __init__)
        if self._item_code(context_id):
            self.dependency_graph[var_node].add(context_id)

        # Update version tracking AFTER evaluating RHS
        self.version_map[var_name] = new_version
        if var_name not in self.version_history:
            self.version_history[var_name] = []
        self.version_history[var_name].append((new_version, context_id))

        # Build constraint for assignment - store in codeblock_constraints.
        if context_id != "__init__":
            # A Roster member's codeBlock runs once per iteration (any number of
            # times) and a capped-Group member's only when drawn; one SSA
            # version holds neither, so such a write stays free (wider, never a
            # false INFEASIBLE), as ``_accumulator_reachability`` leaves it.
            if self._plain_writer(context_id):
                before = self.z3_vars[_ssa_key(var_name, before_version)] if before_version is not None else None
                ran = self._code_visited(context_id)
                written = _gated_write(z3_var, z3_value, before, ran)
                self.codeblock_constraints.extend(written)
                self._variable_write_constraints.setdefault(var_name, []).append(
                    (new_version, z3_var, before, ran, written)
                )
        elif z3_value is not None:
            # codeInit assignment: unconditional ``var_i == value``. Recorded
            # separately (U2) so ``get_reachability_base`` can propagate the
            # constant IFF this variable turns out to be frozen (no codeBlock
            # ever reassigns it — decided at accessor time against
            # ``version_history``).
            init_constraint = z3_var == z3_value
            self.codeblock_constraints.append(init_constraint)
            self.codeinit_constant_constraints.setdefault(var_name, []).append(init_constraint)

    def _register_outcome_assignment(
        self,
        item_id: str,
        value_node: ast.AST,
        enclosing_deps: set[str],
        context_id: str,
        reads: _CodeReads,
        statement: ast.stmt,
        path: BoolRef | None = None,
    ):
        """Register item.outcome = expr: its dependency edges and the answer
        it writes.

        Under a branch ``path`` (#1843) the write holds only where the path does.

        The dependency edges count for any modelled target. A write
        ``_versions_answer`` versions is a new version of the answer
        (``_version_answer``, #2257): a scalar's holds the value, a Range
        Question's is free (``_register_range_outcome_assignment``), a non-Range
        matrix's holds each cell it reaches
        (``_register_cell_assignment``). Any other write leaves the answer
        unverified (``_unfollowed_answer_stores``). Any other write
        to a Range item (another RHS shape, a Range matrix or QuestionGroup
        target) is recorded as a ``codeBlock`` coverage gap naming the Range
        item — the runtime still writes the pair, so dropping it silently
        would leave later conditions on it proven against a wider model than
        the real one.
        """
        if not self._has_outcome_model(item_id):
            return

        rhs_deps = self._extract_dependencies_from_ast(value_node)
        rhs_deps.update(enclosing_deps)

        # The item that contains this codeBlock depends on the RHS items
        self._add_code_write_dependencies(context_id, rhs_deps)

        # Build Z3 constraint for the outcome assignment
        if self._is_question_group(item_id):
            return
        if self._is_range_item(item_id):
            self._register_range_outcome_assignment(item_id, value_node, context_id, reads, statement, path)
            return
        if item_id in self.matrices:
            self._register_cell_assignment(item_id, [], value_node, context_id, reads, statement, path)
            return
        if item_id not in self.item_vars:
            return
        target = self._answer_value(item_id)
        # A value that does not lower (text, a call) leaves the version free
        # (``_version_answer``).
        lowered = self._lower_code_value(value_node, context_id, reads)
        z3_value = reads.guarded(statement, lowered, target, variable=False)
        if self._versions_answer(item_id, context_id):
            self._version_answer(item_id, z3_value, context_id, path, store=(statement, reads, value_node))

    def _versions_answer(self, item_id: str, context_id: str) -> bool:
        """Whether a write of ``context_id``'s codeBlock into ``item_id``'s
        answer is a version of its own (#2257, D122): every write an item's
        codeBlock makes, the item's own included, into an item asked at most
        once (``_plain_writer``: a Roster iteration or capped-Group presence
        swaps the item's Int, which no version follows). A write before the
        walk asks the item answers it (#2259, ``_note_pre_store``), and its
        submission merges that version with the submitted answer
        (``_merge_pre_stores``).

        The runtime checks the item's own conditions on the answer as
        submitted, before the codeBlock runs, so a write equated with the
        submitted Int would make its own postcondition read the written value
        (a false INFEASIBLE), two writes would equate the one Int with two
        values (a vacuous model), and a written number outside the domain
        would contradict it (#2255). codeInit's writes are not held."""
        return self._item_code(context_id) and self._plain_writer(item_id)

    def _answer_value(self, key: _AnswerKey) -> ExprRef | tuple[ExprRef, ExprRef]:
        """The version of an answer (``_AnswerKey``) a read sees now: the last
        code-written one (``_answer_now``), else the submitted answer."""
        current = self._answer_now.get(key)
        return current if current is not None else self._submitted_answer(key)

    def _submitted_answer(self, key: _AnswerKey) -> ExprRef | tuple[ExprRef, ExprRef]:
        """The answer as submitted: a scalar's Int, a Range Question's pair, a
        matrix cell's Int."""
        if isinstance(key, tuple):
            return self.item_cells[key[0]][key[1]]
        return self.item_pairs[key] if key in self.item_pairs else self.item_vars[key]

    def _fresh_answer(self, key: _AnswerKey, kind: str) -> ExprRef | tuple[ExprRef, ExprRef]:
        """A new unconstrained version of an answer, shaped like it."""
        self._code_raise_count += 1
        # ``@`` cannot occur in an item id, so no item or variable shares the name.
        scope = key if isinstance(key, str) else "@".join([key[0], *map(str, key[1])])
        name = f"{kind}@answer@{scope}#{self._code_raise_count}"
        if key in self.item_pairs:
            return (Int(f"{name}@lo", self.ctx), Int(f"{name}@hi", self.ctx))
        return Int(name, self.ctx)

    def _version_answer(
        self,
        key: _AnswerKey,
        value: ExprRef | tuple[ExprRef | None, ExprRef | None] | None,
        context_id: str,
        path: BoolRef | None,
        *,
        store: tuple[ast.stmt, _CodeReads, ast.AST | None] | None = None,
    ) -> None:
        """Record one codeBlock write of ``value`` into the answer ``key``
        names (``_versions_answer``) as a new version, read after the write by later
        statements, later items' conditions and codeBlocks (``_answer_value``,
        ``_runtime_answers``), never by the item's own conditions. It holds
        ``value`` where the write ran (the block ran and, inside a branch, its
        path was taken, #1843) and the version it found elsewhere
        (``_gated_write``, as a variable's); a value that does not lower
        leaves that side free. A Roster or capped-Group writer, run once per
        iteration or only when drawn, leaves the version free, as it leaves a
        variable's (``_register_variable_assignment``). A Range answer's
        version is a pair, each end written on its own. A write before the
        walk asks the item (``store``: the statement, its reads and the
        stored value, ``None`` where it may store nothing) answers it, so the
        walk never asks it (#2259, ``_note_pre_store``)."""
        item_id = key if isinstance(key, str) else key[0]
        if store is not None and item_id != context_id and item_id not in self._submission_versions:
            self._note_pre_store(item_id, context_id, path, *store)
        before = self._answer_value(key)
        version = self._fresh_answer(key, "written")
        if self._plain_writer(context_id):
            ran = self._code_ran(context_id, path)
            written: list[BoolRef] = []
            if isinstance(version, tuple):
                values = value if isinstance(value, tuple) else (None, None)
                for end, end_value, end_before in zip(version, values, before, strict=True):
                    written.extend(_gated_write(end, end_value, end_before, ran))
            else:
                written.extend(_gated_write(version, value, before, ran))
            self._answer_constraints.extend(written)
        self._answer_versions.setdefault(key, []).append((version, context_id))
        self._answer_now[key] = version

    def _note_pre_store(
        self,
        item_id: str,
        context_id: str,
        path: BoolRef | None,
        statement: ast.stmt,
        reads: _CodeReads,
        value_node: ast.AST | None,
    ) -> None:
        """When a codeBlock store into ``item_id`` before the walk asks it
        happened (#2259): the runtime marks an item a block gives a value
        visited, and the forward walk never asks a visited item. It happened
        where the block ran, on its branch path, past every raise before and
        in the statement (``_CodeReads.stop``), and the value is no ``None``
        (a ``None`` changes nothing; a copy of an answer that may be left
        blank may be one, #2562). Exact for a plain writer and a value that
        cannot be ``None``, into an answer no code leaves unverified
        (``_unverified_answers``: what it holds before the store is not
        known, and a store of the same value answers nothing), when the block
        stores into the item once: the
        runtime judges the outcome the block leaves, so a later store (``=
        None``, the baseline back) can undo an earlier one
        (``_stores_once``). Anywhere else a free Bool the run bounds. One per
        statement (a row or matrix store versions each cell)."""
        stores = self._pre_stores.setdefault(item_id, {})
        if id(statement) in stores or is_none_literal(value_node):
            return
        happened: BoolRef = self._code_ran(context_id, path)
        stop = reads.stop(statement)
        if stop is not None:
            happened = And(happened, Not(stop))
        if (
            value_node is None
            or self._block_unheld
            or item_id in self._unverified_answers
            or not self._plain_writer(context_id)
            or self._init_stores_into(item_id)
            or not self._stores_once(context_id, item_id)
            or self._value_kind(value_node, *self._blank_non_number_variables(), blank=True) != _NUMBER
        ):
            self._code_raise_count += 1
            # ``@`` cannot occur in an item id, so no item or variable shares the name.
            fresh = Bool(f"stored@{item_id}#{self._code_raise_count}", self.ctx)
            if self._plain_writer(context_id):
                self._answer_constraints.append(Implies(fresh, happened))
            happened = fresh
        stores[id(statement)] = happened

    def _stores_once(self, context_id: str, item_id: str) -> bool:
        """Whether ``context_id``'s codeBlock has exactly one outcome store
        into ``item_id`` and none through an alias (``_stored_outcomes``)."""
        tree = self._parsed(self.item_details.get(context_id, {}).get("code_block") or "", "exec")
        stored = self._stored_outcomes(tree) if tree is not None else []
        return stored.count(item_id) == 1 and all(name in self.item_details for name in stored)

    def _init_stores_into(self, item_id: str) -> bool:
        """Whether codeInit may store into ``item_id`` (#2259): the runtime
        marks an item visited only when a codeBlock changes its outcome, and
        codeInit's value is the baseline, so a store of the same value
        answers nothing. A store through anything but an item id may reach
        every item."""
        tree = self._parsed(self.state.get_code_init() or "", "exec")
        if tree is None:
            return False
        stored = self._stored_outcomes(tree)
        return item_id in stored or any(name not in self.item_details for name in stored)

    def _code_answered(self, item_id: str) -> BoolRef | None:
        """Whether a codeBlock answered ``item_id`` before the walk asked it
        (``_note_pre_store``), so the walk never asks it; ``None`` when no
        store comes first. One Bool per item, ``coded@{id}``, which the bases
        tie to its stores (``_held_answer_constraints``): on a dependency
        cycle the build's order is not the walk's, so it is left free there."""
        if not self._pre_stores.get(item_id):
            return None
        # ``@`` cannot occur in an item id, so no item or variable shares the name.
        return Bool(f"coded@{item_id}", self.ctx)

    def _merge_pre_stores(self, item_id: str) -> None:
        """At ``item_id``'s submission: its answer is what code stored before
        the walk reached it where a store happened (#2259, the item is then
        never asked), else the answer the respondent submits."""
        answered = self._code_answered(item_id)
        if answered is None:
            return
        for key in [k for k in self._answer_versions if (k if isinstance(k, str) else k[0]) == item_id]:
            current, submitted = self._answer_value(key), self._submitted_answer(key)
            version = self._fresh_answer(key, "asked")
            pairs = zip(version, current, submitted, strict=True) if isinstance(version, tuple) else [
                (version, current, submitted)
            ]
            self._answer_constraints.extend(merged == If(answered, held, given) for merged, held, given in pairs)
            self._answer_versions[key].append((version, item_id))
            self._answer_now[key] = version

    def _register_cell_assignment(
        self,
        item_id: str,
        indices: list[ast.expr],
        value_node: ast.AST | None,
        context_id: str,
        reads: _CodeReads,
        statement: ast.stmt,
        path: BoolRef | None,
        aug_op: ast.operator | None = None,
    ) -> None:
        """A codeBlock store into a non-Range matrix answer (``m.outcome[r][c]
        = v``, a row ``m.outcome[r] = [..]``, the whole ``m.outcome = [[..]]``;
        ``indices`` the store's subscripts) as versions of the cells it
        reaches (#2257, ``_version_answer``): each cell named by literal
        indices takes its element's value where the store's shape gives one,
        any other cell it may reach a free version. An augmented store
        (``aug_op``) into one cell reads that cell's current version; into a
        row or the whole answer it is list arithmetic (``row += [1]``
        extends the row), so every cell it may reach is free. ``= None``
        empties the cell, which no cell choice of a written matrix holds
        (``_written_matrix_read``), so that version is free too. A Range
        matrix store is a ``codeBlock`` coverage gap
        (``_record_range_write``). Only a store ``_versions_answer`` versions:
        any other (codeInit, a codeBlock run before the matrix is asked)
        leaves the cells unconstrained by it."""
        if item_id not in self.matrices:
            return
        if self._is_range_item(item_id):
            self._record_range_write(item_id, context_id)
            return
        if not self._versions_answer(item_id, context_id):
            return
        cells = self.item_cells[item_id]
        index = [self._resolve_int_const(node, {}) for node in indices]
        if (
            any(i is None or i < 0 for i in index)
            or len(index) > 2
            or (aug_op is not None and len(index) != 2)
        ):
            # A computed or negative index (``m.outcome[-1][0]`` is the last
            # row) may reach any cell, and so may list arithmetic on a row.
            stores = dict.fromkeys(cells)
        elif len(index) == 2:
            stores = {(index[0], index[1]): value_node}
        else:
            rows = sorted({cell[0] for cell in cells})
            row_values = self._literal_rows(value_node, index, rows)
            stores = {
                cell: row_values.get(cell)
                for cell in cells
                if not index or cell[0] == index[0]
            }
        for cell, node in stores.items():
            if cell not in cells:
                continue
            before = self._answer_value((item_id, cell))
            # A ``None`` store empties the cell: a free version (see above).
            value = None if node is None or is_none_literal(node) else self._lower_code_value(node, context_id, reads)
            if aug_op is not None and isinstance(statement, ast.AugAssign):
                value = None if value is None else self._apply_aug_op(aug_op, before, value, node)
            value = reads.guarded(statement, value, before, variable=False)
            self._version_answer(
                (item_id, cell), value, context_id, path, store=(statement, reads, None if aug_op else node)
            )

    @staticmethod
    def _literal_rows(
        value_node: ast.AST | None, index: list[int | None], rows: list[int]
    ) -> dict[tuple[int, int], ast.AST]:
        """The element of a list-literal store each cell gets: a row store's
        ``[v0, v1]`` (``index`` its row), or the whole answer's ``[[..], ..]``
        (``index`` empty); a cell the literal does not name gets none."""
        def elements(node: ast.AST | None) -> list[ast.AST] | None:
            return list(node.elts) if isinstance(node, (ast.List, ast.Tuple)) else None

        if index:
            return {(index[0], c): element for c, element in enumerate(elements(value_node) or [])}
        found: dict[tuple[int, int], ast.AST] = {}
        for r, row in enumerate(elements(value_node) or []):
            if r in rows:
                for c, element in enumerate(elements(row) or []):
                    found[(r, c)] = element
        return found

    def _code_ran(self, context_id: str, path: BoolRef | None) -> BoolRef:
        """When a write of ``context_id``'s codeBlock happens: the item was
        visited and, inside a branch, its path was taken (#1843)."""
        sentinel = self._code_visited(context_id)
        return sentinel if path is None else And(sentinel, path)

    def _item_code(self, context_id: str) -> bool:
        """Whether ``context_id`` is an item's codeBlock (not codeInit): every
        item's, a Textarea's included (#2003), since the runtime runs them all."""
        return context_id in self.item_details

    def _code_visited(self, context_id: str) -> BoolRef:
        """When ``context_id``'s codeBlock runs, the antecedent of its writes.

        An item asked at most once per walk (``_plain_writer``) runs its
        codeBlock on every walk when it has no effective precondition, and
        otherwise only when its gate let it through: ``_writer_ran``, a free
        ``ran@{id}`` Bool (#1994). The visited sentinel cannot stand for that:
        the answer domain makes ``item >= 0`` hold for every choice, so it
        would model a gated writer's codeBlock as always running, and a check
        holding exactly when the writer was skipped as INFEASIBLE.
        Only the outcome writes of a Roster or capped-Group member ask here
        (its variable writes stay free, ``_register_variable_assignment``):
        one with an outcome model keeps its visited sentinel, one without (a
        Textarea, #2003) gets a free ``ran@{id}``."""
        if self._plain_writer(context_id):
            return self._writer_ran(context_id)
        if self._has_outcome_model(context_id):
            return self._visited_sentinel(context_id)
        # ``@`` cannot occur in an item id, so no item or variable shares the name.
        return Bool(f"ran@{context_id}", self.ctx)

    def _record_group_write(self, item_id: str, context_id: str) -> None:
        """A codeBlock write to a QuestionGroup outcome (the list, one answer,
        or anything else) is a ``codeBlock`` coverage gap naming the group
        (#184, KD3): nothing writes one today, and conditions read later are
        proven without it."""
        for gap in self.coverage_gaps.get(context_id, []):
            if gap.get("kind") == "codeBlock":
                if item_id not in gap.setdefault("group_items", []):
                    gap["group_items"].append(item_id)
                return
        self._record_coverage_gap(context_id, "codeBlock", 0, [], group_items=[item_id])

    def _register_range_outcome_assignment(
        self,
        item_id: str,
        value_node: ast.AST,
        context_id: str,
        reads: _CodeReads,
        statement: ast.stmt,
        path: BoolRef | None = None,
    ) -> None:
        """A store into a Range answer, which is outside the code grammar
        (the runtime refuses a pair that is no list or is out of order): where
        the answer is versioned the store makes a free version of the pair,
        and it is recorded as a coverage gap naming the Range item."""
        if item_id in self.item_pairs and self._versions_answer(item_id, context_id):
            self._version_answer(item_id, None, context_id, path, store=(statement, reads, value_node))
        self._record_range_write(item_id, context_id)

    def _record_range_write(self, item_id: str, context_id: str) -> None:
        """A codeBlock write to a Range item the model cannot hold (another
        RHS shape, a Range matrix target) is a ``codeBlock`` coverage gap
        naming the item: the runtime still writes it, so conditions read
        later are proven without it."""
        for gap in self.coverage_gaps.get(context_id, []):
            if gap.get("kind") == "codeBlock":
                # The gap may be a QuestionGroup write's, with no Range key yet.
                if item_id not in gap.setdefault("range_items", []):
                    gap["range_items"].append(item_id)
                return
        self._record_coverage_gap(context_id, "codeBlock", 0, [], [item_id])

    @staticmethod
    def _apply_aug_op(
        op: ast.operator, left: ExprRef | None, right: ExprRef | None, right_node: ast.AST
    ) -> ExprRef | None:
        """Apply augmented assignment operator to Z3 expressions, under the
        same rule as ``_ast_to_z3``: ``//=`` and ``%=`` only by a positive
        literal, ``/=`` never (#1767) and ``&=`` only by a literal (#2037); text
        has no Int, so an operand holding it never lowers (#2048)."""
        if left is None or right is None:
            return None
        if isinstance(op, ast.Add):
            return left + right
        elif isinstance(op, ast.Sub):
            return left - right
        elif isinstance(op, ast.Mult):
            return left * right
        elif isinstance(op, ast.FloorDiv) and _z3_division_agrees(op, right_node):
            return left / right
        elif isinstance(op, ast.Mod) and _z3_division_agrees(op, right_node):
            return left % right
        elif isinstance(op, ast.BitAnd) and (mask := _int_literal(right_node)) is not None:
            return _masked(left, mask)
        return None

    @staticmethod
    def _build_parent_map(tree: ast.AST) -> dict:
        """Build a mapping from child nodes to their parent nodes."""
        parent_map = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parent_map[child] = node
        return parent_map

    def _get_enclosing_if_deps(self, node: ast.AST, parent_map: dict) -> set[str]:
        """Extract dependencies from all enclosing if-conditions of a node."""
        deps = set()
        current = node
        while current in parent_map:
            parent = parent_map[current]
            if isinstance(parent, ast.If):
                deps.update(self._extract_dependencies_from_ast(parent.test))
            current = parent
        return deps

    def _get_next_version(self, var_name: str) -> int:
        """Get next SSA version number for a variable."""
        current = self.version_map.get(var_name, -1)
        return current + 1

    def _get_current_z3_var(self, var_name: str) -> ExprRef | None:
        """Get current Z3 variable for a given variable name."""
        if var_name in self.item_vars:
            return self.item_vars[var_name]
        if var_name in self._open_reads:
            return self._open_reads[var_name]

        current_version = self.version_map.get(var_name)
        if current_version is not None:
            versioned_name = _ssa_key(var_name, current_version)
            return self.z3_vars.get(versioned_name)

        # Variable not yet defined - create version 0
        z3_var = Int(_ssa_symbol(var_name, 0), self.ctx)
        self.z3_vars[_ssa_key(var_name, 0)] = z3_var
        self.version_map[var_name] = 0
        return z3_var

    def _read_constructs(self, var_name: str) -> tuple[str, ...]:
        """Why the version of variable ``var_name`` a read sees now is no
        verified whole number (#2492, ``_unverified_versions``), empty when it
        is one: any version's constructs for an open read
        (``_runtime_versions``: it may be any of them), else the current
        one's. A name no code assigns holds no number at all: a sandbox
        builtin is a function (``len * 0`` is no 0), any other raises."""
        if var_name not in self._assigned_names():
            return (_UNASSIGNED_NAME,)
        if var_name in self._open_reads:
            found: list[str] = []
            for version, _ in self.version_history.get(var_name, []):
                found.extend(c for c in self._unverified_versions.get(_ssa_key(var_name, version), ()) if c not in found)
            return tuple(found)
        version = self.version_map.get(var_name)
        return () if version is None else self._version_constructs(var_name, version)

    def _assigned_names(self) -> frozenset[str]:
        """Every name some codeInit or codeBlock binds
        (``_all_bound_code_names``), read once."""
        if self._assigned is None:
            self._assigned = frozenset(self._all_bound_code_names())
        return self._assigned

    def _unverified_condition_reads(self, tree: ast.AST, context: str, *, own_submitted: bool) -> list[str]:
        """What a condition reads that is no verified whole number, named for
        its ``inexact_condition`` warning: each variable at an unverified
        version (``_read_constructs``) and each answer code leaves unverified
        (``_unverified_answers``, as ``X.outcome``). Such a condition is left
        out of every formula whole (``_lower_predicate``): text, ``None``, a
        list or an item behaves like no integer, so no Int and no Bool stands
        in for the read.

        ``own_submitted``: the condition is one of ``context``'s own
        postconditions, which the runtime checks on the answer as submitted,
        a number of its domain, before any codeBlock stores into it. Its gate
        runs before that and reads whatever code left there. A Comment
        submits no answer (#2778), so its own postconditions read ``None``
        and stay unverified."""
        parents = self._build_parent_map(tree)
        own = context if own_submitted and self.item_details.get(context, {}).get("kind") != "Comment" else None
        found: list[str] = []
        for part in ast.walk(tree):
            owner = outcome_ref_name(part)
            if owner is not None:
                name = f"{owner}.outcome" if owner != own and owner in self._unverified_answers else None
            elif isinstance(part, ast.Name) and isinstance(part.ctx, ast.Load) and part.id not in self.item_details:
                parent = parents.get(part)
                if (
                    (isinstance(parent, ast.Attribute) and parent.value is part)
                    or (isinstance(parent, ast.Call) and parent.func is part)
                    or _bound_in_scope(part, parents)
                ):
                    continue
                name = part.id if self._read_constructs(part.id) else None
            else:
                continue
            if name is not None and name not in found:
                found.append(name)
        return found

    def unverified_constructs(self, name: str) -> list[str]:
        """Why ``name`` (a variable, or an answer as ``X.outcome``) is no
        verified whole number, in the order first met, for the
        ``inexact_condition`` message: every construct the model does not
        lower that computed some version of the variable (#2492:
        ``["bool()"]``, ``["a while loop"]``, ``["a text value"]``), or the
        one that left the answer unverified."""
        owner, _, attribute = name.partition(".")
        if attribute == "outcome" and owner in self._unverified_answers:
            return [self._unverified_answers[owner]]
        found: list[str] = []
        for version, _ in self.version_history.get(name, []):
            found.extend(c for c in self._unverified_versions.get(_ssa_key(name, version), ()) if c not in found)
        if not found and name not in self._assigned_names():
            found.append(_UNASSIGNED_NAME)
        return found

    def _unfollowed_answer_stores(self) -> dict[str, str]:
        """The items whose answer some code may change in a way no answer
        version holds, each with the construct named, read off codeInit and
        every codeBlock before the build:

        - an item a statement outside the code grammar (``_outside_code``)
          reaches other than by reading one whole number of its answer
          (``_items_reached``): stored into, read bare (``a = q``, where
          the value is the item itself, which a store through the alias
          writes), a row or the whole list of its answer read (a mutable
          object), a method called on it, its id rebound;
        - any store into its answer by codeInit, whose value is the baseline
          the walk reads until the item is asked, held by no version
          (``_versions_answer``);
        - any store into the answer of a Roster item or a capped-Group member
          (#3088): the item has one Int for every iteration, and no version
          follows what a codeBlock leaves in one. Its own postconditions, checked
          on the answer as submitted, stay verified.

        A statement outside the grammar may also answer an item before the
        walk asks it, which no pre-store of the lowering records
        (``_note_pre_store``): ``_outside_stores`` keeps, per codeBlock, the
        items it may store into this way (``_note_outside_stores``): those
        its own statements reach, and, where one of them calls anything or
        stores through something other than an item id, every item some
        statement reaches (``_aliased_items``: an alias made anywhere may be
        written there, and only such a statement can make one)."""
        items = self._grammar_item_kinds()[0]
        found: dict[str, str] = {}
        direct: dict[str, set[str]] = {}
        through_alias: set[str] = set()
        aliased: set[str] = set()
        contexts = ["__init__"] + [item.get("id") or "" for item in self.state.get_all_items()]
        codes = [self.state.get_code_init() or ""] + [item.get("codeBlock") or "" for item in self.state.get_all_items()]
        for context, code in zip(contexts, codes, strict=True):
            tree = self._parsed(code, "exec") if code else None
            if tree is None:
                continue
            parents = self._build_parent_map(tree)
            for part, construct in self._outside_code(tree.body):
                reached = self._items_reached(part, parents)
                for item_id in sorted(reached):
                    found.setdefault(item_id, construct)
                aliased |= reached
                direct.setdefault(context, set()).update(reached)
                if self._may_store_through_an_alias(part):
                    through_alias.add(context)
            for item_id in self._stored_outcomes(tree):
                if item_id in items and (context == "__init__" or self._is_scoped(item_id)):
                    found.setdefault(item_id, _INIT_STORE if context == "__init__" else _SCOPED_STORE)
        for context in through_alias:
            direct.setdefault(context, set()).update(aliased)
        self._aliased_items = frozenset(aliased)
        # codeInit's value is the baseline: it answers nothing (``_init_stores_into``).
        self._init_reaches = frozenset(direct.get("__init__", ()))
        self._outside_stores = {
            context: frozenset(stored) for context, stored in direct.items() if context != "__init__"
        }
        return found

    def _items_reached(self, part: ast.AST, parents: dict[ast.AST, ast.AST]) -> set[str]:
        """The items ``part`` (a statement outside the code grammar, or such
        an ``if`` test) names in any form (a name in any context, a parameter
        or its default value, a ``match`` capture, an ``except … as`` or
        definition name, ``_declared_names``) other than to read one whole
        number of their answer: ``X.outcome`` loaded, under as many literal indices as reach
        one answer of X, then ``.low`` / ``.high`` for a Range. Any other
        use may change the answer where no version holds it (a store, a
        method, an alias of the item or of a list it holds). Loading
        ``X.outcomes``, a Roster item's answers by iteration, reaches nothing
        either (#2864): the proxy builds that dict for the block from its own
        copies, so no use of it writes ``X.outcome``. A
        comprehension's own variable is no item, whatever its name."""
        items, _, _, ranges, cells = self._grammar_item_kinds()
        reached: set[str] = set()
        for node in ast.walk(part):
            reached.update(name for name in self._declared_names(node) if name in items)
            if (
                not isinstance(node, ast.Name)
                or node.id not in items
                or _bound_in_scope(node, parents, functions=False)
            ):
                continue
            read = parents.get(node)
            loaded = isinstance(read, ast.Attribute) and read.value is node and isinstance(read.ctx, ast.Load)
            if loaded and read.attr == "outcomes":
                continue
            whole = loaded and read.attr == "outcome"
            for _ in range(cells.get(node.id, 0) if whole else 0):
                holder = parents.get(read)
                whole = (
                    isinstance(holder, ast.Subscript)
                    and holder.value is read
                    and isinstance(holder.ctx, ast.Load)
                    and _whole_literal(holder.slice)
                )
                if not whole:
                    break
                read = holder
            if whole and node.id in ranges:
                holder = parents.get(read)
                whole = (
                    isinstance(holder, ast.Attribute)
                    and holder.value is read
                    and holder.attr in _RANGE_ENDS
                    and isinstance(holder.ctx, ast.Load)
                )
            if not whole:
                reached.add(node.id)
        return reached

    def _may_store_through_an_alias(self, part: ast.AST) -> bool:
        """Whether ``part`` (as for ``_items_reached``) calls anything, or
        stores into an attribute or a subscript of something other than an
        item id: either may write the answer of an item an alias holds."""
        items = self._grammar_item_kinds()[0]
        for node in ast.walk(part):
            if isinstance(node, ast.Call):
                return True
            if isinstance(node, (ast.Attribute, ast.Subscript)) and not isinstance(node.ctx, ast.Load):
                base: ast.AST = node
                while isinstance(base, (ast.Attribute, ast.Subscript)):
                    base = base.value
                if not (isinstance(base, ast.Name) and base.id in items):
                    return True
        return False

    def _note_outside_stores(self, context_id: str, tree: ast.Module) -> None:
        """A store of ``context_id``'s codeBlock the lowering does not follow
        (``_outside_stores``) may answer an item before the walk asks it, as
        a store it lowers does (#2259, ``_note_pre_store``): when it happened
        is not known, so each such item gets a free Bool the run bounds, and
        is never claimed to be asked on every walk. A text store that runs
        whenever the block does (``_text_answered``, #2764) happened exactly
        where the block ran: the text needs no value, only the fact that the
        item has an answer."""
        answered = self._text_answered(context_id, tree)
        for item_id in sorted(self._outside_stores.get(context_id, ())):
            if item_id == context_id or item_id in self._submission_versions:
                continue
            if item_id in answered:
                self._pre_stores.setdefault(item_id, {})[id(tree)] = self._code_ran(context_id, None)
                continue
            self._code_raise_count += 1
            # ``@`` cannot occur in an item id, so no item or variable shares the name.
            stored = Bool(f"stored@{item_id}#{self._code_raise_count}", self.ctx)
            if self._plain_writer(context_id):
                self._answer_constraints.append(Implies(stored, self._code_ran(context_id, None)))
            self._pre_stores.setdefault(item_id, {})[id(tree)] = stored

    def _text_answered(self, context_id: str, tree: ast.Module) -> frozenset[str]:
        """The items ``context_id``'s codeBlock certainly answers with text
        whenever it runs: ``t.outcome = "hi"`` at the top level, where nothing
        before it may stop the block and nothing after it may take the answer
        back or have the whole block refused.

        The rest of the block decides as much as the store. Before it only
        what cannot raise may stand (``_cannot_raise``); after it, any
        statement of the code grammar too, which writes an answer by its
        item's own id alone, so ``_stores_once`` sees every store. The item is
        asked at most once and holds nothing codeInit put there, by a store
        (``_init_stores_into``) or a method (``_init_reaches``), so the text is a change the runtime takes for
        an answer."""
        if not self._plain_writer(context_id) or not self._code_compiles():
            return frozenset()
        answered: set[str] = set()
        certain = True
        for statement in tree.body:
            text_for = self._text_store(statement)
            if text_for is not None or self._cannot_raise(statement):
                if certain and text_for is not None:
                    answered.add(text_for)
            elif next(self._outside_code([statement]), None) is None:
                certain = False
            else:
                return frozenset()
        return frozenset(
            item_id
            for item_id in answered
            if self._plain_writer(item_id)
            and self._stores_once(context_id, item_id)
            and not self._init_stores_into(item_id)
            and item_id not in self._init_reaches
        )

    def _text_store(self, statement: ast.stmt) -> str | None:
        """The Question whose answer ``statement`` sets to a text literal
        (``t.outcome = "hi"``), whatever its control but a Range, which
        refuses text; ``None`` for any other statement."""
        if not (
            isinstance(statement, ast.Assign)
            and len(statement.targets) == 1
            and isinstance(statement.value, ast.Constant)
            and isinstance(statement.value.value, str)
        ):
            return None
        item_id = outcome_ref_name(statement.targets[0])
        details = self.item_details.get(item_id or "", {})
        return item_id if details.get("kind") == "Question" and not self._is_range_item(item_id) else None

    def _cannot_raise(self, statement: ast.stmt) -> bool:
        """``pass``, or a literal bound to variables (``_binds_a_constant``):
        neither an item's id nor a name the sandbox binds."""
        return isinstance(statement, ast.Pass) or (
            self._binds_a_constant(statement)
            and not {target.id for target in statement.targets} & (set(self.item_details) | _sandbox_names() | _RUNNER_NAMES)
        )

    def _unsupported_node_kinds(self, tree: ast.AST) -> list[str]:
        """The node kinds that explain why a condition inside the verified
        grammar did not lower: ``Subscript`` when it reads a cell.

        Empty means no kind explains it, and the caller records a gap only
        when another reader names a cause (a Range, QuestionGroup or matrix
        read). The grammar (``_outside_grammar``) has already left out
        calls, comprehensions, a ``//`` / ``%`` Z3 reads differently from
        Python and every None test on an answer the lowering cannot place, so
        a cell read is the one form left whose lowering depends on the model
        (a cell None test where the matrix or group holds no unanswered
        choice, a scoped or code-written list).
        """
        return ["Subscript"] if any(isinstance(node, ast.Subscript) for node in ast.walk(tree)) else []

    def _record_unlowered(self, item_id: str, kind: str, condition_idx: int, predicate: str) -> None:
        """Record the coverage gap of a condition inside the verified grammar
        that did not lower, named by its cause: a cell read
        (``_unsupported_node_kinds``), or a Range, QuestionGroup or matrix
        read the model does not hold (a bare ``q.outcome >= 3`` on a Range
        carries no Subscript), and otherwise ``UNMODELLED_FORM``, so no
        condition the grammar admits is ever left out silently. A condition
        outside the grammar, or one ``unsafe_code`` reports, is reported
        there instead."""
        tree = self.condition_tree(predicate)
        if tree is None or self._outside_grammar(predicate) is not None or self._reported_unsafe(predicate):
            return
        self._record_coverage_gap(item_id, kind, condition_idx, *self._unlowered_causes(tree.body))

    def _unlowered_causes(self, tree: ast.AST) -> tuple[list[str], list[str], list[str], list[str]]:
        """Why ``tree``, inside the verified grammar, did not lower: ``(node
        kinds, Range items, QuestionGroups, matrices)`` it reads in a form the
        model does not hold, ``UNMODELLED_FORM`` when none explains it."""
        kinds = self._unsupported_node_kinds(tree)
        ranges = self._unlowered_range_reads(tree)
        groups = self._unlowered_group_reads(tree)
        matrices = self._unlowered_matrix_reads(tree)
        if not (kinds or ranges or groups or matrices):
            kinds = [UNMODELLED_FORM]
        return kinds, ranges, groups, matrices

    def _record_coverage_gap(
        self,
        item_id: str,
        kind: str,
        condition_idx: int,
        unsupported_nodes: list[str],
        range_items: list[str] | None = None,
        group_items: list[str] | None = None,
        matrix_items: list[str] | None = None,
        unverified_reads: list[str] | None = None,
        outside_grammar: str | None = None,
    ) -> None:
        """Record a coverage gap (R13) and emit a one-shot WARNING (R7).

        ``kind`` is ``"precondition"``, ``"postcondition"`` or ``"codeBlock"``
        (a Range outcome write the model cannot hold). WARNING is
        emitted exactly once per (item_id, kind, condition_idx) — duplicate
        calls for the same triple are a no-op. ``range_items`` names the Range
        items the condition read in a form the model does not represent; the
        gap carries the key only when there are any, so the message can name
        the Range cause. ``group_items`` likewise names the QuestionGroups it
        read, or a codeBlock wrote, in a form the model does not hold (#184),
        ``matrix_items`` the MatrixQuestions it read other than cell by
        cell (#1781).
        ``unverified_reads`` names the variables a condition read at a version
        that is no verified whole number, and the answers (as ``X.outcome``)
        code leaves unverified (#2492, ``unverified_constructs`` says why):
        the condition is left out whole. ``outside_grammar`` names the construct of a
        condition outside the verified grammar (``_outside_grammar``), left
        out whole without being lowered.
        """
        gaps = self.coverage_gaps.setdefault(item_id, [])
        # Deduplicate by (kind, condition_idx) — same condition shouldn't log twice.
        for existing in gaps:
            if existing.get("kind") == kind and existing.get("condition_idx") == condition_idx:
                return
        gap: dict[str, Any] = {
            "kind": kind,
            "condition_idx": condition_idx,
            "unsupported_nodes": list(unsupported_nodes),
        }
        if range_items:
            gap["range_items"] = list(range_items)
        if group_items:
            gap["group_items"] = list(group_items)
        if matrix_items:
            gap["matrix_items"] = list(matrix_items)
        if unverified_reads:
            gap["unverified_reads"] = list(unverified_reads)
        if outside_grammar:
            gap["outside_grammar"] = outside_grammar
        gaps.append(gap)
        if unverified_reads:
            self.logger.warning(
                "static validator read %s in %s on %s #%d at a value code computes in a form it does not lower",
                unverified_reads,
                kind,
                item_id,
                condition_idx,
            )
            return
        self.logger.warning(
            "static validator skipped %s on %s #%d: unsupported AST node(s) %s, "
            "Range outcome(s) the model does not hold %s — runtime enforcement still applies, but "
            "classification falls back to NONE",
            kind,
            item_id,
            condition_idx,
            unsupported_nodes,
            range_items or [],
        )

    # ------------------------------------------------------------------
    # U1: undefined-name lint + variable read/write census
    # ------------------------------------------------------------------

    def _known_name_set(self) -> set[str]:
        """Names that legitimately resolve in a predicate / codeBlock.

        The closed evaluation namespace: every item id (scalar, matrix,
        Textarea, Comment — all carry an ``item_details`` entry), every name any
        codeInit/codeBlock binds at runtime, and every safe builtin/module the
        sandbox exposes.

        Two deliberate choices in the variable half:
        - ``version_history`` — NOT ``version_map`` — is the SSA oracle:
          ``_get_current_z3_var`` seeds ``version_map`` with a version-0 entry
          for every phantom it lowers, so ``version_map`` would mask exactly the
          defect this lint targets; ``version_history`` only ever grows through
          ``_register_variable_assignment`` (genuine assignments).
        - ``_all_bound_code_names`` additionally covers names the SSA layer does
          not model but the runtime still binds — tuple-unpacking / for-loop /
          walrus / with-as targets — so those are never mis-flagged as phantoms.
          It is a superset of the ``version_history`` Name-target assignments;
          both are unioned for clarity of intent.
        """
        return (
            set(self.item_details.keys())
            | set(self.version_history.keys())
            | self._all_bound_code_names()
            | _safe_eval_names()
        )

    def _is_undefined_name(self, name: str) -> bool:
        """Whether a condition's read of ``name`` is what the
        ``undefined_name`` finding reports: no item, no name any code binds,
        nothing the sandbox exposes (``_known_name_set``)."""
        return (
            "." not in name
            and name not in self.item_details
            and name not in self._assigned_names()
            and name not in _safe_eval_names()
        )

    def _all_bound_code_names(self, include_init: bool = True) -> set[str]:
        """Every name a codeInit / codeBlock binds *in a scope that leaks*.

        File-scoped by design: definedness does not depend on source order, and a
        name a codeBlock binds is valid to read in any predicate. A genuine
        phantom — never a binding target anywhere — is absent from this set and
        stays flagged.

        Crucially this counts only names bound at code-unit (module) scope —
        assignment / augmented-assignment / for-target / ``with ... as`` /
        walrus / import / def / class targets that actually persist after the
        code unit runs. Comprehension, generator, and lambda locals do NOT leak
        in Python 3, so a name used only as a comprehension loop variable in one
        unit must never define (or un-freeze) a same-named variable in an
        unrelated unit. Using the scope-flattened ``_collect_bound_names`` here
        instead would let an unrelated ``[… for X in …]`` silently suppress a
        real undefined_name / frozen-gate / write-only finding elsewhere in the
        document (the file-wide-union suppression class).

        ``include_init=False`` restricts the walk to item codeBlocks (excludes
        codeInit): the set of names any codeBlock re-binds at leaking scope, used
        by ``_frozen_variable_names`` to un-freeze a codeInit constant a codeBlock
        rebinds through a construct SSA does not model (tuple/list unpack,
        for-loop target, walrus, ``with ... as``). Frozenness must not be
        defeated by codeInit's own bindings, so those are dropped here.
        """
        names: set[str] = set()
        code_units: list[str | None] = [self.state.get_code_init()] if include_init else []
        code_units.extend(item.get("codeBlock") for item in self.state.get_all_items())
        for code in code_units:
            if not code:
                continue
            tree = self._parsed(code, "exec")
            if tree is not None:
                names |= self._collect_leaking_bound_names(tree)
        return names

    @staticmethod
    def _collect_leaking_bound_names(tree: ast.AST) -> set[str]:
        """Names bound at the code unit's own (module-level) scope — the names
        that persist after the unit runs and are therefore visible to any other
        predicate / codeBlock in the document.

        Unlike ``_collect_bound_names`` (a scope-flattened over-approximation
        that is correct only as a *per-unit local mask*), this deliberately does
        NOT descend into comprehensions, generator expressions, or lambdas: their
        loop variables and parameters are local to that expression and never leak
        (Python 3 comprehension scoping). Walking those in a file-wide union is
        exactly what let an unrelated ``[… for X in …]`` suppress a real finding
        for a same-named module-scope variable elsewhere.

        Covers the leaking binders: assignment / augmented-assignment / annotated
        targets, ``for`` / ``async for`` targets (statement loops, not
        comprehensions), ``with ... as`` / ``except ... as``, a ``match``
        capture, statement-level
        walrus, ``import`` / ``from … import`` aliases, and ``def`` / ``async
        def`` / ``class`` names. Nested function/lambda *bodies* are not
        descended into — a name bound only inside a nested def does not leak to
        the code unit either.
        """
        leaking: set[str] = set()

        def _add_target(target: ast.AST) -> None:
            # Assignment / for / with-as targets: a Name (possibly nested in
            # Tuple/List/Starred unpacking) binds at this scope. Attribute and
            # Subscript targets bind nothing new.
            if isinstance(target, ast.Name):
                leaking.add(target.id)
            elif isinstance(target, (ast.Tuple, ast.List)):
                for elt in target.elts:
                    _add_target(elt)
            elif isinstance(target, ast.Starred):
                _add_target(target.value)

        def _walk_stmt(node: ast.AST) -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.Assign):
                    for tgt in child.targets:
                        _add_target(tgt)
                    _walk_stmt(child)  # a walrus can hide in the RHS value
                elif isinstance(child, (ast.AugAssign, ast.AnnAssign)):
                    _add_target(child.target)
                    _walk_stmt(child)
                elif isinstance(child, (ast.For, ast.AsyncFor)):
                    _add_target(child.target)
                    _walk_stmt(child)
                elif isinstance(child, (ast.With, ast.AsyncWith)):
                    for item in child.items:
                        if item.optional_vars is not None:
                            _add_target(item.optional_vars)
                    _walk_stmt(child)
                elif isinstance(child, ast.NamedExpr):
                    # Statement-level walrus (``(x := …)``); the target leaks.
                    _add_target(child.target)
                    _walk_stmt(child)
                elif isinstance(child, ast.ExceptHandler):
                    if child.name:
                        leaking.add(child.name)
                    _walk_stmt(child)
                elif isinstance(child, (ast.MatchAs, ast.MatchStar)):
                    if child.name:
                        leaking.add(child.name)
                    _walk_stmt(child)
                elif isinstance(child, ast.MatchMapping):
                    if child.rest:
                        leaking.add(child.rest)
                    _walk_stmt(child)
                elif isinstance(child, (ast.Import, ast.ImportFrom)):
                    for alias in child.names:
                        leaking.add(alias.asname or alias.name.split(".")[0])
                elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    # The def/class name leaks; its body's local bindings do not.
                    leaking.add(child.name)
                elif isinstance(child, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                    # A comprehension / lambda introduces its own non-leaking
                    # scope: descend for a statement-level walrus (which DOES
                    # leak to the enclosing scope) but never treat its loop vars
                    # or params as bindings.
                    for named in ast.walk(child):
                        if isinstance(named, ast.NamedExpr):
                            _add_target(named.target)
                else:
                    _walk_stmt(child)

        _walk_stmt(tree)
        return leaking

    @staticmethod
    def _collect_bound_names(tree: ast.AST) -> set[str]:
        """Names bound *locally* within an expression or code block.

        A conservative over-approximation (whole-subtree, scope-flattened): any
        such name is treated as defined so a locally-binding construct never
        produces a false undefined_name. Covers comprehension / for-loop targets
        (Store-context ``Name``), assignment and walrus targets, ``with ... as``
        and ``except ... as`` bindings, and lambda / def parameters. Flattening
        scopes only widens the "defined" set, so it can never over-flag; it can
        under-flag a shadowed sibling scope, which is the safe direction.
        """
        bound: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                bound.add(node.id)
            elif isinstance(node, ast.arg):
                bound.add(node.arg)
            elif isinstance(node, ast.ExceptHandler) and node.name:
                bound.add(node.name)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                bound.add(node.name)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    bound.add(alias.asname or alias.name.split(".")[0])
        return bound

    @staticmethod
    def _bare_outcome_item(value_node: ast.AST, item_details: dict[str, Any]) -> str | None:
        """Return item X iff ``value_node`` is exactly ``X.outcome`` for a known
        item X (the pass-through-alias RHS shape U3 keys on); else None."""
        name = outcome_ref_name(value_node)
        return name if name in item_details else None

    def _record_undefined_name(
        self, owner_id: str, identifier: str, condition_kind: str
    ) -> None:
        """Record one undefined-name gap under ``owner_id`` and WARN once.

        Deduplicated by ``(identifier, condition_kind)`` so a name referenced
        several times in one predicate/codeBlock yields a single finding. The
        suggestion targets ``q_<identifier>.outcome`` when that item exists — the
        dominant corpus phantom pattern (bare ``smk_status`` → ``q_smk_status``).
        """
        gaps = self.coverage_gaps.setdefault(owner_id, [])
        for existing in gaps:
            if (
                existing.get("kind") == "undefined_name"
                and existing.get("identifier") == identifier
                and existing.get("condition_kind") == condition_kind
            ):
                return
        candidate = f"q_{identifier}"
        suggested = f"{candidate}.outcome" if candidate in self.item_details else None
        gaps.append(
            {
                "kind": "undefined_name",
                "identifier": identifier,
                "condition_kind": condition_kind,
                "suggested_outcome": suggested,
            }
        )
        self.logger.warning(
            "undefined name '%s' referenced in the %s of '%s' — it resolves to no "
            "item id, codeInit/codeBlock variable, or safe builtin. At runtime the "
            "predicate raises and Z3 sees a free symbol, so the logic enforces "
            "nothing.%s",
            identifier,
            condition_kind,
            owner_id,
            f" Did you mean '{suggested}'?" if suggested else "",
        )

    def _record_textarea_in_predicate(
        self, owner_id: str, item_name: str, condition_kind: str
    ) -> None:
        """Record one ``textarea_in_predicate`` gap under ``owner_id`` and WARN once.

        A Textarea item has a string outcome for which no Z3 integer variable is
        created. In a condition a leaf comparing the answer with whole numbers
        is decided, since no text equals a number (``_text_leaf``, #2241). A
        comparison of the text with text is outside the verified grammar and
        reported as a skipped condition alone (``_scan_predicate`` records no
        second finding for it). Any other read of the text (an ordering,
        arithmetic) does not lower (``_ast_to_z3``), so the condition is left
        out whole. What a codeBlock computes from the text is unconstrained.
        Deduplicated by
        ``(item_name, condition_kind)`` so a Textarea outcome referenced several
        times in one location yields a single finding. WARNING, not error — a
        stored file that already does this must still save.
        """
        gaps = self.coverage_gaps.setdefault(owner_id, [])
        for existing in gaps:
            if (
                existing.get("kind") == "textarea_in_predicate"
                and existing.get("item") == item_name
                and existing.get("condition_kind") == condition_kind
            ):
                return
        gaps.append(
            {
                "kind": "textarea_in_predicate",
                "item": item_name,
                "condition_kind": condition_kind,
            }
        )
        self.logger.warning(
            "Textarea outcome '%s.outcome' referenced in the %s of '%s' — a "
            "free-text outcome has no Z3 model, so logic on it is outside the "
            "verified envelope.",
            item_name,
            condition_kind,
            owner_id,
        )

    def _is_textarea_outcome_ref(self, node: ast.AST) -> str | None:
        """The item name X iff ``node`` is ``X.outcome`` for a Textarea-controlled
        item; else None. The shape check reuses ``predicate_ast.outcome_ref_name``; the control
        lookup reads ``item_details`` (populated in pass 1)."""
        name = outcome_ref_name(node)
        return name if name is not None and self._is_textarea(name) else None

    def _is_textarea(self, item_id: str) -> bool:
        """Whether ``item_id`` is a Textarea-controlled item (a string outcome, no Z3 Int)."""
        return self.item_details.get(item_id, {}).get("control") == "Textarea"

    def _census_read(self, name: str) -> None:
        """Count a Load reference to ``name`` if it is a tracked variable."""
        entry = self.variable_census.get(name)
        if entry is not None:
            entry["reads"] += 1

    def _count_census_reads(self, tree: ast.AST) -> None:
        """Count every Load reference to a tracked variable in ``tree``, scoped.

        A Load whose name is bound by an *enclosing* comprehension / generator /
        lambda scope refers to that expression-local, not to a same-named
        module-scope variable, so it does NOT count as a read of a tracked
        variable — that is exactly what let an unrelated ``[… for path in …]``
        mask a genuine write-only ``path`` elsewhere. A Load of the same name
        *outside* that expression (e.g. a real ``x = x + 1`` self-accumulator, or
        a read that follows the comprehension in the same unit) still counts.

        Scope-accurate by construction: the walk carries the set of names shadowed
        by the comprehension/lambda scopes currently enclosing the node, so only
        Loads genuinely bound to an expression-local are skipped.
        """

        def _recurse(node: ast.AST, shadowed: frozenset[str]) -> None:
            # An augmented assignment (``x += 1``) reads its target's prior value,
            # but the target carries a Store ctx so the Load branch below misses
            # it. Count it as a read (unless shadowed) so a self-only accumulator
            # stays off the write-only lint — matching the ``x = x + 1`` form,
            # whose RHS Load is counted normally.
            if isinstance(node, ast.AugAssign):
                tgt = node.target
                if isinstance(tgt, ast.Name) and tgt.id not in shadowed:
                    self._census_read(tgt.id)
            if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                inner = set(shadowed)
                for gen in node.generators:
                    for name_node in ast.walk(gen.target):
                        if isinstance(name_node, ast.Name):
                            inner.add(name_node.id)
                child_shadow = frozenset(inner)
                for child in ast.iter_child_nodes(node):
                    _recurse(child, child_shadow)
                return
            if isinstance(node, ast.Lambda):
                inner = set(shadowed)
                for arg in ast.walk(node.args):
                    if isinstance(arg, ast.arg):
                        inner.add(arg.arg)
                child_shadow = frozenset(inner)
                for child in ast.iter_child_nodes(node):
                    _recurse(child, child_shadow)
                return
            if (
                isinstance(node, ast.Name)
                and isinstance(node.ctx, ast.Load)
                and node.id not in shadowed
            ):
                self._census_read(node.id)
            for child in ast.iter_child_nodes(node):
                _recurse(child, shadowed)

        _recurse(tree, frozenset())

    def _census_iterate_over(self, expr: str) -> None:
        """Count variable reads inside a Roster ``iterateOver`` expression.

        Census-only: undefined-name detection deliberately does NOT run here —
        adding it would change U1's shipped undefined-name behavior, and an
        ``iterateOver`` phantom already surfaces through the Pass-3 dependency
        walk and the FlowProcessor runtime roster channel. This exists purely so
        a variable consumed only by a Roster (``family_mask`` → ``iterateOver``)
        is not mis-flagged write-only by the U3 hygiene lint.
        """
        tree = self._parsed(expr, "eval")
        if tree is None:
            return
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                self._census_read(node.id)

    def _scan_predicate(
        self, predicate: str, owner_id: str, condition_kind: str, known: set[str]
    ) -> None:
        """Walk one precondition/postcondition string: flag undefined Load names
        (attributed to ``owner_id``) and count variable reads for the census."""
        tree = self._parsed(predicate, "eval")
        if tree is None:
            # Unparseable predicate — the runtime warning channel and the R13
            # coverage-gap path already surface it; nothing to lint here.
            return
        bound = self._collect_bound_names(tree)
        # Census reads: scope-aware, so a comprehension/lambda-local Load is not
        # counted as a read of a same-named tracked variable.
        self._count_census_reads(tree)
        # A None test reads answeredness, which is modelled (#1250), not the text.
        none_tested = {id(operand) for operand in none_test_operands(tree)}
        # A condition outside the verified grammar (a text comparison among
        # them) is reported once, as a skipped condition naming the construct.
        outside = self._outside_grammar(predicate) is not None
        for node in ast.walk(tree):
            # A Textarea outcome reference has no verified Z3 model — flag it
            # (WARNING) regardless of the Name-Load census/undefined-name path.
            textarea = None if outside else self._is_textarea_outcome_ref(node)
            if textarea is not None and id(node) not in none_tested:
                self._record_textarea_in_predicate(owner_id, textarea, condition_kind)
            if not (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)):
                continue
            name = node.id
            # ``bound`` (scope-flattened, per-unit) masks only the undefined-name
            # check: a comprehension local read here is legitimately defined.
            if name in bound:
                continue
            if name not in known:
                self._record_undefined_name(owner_id, name, condition_kind)

    def _scan_code(self, code: str, item_id: str | None, known: set[str]) -> None:
        """Walk one codeInit / codeBlock string: record variable assignments
        (with context + bare-outcome shape) and reads for the census, and flag
        undefined Load names for an item's codeBlock.

        ``item_id`` is ``None`` for codeInit (census only — codeInit has no item
        to attribute an undefined_name to and runs before any item); otherwise it
        is both the assignment context label and the undefined-name owner.
        """
        tree = self._parsed(code, "exec")
        if tree is None:
            return
        context = item_id if item_id is not None else "codeInit"
        bound = self._collect_bound_names(tree)

        # Assignments: one census record per tracked target. Plain ``x = …``
        # carries the bare-outcome shape (for the pass-through-alias lint); every
        # other producing form (augmented assign, tuple/list unpack, for-target,
        # ``with ... as``, walrus) records a non-bare assignment so the variable
        # is seen as *produced*. Missing the non-Name forms is what let a real
        # second producer look like a single-assignment alias, and a
        # non-Name-only producer escape the write-only lint entirely.
        self._record_census_assignments(tree, context)

        # Reads (scope-aware): a comprehension/lambda-local Load is not a read of
        # a same-named tracked variable.
        self._count_census_reads(tree)

        # Undefined names (Load context). ``bound`` (scope-flattened, per-unit)
        # masks locally-bound names so a comprehension local is not mis-flagged.
        for node in ast.walk(tree):
            # A codeBlock read of a Textarea outcome is flagged (WARNING); as with
            # undefined_name, only real codeBlocks own a finding, not codeInit.
            if item_id is not None:
                textarea = self._is_textarea_outcome_ref(node)
                if textarea is not None:
                    self._record_textarea_in_predicate(item_id, textarea, "codeBlock")
            if not (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)):
                continue
            name = node.id
            if name in bound:
                continue
            if item_id is not None and name not in known:
                self._record_undefined_name(item_id, name, "codeBlock")

    def _record_census_assignments(self, tree: ast.AST, context: str) -> None:
        """Record one census assignment per tracked target bound in ``tree``.

        Covers every producing form so the census sees a variable as *produced*
        regardless of how it is bound: a plain ``x = <X.outcome>`` records the
        bare-outcome item (the only pass-through-alias candidate); augmented
        assignment, tuple/list unpacking, ``for`` targets, ``with ... as``, and
        statement-level walrus all record a non-bare (``bare_outcome_item=None``)
        assignment. A ``for``/aug-assign target that also reads its prior value is
        counted as a read via ``_count_census_reads`` over the same tree, so a
        self-accumulator stays off the write-only lint.

        Comprehension / generator / lambda loop-locals are deliberately NOT
        recorded — they never leak, so they are neither a producer nor a reader
        of a same-named tracked variable.
        """

        def _record_target(target: ast.AST, bare_outcome_item: str | None) -> None:
            if isinstance(target, ast.Name):
                if target.id in self.variable_census:
                    self.variable_census[target.id]["assignments"].append(
                        {"context": context, "bare_outcome_item": bare_outcome_item}
                    )
            elif isinstance(target, (ast.Tuple, ast.List)):
                # Unpacking splits one RHS across targets — no single target is a
                # bare ``X.outcome`` alias.
                for elt in target.elts:
                    _record_target(elt, None)
            elif isinstance(target, ast.Starred):
                _record_target(target.value, None)

        def _walk(node: ast.AST) -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.Assign):
                    bare = self._bare_outcome_item(child.value, self.item_details)
                    for tgt in child.targets:
                        _record_target(tgt, bare)
                    _walk(child)
                elif isinstance(child, (ast.AugAssign, ast.AnnAssign)):
                    if child.target is not None:
                        _record_target(child.target, None)
                    _walk(child)
                elif isinstance(child, (ast.For, ast.AsyncFor)):
                    _record_target(child.target, None)
                    _walk(child)
                elif isinstance(child, (ast.With, ast.AsyncWith)):
                    for item in child.items:
                        if item.optional_vars is not None:
                            _record_target(item.optional_vars, None)
                    _walk(child)
                elif isinstance(child, ast.NamedExpr):
                    _record_target(child.target, None)
                    _walk(child)
                elif isinstance(child, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                    # Non-leaking scope: only a statement-level walrus inside it
                    # produces a leaking binding.
                    for named in ast.walk(child):
                        if isinstance(named, ast.NamedExpr):
                            _record_target(named.target, None)
                else:
                    _walk(child)

        _walk(tree)

    def _detect_undefined_names_and_census(self) -> None:
        """Pass 5 (U1): populate ``variable_census`` and record undefined-name
        coverage gaps across every stored predicate and code block.

        Purely additive — no constraint, dependency edge, or classification is
        touched. Definedness is file-scoped: the known-name set is fixed once
        (after full SSA) and applied uniformly, so a predicate that reads a
        variable a later codeBlock produces is not flagged.
        """
        known = self._known_name_set()
        # Census keys are every assigned variable; seed them all so a write-only
        # variable (0 reads) still has an entry. ``version_history`` covers plain
        # ``ast.Name`` assignment targets (all SSA models); union in the leaking
        # code-bound names so a variable produced ONLY via tuple-unpack / for /
        # walrus / with-as (which SSA never records) is still censused — else a
        # non-Name-only unread producer escapes the write-only lint entirely.
        #
        # Seeded in a stable order, because the hygiene lints iterate this dict
        # and a set's order follows ``PYTHONHASHSEED`` (#1138): SSA names in the
        # order the builder met them (file order), then the non-SSA bound names
        # by name.
        ssa_names = list(self.version_history)
        other_bound = sorted(self._all_bound_code_names() - set(ssa_names))
        self.variable_census = {
            var: {"assignments": [], "reads": 0} for var in [*ssa_names, *other_bound]
        }

        # codeInit is a code unit for the census (assignments + reads) but has no
        # item to own an undefined_name, so pass item_id=None.
        init_code = self.state.get_code_init()
        if init_code:
            self._scan_code(init_code, None, known)

        for item in self.state.get_all_items():
            item_id = item.get("id")
            if not item_id:
                continue
            for cond in item.get("precondition", []) or []:
                predicate = cond.get("predicate", "")
                if predicate:
                    self._scan_predicate(predicate, item_id, "precondition", known)
            for cond in item.get("postcondition", []) or []:
                predicate = cond.get("predicate", "")
                if predicate:
                    self._scan_predicate(predicate, item_id, "postcondition", known)
            code_block = item.get("codeBlock")
            if code_block:
                self._scan_code(code_block, item_id, known)

        # Roster ``iterateOver`` expressions read a variable / item outcome that
        # the roster consumes — a genuine read the predicate/codeBlock scans above
        # miss. Count those reads (once per Roster block) so a variable that
        # exists only to drive a Roster is not mis-classified write-only by U3.
        # Census-only: this deliberately does NOT run undefined-name detection
        # (see _census_iterate_over) so U1's shipped behavior is unchanged.
        seen_roster_blocks: set[str] = set()
        for item in self.state.get_all_items():
            block_id = item.get("_roster_block_id")
            iterate_over = item.get("_roster_iterate_over")
            if block_id and iterate_over and block_id not in seen_roster_blocks:
                seen_roster_blocks.add(block_id)
                self._census_iterate_over(iterate_over)

        # Block-level conditions (kept on the block per R25, not copied onto
        # items): attribute findings to the block_id, mirroring the block-keyed
        # group_dependency gap so classify_all_items surfaces them as a synthetic
        # block entry.
        for block in self.state.get_blocks():
            block_id = block.get("id")
            if not block_id:
                continue
            for cond in block.get("precondition", []) or []:
                predicate = cond.get("predicate", "")
                if predicate:
                    self._scan_predicate(predicate, block_id, "precondition", known)
            for cond in block.get("postcondition", []) or []:
                predicate = cond.get("predicate", "")
                if predicate:
                    self._scan_predicate(predicate, block_id, "postcondition", known)

    def get_variable_census(self) -> dict[str, dict[str, Any]]:
        """Return the per-variable read/write census (U3 hygiene lints).

        See ``self.variable_census`` for the shape. Read-only view intent: the
        returned dict is the live structure — callers must not mutate it.
        """
        return self.variable_census

    # ------------------------------------------------------------------
    # U3: postcondition coverage analysis (relational vs local) + the
    # duplicate-input-bound hygiene signal. Pure read-only analysis over
    # stored postcondition ASTs — it records nothing and mutates no state;
    # the issue/severity policy and the statistics keys live in
    # ``ValidationProcessor`` (the single home of that policy), which consumes
    # these records alongside ``get_variable_census``.
    # ------------------------------------------------------------------

    def analyze_postconditions(self) -> list[dict[str, Any]]:
        """Classify every item-level postcondition for R12 coverage stats and the
        duplicate-input-bound lint.

        One record per (item, postcondition predicate)::

            {"item_id": str, "condition_idx": int, "predicate": str,
             "relational": bool,             # deps include another item's
                                             # outcome OR any variable (else LOCAL)
             "duplicate_input_bound": bool}  # restates the item's own control
                                             # min/max exactly, references nothing
                                             # else

        Block-level postconditions are intentionally excluded: they have no
        single owning item to test "own outcome" against, and the coverage metric
        (relational cross-question constraints) is an item-level notion.
        """
        records: list[dict[str, Any]] = []
        for item in self.state.get_all_items():
            item_id = item.get("id")
            if not item_id:
                continue
            input_spec = item.get("input", {}) or {}
            control = input_spec.get("control", "")
            # Range is not here: its answer is a pair (#1474), so a scalar
            # restatement of its bounds (`own.outcome >= min`) is no
            # restatement at all. GATEABLE_CONTROLS still keeps Range.
            numeric = control in ("Editbox", "Slider")
            lo = input_spec.get("min")
            hi = input_spec.get("max")
            for idx, cond in enumerate(item.get("postcondition", []) or []):
                predicate = cond.get("predicate", "")
                if not predicate:
                    continue
                tree = self._parsed(predicate, "eval")
                if tree is None:
                    continue
                deps = self._extract_dependencies_from_ast(tree.body)
                # Relational iff any dependency is a variable (``var:`` node) or
                # a DIFFERENT item's outcome. A postcondition that references only
                # its own outcome (or nothing) is local.
                relational = any(d.startswith("var:") or d != item_id for d in deps)
                duplicate = (
                    numeric
                    and not relational
                    and self._restates_input_bounds(tree.body, item_id, lo, hi)
                )
                records.append(
                    {
                        "item_id": item_id,
                        "condition_idx": idx,
                        "predicate": predicate,
                        "relational": relational,
                        "duplicate_input_bound": duplicate,
                    }
                )
        return records

    @staticmethod
    def _is_own_outcome(node: ast.AST, item_id: str) -> bool:
        """True iff ``node`` is exactly ``<item_id>.outcome``."""
        return outcome_ref_name(node) == item_id

    @staticmethod
    def _literal_int(node: ast.AST) -> int | None:
        """Resolve ``node`` to a Python int literal (optionally unary-signed).

        Conservative on purpose: floats and any non-literal (a name, a BinOp)
        return ``None`` so the duplicate-input-bound check only ever fires on an
        exact integer restatement of an integer control bound.
        """
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, int)
            and not isinstance(node.value, bool)
        ):
            return node.value
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            inner = StaticBuilder._literal_int(node.operand)
            if inner is None:
                return None
            return -inner if isinstance(node.op, ast.USub) else inner
        return None

    @staticmethod
    def _flatten_and_comparisons(node: ast.AST) -> list[ast.Compare] | None:
        """Flatten an ``And`` tree of ``Compare`` nodes into a flat list.

        Returns ``None`` if any leaf is not a ``Compare`` — an ``Or`` / ``Not`` /
        call / bare name means the predicate is doing more than restating bounds,
        so it is not a duplicate-input-bound candidate.
        """
        if isinstance(node, ast.Compare):
            return [node]
        if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.And):
            out: list[ast.Compare] = []
            for value in node.values:
                sub = StaticBuilder._flatten_and_comparisons(value)
                if sub is None:
                    return None
                out.extend(sub)
            return out
        return None

    def _bound_kind(
        self,
        left: ast.AST,
        op: ast.cmpop,
        right: ast.AST,
        item_id: str,
        lo: Any,
        hi: Any,
    ) -> str | None:
        """Classify one binary comparison as restating ``"min"`` / ``"max"``, else
        ``None``.

        Exact-constant, own-outcome only: ``own.outcome >= lo`` (or ``lo <=
        own.outcome``) restates the min; ``own.outcome <= hi`` (or ``hi >=
        own.outcome``) restates the max. Any tighter constant, a different
        operator (``>``, ``==``), or a non-own-outcome operand returns ``None``,
        which disqualifies the whole predicate.
        """
        if self._is_own_outcome(left, item_id):
            const = self._literal_int(right)
            if const is None:
                return None
            if isinstance(op, ast.GtE) and lo is not None and const == lo:
                return "min"
            if isinstance(op, ast.LtE) and hi is not None and const == hi:
                return "max"
            return None
        if self._is_own_outcome(right, item_id):
            const = self._literal_int(left)
            if const is None:
                return None
            if isinstance(op, ast.LtE) and lo is not None and const == lo:
                return "min"
            if isinstance(op, ast.GtE) and hi is not None and const == hi:
                return "max"
            return None
        return None

    def _restates_input_bounds(
        self, node: ast.AST, item_id: str, lo: Any, hi: Any
    ) -> bool:
        """True iff every comparison in ``node`` restates the item's own control
        min/max exactly and at least one bound is restated.

        Handles a single (possibly chained) ``Compare`` and ``And`` conjunctions
        of them; a single disqualifying comparison fails the whole predicate.
        """
        comparisons = self._flatten_and_comparisons(node)
        if not comparisons:
            return False
        restated_min = False
        restated_max = False
        for cmp_node in comparisons:
            operands = [cmp_node.left, *cmp_node.comparators]
            for i, op in enumerate(cmp_node.ops):
                kind = self._bound_kind(
                    operands[i], op, operands[i + 1], item_id, lo, hi
                )
                if kind is None:
                    return False
                if kind == "min":
                    restated_min = True
                else:
                    restated_max = True
        return restated_min or restated_max

    def _build_condition_constraint(
        self, kind: ConditionKind, predicate: str, item_id: str, condition_idx: int = 0
    ) -> tuple[BoolRef | None, set[str]]:
        """Build a Z3 constraint for one pre/postcondition AND track dependencies.

        ``kind`` is ``"precondition"`` or ``"postcondition"``: it labels the
        coverage gap (R7/R13) and the error log, and it decides how a read that
        raises on a skipped item lowers (``_lower_predicate``, #1775); the
        parse → extract deps → wire dependency graph → lower-to-Z3 →
        record-gap-on-None body is otherwise identical for both. Self-references are excluded from the
        dependency graph for both kinds: a precondition self-loop is invalid,
        and a postcondition validating its own item's outcome (``q1.outcome > 0``)
        is legitimate and not a dependency.

        Returns ``(constraint_or_None, item_dependencies)``; ``var:`` nodes are
        stripped from the returned dep set for backward compatibility.
        """
        _require_condition_kind(kind)
        tree = self._parsed(predicate, "eval")
        if tree is None:
            # ``unsafe_code`` reports a predicate that does not parse.
            return None, set()
        try:
            # Extract ALL dependencies (items AND variables)
            all_deps = self._extract_dependencies_from_ast(tree.body)

            # Add to dependency graph (excluding self-references)
            for dep in all_deps:
                if dep != item_id:  # Exclude self-reference
                    self.dependency_graph[item_id].add(dep)

            item_deps = {d for d in all_deps if not d.startswith("var:")}

            # A condition outside the verified grammar is left out whole, with
            # the construct named; it never reaches the lowering. One the
            # sandbox refuses never runs: ``unsafe_code`` alone reports it.
            construct = self._outside_grammar(predicate)
            if construct is not None:
                if not self._reported_unsafe(predicate):
                    self._record_coverage_gap(item_id, kind, condition_idx, [construct], outside_grammar=construct)
                return None, item_deps

            unfolded = self.condition_tree(predicate).body
            constraint = self._lower_predicate(unfolded, item_id, kind)

            # A condition left out for an unverified read is reported where its
            # exactness is decided, on the versions the walk gives it
            # (``_compile_conditions``).
            if constraint is None and not self._unverified_condition_reads(
                unfolded, item_id, own_submitted=kind == "postcondition"
            ):
                self._record_unlowered(item_id, kind, condition_idx, predicate)

            # Return only item dependencies for backward compatibility
            return constraint, item_deps
        except Exception as e:
            self.logger.error(f"Error building {kind} constraint for {item_id}: {type(e).__name__}")
            # A fault in the lowering is a skipped condition, never a silent
            # one, unless ``unsafe_code`` already reports the predicate.
            if not self._reported_unsafe(predicate):
                self._record_coverage_gap(item_id, kind, condition_idx, ["Error"])
            return None, set()

    def _build_precondition_constraint(
        self, predicate: str, item_id: str, condition_idx: int = 0
    ) -> tuple[BoolRef | None, set[str]]:
        """Build a Z3 precondition constraint (thin wrapper over
        ``_build_condition_constraint``)."""
        return self._build_condition_constraint("precondition", predicate, item_id, condition_idx)

    def _build_postcondition_constraint(
        self, predicate: str, item_id: str, condition_idx: int = 0
    ) -> tuple[BoolRef | None, set[str]]:
        """Build a Z3 postcondition constraint (thin wrapper over
        ``_build_condition_constraint``)."""
        return self._build_condition_constraint("postcondition", predicate, item_id, condition_idx)

    # ------------------------------------------------------------------
    # Helpers for matrix postcondition lowering
    # ------------------------------------------------------------------

    def _resolve_int_const(self, node: ast.AST, local_bindings: dict[str, int]) -> int | None:
        """Resolve an AST node to a Python int at build time.

        Accepts integer literals, names bound via ``local_bindings``, and the
        compile-time-known forms ``len(<item>.rows)`` / ``len(<item>.columns)``
        where ``<item>`` is a MatrixQuestion and ``len(<item>.questions)`` where
        it is a QuestionGroup in the questionnaire. Anything
        else (BinOp, arbitrary calls, runtime variables) returns ``None``.
        """
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, int)
            and not isinstance(node.value, bool)
        ):
            return node.value
        if isinstance(node, ast.Name) and node.id in local_bindings:
            return local_bindings[node.id]
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            inner = self._resolve_int_const(node.operand, local_bindings)
            if inner is None:
                return None
            return -inner if isinstance(node.op, ast.USub) else inner
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "len":
            # The declared lists ItemProxy exposes at runtime (#1782) only.
            argument = node.args[0] if len(node.args) == 1 else None
            if isinstance(argument, ast.Attribute) and isinstance(argument.value, ast.Name):
                return self.fold_lengths.get((argument.value.id, argument.attr))
        return None

    def _resolve_range_call(
        self, call_node: ast.AST, local_bindings: dict[str, int]
    ) -> range | None:
        """Resolve a ``range(...)`` call to a Python ``range`` object at build time.


        Returns ``None`` if the call shape is unsupported (e.g., 3-arg range
        with non-trivial step, non-resolvable bounds, BinOp on the start arg).
        """
        if not (
            isinstance(call_node, ast.Call)
            and isinstance(call_node.func, ast.Name)
            and call_node.func.id == "range"
        ):
            return None
        args = call_node.args
        if len(args) == 1:
            stop = self._resolve_int_const(args[0], local_bindings)
            if stop is None or stop < 0:
                return None
            return range(stop)
        if len(args) == 2:
            start = self._resolve_int_const(args[0], local_bindings)
            stop = self._resolve_int_const(args[1], local_bindings)
            if start is None or stop is None:
                return None
            return range(start, stop)
        return None

    def _lower_subscript(
        self, node: ast.Subscript, context: str, local_bindings: dict[str, int]
    ) -> ExprRef | None:
        """Lower a subscripted outcome read to the variable it names.

        - ``X.outcome[j][k]`` on a non-Range matrix → ``item_cells[X][(j, k)]``;
          ``j`` / ``k`` may be literals or comprehension loop variables.

        - ``qg.outcome[i]`` on a non-Range QuestionGroup → ``item_cells[qg][(i,)]``
          (#184), in a predicate only (``_group_cells``).

        A Range item never lowers here (#1755): its ends are named, so a Range
        read lowers through ``_lower_range_end`` from ``X.outcome.low``,
        ``X.outcome[j][k].low`` or ``qg.outcome[i].low``, and a positional read
        (``q.outcome[0]``) is a coverage gap like any other Range read the
        model does not hold. One-index reads of a matrix (a row slice only
        lowers inside a fold, via ``_unroll_list_arg``), two-index reads of a
        group, a scalar item and a Python variable return ``None`` too.
        """
        item_id, indices = self._outcome_subscript(node)
        if item_id is None or self._is_range_item(item_id):
            return None
        if self._is_question_group(item_id):
            cells = self._group_cells(item_id)
            if cells is None or len(indices) != 1:
                return None
            i = self._resolve_int_const(indices[0], local_bindings)
            return None if i is None else cells.get((i,))
        cells = self.item_cells.get(item_id)
        if cells is None or len(indices) != 2:
            return None
        j = self._resolve_int_const(indices[0], local_bindings)
        k = self._resolve_int_const(indices[1], local_bindings)
        if j is None or k is None or (j, k) not in cells:
            return None
        # The version current here (#2257, ``_answer_value``).
        return self._answer_value((item_id, (j, k)))

    def _is_question_group(self, item_id: str) -> bool:
        return item_id in self.question_groups

    def _group_cells(self, item_id: str) -> dict[tuple[int, ...], ExprRef] | None:
        """A QuestionGroup's answer cells, where a read of them may lower: in
        a predicate (``_lower_predicate``) and outside a Roster or capped
        Group. A codeBlock read stays unlowered: a sum over an unanswered
        slot raises and leaves its variable as it was, which the codeBlock
        None model places (``_CodeReads._read_answer_lists``, #2315). A scoped
        group has no cells per iteration or draw, so one canonical cell would
        tie answers the runtime keeps apart, and a group a codeBlock writes can
        hold any value between two conditions, which one cell per answer
        cannot (``_unlowered_group_reads``)."""
        if not self._lowering_predicate or self._is_scoped(item_id) or item_id in self._code_written_items():
            return None
        return self.item_cells.get(item_id)

    def _is_scoped(self, item_id: str) -> bool:
        item = self.state.get_item(item_id)
        return bool(item and (item.get("_roster_block_id") or item.get("_group_block_id")))

    def _answer_read(self, node: ast.AST) -> tuple[str, list[ast.expr]] | None:
        """``(item, index nodes)`` iff ``node`` is one answer read of an
        answer list: ``qg.outcome[i]`` of a QuestionGroup or ``m.outcome[r][c]``
        of a MatrixQuestion, or its ``.low`` / ``.high`` on a Range item (the
        whole read node, so a raise walks from it)."""
        if isinstance(node, ast.Attribute) and node.attr in _RANGE_ENDS:
            inner = node.value
            if not isinstance(inner, ast.Subscript):
                return None
            item_id, indices = self._outcome_subscript(inner)
            ok = item_id is not None and self._is_range_item(item_id)
        elif isinstance(node, ast.Subscript):
            item_id, indices = self._outcome_subscript(node)
            ok = item_id is not None and not self._is_range_item(item_id)
        else:
            return None
        if not ok:
            return None
        if self._is_question_group(item_id):
            return (item_id, indices) if len(indices) == 1 else None
        if item_id in self.matrices:
            return (item_id, indices) if len(indices) == 2 else None
        return None

    @staticmethod
    def _outcome_subscript(node: ast.Subscript) -> tuple[str | None, list[ast.expr]]:
        """``(X, [i, j, ...])`` for ``X.outcome[i][j]...``; ``(None, [])`` otherwise."""
        indices: list[ast.expr] = []
        base: ast.expr = node
        while isinstance(base, ast.Subscript):
            indices.append(base.slice)
            base = base.value
        indices.reverse()
        item_id = outcome_ref_name(base)
        return (item_id, indices) if item_id is not None else (None, [])

    def _lower_range_end(self, node: ast.Attribute) -> ExprRef | None:
        """Lower a named Range end to its variable (#1755, D89).

        - ``X.outcome.low`` / ``.high`` on a Range Question → ``item_pairs[X]``'s
          end (the current Roster iteration's or capped-Group presence's pair
          while those are emitted, since they swap ``item_pairs``).
        - ``m.outcome[j][k].low`` / ``.high`` on a Range matrix →
          ``item_cells[m][(j, k, end)]``, with literal ``j`` / ``k`` only: a fold
          over Range cells is not modelled and stays a coverage gap.
        - ``qg.outcome[i].low`` / ``.high`` on a Range QuestionGroup →
          ``item_cells[qg][(i, end)]`` (#184), with a literal ``i``, in a
          predicate only (``_group_cells``).

        Anything else (a non-Range item, another attribute) returns ``None``.
        """
        if node.attr not in _RANGE_ENDS:
            return None
        end = _RANGE_ENDS.index(node.attr)
        item_id = outcome_ref_name(node.value)
        if item_id is not None:
            # The version current here (#2257, ``_answer_value``).
            return self._answer_value(item_id)[end] if item_id in self.item_pairs else None
        if not isinstance(node.value, ast.Subscript):
            return None
        item_id, indices = self._outcome_subscript(node.value)
        if item_id is None or not self._is_range_item(item_id):
            return None
        if self._is_question_group(item_id):
            cells = self._group_cells(item_id)
            i = self._resolve_int_const(indices[0], {}) if len(indices) == 1 else None
            return None if cells is None or i is None else cells.get((i, end))
        if len(indices) != 2:
            return None
        cells = self.item_cells.get(item_id)
        if cells is None:
            return None
        j = self._resolve_int_const(indices[0], {})
        k = self._resolve_int_const(indices[1], {})
        return None if j is None or k is None else cells.get((j, k, end))

    def _unlowered_range_reads(self, tree: ast.AST) -> list[str]:
        """Range items the tree reads in a form the model does not represent.

        A Range outcome lowers only as ``X.outcome.low|high`` (Range Question)
        or ``X.outcome[j][k].low|high`` (Range matrix) with constant indices
        (#1755). Every other read of a Range item's outcome — bare ``X.outcome``
        compared as a number, a positional ``X.outcome[0]``, any Range
        QuestionGroup read, a whole Range cell, a fold over Range cells — has no
        variable to lower to. Naming those items lets a dropped condition's
        coverage gap say it was the Range read (R7, #1474), including a bare
        read, which carries no Subscript / Call node. A None test of a Range
        Question's answer lowers (``_lower_none_test``), so it is not named.
        """
        parents = self._build_parent_map(tree)
        none_tested = {id(operand) for operand in none_test_operands(tree)}
        found: list[str] = []
        # Asked about a condition, so a Range QuestionGroup end of the
        # lowerable shape is not named (``_group_cells``).
        outer, self._lowering_predicate = self._lowering_predicate, True
        try:
            for node in ast.walk(tree):
                item_id = outcome_ref_name(node)
                if item_id is None or not self._is_range_item(item_id) or item_id in found:
                    continue
                if id(node) in none_tested and self._answerable(item_id):
                    continue
                top, _ = self._subscript_top(node, parents)
                end = parents.get(top)
                lowered = (
                    isinstance(end, ast.Attribute)
                    and end.value is top
                    and self._lower_range_end(end) is not None
                )
                if not lowered:
                    found.append(item_id)
        finally:
            self._lowering_predicate = outer
        return found

    def _unlowered_group_reads(self, tree: ast.AST) -> list[str]:
        """QuestionGroups a condition reads in a form the model does not hold
        (#184): the whole list as a value (``qg.outcome == 1``; a None test is
        modelled), any read of a group inside a Roster or capped Group or
        written by a codeBlock, and a read with other than one index. A bare read carries no Subscript or Call node, so
        without this name the dropped condition would record no gap at all."""
        found: list[str] = []
        if not self.question_groups:
            return found
        parents = self._build_parent_map(tree)
        none_operands = {id(operand) for operand in none_test_operands(tree)}
        for node in ast.walk(tree):
            item_id = outcome_ref_name(node)
            if item_id is None or not self._is_question_group(item_id) or item_id in found:
                continue
            _, depth = self._subscript_top(node, parents)
            bare = depth == 0 and id(node) not in none_operands
            if self._is_scoped(item_id) or item_id in self._code_written_items() or bare or depth > 1:
                found.append(item_id)
        return found

    def _unlowered_matrix_reads(self, tree: ast.AST) -> list[str]:
        """MatrixQuestions a condition reads other than one cell at a time
        (#1781): the whole answer as a value (``m.outcome == 1``,
        ``if m.outcome:``; a None test is not a value read) and a whole row
        (``m.outcome[0] == 1``). The model holds a matrix as one variable per
        cell and nothing for the list or a row, and a bare read carries no
        Subscript or Call node, so without this name the dropped condition
        would record no gap at all. A Range matrix is named by
        ``_unlowered_range_reads`` instead."""
        found: list[str] = []
        if not self.matrices:
            return found
        parents = self._build_parent_map(tree)
        none_operands = {id(operand) for operand in none_test_operands(tree)}
        for node in ast.walk(tree):
            item_id = outcome_ref_name(node)
            if (
                item_id is None
                or item_id in found
                or item_id not in self.matrices
                or self._is_range_item(item_id)
            ):
                continue
            _, depth = self._subscript_top(node, parents)
            if depth != 2 and not (depth == 0 and id(node) in none_operands):
                found.append(item_id)
        return found

    @staticmethod
    def _subscript_top(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> tuple[ast.AST, int]:
        """``(the outermost Subscript over node, how many indices it takes)``:
        ``(m.outcome[0][1], 2)`` for the ``m.outcome`` inside it."""
        top, depth = node, 0
        while isinstance(parents.get(top), ast.Subscript) and parents[top].value is top:
            top, depth = parents[top], depth + 1
        return top, depth

    def _lower_call_value(
        self, node: ast.Call, context: str, local_bindings: dict[str, int]
    ) -> ExprRef | None:
        """The calls codeBlock code may hold as a number: ``sum(xs)``,
        ``int(x)``, ``abs(x)``. Text has no Int, so a call over a string
        literal does not lower."""
        if not isinstance(node.func, ast.Name):
            return None
        fname = node.func.id

        if fname == "sum" and len(node.args) == 1:
            xs = self._unroll_list_arg(node.args[0], context, local_bindings)
            if xs is None:
                return None
            if not xs:
                return IntVal(0, self.ctx)
            return Sum(*xs)

        if fname == "int" and len(node.args) == 1:
            # ``int(<comparison>)`` counts a condition (``int(a < 5) + int(b < 5)``):
            # a boolean-valued expression is no value, so it lowers in bool
            # context. Only one that is boolean in Python too: ``a or 1`` returns
            # an operand, and reading it as a truth value would change the gate.
            arg = self._ast_to_z3(node.args[0], context, local_bindings)
            if arg is None and _is_boolean_valued(node.args[0]):
                arg = self._ast_to_z3_bool(node.args[0], context, local_bindings)
            if arg is None:
                return None
            if isinstance(arg, BoolRef):
                return If(arg, IntVal(1, self.ctx), IntVal(0, self.ctx))
            return arg

        if fname == "abs" and len(node.args) == 1:
            arg = self._ast_to_z3(node.args[0], context, local_bindings)
            if arg is None:
                return None
            return If(arg >= 0, arg, -arg)

        # range(...) only makes sense as a comprehension generator iterable;
        # outside that it has no Z3 meaning.
        return None

    def _unroll_list_arg(
        self, node: ast.AST, context: str, local_bindings: dict[str, int]
    ) -> list[ExprRef] | None:
        """The Z3 expressions of the values a codeBlock's ``sum()`` adds: a list
        or tuple literal's, or those a list comprehension unrolls to. ``None``
        when one does not lower. A condition's folds never reach this: they
        are unfolded before it is judged (``condition_tree``)."""
        if isinstance(node, ast.ListComp):
            return self._unroll_comprehension(node, context, local_bindings)
        if not isinstance(node, (ast.List, ast.Tuple)):
            return None
        results: list[ExprRef] = []
        for element in node.elts:
            lowered = self._ast_to_z3(element, context, local_bindings)
            if lowered is None:
                return None
            results.append(lowered)
        return results

    def _unroll_comprehension(
        self, node: ast.ListComp, context: str, local_bindings: dict[str, int]
    ) -> list[ExprRef] | None:
        """One Z3 expression per step of a list comprehension whose every
        ``for`` binds a name over a ``range()`` known at build time
        (``_resolve_range_call``), with no ``if``: the form the code grammar
        admits (``_CodeJudge._comprehension``), which bounds the steps too. A
        comprehension left in a Roster's ``iterateOver`` is one that could not be
        unfolded, and is not lowered."""
        names: list[str] = []
        ranges: list[range] = []
        for generator in node.generators:
            values = self._resolve_range_call(generator.iter, local_bindings)
            if values is None or generator.ifs or not isinstance(generator.target, ast.Name):
                return None
            names.append(generator.target.id)
            ranges.append(values)
        results: list[ExprRef] = []
        for combination in itertools.product(*ranges):
            scope = {**local_bindings, **dict(zip(names, combination, strict=True))}
            lowered = self._ast_to_z3(node.elt, context, scope)
            if lowered is None:
                return None
            results.append(lowered)
        return results

    def _ast_to_z3(
        self, node: ast.AST, context: str, local_bindings: dict[str, int] | None = None
    ) -> ExprRef | None:
        """Convert AST node to Z3 expression.

        ``local_bindings`` carries comprehension loop-variable values during
        unrolling (e.g., ``{'j': 0, 'k': 1}``). Loop variables resolve to
        ``IntVal`` literals; they are checked BEFORE ``self.item_vars`` /
        ``version_map`` to avoid masking item names. ``local_bindings`` is
        scope-local — never written back to ``self.version_map``.
        """
        if local_bindings is None:
            local_bindings = {}
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool):
                return IntVal(1 if node.value else 0, self.ctx)
            elif isinstance(node.value, int):
                # Python refuses to write a longer one out (4,300 digits), as
                # ``IntVal`` needs; only a hexadecimal literal gets that long.
                return IntVal(node.value, self.ctx) if node.value.bit_length() <= _MAX_LITERAL_BITS else None
            # A string has no Int: what reads one does not lower.

        elif isinstance(node, ast.Name):
            # Comprehension loop variables shadow everything else.
            if node.id in local_bindings:
                return IntVal(local_bindings[node.id], self.ctx)
            return self._get_current_z3_var(node.id)

        elif isinstance(node, ast.Attribute):
            if node.attr in _RANGE_ENDS:
                return self._lower_range_end(node)
            if isinstance(node.value, ast.Name) and node.attr == "outcome":
                item_id = node.value.id
                if item_id in self.item_vars:
                    # The version current here (#2257): the submitted Int, or
                    # the last code-written one (``_answer_value``).
                    return self._answer_value(item_id)
                # Free text has no Int (``textarea_in_predicate``): a
                # condition leaf comparing it with whole numbers is decided in
                # ``_text_leaf`` (#2241), any other read leaves the condition
                # unlowered, and in a codeBlock what it computes is
                # unconstrained (#2003).
                if self._is_textarea(item_id):
                    return None
                # Matrix items: bare .outcome (no subscript) is unsupported.
                # Caller's WARNING-on-None machinery surfaces this to the author.
                if item_id in self.item_cells:
                    return None

        elif isinstance(node, ast.Subscript):
            # X.outcome[j][k]   →  item_cells[X][(j, k)] (non-Range matrix)
            # X.outcome[j]      →  None (one-level subscript on a matrix has no
            #                       scalar lowering; only fold-context unrolling
            #                       handles row-slice reads — see _unroll_list_arg)
            # arr[i] for non-matrix arr → None (no Python list semantics in Z3)
            return self._lower_subscript(node, context, local_bindings)

        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow):
            return self._lower_power(node, context)

        elif isinstance(node, ast.BinOp):
            # ``"a" - 1`` raises and ``"a" * 2`` is a string (#2048): an
            # operand holding text has no Int, so neither has the result.
            left = self._ast_to_z3(node.left, context, local_bindings)
            right = self._ast_to_z3(node.right, context, local_bindings)
            if left is not None and right is not None:
                if isinstance(node.op, ast.Add):
                    return left + right
                elif isinstance(node.op, ast.Sub):
                    return left - right
                elif isinstance(node.op, ast.Mult):
                    return left * right
                elif isinstance(node.op, (ast.FloorDiv, ast.Mod)) and _z3_division_agrees(
                    node.op, node.right
                ):
                    # Any other division, lowered, would prove a gate narrower
                    # than the one that runs (``_z3_division_agrees``, #1767).
                    return left / right if isinstance(node.op, ast.FloorDiv) else left % right
                elif isinstance(node.op, ast.BitAnd):
                    return self._lower_bit_and(node, left, right)

        elif isinstance(node, ast.UnaryOp):
            operand = self._ast_to_z3(node.operand, context, local_bindings)
            if operand is not None:
                if isinstance(node.op, ast.USub):
                    return -operand
                elif isinstance(node.op, ast.UAdd):
                    return operand

        elif isinstance(node, ast.IfExp):
            # Ternary operator: a if condition else b; the test is a truth
            # test. A branch holding text has no Int, so neither has the whole.
            test = self._ast_to_z3_bool(node.test, context, local_bindings)
            body = self._ast_to_z3(node.body, context, local_bindings)
            orelse = self._ast_to_z3(node.orelse, context, local_bindings)
            if test is not None and body is not None and orelse is not None:
                return If(test, body, orelse)

        elif isinstance(node, ast.Call):
            return self._lower_call_value(node, context, local_bindings)

        return None

    def _lower_power(self, node: ast.BinOp, context: str) -> ExprRef | None:
        """``2 ** n.outcome`` as one case per value ``n`` may answer
        (``_exponent_values``, #3090): the solver has no power it decides. The
        last value needs no test, since the answer's domain leaves no other.
        ``None`` for any other power, and for an answer some code stores into,
        which may be any number (a negative one makes a fraction)."""
        base, item_id = power_base(node.left), outcome_ref_name(node.right)
        values = self._exponent_values().get(item_id or "")
        if base is None or not values or item_id in self._code_written_items():
            return None
        exponent = self._ast_to_z3(node.right, context)
        if exponent is None:
            return None
        *others, last = values
        power = IntVal(base**last, self.ctx)
        for value in others:
            power = If(exponent == value, IntVal(base**value, self.ctx), power)
        return power

    def _lower_bit_and(self, node: ast.BinOp, left: ExprRef, right: ExprRef) -> ExprRef | None:
        """``x & K`` (``_masked``) when either operand is a non-negative integer
        literal ``K``, so the Checkbox mask idiom (``q.outcome & 32 > 0``) is
        exact; and ``a.outcome & b.outcome`` between two Checkbox answers
        (``_checkbox_overlap``). Any other ``&`` does not lower: other
        variables, or a negative mask, which parses as a unary minus rather
        than a literal (it would have infinitely many set bits)."""
        if (mask := _int_literal(node.right)) is not None and mask >= 0:
            return _masked(left, mask)
        if (mask := _int_literal(node.left)) is not None and mask >= 0:
            return _masked(right, mask)
        return self._checkbox_overlap(node, left, right)

    def _checkbox_overlap(self, node: ast.BinOp, left: ExprRef, right: ExprRef) -> ExprRef | None:
        """``a.outcome & b.outcome`` for two Checkbox answers: the options
        ticked in both, as the sum over the bits ``j`` both Checkboxes declare
        of ``2**j`` where each answer sets bit ``j``. A Checkbox's domain
        (``_domain_constraint_builders``) keeps every bit it does not declare
        clear, so no other bit can be set in both and the sum is exact. A
        Checkbox some code writes may hold any number, so the ``&`` with it does
        not lower."""
        owners = (outcome_ref_name(node.left), outcome_ref_name(node.right))
        masks = [self._checkbox_masks().get(owner) if owner is not None else None for owner in owners]
        if None in masks or any(owner in self._code_written_items() for owner in owners):
            return None
        shared = masks[0] & masks[1]  # type: ignore[operator]
        weights = [1 << j for j in range(shared.bit_length()) if shared >> j & 1]
        if not weights:
            return IntVal(0, self.ctx)
        return Sum(
            [If(And(_masked(left, w) != 0, _masked(right, w) != 0), IntVal(w, self.ctx), IntVal(0, self.ctx)) for w in weights]
        )

    def _checkbox_masks(self) -> dict[str, int]:
        """Each Checkbox item's declared bits (``controls.checkbox_mask``), read once."""
        if self._checkbox_mask_cache is None:
            # Imported here: ``askalot_qml.core`` imports the engine, which
            # imports this module.
            from askalot_qml.core.controls import checkbox_mask

            self._checkbox_mask_cache = {
                item.get("id"): checkbox_mask(item.get("input") or {})
                for item in self.state.get_all_items()
                if (item.get("input") or {}).get("control") == "Checkbox"
            }
        return self._checkbox_mask_cache

    def _ast_to_z3_bool(
        self, node: ast.AST, context: str, local_bindings: dict[str, int] | None = None
    ) -> BoolRef | None:
        """Convert AST node to Z3 boolean expression.

        ``local_bindings`` is the comprehension-loop substitution dict (see
        ``_ast_to_z3``).
        """
        if local_bindings is None:
            local_bindings = {}
        if isinstance(node, ast.Compare):
            none_test = self._lower_none_test(node)
            if none_test is None:
                none_test = self._lower_slot_none_test(node, local_bindings)
            if none_test is not None:
                return none_test

            # Support chained comparisons: a < b < c → (a < b) and (b < c)
            if len(node.ops) != len(node.comparators):
                return None
            clauses: list[BoolRef] = []
            lhs = self._ast_to_z3(node.left, context, local_bindings)
            if lhs is None:
                return None
            lhs_node = node.left
            for op, comp in zip(node.ops, node.comparators, strict=False):
                # In/NotIn need the raw AST comparator (list/tuple/set), not Z3 value
                if isinstance(op, (ast.In, ast.NotIn)):
                    if not isinstance(comp, (ast.List, ast.Tuple, ast.Set)) or not comp.elts:
                        return None
                    membership = self._lower_membership(lhs, lhs_node, comp.elts, context, local_bindings)
                    if membership is None:
                        return None
                    clauses.append(membership if isinstance(op, ast.In) else Not(membership))
                    # For chained comparisons after In/NotIn, lhs stays the same
                    continue

                rhs = self._ast_to_z3(comp, context, local_bindings)
                if rhs is None:
                    return None
                if isinstance(op, (ast.Eq, ast.NotEq)):
                    equal = self._skip_aware_equality(lhs == rhs, lhs_node, comp, local_bindings)
                    clauses.append(equal if isinstance(op, ast.Eq) else Not(equal))
                elif isinstance(op, ast.Lt):
                    clauses.append(lhs < rhs)
                elif isinstance(op, ast.LtE):
                    clauses.append(lhs <= rhs)
                elif isinstance(op, ast.Gt):
                    clauses.append(lhs > rhs)
                elif isinstance(op, ast.GtE):
                    clauses.append(lhs >= rhs)
                else:
                    # ast.Is / ast.IsNot outside a modelled None test
                    # (``_lower_none_test``): unsupported.
                    return None
                lhs, lhs_node = rhs, comp  # Next comparison uses current comparator as left
            return And(*clauses) if len(clauses) > 1 else clauses[0] if clauses else None

        elif isinstance(node, ast.BoolOp):
            # All operands or nothing (#1164). Dropping an unlowerable operand
            # would verify a different predicate: a dropped ``and`` operand
            # widens the gate (an item reads as reachable where it is not), a
            # dropped ``or`` operand narrows it (a reachable item can classify
            # NEVER and block publication), and a ``not`` over either inverts
            # the error. ``None`` for the whole gate is what the caller already
            # reports as a coverage gap and leaves to runtime enforcement.
            clauses = [self._ast_to_z3_bool(v, context, local_bindings) for v in node.values]
            if any(c is None for c in clauses):
                return None
            if isinstance(node.op, ast.And):
                return And(*clauses)
            if isinstance(node.op, ast.Or):
                return Or(*clauses)

        elif isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.Not):
                operand = self._ast_to_z3_bool(node.operand, context, local_bindings)
                return Not(operand) if operand is not None else None

        elif isinstance(node, ast.Constant):
            if isinstance(node.value, bool):
                return BoolVal(node.value, self.ctx)

        # Try to interpret as expression and check truthiness
        expr = self._ast_to_z3(node, context, local_bindings)
        if expr is not None:
            if isinstance(expr, BoolRef):
                return expr
            # Non-zero is true; a skipped item's None is false (#1769).
            truthy = expr != 0
            skipped = self._skipped_operand(node, local_bindings)
            return truthy if skipped is None else And(Not(skipped), truthy)

        return None

    def _parsed(self, source: str, mode: str) -> ast.AST | None:
        """``source`` parsed once per builder, so every reading of one unit
        meets the same nodes; ``None`` when it does not parse (``unsafe_code``
        reports that)."""
        key = (source, mode)
        if key not in self._parse_cache:
            try:
                self._parse_cache[key] = ast.parse(source, mode=mode)
            except SyntaxError:
                self._parse_cache[key] = None
        return self._parse_cache[key]

    @property
    def fold_lengths(self) -> dict[tuple[str, str], int]:
        """The declared list lengths a condition's ``range(len(m.rows))`` may name."""
        if self._fold_lengths is None:
            self._fold_lengths = declared_lengths(self.state.get_all_items())
        return self._fold_lengths

    def condition_tree(self, predicate: str) -> ast.AST | None:
        """``predicate`` as it is judged and lowered: with its folds unfolded
        (``predicate_ast.parse_condition``), the tree the interview evaluates.
        Parsed once per builder, like ``_parsed``, which gives the condition as
        written: enough for what it reads, and what a scan of its names needs."""
        if predicate not in self._conditions:
            try:
                self._conditions[predicate] = parse_condition(predicate, self.fold_lengths)
            except SyntaxError:
                self._conditions[predicate] = None
        condition = self._conditions[predicate]
        return None if condition is None else condition.tree

    def _outside_grammar(self, predicate: str) -> str | None:
        """The first construct of ``predicate``, its folds unfolded, outside
        the verified condition grammar (``grammar.outside_grammar``), or
        ``None``. A condition outside it is never lowered: it is left out of
        every formula whole and reported as a skipped condition naming the
        construct (``_build_condition_constraint``)."""
        if predicate not in self._grammar_verdicts:
            tree = self.condition_tree(predicate)
            items, textareas, checkboxes, ranges, _ = self._grammar_item_kinds()
            if tree is None:
                verdict = None
            elif self._conditions[predicate].too_long:
                verdict = FOLD_TOO_LONG
            else:
                verdict = outside_grammar(
                    tree,
                    items=items,
                    textareas=textareas,
                    checkboxes=checkboxes,
                    ranges=ranges,
                    exponents=self._exponent_values(),
                )
            self._grammar_verdicts[predicate] = verdict
        return self._grammar_verdicts[predicate]

    def _grammar_item_kinds(
        self,
    ) -> tuple[frozenset[str], frozenset[str], frozenset[str], frozenset[str], dict[str, int]]:
        """What the grammars are given of the questionnaire's items: every
        id, the Textarea, Checkbox and Range ones, and for each item whose
        answer is a list how many indices reach one answer of it (a
        QuestionGroup's 1, a MatrixQuestion's 2). Read off the questionnaire
        alone, once."""
        if self._grammar_kinds is None:
            entries = [item for item in self.state.get_all_items() if item.get("id")]
            controls = {item["id"]: (item.get("input") or {}).get("control") for item in entries}
            depths = {"QuestionGroup": 1, "MatrixQuestion": 2}
            self._grammar_kinds = (
                frozenset(controls),
                *(
                    frozenset(i for i, c in controls.items() if c == control)
                    for control in ("Textarea", "Checkbox", "Range")
                ),
                {item["id"]: depths[item.get("kind")] for item in entries if item.get("kind") in depths},
            )
        return self._grammar_kinds

    def _exponent_values(self) -> dict[str, tuple[int, ...]]:
        """The items a power may be raised to, each with the values its answer
        takes (``grammar.exponent_values``). Read off the questionnaire alone,
        once."""
        if self._exponents is None:
            self._exponents = {
                item["id"]: values
                for item in self.state.get_all_items()
                if item.get("id") and (values := exponent_values(item))
            }
        return self._exponents

    def _reported_unsafe(self, predicate: str) -> bool:
        """Whether ``unsafe_code`` reports ``predicate`` (it does not parse,
        or the sandbox refuses it), so a fault lowering it is reported there,
        once, and not again as a skipped condition."""
        if self._runner is None:
            # Imported here: ``askalot_qml.core`` imports the engine, which
            # imports this module.
            from askalot_qml.core.python_runner import PythonRunner

            self._runner = PythonRunner()
        return bool(self._runner.validate_expr(predicate))

    def _lower_membership(
        self,
        lhs: ExprRef,
        lhs_node: ast.AST,
        elts: list[ast.expr] | tuple[ast.expr, ...],
        context: str,
        local_bindings: dict[str, int],
    ) -> BoolRef | None:
        """``lhs in [elts]`` as ``==`` against each member, skip-aware
        (``_skip_aware_equality``); ``None`` when a member does not lower,
        since dropping it would narrow ``in`` and widen ``not in`` (#1164)."""
        parts = []
        for elt in elts:
            value = self._ast_to_z3(elt, context, local_bindings)
            if value is None:
                return None
            parts.append(self._skip_aware_equality(lhs == value, lhs_node, elt, local_bindings))
        # ``in`` an empty list is False; a bare ``Or()`` would be built in Z3's
        # default context, not this build's.
        return Or(*parts) if parts else BoolVal(False, self.ctx)

    def _skipped_operand(self, node: ast.AST, local_bindings: dict[str, int] | None = None) -> BoolRef | None:
        """The Bool under which ``node`` reads ``None``, iff it is ``Y.outcome``
        for an item the predicate being lowered models as possibly skipped
        (#1769), or a QuestionGroup answer or matrix cell read in a position
        that does not raise on an unanswered slot (#184, #1780)."""
        if id(node) in self._predicate_slot_safe:
            return self._slot_of(node, local_bindings or {})
        item_id = outcome_ref_name(node)
        if item_id is None or id(node) in self._predicate_held:
            return None
        return self._predicate_skipped.get(item_id)

    def _skip_aware_equality(
        self, equal: BoolRef, left: ast.AST, right: ast.AST, local_bindings: dict[str, int] | None = None
    ) -> BoolRef:
        """``left == right`` as Python answers it when either side may be a
        skipped item's ``None`` (#1769): ``None == None`` is True, and ``None``
        equals no number."""
        left_skipped = self._skipped_operand(left, local_bindings)
        right_skipped = self._skipped_operand(right, local_bindings)
        if left_skipped is None and right_skipped is None:
            return equal
        if left_skipped is None or right_skipped is None:
            skipped = left_skipped if right_skipped is None else right_skipped
            return And(Not(skipped), equal)
        return Or(
            And(left_skipped, right_skipped),
            And(Not(left_skipped), Not(right_skipped), equal),
        )

    def _skippable_reads(
        self, tree: ast.AST, context: str
    ) -> tuple[set[str], list[tuple[str, ast.AST]], dict[ast.AST, ast.AST]]:
        """``(items read where Python sees their None, (item, node) of each
        read that raises on it, the tree's parent map)``, #1769 / #1775.

        An item asked under a precondition, or drawn into a Roster iteration or
        a capped Group, reads ``None`` once it was not asked. Python answers
        ``None == c``, ``!= c``, ``in``, ``not in`` and truthiness without
        raising (``q.outcome != 1`` holds for everyone who skipped ``q``, and
        an ``==`` / ``!=`` chain likewise), and raises on an ordering or
        arithmetic read (``None > 1``). Both
        kinds are modelled with the item's skip choice (``_skipped_choice``):
        the first in the comparison itself, the second as the raise of the
        leaf that holds it (``_place_raises``, ``_leaf_raise``).

        Not modelled: the predicate's own item (it is being asked), an item the
        predicate None-guards (``_lower_none_test`` models it), and anything
        without a scalar variable.
        """
        parents = self._build_parent_map(tree)
        none_operands = {id(operand) for operand in none_test_operands(tree)}
        safe: set[str] = set()
        raising: list[tuple[str, ast.AST]] = []
        for node in ast.walk(tree):
            item_id = outcome_ref_name(node)
            if item_id is None or id(node) in none_operands or not self._may_be_skipped(item_id, context):
                continue
            if self._none_safe_read(node, parents):
                safe.add(item_id)
            else:
                raising.append((item_id, node))
        return safe, raising, parents

    def _unbound_reads(
        self, tree: ast.AST, context: str, parents: dict[ast.AST, ast.AST], choices: dict[str, BoolRef]
    ) -> list[tuple[str, ast.AST]]:
        """The reads of a condition that raise because the variable may be
        unbound, #2258, with their choices added to ``choices``.

        A variable that may be unbound where ``context``'s conditions run
        (``_may_be_unbound``) raises ``NameError`` at any read. The raise
        then follows the condition kind (a precondition is False, a
        postcondition waived) through the same placement as an item's
        (``_place_raises``), under one free choice per variable and predicate
        (keyed ``!v``), since nothing in the model says when it holds. A
        variable that may hold ``None`` or text needs no raise here: its
        version is unverified, and a condition reading one is left out whole
        (``_unverified_condition_reads``)."""
        unbound_reads: list[tuple[str, ast.AST]] = []
        if not self._predicate_reads_variables:
            return unbound_reads
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)):
                continue
            name = node.id
            if _bound_in_scope(node, parents) or name in self.item_details or name in _sandbox_names():
                continue
            if self._may_be_unbound(name, context):
                unbound_reads.append((f"!{name}", node))
                choices.setdefault(f"!{name}", self._variable_raise_choice("unbound", name))
        return unbound_reads

    def _variable_raise_choice(self, kind: str, name: str) -> BoolRef:
        """A fresh choice of a condition's variable read raising (#2258)."""

        def mint() -> BoolRef:
            self._variable_raise_count += 1
            # ``@`` cannot occur in an item id, so no item or variable shares the name.
            return Bool(f"{kind}@{name}#{self._variable_raise_count}", self.ctx)

        return self._mint(mint)

    def _may_be_unbound(self, name: str, context: str) -> bool:
        """Whether variable ``name`` may be unbound where ``context``'s
        conditions run (#2258): codeInit does not bind it from the start
        (``always_bound``) and no version an assignment that certainly runs
        made (``_binds_for_certain``) comes from codeInit or from an item the
        walk asks before ``context`` (after the build; during it, one lowered
        so far). Code that deletes it may unbind it anywhere."""
        if name in self._deleted_names():
            return True
        if name in self._bound_from_the_start():
            return False
        position = self._navigation_index() if self._built else None
        here = position.get(context) if position is not None else None
        for version, writer in self.version_history.get(name, []):
            if (name, version) not in self._binding_versions or writer == context:
                continue
            if writer == "__init__" or position is None or (here is not None and position.get(writer, here) < here):
                return False
        return True

    def _bound_from_the_start(self) -> frozenset[str]:
        """The names codeInit binds before any condition runs (``_may_be_unbound``):
        its leading top-level assignments of literals, or of a name already
        bound, which cannot raise. Read once."""
        if self._init_bound is None:
            bound: set[str] = set()

            def safe(value: ast.AST) -> bool:
                if isinstance(value, ast.Name):
                    return value.id in bound
                if isinstance(value, (ast.List, ast.Tuple, ast.Set)):
                    return all(safe(elt) for elt in value.elts)
                try:
                    ast.literal_eval(value)
                except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
                    return False
                return True

            init = self._parsed(self.state.get_code_init() or "", "exec")
            for statement in getattr(init, "body", []):
                targets = statement.targets if isinstance(statement, ast.Assign) else [getattr(statement, "target", None)]
                value = getattr(statement, "value", None)
                if (
                    not isinstance(statement, (ast.Assign, ast.AnnAssign))
                    or value is None
                    or not all(isinstance(t, ast.Name) for t in targets)
                    or not safe(value)
                ):
                    break
                bound.update(t.id for t in targets)  # type: ignore[union-attr]
            self._init_bound = frozenset(bound)
        return self._init_bound

    def _deleted_names(self) -> frozenset[str]:
        """The names some code deletes (``del x``)."""
        if self._deleted is None:
            deleted: set[str] = set()
            for code in [self.state.get_code_init() or ""] + [
                item.get("codeBlock") or "" for item in self.state.get_all_items()
            ]:
                tree = self._parsed(code, "exec")
                if tree is not None:
                    deleted.update(
                        n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Del)
                    )
            self._deleted = frozenset(deleted)
        return self._deleted

    def _non_number_variables(self) -> tuple[frozenset[str], frozenset[str]]:
        """``(variables some store may leave None, variables some store may
        leave holding anything else that is no whole number)``, by name, read
        off codeInit and every codeBlock once.

        A whole number is what the allow-list of ``_value_kind`` says is one;
        every other stored value counts against the name: text, a list, an
        item, a call the list does not name, a subscript, a loop or
        ``with`` target, an unpacking the two sides do not pair, a function
        or class definition. A store into what the variable holds (``arr[0] =
        v``, an attribute of an alias) says it is a container or an object.
        An augmented assignment never yields ``None`` (it raises on one and
        keeps the old value) but yields text from text (``v *= "x"``).
        codeInit runs before any answer, so a codeInit value reading one is
        taken as ``None``.

        A codeBlock reads such a variable as one whose ordering or arithmetic
        read may raise and stop the block (``_CodeReads._read_variables``).
        A condition does not ask here: it reads the version, and one that is
        no verified whole number leaves the condition out
        (``_unverified_condition_reads``)."""
        if self._non_numbers is not None:
            return self._non_numbers
        # (name, stored value or None for "no whole number", how it is stored)
        stores: list[tuple[str, ast.AST | None, str]] = []

        def bind(target: ast.AST, value: ast.AST | None, how: str) -> None:
            if isinstance(target, ast.Name):
                stores.append((target.id, value, how))
            elif (
                isinstance(target, (ast.Tuple, ast.List))
                and isinstance(value, (ast.Tuple, ast.List))
                and len(target.elts) == len(value.elts)
                and not any(isinstance(part, ast.Starred) for part in (*target.elts, *value.elts))
            ):
                for part, element in zip(target.elts, value.elts, strict=True):
                    bind(part, element, how)
            elif isinstance(target, (ast.Tuple, ast.List, ast.Starred)):
                for part in ast.walk(target):
                    if isinstance(part, ast.Name) and isinstance(part.ctx, ast.Store):
                        stores.append((part.id, None, how))
            else:
                # A store into what a variable holds: a container or an object.
                base = target
                while isinstance(base, (ast.Subscript, ast.Attribute)):
                    base = base.value
                if isinstance(base, ast.Name) and base.id not in self.item_details:
                    stores.append((base.id, None, how))

        for index, code in enumerate([self.state.get_code_init() or ""] + [
            item.get("codeBlock") or "" for item in self.state.get_all_items()
        ]):
            tree = self._parsed(code, "exec")
            if tree is None:
                continue
            for node in ast.walk(tree):
                if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                    how = "init" if index == 0 and outcome_reads(node.value) else "plain"
                    for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                        bind(target, node.value, how)
                elif isinstance(node, ast.AugAssign):
                    bind(node.target, node.value, "augmented" if isinstance(node.target, ast.Name) else "plain")
                elif isinstance(node, ast.NamedExpr):
                    bind(node.target, node.value, "plain")
                elif isinstance(node, (ast.For, ast.AsyncFor)):
                    # ``for i in range(n)`` binds whole numbers, a loop over a
                    # literal list its members; any other iterable is not judged.
                    if isinstance(node.iter, ast.Call) and _is_call_to(node.iter, ("range",)):
                        continue
                    members = node.iter.elts if isinstance(node.iter, (ast.List, ast.Tuple)) else [None]
                    for member in members:
                        bind(node.target, member, "plain")
                elif isinstance(node, (ast.With, ast.AsyncWith)):
                    for with_item in node.items:
                        if with_item.optional_vars is not None:
                            bind(with_item.optional_vars, None, "plain")
                elif isinstance(node, ast.ExceptHandler) and node.name:
                    stores.append((node.name, None, "plain"))
                elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
                    stores.append((node.name, None, "plain"))
                elif isinstance(node, ast.MatchMapping) and node.rest:
                    stores.append((node.rest, None, "plain"))
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    stores.append((node.name, None, "plain"))
                elif isinstance(node, (ast.Import, ast.ImportFrom)):
                    stores.extend((alias.asname or alias.name.split(".")[0], None, "plain") for alias in node.names)
        self._variable_stores = stores
        self._non_numbers = self._judge_stores(stores, frozenset(), frozenset(), blank=False)
        return self._non_numbers

    def _blank_non_number_variables(self) -> tuple[frozenset[str], frozenset[str]]:
        """``_non_number_variables`` with a blank answer counted as ``None``
        (``_value_kind(blank=True)``, #2562), grown from it (counting blanks
        only adds names); computed on first use, by ``_note_pre_store``."""
        if self._blank_non_numbers is None:
            nones, others = self._non_number_variables()
            self._blank_non_numbers = self._judge_stores(self._variable_stores, nones, others, blank=True)
        return self._blank_non_numbers

    def _copied_none_variables(self) -> frozenset[str]:
        """The variables only a copied blank or never-answered answer may
        leave ``None``: ``_blank_non_number_variables`` less
        ``_non_number_variables`` (#2772), computed once."""
        if self._copied_nones is None:
            self._copied_nones = self._blank_non_number_variables()[0] - self._non_number_variables()[0]
        return self._copied_nones

    def _answer_derived_nones(self) -> frozenset[str]:
        """The variables ``_non_number_variables`` finds may be ``None`` only
        because a skipped or code-written answer may be (#2818): those it no
        longer finds with every scalar answer read as a whole number. A
        block reads one under a mark of its own unless it copies an answer
        into it before any read (``_CodeReads._carry_copied_nones``); one
        ``None`` comes into from
        anything but an answer (``n = None``) stays the unverified-value
        report's. Computed once."""
        if self._answer_nones is None:
            nones, others = self._non_number_variables()
            unanswered, _ = self._judge_stores(self._variable_stores, frozenset(), frozenset(), blank=False, answered=True)
            self._answer_nones = frozenset(nones - unanswered - others)
        return self._answer_nones

    def _judge_stores(
        self,
        stores: list[tuple[str, ast.AST | None, str]],
        seed_nones: frozenset[str],
        seed_others: frozenset[str],
        *,
        blank: bool,
        answered: bool = False,
    ) -> tuple[frozenset[str], frozenset[str]]:
        """``_non_number_variables``'s fixpoint over ``stores``: the seed
        sets, grown until no store adds a name; with ``answered``, every
        scalar answer is read as a whole number (``_answer_derived_nones``)."""
        nones, others = set(seed_nones), set(seed_others)
        changed = True
        while changed:
            changed = False
            for name, value, how in stores:
                if name in others:
                    continue
                kind = _NO_NUMBER if value is None else self._value_kind(value, nones, others, blank=blank, answered=answered)
                if how == "augmented":
                    kind = _NO_NUMBER if kind == _NO_NUMBER else _NUMBER
                elif how == "init" and not (answered and outcome_reads(value)):
                    # codeInit runs before any answer, so a value reading one
                    # is ``None`` there; with ``answered`` that None is the
                    # answer's (``_answer_derived_nones``).
                    kind = max(kind, _MAYBE_NONE)
                held = others if kind == _NO_NUMBER else nones if kind == _MAYBE_NONE else None
                if held is not None and name not in held:
                    held.add(name)
                    changed = True
        return frozenset(nones), frozenset(others)

    def _value_kind(
        self, node: ast.AST, nones: Collection[str], others: Collection[str], *, blank: bool = False, answered: bool = False
    ) -> int:
        """What a stored value may be, given the variables already known to
        hold ``None`` (``nones``) or something else that is no whole number
        (``others``): ``_NUMBER``, ``_MAYBE_NONE`` or ``_NO_NUMBER``.

        The whole numbers are an allow-list: an int or bool literal; a
        variable outside both sets; a scalar answer no code leaves unverified
        (``None`` too when it may be skipped or is code-written), one answer
        of a QuestionGroup or one cell of a matrix (or ``None``), a Range
        end; a comparison and ``not`` (a truth value); arithmetic over those
        (it raises on ``None``, so it never yields one, and yields text from
        text: ``s * 2``); a ternary, ``and`` / ``or`` and a walrus over them;
        the numeric builtins (``_NUMERIC_CALLS``), ``min`` / ``max`` over
        them, and the sandbox's ``math`` members and ``random.randint`` /
        ``randrange``. Anything else is no whole number: a string, a list, a
        dict, an item's own name, a sandbox name no code assigns (a function),
        any other call, subscript or attribute.

        ``blank`` counts every scalar answer as possibly ``None`` too (a
        Question may be submitted blank, a Comment is never answered), which a store of the value
        into another item's answer needs (``_note_pre_store``, #2562). The
        variable judgement for a block's reads leaves it off: the copying
        block's own reads model the blank (``_CodeReads._read_none_vars``);
        another block's read of such a variable is #2772."""

        def kind(part: ast.AST) -> int:
            return self._value_kind(part, nones, others, blank=blank, answered=answered)

        if isinstance(node, ast.Constant):
            if node.value is None:
                return _MAYBE_NONE
            return _NUMBER if isinstance(node.value, int) else _NO_NUMBER
        if isinstance(node, ast.Name):
            if node.id in others or node.id in self.item_details:
                return _NO_NUMBER
            if node.id in nones:
                return _MAYBE_NONE
            return _NO_NUMBER if node.id in _sandbox_names() and node.id not in self._assigned_names() else _NUMBER
        if isinstance(node, ast.Compare) or (isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not)):
            return _NUMBER
        if isinstance(node, ast.BinOp):
            return _NO_NUMBER if _NO_NUMBER in (kind(node.left), kind(node.right)) else _NUMBER
        if isinstance(node, ast.UnaryOp):
            return _NO_NUMBER if kind(node.operand) == _NO_NUMBER else _NUMBER
        if isinstance(node, ast.IfExp):
            return max(kind(node.body), kind(node.orelse))
        if isinstance(node, ast.BoolOp):
            return max(kind(value) for value in node.values)
        if isinstance(node, ast.NamedExpr):
            return kind(node.value)
        if isinstance(node, (ast.Attribute, ast.Subscript)):
            return self._answer_kind(node, blank=blank, answered=answered)
        if isinstance(node, ast.Call) and not node.keywords:
            func = node.func
            if isinstance(func, ast.Name) and func.id not in self._assigned_names():
                if func.id in _NUMERIC_CALLS:
                    # ``sum(xs, [])`` joins lists.
                    return _NUMBER if func.id != "sum" or len(node.args) == 1 else _NO_NUMBER
                if func.id in ("min", "max") and node.args:
                    args = [e for a in node.args for e in (a.elts if isinstance(a, (ast.List, ast.Tuple)) else [a])]
                    return max((kind(argument) for argument in args), default=_NO_NUMBER)
            if (
                isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id not in self._assigned_names()
                and (func.value.id == "math" or (func.value.id == "random" and func.attr in ("randint", "randrange")))
            ):
                return _NUMBER
        return _NO_NUMBER

    def _answer_kind(self, node: ast.Attribute | ast.Subscript, *, blank: bool = False, answered: bool = False) -> int:
        """``_value_kind`` of an attribute or subscript read: a number, or
        ``None``, only for an answer the model holds as one, that no code
        leaves unverified (``_unverified_answers``); with ``blank``, every
        scalar answer may be ``None`` too."""
        owner = outcome_ref_name(node)
        if owner is not None:
            # A scalar answer; a Textarea's is text, a matrix's, a
            # QuestionGroup's or a Range's a list.
            if owner not in self.item_vars or owner in self._unverified_answers:
                return _NO_NUMBER
            details = self.item_details.get(owner, {})
            skippable = details.get("preconditions") or self._is_scoped(owner) or owner in self._code_written_items()
            # To a store (``blank``) every scalar answer may be ``None``: a
            # Question submitted blank, a Comment's never answered. With
            # ``answered`` none is (``_answer_derived_nones``).
            if answered:
                return _NUMBER
            return _MAYBE_NONE if skippable or blank else _NUMBER
        if isinstance(node, ast.Attribute) and node.attr in _RANGE_ENDS:
            owner = outcome_ref_name(node.value)
            if owner is None and (found := self._answer_read(node)) is not None:
                owner = found[0]
            # ``None.low`` raises, so an end is never ``None``.
            if owner is not None and self._is_range_item(owner) and owner not in self._unverified_answers:
                return _NUMBER
        elif isinstance(node, ast.Subscript) and (found := self._answer_read(node)) is not None:
            return _NO_NUMBER if found[0] in self._unverified_answers else _MAYBE_NONE
        return _NO_NUMBER

    def _place_raises(
        self,
        raising: list[tuple[str, ast.AST]],
        list_raising: list[tuple[str, ast.AST]],
        slot_reads: list[ast.AST],
        choices: dict[str, BoolRef],
        parents: dict[ast.AST, ast.AST],
        context: str,
    ) -> tuple[dict[int, list[_PlacedRaise]], set[int], list[tuple[str | None, ast.AST]]]:
        """``(the raise each condition leaf certainly makes, the ids of the
        slot reads placed, the reads whose raise cannot be placed)``, #1775 / #1779.

        A raising read is placed on the leaf the runtime evaluates it in
        (``_raise_site``), with the operand of the comparison that holds it and
        whether evaluating that operand raises (arithmetic, a subscript of a
        skipped QuestionGroup or matrix, a Range end) or only an ordering on it does (a bare
        ``None``): a ``_PlacedRaise``, which ``_leaf_raise`` turns into the leaf's raise, so the
        two-sided lowering (``_Outcome``) is exact wherever the leaf sits. A
        chained comparison holding ``in`` / ``is`` is not placed (it evaluates
        its clauses the way ``_ast_to_z3_bool`` does not split), nor is a slot
        read whose index does not resolve, nor a read with no such leaf
        (through a call, a container, a ternary, a comprehension), which may
        not raise, or not there.

        Every raise of a condition inside the verified grammar (``grammar.py``)
        that lowers is placed: what lowers as a value is a read, a literal,
        arithmetic, a subscript or a Range end (a comparison or a junction is
        no value there, ``grammar._Judge._number``), so a read reaches its
        leaf through those alone (``_raise_site``), a comparison that lowers
        as a condition has only junctions above it, the grammar admits a chain
        of ``==``, ``!=`` and orderings only, and every index is a literal.
        Only a codeBlock ``if`` test, which that grammar does not judge, can
        lower with a raise unplaced (``_lower_predicate``).
        """
        by_leaf: dict[int, tuple[ast.AST, list[tuple[str | None, ast.AST, int | None, bool, BoolRef]]]] = {}
        unplaced: list[tuple[str | None, ast.AST]] = []
        reads = [
            *((key, node, False) for key, node in raising),
            *((key, node, True) for key, node in list_raising),
            # A Range end (``None.low``) raises whatever the operator.
            *((None, node, self._is_range_item(self._answer_read(node)[0])) for node in slot_reads),
        ]
        for key, node, whole_list in reads:
            site = self._raise_site(node, parents)
            choice = choices[key] if key is not None else self._slot_of(node, {})
            if site is None or choice is None:
                unplaced.append((key, node))
                continue
            leaf, operand, evaluated = site
            by_leaf.setdefault(id(leaf), (leaf, []))[1].append((key, node, operand, evaluated or whole_list, choice))
        placed: dict[int, list[_PlacedRaise]] = {}
        placed_slots: set[int] = set()
        allowed = (ast.Eq, ast.NotEq, *_ORDERING_OPS)
        for leaf_id, (leaf, entries) in by_leaf.items():
            if isinstance(leaf, ast.Compare) and len(leaf.ops) > 1 and not all(isinstance(op, allowed) for op in leaf.ops):
                unplaced.extend((key, node) for key, node, *_ in entries)
                continue
            placed[leaf_id] = [
                (operand, evaluated, choice, (key or self._answer_read(node)[0]) == context)
                for key, node, operand, evaluated, choice in entries
            ]
            placed_slots |= {id(node) for key, node, *_ in entries if key is None}
        return placed, placed_slots, unplaced

    @staticmethod
    def _condition_leaf(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> ast.AST:
        """The condition leaf ``node`` sits in: the outermost ancestor-or-self
        that is not an ``and`` / ``or`` / ``not`` and has only those above it,
        the leaf ``FlowProcessor._parse_condition`` splits off and
        ``_lower_kleene`` lowers whole. A junction inside a call, a list or a
        ternary belongs to that call's leaf."""
        path = [node]
        while (parent := parents.get(path[-1])) is not None:
            path.append(parent)
        for candidate in reversed(path):
            if not (
                isinstance(candidate, ast.BoolOp)
                or (isinstance(candidate, ast.UnaryOp) and isinstance(candidate.op, ast.Not))
            ):
                return candidate
        return node

    @classmethod
    def _raise_site(cls, node: ast.AST, parents: dict[ast.AST, ast.AST]) -> tuple[ast.AST, int | None, bool] | None:
        """Where a raising read raises, if certainly there: ``(leaf, operand
        index of the comparison it is, or None for a truth-tested leaf,
        whether evaluating the operand raises)``. The read must reach the leaf
        through what raises on ``None`` alone (arithmetic, ``None[i]``,
        ``None.low``), and the leaf must be one the runtime splits the
        condition into (``_parse_condition``: only ``and`` / ``or`` / ``not``
        above it)."""
        child, parent = node, parents.get(node)
        while (
            isinstance(parent, (ast.BinOp, ast.Attribute))
            or (isinstance(parent, ast.UnaryOp) and not isinstance(parent.op, ast.Not))
            or (isinstance(parent, ast.Subscript) and parent.value is child)
        ):
            child, parent = parent, parents.get(parent)
        if isinstance(parent, ast.Compare):
            leaf: ast.AST = parent
            operands = [parent.left, *parent.comparators]
            operand = next((i for i, o in enumerate(operands) if o is child), None)
            if operand is None:
                return None
        elif parent is None or isinstance(parent, (ast.BoolOp, ast.UnaryOp)):
            leaf, operand = child, None
        else:
            return None
        if cls._condition_leaf(leaf, parents) is not leaf:
            return None
        return leaf, operand, child is not node or operand is None

    def _leaf_raise(
        self, leaf: ast.AST, reads: list[_PlacedRaise], context: str
    ) -> BoolRef | None:
        """When ``leaf`` raises, Python's way (``_place_raises``); ``None``
        when a clause of its chain does not lower.

        A truth-tested leaf raises on any read in it. A comparison ``o0 op0
        o1 op1 o2 …`` evaluates ``o0``, ``o1``, compares, and only while each
        clause holds evaluates the next operand and the next clause, so a read
        raises once the clauses before it hold: evaluating its operand
        (arithmetic, a skipped list's subscript), or a bare ``None`` meeting
        an ordering clause (``1 == None < 5`` stops at ``1 == None``)."""
        if not isinstance(leaf, ast.Compare):
            return self._disjoin([choice for _, _, choice, _ in reads])
        operands = [leaf.left, *leaf.comparators]
        on_evaluation: list[list[BoolRef]] = [[] for _ in operands]
        on_ordering: list[list[BoolRef]] = [[] for _ in operands]
        for operand, evaluated, choice, _ in reads:
            (on_evaluation if evaluated else on_ordering)[operand].append(choice)
        steps: list[BoolRef] = []
        reached: list[BoolRef] = []
        for i, op in enumerate(leaf.ops):
            parts = [c for j in ((0, 1) if i == 0 else (i + 1,)) for c in on_evaluation[j]]
            if isinstance(op, _ORDERING_OPS):
                parts += on_ordering[i] + on_ordering[i + 1]
            if parts:
                steps.append(And(*reached, self._disjoin(parts)) if reached else self._disjoin(parts))
            if i + 1 < len(leaf.ops):
                clause = self._ast_to_z3_bool(
                    ast.Compare(left=operands[i], ops=[op], comparators=[operands[i + 1]]), context
                )
                if clause is None:
                    return None
                reached.append(clause)
        return self._disjoin(steps) if steps else BoolVal(False, self.ctx)

    @staticmethod
    def _none_safe_read(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
        """Whether Python reads ``node`` without raising when it is ``None``:
        an operand of ``==`` / ``!=`` (chained too), the left of a lone ``in`` /
        ``not in`` a literal list or a member of that list, or a truth value
        (including ``bool(x)`` and a member or comprehension element of
        ``any(...)`` / ``all(...)``)."""
        parent = parents.get(node)
        if isinstance(parent, (ast.List, ast.Tuple, ast.Set)):
            holder = parents.get(parent)
            if isinstance(holder, ast.Call):
                return _is_call_to(holder, ("any", "all")) and holder.args == [parent]
            return (
                isinstance(holder, ast.Compare)
                and len(holder.ops) == 1
                and isinstance(holder.ops[0], (ast.In, ast.NotIn))
                and holder.comparators[0] is parent
            )
        if isinstance(parent, ast.Call):
            return _is_call_to(parent, ("bool",)) and parent.args == [node]
        if isinstance(parent, (ast.GeneratorExp, ast.ListComp)) and parent.elt is node:
            holder = parents.get(parent)
            return isinstance(holder, ast.Call) and _is_call_to(holder, ("any", "all")) and holder.args == [parent]
        if isinstance(parent, ast.Compare):
            chain = [parent.left, *parent.comparators]
            position = next(i for i, operand in enumerate(chain) if operand is node)
            touching = parent.ops[max(position - 1, 0) : position + 1]
            if all(isinstance(op, (ast.Eq, ast.NotEq)) for op in touching):
                return True  # ``1 != None != 2`` does not raise.
            if len(parent.ops) != 1:
                return False
            op = parent.ops[0]
            if isinstance(op, (ast.Is, ast.IsNot)):
                return any(is_none_literal(operand) for operand in chain)
            return (
                isinstance(op, (ast.In, ast.NotIn))
                and parent.left is node
                and isinstance(parent.comparators[0], (ast.List, ast.Tuple, ast.Set))
            )
        if isinstance(parent, ast.UnaryOp):
            return isinstance(parent.op, ast.Not)
        if isinstance(parent, ast.IfExp):
            return parent.test is node
        return parent is None or isinstance(parent, ast.BoolOp)

    def _may_be_skipped(self, item_id: str, context: str) -> bool:
        if item_id == self._own_none and item_id == context:
            # Admitting a blank (``_blank_acceptance``), or the item's own gate
            # (``_lower_conditions_at``): the item's own reads see its ``None`` the
            # Python way, unless its None guard decides them.
            return item_id not in self._none_guarded
        # A Range Question's pair is skipped as a scalar's Int is: its only
        # verified read, a named end, raises on None (``_skippable_reads``).
        if (
            item_id == context
            or item_id in self._none_guarded
            or (item_id not in self.item_vars and item_id not in self.item_pairs)
        ):
            return False
        item = self.state.get_item(item_id)
        details = self.item_details.get(item_id)
        if item is None or details is None or details.get("kind") != "Question":
            return False
        return bool(
            details.get("preconditions") or self._is_scoped(item_id)
        )

    def _skipped_choice(self, item_id: str) -> BoolRef:
        """Whether item Y reads as skipped: one free Bool per item (#1769).

        It is not tied to Y's own gate being false. A gate that reads an item
        shown and left empty is undecided at runtime and skips (#1023), where
        the model holds that item as an answer and the gate can hold, so
        ``Not(P_Y)`` would be narrower than the runtime and prove gates NEVER.
        Nor does a false gate force the skip: an API submit or a codeBlock write
        answers an item whatever its gate. The choice belongs to the world, not
        the predicate: a solver asking whether a gate can fail chooses it as
        freely as one asking whether it can hold, so a gate and its negation
        are both exact. It is one per item, like the item's value (one Int for
        every predicate): the walk does not revisit a skip. An item a codeBlock
        writes is the exception: the write can answer it between two
        predicates, so each predicate gets its own choice. #1250's
        ``answered`` is per predicate instead because an item's own gate runs
        before it is answered and its postcondition after. An item with no
        gate, outside a Roster or capped Group, is never skipped and gets none
        (``_may_be_skipped``).

        Skipped is not blank (#1784): a skipped item reads ``None`` the Python
        way (``q.outcome != 1`` holds), while one shown and left blank makes
        the whole leaf that reads it unknown (``_blank_choice``). A gated item
        has both choices; a world with both true lowers like the blank one.
        While a blank is being admitted, the item itself is ``None`` for
        certain, so its choice is the constant True (``_blank_acceptance``).
        """
        if item_id == self._own_none:
            return BoolVal(True, self.ctx)
        if item_id in self._code_written_items():
            # A codeBlock may answer it between two predicates, so each gets its own.
            def mint() -> BoolRef:
                self._skipped_count += 1
                fresh = Bool(f"skipped@{item_id}#{self._skipped_count}", self.ctx)
                self._fresh_skip_choices.setdefault(item_id, []).append(fresh)
                return fresh

            return self._mint(mint)
        choice = self._skip_choices.get(item_id)
        if choice is None:
            # ``@`` cannot occur in an item id, so no item or variable shares the name.
            choice = self._skip_choices[item_id] = Bool(f"skipped@{item_id}", self.ctx)
        return choice

    def answered_mint(self, name: str) -> tuple[str, str] | None:
        """``(X, context)`` for a per-predicate ``answered@X#n`` symbol: the item
        X it tests and the item whose condition was being lowered when it was
        minted (the guard's own item, or another item whose blank acceptance a
        lowering conjoins). ``None`` for any other name."""
        return self._answered_minted.get(name)

    def answered_reads(self, formula: BoolRef) -> list[tuple[BoolRef, str]]:
        """Each ``answered@X#n`` symbol ``formula`` holds, with its X, for an X
        no code writes: it is true only where the walk asked X, so a lint that
        reports what a solver finds satisfiable ties it to X's gate, or a guard
        on X would seem to pass where X was never asked. (A code-written X may
        hold an answer without having been asked.)"""
        written = self._code_written_items()
        return [
            (Bool(name, self.ctx), minted[0])
            for name in sorted(_constant_names(formula))
            if (minted := self.answered_mint(name)) is not None and minted[0] not in written
        ]

    def raise_choices(self, formula: BoolRef) -> list[BoolRef]:
        """The Bools of ``formula`` that stand for a raise or a missing value
        the model only bounds (``_CodeReads._bounded_raise``,
        ``_variable_raise_choice``, ``_not_asked_yet_choice``): a world that
        needs one true need not be a real walk."""
        return [
            constant
            for name, constant in sorted(_constants(formula).items())
            if is_bool(constant) and name.startswith(("raised@", "unbound@", "none@"))
        ]

    def cannot_raise(self, choice: BoolRef) -> BoolRef:
        """When ``choice`` (one of ``raise_choices``) is false for certain: not
        only taken as false, which the model leaves free where a read under it
        may raise, but with no such read either."""
        bound = self._raise_bounds.get(str(choice))
        return Not(choice) if bound is None else And(Not(choice), Not(bound))

    def answered_by_world(self, item_id: str, *, skippable: bool) -> BoolRef | None:
        """Whether ``item_id`` holds an answer, as the world's choices state it
        once the walk is past it (#2046): neither skipped (``_skipped_choice``,
        a gated item) nor left blank (``_blank_choice``, whose admissibility is
        in the domain base). ``None`` for an item those choices do not settle:
        one a codeBlock or codeInit writes (the write can answer it mid-walk),
        one a None test does not model (``_answerable``), a Roster item or a
        capped-Group member (whether it was presented is no choice of its
        gate), and, unless ``skippable``, a gated one.

        The choices are wider than the walk, so the result is sound for a
        claim that no world satisfies a formula (``unsat``). The skip choice
        is not tied to the item's gate (``_skipped_choice``), so a world that
        satisfies a formula through it need not be a real walk: a reader that
        claims a world exists passes ``skippable=False``. It reads the shared
        choices without registering them, so ``skip_choice`` / ``blank_choice``
        (a witness) still name only what a predicate modelled.
        """
        key = (item_id, skippable)
        if key not in self._answered_by_world:
            self._answered_by_world[key] = self._world_answered(item_id, skippable)
        return self._answered_by_world[key]

    def items_with_none_tests(self) -> frozenset[str]:
        """The items a condition of whose own minted an ``answered@X#n`` so far."""
        return frozenset(context for _, context in self._answered_minted.values())

    def none_tests_by_world(self, formula: BoolRef, position: Mapping[str, int], *, skippable: bool) -> BoolRef:
        """``formula`` with each ``answered@X#n`` a lowering minted replaced by
        X's answeredness as the world's choices state it
        (``answered_by_world``), for an X that ``position`` puts before the item
        whose condition minted it (``answered_mint``): the walk is past X there.
        Every other minted symbol is kept, one whose X or whose condition's item
        ``position`` does not list among them, which only leaves the formula wider."""
        replacements = []
        for name in sorted(_constant_names(formula)):
            if (minted := self.answered_mint(name)) is None:
                continue
            read, context = minted
            if read not in position or context not in position or position[read] >= position[context]:
                continue
            if (answered := self.answered_by_world(read, skippable=skippable)) is not None:
                replacements.append((Bool(name, self.ctx), answered))
        return substitute(formula, *replacements) if replacements else formula

    def _world_answered(self, item_id: str, skippable: bool) -> BoolRef | None:
        if not self._answerable(item_id) or self._is_scoped(item_id) or item_id in self._code_written_items():
            return None
        unanswered = []
        if self.item_details[item_id].get("preconditions"):
            if not skippable:
                return None
            # The same constant as the shared choice, by name, whether or not a
            # predicate registered it.
            unanswered.append(Bool(f"skipped@{item_id}", self.ctx))
        if self._blank_candidate(item_id):
            unanswered.append(Bool(f"blank@{item_id}", self.ctx))
        if not unanswered:
            return BoolVal(True, self.ctx)
        return Not(self._disjoin(unanswered))

    def skip_choice(self, item_id: str) -> BoolRef | None:
        """Whether ``item_id`` read as skipped anywhere, if any predicate
        modelled its skip (``_skipped_choice``): its one choice, or any of a
        code-written item's per-predicate choices. A witness reads it to report
        the item unasked."""
        return self._any_choice(item_id, self._fresh_skip_choices, self._skip_choices)

    def _any_choice(
        self, item_id: str, fresh: dict[str, list[BoolRef]], shared: dict[str, BoolRef]
    ) -> BoolRef | None:
        """``item_id``'s per-predicate choices then its shared one, disjoined;
        ``None`` when no predicate made either."""
        choices = list(fresh.get(item_id, []))
        if item_id in shared:
            choices.append(shared[item_id])
        return self._disjoin(choices) if choices else None

    def _blank_candidate(self, item_id: str) -> bool:
        """Whether a read of ``item_id`` gets a blank choice (#1784): a
        Question, whatever its control, a QuestionGroup, and a MatrixQuestion
        whose ``None`` states are modelled (``_matrix_has_choices``) or that
        code writes (``_written_matrix_read``). Every
        channel can submit an item blank (owner decision on #1784)."""
        details = self.item_details.get(item_id)
        if details is None:
            return False
        if details.get("kind") == "MatrixQuestion":
            # A code-written one too (#2256, ``_written_matrix_read``).
            return self._matrix_has_choices(item_id) or item_id in self._code_written_items()
        return details.get("kind") in ("Question", "QuestionGroup")

    def _blank_choice(self, item_id: str) -> BoolRef:
        """Whether ``item_id`` was shown and left blank (#1784), as the
        predicate being lowered sees it.

        A blank answer makes every leaf that reads it unknown at runtime
        (#1023), which ``_lower_kleene`` lowers around the leaf. It is one Bool
        per item (``blank@{id}``), a world variable like ``_skipped_choice``;
        its admissibility (``_blank_acceptance``) is in the domain base. An
        item a codeBlock writes gets a fresh choice per predicate (the write
        can answer it between two predicates), whose admissibility cannot join
        a base asserted before the predicate is compiled, so it is conjoined
        into the choice itself: ``And(blank@{id}#n, acceptance)``.
        """
        choice = self._predicate_blank.get(item_id)
        if choice is not None:
            return choice
        if item_id in self._code_written_items():
            accept = self._blank_acceptance(item_id) if self._built else None

            # ``accept`` is ``None`` while the build is still running (its
            # conditions only feed the dependency graph), or while the
            # acceptance is being computed (a cycle through postconditions); a
            # free choice is wider, never narrower.
            def mint() -> BoolRef:
                self._blank_count += 1
                symbol = Bool(f"blank@{item_id}#{self._blank_count}", self.ctx)
                self._fresh_blank_choices.setdefault(item_id, []).append(
                    symbol if accept is None else And(symbol, accept)
                )
                return symbol

            fresh = self._mint(mint)
            choice = fresh if accept is None else And(fresh, accept)
        else:
            choice = self._shared_blank_choice(item_id)
        self._predicate_blank[item_id] = choice
        return choice

    def _shared_blank_choice(self, item_id: str) -> BoolRef:
        choice = self._blank_choices.get(item_id)
        if choice is None:
            # ``@`` cannot occur in an item id, so no item or variable shares the name.
            choice = self._blank_choices[item_id] = Bool(f"blank@{item_id}", self.ctx)
        return choice

    def blank_choice(self, item_id: str) -> BoolRef | None:
        """Whether ``item_id`` read as blank anywhere, if any predicate
        modelled its blank (``_blank_choice``): its one choice, or any of a
        code-written item's per-predicate choices. A witness reads it to report
        the item ``None``."""
        return self._any_choice(item_id, self._fresh_blank_choices, self._blank_choices)

    def _enter_submission(
        self, item_id: str, *, late: bool = False
    ) -> tuple[dict[str, int], dict[str, ExprRef], dict[_AnswerKey, ExprRef | tuple[ExprRef, ExprRef]]]:
        """Point ``version_map`` at the versions ``item_id``'s own conditions
        read (``_runtime_versions``) and return the state it replaced, for
        ``_leave_submission``; ``late`` reads what a codeBlock may write
        after the walk's place for the item free (``_late_versions``).

        An item's own conditions run before its own codeBlock (precondition,
        postcondition, then codeBlock), so they read every variable as it is
        when the walk reaches the item, never at the final version a compile
        after the build would otherwise see (#1838). A copy, because a phantom
        read seeds version 0 into the map it reads.
        """
        outer = (self.version_map, self._open_reads, self._answer_now)
        if item_id not in self._runtime_version_cache:
            self._runtime_version_cache[item_id] = self._runtime_versions(item_id)
        if late and item_id not in self._late_version_cache:
            self._late_version_cache[item_id] = self._late_versions(item_id)
        cache = self._late_version_cache if late else self._runtime_version_cache
        versions, open_reads, answers = cache[item_id]
        # A copy: a phantom read seeds version 0 into the map it reads.
        self.version_map, self._open_reads, self._answer_now = dict(versions), open_reads, answers
        return outer

    def _leave_submission(
        self,
        outer: tuple[dict[str, int], dict[str, ExprRef], dict[_AnswerKey, ExprRef | tuple[ExprRef, ExprRef]]],
    ) -> None:
        self.version_map, self._open_reads, self._answer_now = outer

    def _late_written(
        self, item_id: str
    ) -> tuple[set[str], dict[_AnswerKey, list[ExprRef | tuple[ExprRef, ExprRef]]], dict[str, list[int]]]:
        """``(variables, code-written answers, accumulators with the versions
        their later writers make)`` a codeBlock may write after the walk's
        place for ``item_id`` (#2260): the forward walk asks the first
        unvisited item whose precondition holds now, so an item skipped at its
        place is asked once a later codeBlock makes its gate true, and its
        conditions then read what that block wrote. The writers are the items
        after it in navigation order and the gated ones before it (a skipped
        one is asked later too). An accumulator (#1891, D91) keeps its file
        order, so it takes one of the versions its later writers make, not
        any value (``_late_versions``)."""
        if item_id in self._late_written_cache:
            return self._late_written_cache[item_id]
        position = self._navigation_index()
        here = position.get(item_id)
        if here is None:
            return set(), {}, {}
        later = {
            writer
            for writer in self.item_details
            if writer != item_id
            and (position.get(writer, -1) > here or (position.get(writer, here) < here and self._re_askable(writer)))
        }
        accumulators = self.accumulator_variables()
        written = {
            name for name, history in self.version_history.items() if any(context in later for _, context in history)
        }
        stepped = {
            name: [version for version, context in self.version_history[name] if context in later]
            for name in written & accumulators
        }
        answers = {
            key: [version for version, context in history if context in later]
            for key, history in self._answer_versions.items()
            if any(context in later for _, context in history)
        }
        self._late_written_cache[item_id] = (written - accumulators, answers, stepped)
        return self._late_written_cache[item_id]

    def may_be_asked_later(self, item_id: str) -> bool:
        """``_re_askable`` for a reader outside the builder, a Roster's own
        ``iterateOver`` among the gates: a mask that changes opens the Roster,
        and what waits for it, after their place. Read once the build is complete."""
        return self._re_askable(item_id, masks=True)

    def _re_askable(self, item_id: str, *, masks: bool = False) -> bool:
        """Whether the walk may skip ``item_id`` at its place and ask it later
        (#2260): it is gated, and its gate reads a variable or an answer a
        codeBlock may write after its place (``_late_written``), or the answer
        of an item the walk asks after its place (#2835). Computed for every
        item at once, as a fixed point: a re-askable item's codeBlock and
        answer come after the place of every item before it too. With
        ``masks`` a Roster member's gate holds its ``iterateOver`` as well."""
        if masks not in self._re_askable_items:
            position = self._navigation_index()
            gates = {}
            for item in self.item_order:
                tree_reads: set[str] = set()
                answer_reads: set[str] = set()
                mask = (self.state.get_item(item) or {}).get("_roster_iterate_over") if masks else None
                for predicate in (*self._gate_predicates(item), *([str(mask)] if mask else [])):
                    tree = self._parsed(predicate, "eval")
                    if tree is not None:
                        tree_reads |= name_reads(tree)
                        answer_reads |= outcome_reads(tree)
                if tree_reads or answer_reads:
                    gates[item] = (tree_reads, answer_reads)
            writes: dict[str, set[str]] = {}
            for name, history in self.version_history.items():
                for _, context in history:
                    writes.setdefault(context, set()).add(name)
            for key, history in self._answer_versions.items():
                target = key if isinstance(key, str) else key[0]
                for _, context in history:
                    writes.setdefault(context, set()).add(f"{target}.outcome")
            # A respondent's answer is written by its own item when the walk
            # asks it, so an item asked later, or one asked again later, gives
            # a gate that reads its answer a later value too (#2835).
            for item in self.item_order:
                writes.setdefault(item, set()).add(f"{item}.outcome")
            re_askable: set[str] = set()
            changed = True
            while changed:
                changed = False
                for item, (names, answers) in gates.items():
                    if item in re_askable:
                        continue
                    here = position.get(item, -1)
                    read = names | {f"{a}.outcome" for a in answers}
                    if any(
                        writer != item
                        and (position.get(writer, -1) > here or writer in re_askable)
                        and written & read
                        for writer, written in writes.items()
                    ):
                        re_askable.add(item)
                        changed = True
            self._re_askable_items[masks] = frozenset(re_askable)
        return item_id in self._re_askable_items[masks]

    def _climbing_counters(self) -> frozenset[str]:
        """Accumulators whose writers the walk always asks at their place, in
        file order, so their chain holds past the re-ask rule (#2839): a
        counter that only grows, gated only by upper bounds on itself.

        - Every item codeBlock binds the counter only by adding a whole literal
          to it (``_climbing_write``: ``x = x + 1``, ``x += 2``, under any
          ``if`` or loop) and nothing else in one binds, deletes or reaches it
          (``_binds_otherwise``); codeInit, run before every item, may set it to
          anything.
        - Each writer's codeBlock reads nothing but the counter and the
          writer's own answer, anywhere in it: a statement that may raise
          (``assert y == 1``) decides a write as much as an ``if`` does.
        - Every precondition of every gated writer (its block's included) is
          nothing but ``and`` / ``or`` over whole-literal upper bounds of the
          counter (``_climbing_bound``).
        - No code stores an answer, directly or through an alias
          (``_code_written_items``).

        Then a writer's gate reads only the counter, which never falls in any
        order of the writes, and a blank answer only marks it unknown (#1044),
        which no ``x + k`` clears and which skips the gate: a gate closed at the
        writer's place stays closed, so no writer is asked after a later one.
        Each writer's own answer, given just before its block runs, is the
        only other value a write reads, and no code can answer a writer or
        change an answer between the writes. Every relaxation of these
        conditions was shown by a reproducing walk to reorder the writes or
        change what they read (a raising, random or answer-reading gate part,
        a second counter, a re-asked item rewriting an answer, an aliased
        answer store, a writer answered by code). An external item is no
        exception: a prefill answers it when the walk reaches it (#2841)."""
        if self._climbing is None:
            items = self.state.get_all_items()
            units = [self.state.get_code_init() or ""] + [item.get("codeBlock") or "" for item in items]
            trees = [self._parsed(code, "exec") for code in units if code]
            climbing: set[str] = set()
            if all(tree is not None for tree in trees) and not self._code_written_items():
                code_trees = [self._parsed(item["codeBlock"], "exec") for item in items if item.get("codeBlock")]
                for name in self.accumulator_variables():
                    if any(_binds_otherwise(tree, name) for tree in code_trees):
                        continue
                    writers = self._variable_item_writers(name)
                    if not all(
                        name_reads(self._parsed(self.item_details[writer]["code_block"], "exec")) <= {name, writer}
                        for writer in writers
                    ):
                        continue
                    gates = [
                        self._parsed(predicate, "eval") for writer in writers for predicate in self._gate_predicates(writer)
                    ]
                    if all(tree is not None and _climbing_bound(tree, name) for tree in gates):
                        climbing.add(name)
            self._climbing = frozenset(climbing)
        return self._climbing

    def _late_versions(
        self, item_id: str
    ) -> tuple[dict[str, int], dict[str, ExprRef], dict[_AnswerKey, ExprRef | tuple[ExprRef, ExprRef]]]:
        """``_runtime_versions`` with what a codeBlock may write after the
        walk's place for ``item_id`` (``_late_written``) read as a fresh
        value: the state the item's conditions read if it is asked later, or
        at its place, one Int per item for all its conditions."""
        versions, open_reads, answers = self._runtime_version_cache[item_id]
        variables, written, stepped = self._late_written(item_id)
        open_reads, answers = dict(open_reads), dict(answers)
        candidates: list[BoolRef] = []
        for name in sorted(variables | set(stepped)):
            current = open_reads.get(name)
            if current is None and name in versions:
                current = self.z3_vars.get(_ssa_key(name, versions[name]))
            self._code_raise_count += 1
            # ``@`` cannot occur in an item id, so no item or variable shares the name.
            late = open_reads[name] = Int(f"late@{name}#{self._code_raise_count}", self.ctx)
            if name in stepped and current is not None:
                # An accumulator holds the version current at the place or one
                # a later writer makes, as the base pins them.
                values = [current, *(self.z3_vars[_ssa_key(name, version)] for version in stepped[name])]
                candidates.append(self._disjoin([late == value for value in values]))
        for key in sorted(written, key=str):
            # A written answer holds the value at the place or one a later
            # writer's version holds (free where that write does not lower).
            current = answers.get(key, self._submitted_answer(key))
            late_answer = answers[key] = self._fresh_answer(key, "late")
            values = [current, *written[key]]
            if isinstance(late_answer, tuple):
                for end in (0, 1):
                    candidates.append(self._disjoin([late_answer[end] == value[end] for value in values]))
            else:
                candidates.append(self._disjoin([late_answer == value for value in values]))
        self._late_candidates[item_id] = self._conjoin(candidates)
        return versions, open_reads, answers

    def _runtime_versions(
        self, item_id: str
    ) -> tuple[dict[str, int], dict[str, ExprRef], dict[_AnswerKey, ExprRef | tuple[ExprRef, ExprRef]]]:
        """``(version map, variables read as a fresh Int, code-written answers
        as read there)`` when the walk reaches ``item_id``.

        SSA versions are numbered in the build's order (``_submission_versions``),
        the walk's (``QMLTopology``, #1989, ``_build``). So a variable reads the last version of
        the longest prefix of its versions whose writers (codeInit, or an item
        before ``item_id`` in navigation order; never its own codeBlock) all
        run first, in the same order as they run on the walk. A variable whose earlier writers are not such a prefix
        (some run after ``item_id``, a later one before it; only a build
        lowered out of the walk's order, which the guard refuses, leaves one),
        or that a codeBlock of ``item_id``'s own Roster writes at or after it, so
        that a later iteration finds what an earlier one left (#3089),
        has no version that is its value there, and reads a fresh
        unconstrained Int: wider,
        never a wrong constant. Before the build is complete the snapshot is
        all there is."""
        versions = dict(self._submission_versions[item_id])
        open_reads: dict[str, ExprRef] = {}
        position = self._navigation_index()
        here = position.get(item_id)
        if here is None:
            # No place on the walk to read a written answer's version at: any.
            answers = {key: self._fresh_answer(key, "open") for key in self._answer_versions}
            return versions, open_reads, answers
        # A Roster's mask is read once, before any of its codeBlocks runs.
        roster = None if self._entering_roster else self._roster_of(item_id)
        for var_name, history in self.version_history.items():
            ran = [
                context == "__init__" or (context != item_id and position.get(context, here) < here)
                for _, context in history
            ]
            prefix = ran.index(False) if False in ran else len(ran)
            # The chain is the build's order; it is the value only if those
            # writers also run in that order on the walk.
            walked = [position.get(context, -1) for _, context in history[:prefix] if context != "__init__"]
            repeated = roster and any(self._roster_of(context) == roster for _, context in history[prefix:])
            if any(ran[prefix:]) or walked != sorted(walked) or repeated:
                self._code_raise_count += 1
                # ``@`` cannot occur in an item id, so no item or variable shares the name.
                open_reads[var_name] = Int(f"open@{var_name}#{self._code_raise_count}", self.ctx)
            elif prefix:
                versions[var_name] = history[prefix - 1][0]
            else:
                versions.pop(var_name, None)
        return versions, open_reads, self._runtime_answers(item_id, position, here, roster)

    def _roster_of(self, item_id: str) -> str | None:
        """The Roster block ``item_id`` is asked in, or ``None``."""
        return (self.state.get_item(item_id) or {}).get("_roster_block_id")

    def _runtime_answers(
        self, item_id: str, position: dict[str, int], here: int, roster: str | None
    ) -> dict[_AnswerKey, ExprRef | tuple[ExprRef, ExprRef]]:
        """Each code-written answer (``_version_answer``) as ``item_id``'s
        conditions read it, by the rule ``_runtime_versions`` reads a variable
        by: the last version of the longest prefix of its writes whose writers
        run before ``item_id`` on the walk, in the order they run there; the
        submitted answer when no write has run (``item_id``'s own conditions
        always: they run before its codeBlock); a fresh unconstrained value
        when no prefix is the value there, or when a codeBlock of the item's own
        ``roster`` writes it at or after the item. Every written item has an entry, so
        the final version never leaks into an own-condition compile."""
        answers: dict[_AnswerKey, ExprRef | tuple[ExprRef, ExprRef]] = {}
        for target, history in self._answer_versions.items():
            ran = [context != item_id and position.get(context, here) < here for _, context in history]
            prefix = ran.index(False) if False in ran else len(ran)
            walked = [position.get(context, -1) for _, context in history[:prefix]]
            if (target if isinstance(target, str) else target[0]) == item_id:
                # The item's own conditions run only where it is asked, on
                # the answer submitted (a store before it means it is never
                # asked, #2259).
                answers[target] = self._submitted_answer(target)
            elif (
                any(ran[prefix:])
                or walked != sorted(walked)
                or (roster and any(self._roster_of(context) == roster for _, context in history[prefix:]))
            ):
                answers[target] = self._fresh_answer(target, "open")
            elif prefix:
                answers[target] = history[prefix - 1][0]
            else:
                answers[target] = self._submitted_answer(target)
        return answers

    def _navigation_index(self) -> dict[str, int]:
        """Each item's position in the walk's navigation order (file order,
        which ``QMLTopology`` gives ``FlowProcessor`` and the build lowers in)."""
        if self._navigation_positions is None:
            order = self.topology.get_topological_order()
            self._navigation_positions = {item: index for index, item in enumerate(order)}
        return self._navigation_positions

    @property
    def topology(self):
        """The questionnaire's ``QMLTopology``: the asking order (file order)
        and what its conditions wait for, from the text alone, built once
        (``QMLEngine`` reads this one). It needs no build, so the build
        lowers in it from the start."""
        if self._topology is None:
            # Local import: ``askalot_qml.core`` imports the engine, which imports this module.
            from askalot_qml.core.qml_topology import QMLTopology

            self._topology = QMLTopology(self.state)
        return self._topology

    def _blank_acceptance(self, item_id: str) -> BoolRef | None:
        """Where ``item_id`` may be submitted blank (#1784): its effective
        postconditions (block, then item) accept its ``None``. ``None`` while
        it is being computed, and for a gated Roster item, which nothing bounds:
        the pass's last iteration may skip it after an earlier one asked it, and
        the runtime then reads its missing answer as a blank, whatever its own
        check refuses.

        The runtime evaluates an item's own postcondition with its own outcome
        excluded from the unknowns (``FlowProcessor._unanswered``), so a blank
        answer reads Python's ``None``: each postcondition is lowered as an
        acceptance (another item's blank or skip waives its leaf) with the
        item's own reads skipped for certain (``_own_none``), and a raise on one
        of those refuses (#3005). ``q.outcome in [1, 2]`` and ``q.outcome > 1``
        refuse a blank, and so does any read of a cell of a QuestionGroup or
        matrix; ``q.outcome != 1`` and ``q.outcome is None or …`` admit it. A
        Textarea Question has no scalar the skip lowering can stand on, so
        it admits a blank everywhere, and a postcondition that does not lower
        is no refusal: it is left out of the conjunction, while the ones that
        lower keep theirs (the runtime refuses a blank any one of them
        refuses). Wider, never narrower.

        The runtime checks the postconditions before the item's codeBlock
        runs, so a variable they read is the version current at submission
        (``_submission_versions``), as the build's own postcondition
        constraint reads it, not the final one a later compile would see.
        """
        if item_id in self._blank_acceptances:
            return self._blank_acceptances[item_id]
        self._blank_acceptances[item_id] = None
        if self._roster_of(item_id) is not None and self.item_details[item_id]["preconditions"]:
            return None
        world, lowered, _ = self._own_check_on_a_blank(item_id)
        accept = self._conjoin([*world, *lowered])
        self._blank_acceptances[item_id] = accept
        return accept

    def blank_answer(
        self, item_id: str, *, block_only: bool = False, removed: frozenset[int] = frozenset()
    ) -> tuple[BoolRef, BoolRef] | None:
        """``(where refused, where accepted)``: what ``item_id``'s own
        postconditions make of a blank (#3195), a gated Roster item's included,
        whose ``_blank_acceptance`` is unbounded for a reason that is not its
        check. None when one of them did not lower on a blank: it may refuse
        one, so neither can be proven. ``block_only`` asks it of the conditions
        its block puts on it alone, ``removed`` of the conditions at those
        indices where every other one accepts the blank: what taking them away
        would change. Read once the build is complete."""
        world, lowered, whole = self._own_check_on_a_blank(item_id, block_only=block_only, only=removed or None)
        if not whole:
            return None
        if removed:
            others = frozenset(range(len(self.item_details[item_id]["postconditions"]))) - removed
            _, kept, whole = self._own_check_on_a_blank(item_id, only=others)
            if not whole:
                return None
            world += kept
        accepted = self._conjoin(lowered)
        return self._conjoin([*world, Not(accepted)]), self._conjoin([*world, accepted])

    def _own_check_on_a_blank(
        self, item_id: str, *, block_only: bool = False, only: frozenset[int] | None = None
    ) -> tuple[list[BoolRef], list[BoolRef], bool]:
        """``(what holds of the versions read, each postcondition's acceptance,
        whether every postcondition is among them)`` for ``item_id`` submitted
        blank (``_blank_acceptance``): the first is no part of the check, so a
        refusal must not negate it. ``only``: of the postconditions at these
        indices."""
        world: list[BoolRef] = []
        parts: list[BoolRef] = []
        predicates = [
            predicate
            for idx, condition in enumerate(self.item_details[item_id]["postconditions"])
            if (predicate := condition.get("predicate", ""))
            and not (block_only and self.condition_owner(item_id, "postcondition", idx)[1] != "block")
            and (only is None or idx in only)
        ]
        if (
            item_id in self.item_vars
            or item_id in self.item_pairs
            or self._is_question_group(item_id)
            or item_id in self.matrices
        ):
            outer = self._own_none
            self._own_none = item_id
            # Read as the item's own postconditions are (#2260, ``_lower_conditions``).
            outer_versions = self._enter_submission(item_id, late=self._built)
            if self._built:
                world.append(self._late_candidates[item_id])
            # The acceptance is computed once and shared by every compile that
            # reads it, so what its lowering mints belongs to no compile.
            outer_minting, self._minting = self._minting, None
            try:
                for predicate in predicates:
                    lowered = self._compile_predicate(predicate, item_id, "postcondition")
                    if lowered is None:
                        # No refusal of its own; the others keep theirs.
                        continue
                    parts.append(lowered)
            finally:
                self._minting = outer_minting
                self._own_none = outer
                self._leave_submission(outer_versions)
        return world, parts, len(parts) == len(predicates)

    def answered_whole(self, item_id: str) -> BoolRef:
        """Where no cell of ``item_id``'s answer is empty, but for a cell its own
        postconditions test against ``None``, which say what an empty one means.

        INFEASIBLE is judged here (owner decisions on #1839 and #3002): an
        impossible check stays impossible although an empty cell would pass it,
        as ``None != 2`` lets a ranking with too few ranks through. Every other
        formula keeps the empty cells, since the interview accepts them."""
        tested: set[tuple[str | int, ...]] = set()
        for condition in self.item_details[item_id]["postconditions"]:
            tree = self.condition_tree(condition.get("predicate", ""))
            for read in none_test_operands(tree) if tree is not None else ():
                if (found := self._answer_read(read)) is not None and found[0] == item_id:
                    index = [self._resolve_int_const(node, {}) for node in found[1]]
                    if any(i is None or i < 0 for i in index):
                        # Which cell it tests is not known here: none is assumed answered.
                        return BoolVal(True, self.ctx)
                    tested.add((item_id, *index))
        return self._conjoin(
            [Not(choice) for key, choice in self._slot_choices.items() if key[0] == item_id and key not in tested]
        )

    def _emit_blank_admissibility(self) -> None:
        """``Implies(blank@{id}, acceptance)`` for every blank-candidate item
        (``_blank_candidate``) whose own postconditions may refuse a blank,
        into the domain base, so every verdict sees it (``_blank_acceptance``).
        Code-written items carry it in each fresh choice instead
        (``_blank_choice``)."""
        for item_id in self.item_order:
            if not self._blank_candidate(item_id) or item_id in self._code_written_items():
                continue
            if not self.item_details[item_id]["postconditions"]:
                continue
            accept = self._blank_acceptance(item_id)
            if accept is not None:
                self.domain_constraints.append(Implies(self._shared_blank_choice(item_id), accept))

    def _answer_list_reads(
        self, tree: ast.AST, context: str, parents: dict[ast.AST, ast.AST]
    ) -> tuple[list[tuple[str, ast.AST]], list[ast.AST], set[int], set[str]]:
        """The answer-list reads of a predicate: one answer of a QuestionGroup
        (#184) or one cell of a MatrixQuestion (#1780), ``(reads that raise on
        a None list, reads that raise on an unanswered slot, ids of reads
        None-safe on an unanswered slot, items whose None test lowers)``.

        The list is ``None`` until answered: its gate skipped it, or it was
        shown and left blank. Skipped, subscripting its ``None`` raises
        whatever the operator, so a read raises on the item's skip choice
        (``_skipped_choice``) where it may be skipped
        (``_whole_answer_skippable``). Blank, the leaf that reads it is unknown
        (#1784): its blank choice, which ``_lower_kleene`` wraps around the
        leaf. Not for an item the predicate None-guards: its None test lowers
        to whichever of the two it has (``_answer_list_none``) and the reads it
        guards cannot raise.

        An answered list holds ``None`` in a slot left unanswered, read the
        #1769 way: None-safe where ``_none_safe_read`` says so, raising
        elsewhere. A Range answer's ``None.low`` raises whatever the operator.
        A read the model gives no choices (``_answer_cells``) needs none.
        """
        list_raising: list[tuple[str, ast.AST]] = []
        slot_raising: list[ast.AST] = []
        slot_safe: set[int] = set()
        if not self.question_groups and not self.matrices:
            return list_raising, slot_raising, slot_safe, set()
        for node in ast.walk(tree):
            found = self._answer_read(node)
            if found is None:
                continue
            item_id = found[0]
            cells = self._answer_cells(item_id)
            if cells is None and not self._written_matrix_read(item_id):
                continue
            if (
                item_id not in self._none_guarded
                and not self._judged_on_answers(item_id, context)
                and self._whole_answer_skippable(item_id, context)
            ):
                list_raising.append((item_id, node))
            if cells is None or (
                self._written_matrix_read(item_id) and not self._cell_may_be_unanswered(item_id, found[1])
            ):
                # A cell of a code-written matrix some store may reach keeps
                # no per-cell None (#2300, ``_unwritten_cells``).
                continue
            if not self._is_range_item(item_id) and self._none_safe_read(node, parents):
                slot_safe.add(id(node))
            else:
                slot_raising.append(node)
        none_tested = {
            found[0]
            for node in ast.walk(tree)
            if (found := none_test_of(node)) is not None
            and found[0] in self._none_guarded
            and self._answer_cells(found[0]) is not None
            and not self._written_matrix_read(found[0])
        }
        return list_raising, slot_raising, slot_safe, none_tested

    def _answer_cells(self, item_id: str) -> dict[tuple[int, ...], ExprRef] | None:
        """The cells of an answer-list item whose ``None`` states a predicate
        models (``_answer_list_reads``): a QuestionGroup's where its reads
        lower (``_group_cells``); a MatrixQuestion's in a condition (not a
        codeBlock ``if`` guard or assigned value, whose cell lowers in-domain:
        there ``_CodeReads`` places what an unanswered cell does, #2315), when no
        codeBlock writes it or some of its cells no store may reach
        (``_unwritten_cells``; only those take an unanswered choice,
        ``_slot_choice``). Anywhere else a matrix cell lowers in-domain, with
        no choice."""
        if self._is_question_group(item_id):
            return self._group_cells(item_id)
        if (
            item_id not in self.matrices
            or not self._lowering_predicate
            or not self._model_blank
            or not (self._matrix_has_choices(item_id) or self._unwritten_cells(item_id))
        ):
            return None
        return self.item_cells.get(item_id)

    def _matrix_has_choices(self, item_id: str) -> bool:
        """A matrix that no codeBlock writes: one cell variable stands for its
        answer everywhere (in a Roster, for one iteration's, as a scalar item's
        Int does), so its ``None`` states are modelled. A written one can
        change between two conditions (only its cells no store reaches keep
        the choice, ``_unwritten_cells``)."""
        return item_id not in self._code_written_items()

    def _cell_has_choice(self, item_id: str, row: int, col: int) -> bool:
        """Whether cell ``(row, col)`` of matrix ``item_id`` takes an
        unanswered choice: every cell of an unwritten matrix
        (``_matrix_has_choices``), and a cell of a written one that no store
        may reach (``_unwritten_cells``)."""
        return self._matrix_has_choices(item_id) or (row, col) in self._unwritten_cells(item_id)

    def _cell_may_be_unanswered(self, item_id: str, index_nodes: list[ast.expr]) -> bool:
        """Whether a cell read of matrix ``item_id`` (its two index nodes)
        may name a cell with an unanswered choice (``_cell_has_choice``): an
        index that does not resolve here (a comprehension variable) may name
        any cell along its axis."""
        if self._matrix_has_choices(item_id):
            return True
        # A negative index counts from the end, so it too may name any cell.
        resolved = tuple(
            None if i is None or i < 0 else i for i in (self._resolve_int_const(node, {}) for node in index_nodes)
        )
        return any(self._path_covers(resolved, cell) for cell in self._unwritten_cells(item_id))

    @staticmethod
    def _path_covers(path: tuple[int | None, ...], cell: tuple[int, int]) -> bool:
        """Whether an index path (``None`` an index that may be any) names
        ``cell`` or a row or whole answer holding it."""
        return all(i is None or i == cell[axis] for axis, i in enumerate(path))

    def _unwritten_cells(self, item_id: str) -> frozenset[tuple[int, int]]:
        """The ``(row, col)`` cells of a code-written matrix outside a
        Roster or capped Group that no code may reach (#2300). The respondent
        submits such a cell, possibly left unanswered, and no store changes
        it afterwards: a cell store into a ``None`` matrix raises, so code
        answers a skipped or blank matrix only by a whole-answer store, which
        reaches every cell. So the cell keeps the shared unanswered choice
        (``unanswered@{m}@{r}@{c}``) an unwritten matrix's cell has, while its
        whole-answer choices stay fresh per predicate
        (``_written_matrix_read``). Empty for any other item.

        A store may reach a cell (``_cells_code_may_reach``) when it names it:
        a cell, row or whole-answer store, any index that is not a
        non-negative build-time integer reaching every cell along its axis,
        and a ``del``. So may code holding the matrix's whole answer or a row
        as a value (``row = m.outcome[1]``, ``m.outcome[0].append(9)``): the
        getter hands out the stored list, which an alias can mutate in place.
        A store or read through anything but an item id (``alias.outcome``)
        may reach every cell of every matrix."""
        if self._unwritten_cell_census is None:
            written = self.matrices & self._code_written_items()
            reached = self._cells_code_may_reach() if written else {}
            census: dict[str, frozenset[tuple[int, int]]] = {}
            for matrix in written:
                if self._is_scoped(matrix) or reached is None:
                    continue
                cells = {cell[:2] for cell in self.item_cells.get(matrix, {})}
                hit = reached.get(matrix, [])
                census[matrix] = frozenset(
                    cell
                    for cell in cells
                    if not any(self._path_covers(path, cell) for path in hit)
                )
            self._unwritten_cell_census = census
        return self._unwritten_cell_census.get(item_id, frozenset())

    @staticmethod
    def _inspects_only(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
        """Whether a whole-answer or row read in code only inspects the list
        (an operand of a comparison, a ``None`` test included, the argument of
        ``len``, a truth test), so no alias of it outlives the expression."""
        parent = parents.get(node)
        if isinstance(parent, ast.Compare) or (isinstance(parent, ast.UnaryOp) and isinstance(parent.op, ast.Not)):
            return True
        if isinstance(parent, (ast.If, ast.While, ast.IfExp)) and parent.test is node:
            return True
        return isinstance(parent, ast.Call) and _is_call_to(parent, ("len",)) and parent.args == [node]

    def _cells_code_may_reach(self) -> dict[str, list[tuple[int | None, ...]]] | None:
        """Per matrix, the index paths of every store or aliasing read in
        codeInit and the codeBlocks (``_unwritten_cells``): ``()`` the whole
        answer, ``(r,)`` a row, ``(r, c)`` a cell, ``None`` an index that may
        be any. ``None`` when one goes through anything but an item id."""
        reached: dict[str, list[tuple[int | None, ...]]] = {}
        sources = [self.state.get_code_init() or ""] + [
            owner.get("codeBlock") or "" for owner in [*self.state.get_all_items(), *self.state.get_blocks()]
        ]
        for code in sources:
            tree = self._parsed(code, "exec")
            if tree is None:
                continue
            parents = self._build_parent_map(tree)
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Attribute) and node.attr == "outcome"):
                    continue
                # ``[m][0].outcome`` or ``(m if c else n).outcome`` names no
                # item id, so it may be any matrix.
                name = outcome_ref_name(node)
                if name is None or name not in self.item_details:
                    return None
                if name not in self.matrices:
                    continue
                top, depth = self._subscript_top(node, parents)
                indices = self._outcome_subscript(top)[1] if isinstance(top, ast.Subscript) else []
                ctx = getattr(top, "ctx", None)
                if isinstance(ctx, ast.Del):
                    path: tuple[int | None, ...] = ()
                elif depth < 2 and self._inspects_only(top, parents):
                    continue
                elif isinstance(ctx, ast.Store) or depth < 2:
                    resolved = [self._resolve_int_const(index, {}) for index in indices[:2]]
                    path = tuple(None if i is None or i < 0 else i for i in resolved)
                else:
                    # A cell read: an Int (or a frozen Range pair) no alias can change.
                    continue
                reached.setdefault(name, []).append(path)
        return reached

    def _written_matrix_read(self, item_id: str) -> bool:
        """Whether a cell read of ``item_id`` in the condition being lowered
        is one of a matrix code writes, whose whole answer is still ``None``
        where it was skipped or left blank (#2256): subscripting that ``None``
        raises at runtime whatever the operator, and the reading leaf of a
        blank one is unknown, so the read takes the whole-answer choices as an
        unwritten matrix's does (``_answer_list_reads``, ``_blank_candidate``),
        fresh per predicate since a write can answer it between two
        (``_skipped_choice``, ``_blank_choice``). A cell some store may reach
        keeps no per-cell ``None``: a write can put a value into it between
        two conditions; a cell no store reaches takes the unwritten matrix's
        shared unanswered choice (``_unwritten_cells``). In a condition only,
        as ``_answer_cells``."""
        return (
            item_id in self.matrices
            and item_id in self._code_written_items()
            and self._lowering_predicate
            and self._model_blank
        )

    def _judged_on_answers(self, item_id: str, context: str) -> bool:
        """Whether an answer-list read is the item's own, in its own condition
        as the classifier judges it: on real answers only, so the read does not
        raise on a ``None`` list (owner decision on #1839, 2026-10-24). A blank
        the check needs is refused at runtime (#3005), so it is no answer that
        meets the check, and a check that refuses every real answer is INFEASIBLE
        for a QuestionGroup or MatrixQuestion as for a scalar Question
        (``_may_be_skipped``). Admitting a blank (``_blank_acceptance``) and a
        codeBlock ``if`` guard still read the Python ``None``; a None test on
        the item keeps its choice (``_whole_answer_skippable``), as a scalar's
        keeps its free ``answered``."""
        return item_id == context and item_id != self._own_none and self._model_blank

    def _whole_answer_skippable(self, item_id: str, context: str) -> bool:
        """Whether an answer-list read in the predicate being lowered may see
        the whole list ``None`` the Python way, so a subscript raises on it:
        a gated item (its gate skipped it), the item's own reads in
        its own condition (the runtime excludes the condition's item from the
        unknowns, so a blank one is Python's ``None`` there too), and a
        codeBlock ``if`` guard, which runs plain Python (``_model_blank``).
        Anywhere else a ``None`` list is one left blank, whose leaf is unknown
        instead (``_blank_choice``)."""
        if item_id == context or not self._model_blank:
            return True
        details = self.item_details.get(item_id)
        # A scoped item reaches here only as a code-written matrix
        # (``_written_matrix_read``): a Roster or capped Group may skip it.
        return bool(details and (details.get("preconditions") or self._is_scoped(item_id)))

    def _lower_slot_none_test(self, node: ast.Compare, local_bindings: dict[str, int]) -> BoolRef | None:
        """A None test on one answer of a QuestionGroup or one matrix cell
        (``g.outcome[1] is not None``, ``m.outcome[0][1] == None``) as the
        slot's unanswered choice (``_slot_choice``), where the predicate
        models it (``_answer_list_reads``: the read is None-safe on an
        unanswered slot); ``None`` otherwise. A skipped or blank list under it
        raises or is unknown as for any read of it (``_place_raises``,
        ``_lower_kleene``)."""
        if len(node.ops) != 1 or not isinstance(node.ops[0], NONE_TEST_OPS):
            return None
        left, right = node.left, node.comparators[0]
        if is_none_literal(left) == is_none_literal(right):
            return None
        read = right if is_none_literal(left) else left
        if id(read) not in self._predicate_slot_safe:
            return None
        unanswered = self._slot_of(read, local_bindings)
        if unanswered is None:
            return None
        return unanswered if isinstance(node.ops[0], (ast.Is, ast.Eq)) else Not(unanswered)

    def _slot_of(self, read: ast.AST, local_bindings: dict[str, int]) -> BoolRef | None:
        """The unanswered choice of the slot an answer-list read names;
        ``None`` when an index does not resolve, or names no slot the model
        holds: one past the group's or matrix's size raises ``IndexError`` at
        runtime, and a negative one counts from the end, which the model
        holds under its own index only. The condition then does not lower
        and is reported (``_record_unlowered``)."""
        found = self._answer_read(read)
        if found is None:
            return None
        index = [self._resolve_int_const(node, local_bindings) for node in found[1]]
        if any(i is None or not 0 <= i < extent for i, extent in zip(index, self._slot_extents(found[0]), strict=True)):
            return None
        return self._slot_choice(found[0], *index)

    def _slot_extents(self, item_id: str) -> list[int]:
        """How many slots an answer list holds along each index: a
        QuestionGroup's questions, a MatrixQuestion's rows and columns."""
        details = self.item_details[item_id]
        if self._is_question_group(item_id):
            return [details.get("questions_len") or 0]
        return [details.get("rows_len") or 0, details.get("cols_len") or 0]

    def _slots_a_read_may_take(self, read: ast.AST) -> list[BoolRef]:
        """The slots a read may name: its literal one, or, along an index a
        comprehension variable picks, every slot of the group or matrix."""
        found = self._answer_read(read)
        if found is None:
            return []
        item_id, nodes = found
        extents = self._slot_extents(item_id)
        axes = []
        for node, extent in zip(nodes, extents, strict=True):
            i = self._resolve_int_const(node, {})
            axes.append([i] if i is not None else range(extent))
        return [self._slot_choice(item_id, *index) for index in itertools.product(*axes)]

    def _slot_choice(self, item_id: str, *index: int) -> BoolRef:
        """Whether answer ``index`` of QuestionGroup ``item_id`` (one index),
        or cell ``(row, col)`` of MatrixQuestion ``item_id``, is unanswered:
        a free Bool like ``_skipped_choice``, one per slot (an item a codeBlock
        writes gets none, ``_answer_cells``, except a matrix cell no store may
        reach, ``_unwritten_cells``). False for a cell of a written matrix a
        store may reach, which a comprehension over the matrix can name
        beside an unwritten one."""
        if item_id in self.matrices and len(index) == 2 and not self._cell_has_choice(item_id, *index):
            return BoolVal(False, self.ctx)
        key = (item_id, *index)
        choice = self._slot_choices.get(key)
        if choice is None:
            # ``@`` cannot occur in an item id, so no item or variable shares the name.
            name = "@".join(["unanswered", item_id, *(str(i) for i in index)])
            choice = self._slot_choices[key] = Bool(name, self.ctx)
        return choice

    def slot_choice(self, item_id: str, *index: int) -> BoolRef | None:
        """Whether a QuestionGroup answer ``(i)`` or a matrix cell ``(r, c)``
        read as unanswered anywhere, if any predicate modelled it
        (``_slot_choice``). A witness reads it to report the slot ``None``."""
        return self._slot_choices.get((item_id, *index))

    def _stored_outcomes(self, tree: ast.AST) -> list[str | None]:
        """The base name of every outcome store in ``tree``: ``X.outcome`` as a
        target of any kind (``=``, ``+=``, annotated, a tuple or ``for``
        target), or one answer of it, ``X.outcome[i]`` (#184). ``None`` for a
        store whose base is no bare name."""
        names: list[str | None] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
                name, _ = self._outcome_subscript(node)
                if name is not None:
                    names.append(name)
            elif isinstance(node, ast.Attribute) and node.attr == "outcome" and isinstance(node.ctx, ast.Store):
                names.append(outcome_ref_name(node))
        return names

    def _gate_may_reopen(self, item_id: str) -> bool:
        """Whether the walk may skip ``item_id`` at its place and ask it after
        a codeBlock store opens its gate (#2806): ``_reopenable_items``."""
        return item_id in self._reopenable_items()

    def _reopenable_items(self) -> frozenset[str]:
        """The items whose gate (preconditions, and a Roster member's
        ``iterateOver``) reads an answer or a variable some code writes, or
        an answer of another such item, to a fixed point (#2806). Wider than
        the walk's ``_re_askable``, which needs an order no build has when the
        first block is read: a write before the item's place counts too, and
        so does every variable any code binds (a ``match`` capture included,
        ``_all_bound_code_names``); a store into or ``del`` of a subscript or
        attribute, or a method call, changes the answer of the item it is
        made on (``del s.outcome[0]``, ``s.outcome.reverse()``), and made on
        anything but an item (``answers[0] = 1``, ``answers.sort()`` on an
        alias of a list answer) may change every answer, as for
        ``_may_store_through_an_alias``. So too inside a function or lambda
        codeInit defines: a codeBlock may call it on an answer
        (``flip(s.outcome)``). Computed once."""
        if self._reopenable is None:
            written = set(self._code_written_items()) | set(self._assigned_names())
            init = self._parsed(self.state.get_code_init() or "", "exec")
            scopes: list[ast.AST] = [
                node
                for node in (ast.walk(init) if init is not None else ())
                if isinstance(node, (ast.FunctionDef, ast.Lambda))
            ]
            for code in [item.get("codeBlock") or "" for item in self.state.get_all_items()]:
                tree = self._parsed(code, "exec")
                if tree is not None:
                    scopes.append(tree)
            for scope in scopes:
                for node in ast.walk(scope):
                    if isinstance(node, (ast.Subscript, ast.Attribute)) and not isinstance(node.ctx, ast.Load):
                        base = _store_base(node)
                    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                        base = _store_base(node.func.value)
                    else:
                        continue
                    if isinstance(base, ast.Name) and base.id in self.item_details:
                        written.add(base.id)
                    else:
                        written |= set(self.item_details)
            gates: dict[str, set[str]] = {}
            for item in self.state.get_all_items():
                item_id = item.get("id")
                if item_id not in self.item_details:
                    continue
                sources = list(self._gate_predicates(item_id))
                block = self.state.get_block(item["_roster_block_id"]) if item.get("_roster_block_id") else None
                if block is not None and isinstance(block.get("iterateOver"), str):
                    sources.append(block["iterateOver"])
                reads: set[str] = set()
                for source in sources:
                    tree = self._parsed(source, "eval")
                    if tree is not None:
                        reads |= name_reads(tree) | outcome_reads(tree)
                if reads:
                    gates[item_id] = reads
            reopen: set[str] = set()
            changed = True
            while changed:
                changed = False
                for item_id, reads in gates.items():
                    if item_id not in reopen and reads & (written | reopen):
                        reopen.add(item_id)
                        changed = True
            self._reopenable = frozenset(reopen)
        return self._reopenable

    def _code_written_items(self) -> set[str]:
        """Items whose outcome codeInit or a codeBlock stores to (any ``X.outcome``
        target: ``=``, ``+=``, a tuple or ``for`` target, or one answer of it,
        ``X.outcome[i] = v``), computed once: their
        None-ness can change mid-walk. A store through anything but an item id
        (``alias.outcome = 1``) may write each item an alias can hold
        (``_aliased_items``), so then those count too."""
        if self._code_written is None:
            written: set[str] = set()
            for code in [self.state.get_code_init() or ""] + [
                item.get("codeBlock") or "" for item in self.state.get_all_items()
            ]:
                tree = self._parsed(code, "exec")
                if tree is None:
                    continue
                for name in self._stored_outcomes(tree):
                    if name in self.item_details:
                        written.add(name)
                    else:
                        written |= self._aliased_items
            self._code_written = written
        return self._code_written

    def get_constraints(self) -> list[BoolRef]:
        """Get all Z3 constraints."""
        return self.constraints

    def _variable_readers(self, var_name: str) -> set[str]:
        """Items whose own or block conditions (or Roster ``iterateOver``)
        read ``var_name``, by the text census the order is computed from."""
        return self.topology.asking.census.readers(var_name)

    def _variable_item_writers(self, var_name: str) -> list[str]:
        """Items whose codeBlock may bind ``var_name`` (codeInit excluded), by
        the text census the order is computed from."""
        return self.topology.asking.census.item_binders(var_name)

    def accumulator_variables(self) -> set[str]:
        """Variables read in file order (D91, #1891): the asking order's, so
        the model and the walk agree on who takes part."""
        return set(self.topology.accumulators)

    def get_dependency_graph(self) -> dict[str, set[str]]:
        """What the lowering read, with item nodes and ``var:`` nodes (see
        ``dependency_graph``). Nothing orders by it: the asking order is the
        text census's (``topology``)."""
        return {k: v.copy() for k, v in self.dependency_graph.items()}

    def get_all_z3_vars(self) -> dict[str, ExprRef]:
        """Get all Z3 variables (SSA versions, scalar item outcomes, Range ends, matrix cells).

        Every entry is keyed by its Z3 name (``var@{name}@{n}``, ``item_{id}``,
        ``item_{id}@lo`` / ``@hi``, ``item_{id}@{r}@{c}``, …), which no two
        variables share (#1783, #1798). The ``z3_vars`` / ``item_vars`` keys
        would collide: variable ``q`` version 0 and Question ``q_0`` are both
        ``q_0``.
        """
        all_vars = {str(var): var for var in self.z3_vars.values()}
        all_vars.update((str(var), var) for var in self.item_vars.values())
        for pair in self.item_pairs.values():
            for end in pair:
                all_vars[str(end)] = end
        for cells in self.item_cells.values():
            for cell_var in cells.values():
                all_vars[str(cell_var)] = cell_var
        return all_vars

    def _conjoin(self, exprs: list[BoolRef]) -> BoolRef:
        """Conjoin a list of Z3 booleans into one expression.

        Empty → ``BoolVal(True, ctx)`` (the identity of conjunction); a single
        element is returned as-is (no redundant ``And`` wrapper); otherwise
        ``And(*exprs)``. Centralizes the repeated empty/single/many shape used
        by ``get_domain_base`` / ``get_full_base`` / ``compile_conditions``.
        """
        if not exprs:
            return BoolVal(True, self.ctx)
        if len(exprs) == 1:
            return exprs[0]
        return And(*exprs)

    @staticmethod
    def _disjoin(exprs: list[BoolRef]) -> BoolRef:
        """Disjoin a non-empty list of Z3 booleans: a single element as-is,
        otherwise ``Or(*exprs)``. Callers handle the empty list themselves."""
        return exprs[0] if len(exprs) == 1 else Or(*exprs)

    def get_domain_base(self) -> BoolRef:
        """
        Get domain-only base constraint B as defined in the thesis.

        B := ∧_i D_i(S_i) where D_i(S_i) are domain constraints:
        - min/max for Editbox/Slider controls
        - enumeration for Radio/Dropdown controls
        - a bitmask (sum of distinct keys) for Checkbox controls

        This is the correct B for use in:
        - Global validation: F = B ∧ ∧(P_i ⇒ Q_i)
        - Path-based validation: A_i = B ∧ ∧{j∈Pred(i)}(P_j ⇒ Q_j)

        Per-item *precondition reachability* uses ``get_reachability_base``
        instead (B plus frozen-variable constants); ``get_full_base`` drives the
        postcondition / global-Q checks.
        """
        return self._conjoin(self.domain_constraints)

    def _frozen_variable_names(self) -> set[str]:
        """Names of *frozen* variables: assigned in codeInit and never
        reassigned by any codeBlock.

        The primary oracle is ``version_history`` — every genuine SSA assignment
        records its ``context_id`` there (``"__init__"`` for codeInit, else the
        owning item id). A variable is a frozen candidate iff it has at least one
        recorded assignment and every one is a codeInit assignment: it then holds
        its initializer constant for the entire run. A single codeBlock ``Name``
        assignment (any non-``__init__`` context) un-freezes it — the variable is
        *produced* and its runtime value is not statically a constant.

        SSA only records plain ``ast.Name`` assignment targets, so a codeInit
        variable a codeBlock rebinds ONLY through a tuple/list unpack, for-loop
        target, walrus, or ``with ... as`` leaves ``version_history`` all
        ``__init__`` and would look frozen — pinning a stale constant into
        ``get_reachability_base`` and misclassifying its gates. To close that,
        any name bound by any codeBlock (``_all_bound_code_names`` excluding
        codeInit) is additionally excluded: it too is produced, not frozen.
        """
        codeblock_bound = self._all_bound_code_names(include_init=False)
        return {
            var_name
            for var_name, history in self.version_history.items()
            if history
            and all(context_id == "__init__" for _, context_id in history)
            and var_name not in codeblock_bound
        }

    def get_reachability_base(self) -> BoolRef:
        """Reachability base for precondition classification: B ∧ frozen-var
        constants.

        Domain base B conjoined with the codeInit constant constraints of every
        *frozen* variable (see ``_frozen_variable_names``). A frozen variable is
        a compile-time constant for the whole run, so a gate referencing it is
        statically decidable — ``get_domain_base`` alone leaves it a free symbol,
        which is why a permanently-false gate (e.g. ``has_partner == 1`` over a
        frozen ``has_partner = 0``) would classify CONDITIONAL under the
        domain-only base.

        Only frozen variables contribute: a *produced* variable (any codeBlock
        assignment) keeps a free codeInit version so its gate stays CONDITIONAL,
        exactly as before. The constants themselves already live in
        ``codeblock_constraints`` (hence the full base) — this accessor conjoins
        only the frozen subset onto the domain base, leaving ``get_full_base``
        untouched.

        A code-written answer's versions (``_version_answer``, #2257) enter it
        too, as the submitted answer's domain does: a gate on a written total
        keeps the verdict its written value gives (``q_total.outcome > 10`` over two answers of at most 5 is
        NEVER), and a gate after two writes is decided on the last. What a
        written value reads of a produced variable stays free here, so such a
        version is free with it; where the walk may order the writes
        differently from the build, they stay out (``_held_answer_constraints``).
        """
        frozen = self._frozen_variable_names()
        frozen_constraints: list[BoolRef] = []
        for var_name in frozen:
            frozen_constraints.extend(self.codeinit_constant_constraints.get(var_name, []))
        return self._conjoin(
            list(self.domain_constraints)
            + frozen_constraints
            + self._accumulator_reachability()
            + self._held_answer_constraints()
        )

    def _held_answer_constraints(self) -> list[BoolRef]:
        """The code-written answer versions' write constraints (#2257) both
        bases hold, computed once after the build: each version's value is
        lowered over what the build had written before it, which is the
        walk's state only where the walk runs the writers in the build's
        order. So none on a dependency cycle (#1979: the order breaks one of
        its edges, so a member may read an item the walk asks later; kept
        conservative), and none whose
        value reads an accumulator (#1891: the walk keeps only its
        participants in file order, so a writer taking no part in it may run
        on either side of the version it read). A version left out is free,
        and so is every later one that keeps it: wider, never a false NEVER
        or INFEASIBLE. Before the build is complete none is held."""
        if not self._built:
            return []
        if self._held_answers is None:
            coded = [
                answered == self._disjoin(list(self._pre_stores[item_id].values()))
                for item_id in sorted(self._pre_stores)
                if (answered := self._code_answered(item_id)) is not None
            ]
            if self.topology.has_cycles:
                self._held_answers = []
            else:
                accumulated = {
                    _ssa_symbol(name, version)
                    for name in self.accumulator_variables()
                    for version in [0, *(v for v, _ in self.version_history.get(name, []))]
                }
                self._held_answers = [
                    constraint
                    for constraint in self._answer_constraints + coded
                    if not accumulated & _constant_names(constraint)
                ]
        return self._held_answers

    def _accumulator_reachability(self) -> list[BoolRef]:
        """Each accumulator version as its writers produce it, for precondition
        reachability (#1891): a counter-bounded gate is verified where the walk
        keeps the counter's writers in file order.

        A precondition reads an accumulator at the file-order prefix its item
        sees (``_runtime_versions``; the asking order keeps its participants
        in file order, ``asking_order.file_order_dependencies``). Version ``x@j`` written by item ``W`` is
        ``If(ran@W, value, x@before)``, ``x@before`` being the version at
        ``W``'s submission: a skipped item's codeBlock does not run, so
        ``ran@W`` is a free Bool for an item with any effective precondition
        and True for an ungated one; codeInit versions are their constants.
        Only for an accumulator whose item writers are all plain items (no
        Roster, capped-Group or otherwise conditionally present writer, whose
        codeBlock runs per iteration or per draw) and that no codeBlock the
        build leaves unlowered assigns or that a codeBlock deletes
        (``_unmodelled_writers``, a ``del``): any other keeps its free versions, wider,
        never a false NEVER. An accumulator with a writer the walk may skip at
        its place and ask later (``_re_askable``) that has a later writer of
        the same accumulator in navigation order keeps only its codeInit
        versions (#2835): the walk can run that write after the later
        writer's, which the file-order chain does not hold, whatever the
        writer's control, while codeInit runs before every item in any order.
        A counter that only grows and gates its writers only by upper bounds
        on itself (``_climbing_counters``, #2839) has every writer asked at its
        place, so the article's block counter keeps its chain. A value that reads
        ANOTHER accumulator its writer takes no part in is left free too: the
        codeBlock read that accumulator
        at its file-order version, but nothing keeps the walk in file order
        between that writer and the other accumulator's writers, so the version
        it read need not be the one the walk gives it. Other produced variables
        stay out: their verdicts do not move. Computed once, after the build.
        """
        if not self._built:
            return []
        if self._accumulator_constraints is not None:
            return self._accumulator_constraints
        accumulators = self.accumulator_variables()
        participants = {
            name: self._variable_readers(name) | set(self._variable_item_writers(name)) for name in accumulators
        }
        reordered_accumulators = self._reordered_accumulators()
        late_valued = self._late_valued_writes()
        constraints: list[BoolRef] = []
        for var_name in sorted(accumulators):
            writers = self._variable_item_writers(var_name)
            if self._unmodelled_writers(var_name) or not all(self._plain_writer(writer) for writer in writers):
                continue
            reordered = var_name in reordered_accumulators
            for name, version, context, value, deps in self._assignment_values:
                if name != var_name or (reordered and context != "__init__"):
                    continue
                current = self.z3_vars[_ssa_key(var_name, version)]
                if value is not None and value.sort() != current.sort():
                    value = None
                if (var_name, version) in late_valued:
                    value = None
                if value is not None and context != "__init__" and any(
                    dep.startswith("var:")
                    and dep[len("var:"):] in accumulators
                    and dep[len("var:"):] != var_name
                    and context not in participants[dep[len("var:"):]]
                    for dep in deps
                ):
                    value = None
                if context == "__init__":
                    if value is not None:
                        constraints.append(current == value)
                    continue
                before_version = self._submission_versions.get(context, {}).get(var_name)
                before = (
                    self.z3_vars.get(_ssa_key(var_name, before_version)) if before_version is not None else None
                )
                constraints.extend(_gated_write(current, value, before, self._writer_ran(context)))
        self._accumulator_constraints = constraints
        return constraints

    def _reordered_accumulators(self) -> frozenset[str]:
        """Accumulators with a writer the walk may skip at its place and ask
        later (``_asked_late``) that has a later writer of the same
        accumulator in navigation order (#2835): the walk can run that write
        after the later writer's, so neither base may chain their versions in
        file order (``_accumulator_reachability``, ``get_full_base``). Empty
        until the build is done, since re-askability reads every write."""
        if not self._built:
            return frozenset()
        if self._reordered is None:
            position = self._navigation_index()
            reordered = set()
            for var_name in self.accumulator_variables():
                writers = self._variable_item_writers(var_name)
                last = max((position.get(writer, -1) for writer in writers), default=-1)
                if any(position.get(writer, -1) < last and self._asked_late(writer, var_name) for writer in writers):
                    reordered.add(var_name)
            self._reordered = frozenset(reordered)
        return self._reordered

    def _asked_late(self, writer: str, var_name: str) -> bool:
        """Whether the walk may ask ``writer`` of accumulator ``var_name``
        after its place, as its chain sees it: ``_re_askable``, except for a
        climbing counter (``_climbing_counters``, #2839), whose writers the
        walk always asks at their place. Every late read (``_late_written``)
        keeps ``_re_askable``."""
        return var_name not in self._climbing_counters() and self._re_askable(writer)

    def _late_valued_writes(self) -> frozenset[tuple[str, int]]:
        """``(accumulator, version)`` of each write whose chain is kept but
        whose writer the walk may skip at its place and ask later
        (``_asked_late``; only the last writer, else the accumulator is
        reordered) and whose value reads anything but the accumulator itself
        (#2835): asked late, the block reads that variable or answer as a later
        item left it, not at the file-order version the value was lowered at,
        so where it ran the version is free. Its own accumulator is safe to
        read: no writer of it runs after its place."""
        if not self._built:
            return frozenset()
        if self._late_valued is None:
            reordered = self._reordered_accumulators()
            self._late_valued = frozenset(
                (name, version)
                for name, version, context, _value, deps in self._assignment_values
                if name in self.accumulator_variables()
                and name not in reordered
                and context != "__init__"
                and self._asked_late(context, name)
                and deps - {f"var:{name}"}
            )
        return self._late_valued

    def _unmodelled_writers(self, var_name: str) -> list[str]:
        """Items whose codeBlock changes ``var_name`` in a way no SSA version
        records: a codeBlock binding it that the build did not lower (every
        item's is lowered since #2003, a Textarea's included, so this is a
        safety net for any writer a later change leaves out), or any
        codeBlock deleting it (``del x`` unbinds it, so a later read raises,
        while the model keeps the previous version). The model cannot see such
        a change, so an accumulator it touches is left open, never bounded."""
        modelled = {context for context, _ in self._variable_writers.get(var_name, ()) if self._item_code(context)}
        unseen: list[str] = []
        for item in self.state.get_all_items():
            item_id, code = item.get("id"), item.get("codeBlock")
            if not item_id or not code:
                continue
            tree = self._parsed(code, "exec")
            if tree is None:
                continue
            deleted = any(
                isinstance(node, ast.Name) and isinstance(node.ctx, ast.Del) and node.id == var_name
                for node in ast.walk(tree)
            )
            if deleted or (item_id not in modelled and var_name in self._collect_leaking_bound_names(tree)):
                unseen.append(item_id)
        return unseen

    def _plain_writer(self, item_id: str) -> bool:
        """An item asked at most once per walk: not a Roster or capped-Group member."""
        item = self.state.get_item(item_id) or {}
        return not (
            self.is_conditionally_present(item_id)
            or item.get("_roster_block_id")
            or item.get("_group_block_id")
        )

    def _writer_ran(self, item_id: str) -> BoolRef:
        """Whether ``item_id``'s codeBlock ran: True for an ungated item, else a
        free choice (its gate may skip it, and then its codeBlock does not run),
        and never where code answered it before the walk reached it (#2259:
        it is never asked)."""
        answered = self._code_answered(item_id)
        if not self.item_details.get(item_id, {}).get("preconditions"):
            ran: BoolRef = BoolVal(True, self.ctx)
        else:
            # ``@`` cannot occur in an item id, so no item or variable shares the name.
            ran = Bool(f"ran@{item_id}", self.ctx)
        return ran if answered is None else And(Not(answered), ran)

    def get_frozen_variable_gates(self) -> dict[str, list[str]]:
        """Frozen variables that GATE logic: those read by ≥1 predicate.

        A frozen variable (``_frozen_variable_names``: assigned in codeInit,
        never reassigned by any codeBlock) is a compile-time constant, so any
        precondition/postcondition referencing it is statically decided — always
        true or always false — while looking conditional. Returns
        ``{var_name: [location_id, ...]}`` for every frozen variable named in at
        least one item- or block-level predicate, where each ``location_id`` is
        the owning item id (or the block id for a block-level condition).

        Structural only — no solver call. The polarity (always-true vs
        always-false) is irrelevant to the defect: either way the gate enforces
        nothing conditional, so the lint fires symmetrically. Precondition
        reachability (``get_reachability_base``) already CONSUMES the frozen
        constants to classify the always-false gates NEVER; this method is the
        source for the corresponding root-cause lint the issue channel emits.

        Scope: a frozen variable read ONLY inside codeBlocks (never in a
        predicate) is a plain constant, not a decided gate, and is excluded — a
        codeBlock-only dead constant is the write-only / pass-through hygiene
        lints' concern, not this one.
        """
        frozen = self._frozen_variable_names()
        if not frozen:
            return {}

        gates: dict[str, list[str]] = {}

        def _scan(location_id: str, conditions: list[dict[str, Any]] | None) -> None:
            for cond in conditions or []:
                predicate = cond.get("predicate", "")
                if not predicate:
                    continue
                tree = self._parsed(predicate, "eval")
                if tree is None:
                    continue
                names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
                for var_name in frozen & names:
                    locs = gates.setdefault(var_name, [])
                    if location_id not in locs:
                        locs.append(location_id)

        # Block-level conditions stay on the block (R25); attribute to block id.
        for block in self.state.get_blocks():
            block_id = block.get("id", "")
            _scan(block_id, block.get("precondition"))
            _scan(block_id, block.get("postcondition"))
        for item in self.state.get_all_items():
            item_id = item.get("id")
            if not item_id:
                continue
            _scan(item_id, item.get("precondition"))
            _scan(item_id, item.get("postcondition"))
        return gates

    def get_full_base(self) -> BoolRef:
        """
        Get full base constraint B_full = B ∧ codeblock_constraints.

        This includes:
        - Domain constraints D_i(S_i) from get_domain_base()
        - CodeBlock constraints from codeBlock assignments (SSA)
        - The code-written answer versions the walk's order keeps
          (``_held_answer_constraints``, #2257)

        Does NOT include precondition/postcondition implications from self.constraints,
        as those are what we're validating against.

        Use this for postcondition validation when postconditions reference
        computed variables (not just item outcomes). The codeBlock constraints
        establish the relationship between computed variables and item outcomes,
        enabling proper bounds checking.

        Example: If var1 = q1.outcome + q2.outcome (from codeBlocks),
        and q1 ∈ [0,10], q2 ∈ [10,20], then var1 ∈ [10,30].
        Without codeBlock constraints, var1 would be unconstrained.

        An accumulator the walk may write out of file order
        (``_reordered_accumulators``, #2835) keeps its codeBlock versions free
        here too: its readers read the file-order prefix, which the chain of
        gated writes would pin to a value no walk need give it. A write that
        may read a later state (``_late_valued_writes``) keeps only its
        skipped side.
        """
        reordered = self._reordered_accumulators()
        late_valued = self._late_valued_writes()
        dropped: set[int] = set()
        freed: list[BoolRef] = []
        for var_name, writes in self._variable_write_constraints.items():
            for version, current, before, ran, written in writes:
                if var_name in reordered or (var_name, version) in late_valued:
                    dropped.update(id(constraint) for constraint in written)
                if (var_name, version) in late_valued:
                    # The skipped side still holds: a block that did not run
                    # leaves the version it found.
                    freed.extend(_gated_write(current, None, before, ran))
        all_constraints = (
            list(self.domain_constraints)
            + [constraint for constraint in self.codeblock_constraints if id(constraint) not in dropped]
            + freed
            + self._held_answer_constraints()
        )
        return self._conjoin(all_constraints)

    def compile_conditions(
        self,
        item_id: str,
        conditions: list[dict[str, Any]],
        *,
        kind: ConditionKind,
        code_guard: bool = False,
    ) -> BoolRef:
        """The conjunction of the conditions that lowered (see :meth:`compile_conditions_exactly`).

        Records no coverage gap: a caller that discards exactness may compile a
        condition that is not ``item_id``'s own (the ``uninitialized_read`` lint
        compiles a codeBlock ``if`` guard), which would land as a gap against the
        item's own condition of the same index.

        ``code_guard`` compiles a codeBlock ``if`` test rather than a
        condition: a codeBlock runs plain Python, where a blank answer is
        ``None`` and not unknown, so no blank is modelled (#1784). The guard
        still sees a skip but reads a blank item in-domain, unlike the
        assignments it guards (``_CodeReads``, #1776).
        """
        return self._compile_conditions(
            item_id, conditions, kind, record_gaps=False, blank=not code_guard
        )[0]

    def compile_conditions_exactly(
        self, item_id: str, conditions: list[dict[str, Any]], *, kind: ConditionKind, record_gaps: bool = True
    ) -> tuple[BoolRef, bool]:
        """``(conjunction of the conditions that lowered, whether every one did)``.

        ``kind`` is ``"precondition"`` or ``"postcondition"``: a read that raises
        on a skipped item's None fails a precondition and waives a postcondition
        (#1775), so the two lower it differently, and so does a leaf reading a
        blank answer (#1784): a precondition lowers to its truth, a
        postcondition to its acceptance (see :meth:`compile_postcondition_truth`
        for the truth of a postcondition).

        A condition Z3 cannot express (one outside the verified grammar among
        them) lowers to ``None`` and is left out of the conjunction, so the
        formula is WIDER than the real one whenever the flag is ``False``. Its
        consumers must then refuse any verdict that only a narrower formula
        could prove: ``ItemClassifier`` claims no ALWAYS precondition and no
        TAUTOLOGICAL / globally-true postcondition on an inexact formula
        (#1164), while NEVER and INFEASIBLE, which a wider formula still
        proves, stand. Every condition left out is recorded as a coverage gap
        here, so the withheld verdict is never silent (#1815). Where an inexact
        P is an ASSUMPTION rather than the thing classified, see
        :meth:`item_implication`. A caller whose ``conditions`` are not the
        item's whole list passes ``record_gaps=False``: a gap is recorded by
        its place in that list.
        """
        return self._compile_conditions(item_id, conditions, kind, record_gaps=record_gaps)

    def compile_postcondition_truth(self, item_id: str, conditions: list[dict[str, Any]]) -> BoolRef:
        """The postconditions all evaluate True (not merely accepted).

        TAUTOLOGICAL needs truth, not acceptance (#1784): a postcondition that
        holds only because a blank leaf or a raise waived it is not one the
        answer satisfies. Being True is what a precondition lowers to (an
        unknown leaf or a raise is not True), so the postconditions are lowered
        under the precondition rule, in the owner's context.

        Its exactness is the acceptance's (:meth:`compile_conditions_exactly`):
        both lower whole exactly when the same conditions do. Records no gap;
        the acceptance records the postcondition's own.
        """
        outer, self._lowering_truth = self._lowering_truth, True
        try:
            return self._compile_conditions(item_id, conditions, "precondition", record_gaps=False)[0]
        finally:
            self._lowering_truth = outer

    def _compile_conditions(
        self,
        item_id: str,
        conditions: list[dict[str, Any]],
        kind: ConditionKind,
        *,
        record_gaps: bool,
        blank: bool = True,
    ) -> tuple[BoolRef, bool]:
        """The body of :meth:`compile_conditions_exactly`; ``record_gaps`` records
        each condition left out or read unverified as a coverage gap of
        ``item_id``; ``blank`` models blank answers (``_lower_kleene``).

        The lowering is memoised once the build is complete (#2246), because
        the classifier, the lints, the guard tree and the Global and
        Path-based formulas each compile the same item's conditions, and the
        lowering is the costly part. After the build the lowering depends only
        on the key (``_compiled_conditions``): the versions an item's own
        conditions read are fixed per item (``_enter_submission``), any other
        compile reads the final ones, and the shared choices are one per item.
        What a compile mints fresh (``_mint``: ``answered@X#n``, a code-written
        item's ``skipped@`` / ``blank@``)
        is minted again on every hit and substituted into the cached formula,
        so each compile answers a formula over its own fresh symbols, as an
        uncached compile does, and two compiles conjoined stay independent.
        Only a top-level compile is cached, never one made while another
        predicate is being lowered. A postcondition's truth is keyed apart
        from a gate of the same text: the two read the item's own answer
        differently (``_unverified_condition_reads``). A hit still records the gaps when
        ``record_gaps`` asks for them (a condition outside the grammar, a fault
        while lowering, an unverified read), so a ``record_gaps=False`` compile
        that filled the cache first never hides one (``_record_coverage_gap`` is
        de-duplicated, so a repeat records nothing twice)."""
        _require_condition_kind(kind)
        predicates = tuple(condition.get("predicate", "") for condition in conditions)
        key = (item_id, predicates, kind, blank, self._lowering_truth)
        cacheable = self._built and not self._lowering_predicate
        cached = self._compiled_conditions.get(key) if cacheable else None
        if cached is None:
            outer_minting = self._minting
            if cacheable:
                self._minting = []
            try:
                formula, exact, gaps = self._lower_conditions(item_id, predicates, kind, blank)
                minted = tuple(self._minting) if cacheable else ()
            finally:
                self._minting = outer_minting
            if cacheable:
                self._compiled_conditions[key] = (formula, exact, gaps, minted)
        else:
            formula, exact, gaps, minted = cached
            formula = self._remint(formula, minted)
        if record_gaps:
            # A condition outside the verified grammar is recorded here too, so
            # a Textarea owner's (the build pass skips it) is never silent.
            for idx, predicate in enumerate(predicates):
                construct = self._outside_grammar(predicate) if predicate else None
                if construct is not None and not self._reported_unsafe(predicate):
                    self._record_coverage_gap(item_id, kind, idx, [construct], outside_grammar=construct)
            for idx, failed, unverified in gaps:
                if failed:
                    # A fault in the lowering is a skipped condition, never a silent one.
                    self._record_coverage_gap(item_id, kind, idx, ["Error"])
                elif not unverified:
                    # Left out whole without a fault: named by its cause
                    # (the build pass names it first where it lowers the owner).
                    self._record_unlowered(item_id, kind, idx, predicates[idx])
                else:
                    # Recorded where exactness is decided, so every owner the
                    # classifier judges is covered, Textarea items included (the
                    # build pass skips them). A name that resolves to nothing is
                    # reported as one (``undefined_name``), not here again.
                    named = [name for name in unverified if not self._is_undefined_name(name)]
                    if named:
                        self._record_coverage_gap(item_id, kind, idx, [], unverified_reads=named)
        return formula, exact

    def _mint(self, make: Callable[[], Any]) -> Any:
        """A symbol (or a tuple of them) a lowering mints fresh, made by
        ``make``, which also keeps its bookkeeping (``_answered_minted``,
        ``_fresh_skip_choices``, ``_fresh_blank_choices``). While a cached
        compile lowers (``_compile_conditions``) the maker is kept with what
        it made, so a cache hit makes its own (``_remint``)."""
        made = make()
        if self._minting is not None:
            self._minting.append((made, make))
        return made

    def _remint(self, formula: BoolRef, minted: tuple[tuple[Any, Callable[[], Any]], ...]) -> BoolRef:
        """``formula`` over symbols minted for this compile in place of the
        ones its first lowering minted (``_mint``)."""
        if not minted:
            return formula
        pairs = []
        for made, make in minted:
            fresh = make()
            olds = made if isinstance(made, tuple) else (made,)
            news = fresh if isinstance(fresh, tuple) else (fresh,)
            pairs.extend(zip(olds, news, strict=True))
        return substitute(formula, *pairs)

    def _lower_conditions(
        self, item_id: str, predicates: tuple[str, ...], kind: ConditionKind, blank: bool
    ) -> tuple[BoolRef, bool, tuple[_ConditionGap, ...]]:
        """Lower ``item_id``'s ``predicates`` (``_compile_conditions``):
        ``(conjunction of those that lowered, whether every one lowered,
        each condition's gap: (index, whether its lowering failed, its
        unverified reads))``."""
        # After the build, an item's own conditions read the versions of its
        # submission, not the final ones (#1838, ``_enter_submission``). The
        # walk may ask the item later instead, once a later codeBlock made its
        # gate true (#2260): its gate is then reachable at its place or later,
        # ``P@place or P@later``, and every other condition (a postcondition,
        # its truth) reads the later state as free (``_late_versions``). A
        # codeBlock ``if`` guard (no blank model) keeps its place.
        at_submission = self._built and item_id in self._submission_versions
        late = (
            at_submission
            and blank
            and any(self._late_written(item_id))
            and any(predicates)
        )
        gate = self._gate_predicates(item_id)
        if (
            at_submission
            and blank
            and kind == "precondition"
            and predicates == gate
            and (late or self._code_answered(item_id) is not None)
        ):
            # The item's gate: asked at its place, or later (#2260); never
            # where code answered it first (#2259, ``_place_gate``).
            formula, exact, gaps = self._place_gate(item_id)
            if not late:
                self._uncoded_gates.setdefault(item_id, self._place_gates_uncoded[item_id])
                return formula, exact, gaps
            later, later_exact, later_gaps = self._lower_conditions_at(item_id, predicates, kind, blank, late=True)
            later = And(self._late_candidates[item_id], later)
            self._uncoded_gates.setdefault(item_id, Or(self._place_gates_uncoded[item_id], later))
            answered = self._code_answered(item_id)
            if answered is not None:
                later = And(Not(answered), later)
            # A gate the later state leaves out is wider there: no ALWAYS (#1815).
            return Or(formula, later), exact and later_exact, _merge_gaps(gaps, later_gaps)
        if not late:
            return self._lower_conditions_at(item_id, predicates, kind, blank, late=False)
        # Asked at its place (the gate holds there), the item's other
        # conditions read that state; asked later, a later one: one in which
        # a postcondition is accepted, its truth (lowered under the precondition
        # rule) in every one.
        formula, exact, gaps = self._lower_conditions_at(item_id, predicates, kind, blank, late=False)
        if not any(gate):
            return formula, exact, gaps
        later, later_exact, later_gaps = self._lower_conditions_at(item_id, predicates, kind, blank, late=True)
        here = self._place_gate(item_id)[0]
        candidates = self._late_candidates[item_id]
        later = And(candidates, later) if kind == "postcondition" else Implies(candidates, later)
        # A verdict the later state withholds is reported too (#1815).
        return If(here, formula, later), exact and later_exact, _merge_gaps(gaps, later_gaps)

    def late_state(self, item_id: str) -> BoolRef:
        """What holds of the state ``item_id``'s conditions read when the walk
        asks it later (``_late_versions``). A compile of some of its preconditions
        only implies them there (``_lower_conditions``), so a reader that asks where
        they held assumes this beside it. Read after such a compile."""
        return self._late_candidates.get(item_id, BoolVal(True, self.ctx))

    def _place_gate(
        self, item_id: str
    ) -> tuple[BoolRef, bool, tuple[_ConditionGap, ...]]:
        """The item's gate at its place (#2260), lowered once and shared by its
        precondition's and its other conditions' compiles (``_lower_conditions``),
        so asked-at-its-place reads one state in both; what it mints belongs to
        no compile, as a blank acceptance's does. The walk never asks an item
        a codeBlock answered before reaching it (#2259, ``_code_answered``)."""
        if item_id not in self._place_gates:
            outer_minting, self._minting = self._minting, None
            try:
                formula, exact, gaps = self._lower_conditions_at(
                    item_id, self._gate_predicates(item_id), "precondition", True, late=False
                )
            finally:
                self._minting = outer_minting
            self._place_gates_uncoded[item_id] = formula
            answered = self._code_answered(item_id)
            if answered is not None:
                formula = And(Not(answered), formula)
            self._place_gates[item_id] = (formula, exact, gaps)
        return self._place_gates[item_id]

    def answered_by_code_only(self, item_id: str) -> bool | None:
        """Whether ``item_id`` is never asked only because a codeBlock answers
        it before the walk reaches it, in every walk where its gate holds
        (#2259): its gate without that conjunct is satisfiable over the
        reachability base, and in each such world the code answered it. Such
        an item has an answer, so it is not unreachable (``code_answered_item``).

        ``None`` when a check of it was left undecided (#2561): the exemption is
        then unknown, and the caller must not report the item unreachable."""
        answered = self._code_answered(item_id)
        if answered is None:
            return False
        self.compile_conditions_exactly(item_id, self.item_details[item_id]["preconditions"], kind="precondition")
        gate = self._uncoded_gates.get(item_id)
        if gate is None:
            return False
        solver = Solver(ctx=self.ctx)
        solver.add(self.get_reachability_base(), gate)
        gate_holds = self.solver_budget.check(solver, item_id=item_id, what="code_answered")
        if gate_holds == unsat:
            return False
        if gate_holds == unknown:
            return None
        solver.add(Not(answered))
        always_coded = self.solver_budget.check(solver, item_id=item_id, what="code_answered")
        if always_coded == unknown:
            return None
        return always_coded == unsat

    def _gate_predicates(self, item_id: str) -> tuple[str, ...]:
        """The item's effective precondition predicates, as compiled for it."""
        return tuple(condition.get("predicate", "") for condition in self.item_details[item_id]["preconditions"])

    def _lower_conditions_at(
        self, item_id: str, predicates: tuple[str, ...], kind: ConditionKind, blank: bool, *, late: bool
    ) -> tuple[BoolRef, bool, tuple[_ConditionGap, ...]]:
        """``_lower_conditions`` at the item's place, or with what a later
        codeBlock may write free (``late``)."""
        compiled_conditions = []
        gaps: list[_ConditionGap] = []
        exact = True
        outer_none = self._own_none
        if (
            blank
            and kind == "precondition"
            and not self._lowering_truth
            and predicates == self._gate_predicates(item_id)
        ):
            # The gate runs before its item is answered, so a read of the
            # item's own answer in it is ``None`` for certain.
            self._own_none = item_id
        at_submission = self._built and item_id in self._submission_versions
        outer_versions = self._enter_submission(item_id, late=late) if at_submission else None
        outer_late, self._lowering_late = self._lowering_late, late
        try:
            for idx, predicate in enumerate(predicates):
                if predicate:
                    compiled = self._compile_predicate(predicate, item_id, kind, blank=blank)
                    failed, unverified = self._last_compile
                    # An unverified read (#2492) leaves the condition out
                    # whole, as one outside the grammar is: nothing is claimed
                    # through it, and its gap names what it read.
                    if compiled is None:
                        exact = False
                    else:
                        compiled_conditions.append(compiled)
                    if failed or unverified:
                        gaps.append((idx, failed, list(unverified) or None))
                    elif compiled is None and blank:
                        # Left out without a fault: named by its cause when
                        # recorded (``_record_unlowered``).
                        gaps.append((idx, False, None))
        finally:
            self._own_none = outer_none
            self._lowering_late = outer_late
            if outer_versions is not None:
                self._leave_submission(outer_versions)

        return self._conjoin(compiled_conditions), exact, tuple(gaps)

    def item_implication(self, item_id: str) -> BoolRef:
        """``P_i ⇒ Q_i`` for one item, or ``True`` when its precondition did not
        lower whole.

        ``GlobalFormula`` and ``PathBasedValidator`` ASSUME these implications
        and then claim UNSAT (``global_unsat``, accumulated dead code). An
        inexact P_i is wider than the real gate, so its implication would demand
        Q_i where the real gate is false: a STRONGER assumption, and a false
        conflict. Leaving it out only weakens the assumption, so every UNSAT
        verdict stays sound (#1164). An inexact Q_i is wider and needs no guard.

        A Roster item or a capped-Group member can be left out though P_i holds,
        and its check is then never made (#2792): the implication also assumes
        that it is presented (``_presence``), and is left out when the model
        does not hold when that is.
        """
        details = self.item_details[item_id]
        P_i, P_exact = self.compile_conditions_exactly(item_id, details["preconditions"], kind="precondition")
        if not P_exact:
            return BoolVal(True, self.ctx)
        Q_i = self.compile_conditions(item_id, details["postconditions"], kind="postcondition")
        if not self.is_conditionally_present(item_id) or not details["postconditions"]:
            return Implies(P_i, Q_i)
        presence = self._presence(item_id)
        if presence is None or item_id in self._scoped_written_items:
            # Reported by ``unmodelled_masks`` and by ``unassumed_checks``.
            return BoolVal(True, self.ctx)
        if self._always_presented(item_id, P_i, presence):
            return Implies(P_i, Q_i)
        return Implies(And(presence, P_i), Q_i)

    def unassumed_checks(self) -> list[str]:
        """The Roster items and capped-Group members whose postconditions
        ``item_implication`` leaves out because code writes their answer, in
        file order: each is reported by name (``inexact_condition``)."""
        return [
            item_id
            for item_id in self.item_order
            if item_id in self._scoped_written_items and self.item_details[item_id]["postconditions"]
        ]

    @functools.cached_property
    def _scoped_written_items(self) -> frozenset[str]:
        """The Roster items and capped-Group members whose answer code writes.
        Code that answers one first leaves its check unmade, and no version of
        a scoped answer says when (``_versions_answer``). Read once the build
        is done, like the two cached properties below."""
        return frozenset(filter(self.is_conditionally_present, self._code_written_items()))

    def _presence(self, item_id: str) -> BoolRef | None:
        """When a conditionally present item whose gate holds is presented:
        its Roster asks an iteration (``_lower_roster_masks``), or its Group's
        cap still has a slot. ``None`` when the model does not hold it.

        A Group asks the first ``count`` members whose gate holds, in file order
        (``FlowProcessor._group_reach_decision``), so a member is certain of its
        slot while fewer than ``count`` of its rivals' gates hold. Each rival's
        gate is taken at its widest (one that did not lower whole, or that code
        may have answered first), which only counts more rivals and so claims
        the slot less often."""
        if item_id not in self._presences:
            block_id = (self.state.get_item(item_id) or {}).get("_roster_block_id")
            self._presences[item_id] = (
                self._roster_presence.get(block_id) if block_id else self._drawn_within_cap(item_id)
            )
        return self._presences[item_id]

    def _drawn_within_cap(self, item_id: str) -> BoolRef | None:
        """``_presence`` of a capped-Group member; ``None`` for any other item."""
        if item_id not in self._cap_rivals:
            return None
        rivals, cap = self._cap_rivals[item_id]
        if len(rivals) < cap:
            return BoolVal(True, self.ctx)
        one, none = IntVal(1, self.ctx), IntVal(0, self.ctx)
        taken = []
        for rival in rivals:
            gate = self.compile_conditions(rival, self.item_details[rival]["preconditions"], kind="precondition")
            taken.append(If(Or(gate, self._uncoded_gates.get(rival, gate)), one, none))
        return Sum(taken) < cap

    @functools.cached_property
    def _cap_rivals(self) -> dict[str, tuple[list[str], int]]:
        """Per capped-Group member, the others that may take a slot of the cap
        before it, and the cap. A member whose gate may open later is drawn
        after the ones that follow it, so every other member is its rival."""
        rivals: dict[str, tuple[list[str], int]] = {}
        for members in self._capped_group_blocks().values():
            ids = [member["id"] for member in members]
            for index, member in enumerate(members):
                late = self._re_askable(member["id"]) or any(self._late_written(member["id"]))
                others = ids[:index] + (ids[index + 1 :] if late else [])
                rivals[member["id"]] = (others, member.get("_group_count") or 0)
        return rivals

    @functools.cached_property
    def _entry_solver(self) -> Solver:
        """The solver of ``_always_presented``: the full base, to which it adds the
        items' implications in file order, each once."""
        solver = Solver(ctx=self.ctx)
        solver.add(self.get_full_base())
        return solver

    def _always_presented(self, item_id: str, gate: BoolRef, presence: BoolRef) -> bool:
        """Whether every walk that passes the checks before ``item_id`` and its
        ``gate`` presents it. The Global and Path-based formulas hold the
        answers' domains only, so a variable the Roster's mask or a rival's gate
        reads (``m = x.outcome + 1``) is free there and could always leave the
        item out; proven here over the full base, the item's check applies as an
        ordinary item's does (#2792). Undecided claims nothing.

        A Roster is asked about first, without a gate, and once: the checks
        of its own items add nothing, since none is made where the Roster is
        empty. Only where some walk skips it is each item's gate tried.
        """
        if is_true(presence):
            return True
        block_id = self.state.get_item(item_id).get("_roster_block_id")
        if item_id not in self._entered:
            solver = self._entry_solver
            # The implications of the items before this one. Building one may
            # ask this of an earlier item, whose prefix is then already held.
            while (earlier := self.item_order[self._entry_prefix]) != item_id:
                implication = self.item_implication(earlier)
                solver.add(implication)
                self._entry_prefix += 1

            def skipped(*conditions: BoolRef) -> bool:
                with pushed(solver):
                    solver.add(Not(presence), *conditions)
                    return self.solver_budget.check(solver, item_id=item_id, what="presented") != unsat

            if block_id and block_id not in self._always_entered:
                self._always_entered[block_id] = not skipped()
            self._entered[item_id] = self._always_entered.get(block_id, False) or not (
                (block_id and is_true(gate)) or skipped(gate)
            )
        return self._entered[item_id]

    def _lower_predicate(
        self, tree: ast.AST, context: str, kind: ConditionKind, *, blank: bool = True
    ) -> BoolRef | None:
        """Lower one predicate, with the None tests it may model (``_lower_none_test``),
        the skipped items it can see (``_skippable_reads``) and, when ``blank``,
        the items it may read blank (``_lower_kleene``); ``None`` when it does
        not lower whole, or reads a variable version or an answer that is no
        verified whole number (``_unverified_condition_reads``).

        Each node lowers two-sided (``_Outcome``, #1779), so a raise on a
        skipped item's None (#1775) is exact wherever it sits, and the kind
        applies once at the root: a precondition lowers to the condition being
        True (a blank leaf, like a raise, fails it); a postcondition to its
        acceptance, not False (a blank leaf, like a raise, waives it), #1784,
        unless the raise is on the item's own missing answer (#3005).

        Every raise of a predicate that lowers sits on a condition leaf
        (``_place_raises``). One that cannot be placed occurs only in a
        codeBlock ``if`` test (no ``blank`` model), which the verified
        condition grammar does not judge: the test is then left out whole. In
        a condition, which that grammar judged first, it is a fault
        (``_UnplacedRaise``), reported as one and never lowered wider or
        narrower than the runtime.

        Re-entrant through the helpers it calls; the state it sets is restored.
        """
        outer = (
            self._none_guarded,
            self._predicate_answered,
            self._predicate_reads_variables,
            self._predicate_skipped,
            self._lowering_predicate,
            self._predicate_slot_safe,
            self._predicate_list_none,
            self._predicate_blank,
            self._model_blank,
            self._predicate_context,
        )
        try:
            self._predicate_context = context
            self._none_guarded, self._predicate_answered = none_guarded_outcomes(tree), {}
            self._predicate_reads_variables = bool(name_reads(tree) - outcome_reads(tree))
            self._lowering_predicate = True
            self._predicate_blank, self._model_blank = {}, blank
            unverified = self._unverified_condition_reads(
                tree, context, own_submitted=kind == "postcondition" or self._lowering_truth
            )
            if unverified:
                if self._unverified_reads is not None:
                    self._unverified_reads.extend(name for name in unverified if name not in self._unverified_reads)
                return None
            safe, raising, parents = self._skippable_reads(tree, context)
            list_raising, slot_raising, self._predicate_slot_safe, none_tested = self._answer_list_reads(
                tree, context, parents
            )
            scalar_raised = {item_id for item_id, _ in raising}
            raised = sorted(scalar_raised | {item_id for item_id, _ in list_raising})
            skippable_lists = {item for item in none_tested if self._whole_answer_skippable(item, context)}
            choices = {
                item_id: self._skipped_choice(item_id)
                for item_id in sorted(safe | set(raised) | skippable_lists)
            }
            # A raising read's item is skip-aware wherever Python reads it
            # without raising too (a chain's ``==`` clause, ``_leaf_raise``).
            self._predicate_skipped = {item_id: choices[item_id] for item_id in safe | scalar_raised}
            self._predicate_list_none = {
                item: self._answer_list_none(item, context, choices) for item in none_tested
            }
            # An unbound variable raises at any read, as evaluating it does (#2258).
            unbound_reads = self._unbound_reads(tree, context, parents, choices)
            placed, placed_slots, unplaced = self._place_raises(
                raising, list_raising + unbound_reads, slot_raising, choices, parents, context
            )
            self._predicate_slot_safe = self._predicate_slot_safe | placed_slots
            lowered = self._lower_kleene(tree, context, placed)
            if lowered is None:
                return None
            if unplaced:
                if blank:
                    raise _UnplacedRaise(context, kind)
                return None
            return lowered.true if kind == "precondition" else lowered.admitted
        finally:
            (
                self._none_guarded,
                self._predicate_answered,
                self._predicate_reads_variables,
                self._predicate_skipped,
                self._lowering_predicate,
                self._predicate_slot_safe,
                self._predicate_list_none,
                self._predicate_blank,
                self._model_blank,
                self._predicate_context,
            ) = outer

    def _answer_list_none(self, item_id: str, context: str, choices: dict[str, BoolRef]) -> BoolRef:
        """When a None-tested QuestionGroup or MatrixQuestion is ``None``: skipped
        (``_whole_answer_skippable``), or shown and left blank
        (``_blank_choice``; never the condition's own item, which the runtime
        reads the Python way). Each has at least one of the two."""
        parts = [choices[item_id]] if item_id in choices else []
        if self._model_blank and item_id != context:
            parts.append(self._blank_choice(item_id))
        return self._disjoin(parts)

    def _lower_kleene(
        self,
        node: ast.AST,
        context: str,
        placed: dict[int, list[_PlacedRaise]],
    ) -> _Outcome | None:
        """Lower ``node`` to its runtime outcome (``_Outcome``) with Kleene
        semantics for blank answers (#1784) and Python's for raises (#1779).

        Mirrors ``FlowProcessor._parse_condition`` / ``_evaluate_three_valued``:
        the runtime splits a condition through its top-level ``and`` / ``or`` /
        ``not`` only, and a leaf (anything else, an ``any([...])`` or a
        comprehension included) that reads an item shown and left blank is
        unknown. So this recurses through exactly those nodes and lowers each
        leaf once with ``_ast_to_z3_bool``, never wrapping inside it.

        A leaf ``L`` with blank operands ``B`` and raise ``R`` (``placed``,
        ``_leaf_raise``) is True on ``Not(B) ∧ Not(R) ∧ L``, accepted (not
        False) on ``B ∨ R ∨ L``, and raises on ``Not(B) ∧ R``: a blank leaf is
        unknown before anything is evaluated. Junctions combine as the runtime
        short-circuits (``_outcome_junction``, ``_outcome_not``).
        """
        if isinstance(node, ast.BoolOp):
            parts = [self._lower_kleene(value, context, placed) for value in node.values]
            # All operands or nothing (#1164, see ``_ast_to_z3_bool``).
            if any(part is None for part in parts):
                return None
            return _outcome_junction(isinstance(node.op, ast.And), parts)  # type: ignore[arg-type]
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            operand = self._lower_kleene(node.operand, context, placed)
            return None if operand is None else _outcome_not(operand)
        leaf = self._text_leaf(node)
        if leaf is None:
            leaf = self._ast_to_z3_bool(node, context)
        if leaf is None:
            return None
        raises = refuses = None
        own_only = False
        if id(node) in placed:
            raises = self._leaf_raise(node, placed[id(node)], context)
            if raises is None:
                return None
            own = [read for read in placed[id(node)] if read[3]]
            others = [read[2] for read in placed[id(node)] if not read[3]]
            own_only = not others
            if own_only:
                refuses = raises
            elif own:
                # Another item's None in the leaf keeps the waiver: filling
                # this answer in may not let the check run.
                refuses = And(self._leaf_raise(node, own, context), Not(self._disjoin(others)))
        blanks = [self._blank_choice(item_id) for item_id in sorted(self._blank_operands(node, context))]
        if self._model_blank:
            # A variable the runtime marked unknown makes the leaf unknown as a
            # blank answer does (#1044, #1844): FlowProcessor's leaf variables.
            leaf_variables = name_reads(node) - outcome_reads(node) - none_tested_names(node)
            blanks.extend(
                mark for name in sorted(leaf_variables) if (mark := self._variable_mark(name)) is not None
            )
        any_blank = self._disjoin(blanks) if blanks else None
        fails = [f for f in (any_blank, raises) if f is not None]
        if not fails:
            return _Outcome(leaf, leaf, settled=True)
        if raises is not None and any_blank is not None:
            raises = And(Not(any_blank), raises)
            refuses = None if refuses is None else And(Not(any_blank), refuses)
        own_only = own_only and any_blank is None
        return _Outcome(And(*[Not(f) for f in fails], leaf), Or(*fails, leaf), raises, refuses=refuses, settled=own_only)

    def _text_leaf(self, leaf: ast.AST) -> BoolRef | None:
        """The truth of a condition leaf that compares a Textarea's answer with
        whole numbers (#2241), or None when ``leaf`` is not that shape.

        Free text has no Int (``_ast_to_z3``), so such a leaf is decided on
        its own and the rest of the condition still lowers: a contradiction on
        a coded answer beside it stays provable. The shape is one ``==`` /
        ``!=`` with a whole-number literal, or ``in`` / ``not in`` a literal
        list of them, on ``t.outcome`` (``_literal_values``: a negative
        number counts). An answer to a Textarea is a string
        (``domain_validator``) and a skipped one is ``None``; neither equals
        a number and neither raises here, so ``t.outcome == 1`` and
        ``t.outcome in [1, 2]`` are False, ``!=`` / ``not in`` True (so is
        ``in []`` whatever writes it). A blank answer still makes the leaf
        unknown (``_lower_kleene``). A Textarea a codeBlock or codeInit stores
        into may hold a number, so there the leaf is not decided and does not
        lower. A comparison of the text with text is outside the verified
        grammar and never reaches the lowering (``_outside_grammar``).
        """
        if not (isinstance(leaf, ast.Compare) and len(leaf.ops) == 1):
            return None
        op, (left, right) = leaf.ops[0], (leaf.left, leaf.comparators[0])
        if isinstance(op, (ast.Eq, ast.NotEq)):
            item_id = self._is_textarea_outcome_ref(left)
            other = right
            if item_id is None:
                item_id, other = self._is_textarea_outcome_ref(right), left
            values = self._literal_values(other, scalar=True) if item_id is not None else None
        elif isinstance(op, (ast.In, ast.NotIn)):
            item_id = self._is_textarea_outcome_ref(left)
            values = self._literal_values(right, scalar=False) if item_id is not None else None
        else:
            return None
        # ``t.outcome == None`` is a None test (``_lower_none_test``).
        if values is None or not all(type(value) is int for value in values):
            return None
        negated = isinstance(op, (ast.NotEq, ast.NotIn))
        if values and item_id in self._code_written_items():
            return None
        return BoolVal(negated, self.ctx)

    @staticmethod
    def _literal_values(node: ast.AST, *, scalar: bool) -> list[Any] | None:
        """The values ``node`` evaluates to as a literal: one value when
        ``scalar``, else the members of a list, tuple or set literal; None for
        anything else. Each value is a string, a number or None (anything else,
        a nested list included, is no literal here). ``ast.literal_eval``
        folds what Python folds at parse time, so ``-1`` and ``[-1, 99]`` count."""
        if not scalar and not isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return None
        try:
            value = ast.literal_eval(node)
        except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
            return None
        members = [value] if scalar else list(value)
        if not all(m is None or isinstance(m, (str, int, float)) for m in members):
            return None
        return members

    def _blank_operands(self, leaf: ast.AST, context: str) -> set[str]:
        """The items whose blank answer makes ``leaf`` unknown (#1784): what it
        reads as ``X.outcome`` (``FlowProcessor``'s leaf operands), less what
        the leaf tests against None (it says what None means), what the
        predicate None-guards (its guard leaf carries the blank and settles
        the predicate as Kleene does), and the condition's own item (the
        runtime excludes it from the unknowns)."""
        if not self._model_blank:
            return set()
        reads = outcome_reads(leaf) - none_tested_outcomes(leaf) - self._none_guarded - {context}
        return {item_id for item_id in reads if self._blank_candidate(item_id)}

    def _compile_predicate(
        self, predicate: str, context: str, kind: ConditionKind, *, blank: bool = True
    ) -> BoolRef | None:
        """Compile a predicate string to its Z3 formula, or ``None`` when it does
        not lower whole (``_lower_predicate``).

        Whether it failed is its own, left in ``_last_compile``: a compile
        nested in another (a postcondition's blank acceptance,
        ``_blank_acceptance``) restores the outer one's on the way out. What it
        read that is no verified whole number (``_unverified_condition_reads``,
        #2492) is its own too, and is added to the outer compile's, since its
        formula is part of the outer one."""
        outer_failed = self._compile_failed
        outer_unverified, self._unverified_reads = self._unverified_reads, []
        self._compile_failed = False
        try:
            # Without blanks this is a codeBlock's test, read as it was written.
            tree = self.condition_tree(predicate) if blank else self._parsed(predicate, "eval")
            if tree is None:
                # ``unsafe_code`` reports a predicate that does not parse.
                return None
            if blank and self._outside_grammar(predicate) is not None:
                # The build reported it (``_build_condition_constraint``). A
                # compile without blanks is a codeBlock ``if`` test
                # (``compile_conditions(code_guard=True)``): the codeBlock
                # grammar, which the lowering holds, judges it, not this one.
                return None
            return self._lower_predicate(tree.body, context, kind, blank=blank)
        except Exception as e:
            self.logger.error(f"Error compiling a predicate in context {context}: {type(e).__name__}")
            self._compile_failed = not self._reported_unsafe(predicate)
            return None
        finally:
            failed, unverified = self._compile_failed, self._unverified_reads or []
            self._last_compile = (failed, unverified)
            if outer_unverified is not None:
                outer_unverified.extend(name for name in unverified if name not in outer_unverified)
            self._compile_failed = outer_failed
            self._unverified_reads = outer_unverified

    def debug_dump(self) -> str:
        """Generate debug output."""
        lines = []
        lines.append("=" * 60)
        lines.append("SSA BUILDER DEBUG DUMP")
        lines.append("=" * 60)

        lines.append(f"\n📊 SSA Versions ({len(self.version_map)} variables):")
        for var, version in sorted(self.version_map.items()):
            lines.append(f"  {var}: current version = {version}")
            if var in self.version_history:
                for v, ctx in self.version_history[var]:
                    lines.append(f"    v{v} at {ctx}")

        lines.append(f"\n📦 Item Variables ({len(self.item_vars)} items):")
        resolved_deps = self.topology.dependencies
        for item_id in sorted(self.item_vars.keys()):
            deps = resolved_deps.get(item_id, set())
            if deps:
                lines.append(f"  {item_id} depends on: {', '.join(sorted(deps))}")
            else:
                lines.append(f"  {item_id} (no dependencies)")

        lines.append(f"\n🔗 Dependency Graph ({len(self.dependency_graph)} nodes):")
        for node, deps in sorted(self.dependency_graph.items()):
            if deps:
                lines.append(f"  {node} → {', '.join(sorted(deps))}")

        lines.append(f"\n🔗 CodeBlock Constraints: {len(self.codeblock_constraints)}")
        lines.append(f"🔗 Pre/Post Constraints: {len(self.constraints)}")

        lines.append(f"\n🔍 All Z3 Variables: {len(self.get_all_z3_vars())}")

        return "\n".join(lines)

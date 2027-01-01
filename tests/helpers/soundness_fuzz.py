"""A seeded generator of small questionnaires inside the verified condition
grammar, a lane of conditions outside it, a lane of values code writes in
verified and unverified forms, the runtime oracle that walks every answer
combination, and the soundness check of the static verdicts against what the
walks saw.

The static validator (``ValidationProcessor``) may be wider than the runtime,
never narrower: an item it calls NEVER (or ``unreachable_item``) must be
reached by no run, a postcondition it calls INFEASIBLE must be met by no
answer, one it calls TAUTOLOGICAL must refuse no answer a run gives, and an
item it calls ALWAYS must be skipped by no run unless it says the verdict is
inexact or skipped. The oracle is the real runtime
(``FlowProcessor``): it answers each item with every value of a small domain
(two codes, three numbers, two texts, six matrix fills, two of them with
one cell left unanswered, so a blank cell sits beside one a codeBlock
writes), branching on a copy of the state, so every combination of those
answers is walked.

The generator (``case``) draws only conditions the validator verifies
(``askalot_qml/z3/grammar.py``), and codeBlock writes it follows (a store of
``None`` or of a row is outside the code grammar, and read as unverified),
with the walk rules the validator follows (D123: variables that start ``None`` or
unbound, stores into items the walk asks later, gates a later codeBlock makes
true): Radio, Editbox, Textarea and matrix answers; codeInit and codeBlock
stores of ``None``, whole numbers, answers, arithmetic, ``abs``, ``int`` of a
comparison, ``sum`` of listed values and number ternaries, into variables,
answers, matrix cells and rows; and conditions comparing them with ``==`` /
``!=``, ``in`` a literal list or tuple, orderings, chains, arithmetic, None
tests and truth tests. A Textarea's answer is text, so it is read only against
a whole-number literal, in a None test or as a truth test. A drawn condition
outside the grammar (a None test after another read of its answer) is drawn
again.

The out-of-grammar lane (``outside_case``) adds to such a case one last item
whose only precondition holds a construct outside the grammar (``OUTSIDE``).
The validator must leave it out whole: a ``skipped_condition`` on that item
and no NEVER, INFEASIBLE or ALWAYS claim about it (``outside_claims``).

The code-value lane (``code_value_case``) draws scalar items, some beside a
matrix, whose codeBlocks hold statements from both sides of the code grammar
(``grammar.outside_code_grammar``): inside it (``VERIFIED_WRITES``) and
outside it by category (``OUTSIDE_WRITES``: text, ``None`` with truth and
equality tests, a list and a member of it, a subscript store, a call, a
keyword argument, a method call on an item, an alias of an item, a row alias
of a matrix, a list or ``None`` stored into a cell, ``**`` and ``**=``, ``&``,
a truth value stored as a number, a ``match`` capture, an assignment to a
builtin's name and a later call of it, a generator expression, a statement of
the grammar over a value no number stands for, a loop, an unpacking, a walrus,
a ``try``, a value an answer cannot hold, a list
into a scalar one or a scalar into a group or matrix, which stops the block), some under an
``if``, a codeInit some statement stops midway (``INIT_STOPS``), and a last
item whose conditions read those variables and answers with ``==``, ``!=``,
``<``, ``in``, ``not``, a truth test, and ``and`` / ``or`` with a constant. No
whole number stands for what a statement outside the grammar leaves, so the
validator must claim nothing through it that a walk refutes, and must report
every condition it leaves out for such a read (``unreported``).
``qml_source`` renders a case as the QML document the loader reads.

A case is the seed: ``case(seed)`` is the same questionnaire on every machine.
"""

from __future__ import annotations

import ast
import copy
import itertools
import logging
import random
from dataclasses import dataclass, field
from typing import Any

import yaml
from askalot_qml.core.flow_processor import FlowProcessor
from askalot_qml.core.python_runner import sandbox_names
from askalot_qml.core.questionnaire_shape import answer_cost
from askalot_qml.core.validation_processor import ValidationProcessor
from askalot_qml.models.qml_state import SOURCE_RESPONDENT, QMLState
from askalot_qml.predicate_ast import (
    declared_lengths,
    none_test_operands,
    outcome_ref_name,
    parse_condition,
)
from askalot_qml.z3.grammar import outside_code_grammar, outside_grammar

_NUMBERS = ["0", "1", "2"]
#: Whole numbers, some outside every domain the items have.
_LITERALS = [*_NUMBERS, "3", "-1"]
_VARIABLES = ["v", "w"]

#: Each control's answers the oracle tries.
_CONTROLS: dict[str, tuple[dict[str, Any], list[Any]]] = {
    "radio": ({"control": "Radio", "labels": {1: "one", 2: "two"}}, [1, 2]),
    "editbox": ({"control": "Editbox", "min": 0, "max": 2}, [0, 1, 2]),
    "textarea": ({"control": "Textarea"}, ["a", "zz"]),
    # A cell left unanswered is ``None`` beside an answered one (#2300).
    "matrix": (
        {"control": "Radio", "labels": {1: "one", 2: "two"}},
        [[[1], [1]], [[1], [2]], [[2], [1]], [[2], [2]], [[1], [None]], [[None], [2]]],
    ),
    "range": ({"control": "Range", "min": 0, "max": 3}, [[1, 2], [0, 3]]),
    "group": ({"control": "Radio", "labels": {1: "one", 2: "two"}}, [[1, 1], [1, 2], [2, 1]]),
}

#: The items of the code-value lane that hold more than one whole number, by
#: kind, and the text of a form that needs each.
_COMPOUND_ITEMS = {"m": "matrix", "r": "range", "g": "group"}
_COMPOUND_READS = {"m": ("{c}", "m."), "r": ("r.outcome",), "g": ("g.outcome",)}

#: The findings that say an ALWAYS verdict is withheld or may not hold: the
#: two inexact kinds, a read of a name that may be unbound there, and a
#: dependency cycle or a file-order conflict (a condition then reads an
#: answer the walk has not asked yet, which the model reads as given).
_WITHHELD = {
    "inexact_condition",
    "skipped_condition",
    "undefined_name",
    "uninitialized_read",
    "dependency_cycle",
    "file_order_conflict",
}

#: Conditions outside the verified grammar, over a read ``{o}`` of an earlier
#: answer or a variable (``{a}``: an earlier answer only). Each runs at runtime.
OUTSIDE = [
    '{o} == "a"',
    "str({o}) == '1'",
    "len([{o}]) == 1",
    "({o} if {o} else 0) == 1",
    "[k for k in [{o}]] == [1]",
    "{o} == True",
    "{o} in {{1, 2}}",
    "{o} in [1, {o}]",
    "0 <= {o} in [1, 2]",
    "{o} & ({o} - 1) == 0",
    "{o} ** 2 == 1",
    "{a} == 1 or {a} is None",
    "({o} == 1) + ({o} > 1) >= 1",
    "-({o} != 1) < 0",
]


@dataclass
class Case:
    """One generated questionnaire and the answers the oracle tries per item."""

    seed: int
    doc: dict[str, Any]
    answers: dict[str, list[Any]]
    # The code-value lane's: the categories of ``OUTSIDE_WRITES`` it drew (and
    # ``init_stop``), and the names only statements outside the grammar bind.
    drawn: set[str] = field(default_factory=set)
    outside_only: set[str] = field(default_factory=set)


@dataclass
class Facts:
    """What the walks saw."""

    reached: set[str] = field(default_factory=set)
    skipped: set[str] = field(default_factory=set)
    accepted: set[str] = field(default_factory=set)
    # Items some walk refused an answer of.
    rejected: set[str] = field(default_factory=set)
    runs: int = 0
    # How ``accepted`` came about: an item is in ``accepted_blank`` when a
    # walk took an answer of it that is blank, or has an empty cell, where its
    # check does not ask for one (``leaves_blank``),
    # and in ``accepted_value`` when a walk took a value (which may still
    # have passed a check waived for another item's blank).
    accepted_blank: set[str] = field(default_factory=set)
    accepted_value: set[str] = field(default_factory=set)
    # Walks that reached the end of the questionnaire.
    completed: int = 0
    # The walks stopped at ``max_runs``: what they did not reach is unknown.
    truncated: bool = False
    # External items a walk answered from outside when it reached them
    # (``explore``'s ``prefill``): never presented, which is no skip.
    prefilled: set[str] = field(default_factory=set)
    # A walk was presented a place it had already answered and was ended
    # there: it is no completion.
    looped: bool = False
    # The most answers one walk was asked for, finished or not, as the length
    # measure counts them (``answer_cost``).
    longest: int = 0

    @property
    def exhaustive(self) -> bool:
        """Whether every answer combination was walked to its end."""
        return not self.truncated and not self.looped


class _Draw:
    """The grammar, drawing from one ``random.Random``."""

    def __init__(self, rng: random.Random, kinds: dict[str, str]):
        self.rng = rng
        self.kinds = kinds
        self.items = set(kinds)
        self.textareas = {item for item, kind in kinds.items() if kind == "textarea"}

    def pick(self, options: list[Any]) -> Any:
        return self.rng.choice(options)

    def answer_operand(self, visible: list[str], *, text: bool = False) -> str | None:
        """A read of a visible answer: a scalar's, or a matrix cell's; a
        Textarea's only where ``text`` allows it."""
        readable = [item for item in visible if text or self.kinds[item] != "textarea"]
        if not readable:
            return None
        item = self.pick(readable)
        if self.kinds[item] == "matrix":
            return f"{item}.outcome[{self.pick(['0', '1'])}][0]"
        return f"{item}.outcome"

    def operand(self, visible: list[str], *, text: bool = False) -> str:
        if visible and self.rng.random() < 0.55:
            read = self.answer_operand(visible, text=text)
            if read is not None:
                return read
        return self.pick(_VARIABLES)

    def atom(self, visible: list[str], *, text: bool = True) -> str:
        """One comparison. ``text`` lets a Textarea's answer in where its
        neighbour is a whole-number literal (or it stands alone)."""
        o = self.operand(visible, text=text)
        shape = self.rng.randrange(11)
        if shape == 0:
            return f"{o} == {self.pick(_LITERALS)}"
        if shape == 1:
            return f"{o} != {self.pick(_LITERALS)}"
        if shape == 2:
            return f"{self.pick(_LITERALS)} == {o}"
        if shape == 3:
            members = ", ".join(self.rng.sample(_LITERALS, 2))
            container = self.pick([f"[{members}]", f"({members})"])
            return f"{o} {self.pick(['in', 'not in'])} {container}"
        if shape == 4:
            return f"{o} {self.pick(['<', '<=', '>', '>='])} {self.pick(_NUMBERS)}"
        if shape == 5:
            return f"{self.operand(visible)} {self.pick(['==', '!=', '<'])} {self.operand(visible)}"
        if shape == 6:
            return self.pick([o, f"not {o}"])
        if shape == 7:
            return f"0 < {o} == {self.pick(_LITERALS)}"
        if shape == 8:
            return f"{o} {self.pick(['is', 'is not'])} None"
        if shape == 9:
            n = self.operand(visible)
            return self.pick(
                [
                    f"{n} + 1 > {self.pick(_NUMBERS)}",
                    f"{n} * 2 == {self.operand(visible)}",
                    f"{n} - {self.operand(visible)} >= 0",
                ]
            )
        n = self.operand(visible)
        return f"{n} {self.pick(['//', '%'])} 2 == {self.pick(_NUMBERS)}"

    def condition(self, visible: list[str], *, text: bool = True) -> str:
        """A condition inside the verified grammar: one drawn outside it (a
        None test after another read of its answer) is drawn again, and after
        a few tries a single comparison with a literal stands in."""
        for _ in range(8):
            drawn = self._condition(visible, 0, text)
            judged = outside_grammar(
                ast.parse(drawn, mode="eval"), items=self.items, textareas=self.textareas, checkboxes=(), ranges=()
            )
            if judged is None:
                return drawn
        return f"{self.operand(visible)} == {self.pick(_LITERALS)}"

    def _condition(self, visible: list[str], depth: int, text: bool) -> str:
        roll = self.rng.random()
        if depth < 1 and roll < 0.2:
            return f"{self._condition(visible, depth + 1, text)} and {self._condition(visible, depth + 1, text)}"
        if depth < 1 and roll < 0.35:
            return f"{self._condition(visible, depth + 1, text)} or {self._condition(visible, depth + 1, text)}"
        if depth < 1 and roll < 0.42:
            return f"not ({self._condition(visible, depth + 1, text)})"
        return self.atom(visible, text=text)

    def value(self, visible: list[str]) -> str:
        """A value a codeBlock stores into a variable: a form the model
        lowers (never text)."""
        shape = self.rng.randrange(10)
        read = self.answer_operand(visible)
        if shape <= 2 or read is None:
            return self.pick([*_LITERALS, "None"])
        if shape == 3:
            return f"abs({read})"
        if shape == 4:
            return self.pick([f"{read} // 2", f"{read} % 2"])
        if shape == 5:
            return read
        if shape == 6:
            return f"{read} + 1"
        if shape == 7:
            return self.pick(_VARIABLES)
        if shape == 8:
            return f"{self.pick(_LITERALS)} if {self.condition(visible, text=False)} else {self.pick(_LITERALS)}"
        return self.pick([f"int({self.condition(visible, text=False)})", f"sum([{read}, 1])"])

    def target(self, visible: list[str]) -> str:
        """A store target: a variable, or an answer of ``visible`` (which may
        hold items the walk asks later: code answers them first, #2259)."""
        stores = [item for item in visible if self.kinds[item] != "textarea"]
        if stores and self.rng.random() < 0.4:
            item = self.pick(stores)
            if self.kinds[item] == "matrix":
                return self.pick([f"{item}.outcome[{self.pick(['0', '1'])}][0]", f"{item}.outcome[{self.pick(['0', '1'])}]"])
            return f"{item}.outcome"
        return self.pick(_VARIABLES)

    def answer_value(self, visible: list[str]) -> str:
        """A value stored into an answer: ``None``, a whole number (a literal,
        another answer, one plus it, its absolute value) or a ternary of two
        numbers. A number may lie outside the item's domain (``0`` on a
        Radio): the answer a codeBlock writes is a version of its own, read
        after the write and never by the item's own conditions (#2257, #2255)."""
        read = self.answer_operand(visible)
        shape = self.rng.randrange(6)
        if shape == 0:
            return "None"
        if shape == 1 and read is not None:
            return f"abs({read})"
        if shape in (2, 4):
            return self.pick(_LITERALS)
        if shape == 5 and read is not None:
            return self.pick([read, f"{read} + 1"])
        return f"{self.pick(_NUMBERS)} if {self.condition(visible, text=False)} else {self.pick(_NUMBERS)}"

    def store(self, visible: list[str], writable: list[str] | None = None) -> str:
        target = self.target(writable if writable is not None else visible)
        if target in _VARIABLES:
            return f"{target} = {self.value(visible)}"
        value = self.answer_value(visible)
        if target.endswith("]") and target.count("[") == 1:
            value = f"[{value}]"  # a whole matrix row
        return f"{target} = {value}"

    def code(self, visible: list[str], writable: list[str] | None = None) -> str:
        lines: list[str] = []
        for _ in range(self.rng.randint(1, 2)):
            if self.rng.random() < 0.35:
                lines.append(f"if {self.condition(visible, text=False)}:")
                lines.append(f"    {self.store(visible, writable)}")
                if self.rng.random() < 0.4:
                    lines.append("else:")
                    lines.append(f"    {self.store(visible, writable)}")
            else:
                lines.append(self.store(visible, writable))
        return "\n".join(lines)


def _draw_case(seed: int) -> tuple[Case, _Draw]:
    """The questionnaire of ``seed`` (2-4 items in one block) and the draw
    that made it, which goes on drawing for the out-of-grammar lane."""
    rng = random.Random(seed)
    ids = ["a", "b", "c", "d"][: rng.randint(2, 4)]
    kinds: dict[str, str] = {}
    for item in ids:
        options = ["radio", "radio", "editbox"]
        if "textarea" not in kinds.values():
            options.append("textarea")
        if "matrix" not in kinds.values():
            options.append("matrix")
        kinds[item] = rng.choice(options)
    draw = _Draw(rng, kinds)
    doc: dict[str, Any] = {"title": f"fuzz {seed}", "blocks": [{"id": "b1", "kind": "Group", "title": "B"}], "items": []}
    # A variable may start ``None`` or unbound (codeInit leaves it out): an
    # ordering or arithmetic on ``None``, and any read of an unbound name,
    # raises at runtime, which the model follows by condition kind (#2258).
    init = [f"{var} = {draw.pick([*_LITERALS, 'None'])}" for var in _VARIABLES if rng.random() < 0.8]
    init += [draw.store([]) for _ in range(rng.randint(0, 1))]
    if init:
        doc["codeInit"] = "\n".join(init)
    answers: dict[str, list[Any]] = {}
    for i, item in enumerate(ids):
        control, domain = _CONTROLS[kinds[item]]
        entry: dict[str, Any] = {"id": item, "blockId": "b1", "title": item, "input": copy.deepcopy(control)}
        if kinds[item] == "matrix":
            entry.update({"kind": "MatrixQuestion", "rows": ["r1", "r2"], "columns": ["c1"]})
        else:
            entry["kind"] = "Question"
        earlier = ids[:i]
        if i > 0 and rng.random() < 0.7:
            entry["precondition"] = [{"predicate": draw.condition(earlier)}]
        if kinds[item] != "matrix" and rng.random() < 0.3:
            # The item's own answer among the reads, so its blank and its
            # code are judged too.
            entry["postcondition"] = [{"predicate": draw.condition([*earlier, item])}]
        if kinds[item] != "textarea" and rng.random() < 0.5:
            entry["codeBlock"] = draw.code(ids[: i + 1], ids)
        doc["items"].append(entry)
        answers[item] = list(domain)
    _keep_to_the_walk(doc)
    return Case(seed, doc, answers), draw


def case(seed: int) -> Case:
    """The questionnaire of ``seed``, every condition inside the grammar."""
    return _draw_case(seed)[0]


#: The id of the item the out-of-grammar lane adds last.
OUTSIDE_ITEM = "z"


def outside_case(seed: int) -> Case:
    """``case(seed)`` with one last Radio item, ``OUTSIDE_ITEM``, whose only
    precondition holds a construct of ``OUTSIDE``, alone or beside an
    in-grammar comparison. No codeBlock stores into it: it is added after
    every store was drawn."""
    c, draw = _draw_case(seed)
    earlier = [item["id"] for item in c.doc["items"]]
    # ``{a}`` is a whole answer: a None test on a cell is inside the grammar
    # wherever it stands.
    scalars = [item for item in earlier if draw.kinds[item] not in ("matrix", "textarea")]
    construct = draw.pick(OUTSIDE).format(
        o=draw.operand(earlier), a=f"{draw.pick(scalars) if scalars else earlier[0]}.outcome"
    )
    joined = draw.pick([construct, f"{construct} and {draw.condition(earlier)}", f"{draw.condition(earlier)} or {construct}"])
    control, domain = _CONTROLS["radio"]
    c.doc["items"].append(
        {
            "id": OUTSIDE_ITEM,
            "blockId": "b1",
            "title": OUTSIDE_ITEM,
            "kind": "Question",
            "input": copy.deepcopy(control),
            "precondition": [{"predicate": joined}],
        }
    )
    c.answers[OUTSIDE_ITEM] = list(domain)
    return c


def outside_claims(c: Case) -> list[str]:
    """What the validator claims about ``OUTSIDE_ITEM`` of an out-of-grammar
    case that it may not: a missing ``skipped_condition``, or a NEVER,
    INFEASIBLE or ALWAYS verdict (logging silenced while it runs)."""
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        processor = ValidationProcessor(QMLState(copy.deepcopy(c.doc)))
        issues = processor.to_issues()
        classes = processor.get_item_classifications()
    finally:
        logging.disable(previous)
    types = {i["type"] for i in issues if i.get("item_id") == OUTSIDE_ITEM}
    entry = classes.get(OUTSIDE_ITEM, {})
    pre = (entry.get("precondition") or {}).get("status")
    post = (entry.get("postcondition") or {}).get("invariant")
    found: list[str] = []
    if "skipped_condition" not in types:
        found.append(f"no skipped_condition (findings: {sorted(types)})")
    if pre in ("NEVER", "ALWAYS") or "unreachable_item" in types:
        found.append(f"a reachability verdict was claimed ({pre})")
    if post == "INFEASIBLE" or types & {"infeasible_postcondition", "globally_false_postcondition"}:
        found.append(f"a postcondition verdict was claimed ({post})")
    return found


#: The id of the item whose conditions the code-value lane judges, asked last.
VALUE_READER = "z"

#: codeBlock statements of the verified code grammar
#: (``grammar.outside_code_grammar``) writing a variable ``{x}``, the answer of
#: ``{q}`` or the matrix cell ``{c}``. ``{y}`` is a variable, ``{r}`` the answer
#: of an item asked no later than the block, ``{n}`` a whole-number literal.
VERIFIED_WRITES = [
    "{x} = {n}",
    "{x} = {r} + 1",
    "{x} = {r} * 2 - {n}",
    "{x} += 1",
    "{x} -= {n}",
    "{x} *= 2",
    "{x} = {y}",
    "{x} = {y} = {n}",
    "{x} = {y} * 0",
    "{x} = abs({r} - 2)",
    "{x} = 1 if {r} == 1 else 0",
    "{x} = {r} // 2 + {r} % 3",
    "{x} = int({r} > 1)",
    "{x} = sum([{r}, {n}])",
    "{x} = sum([{r} for i in range(2)])",
    "{x} = 1 if {r} in [0, 1] or not {y} else {n}",
    "{x} = 0 if {p}.outcome is None else {n}",
    "if {r} == 1:\n    u = {n}\n{x} = u",
    "if {p}.outcome is not None:\n    {x} = {p}.outcome",
    "{q}.outcome = {n}",
    "{q}.outcome = {y} * 0",
    "{c} = {n}",
    "{x} = {c}",
]

#: The same outside that grammar, by the category of the construct: what they
#: leave is text, ``None``, a list, an item, or an answer some store may have
#: left anything in (``{p}`` is an item asked no later than the block). A
#: statement naming ``m`` or ``{c}`` is drawn only beside the matrix ``m``.
OUTSIDE_WRITES: dict[str, list[str]] = {
    "text": ['{x} = ""', '{x} = "x"', '{x} = 2\n{x} *= "x"'],
    "none": ["{x} = None", "n = None\n{x} = 1 if not n and n != 0 else 0", "{q}.outcome = None"],
    "list": ["arr = [0]\n{x} = arr[0]", "{x} = [1, 2]"],
    "subscript_store": ['arr = [0]\narr[0] = ""\n{x} = arr[0]'],
    "call": ["{x} = bin(1)", "{x} = str(1) * 0", "{x} = len([{r}])", "{x} = bool({r})"],
    "keyword_call": ["{x} = sum([], start=[])", "{x} = sum([{r}], start={n})"],
    "item_method": ["{q}.from_outcome({n})"],
    "alias": ['al = {q}\nal.outcome = "x"', "{x} = {q}"],
    "text_store": ['{q}.outcome = "x"', '{p}.outcome = "x"\n{x} = 1 if {p}.outcome * 0 != 0 else 0'],
    "power": ["{x} = 2 ** {y}", "{x} **= 2", "{q}.outcome **= 2"],
    "match_capture": ["match {r}:\n    case captured:\n        {x} = captured"],
    "builtin_name": ["len = {n}\n{x} = len"],
    "loop": ["for i in range(2):\n    {x} = {x} + 1"],
    "unpacking": ["{x}, {y} = {n}, {r}"],
    "walrus": ["{y} = ({x} := {n}) + 1"],
    "try": ['try:\n    {x} = 1 // 0\nexcept:\n    {x} = "x"'],
    "mask": ["{x} = {r} & 1"],
    "range_store": ["r.outcome = [1, 2]\n{x} = {n}", "r.outcome = [2, 1]\n{x} = {n}", "r.outcome = (1, 2)\n{x} = {n}"],
    "group_read": ["{x} = g.outcome[0]", "{x} = g.outcome[1] + {n}"],
    "generator": ["{x} = sum({r} for i in range(2))", "k = 2\n{x} = sum(k for i in range(1))\n{x} = {n}"],
    "rebound_builtin": ["abs = 0\n{x} = abs({r})\n{x} = {n}"],
    "unverified_input": ['{y} = "x"\n{x} = abs({y})\n{y} = {n}', "{y} = None\n{x} = {y} + 1\n{x} = {n}"],
    "truth_value": ["{x} = {r} == 1", "{x} = {r} in [0, 1]", "{x} = not {r}", "{x} = {r} or {n}"],
    "row_alias": ['row = m.outcome[0]\nrow[0] = "x"', "row = m.outcome[0]\nrow[0] = {n}"],
    "shape_store": ["g.outcome = {n}\n{x} = {n}", "m.outcome = {n}\n{x} = {n}", "m.outcome[0] = {n}\n{x} = {n}", "{c} = {n}\nm.outcome[1] = {n}", "g.outcome += [{n}]\n{x} = {n}", "{q}.outcome = [1, 2]\n{x} = {n}", "{y} = [1, 2]\n{q}.outcome = {y} * 0\n{x} = {n}", "{y} = [1]\n{q}.outcome = {y}\n{y} = {n}"],
    "cell_store": ["{c} = [1]", "{c} = None", "m.outcome[0] = [{n}]"],
}

#: Statements after codeInit's two bindings, one of which stops it: what it
#: bound before stays, and the rebinding after the stop never runs.
INIT_STOPS = [
    "{x} = None\nd = 1 // 0\n{x} = {n}",
    '{x} = "x"\nd = [][0]\n{x} = {n}',
    "{x} = None\nd = {x} + 1\n{x} = {n}",
    "if {x} == 9:\n    u = 1\nd = u\n{x} = {n}",
]

#: Tests a codeBlock write may sit under: on an answer, on a variable (which
#: may hold text by then), and on the item itself in place of its answer.
_WRITE_TESTS = ["{r} == 1", "{y} == 0", "{y}", "{p} != {p}.outcome"]


def _value_condition(draw: _Draw, earlier: list[str], names: list[str]) -> str:
    """A condition of the verified grammar over one read: a variable of
    ``names``, or the answer of an item of ``earlier`` (which code may have
    stored into), one cell of it for the matrix."""
    for _ in range(8):
        o = draw.pick(names) if draw.rng.random() < 0.6 else draw.answer_operand(earlier)
        atoms = [
            f"{o} == {draw.pick(_LITERALS)}",
            f"{o} != {draw.pick(_LITERALS)}",
            f"{o} < {draw.pick(_NUMBERS)}",
            f"{o} in [0, 1]",
            f"{o} not in [0, 1, 2]",
            f"not {o}",
            o,
            f"{o} * 0 != 0",
            f"{o} * 0 == 0",
        ]
        first, second = draw.pick(atoms), draw.pick(atoms)
        drawn = draw.pick(
            [
                first,
                first,
                f"{first} and {second}",
                f"{first} or {second}",
                f"not ({first})",
                f"{first} or 1",
                f"{first} and 0",
                f"not {o} and {o} != 0",
            ]
        )
        judged = outside_grammar(
            ast.parse(drawn, mode="eval"), items=draw.items, textareas=(), checkboxes=(), ranges=()
        )
        if judged is None:
            return drawn
    return f"{draw.pick(_VARIABLES)} == {draw.pick(_LITERALS)}"


def code_value_case(seed: int) -> Case:
    """The code-value questionnaire of ``seed``: maybe the matrix ``m``, the
    Range ``r`` and the QuestionGroup ``g``, then
    two or three scalar items, each maybe gated on an earlier answer and
    running one or two statements of ``VERIFIED_WRITES`` / ``OUTSIDE_WRITES``
    (some under a test of ``_WRITE_TESTS``), then ``VALUE_READER`` with a gate,
    a check or both reading the variables and the answers
    (``_value_condition``), a ``match`` capture among them where one was drawn.
    ``Case.drawn`` names the categories drawn, and ``Case.outside_only`` the
    names only statements outside the grammar bind.

    codeInit binds both variables to whole numbers, some then stopped by a
    statement of ``INIT_STOPS``, and a codeBlock assigns each, so no condition
    reads a constant codeInit froze: the publish gate takes the document on
    its shape."""
    rng = random.Random(seed)
    writers = ["a", "b", "c"][: rng.randint(2, 3)]
    matrix = ["m"] if rng.random() < 0.35 else []
    compound = [*matrix, *(item for item in ("r", "g") if rng.random() < 0.2)]
    ids = [*compound, *writers, VALUE_READER]
    kinds = {item: _COMPOUND_ITEMS.get(item) or rng.choice(["radio", "radio", "editbox"]) for item in ids}

    def usable(form: str) -> bool:
        return all(item in compound or not any(text in form for text in reads) for item, reads in _COMPOUND_READS.items())

    draw = _Draw(rng, kinds)
    init = [f"{var} = {draw.pick(_LITERALS)}" for var in _VARIABLES]
    drawn: set[str] = set()
    if rng.random() < 0.25:
        init.append(draw.pick(INIT_STOPS).format(x=draw.pick(_VARIABLES), n=draw.pick(_LITERALS)))
        drawn.add("init_stop")
    doc: dict[str, Any] = {
        "title": f"code values {seed}",
        "codeInit": "\n".join(init),
        "blocks": [{"id": "b1", "kind": "Group", "title": "B"}],
        "items": [],
    }
    answers: dict[str, list[Any]] = {}
    # The names some codeBlock assigns.
    bound: set[str] = set()
    outside = [(category, form) for category, forms in OUTSIDE_WRITES.items() for form in forms]
    for i, item in enumerate(ids):
        control, domain = _CONTROLS[kinds[item]]
        entry: dict[str, Any] = {
            "id": item,
            "blockId": "b1",
            "title": item,
            "kind": "Question",
            "input": copy.deepcopy(control),
        }
        if item == "m":
            entry.update({"kind": "MatrixQuestion", "rows": ["r1", "r2"], "columns": ["c1"]})
        elif item == "g":
            entry.update({"kind": "QuestionGroup", "questions": ["one", "two"]})
        earlier = [e for e in ids[:i] if e not in ("r", "g")]
        scalars = [e for e in ids[: i + 1] if e not in compound]
        if item == VALUE_READER:
            names = [*_VARIABLES, *(["captured"] if "match_capture" in drawn else [])]
            both = rng.random() < 0.3
            if both or rng.random() < 0.5:
                entry["precondition"] = [{"predicate": _value_condition(draw, earlier, names)}]
            if both or "precondition" not in entry:
                entry["postcondition"] = [{"predicate": _value_condition(draw, earlier, names)}]
        elif item not in compound:
            if scalars[:-1] and rng.random() < 0.4:
                entry["precondition"] = [{"predicate": f"{draw.pick(scalars[:-1])}.outcome == {draw.pick(['1', '2'])}"}]
            if rng.random() < 0.85:
                units = []
                for _ in range(rng.randint(1, 2)):
                    fill = {
                        "x": draw.pick(_VARIABLES),
                        "y": draw.pick(_VARIABLES),
                        "n": draw.pick(_LITERALS),
                        "q": draw.pick(writers),
                        "p": draw.pick(scalars),
                        "r": f"{draw.pick(scalars)}.outcome",
                        "c": f"m.outcome[{draw.pick(['0', '1'])}][0]",
                    }
                    if rng.random() < 0.45:
                        form = draw.pick([f for f in VERIFIED_WRITES if usable(f)])
                    else:
                        category, form = draw.pick([(c, f) for c, f in outside if usable(f)])
                        drawn.add(category)
                    unit = form.format(**fill)
                    bound.update(
                        node.id
                        for node in ast.walk(ast.parse(unit))
                        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
                    )
                    if rng.random() < 0.3:
                        body = "\n".join(f"    {line}" for line in unit.splitlines())
                        unit = f"if {draw.pick(_WRITE_TESTS).format(**fill)}:\n{body}"
                    units.append(unit)
                entry["codeBlock"] = "\n".join(units)
        doc["items"].append(entry)
        answers[item] = list(domain)
    # A variable no codeBlock assigns is frozen at its codeInit constant, which
    # the publish gate refuses a condition for: the first scalar item assigns it.
    keep = [f"{var} += 0" for var in _VARIABLES if var not in bound]
    if keep:
        first = next(entry for entry in doc["items"] if entry["id"] not in compound)
        first["codeBlock"] = "\n".join([*keep, *first.get("codeBlock", "").splitlines()])
    return Case(seed, doc, answers, drawn, _bound_only_outside(doc))


def _bound_only_outside(doc: dict[str, Any]) -> set[str]:
    """The names every codeBlock statement binding them is outside the code
    grammar, an ``if`` whose test is outside it counted whole: what such a
    statement binds is unverified whatever ran, so a condition reading one of
    these names must be reported."""
    trees = [ast.parse(item.get("codeBlock", "")) for item in doc["items"]]
    stored = {
        node.id
        for tree in trees
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
    }
    kinds: dict[str, Any] = {
        "items": {item["id"] for item in doc["items"]},
        "textareas": (),
        "checkboxes": (),
        "ranges": {"r"},
        "cells": {"m": 2, "g": 1},
        "reserved": sandbox_names(),
        "rebound": stored & sandbox_names(),
    }
    sides: dict[str, set[str]] = {}

    def visit(statements: list[ast.stmt]) -> None:
        for statement in statements:
            if isinstance(statement, ast.If) and outside_code_grammar(statement.test, **kinds) is None:
                visit(statement.body)
                visit(statement.orelse)
                continue
            outside = isinstance(statement, ast.If) or outside_code_grammar(statement, **kinds) is not None
            for node in ast.walk(statement):
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                    sides.setdefault(node.id, set()).add("out" if outside else "in")

    for tree in trees:
        visit(tree.body)
    return {name for name, found in sides.items() if found == {"out"}}


def unreported(c: Case, processor: ValidationProcessor) -> list[str]:
    """Each read of ``VALUE_READER``'s conditions the validator left
    unreported: a condition it left out for an unverified read
    (``unverified_reads``) with no ``inexact_condition`` naming its kind (or
    an ``undefined_name`` finding), more such findings than conditions, and a condition reading a
    name only statements outside the code grammar bind (``Case.outside_only``)
    with none at all."""
    issues = [i for i in processor.to_issues() if i.get("item_id") == VALUE_READER]
    inexact = [i for i in issues if i["type"] == "inexact_condition"]
    undefined = any(i["type"] == "undefined_name" for i in issues)
    reported = bool(inexact) or undefined
    entry = next(item for item in c.doc["items"] if item["id"] == VALUE_READER)
    conditions = [condition["predicate"] for kind in ("precondition", "postcondition") for condition in entry.get(kind) or []]
    gaps = processor.get_item_classifications().get(VALUE_READER, {}).get("coverage_gaps") or []
    left_out = [gap for gap in gaps if gap.get("unverified_reads")]
    found: list[str] = []
    # One finding per condition left out: a warning for the gate says nothing
    # of the check.
    for gap in left_out:
        if not undefined and not any(f"has a {gap['kind']} that" in i["message"] for i in inexact):
            found.append(f"{VALUE_READER}: its {gap['kind']} is left out for {gap['unverified_reads']}, and nothing says so")
    if len(inexact) > len(conditions):
        found.append(f"{VALUE_READER}: {len(inexact)} inexact_condition findings for {len(conditions)} conditions")
    read = {
        node.id
        for predicate in conditions
        for node in ast.walk(ast.parse(predicate, mode="eval"))
        if isinstance(node, ast.Name)
    }
    for name in sorted(read & c.outside_only):
        if not reported:
            found.append(f"{VALUE_READER}: reads {name}, bound only outside the code grammar, and nothing says so")
    return found


def check_code_values(seed: int) -> list[str]:
    """The violations of code-value case ``seed`` (logging silenced while it runs)."""
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        c = code_value_case(seed)
        processor = ValidationProcessor(QMLState(copy.deepcopy(c.doc)))
        return violations(c, explore(c), processor) + unreported(c, processor)
    finally:
        logging.disable(previous)


#: The Checkbox lane's controls: a Checkbox answers the sum of its ticked
#: keys, so the oracle tries nothing ticked, each key alone, a pair and all.
#: Each key is ticked without the others, so no two masks read alike, and
#: every whole answer a condition names (0, 1, 3, 7) is one the walks give;
#: six answers at most keep two Checkboxes beside two scalars under
#: ``explore``'s ``max_runs``.
_CHECKBOXES: dict[str, tuple[dict[str, Any], list[Any]]] = {
    "three": ({"control": "Checkbox", "labels": {1: "one", 2: "two", 4: "four"}}, [0, 1, 2, 3, 4, 7]),
    "two": ({"control": "Checkbox", "labels": {1: "one", 2: "two"}}, [0, 1, 2, 3]),
}
#: Masks: single keys, a union, and a bit no key of either Checkbox has.
_MASKS = ["1", "2", "4", "3", "8"]


def _mask_condition(draw: _Draw, boxes: list[str], scalars: list[str], own: str | None = None) -> str:
    """A condition of the verified grammar over the answer of a Checkbox of
    ``boxes``, in the forms the template library writes: a bare ``&``, one
    compared with zero or with the mask (with and without parentheses:
    ``&`` binds tighter than a comparison), two Checkbox answers, a mask
    behind a None guard, a count of ticked keys, a comparison of the whole
    answer, or one of those joined with a comparison of a scalar of
    ``scalars``. ``own`` is the scalar item the condition checks: its chosen
    code must then be a ticked key. Redrawn while outside the grammar."""
    for _ in range(8):
        box = f"{draw.pick(boxes)}.outcome"
        mask = draw.pick(_MASKS)
        atoms = [
            f"{box} & {mask}",
            f"not ({box} & {mask})",
            f"({box} & {mask}) != 0",
            f"({box} & {mask}) == 0",
            f"({box} & {mask}) == {mask}",
            f"({box} & {mask}) > 0",
            f"{mask} & {box}",
            f"{box} == {draw.pick(['0', '1', '3', '7'])}",
            f"{box} != 0",
            f"{box} in [1, 3]",
            f"{box} {draw.pick(['is', 'is not'])} None",
            f"{box} & {mask} == {mask}",
            f"{box} & {mask} > 0",
            f"{box} is not None and {box} & {mask} == {mask}",
            f"{box} is None or {box} & {mask} == 0 or {box} == {mask}",
            f"{box} is None or ({box} & 1) + ({box} & 2) // 2 + ({box} & 4) // 4 <= {draw.pick(['1', '2'])}",
        ]
        if own is not None:
            chosen = f"{own}.outcome"
            atoms += [
                f"{chosen} is None or ({chosen} == 1 and {box} & 1 > 0) or ({chosen} == 2 and {box} & 2 > 0)"
            ] * 4
        if len(boxes) > 1:
            other = f"{draw.pick([b for b in boxes if not box.startswith(b + '.')])}.outcome"
            atoms += [
                f"{box} & {other}",
                f"({box} & {other}) == 0",
                f"{box} is None or {other} is None or {box} & {other} == 0",
            ]
        drawn = draw.pick(atoms)
        if scalars and draw.rng.random() < 0.35:
            scalar = f"{draw.pick(scalars)}.outcome {draw.pick(['==', '!='])} {draw.pick(_NUMBERS)}"
            drawn = draw.pick([f"{drawn} and {scalar}", f"{scalar} or {drawn}", f"not ({drawn}) and {scalar}"])
        judged = outside_grammar(
            ast.parse(drawn, mode="eval"), items=draw.items, textareas=(), checkboxes=boxes, ranges=()
        )
        if judged is None:
            return drawn
    return f"({draw.pick(boxes)}.outcome & 1) != 0"


def checkbox_case(seed: int) -> Case:
    """The Checkbox questionnaire of ``seed``: one or two Checkbox items and
    one or two Radio / Editbox items in a drawn order, the first of them a
    Checkbox, each later item maybe gated and maybe checked by a mask
    condition (``_mask_condition``) over the Checkbox answers asked before it
    (a check may read the item's own answer). It has no code: what a
    Checkbox answer means to a gate is what this lane judges."""
    rng = random.Random(f"checkbox:{seed}")
    boxes = ["x", "y"][: rng.randint(1, 2)]
    scalars = ["a", "b"][: rng.randint(1, 2)]
    rest = [*boxes[1:], *scalars]
    rng.shuffle(rest)
    ids = [boxes[0], *rest]
    kinds = {item: rng.choice(["radio", "radio", "editbox"]) for item in scalars}
    shapes = {item: rng.choice(sorted(_CHECKBOXES)) for item in boxes}
    draw = _Draw(rng, {item: kinds.get(item, "radio") for item in ids})
    doc: dict[str, Any] = {
        "title": f"checkbox fuzz {seed}",
        "blocks": [{"id": "b1", "kind": "Group", "title": "B"}],
        "items": [],
    }
    answers: dict[str, list[Any]] = {}
    for i, item in enumerate(ids):
        control, domain = _CHECKBOXES[shapes[item]] if item in boxes else _CONTROLS[kinds[item]]
        entry: dict[str, Any] = {
            "id": item,
            "blockId": "b1",
            "kind": "Question",
            "title": item,
            "input": copy.deepcopy(control),
        }
        asked = [b for b in ids[:i] if b in boxes]
        earlier = [s for s in ids[:i] if s in scalars]
        if asked and rng.random() < 0.75:
            entry["precondition"] = [{"predicate": _mask_condition(draw, asked, earlier)}]
        own = [*asked, item] if item in boxes else asked
        if own and rng.random() < 0.35:
            checked = item if item in scalars else None
            entry["postcondition"] = [{"predicate": _mask_condition(draw, own, earlier, checked), "hint": "h"}]
        doc["items"].append(entry)
        answers[item] = list(domain)
    return Case(seed, doc, answers)


#: The compound lane's items: a Range (a low and a high end) and a
#: QuestionGroup of two Radio members, one of which a respondent may leave
#: unanswered.
_COMPOUNDS: dict[str, tuple[dict[str, Any], list[Any]]] = {
    # Every pair of ends, and every pair of member codes plus each member
    # left unanswered beside each code: any drawn comparison has an answer
    # that meets it and one that does not.
    "r": ({"control": "Range", "min": 0, "max": 2}, [[low, high] for low in range(3) for high in range(low, 3)]),
    "g": (
        {"control": "Radio", "labels": {1: "one", 2: "two", 3: "three"}},
        [
            *([first, second] for first in (1, 2, 3) for second in (1, 2, 3)),
            *([None, code] for code in (1, 2, 3)),
            *([code, None] for code in (1, 2, 3)),
        ],
    ),
}


def _compound_condition(draw: _Draw, compounds: list[str], scalars: list[str]) -> str:
    """A condition of the verified grammar reading a Range end
    (``r.outcome.low`` / ``.high``) or a QuestionGroup member
    (``g.outcome[0]``) of ``compounds``: against a literal, against another
    end or member, behind a None guard, in arithmetic, or joined with a
    comparison of a scalar of ``scalars``. Redrawn while outside the grammar."""
    ranges = [item for item in compounds if item == "r"]
    for _ in range(8):
        atoms: list[str] = []
        number = draw.pick(_NUMBERS)
        compare = draw.pick(["==", "!=", "<", "<=", ">", ">="])
        if "r" in compounds:
            end = f"r.outcome.{draw.pick(['low', 'high'])}"
            atoms += [
                f"{end} {compare} {number}",
                f"r.outcome.high - r.outcome.low {compare} {number}",
                "r.outcome.low == r.outcome.high",
                "r.outcome.low < r.outcome.high",
                "r.outcome.low > r.outcome.high",
                f"{end} + 1 > {number}",
                f"{end} in [0, 2]",
                f"r.outcome is None or {end} {compare} {number}",
            ]
        if "g" in compounds:
            member = f"g.outcome[{draw.pick(['0', '1'])}]"
            atoms += [
                f"{member} {draw.pick(['==', '!='])} {draw.pick(['1', '2', '3'])}",
                "g.outcome[0] == g.outcome[1]",
                "g.outcome[0] != g.outcome[1]",
                f"{member} {draw.pick(['is', 'is not'])} None",
                f"{member} is not None and {member} > 1",
                f"{member} is None or {member} == {draw.pick(['1', '2'])}",
                f"{member} in [1, 3]",
                f"{member} > 1",
                "g.outcome[0] + g.outcome[1] > 3",
                f"g.outcome is None or {member} == {draw.pick(['1', '3'])}",
                "g.outcome is None or g.outcome[0] in [1, 2] or g.outcome[1] in [2, 3]",
            ]
        if len(compounds) == 2:
            atoms += ["g.outcome[0] == r.outcome.low", "g.outcome[1] <= r.outcome.high"]
        drawn = draw.pick(atoms)
        if scalars and draw.rng.random() < 0.3:
            scalar = f"{draw.pick(scalars)}.outcome {draw.pick(['==', '!='])} {draw.pick(_NUMBERS)}"
            drawn = draw.pick([f"{drawn} and {scalar}", f"{scalar} or {drawn}", f"not ({drawn}) and {scalar}"])
        judged = outside_grammar(
            ast.parse(drawn, mode="eval"), items=draw.items, textareas=(), checkboxes=(), ranges=ranges
        )
        if judged is None:
            return drawn
    return "r.outcome.low >= 0" if "r" in compounds else "g.outcome[0] == 1"


def compound_case(seed: int) -> Case:
    """The compound-read questionnaire of ``seed``: a Range ``r``, a
    QuestionGroup ``g`` or both, then one or two Radio / Editbox items, in a
    drawn order that starts with a compound item. Each later item is maybe
    gated and maybe checked by a condition over the ends and members asked
    before it (``_compound_condition``); a compound item may check its own
    answer. It has no code."""
    rng = random.Random(f"compound:{seed}")
    compounds = rng.choice([["r"], ["g"], ["r", "g"], ["g", "r"]])
    scalars = ["a", "b"][: rng.randint(1, 2)]
    rest = [*compounds[1:], *scalars]
    rng.shuffle(rest)
    ids = [compounds[0], *rest]
    kinds = {item: rng.choice(["radio", "radio", "editbox"]) for item in scalars}
    draw = _Draw(rng, {item: kinds.get(item, "radio") for item in ids})
    doc: dict[str, Any] = {
        "title": f"compound fuzz {seed}",
        "blocks": [{"id": "b1", "kind": "Group", "title": "B"}],
        "items": [],
    }
    answers: dict[str, list[Any]] = {}
    for i, item in enumerate(ids):
        control, domain = _COMPOUNDS[item] if item in compounds else _CONTROLS[kinds[item]]
        entry: dict[str, Any] = {
            "id": item,
            "blockId": "b1",
            "kind": "QuestionGroup" if item == "g" else "Question",
            "title": item,
            "input": copy.deepcopy(control),
        }
        if item == "g":
            entry["questions"] = ["one", "two"]
        asked = [c for c in ids[:i] if c in compounds]
        earlier = [s for s in ids[:i] if s in scalars]
        if asked and rng.random() < 0.75:
            entry["precondition"] = [{"predicate": _compound_condition(draw, asked, earlier)}]
        own = [*asked, item] if item in compounds else asked
        if own and rng.random() < 0.35:
            entry["postcondition"] = [{"predicate": _compound_condition(draw, own, earlier), "hint": "h"}]
        doc["items"].append(entry)
        answers[item] = copy.deepcopy(domain)
    return Case(seed, doc, answers)


#: The fold lane's matrix: two rows of three cells coded 1 or 2, so a fixed sum
#: may or may not be reachable and three different ranks in a row never are.
_GRID = {"control": "Radio", "labels": {1: "one", 2: "two"}}


def _grid_answers() -> list[list[list[int | None]]]:
    """Every filled-in grid, and grids with one empty cell: the rest of one code,
    or of codes that differ along a row, so three cells may all be different."""
    grids: list[list[list[int | None]]] = [
        [list(cells[:3]), list(cells[3:])] for cells in itertools.product((1, 2), repeat=6)
    ]
    for empty, codes in itertools.product(range(6), ((1, 1), (2, 2), (1, 2), (2, 1))):
        filled = iter(codes * 3)
        cells = [None if index == empty else next(filled) for index in range(6)]
        grids.append([cells[:3], cells[3:]])
    return grids


def _fold_condition(draw: _Draw, scalars: list[str], *, checked: bool) -> str:
    """A fold over the cells of ``m``: a fixed sum, a comparison of every or
    some cell, a ranking of a row or a column, a symmetry with a filter; maybe
    behind a check that no cell is empty (a postcondition's, ``checked``), and
    maybe joined with a comparison of a scalar of ``scalars``."""
    compare = draw.pick(["==", "!=", "<", "<=", ">", ">="])
    code = draw.pick(["1", "2"])
    row = draw.pick(["0", "1"])
    drawn = draw.pick(
        [
            f"all([sum([m.outcome[j][k] for k in range(3)]) == {draw.pick(['4', '5', '7'])} for j in range(2)])",
            f"sum([m.outcome[j][k] for j in range(2) for k in range(3)]) {compare} {draw.pick(['6', '9', '12'])}",
            f"all([m.outcome[{row}][k] {compare} {code} for k in range(len(m.columns))])",
            f"any([m.outcome[j][k] {compare} {code} for j in range(len(m.rows)) for k in range(3) if k != j])",
            f"len(set([m.outcome[{row}][k] for k in range(3)])) == 3",
            "all([len(set([m.outcome[j][k] for j in range(2)])) == 2 for k in range(3)])",
            "all([m.outcome[j][k] == m.outcome[k][j] for j in range(2) for k in range(j + 1, 2)])",
            f"not all([m.outcome[{row}][0], m.outcome[{row}][1] - 1])",
            f"sum((m.outcome[0][0], m.outcome[1][2], 1)) {compare} 4",
        ]
    )
    if checked and draw.rng.random() < 0.6:
        drawn = f"all([m.outcome[j][k] is not None for j in range(2) for k in range(3)]) and {drawn}"
    if scalars and draw.rng.random() < 0.3:
        scalar = f"{draw.pick(scalars)}.outcome {draw.pick(['==', '!='])} {draw.pick(_NUMBERS)}"
        drawn = draw.pick([f"{drawn} and {scalar}", f"{scalar} or {drawn}", f"not ({drawn}) and {scalar}"])
    return drawn


def fold_case(seed: int) -> Case:
    """The fold questionnaire of ``seed`` (#3004): a 2 x 3 matrix ``m``, maybe
    checked by a fold over its own cells (``_fold_condition``), then one or two
    Radio / Editbox items, each maybe gated and maybe checked by a fold over
    the matrix and an answer before it. It has no code."""
    rng = random.Random(f"fold:{seed}")
    scalars = ["a", "b"][: rng.randint(1, 2)]
    kinds = {item: rng.choice(["radio", "radio", "editbox"]) for item in scalars}
    draw = _Draw(rng, {"m": "radio", **kinds})
    matrix: dict[str, Any] = {
        "id": "m",
        "blockId": "b1",
        "kind": "MatrixQuestion",
        "title": "m",
        "rows": ["r1", "r2"],
        "columns": ["c1", "c2", "c3"],
        "input": copy.deepcopy(_GRID),
    }
    if rng.random() < 0.5:
        matrix["postcondition"] = [{"predicate": _fold_condition(draw, [], checked=True), "hint": "h"}]
    doc: dict[str, Any] = {
        "title": f"fold fuzz {seed}",
        "blocks": [{"id": "b1", "kind": "Group", "title": "B"}],
        "items": [matrix],
    }
    answers: dict[str, list[Any]] = {"m": _grid_answers()}
    for i, item in enumerate(scalars):
        control, domain = _CONTROLS[kinds[item]]
        entry: dict[str, Any] = {
            "id": item,
            "blockId": "b1",
            "kind": "Question",
            "title": item,
            "input": copy.deepcopy(control),
        }
        if rng.random() < 0.8:
            entry["precondition"] = [{"predicate": _fold_condition(draw, scalars[:i], checked=False)}]
        if rng.random() < 0.3:
            entry["postcondition"] = [{"predicate": _fold_condition(draw, scalars[: i + 1], checked=False), "hint": "h"}]
        doc["items"].append(entry)
        answers[item] = list(domain)
    return Case(seed, doc, answers)


def block_case(seed: int) -> Case:
    """The block questionnaire of ``seed``: two or three Group blocks of one
    or two Radio / Editbox items each. Every block after the first is maybe
    gated by a block-level precondition over the answers of the blocks
    before it, and maybe checked by a block-level postcondition; items keep
    conditions of their own over everything asked before them, an item of a
    gated block included, so a condition reads the answer of an item whose
    whole block a walk skipped. The first block is maybe gated on the
    variables alone, a block's check may read the block's own first answer,
    and an item maybe runs a codeBlock that stores into a variable, so a
    gate may open or close on what code wrote. codeInit binds both variables
    to whole numbers."""
    rng = random.Random(f"block:{seed}")
    sizes = [rng.randint(1, 2) for _ in range(rng.randint(2, 3))]
    names = iter("abcdef")
    layout = [[next(names) for _ in range(size)] for size in sizes]
    ids = [item for block in layout for item in block]
    kinds = {item: rng.choice(["radio", "radio", "editbox"]) for item in ids}
    draw = _Draw(rng, kinds)
    doc: dict[str, Any] = {
        "title": f"block fuzz {seed}",
        "codeInit": "\n".join(f"{var} = {draw.pick(_NUMBERS)}" for var in _VARIABLES),
        "blocks": [],
        "items": [],
    }
    answers: dict[str, list[Any]] = {}
    asked: list[str] = []
    for number, members in enumerate(layout, start=1):
        block: dict[str, Any] = {"id": f"b{number}", "kind": "Group", "title": f"B{number}"}
        if rng.random() < (0.8 if asked else 0.3):
            block["precondition"] = [{"predicate": draw.condition(asked, text=False)}]
        if rng.random() < 0.25:
            block["postcondition"] = [{"predicate": draw.condition([*asked, members[0]], text=False), "hint": "h"}]
        doc["blocks"].append(block)
        for item in members:
            control, domain = _CONTROLS[kinds[item]]
            entry: dict[str, Any] = {
                "id": item,
                "blockId": block["id"],
                "kind": "Question",
                "title": item,
                "input": copy.deepcopy(control),
            }
            if asked and rng.random() < 0.5:
                entry["precondition"] = [{"predicate": draw.condition(asked, text=False)}]
            if rng.random() < 0.3:
                entry["postcondition"] = [{"predicate": draw.condition([*asked, item], text=False), "hint": "h"}]
            if rng.random() < 0.3:
                # A whole number stored into a variable, maybe under a test:
                # a later gate reads what code wrote.
                var = draw.pick(_VARIABLES)
                store = f"{var} = {draw.pick([draw.pick(_NUMBERS), f'{var} + 1', f'{item}.outcome'])}"
                if rng.random() < 0.5:
                    store = f"if {draw.condition([*asked, item], text=False)}:\n    {store}"
                entry["codeBlock"] = store
            doc["items"].append(entry)
            answers[item] = list(domain)
            asked.append(item)
    return Case(seed, doc, answers)


#: The controls lane's items: a Dropdown, a Switch (0 / 1), a Slider and a
#: Radio that may be answered from outside the interview (``external``).
_CONTROL_ITEMS: dict[str, tuple[dict[str, Any], list[Any]]] = {
    "d": ({"control": "Dropdown", "labels": {1: "one", 2: "two", 3: "three"}}, [1, 2, 3]),
    "s": ({"control": "Switch"}, [0, 1]),
    "l": ({"control": "Slider", "min": 0, "max": 3}, [0, 1, 2, 3]),
    "e": ({"control": "Radio", "labels": {1: "one", 2: "two"}}, [1, 2]),
}
#: Folds over answers: calls, so outside the condition grammar.
_FOLDS = [
    "min([{a}, {b}]) == 1",
    "max([{a}, {b}]) >= 1",
    "len([{a}, {b}]) == 2",
    "any(x == 1 for x in [{a}, {b}])",
]


def controls_case(seed: int) -> Case:
    """The controls questionnaire of ``seed``: three or four of a Dropdown
    ``d``, a Switch ``s``, a Slider ``l`` and an external Radio ``e`` in a
    drawn order, each later one maybe gated and maybe checked by a condition
    of the main lane's grammar over the answers before it, and maybe a last
    Radio ``z`` gated by a fold no rewrite unfolds (``min`` / ``max`` /
    ``len`` / a generator), which is outside the grammar. codeInit binds both variables; there is no
    codeBlock. ``Case.drawn`` holds ``external`` when ``e`` is among the items."""
    rng = random.Random(f"controls:{seed}")
    ids = rng.sample(sorted(_CONTROL_ITEMS), rng.randint(3, 4))
    draw = _Draw(rng, dict.fromkeys(ids, "radio"))
    doc: dict[str, Any] = {
        "title": f"controls fuzz {seed}",
        "codeInit": "\n".join(f"{var} = {draw.pick(_NUMBERS)}" for var in _VARIABLES),
        "blocks": [{"id": "b1", "kind": "Group", "title": "B"}],
        "items": [],
    }
    answers: dict[str, list[Any]] = {}
    for i, item in enumerate(ids):
        control, domain = _CONTROL_ITEMS[item]
        entry: dict[str, Any] = {
            "id": item,
            "blockId": "b1",
            "kind": "Question",
            "title": item,
            "input": copy.deepcopy(control),
        }
        if item == "e":
            entry["external"] = True
        if i > 0 and rng.random() < 0.7:
            entry["precondition"] = [{"predicate": draw.condition(ids[:i], text=False)}]
        if rng.random() < 0.3:
            entry["postcondition"] = [{"predicate": draw.condition(ids[: i + 1], text=False), "hint": "h"}]
        doc["items"].append(entry)
        answers[item] = list(domain)
    if rng.random() < 0.4:
        first, second = (f"{item}.outcome" for item in rng.sample(ids, 2))
        control, domain = _CONTROLS["radio"]
        doc["items"].append(
            {
                "id": OUTSIDE_ITEM,
                "blockId": "b1",
                "kind": "Question",
                "title": OUTSIDE_ITEM,
                "input": copy.deepcopy(control),
                "precondition": [{"predicate": draw.pick(_FOLDS).format(a=first, b=second)}],
            }
        )
        answers[OUTSIDE_ITEM] = list(domain)
    return Case(seed, doc, answers, drawn={"external"} if "e" in ids else set())


def check_controls(seed: int) -> list[str]:
    """The violations of controls case ``seed``: every verdict held against
    the walks with the external item asked, and again with it answered from
    outside by each of its codes (it is then never presented, which is no
    skip); and what the validator claims about a fold-gated item."""
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        c = controls_case(seed)
        processor = ValidationProcessor(QMLState(copy.deepcopy(c.doc)))
        found: list[str] = []
        prefills: list[dict[str, Any] | None] = [None]
        if "external" in c.drawn:
            prefills += [{"e": code} for code in c.answers["e"]]
        for prefill in prefills:
            facts = explore(c, prefill=prefill)
            found += [f"{violation} (e answered from outside: {prefill})" if prefill else violation
                      for violation in violations(c, facts, processor)]
            if facts.truncated:
                found.append("the walks were cut off")
        if any(item["id"] == OUTSIDE_ITEM for item in c.doc["items"]):
            found += outside_claims(c)
        return found
    finally:
        logging.disable(previous)


#: Roster masks the model cannot lower (#2942): the expression over ``n``, the
#: control of ``n`` and the answers tried. The first counts people, with more
#: answers than a power is written out for (``grammar.MAX_EXPONENT_VALUES``); the
#: comprehension's length depends on an answer, so no fold writes it out.
_UNLOWERED_MASKS: list[tuple[str, dict[str, Any], list[Any]]] = [
    ("2 ** n.outcome - 1", {"control": "Editbox", "min": 0, "max": 16}, [0, 2]),
    ("sum([k for k in [1, 2, 4] if n.outcome == 1])", {"control": "Radio", "labels": {0: "no", 1: "yes"}}, [0, 1]),
]


def roster_case(seed: int) -> Case:
    """The repeated-block questionnaire of ``seed``: a Checkbox ``x`` and
    maybe a Radio ``a``; a Roster over the keys ticked in ``x`` with one or
    two items, the second maybe gated and checked on this iteration's first
    answer; a Group that asks at most ``count`` of its two or three Radio
    members, each maybe gated; and a last Radio ``z``, maybe gated on what
    was ticked and on the Group's members, one of which the cap may have left
    out. The oracle ticks nothing, one key and each of two pairs of keys.

    On about a third of the seeds the Roster is driven by a number ``n``
    instead, through a mask the model cannot lower (``_UNLOWERED_MASKS``,
    #2942), which 0 makes empty: ``Case.drawn`` then holds ``unlowered_mask``.
    The form comes from a generator of its own, so the rest of a seed's
    questionnaire is the one it draws without it."""
    rng = random.Random(f"roster:{seed}")
    draw = _Draw(rng, dict.fromkeys(["x", "a", "p", "q", "c", "d", "f", "z"], "radio"))
    doc: dict[str, Any] = {
        "title": f"roster fuzz {seed}",
        "codeInit": "\n".join(f"{var} = {draw.pick(_NUMBERS)}" for var in _VARIABLES),
        "blocks": [
            {"id": "b1", "kind": "Group", "title": "B"},
            {
                "id": "r1",
                "kind": "Roster",
                "title": "R",
                "iterateOver": "x.outcome",
                "labels": {1: "one", 2: "two", 4: "four"},
            },
            {"id": "g1", "kind": "Group", "title": "G", "count": rng.randint(1, 2)},
            {"id": "b4", "kind": "Group", "title": "E"},
        ],
        "items": [],
    }
    answers: dict[str, list[Any]] = {}

    def add(item: str, block: str, kind: str, domain: list[Any] | None = None, **extra: Any) -> None:
        control, default = _CONTROLS[kind] if kind in _CONTROLS else _CHECKBOXES[kind]
        doc["items"].append(
            {"id": item, "blockId": block, "kind": "Question", "title": item, "input": copy.deepcopy(control), **extra}
        )
        answers[item] = list(domain if domain is not None else default)

    add("x", "b1", "three", [0, 1, 3, 6])
    scalars: list[str] = []
    if rng.random() < 0.6:
        add("a", "b1", "radio")
        scalars.append("a")
    add("p", "r1", rng.choice(["radio", "editbox"]))
    if rng.random() < 0.7:
        extra: dict[str, Any] = {}
        if rng.random() < 0.7:
            extra["precondition"] = [{"predicate": draw.condition([*scalars, "p"], text=False)}]
        if rng.random() < 0.4:
            extra["postcondition"] = [{"predicate": draw.condition([*scalars, "p", "q"], text=False), "hint": "h"}]
        add("q", "r1", "radio", **extra)
    members = ["c", "d", "f"][: rng.randint(2, 3)]
    for member in members:
        extra = {}
        if rng.random() < 0.4:
            # The loader refuses a member that reads a sibling: the cap may
            # leave any of them out.
            extra["precondition"] = [{"predicate": draw.condition(scalars, text=False)}]
        add(member, "g1", "radio", **extra)
    extra = {}
    if rng.random() < 0.8:
        gate = draw.pick(
            [
                _mask_condition(draw, ["x"], scalars),
                draw.condition([*scalars, *members], text=False),
                draw.condition(members, text=False),
            ]
        )
        extra["precondition"] = [{"predicate": gate}]
    add("z", "b4", "radio", **extra)
    masks = random.Random(f"roster-mask:{seed}")
    drawn: set[str] = set()
    if masks.random() < 0.35:
        mask, control, domain = masks.choice(_UNLOWERED_MASKS)
        doc["blocks"][1]["iterateOver"] = mask
        doc["items"].insert(
            1, {"id": "n", "blockId": "b1", "kind": "Question", "title": "n", "input": copy.deepcopy(control)}
        )
        answers["n"], answers["x"] = list(domain), [0, 6]
        drawn.add("unlowered_mask")
    # The loader stamps a Roster's and a capped Group's items with their
    # block's iteration and cap: only a loaded document walks as one.
    return Case(seed, _loaded(doc), answers, drawn=drawn)


#: The masks of the presence lane, with ``x`` a Checkbox and ``m`` the variable
#: its codeBlock may set.
_PRESENCE_MASKS = ["x.outcome", "x.outcome", "x.outcome & 1", "x.outcome + 1", "m", "m"]


def presence_case(seed: int) -> Case:
    """The presence questionnaire of ``seed``: when a Roster item or a member
    of a capped Group is presented, and what its check then says about the
    rest (#2792, #2856). A Checkbox ``x``, maybe left blank, maybe checked to
    hold a key, whose codeBlock may set the mask ``m``; a Roster over ``x`` or
    ``m`` with two Radios, maybe gated, maybe checked (often by a check no
    answer passes), whose codeBlocks may count, copy an answer or change ``x``, so
    a later iteration reads what an earlier one wrote; a Group that asks at
    most ``count`` of its two Radios, each maybe gated and maybe checked the
    same way; and a last Radio ``z``, maybe gated, whose codeBlock may write a
    variable an earlier gate reads. A condition may lie outside the grammar.
    Six items, so the accumulated dead code pass runs too (``DEEP_ITEMS``)."""
    rng = random.Random(f"presence:{seed}")
    draw = _Draw(rng, dict.fromkeys(["x", "p", "q", "c", "d", "z"], "radio"))
    doc: dict[str, Any] = {
        "title": f"presence fuzz {seed}",
        "codeInit": "\n".join(f"{var} = {draw.pick(_NUMBERS)}" for var in [*_VARIABLES, "m"]),
        "blocks": [
            {"id": "b1", "kind": "Group", "title": "B"},
            {
                "id": "r1",
                "kind": "Roster",
                "title": "R",
                "iterateOver": draw.pick(_PRESENCE_MASKS),
                "labels": {1: "one", 2: "two"},
            },
            {"id": "g1", "kind": "Group", "title": "G", "count": rng.choice([1, 1, 2])},
            {"id": "b4", "kind": "Group", "title": "E"},
        ],
        "items": [],
    }

    def add(item: str, block: str, *, gate: list[str], check: list[str], code: list[str], odds: float) -> None:
        control = _CONTROLS["radio"][0] if item != "x" else {"control": "Checkbox", "labels": {1: "one", 2: "two"}}
        entry: dict[str, Any] = {
            "id": item, "blockId": block, "kind": "Question", "title": item, "input": copy.deepcopy(control),
        }
        if gate and rng.random() < 0.5:
            entry["precondition"] = [{"predicate": draw.pick(gate)}]
        if check and rng.random() < odds:
            entry["postcondition"] = [{"predicate": draw.pick(check), "hint": "h"}]
        if code and rng.random() < 0.5:
            entry["codeBlock"] = draw.pick(code)
        doc["items"].append(entry)

    def judged(visible: list[str]) -> list[str]:
        return [draw.condition(visible, text=False) for _ in range(3)]

    # Code that writes a variable an earlier condition reads is a file-order
    # conflict, which withholds every verdict, so most seeds keep to one writer.
    several = rng.random() < 0.25
    add("x", "b1", gate=[], check=["x.outcome > 0", "x.outcome != 0", "x.outcome == 1"], odds=0.5,
        code=["m = x.outcome", "m = x.outcome + 1", "m = x.outcome * 2", "m = 3"])
    for item, seen in (("p", ["x"]), ("q", ["x", "p"])):
        add(item, "r1", gate=[*judged(seen), "v == 1", "v >= 2", "x.outcome == 3"], odds=0.5,
            check=[f"{item}.outcome == 0", f"{item}.outcome == 1", "v == 0", "v <= 1", *judged([*seen, item])],
            code=["v = v + 1", f"v = {item}.outcome", "w = v", "x.outcome = x.outcome + 1",
                  f"w = w + {item}.outcome", "m = 0"] if item == "p" or several else [])
    for item in ("c", "d"):
        add(item, "g1", gate=[*judged(["x"]), "x.outcome == 0", "x.outcome == 1", "v == 1"], odds=0.4,
            check=[f"{item}.outcome == 0", f"{item}.outcome == 0", *judged(["x", item])],
            code=["v = v + 1", f"w = {item}.outcome"] if several else [])
    add("z", "b4", gate=[*judged(["x"]), "x.outcome == 0", "c.outcome == 1", "d.outcome == 1"], odds=0.2,
        check=["z.outcome == 0", *judged(["x", "z"])], code=["v = 1", "w = 2", "v = z.outcome"] if several else [])
    answers: dict[str, list[Any]] = {item["id"]: list(_CONTROLS["radio"][1]) for item in doc["items"]}
    answers["x"] = [0, 1, 3, None] if rng.random() < 0.4 else [0, 1, 3]
    return Case(seed, _loaded(doc), answers)


#: The answers of the scoped-answer lane: the item's shape, one answer of it
#: as a condition reads it, and what the oracle answers. A list answer holds an
#: empty cell on some walk, and the whole answer may be left blank.
_SCOPED_ANSWERS: dict[str, tuple[dict[str, Any], str, list[Any]]] = {
    "radio": ({"kind": "Question"}, "{i}.outcome", [1, 2, None]),
    "matrix": ({"kind": "MatrixQuestion", "rows": ["A"], "columns": ["B"]}, "{i}.outcome[0][0]", [[[1]], [[None]], None]),
    "group": ({"kind": "QuestionGroup", "questions": ["A"]}, "{i}.outcome[0]", [[2], [None], None]),
}


def scoped_answer_case(seed: int) -> Case:
    """The scoped-answer questionnaire of ``seed``: what a condition reads of an
    answer given in a Roster or a capped Group when it is empty, or when code
    stored into it (#3088). A Roster over one or two keys with ``p`` (a Radio, or a
    one-cell matrix or QuestionGroup) and a Radio ``q``; a Group that asks one
    or two of ``c`` and ``d``, of the same shapes; and a Radio ``z``. A gate or a
    check reads an answer given before it, or its own item's, which a gate
    finds empty. A codeBlock stores a number, inside the domain or outside it,
    into its own item's answer or a later one's."""
    rng = random.Random(f"scoped-answer:{seed}")
    radio = {"control": "Radio", "labels": {1: "one", 2: "two"}}
    shapes = {item: rng.choice(["radio", "radio", "matrix", "group"]) for item in "pcd"} | {"q": "radio", "z": "radio"}
    doc: dict[str, Any] = {
        "title": f"scoped answer fuzz {seed}",
        "blocks": [
            {"id": "r1", "kind": "Roster", "title": "R", "iterateOver": rng.choice(["1", "3"]), "labels": {1: "one", 2: "two"}},
            {"id": "g1", "kind": "Group", "title": "G", "count": rng.choice([1, 1, 2])},
            {"id": "b1", "kind": "Group", "title": "E"},
        ],
        "items": [],
    }

    def condition(item: str, *, own_check: bool = False) -> str:
        read = _SCOPED_ANSWERS[shapes[item]][1].format(i=item)
        if own_check:
            # Forms an empty answer fails: an item's own check is judged on
            # filled-in answers (#1839), in a Roster or out of one.
            return rng.choice([f"{read} == 1", f"{read} == 2", f"{read} == 3", f"{read} > 1"])
        return rng.choice(
            [
                f"{read} not in [1, 2]", f"{read} not in [1, 2]", f"{read} in [1, 2]", f"{read} == 1", f"{read} == 2",
                f"{read} == 3", f"{read} != 1", f"not {read}", f"{read} > 1", f"{item}.outcome is None",
            ]
        )

    # A member of a capped Group may read no sibling: the loader refuses it.
    order = {"p": ("r1", ""), "q": ("r1", "p"), "c": ("g1", "pq"), "d": ("g1", "pq"), "z": ("b1", "pqcd")}
    for item, (block, before) in order.items():
        entry: dict[str, Any] = {
            "id": item, "blockId": block, "title": item, "input": copy.deepcopy(radio), **_SCOPED_ANSWERS[shapes[item]][0],
        }
        if rng.random() < 0.6:
            entry["precondition"] = [{"predicate": condition(rng.choice([*before, item]))}]
        if rng.random() < 0.4:
            checked = rng.choice([*before, item, item])
            entry["postcondition"] = [{"predicate": condition(checked, own_check=checked == item), "hint": "h"}]
        stored = rng.choice({"p": "ppqc", "q": "qqcd", "c": "cz", "d": "dz", "z": "z"}[item])
        if shapes[stored] == "radio" and rng.random() < 0.35:
            entry["codeBlock"] = f"{stored}.outcome = {rng.choice([1, 2, 3])}"
        doc["items"].append(entry)
    return Case(seed, _loaded(doc), {item: list(_SCOPED_ANSWERS[shapes[item]][2]) for item in order})


#: codeBlock statements of the idiom lane by what they draw, ``{x}`` / ``{y}``
#: variables, ``{p}`` an item asked no later than the block, ``{k}`` a literal and
#: ``t`` an item asked after it: None tests of an answer that guard, choose
#: or follow a store (#2786), text stored into the later item for certain, under a
#: test, taken back, or beside a statement that may stop the block (#2764), and
#: a Roster mask counted by ``n`` (#3090).
_IDIOMS: dict[str, list[str]] = {
    "none_test": [
        "if {p}.outcome is None:\n    {x} = {k}",
        "if {p}.outcome is None:\n    {x} = {k}\nelse:\n    {x} = {p}.outcome + 1",
        "if {p}.outcome is not None:\n    {x} = {p}.outcome",
        "if not ({p}.outcome is None):\n    if {p}.outcome > 1:\n        {x} = 3",
        "if {p}.outcome is None or {p}.outcome == 1:\n    {x} = {k}\nelse:\n    {y} = {p}.outcome",
        "if {p}.outcome is not None and {p}.outcome > 1:\n    {x} = {p}.outcome",
        "{x} = {p}.outcome if {p}.outcome is not None else {k}",
        "{x} = {p}.outcome if {p}.outcome is None else {k}",
        "{x} = int({p}.outcome is None)",
        "{p}.outcome = {k}\nif {p}.outcome is None:\n    {x} = 3",
        "if {p}.outcome is None:\n    {p}.outcome = 1\nif {p}.outcome is None:\n    {x} = 3",
    ],
    "text_store": [
        't.outcome = "hi"',
        't.outcome = "hi"',
        't.outcome = ""',
        '{x} = {k}\nt.outcome = "hi"\n{y} = {p}.outcome + 1',
        '{x} = {p}.outcome + 1\nt.outcome = "hi"',
        'if {p}.outcome == 1:\n    t.outcome = "hi"',
        't.outcome = "hi"\nt.outcome = None',
        't.outcome = "hi"\nt.from_outcome(None)',
        'al = t\nt.outcome = "hi"\nal.outcome = None',
        't.outcome = None',
        't.outcome = "hi"\n{x} = 1 // 0',
    ],
    "power": ["{x} = 2 ** n.outcome - 1", "{x} = 3 ** n.outcome", "{y} = 2 ** n.outcome\n{x} = {y} - 1"],
}


def idiom_case(seed: int) -> Case:
    """The idiom questionnaire of ``seed``: a count ``n`` (0 to 2) and a Radio
    ``a``, either of which may be left blank, ``a`` maybe gated on ``n``; a
    Radio ``h``; one or two statements of ``_IDIOMS`` on the codeBlocks of
    ``a`` and ``h``; an item ``t`` such a block may answer first, maybe gated;
    on some seeds a Roster over the mask ``2 ** n.outcome - 1``; and a last
    Radio ``z`` gated and checked on the variables, the answers, a power of
    ``n`` and, where a Roster was asked, None tests of its item. codeInit sets
    ``t`` to the text itself on some seeds."""
    rng = random.Random(f"idiom:{seed}")
    editbox = {"control": "Editbox", "min": 0, "max": 2}
    radio = {"control": "Radio", "labels": {1: "one", 2: "two"}}
    roster = rng.random() < 0.3
    drawn: set[str] = set()

    def question(item: str, control: dict[str, Any], block: str = "b1", **extra: Any) -> dict[str, Any]:
        return {"id": item, "blockId": block, "kind": "Question", "title": item, "input": copy.deepcopy(control), **extra}

    def condition(reads: list[str]) -> str:
        def atom() -> str:
            item = rng.choice(reads)
            return rng.choice(
                [
                    f"v {rng.choice(['==', '!=', '>', '<'])} {rng.choice(_LITERALS)}",
                    f"w {rng.choice(['==', '!=', '>', '<'])} {rng.choice(_LITERALS)}",
                    f"v == {rng.choice(_LITERALS)} and w == {rng.choice(_LITERALS)}",
                    # True of a ``None`` alone.
                    rng.choice(["not v and v != 0", "not w and w != 0"]),
                    f"2 ** n.outcome {rng.choice(['==', '>', '<'])} {rng.choice(['1', '2', '3', '5'])}",
                    f"{item}.outcome is None or {item}.outcome > {rng.choice(_NUMBERS)}",
                    f"{item}.outcome is not None and {item}.outcome == {rng.choice(_LITERALS)}",
                ]
            )

        return atom() if rng.random() < 0.7 else f"({atom()}) or ({atom()})"

    n = question("n", editbox)
    a = question("a", radio)
    h = question("h", radio)
    t = question("t", {"control": "Textarea"} if rng.random() < 0.6 else radio)
    if rng.random() < 0.4:
        a["precondition"] = [{"predicate": rng.choice(["n.outcome == 1", "n.outcome is not None", "2 ** n.outcome > 1"])}]
    if rng.random() < 0.3:
        h["precondition"] = [{"predicate": rng.choice(["n.outcome != 1", "a.outcome is None"])}]
    if rng.random() < 0.3:
        t["precondition"] = [{"predicate": rng.choice(["n.outcome == 2", "a.outcome == 1"])}]
    for host, asked in ((a, ["n", "a"]), (h, ["n", "a", "h"])):
        units = []
        for _ in range(rng.choice([0, 1, 1, 2])):
            category = rng.choice(["none_test", "none_test", "text_store", "power"])
            drawn.add(category)
            x, y = rng.sample(_VARIABLES, 2)
            units.append(rng.choice(_IDIOMS[category]).format(x=x, y=y, p=rng.choice(asked), k=rng.choice(_LITERALS)))
        if units:
            host["codeBlock"] = "\n".join(units)
    # On some seeds the last block is one statement whose effect the gate of
    # ``z``, or codeInit's own text, is there to see: drawn apart, they seldom meet.
    aimed = rng.choice(["plain_none", "init_text"]) if rng.random() < 0.2 else None
    if aimed == "plain_none":
        h["codeBlock"] = "v = {p}.outcome if {p}.outcome is None else {k}".format(p=rng.choice(["n", "a"]), k=rng.choice(_NUMBERS))
        h.pop("precondition", None)
    elif aimed == "init_text":
        a.pop("codeBlock", None)
        h["codeBlock"] = 't.outcome = "hi"'
        h.pop("precondition", None)
    items = [n, a, h, t]
    blocks = [{"id": "b1", "kind": "Group", "title": "B"}]
    answers: dict[str, list[Any]] = {
        "n": [None, 0, 1, 2],
        "a": [None, 1, 2],
        "h": [1],
        "t": ["a"] if t["input"]["control"] == "Textarea" else [1],
        "z": [1],
    }
    reads = ["n", "a"]
    if roster:
        drawn.add("roster")
        blocks.append(
            {"id": "r1", "kind": "Roster", "title": "R", "iterateOver": "2 ** n.outcome - 1", "labels": {1: "o", 2: "t"}}
        )
        items.append(question("p", radio, "r1"))
        answers["p"] = [1, 2]
        reads = ["p", "p", "n"]
    blocks.append({"id": "b9", "kind": "Group", "title": "Z"})
    z = question("z", radio, "b9")
    if aimed == "plain_none":
        z["precondition"] = [{"predicate": "not v and v != 0"}]
    elif rng.random() < 0.5:
        z["precondition"] = [{"predicate": condition(reads)}]
    if rng.random() < 0.7:
        z["postcondition"] = [{"predicate": condition(reads), "hint": "h"}]
    items.append(z)
    # A variable no codeBlock assigns is frozen at its codeInit constant.
    n["codeBlock"] = "v += 0\nw += 0"
    init = ["v = 0", "w = 0"]
    if aimed == "init_text" or rng.random() < 0.1:
        # The baseline a later store of the same text does not change.
        init.append(rng.choice(['t.from_outcome("hi")', 't.outcome = "hi"', 'al = t\nal.from_outcome("hi")']))
        drawn.add("init_text")
    doc = {"title": f"idioms {seed}", "codeInit": "\n".join(init), "blocks": blocks, "items": items}
    return Case(seed, _loaded(doc), answers, drawn=drawn)


def _loaded(doc: dict[str, Any]) -> dict[str, Any]:
    """``doc`` (blocks, and items naming their block) written as a QML
    document and read back by the loader, so block kinds that work through
    what the loader stamps on their items (Roster, a ``count`` cap) are
    walked and modelled as in the product."""
    from askalot_qml.core.qml_loader import QMLLoader

    blocks = []
    for block in doc["blocks"]:
        items = [
            {key: value for key, value in item.items() if key != "blockId"}
            for item in doc["items"]
            if item["blockId"] == block["id"]
        ]
        blocks.append({**block, "items": items})
    questionnaire: dict[str, Any] = {"title": doc["title"]}
    if "codeInit" in doc:
        questionnaire["codeInit"] = doc["codeInit"]
    questionnaire["blocks"] = blocks
    source = yaml.safe_dump({"qmlVersion": "2.0", "questionnaire": questionnaire}, sort_keys=False)
    return QMLLoader().load_from_string(source)


def _ordering(rng: random.Random, read: str) -> str:
    n = rng.choice([0, 1, 2])
    return rng.choice(
        [f"{read} > {n}", f"{read} >= {n}", f"{read} < {n}", f"{read} + 1 > {n}", f"{read} - 1 <= {n}", f"-{read} < {n}"]
    )


def _truth(rng: random.Random, read: str) -> str:
    n = rng.choice([0, 1, 2])
    return rng.choice(
        [
            f"{read} == {n}",
            f"{read} != {n}",
            f"not {read}",
            f"{read}",
            f"{read} in [1, 2]",
            f"not {read} and {read} != 0",
            f"{read} not in [0, 1]",
        ]
    )


def _blank_test(rng: random.Random, reads: list[str]) -> str:
    """An ``if`` test with at least one ordering of a read that may be
    blank (which raises), joined to truth tests and more orderings."""
    parts = [_ordering(rng, rng.choice(reads))]
    for _ in range(rng.choice([0, 0, 0, 1, 1, 2])):
        read = rng.choice(reads)
        parts.append(_truth(rng, read) if rng.random() < 0.7 else _ordering(rng, read))
    rng.shuffle(parts)
    test = parts[0]
    for part in parts[1:]:
        test = f"{test} {rng.choice(['and', 'or'])} {part}"
    return test


def _variable_case(rng: random.Random, seed: int) -> Case:
    """The variable mode of the blank lane: Radio ``a`` and ``q`` in a
    drawn order, each maybe refusing a blank; ``a``'s codeBlock sets the
    variable ``v`` under a test that orders ``a``'s own answer (a raise on
    a blank) beside a read the model may not follow (the other item's
    answer, asked before or after; a variable another block copied an answer
    into; a flag an earlier ``if`` set); ``q`` may store or branch too; and
    a last Radio ``g`` is gated or checked on ``v``."""
    radio = {"control": "Radio", "labels": {1: "one", 2: "two", 3: "three"}}

    def question(item: str, **extra: Any) -> dict[str, Any]:
        return {"id": item, "blockId": "b1", "kind": "Question", "title": item, "input": copy.deepcopy(radio), **extra}

    start, flipped = rng.choice([(0, 1), (1, 0)])
    own = rng.choice(["a.outcome > 0", "a.outcome > 1", "a.outcome < 3", "a.outcome + 1 > 1"])
    beside = rng.choice(
        [
            None,
            "not q.outcome",
            "q.outcome",
            "q.outcome != 1",
            "x",
            "not x and x != 0",
            "x != 0",
            "t",
            "u",
            "q.outcome > 0",
        ]
    )
    first: list[str] = []
    if beside in ("x", "not x and x != 0", "x != 0"):
        first.append(rng.choice(["x = q.outcome", "x = a.outcome", ""]))
    if beside in ("t", "u"):
        first.append(f"t = 0\nif {rng.choice(['not q.outcome', 'q.outcome', 'not x and x != 0'])}:\n    t = 1")
        if beside == "u":
            first.append("u = t")
    test = own if beside is None else f"{own} {rng.choice(['and', 'or'])} {beside}"
    shape = rng.choice(["flat", "flat", "nested", "enclosed", "before"])
    if shape == "nested" and beside:
        body = f"if {own}:\n    if {beside}:\n        v = {flipped}"
    elif shape == "enclosed" and beside:
        body = f"if {beside}:\n    if {own}:\n        v = {flipped}"
    elif shape == "before":
        body = f"x = q.outcome + 1\nif {own}:\n    v = {flipped}"
    else:
        body = f"if {test}:\n    v = {flipped}"
    code = "\n".join([line for line in first if line] + [body])
    a = question("a", codeBlock=code)
    q = question("q")
    if beside in ("x", "not x and x != 0", "x != 0") and rng.random() < 0.6:
        # The variable the other block's test reads is stored here.
        q["codeBlock"] = rng.choice(["x = q.outcome", "y = q.outcome\nx = y"])
    elif rng.random() < 0.4:
        q["codeBlock"] = rng.choice(["x = q.outcome", f"if q.outcome > 1:\n    v = {start}", "y = q.outcome\nx = y"])
    for item in (a, q):
        if rng.random() < 0.6:
            item["postcondition"] = [{"predicate": f"{item['id']}.outcome is not None", "hint": "h"}]
    g = question("g")
    condition = f"v == {rng.choice([start, flipped])}"
    if rng.random() < 0.5:
        g["precondition"] = [{"predicate": condition}]
    else:
        g["postcondition"] = [{"predicate": condition, "hint": "h"}]
    items = [a, q, g] if rng.random() < 0.5 else [q, a, g]
    doc = {
        "title": f"blank fuzz {seed}",
        "codeInit": "\n".join([f"v = {start}", *(["x = 0"] if rng.random() < 0.8 else []), "t = 0", "u = 0"]),
        "blocks": [{"id": "b1", "kind": "Group", "title": "B"}],
        "items": items,
    }
    return Case(seed, doc, {"a": [None, 1, 2, 3], "q": [None, 1, 2], "g": [1]})


def blank_case(seed: int) -> Case:
    """The blank-answer questionnaire of ``seed``: a scalar ``q`` that may be
    left blank; maybe a gated scalar ``c`` and a 2x1 matrix ``m``; a codeBlock
    (on ``q`` itself or on a later scalar ``b``) that stores answers into
    variables another block also writes, rewrites an answer, and branches on
    an ``if`` test ordering a possibly blank read; maybe a first item ``e``
    whose codeBlock reads ``q`` before it is asked; and a last Radio ``g``
    gated or checked on what the code left. Half the seeds draw the variable
    mode instead (``_variable_case``). Every scalar the code reads may
    be left blank (the last item and an early reader are always answered). Nothing is redrawn through a grammar: what the validator cannot
    verify here it must report or get right."""
    rng = random.Random(f"blank:{seed}")
    if rng.random() < 0.5:
        return _variable_case(rng, seed)
    radio = {"control": "Radio", "labels": {1: "one", 2: "two", 3: "three"}}
    editbox = {"control": "Editbox", "min": 0, "max": 3}

    def question(item: str, control: dict[str, Any], **extra: Any) -> dict[str, Any]:
        return {"id": item, "blockId": "b1", "kind": "Question", "title": item, "input": copy.deepcopy(control), **extra}

    def control() -> dict[str, Any]:
        return rng.choice([radio, editbox])

    own = rng.random() < 0.5
    host = "q" if own else "b"
    reads = ["q.outcome", f"{host}.outcome"]
    use_var = rng.random() < 0.5
    use_matrix = rng.random() < 0.25
    use_gated = rng.random() < 0.3
    if use_var:
        reads += ["x", "x"]
    if use_matrix:
        reads.append("m.outcome[1][0]")
    if use_gated:
        reads.append("c.outcome")
    before = [f"{host}.outcome = 1 if {host}.outcome else 2", "q.outcome = 1 if q.outcome else 2"]
    if use_var:
        before += [
            "x = q.outcome",
            f"x = {host}.outcome",
            "x = q.outcome if q.outcome else 3",
            "if not q.outcome:\n    x = 2",
            "y = q.outcome\nx = y",
        ]
        if use_matrix:
            before.append("x = m.outcome[1][0]")
    first = rng.sample(before, min(len(before), rng.choice([0, 1, 1, 2])))
    target = rng.choice([f"{host}.outcome", f"{host}.outcome", "q.outcome"])
    test = _blank_test(rng, rng.sample(reads, min(len(reads), rng.choice([1, 2, 2]))))
    body = f"if {test}:\n    {target} = 3"
    if rng.random() < 0.3:
        body += f"\nelse:\n    {target} = 0"
    if rng.random() < 0.3:
        body = f"{target} = 1\n{body}"
    after = ["q.outcome = 1", *(["m.outcome[1][0] = 1"] if use_matrix else []), *(["x = 1"] if use_var else [])]
    last = rng.sample(after, rng.choice([0, 0, 1]))
    code = "\n".join([*first, body, *last])

    items: list[dict[str, Any]] = []
    answers: dict[str, list[Any]] = {}
    if rng.random() < 0.25:
        # Reads an answer asked later: blank at this point on every walk.
        early = rng.choice(["if q.outcome:\n    early = 1", "early = 1 if q.outcome is None else 2", "if q.outcome > 0:\n    early = 1"])
        items.append(question("e", radio, codeBlock=early))
        answers["e"] = [1]
    q = question("q", control())
    if use_var and not own and rng.random() < 0.6:
        q["codeBlock"] = rng.choice(["x = q.outcome", "y = q.outcome\nx = y"])
    if rng.random() < 0.2:
        q["postcondition"] = [{"predicate": "q.outcome is not None", "hint": "h"}]
    items.append(q)
    answers["q"] = [None, 1, 2, 3]
    if use_gated:
        gated = question("c", control())
        if rng.random() < 0.5:
            gated["precondition"] = [{"predicate": "q.outcome == 1"}]
        items.append(gated)
        answers["c"] = [None, 1, 3]
    if use_matrix:
        items.append(
            {
                "id": "m",
                "blockId": "b1",
                "kind": "MatrixQuestion",
                "title": "m",
                "rows": ["r1", "r2"],
                "columns": ["c1"],
                "input": {"control": "Radio", "labels": {1: "one", 2: "two"}},
            }
        )
        answers["m"] = [[[1], [None]], [[1], [2]]]
    if own:
        q["codeBlock"] = code
    else:
        host_control = control()
        items.append(question("b", host_control, codeBlock=code))
        # Codes the control takes: a Radio refuses 0 before any code runs.
        answers["b"] = [None, 1, 2] if host_control["control"] == "Radio" else [None, 0, 2]
    n = rng.choice([3, 3, 0])
    g = question("g", {"control": "Radio", "labels": {1: "one", 2: "two"}})
    reads_early = any(item["id"] == "e" for item in items) and rng.random() < 0.5
    condition = f"early == {rng.choice([0, 1, 2])}" if reads_early else f"{target} == {n}"
    if rng.random() < 0.75:
        g["precondition"] = [{"predicate": condition}]
    else:
        g["postcondition"] = [{"predicate": condition, "hint": "h"}]
    items.append(g)
    answers["g"] = [1]
    doc: dict[str, Any] = {"title": f"blank fuzz {seed}", "blocks": [{"id": "b1", "kind": "Group", "title": "B"}], "items": items}
    init = []
    if use_var and rng.random() < 0.8:
        init += ["x = 0", "y = 0"]
    if any(item["id"] == "e" for item in items):
        init.append("early = 0")
    if init:
        doc["codeInit"] = "\n".join(init)
    return Case(seed, doc, answers)


def known_blank(c: Case, violation: str) -> int | None:
    """The open issue a violation on blank case ``c`` is consistent with, or
    None. A triage aid and a check on the pinned seeds, never an excuse: the
    lane's test allows a violation only on a seed pinned by number. An issue
    has an arm here only while a seed of the lane shows it; none does now
    (#2772's left with its fix)."""
    return None


def check_lane(
    lane: Any, seed: int, max_runs: int = 400, processor: ValidationProcessor | None = None
) -> list[str]:
    """The violations of ``lane(seed)`` (logging silenced while it runs), and
    a walk cut off at ``max_runs``: a lane's answers are meant to be walked
    whole. ``processor`` is the seed's validator where the caller has one."""
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        c = lane(seed)
        facts = explore(c, max_runs)
        found = violations(c, facts, processor)
        if facts.truncated:
            found.append(f"the walks were cut off at {max_runs} runs")
        if facts.looped:
            found.append("a walk was presented a place it had already answered")
        return found
    finally:
        logging.disable(previous)


def unverified_conditions(c: Case) -> list[str]:
    """The conditions of ``c`` the validator left out or read inexactly
    (``skipped_condition``, ``inexact_condition``), as ``item kind: type``
    (``a precondition: skipped_condition``, or a Roster's ``r1 iterateOver:
    skipped_condition``; the kind is the one the finding's
    message names, so a gate left out is told from a check left out): a lane
    drawn inside the grammar expects none, or its verdict checks pass on
    conditions nothing verified."""
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        issues = ValidationProcessor(QMLState(copy.deepcopy(c.doc))).to_issues()
    finally:
        logging.disable(previous)
    found: list[str] = []
    for issue in issues:
        if issue["type"] in ("skipped_condition", "inexact_condition"):
            kind = next(
                (
                    k
                    for k in ("precondition", "postcondition", "codeBlock", "iterateOver")
                    if f"has a {k} that" in issue["message"] or f"has an {k} that" in issue["message"]
                ),
                "condition",
            )
            found.append(f"{issue.get('item_id')} {kind}: {issue['type']}")
    return sorted(found)


def qml_source(doc: dict[str, Any]) -> str:
    """A generated one-block questionnaire as the QML document the loader
    reads (``QMLLoader.load_from_string``)."""
    block = {
        "id": doc["blocks"][0]["id"],
        "title": doc["blocks"][0]["title"],
        "items": [{key: value for key, value in item.items() if key != "blockId"} for item in doc["items"]],
    }
    questionnaire: dict[str, Any] = {"title": doc["title"]}
    if "codeInit" in doc:
        questionnaire["codeInit"] = doc["codeInit"]
    questionnaire["blocks"] = [block]
    return yaml.safe_dump({"qmlVersion": "2.0", "questionnaire": questionnaire}, sort_keys=False)


def _answer_reads(source: str) -> set[str]:
    """The items whose answer the condition ``source`` reads."""
    return {
        node.value.id
        for node in ast.walk(ast.parse(source, mode="eval"))
        if isinstance(node, ast.Attribute) and node.attr == "outcome" and isinstance(node.value, ast.Name)
    }


def _keep_to_the_walk(doc: dict[str, Any]) -> None:
    """Drop a condition reading an answer asked after its item, until none is
    left (dropping one can move the walk's order, ``navigation_path``): the
    model reads such an answer as given, the runtime as not asked yet. What a
    later codeBlock writes (#2260) and what code stores before an item is
    asked (#2259) stay in."""
    for _ in range(6):
        state = QMLState(copy.deepcopy(doc))
        FlowProcessor(state)
        position = {item_id: i for i, item_id in enumerate(state.get_navigation_path())}
        changed = False
        for item in doc["items"]:
            for kind in ("precondition", "postcondition"):
                for condition in item.get(kind) or []:
                    reads = _answer_reads(condition["predicate"])
                    if any(position.get(r, -1) > position[item["id"]] for r in reads):
                        item.pop(kind)
                        changed = True
                        break
        if not changed:
            return


def unsound(doc: dict[str, Any]) -> list[str]:
    """The violations of a hand-written one-block questionnaire of Radio
    (codes 1, 2), Editbox (0..2), Textarea and 2x1 Radio matrix items: the
    regression tests' oracle."""
    answers = {}
    for item in doc["items"]:
        control = item["input"]["control"]
        kind = "matrix" if item.get("kind") == "MatrixQuestion" else {"Radio": "radio", "Editbox": "editbox", "Textarea": "textarea"}[control]
        answers[item["id"]] = list(_CONTROLS[kind][1])
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        c = Case(-1, doc, answers)
        return violations(c, explore(c))
    finally:
        logging.disable(previous)


def explore(c: Case, max_runs: int = 400, prefill: dict[str, Any] | None = None) -> Facts:
    """Walk every combination of ``c``'s answers through the runtime, with the
    external items of ``prefill`` answered from outside the interview when
    the walk reaches them (``FlowProcessor.apply_external_inputs``)."""
    facts = Facts()
    state = QMLState(copy.deepcopy(c.doc))
    processor = FlowProcessor(state)
    if prefill:
        processor.apply_external_inputs(state, dict(prefill))
    order = [item["id"] for item in c.doc["items"]]
    costs = {item["id"]: answer_cost(item) for item in c.doc["items"]}

    def walk(current: QMLState, presented: list[Any]) -> None:
        if facts.runs >= max_runs:
            facts.truncated = True
            return
        item = FlowProcessor.from_cached_state(current).get_current_item(current, backward=False)
        # An item the prefill answered on the way was reached and accepted
        # without being presented; one whose check refused it is asked.
        supplied = {i for i in current.get_history() if current.is_externally_supplied(i)}
        for reached in (facts.prefilled, facts.reached, facts.accepted, facts.accepted_value):
            reached.update(supplied)
        # A place in a walk is an item in one iteration: a Roster presents its
        # items once per selected key. ``isLast`` is the end-of-walk recap of a
        # visited item (a codeBlock write marks one visited too), never a
        # presentation.
        place = None if item is None else (item["id"], item.get("_roster_current_key"))
        if place in presented and not item.get("isLast"):
            # The runtime presented a place again (a Roster pass restarted):
            # this walk neither completed nor skipped anything it can vouch for.
            facts.runs += 1
            facts.looped = True
            return
        if item is None or item.get("isLast"):
            facts.runs += 1
            facts.completed += 1
            seen = {item_id for item_id, _ in presented} | supplied
            facts.skipped.update(i for i in order if i not in seen)
            return
        item_id = item["id"]
        facts.reached.add(item_id)
        facts.longest = max(facts.longest, costs[item_id] + sum(costs[seen] for seen, _ in presented))
        for answer in c.answers[item_id]:
            branch = copy.deepcopy(current)
            result = FlowProcessor.from_cached_state(branch).process_item(
                branch, item_id, copy.deepcopy(answer), source=SOURCE_RESPONDENT
            )
            if result.get("success"):
                facts.accepted.add(item_id)
                (facts.accepted_blank if leaves_blank(c.doc, item_id, answer) else facts.accepted_value).add(item_id)
                walk(branch, [*presented, place])
            else:
                facts.rejected.add(item_id)

    walk(state, [])
    return facts


def leaves_blank(doc: dict[str, Any], item_id: str, answer: Any) -> bool:
    """Whether ``answer`` is blank, or has an empty cell, where no check the
    item answers to tests it against ``None``: such an answer may pass a check
    no filled-in one meets, and the check is INFEASIBLE all the same."""
    entry = next(item for item in doc["items"] if item["id"] == item_id)
    if isinstance(answer, list) and entry.get("questions"):
        answer = [*answer, *[None] * (len(entry["questions"]) - len(answer))]
    empty = {()} if answer is None else {
        path
        for i, cell in enumerate(answer if isinstance(answer, list) else [])
        for path in ([(i,)] if cell is None else [(i, j) for j, c in enumerate(cell) if c is None] if isinstance(cell, list) else [])
    }
    if not empty:
        return False
    block = next((b for b in doc.get("blocks") or [] if b["id"] == entry.get("blockId")), {})
    tested = set()
    for condition in [*(block.get("postcondition") or []), *(entry.get("postcondition") or [])]:
        lengths = declared_lengths(doc["items"])
        for read in none_test_operands(parse_condition(condition["predicate"], lengths).tree):
            path = []
            while isinstance(read, ast.Subscript):
                path.append(read.slice.value if isinstance(read.slice, ast.Constant) else None)
                read = read.value
            if outcome_ref_name(read) == item_id:
                if None in path:
                    return False  # Which cell it tests is not known: any may be meant.
                tested.add(tuple(reversed(path)))
    return not empty <= tested


#: Level 4 (accumulated dead code) is quadratic in items: the oracle asks for
#: it only on a questionnaire of at most this many.
DEEP_ITEMS = 6


def violations(
    c: Case, facts: Facts, processor: ValidationProcessor | None = None, deep: bool | None = None
) -> list[str]:
    """Each static verdict on ``c`` the walks refute. ``deep`` also asks
    for the accumulated dead code pass; left out, it follows ``DEEP_ITEMS``."""
    if processor is None:
        processor = ValidationProcessor(QMLState(copy.deepcopy(c.doc)))
    if deep is None:
        deep = len(c.doc["items"]) <= DEEP_ITEMS
    issues = processor.to_issues(deep=True) if deep else processor.to_issues()
    classes = processor.get_item_classifications()
    found: list[str] = []
    block_checks = {block["id"] for block in c.doc.get("blocks") or [] if block.get("postcondition")}
    for entry in c.doc["items"]:
        item = entry["id"]
        types = {i["type"] for i in issues if i.get("item_id") == item}
        pre = (classes.get(item, {}).get("precondition") or {}).get("status")
        post = (classes.get(item, {}).get("postcondition") or {}).get("invariant")
        if item in facts.reached and (pre == "NEVER" or "unreachable_item" in types):
            found.append(f"{item}: reached, but the validator says it never is ({pre})")
        # An item answers to its block's check as to its own.
        checked = entry.get("postcondition") or entry.get("blockId") in block_checks
        # Judged on whole answers (owner decisions on #1839 and #3002).
        if checked and item in facts.accepted_value and (
            post == "INFEASIBLE" or types & {"infeasible_postcondition", "globally_false_postcondition"}
        ):
            found.append(f"{item}: an answer meets its postcondition, but the validator says none does ({post})")
        if pre == "ALWAYS" and item in facts.skipped and not types & _WITHHELD:
            found.append(f"{item}: skipped by a run, but the validator says it is always asked")
        if post == "TAUTOLOGICAL" and item in facts.rejected:
            found.append(f"{item}: a walk refused an answer, but the validator says its postcondition always holds")
        if "accumulated_dead_code" in types and item in facts.reached:
            found.append(f"{item}: reached, but the validator says the checks before it leave no way there (dead code)")
    # One completed walk is a valid completion.
    if facts.completed and any(i["type"] == "global_unsat" for i in issues):
        found.append("a walk completed, but the validator says the questionnaire has no valid completion")
    return found


#: The comparison and arithmetic operators the census names.
_CENSUS_OPERATORS: dict[type, str] = {ast.Mod: "%", ast.FloorDiv: "//", ast.BitAnd: "&"}


def precision(lane: Any, seeds: Any, max_runs: int = 400, processor_of: Any = None) -> tuple[int, int]:
    """``(tight, total)`` over the items of ``lane``'s cases for ``seeds``: an
    item is tight when its reachability verdict is exactly what the walks
    show (ALWAYS: asked on every walk; NEVER: on none; CONDITIONAL: on some
    and not on others) and the validator withheld nothing about it
    (``_WITHHELD``, or a check it could not decide), nor about a condition
    of its block: such a finding names the block and covers every item of
    it. A verdict that is merely sound (ALWAYS weakened to CONDITIONAL, a
    condition left out with a finding) is not tight.

    What the walks cannot decide is left out of both numbers: a case in
    which some walk did not complete (cut off, looped, or stopped
    at an item that refuses every answer, after which what is asked is
    unknown); a Roster or capped-Group member, which the classifier never
    calls ALWAYS even where every walk asks it; and an external item, which a
    prefill may answer. ``processor_of(doc)`` builds the validator (the
    mutation proof swaps it)."""
    tight = total = 0
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        for seed in seeds:
            c = lane(seed)
            facts = explore(c, max_runs)
            if not facts.exhaustive or not facts.runs or facts.completed != facts.runs:
                continue
            processor = (processor_of or (lambda doc: ValidationProcessor(QMLState(copy.deepcopy(doc)))))(c.doc)
            classes = processor.get_item_classifications()
            withheld = {
                i.get("item_id") for i in processor.to_issues() if i["type"] in _WITHHELD | {"undecided_check"}
            } - {None}
            for item in c.doc["items"]:
                item_id = item["id"]
                if item.get("_roster_block_id") or item.get("_group_block_id") or item.get("external"):
                    continue
                shown = (
                    "NEVER"
                    if item_id not in facts.reached
                    else "CONDITIONAL"
                    if item_id in facts.skipped
                    else "ALWAYS"
                )
                status = (classes.get(item_id, {}).get("precondition") or {}).get("status")
                total += 1
                tight += status == shown and not {item_id, item.get("blockId")} & withheld
    finally:
        logging.disable(previous)
    return tight, total


#: The folds the census names.
_CENSUS_CALLS = ("any", "all", "sum", "len", "min", "max")


def census(doc: dict[str, Any]) -> set[str]:
    """What the finished questionnaire ``doc`` holds, by name: its controls
    (``control:Radio``), item kinds other than Question, block shapes
    (``second_block``, ``block_condition``, ``roster``, ``capped_group``),
    ``external``, ``codeInit`` / ``codeBlock``, and the constructs of its
    conditions and code (``is None``, ``is not None``, ``%``, ``//``, ``&``,
    ``subscript``, ``range_end``, a called fold: ``any``, ``all``, ``min``, …). Read off the document after
    ``_keep_to_the_walk``, so it names what the validator sees, not what a
    draw tried."""
    drawn: set[str] = set()
    sources: list[tuple[str, str]] = []
    if doc.get("codeInit"):
        drawn.add("codeInit")
        sources.append((doc["codeInit"], "exec"))
    if len(doc.get("blocks") or []) > 1:
        drawn.add("second_block")
    for block in doc.get("blocks") or []:
        if block.get("kind") == "Roster":
            drawn.add("roster")
        if "count" in block:
            drawn.add("capped_group")
        for kind in ("precondition", "postcondition"):
            for condition in block.get(kind) or []:
                drawn.add("block_condition")
                sources.append((condition["predicate"], "eval"))
    for item in doc["items"]:
        drawn.add(f"control:{item['input']['control']}" if "input" in item else f"kind:{item.get('kind')}")
        if item.get("kind") not in (None, "Question"):
            drawn.add(f"kind:{item['kind']}")
        if item.get("external"):
            drawn.add("external")
        if item.get("codeBlock"):
            drawn.add("codeBlock")
            sources.append((item["codeBlock"], "exec"))
        for kind in ("precondition", "postcondition"):
            sources.extend((condition["predicate"], "eval") for condition in item.get(kind) or [])
    for source, mode in sources:
        try:
            tree = ast.parse(source, mode=mode)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Compare):
                operands = [node.left, *node.comparators]
                for op, left, right in zip(node.ops, operands[:-1], operands[1:], strict=True):
                    beside_none = any(isinstance(side, ast.Constant) and side.value is None for side in (left, right))
                    if beside_none and isinstance(op, (ast.Is, ast.IsNot)):
                        drawn.add("is None" if isinstance(op, ast.Is) else "is not None")
            elif isinstance(node, (ast.BinOp, ast.AugAssign)) and type(node.op) in _CENSUS_OPERATORS:
                drawn.add(_CENSUS_OPERATORS[type(node.op)])
            elif isinstance(node, ast.Subscript):
                drawn.add("subscript")
            elif isinstance(node, ast.Attribute) and node.attr in ("low", "high"):
                drawn.add("range_end")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _CENSUS_CALLS:
                drawn.add(node.func.id)
    return drawn


def lane_digest(lane: Any, seeds: Any) -> str:
    """One digest of the questionnaires and answer lists ``lane`` draws for
    ``seeds``: it moves when any of them does. Both go in by their ``repr``,
    which tells a tuple from a list and a whole-number key from a text one
    where JSON does not; a lane builds its dicts in one order."""
    import hashlib

    digest = hashlib.sha256()
    for seed in seeds:
        c = lane(seed)
        digest.update(repr((c.doc, sorted(c.answers.items()))).encode())
    return digest.hexdigest()


def check(seed: int) -> list[str]:
    """The violations of case ``seed`` (logging silenced while it runs)."""
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        c = case(seed)
        return violations(c, explore(c))
    finally:
        logging.disable(previous)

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
a ``try``), some under an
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
import logging
import random
from dataclasses import dataclass, field
from typing import Any

import yaml
from askalot_qml.core.flow_processor import FlowProcessor
from askalot_qml.core.python_runner import sandbox_names
from askalot_qml.core.validation_processor import ValidationProcessor
from askalot_qml.models.qml_state import SOURCE_RESPONDENT, QMLState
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
#: dependency cycle (the walk's order is then not the model's).
_WITHHELD = {"inexact_condition", "skipped_condition", "undefined_name", "uninitialized_read", "dependency_cycle"}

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
    "power": ["{x} = 2 ** {r}", "{x} **= 2", "{q}.outcome **= 2"],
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


def explore(c: Case, max_runs: int = 400) -> Facts:
    """Walk every combination of ``c``'s answers through the runtime."""
    facts = Facts()
    state = QMLState(copy.deepcopy(c.doc))
    FlowProcessor(state)
    order = [item["id"] for item in c.doc["items"]]

    def walk(current: QMLState, presented: list[str]) -> None:
        if facts.runs >= max_runs:
            return
        try:
            step(current, presented)
        except ValueError as error:
            # #2763: a codeBlock stored a list into a scalar answer, which the
            # runtime refuses to read back. The walk ends where it crashed,
            # and says nothing about the items after.
            if "Question outcome must be scalar" not in str(error):
                raise
            facts.runs += 1

    def step(current: QMLState, presented: list[str]) -> None:
        item = FlowProcessor.from_cached_state(current).get_current_item(current, backward=False)
        # ``isLast`` is the end-of-walk recap of a visited item (a codeBlock
        # write marks one visited too), never a presentation.
        if item is None or item.get("isLast") or item["id"] in presented:
            facts.runs += 1
            facts.skipped.update(i for i in order if i not in presented)
            return
        item_id = item["id"]
        facts.reached.add(item_id)
        for answer in c.answers[item_id]:
            branch = copy.deepcopy(current)
            result = FlowProcessor.from_cached_state(branch).process_item(
                branch, item_id, copy.deepcopy(answer), source=SOURCE_RESPONDENT
            )
            if result.get("success"):
                facts.accepted.add(item_id)
                walk(branch, [*presented, item_id])
            else:
                facts.rejected.add(item_id)

    walk(state, [])
    return facts


def violations(c: Case, facts: Facts, processor: ValidationProcessor | None = None) -> list[str]:
    """Each static verdict on ``c`` the walks refute."""
    if processor is None:
        processor = ValidationProcessor(QMLState(copy.deepcopy(c.doc)))
    issues = processor.to_issues()
    classes = processor.get_item_classifications()
    found: list[str] = []
    for entry in c.doc["items"]:
        item = entry["id"]
        types = {i["type"] for i in issues if i.get("item_id") == item}
        pre = (classes.get(item, {}).get("precondition") or {}).get("status")
        post = (classes.get(item, {}).get("postcondition") or {}).get("invariant")
        if item in facts.reached and (pre == "NEVER" or "unreachable_item" in types):
            found.append(f"{item}: reached, but the validator says it never is ({pre})")
        if entry.get("postcondition") and item in facts.accepted and (
            post == "INFEASIBLE" or types & {"infeasible_postcondition", "globally_false_postcondition"}
        ):
            found.append(f"{item}: an answer meets its postcondition, but the validator says none does ({post})")
        if pre == "ALWAYS" and item in facts.skipped and not types & _WITHHELD:
            found.append(f"{item}: skipped by a run, but the validator says it is always asked")
        if post == "TAUTOLOGICAL" and item in facts.rejected:
            found.append(f"{item}: a walk refused an answer, but the validator says its postcondition always holds")
    return found


def check(seed: int) -> list[str]:
    """The violations of case ``seed`` (logging silenced while it runs)."""
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        c = case(seed)
        return violations(c, explore(c))
    finally:
        logging.disable(previous)

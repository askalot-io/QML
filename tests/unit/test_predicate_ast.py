"""
A fold in a condition is unfolded into the cell-by-cell rule it stands for.

Tests ``predicate_ast.parse_condition`` (#3004), the tree the interview
evaluates and the validator proves:
- on filled-in answers the unfolded condition has the value of the fold
- the written-out form of ``sum``, ``all``, ``any`` and ``len(set([...])) == N``
- bounds and filters: outer loop variables, declared lengths, an empty range
- what stays a call: a generator expression, a filter or a bound read from an
  answer, ``all`` used as a number, a count other than the values listed
- the ceiling on unfolded values, taken before anything is written out
- every node of an unfolded part is a new one
- ``sum()`` keeps raising on an empty answer and on text
- ``surely_read_names``: the names a statement loads whenever it runs
- ``unbound_reads``: the names a codeBlock may read before it has bound them itself;
  ``surely_bound``: the names it has bound whenever it ends

These unit tests compare source text and evaluate both forms with plain Python
over small answers, so the oracle is Python's own fold.
"""

import ast
import itertools
from types import SimpleNamespace

import pytest
from askalot_qml.predicate_ast import (
    MAX_UNFOLDED_VALUES,
    declared_lengths,
    parse_condition,
    surely_bound,
    surely_read_names,
    unbound_reads,
)

LENGTHS = declared_lengths(
    [
        {"id": "m", "kind": "MatrixQuestion", "rows": ["a", "b"], "columns": ["x", "y"]},
        {"id": "g", "kind": "QuestionGroup", "questions": ["p", "q", "r"]},
        {"id": "s", "kind": "Question", "rows": ["not a matrix"]},
    ]
)


def _written_out(source: str) -> str:
    condition = parse_condition(source, LENGTHS)
    assert not condition.too_long
    return ast.unparse(condition.tree)


FOLDS = [
    "sum([m.outcome[j][k] for j in range(2) for k in range(2)]) == 4",
    "all([sum([m.outcome[j][k] for k in range(len(m.columns))]) == 2 for j in range(len(m.rows))])",
    "all([m.outcome[j][k] == m.outcome[k][j] for j in range(2) for k in range(2) if k > j])",
    "all([m.outcome[j][k] == m.outcome[k][j] for j in range(2) for k in range(j + 1, 2)])",
    "all([all([m.outcome[j][k] > 0 for k in range(2) if k > j]) for j in range(2)])",
    "any([m.outcome[j][j] == 2 for j in range(2)])",
    "not any([m.outcome[0][k] > m.outcome[1][k] for k in range(2)])",
    "all([len(set([m.outcome[j][k] for k in range(2)])) == 2 for j in range(2)])",
    "len(set((m.outcome[0][0], m.outcome[0][1], m.outcome[1][0]))) == 3",
    "sum([m.outcome[0][k] * (k - 1) for k in range(2)]) < 0",
    "sum([m.outcome[0][k] for k in range(1, -1, -1)]) - 3 == 0",
    "sum([]) == 0 and m.outcome[0][0] == 1",
    "sum([m.outcome[0][0] for i in range(3) if (i or 2) == 2]) == 2",  # ``or`` returns an operand
    "sum([m.outcome[0][0] for i in range(3) if i and 2 or 0]) == 2",
    "(1 if all([m.outcome[0][0], m.outcome[0][1]]) else 0) == 1",
    "all([]) and not any([]) and m.outcome[0][1] == 2",
    "all([m.outcome[0][0], m.outcome[0][1] - 1]) or m.outcome[1][1] == 0",
]


@pytest.mark.unit
@pytest.mark.parametrize("source", FOLDS)
def test_the_unfolded_condition_has_the_value_of_the_fold(source):
    unfolded = _written_out(source)

    assert not any(isinstance(node, (ast.Call, ast.ListComp)) for node in ast.walk(ast.parse(unfolded)))
    seen = set()
    for cells in itertools.product(range(3), repeat=4):
        m = SimpleNamespace(outcome=[list(cells[:2]), list(cells[2:])], rows=("a", "b"), columns=("x", "y"))
        expected = bool(eval(source, {}, {"m": m}))
        assert bool(eval(unfolded, {}, {"m": m})) is expected, cells
        seen.add(expected)
    assert seen == {True, False}, "the answers do not tell the condition from a constant"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("source", "written_out"),
    [
        ("sum([a.outcome, b.outcome]) > 1", "0 + a.outcome + b.outcome > 1"),
        ("all([a.outcome > 1, b.outcome > 1])", "a.outcome > 1 and b.outcome > 1"),
        ("any([g.outcome[i] == 1 for i in range(len(g.questions))])", "g.outcome[0] == 1 or g.outcome[1] == 1 or g.outcome[2] == 1"),
        ("len(set([a.outcome, b.outcome])) == 2", "a.outcome != b.outcome"),
        ("all([m.outcome[1][k - 1] == 0 for k in range(1)])", "m.outcome[1][-1] == 0"),
        ("a.outcome > 1", "a.outcome > 1"),
    ],
)
def test_the_written_out_form(source, written_out):
    assert _written_out(source) == written_out


@pytest.mark.unit
@pytest.mark.parametrize(
    "source",
    [
        "all(m.outcome[0][k] > 1 for k in range(2))",  # its body cannot see an answer in the sandbox
        "sum([k for k in range(a.outcome)]) > 1",
        "sum([k for k in range(3) if k < a.outcome]) > 1",
        "sum([x for x in [1, 2]]) > 1",
        "sum([k for k in range(0, 3, 0)]) > 1",
        "sum([a.outcome], start=1) > 1",
        "sum([a.outcome], 1) > 1",
        "sum(a.outcome) > 1",
        "sum([*a.outcome]) > 1",
        "sum({a.outcome, 1}) > 1",
        "all([a.outcome, 2]) == 2",  # ``and`` would give the 2
        "len(set([a.outcome, b.outcome])) == 1",
        "len(set([a.outcome, b.outcome])) != 2",
        "len(set([a.outcome])) == 1",
        "all([max([a.outcome, k]) > 1 and any(b.outcome == j for j in range(2)) for k in range(2)])",
        "range(3) == 1",
        "len(s.rows) == 1",
        "all([len(set([1, 2, 3])) == len(g.questions) for g in range(1)])",  # g is the loop's number there
        # A loop variable that hides a built-in: the call raises.
        "all([sum([1]) == 1 for sum in range(1)])",
        "sum([1 for range in range(1) for i in range(2)]) == 2",
        "all([len(m.columns) == 2 for len in range(1)])",
        "all([len(set([a.outcome, 1])) == 2 for set in range(1)])",
        "len(set([random.randint(1, 2), 1, 2])) == 3",  # drawn once, not once per pair
    ],
)
def test_a_fold_that_cannot_be_unfolded_stays_as_written(source):
    assert _written_out(source) == ast.unparse(ast.parse(source, mode="eval"))


@pytest.mark.unit
@pytest.mark.parametrize(
    ("source", "values"),
    [
        ("sum([a.outcome for i in range({n})]) > 1", MAX_UNFOLDED_VALUES),
        ("sum([a.outcome for i in range({n}) if i < 0]) > 1", MAX_UNFOLDED_VALUES),
        ("all([a.outcome > i for i in range(2, {n} + 2)])", MAX_UNFOLDED_VALUES),
        ("len(set([a.outcome * i for i in range({n})])) == {n}", 44),  # 44 values, 946 pairs
    ],
)
def test_the_ceiling_on_unfolded_values(source, values):
    at_the_ceiling = parse_condition(source.format(n=values), {})
    assert not at_the_ceiling.too_long
    assert not any(isinstance(node, ast.ListComp) for node in ast.walk(at_the_ceiling.tree))

    above = source.format(n=values + 1)
    condition = parse_condition(above, {})
    assert condition.too_long
    assert ast.unparse(condition.tree) == ast.unparse(ast.parse(above, mode="eval"))


@pytest.mark.unit
def test_a_range_of_any_length_is_refused_at_once():
    assert parse_condition("sum([1 for i in range(10 ** 1) for j in range(1000000000000)]) > 1", {}).too_long is False
    assert parse_condition("sum([1 for i in range(1000000000000)]) > 1", {}).too_long


@pytest.mark.unit
def test_every_node_of_an_unfolded_part_is_new():
    tree = parse_condition("all([len(set([a.outcome, b.outcome, m.outcome[k][0]])) == 3 for k in range(2)])", {}).tree

    # Operators and contexts are shared by ``ast.parse`` itself.
    nodes = [node for node in ast.walk(tree) if isinstance(node, ast.expr)]
    assert not any(isinstance(node, ast.Call) for node in nodes)
    assert sum(ast.unparse(node) == "a.outcome" for node in nodes) == 4  # two pairs a row, two rows
    assert len({id(node) for node in nodes}) == len(nodes)
    assert all(hasattr(node, "lineno") for node in nodes)


@pytest.mark.unit
@pytest.mark.parametrize("answer", [None, "text"])
def test_a_sum_of_one_answer_still_raises_on_an_empty_one_and_on_text(answer):
    written_out = _written_out("sum([a.outcome]) != 3")
    assert written_out == "0 + a.outcome != 3"
    with pytest.raises(TypeError):
        eval(written_out, {}, {"a": SimpleNamespace(outcome=answer)})


@pytest.mark.unit
def test_a_condition_that_does_not_parse_raises():
    with pytest.raises(SyntaxError):
        parse_condition("sum([a.outcome", {})


@pytest.mark.unit
def test_an_expression_read_for_its_value_keeps_all_and_any_as_calls():
    """A Roster's ``iterateOver``: ``and`` would return an operand, not True."""
    parsed = parse_condition("all([a.outcome, 2]) + sum([k for k in range(3) if k > 1])", {}, truth=False)
    assert ast.unparse(parsed.tree) == "all([a.outcome, 2]) + (0 + 2)"


@pytest.mark.unit
def test_an_item_whose_lists_are_not_lists_declares_no_length():
    assert declared_lengths([{"id": "m", "kind": "MatrixQuestion", "rows": 2, "columns": ["x"]}]) == {("m", "columns"): 1}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("statement", "sure"),
    [
        ("y = x + k", {"x", "k"}),
        ("y = x and k", {"x"}),
        ("y = x if k else z", {"k"}),
        ("y = x < k < z", {"x", "k"}),
        ("y = [x for i in k]", {"k"}),
        ("y = lambda: x", set()),
        ("for i in k:\n    y = x", {"k"}),
        ("while k:\n    y = x", {"k"}),
        ("try:\n    y = x\nexcept ValueError:\n    y = k", set()),
        ("try:\n    y = x\nexcept* ValueError:\n    y = k", set()),
        ("assert x, k", {"x"}),
        ("y: x = k", {"k"}),
        ("x = 1", set()),
        ("x += k", {"x", "k"}),
    ],
)
def test_only_a_name_python_always_loads_is_surely_read(statement, sure):
    assert surely_read_names(ast.parse(statement).body[0]) == sure


@pytest.mark.unit
@pytest.mark.parametrize(
    ("code", "unbound"),
    [
        ("x = x + 1", {"x"}),
        ("x += 1", {"x"}),
        ("x = 1\nx = x + 1\nx += 1", set()),
        ("y = x\nx = 1", {"x"}),
        ("x, y = 1, 2\nz = x + y", set()),
        ("if k:\n    x = 1\ny = x", {"k", "x"}),
        ("if k:\n    x = 1\nelse:\n    x = 2\ny = x", {"k"}),
        ("if k:\n    x = 1\nelif j:\n    pass\nelse:\n    x = 2\ny = x", {"k", "j", "x"}),
        ("if k:\n    x = 1\n    y = x", {"k"}),
        ("if (x := x + 1) > 1:\n    y = x", {"x"}),
        ("if (x := k) > 1:\n    y = x\nz = x", {"k"}),
        ("for x in [1, 2]:\n    pass\ny = x", set()),
        ("for i in range(3):\n    x = i\ny = x + i", set()),
        ("for i in range(0):\n    x = i\ny = x", {"x", "range"}),
        ("for i in range(k):\n    x = i\ny = x", {"x", "k", "range"}),
        ("for i in [1]:\n    if k:\n        break\n    x = i\ny = x", {"k", "x"}),
        ("for i in [1, 2]:\n    x = x + i", {"x"}),
        ("x = 0\nfor i in [1, 2]:\n    x = x + i", set()),
        ("while k:\n    x = 1\ny = x", {"k", "x"}),
        ("try:\n    x = k\nexcept TypeError:\n    x = 0\ny = x", {"k", "TypeError"}),
        ("try:\n    x = k\nexcept TypeError:\n    pass\ny = x", {"k", "TypeError", "x"}),
        ("try:\n    j = k\nfinally:\n    x = 0\ny = x", {"k"}),
        ("match k:\n    case 1:\n        x = 1\n    case _:\n        x = 2\ny = x", {"k"}),
        ("match k:\n    case 1:\n        x = 1\ny = x", {"k", "x"}),
        ("match k:\n    case x if x > 1:\n        y = x", {"k"}),
        ("y = [x for x in k]\nz = x", {"k", "x"}),
        ("y = [x for x in k]\nx = 1\nz = x", {"k"}),
        ("x = [x for x in k]\ny = x", {"k"}),
        ("for i in [1]:\n    x = [x for x in k]\ny = x", {"k"}),
        ("x = [x for x in x]", {"x"}),
        ("y = [i + x for i in k for x in j if x]\nx = 1", {"k", "j"}),
        ("for i in [1]:\n    x = i\n    break\ny = x", set()),
        ("for i in [1, 2]:\n    if k:\n        x = 1\n        continue\n    x = 2\ny = x", {"k"}),
        ("for i in [1]:\n    for j in [1]:\n        break\n    x = i\ny = x", set()),
        ("for i in [1, 2]:\n    x = i\nelse:\n    y = x", set()),
        ("try:\n    x = 1\nfinally:\n    y = x", set()),
        ("try:\n    x = 0\n    x = k\nexcept TypeError:\n    y = x", {"k", "TypeError"}),
        ("try:\n    x = k\nexcept TypeError:\n    y = x", {"k", "TypeError", "x"}),
        ("match k:\n    case x.real:\n        pass\nx = 1", {"k", "x"}),
        ("def f(t=x):\n    return t\nx = 1", {"x"}),
        ("y = (lambda t=x: t)()\nx = 1", {"x"}),
        ("y = (lambda x: x)(k)", {"k"}),
        ("def f(n):\n    return n + t + j\nt = 1\ny = f(k)", {"j", "k"}),
        ("x[0] = 1\nx = []", {"x"}),
    ],
)
def test_a_name_counts_as_unbound_until_every_way_to_the_read_binds_it(code, unbound):
    names = set().union(*unbound_reads(ast.parse(code)).values())
    assert names - {"range"} == unbound - {"range"}


@pytest.mark.unit
def test_a_read_the_block_reaches_only_past_a_certain_one_is_left_out():
    """Unset, ``x`` stops the block at the first of them; inside a ``try`` it does not."""
    for code, reads in (("y = x\nz = x", ["x"]), ("y = x if k else 0\nz = x", ["k", "x", "x"]), ("try:\n    y = x\nexcept:\n    pass\nz = x", ["x", "x"])):
        found = unbound_reads(ast.parse(code))
        assert sorted(name for names in found.values() for name in names) == reads


@pytest.mark.unit
@pytest.mark.parametrize(
    ("code", "bound"),
    [
        ("x = 0\ny: int = 1", {"x", "y"}),
        ("if k:\n    x = 0", set()),
        ("if k:\n    x = 0\nelse:\n    x = 1", {"x"}),
        ("for i in range(3):\n    x = i", {"i", "x"}),
        ("for i in range(k):\n    x = i", set()),
        ("def f(n):\n    t = n", {"f"}),
    ],
)
def test_a_name_is_surely_bound_when_every_run_to_the_end_binds_it(code, bound):
    assert surely_bound(ast.parse(code)) == bound

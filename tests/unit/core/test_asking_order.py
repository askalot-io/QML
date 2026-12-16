"""
The asking order is computed from the questionnaire text alone.

Tests ``askalot_qml.core.asking_order`` (the census, its graph and its order):
- an item reading a variable codeInit sets and a later item sets again waits
  for that later writer, and the D91 block counter keeps file order with its
  accumulator
- a Textarea item's gate orders it after the answer it reads, and a gate
  reading a Textarea answer waits for it
- an assignment under an ``if``, a ``for`` target, a walrus and a statement
  outside the code grammar each make their item a binder; a binding's value
  and the ``if`` tests around it are read through
- a condition reading what its own codeBlock writes has no self edge, and
  codeInit's bindings make no item a dependency
- a block precondition's reads apply to each member, ``iterateOver`` orders a
  Roster's members, and a codeBlock storing into an answer waits for what
  the stored value reads
- two items gated on what the other writes are a cycle, linearized in file order
- a Textarea that reads and writes a counter like its siblings is one of
  its accumulator's participants
- the result is the same for two calls and for items whose keys are written in
  another order
- a read of a ``for`` loop's own target in its body makes no edge, while the
  iterable, the ``else`` clause and a container-cell target (which binds no
  name) keep theirs; an augmented store into an answer inside a loop waits
  for that answer
- a codeBlock's read of an answer or variable asked later is reported with
  the items that supply it (and the conditions that read what it binds from
  it), and the proposed order asks the supplier first; a read that would
  close a cycle is left out of that order but still reported, and of two
  contradicting reads the earlier reader's is kept
- the block counter, a codeBlock reading an accumulator it does not bind, a
  codeBlock reading what it set itself, a running total, a subtotal copied midway from a sum built in code, a
  questionnaire with no code, a name a comprehension, loop or ``lambda``
  binds, an annotation, an item's limit, an answer the block stored itself
  and a container a store writes into yield no late read and no proposed
  order, while a store's index, a comprehension's first iterable and a
  ``lambda`` default are reads; a running sum added to inside a loop is read
  in file order, no other soft edge carries a subtotal past the later
  scorers, and a condition reading a copy of the bound value is named
- a Roster answer read and an answer read before the block's own store into
  it are reads of the item; a loop target spelling an item id, a store at
  ``d[k]`` (which binds no ``k``) and a copy codeInit made are not; a sum
  keeps file order among all its code readers and binders in the proposal

These unit tests load small questionnaires through the real loader and read the
order the module computes, with no solver, so each rule of the text-only order
is pinned by the shape that needs it.
"""

import copy
from pathlib import Path

from askalot_qml.core.asking_order import (
    CODE_INIT,
    LateRead,
    asking_order,
    census,
    proposed_order,
    soft_edges,
)
from askalot_qml.core.qml_loader import QMLLoader
from askalot_qml.models.qml_state import QMLState

_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"


def _state(text: str) -> QMLState:
    return QMLState(QMLLoader().load_from_string(text))


def _item(item_id: str, *, control: str = "Editbox", pre: str = "", code: str = "") -> str:
    """One item of a block, in the loader's YAML."""
    control_spec = "{control: Textarea}" if control == "Textarea" else "{control: Editbox, min: 0, max: 5}"
    text = f"        - id: {item_id}\n          kind: Question\n          title: \"{item_id}?\"\n          input: {control_spec}\n"
    if pre:
        text += f"          precondition:\n            - predicate: \"{pre}\"\n"
    if code:
        text += "          codeBlock: |\n" + "".join(f"            {line}\n" for line in code.splitlines())
    return text


def _doc(*items: str, code_init: str = "", block_pre: str = "") -> str:
    text = 'qmlVersion: "2.0"\nquestionnaire:\n  title: T\n'
    if code_init:
        text += "  codeInit: |\n" + "".join(f"    {line}\n" for line in code_init.splitlines())
    text += "  blocks:\n    - id: b\n      title: B\n"
    if block_pre:
        text += f"      precondition:\n        - predicate: \"{block_pre}\"\n"
    return text + "      items:\n" + "".join(items)


def _order(text: str) -> list[str]:
    return list(asking_order(_state(text)).order)


def test_a_reader_between_two_writers_waits_for_the_later_one():
    computed = asking_order(_state((_FIXTURES / "b390" / "1989-later-writer-asked-first.qml").read_text()))
    # ``q`` stands first and reads ``x``, which codeInit sets and ``t`` sets again.
    assert computed.order == ("t", "q", "r")
    assert computed.dependencies["q"] == {"t"}
    assert computed.dependencies["r"] == {"q", "t"}
    assert not computed.accumulators and not computed.has_cycles


def test_the_block_counter_keeps_file_order_with_its_accumulator():
    computed = asking_order(_state((_FIXTURES / "b390" / "1891-block-counter.qml").read_text()))
    assert computed.accumulators == {"negative_count"}
    assert computed.in_file_order and not computed.has_cycles


def test_a_textarea_gate_waits_for_the_answer_it_reads():
    text = _doc(_item("why", control="Textarea", pre="q_b.outcome == 1"), _item("q_b"))
    assert _order(text) == ["q_b", "why"]


def test_a_gate_reading_a_textarea_answer_waits_for_it():
    text = _doc(_item("later", pre="note.outcome is not None"), _item("note", control="Textarea"))
    assert _order(text) == ["note", "later"]


def test_each_binding_form_makes_its_item_a_binder():
    forms = {
        "if": "if w.outcome > 1:\n    v = 1",
        "for": "for v in range(w.outcome):\n    pass",
        "walrus": "t = (v := w.outcome)",
        "outside the grammar": "try:\n    v = w.outcome\nexcept Exception:\n    pass",
    }
    for form, code in forms.items():
        text = _doc(_item("r", pre="v > 0"), _item("w"), _item("c", code=code))
        found = census(_state(text))
        assert found.item_binders("v") == ["c"], form
        assert _order(text) == ["w", "c", "r"], form


def test_a_condition_on_its_own_codeblocks_write_is_no_self_edge():
    text = _doc(_item("a"), _item("c", pre="n < 3", code="n = c.outcome + a.outcome"), code_init="n = 0")
    computed = asking_order(_state(text))
    assert "c" not in computed.dependencies["c"]
    assert computed.dependencies["c"] == {"a"}


def test_codeinit_bindings_add_no_item():
    text = _doc(_item("g", pre="limit > 1"), _item("q"), code_init="limit = 3")
    computed = asking_order(_state(text))
    assert computed.census.binders["limit"] == (CODE_INIT,)
    assert computed.dependencies["g"] == set() and computed.in_file_order


def test_a_block_precondition_applies_to_each_member():
    text = (
        _doc(_item("m1"), _item("m2"), block_pre="q.outcome == 1")
        + "    - id: b2\n      title: B2\n      items:\n"
        + _item("q")
    )
    computed = asking_order(_state(text))
    assert computed.dependencies["m1"] == {"q"} and computed.dependencies["m2"] == {"q"}
    assert computed.order == ("q", "m1", "m2")


def test_iterate_over_orders_the_roster_members():
    text = (
        'qmlVersion: "2.0"\nquestionnaire:\n  title: T\n  blocks:\n'
        "    - id: r\n      title: R\n      kind: Roster\n      iterateOver: k.outcome\n      labels: {1: A, 2: B}\n"
        "      items:\n" + _item("inner") + "    - id: b\n      title: B\n      items:\n" + _item("k")
    )
    computed = asking_order(_state(text))
    assert computed.dependencies["inner"] == {"k"}
    assert computed.order == ("k", "inner")


def test_a_store_into_an_answer_waits_for_what_it_reads():
    text = _doc(_item("s", code="t.outcome = w.outcome"), _item("t"), _item("w"))
    computed = asking_order(_state(text))
    assert computed.dependencies["s"] == {"w"}
    assert computed.order == ("t", "w", "s")


def test_two_items_gated_on_each_others_writes_are_a_cycle_in_file_order():
    text = _doc(
        _item("pa", pre="vb > 0", code="va = 1"),
        _item("pb", pre="va > 0", code="vb = 1"),
        code_init="va = 0\nvb = 0",
    )
    computed = asking_order(_state(text))
    assert computed.has_cycles and computed.cycles == (("pa", "pb", "pa"),)
    assert not computed.accumulators
    assert computed.order == ("pa", "pb")


def test_the_order_is_the_same_for_two_calls_and_another_key_order():
    text = (_FIXTURES / "b390" / "1989-later-writer-asked-first.qml").read_text()
    first, second = asking_order(_state(text)), asking_order(_state(text))
    assert first == second
    loaded = QMLLoader().load_from_string(text)
    shuffled = copy.deepcopy(loaded)
    shuffled["items"] = [dict(reversed(list(item.items()))) for item in shuffled["items"]]
    assert asking_order(QMLState(shuffled)).dependencies == first.dependencies
    assert asking_order(QMLState(shuffled)).order == first.order


def test_a_textarea_counting_like_the_others_joins_the_accumulator():
    # The builder lowers no Textarea gate, so it sees only ``a`` reading what
    # ``b`` writes and asks ``b`` first. Read from the text, both read and
    # write the counter: the block counter's pattern, kept in file order.
    text = _doc(
        _item("a", pre="x < 3", code="x += 1"),
        _item("b", control="Textarea", pre="x < 3", code="x += 1"),
        code_init="x = 0",
    )
    computed = asking_order(_state(text))
    assert computed.accumulators == {"x"}
    assert computed.order == ("a", "b") and not computed.has_cycles


def _loop_reader(loop: str) -> str:
    """``b`` binds ``x`` in ``loop``, ``r`` reads ``x``, and ``late`` binds
    ``k`` after both: whether ``r`` waits for ``late`` says whether the loop's
    value of ``x`` reads the ``k`` other units bind."""
    return _doc(
        _item("b", code=loop),
        _item("r", pre="x > 0"),
        _item("late", code="k = 1"),
        code_init="k = 0\nd = [0, 0]",
    )


def test_a_read_of_a_loops_own_target_in_its_body_makes_no_edge():
    assert _order(_loop_reader("x = 0\nfor k in range(2):\n    x = x + k")) == ["b", "r", "late"]


def test_a_read_of_the_name_in_the_iterable_or_the_else_clause_keeps_its_edge():
    assert _order(_loop_reader("x = 0\nfor k in range(k):\n    x = 1")) == ["b", "late", "r"]
    assert _order(_loop_reader("x = 0\nfor k in range(2):\n    pass\nelse:\n    x = k")) == ["b", "late", "r"]


def test_a_loop_storing_into_a_container_cell_binds_no_index_name():
    # ``for d[k] in …`` binds neither ``d`` nor ``k``: the body's ``k`` is the
    # one other units bind.
    assert _order(_loop_reader("x = 0\nfor d[k] in [1]:\n    x = k")) == ["b", "late", "r"]


def test_an_augmented_store_into_an_answer_in_a_loop_waits_for_the_answer():
    text = _doc(_item("a", code="for i in [0]:\n    g.outcome += 1"), _item("g"))
    computed = asking_order(_state(text))
    assert computed.dependencies["a"] == {"g"}
    assert computed.order == ("g", "a")


def test_a_codeblock_read_of_a_later_answer_is_reported_and_proposed_first():
    text = _doc(_item("q", code="total = w.outcome + 1"), _item("w"))
    computed = asking_order(_state(text))
    proposal = proposed_order(computed)
    assert computed.order == ("q", "w")
    assert proposal.late_reads == (LateRead(reader="q", name="w", variable=False, suppliers=("w",), conditions=()),)
    assert proposal.order == ("w", "q") and proposal.differs


def test_a_soft_edge_closing_a_cycle_with_a_hard_edge_is_skipped_and_still_reported():
    text = _doc(_item("q", code="total = w.outcome + 1"), _item("w", pre="q.outcome > 0"))
    proposal = proposed_order(asking_order(_state(text)))
    assert proposal.skipped == {("q", "w")}
    assert [(late.reader, late.name) for late in proposal.late_reads] == [("q", "w")]
    assert proposal.order == ("q", "w") and not proposal.differs


def test_of_two_contradicting_soft_edges_the_earlier_readers_is_kept():
    text = _doc(_item("a", code="x = b.outcome"), _item("b", code="y = a.outcome"))
    proposal = proposed_order(asking_order(_state(text)))
    assert proposal.skipped == {("b", "a")}
    assert proposal.order == ("b", "a")
    assert [(late.reader, late.name) for late in proposal.late_reads] == [("a", "b")]


def test_a_variable_read_names_its_later_binders():
    text = _doc(_item("r", code="y = x + 1"), _item("b", code="x = b.outcome"), code_init="x = 0")
    proposal = proposed_order(asking_order(_state(text)))
    assert proposal.late_reads == (LateRead(reader="r", name="x", variable=True, suppliers=("b",), conditions=()),)
    assert proposal.order == ("b", "r")


def test_a_binder_a_condition_reads_names_that_condition():
    text = _doc(
        _item("q", code="total = w.outcome + 1"), _item("w"), _item("r", pre="total > 0"), code_init="total = 0"
    )
    computed = asking_order(_state(text))
    assert computed.order == ("q", "w", "r")
    [late] = proposed_order(computed).late_reads
    assert (late.reader, late.name, late.conditions) == ("q", "w", ("r",))
    conditioned = [(edge.reader, edge.supplier) for edge in soft_edges(computed) if edge.conditions]
    assert conditioned == [("q", "w")]


def test_the_block_counter_yields_no_late_read_and_no_proposed_order():
    computed = asking_order(_state((_FIXTURES / "b390" / "1891-block-counter.qml").read_text()))
    proposal = proposed_order(computed)
    assert proposal.late_reads == () and not proposal.differs


def test_a_codeblock_reading_an_accumulator_it_does_not_bind_yields_nothing():
    # ``snap`` reads the counter between its writers: the counter's
    # participants keep file order on purpose, so the read is no finding.
    text = _doc(
        _item("a", pre="x < 1", code="x = a.outcome"),
        _item("snap", code="seen = x"),
        _item("b", pre="x < 1", code="x = b.outcome"),
        code_init="x = 0",
    )
    computed = asking_order(_state(text))
    assert computed.accumulators == {"x"}
    proposal = proposed_order(computed)
    assert proposal.late_reads == () and not proposal.differs


def test_a_codeblock_reading_what_it_set_itself_reads_no_later_binder():
    # ``r`` reads its own ``y``, not the one ``late`` sets afterwards.
    text = _doc(_item("r", code="y = 1\nz = y + 1"), _item("late", code="y = late.outcome"))
    proposal = proposed_order(asking_order(_state(text)))
    assert proposal.late_reads == () and not proposal.differs


def test_a_running_total_and_a_questionnaire_without_code_yield_nothing():
    total = _doc(
        _item("a", code="total = total + a.outcome"),
        _item("r", pre="total > 2"),
        _item("b", code="total += b.outcome"),
        code_init="total = 0",
    )
    plain = _doc(_item("a"), _item("r", pre="a.outcome > 1"))
    for text in (total, plain):
        proposal = proposed_order(asking_order(_state(text)))
        assert proposal.late_reads == () and not proposal.differs


def test_a_name_a_comprehension_or_a_loop_binds_is_not_a_code_read():
    text = _doc(
        _item("r", code="s = sum(k for k in [1, 2])\nfor j in [1]:\n    s = s + j"),
        _item("late", code="k = late.outcome\nj = 1"),
        code_init="k = 0\nj = 0",
    )
    assert proposed_order(asking_order(_state(text))).late_reads == ()


def test_a_subtotal_of_a_running_sum_built_in_code_reads_only_the_binders_before_it():
    # ``score`` accumulates in codeBlocks only (no condition reads it), and
    # ``half`` copies it midway: the copy is of the sum so far, so asking the
    # later scorers first would change what it holds.
    text = _doc(
        _item("q1", code="score += q1.outcome"),
        _item("q2", code="score += q2.outcome"),
        _item("half", code="subtotal = score"),
        _item("q3", code="score += q3.outcome"),
        code_init="score = 0",
    )
    proposal = proposed_order(asking_order(_state(text)))
    assert proposal.late_reads == () and not proposal.differs


def test_each_name_a_code_unit_binds_or_never_evaluates_is_no_read_and_a_store_index_is_one():
    not_reads = {
        "lambda": "f = lambda w: w",
        "annotation": "x: w = 1",
        "an item's limit": "limit = w.max",
        "an answer the block stored itself": "w.outcome = 1\nx = w.outcome + 1",
    }
    for form, code in not_reads.items():
        text = _doc(_item("r", code=code), _item("w"))
        assert proposed_order(asking_order(_state(text))).late_reads == (), form
    # A container a store writes into is no read of the variable of that name.
    stored_into = _doc(_item("r", code="d[0] = 1"), _item("late", code="d = [late.outcome]"))
    assert proposed_order(asking_order(_state(stored_into))).late_reads == ()
    # A comprehension's first iterable and a lambda's default read the outer name.
    for form, code in {"comprehension": "s = sum(w for w in [w.outcome])", "default": "s = (lambda w=w.outcome: w)()"}.items():
        [late] = proposed_order(asking_order(_state(_doc(_item("r", code=code), _item("w"))))).late_reads
        assert (late.reader, late.name) == ("r", "w"), form
    # An index whose name the target widens to a binding is still read.
    widened = _doc(_item("r", code="d = {}\nd[k] = 1"), _item("late", code="k = late.outcome"), code_init="k = 0")
    [late] = proposed_order(asking_order(_state(widened))).late_reads
    assert (late.reader, late.name, late.suppliers) == ("r", "k", ("late",))
    # A store into a container cell reads its index; one into an answer
    # cell reads it too, and as a store already waits for it.
    late_index = _doc(_item("r", code="d = {}\nd[w.outcome] = 1"), _item("w"))
    [late] = proposed_order(asking_order(_state(late_index))).late_reads
    assert (late.reader, late.name) == ("r", "w")
    answer_index = asking_order(_state(_doc(_item("r", code="m.outcome[w.outcome] = 1"), _item("w"), _item("m"))))
    assert answer_index.census.code_reads["r"] == {"w"} and answer_index.order == ("w", "r", "m")


def test_a_running_sum_added_to_inside_a_loop_is_read_in_file_order_too():
    text = _doc(
        _item("a", code="for i in [1]:\n    score += i"),
        _item("half", code="subtotal = score"),
        _item("b", code="for i in [1]:\n    score += i"),
        code_init="score = 0",
    )
    proposal = proposed_order(asking_order(_state(text)))
    assert proposal.late_reads == () and not proposal.differs


def test_another_soft_edge_never_carries_a_subtotal_past_the_later_scorers():
    text = _doc(
        _item("a", code="score += 1"),
        _item("half", code="subtotal = score\nx = w.outcome"),
        _item("b", code="score += 1"),
        _item("w"),
        code_init="score = 0",
    )
    assert proposed_order(asking_order(_state(text))).order == ("a", "w", "half", "b")


def test_a_condition_reading_a_copy_of_the_bound_value_is_named():
    text = _doc(
        _item("q", code="raw = w.outcome\ntotal = raw"),
        _item("w"),
        _item("r", pre="total > 0"),
        code_init="raw = 0\ntotal = 0",
    )
    [late] = proposed_order(asking_order(_state(text))).late_reads
    assert (late.reader, late.name, late.conditions) == ("q", "w", ("r",))



def test_a_roster_answer_read_is_a_read_of_its_item():
    text = (
        'qmlVersion: "2.0"\nquestionnaire:\n  title: T\n  blocks:\n'
        "    - id: b\n      title: B\n      items:\n" + _item("r", code="x = w.outcomes.get(1)") + _item("k")
        + "    - id: ro\n      title: R\n      kind: Roster\n      iterateOver: k.outcome\n      labels: {1: A, 2: B}\n"
        "      items:\n" + _item("w")
    )
    [late] = proposed_order(asking_order(_state(text))).late_reads
    assert (late.reader, late.name) == ("r", "w")


def test_an_answer_read_before_the_block_stores_into_it_is_a_read_of_the_item():
    text = _doc(_item("r", code="x = w.outcome + 1\nw.outcome = 1"), _item("w"))
    [late] = proposed_order(asking_order(_state(text))).late_reads
    assert (late.reader, late.name) == ("r", "w")


def test_a_loop_target_spelling_an_item_id_is_no_read_of_the_item():
    text = _doc(_item("r", code="for w in [r]:\n    x = w.outcome"), _item("w"))
    assert proposed_order(asking_order(_state(text))).late_reads == ()


def test_a_store_at_an_index_binds_no_index_for_the_soft_edges():
    # Two stores at ``d[k]`` read ``k``; neither supplies it.
    two_stores = _doc(_item("a", code="d[k] = 1"), _item("b", code="d[k] = 2"), code_init="k = 0\nd = {}")
    proposal = proposed_order(asking_order(_state(two_stores)))
    assert proposal.late_reads == () and not proposal.differs
    # ``d[k] += 1`` adds to a cell, not to ``k``: a later ``k`` is a supplier.
    cell = _doc(
        _item("r", code="d[k] += 1"), _item("late", code="k = 1"), code_init="k = 0\nd = [0, 0]"
    )
    [late] = proposed_order(asking_order(_state(cell))).late_reads
    assert (late.reader, late.name, late.suppliers) == ("r", "k", ("late",))


def test_a_copy_codeinit_made_names_no_condition():
    text = _doc(
        _item("q", code="raw = w.outcome"),
        _item("w"),
        _item("r", pre="total > 0"),
        code_init="raw = 0\ntotal = raw",
    )
    [late] = proposed_order(asking_order(_state(text))).late_reads
    assert (late.reader, late.name, late.conditions) == ("q", "w", ())


def test_a_sum_keeps_file_order_among_all_its_readers_and_binders_in_the_proposal():
    counter = _doc(
        _item("a", pre="x < 3", code="x += 1\nv = w.outcome"),
        _item("snap", code="seen = x"),
        _item("b", pre="x < 3", code="x += 1"),
        _item("w"),
        code_init="x = 0",
    )
    assert proposed_order(asking_order(_state(counter))).order == ("w", "a", "snap", "b")
    running = _doc(
        _item("s", code="seen = y\nv = w.outcome"),
        _item("a", code="x = 0\ny += 1"),
        _item("b", code="x += 1"),
        _item("w"),
        code_init="y = 0",
    )
    order = proposed_order(asking_order(_state(running))).order
    assert order.index("a") < order.index("b") and order.index("s") < order.index("a")

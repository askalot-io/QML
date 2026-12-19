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
- two items gated on what the other writes are a cycle with no dependency
  order; the Kahn order of a cyclic graph is none, and two blocks that wait
  for each other through an acyclic item graph get no whole-block order and
  no proposed order
- a Textarea that reads and writes a counter like its siblings is one of
  its accumulator's participants
- the result is the same for two calls and for items whose keys are written in
  another order
- a read of a ``for`` loop's own target in its body makes no edge, while the
  iterable, the ``else`` clause and a container-cell target (which binds no
  name) keep theirs; an augmented store into an answer inside a loop waits
  for that answer
- no codeBlock read moves an item (warnings only): a conditioned binder (a
  codeBlock binding what another item's condition reads, a copy included)
  stays in file order and is a late read naming the condition; the proposed
  order asks its source first only when both blocks are simple (plain
  assignments of answers, constants and the block's own earlier names), it
  closes no cycle and swaps no code sharing a variable or an answer, a
  reader's edges all or none, and otherwise names why; each shape the third
  and fourth cross-model reviews found keeps file order with the right
  reason; a proposal is checked by rewriting the file in it and withdrawn
  with a reason when no rewrite reproduces it
- a store at an index of a later answer stays a reported late read, and a
  read after a store that may not run (one ``if`` branch, a bare annotation)
  reads the answer, while one after a store on both branches does not
- a codeBlock's read of an answer or variable asked later is reported with
  the items that supply it, and the proposed order asks the supplier first; a read that would
  close a cycle, or move a block that is not simple, is left out of that
  order but still reported, and of two contradicting reads the one keeping
  file order is kept, so a file rewritten in the proposed order is asked in
  it and proposes it again
- a condition reading a later answer, or a variable a later item may set
  again (#1989), is one file-order conflict per reading item, naming the
  reads that reach a later supplier and the suppliers in file order; the
  block counter, a cycle and a codeBlock's read are none; a cyclic
  questionnaire gets no proposed order, a late codeBlock read is measured
  against file order, and an acyclic one's proposal,
  compared with file order, clears every conflict once the file is
  rewritten in it; a condition never waits for its own codeBlock's reads,
  an item's fixed limit is no answer read, a read ahead into another
  block is fixed by moving that block whole, and a proposal that splits a
  block or drops a duplicated item is withheld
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
- an expression in displayed text waits like a condition: a title or a
  block postcondition hint reading a later answer is a file-order conflict
  (the hint's reads apply to each member), one reading a variable waits for
  its binders, a refusal message reading its own item's answer and a fixed
  attribute (``q.max``) make no edge

These unit tests load small questionnaires through the real loader and read the
order the module computes, with no solver, so each rule of the text-only order
is pinned by the shape that needs it.
"""

import copy
import json
from pathlib import Path

from askalot_qml.core.asking_order import (
    CODE_INIT,
    GIVE_WAY_BLOCK,
    GIVE_WAY_CODE,
    GIVE_WAY_CYCLE,
    GIVE_WAY_INIT,
    GIVE_WAY_ON_CYCLE,
    GIVE_WAY_SHARED,
    GIVE_WAY_WITH,
    LateRead,
    OrderConflict,
    _block_order,
    _ordered,
    _rewritten,
    asking_order,
    census,
    file_order_conflicts,
    proposed_order,
    soft_edges,
    stable_order,
)
from askalot_qml.core.qml_loader import QMLLoader
from askalot_qml.models.qml_state import QMLState

_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"


def _state(text: str) -> QMLState:
    return QMLState(QMLLoader().load_from_string(text))


def _item(item_id: str, *, control: str = "Editbox", pre: str = "", code: str = "", title: str = "", post: str = "", hint: str = "") -> str:
    """One item of a block, in the loader's YAML; ``title`` replaces the
    default ``"<id>?"``, and ``post`` with its ``hint`` adds a postcondition."""
    control_spec = "{control: Textarea}" if control == "Textarea" else "{control: Editbox, min: 0, max: 5}"
    text = f"        - id: {item_id}\n          kind: Question\n          title: {json.dumps(title or f'{item_id}?')}\n          input: {control_spec}\n"
    if post:
        text += f"          postcondition:\n            - predicate: {json.dumps(post)}\n              hint: {json.dumps(hint)}\n"
    if pre:
        text += f"          precondition:\n            - predicate: \"{pre}\"\n"
    if code:
        text += "          codeBlock: |\n" + "".join(f"            {line}\n" for line in code.splitlines())
    return text


def _doc(*items: str, code_init: str = "", block_pre: str = "", block_post: str = "", block_hint: str = "") -> str:
    text = 'qmlVersion: "2.0"\nquestionnaire:\n  title: T\n'
    if code_init:
        text += "  codeInit: |\n" + "".join(f"    {line}\n" for line in code_init.splitlines())
    text += "  blocks:\n    - id: b\n      title: B\n"
    if block_pre:
        text += f"      precondition:\n        - predicate: \"{block_pre}\"\n"
    if block_post:
        text += f"      postcondition:\n        - predicate: {json.dumps(block_post)}\n          hint: {json.dumps(block_hint)}\n"
    return text + "      items:\n" + "".join(items)


def _order(text: str) -> list[str]:
    return list(asking_order(_state(text)).dependency_order)


def test_a_reader_between_two_writers_waits_for_the_later_one():
    computed = asking_order(_state((_FIXTURES / "b390" / "1989-later-writer-asked-first.qml").read_text()))
    # ``q`` stands first and reads ``x``, which codeInit sets and ``t`` sets again.
    assert computed.dependency_order == ("t", "q", "r")
    assert computed.dependencies["q"] == {"t"}
    assert computed.dependencies["r"] == {"q", "t"}
    assert not computed.accumulators and not computed.has_cycles


def test_the_block_counter_keeps_file_order_with_its_accumulator():
    computed = asking_order(_state((_FIXTURES / "b390" / "1891-block-counter.qml").read_text()))
    assert computed.accumulators == {"negative_count"}
    assert (computed.dependency_order == computed.census.items) and not computed.has_cycles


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
    assert computed.dependencies["g"] == set() and (computed.dependency_order == computed.census.items)


def test_a_block_precondition_applies_to_each_member():
    text = (
        _doc(_item("m1"), _item("m2"), block_pre="q.outcome == 1")
        + "    - id: b2\n      title: B2\n      items:\n"
        + _item("q")
    )
    computed = asking_order(_state(text))
    assert computed.dependencies["m1"] == {"q"} and computed.dependencies["m2"] == {"q"}
    assert computed.dependency_order == ("q", "m1", "m2")


def test_iterate_over_orders_the_roster_members():
    text = (
        'qmlVersion: "2.0"\nquestionnaire:\n  title: T\n  blocks:\n'
        "    - id: r\n      title: R\n      kind: Roster\n      iterateOver: k.outcome\n      labels: {1: A, 2: B}\n"
        "      items:\n" + _item("inner") + "    - id: b\n      title: B\n      items:\n" + _item("k")
    )
    computed = asking_order(_state(text))
    assert computed.dependencies["inner"] == {"k"}
    assert computed.dependency_order == ("k", "inner")


def test_a_store_into_an_answer_waits_for_what_it_reads():
    text = _doc(_item("s", code="t.outcome = w.outcome"), _item("t"), _item("w"))
    computed = asking_order(_state(text))
    assert computed.dependencies["s"] == {"w"}
    assert computed.dependency_order == ("t", "w", "s")


def test_two_items_gated_on_each_others_writes_are_a_cycle_with_no_dependency_order():
    text = _doc(
        _item("pa", pre="vb > 0", code="va = 1"),
        _item("pb", pre="va > 0", code="vb = 1"),
        code_init="va = 0\nvb = 0",
    )
    computed = asking_order(_state(text))
    assert computed.has_cycles and computed.cycles == (("pa", "pb", "pa"),)
    assert not computed.accumulators
    assert computed.dependency_order is None


def test_the_order_is_the_same_for_two_calls_and_another_key_order():
    text = (_FIXTURES / "b390" / "1989-later-writer-asked-first.qml").read_text()
    first, second = asking_order(_state(text)), asking_order(_state(text))
    assert first == second
    loaded = QMLLoader().load_from_string(text)
    shuffled = copy.deepcopy(loaded)
    shuffled["items"] = [dict(reversed(list(item.items()))) for item in shuffled["items"]]
    assert asking_order(QMLState(shuffled)).dependencies == first.dependencies
    assert asking_order(QMLState(shuffled)).dependency_order == first.dependency_order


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
    assert computed.dependency_order == ("a", "b") and not computed.has_cycles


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
    # one other units bind, so ``x`` reads it. ``b``'s loop is no simple
    # block, so its read of ``late``'s ``k`` stays early.
    text = _loop_reader("x = 0\nfor d[k] in [1]:\n    x = k")
    assert "var:k" in census(_state(text)).graph["var:x"]
    assert _order(text) == ["b", "late", "r"]


def test_an_augmented_store_into_an_answer_in_a_loop_waits_for_the_answer():
    text = _doc(_item("a", code="for i in [0]:\n    g.outcome += 1"), _item("g"))
    computed = asking_order(_state(text))
    assert computed.dependencies["a"] == {"g"}
    assert computed.dependency_order == ("g", "a")


def test_a_codeblock_read_of_a_later_answer_is_reported_and_proposed_first():
    text = _doc(_item("q", code="total = w.outcome + 1"), _item("w"))
    computed = asking_order(_state(text))
    proposal = proposed_order(computed)
    assert computed.dependency_order == ("q", "w")
    assert proposal.late_reads == (LateRead(reader="q", name="w", variable=False, suppliers=("w",), conditions=()),)
    assert proposal.order == ("w", "q") and proposal.differs


def test_a_soft_edge_closing_a_cycle_with_a_hard_edge_is_skipped_and_still_reported():
    text = _doc(_item("q", code="total = w.outcome + 1"), _item("w", pre="q.outcome > 0"))
    proposal = proposed_order(asking_order(_state(text)))
    assert proposal.skipped == {("q", "w")}
    assert [(late.reader, late.name) for late in proposal.late_reads] == [("q", "w")]
    assert proposal.order == ("q", "w") and not proposal.differs


def test_of_two_contradicting_soft_edges_the_one_keeping_file_order_is_kept():
    text = _doc(_item("a", code="x = b.outcome"), _item("b", code="y = a.outcome"))
    proposal = proposed_order(asking_order(_state(text)))
    assert proposal.skipped == {("a", "b")}
    assert proposal.order == ("a", "b") and not proposal.differs
    assert [(late.reader, late.name) for late in proposal.late_reads] == [("a", "b")]


def test_a_variable_read_names_its_later_binders():
    text = _doc(_item("r", code="y = x + 1"), _item("b", code="x = b.outcome"), code_init="x = 0")
    proposal = proposed_order(asking_order(_state(text)))
    assert proposal.late_reads == (LateRead(reader="r", name="x", variable=True, suppliers=("b",), conditions=()),)
    # ``r`` reads a variable another block sets: not a simple block, so the
    # proposal does not move it either.
    assert proposal.order == ("r", "b") and proposal.give_way == {("r", "b"): GIVE_WAY_CODE}


def test_a_binder_a_condition_reads_stays_in_file_order_and_is_reported():
    # AE6 with ``r`` gated on ``total``: warnings only (owner, 2026-12-17),
    # so ``q`` keeps its place; the read is late, names ``r``, and the
    # proposed order asks ``w`` first.
    text = _doc(
        _item("q", code="total = w.outcome + 1"), _item("w"), _item("r", pre="total > 0"), code_init="total = 0"
    )
    computed = asking_order(_state(text))
    conditioned = [(edge.reader, edge.supplier) for edge in soft_edges(computed.census, computed.accumulators) if edge.conditions]
    assert conditioned == [("q", "w")]
    assert computed.dependencies["q"] == set()
    assert computed.dependency_order == ("q", "w", "r") and not computed.has_cycles
    proposal = proposed_order(computed)
    [late] = proposal.late_reads
    assert (late.reader, late.name, late.conditions) == ("q", "w", ("r",))
    assert proposal.order == ("w", "q", "r") and proposal.give_way == {}

def test_a_binder_reading_a_variable_another_block_sets_gives_way():
    # Only a block of answers and constants is moved: one reading a variable
    # another block sets could read it unset or stale once moved.
    text = _doc(
        _item("q", code="total = x + 1"),
        _item("p", code="x = p.outcome"),
        _item("r", pre="total > 0"),
        code_init="x = 0\ntotal = 0",
    )
    computed = asking_order(_state(text))
    assert proposed_order(computed).give_way == {("q", "p"): GIVE_WAY_CODE}
    assert computed.dependency_order == ("q", "p", "r")


def test_a_read_closing_a_cycle_stays_a_late_read_and_names_the_cycle():
    # ``w``'s gate reads ``total``, which ``q`` computes from ``w``'s answer:
    # no order honours both, and no dependency cycle is claimed.
    text = _doc(_item("q", code="total = w.outcome + 1"), _item("w", pre="total > 0"), code_init="total = 0")
    computed = asking_order(_state(text))
    assert computed.dependency_order == ("q", "w") and not computed.has_cycles
    proposal = proposed_order(computed)
    [late] = proposal.late_reads
    assert (late.reader, late.name, late.suppliers, late.conditions) == ("q", "w", ("w",), ("w",))
    assert proposal.give_way == {("q", "w"): GIVE_WAY_CYCLE}

def test_of_two_contradicting_conditioned_reads_the_one_keeping_file_order_is_proposed():
    text = _doc(
        _item("a", code="x = b.outcome"),
        _item("b", code="y = a.outcome"),
        _item("r1", pre="x > 0"),
        _item("r2", pre="y > 0"),
        code_init="x = 0\ny = 0",
    )
    computed = asking_order(_state(text))
    proposal = proposed_order(computed)
    assert computed.dependency_order == proposal.order == ("a", "b", "r1", "r2") and not computed.has_cycles
    assert [(late.reader, late.name) for late in proposal.late_reads] == [("a", "b")]
    assert proposal.give_way == {("a", "b"): GIVE_WAY_CYCLE}

def _adopted(items: dict[str, str], init: str) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """``(proposal, the order of the file rewritten in it, that file's proposal)``."""
    proposal = proposed_order(asking_order(_state(_doc(*items.values(), code_init=init)))).order
    adopted = asking_order(_state(_doc(*(items[item] for item in proposal), code_init=init)))
    return proposal, adopted.dependency_order, proposed_order(adopted).order


def test_a_proposed_order_is_asked_and_proposed_again_once_adopted():
    # Contradicting binders (the asking order settles them), contradicting
    # unconditioned reads (only the proposal settles them: keeping the earlier
    # reader's would flip once adopted), an independent late read, and the
    # round-3 shape whose rejected edge once moved on adoption.
    shapes = {
        "binders": (
            {
                "a": _item("a", code="x = b.outcome"),
                "b": _item("b", code="y = a.outcome"),
                "r": _item("r", pre="x > 0 and y > 0"),
                "c": _item("c", code="z = d.outcome"),
                "d": _item("d"),
            },
            "x = 0\ny = 0\nz = 0",
            ("a", "b", "r", "d", "c"),
        ),
        "soft reads": (
            {
                "a": _item("a", code="x = b.outcome"),
                "b": _item("b", code="y = a.outcome"),
                "c": _item("c", code="z = d.outcome"),
                "d": _item("d"),
            },
            "",
            ("a", "b", "d", "c"),
        ),
        "a rejected edge": (
            {
                "b": _item("b", pre="d.outcome == 1"),
                "a": _item("a", code="z = 1\nflag = b.outcome"),
                "y": _item("y", code="v = z\nt = d.outcome"),
                "d": _item("d"),
                "r": _item("r", pre="flag == 1"),
            },
            "flag = 0",
            ("a", "y", "d", "b", "r"),
        ),
    }
    for name, (items, init, expected) in shapes.items():
        proposal, adopted, again = _adopted(items, init)
        assert proposal == expected, name
        assert adopted == proposal and again == proposal, name


def test_a_proposed_edge_that_gave_way_is_honoured_once_a_later_one_moves_the_pair():
    # ``r`` and ``b`` both set ``t``. ``r`` -> ``q`` alone would carry ``r``
    # past ``b``; once ``b`` -> ``q`` is in, ``q`` stands before both and
    # ``r`` -> ``q`` swaps nothing. The asking order keeps file order.
    text = _doc(
        _item("a"),
        _item("r", code="sub = q.outcome\nt = 1"),
        _item("b", code="other = q.outcome\nt = 2"),
        _item("q"),
        _item("c", pre="sub > 0 and other > 0 and t > 0"),
        code_init="t = 0\nsub = 0\nother = 0",
    )
    computed = asking_order(_state(text))
    assert computed.dependency_order == ("a", "r", "b", "q", "c")
    proposal = proposed_order(computed)
    assert proposal.order == ("a", "q", "r", "b", "c") and proposal.give_way == {}

def test_the_proposal_leaves_a_sum_pair_the_conditions_swapped_and_is_stable():
    # ``a`` waits for ``w`` by its gate, so the order asks ``b`` before it;
    # forcing the sum back to file order would put ``b`` (which sets ``z``)
    # behind ``r`` and ``s``, which read ``z``.
    items = {
        "a": _item("a", pre="w.outcome > 0", code="total += 1"),
        "b": _item("b", code="total += 1\nz = 1"),
        "r": _item("r", code="v = z"),
        "s": _item("s", code="u = z"),
        "w": _item("w"),
    }
    computed = asking_order(_state(_doc(*items.values(), code_init="total = 0")))
    proposal = proposed_order(computed)
    assert computed.dependency_order == ("b", "r", "s", "w", "a") and proposal.order == computed.dependency_order
    adopted = asking_order(_state(_doc(*(items[i] for i in proposal.order), code_init="total = 0")))
    assert proposed_order(adopted).order == proposal.order


def test_a_read_of_an_unset_variable_is_not_proposed_away_from_its_binder():
    # ``w`` reads the ``z`` only ``b`` sets, and ``b`` binds ``z`` (``r``
    # checks it) from the ``x`` that ``w`` sets: neither block is simple, so
    # the proposal does not move them and says why.
    text = _doc(
        _item("b", code="z = x"),
        _item("w", code="x = w.outcome\ny = z"),
        _item("r", pre="z > 0"),
        code_init="x = 0",
    )
    for source in (text, text.replace("x = 0", "x = 0\n    z = 0")):
        computed = asking_order(_state(source))
        proposal = proposed_order(computed)
        assert computed.dependency_order == proposal.order == ("b", "w", "r")
        assert proposal.give_way[("b", "w")] == GIVE_WAY_CODE

def test_a_store_at_an_index_read_of_a_later_answer_stays_a_visible_late_read():
    # The container is not bound from its index (the build lowers no such
    # store, and binding it so would turn the index into a running sum or
    # a guard the binders miss), so the order does not move; the read is
    # reported instead of left silent.
    text = _doc(
        _item("q", code="values = [0, 0]\nvalues[w.outcome] = 1"),
        _item("w"),
        _item("r", pre="values[1] == 1"),
        code_init="values = [0, 0]",
    )
    computed = asking_order(_state(text))
    assert "w" not in computed.census.graph["var:values"]
    assert computed.dependency_order == ("q", "w", "r")
    assert [(late.reader, late.name) for late in proposed_order(computed).late_reads] == [("q", "w")]


def test_a_read_after_a_store_that_may_not_run_is_a_read_of_the_answer():
    conditional = _doc(
        _item("q", code="if q.outcome == 1:\n    w.outcome = 1\ntotal = w.outcome + 1"),
        _item("w"),
        _item("r", pre="total > 0"),
        code_init="total = 0",
    )
    computed = asking_order(_state(conditional))
    assert computed.census.code_reads["q"] == {"w"}
    # The read is ``w``'s answer, but ``q`` stores into it: no simple block,
    # so it is reported, not moved (moving it would overwrite the answer).
    assert proposed_order(computed).give_way == {("q", "w"): GIVE_WAY_CODE} and computed.dependency_order == ("q", "w", "r")
    # A store every run makes still answers the read that follows it, and a
    # read in the storing statement's own value is before the store.
    plain = asking_order(_state(_doc(_item("q", code="w.outcome = 1\ntotal = w.outcome"), _item("w"))))
    assert plain.census.code_reads["q"] == set()
    own = asking_order(_state(_doc(_item("q", code="w.outcome = w.outcome + 1"), _item("w"))))
    assert own.census.code_reads["q"] == {"w"}
    # A store on both branches of an ``if`` runs every time; a bare
    # annotation stores nothing.
    both = _doc(_item("q", code="if q.outcome == 1:\n    w.outcome = 1\nelse:\n    w.outcome = 2\ntotal = w.outcome"), _item("w"))
    assert asking_order(_state(both)).census.code_reads["q"] == set()
    one = _doc(_item("q", code="if q.outcome == 1:\n    w.outcome = 1\nelse:\n    pass\ntotal = w.outcome"), _item("w"))
    assert asking_order(_state(one)).census.code_reads["q"] == {"w"}
    bare = _doc(_item("q", code="w.outcome: int\ntotal = w.outcome + 1"), _item("w"))
    assert asking_order(_state(bare)).census.code_reads["q"] == {"w"}


def test_a_cycle_of_conditions_is_still_recorded_beside_a_late_read():
    text = _doc(
        _item("pa", pre="vb > 0", code="va = 1"),
        _item("pb", pre="va > 0", code="vb = 1"),
        _item("q", code="total = w.outcome"),
        _item("w"),
        _item("r", pre="total > 0"),
        code_init="va = 0\nvb = 0\ntotal = 0",
    )
    computed = asking_order(_state(text))
    assert computed.cycles == (("pa", "pb", "pa"),)
    assert computed.dependency_order is None
    assert [(late.reader, late.name) for late in proposed_order(computed).late_reads] == [("q", "w")]

def test_a_binder_edge_carrying_a_subtotal_past_a_later_binder_gives_way():
    # ``r`` copies the running sum after ``a`` and reads ``q``'s answer into
    # the ``sub`` that ``c``'s gate reads: asking ``q`` first would carry
    # ``r`` past ``b``, so ``sub`` would hold ``b``'s share too.
    text = _doc(
        _item("a", code="total += a.outcome"),
        _item("r", code="sub = total + q.outcome"),
        _item("b", code="total += b.outcome"),
        _item("q"),
        _item("c", pre="sub > 5"),
        code_init="total = 0\nsub = 0",
    )
    computed = asking_order(_state(text))
    assert proposed_order(computed).give_way == {("r", "q"): GIVE_WAY_CODE}
    assert computed.dependency_order == ("a", "r", "b", "q", "c") and not computed.has_cycles
    assert [(late.reader, late.name) for late in proposed_order(computed).late_reads] == [("r", "q")]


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
        computed = asking_order(_state(text))
        proposal = proposed_order(computed)
        # ``r``'s gate reads ``total``, which ``b`` sets again after it: a
        # file-order conflict, so the proposal is the order that asks ``b``
        # first, and no codeBlock read adds to it.
        assert proposal.late_reads == () and proposal.order == computed.dependency_order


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
    assert answer_index.census.code_reads["r"] == {"w"} and answer_index.dependency_order == ("w", "r", "m")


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
    # ``half`` reads the running sum: no simple block, so nothing moves it.
    assert proposed_order(asking_order(_state(text))).order == ("a", "half", "b", "w")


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
    assert proposed_order(asking_order(_state(counter))).order == ("a", "snap", "b", "w")
    running = _doc(
        _item("s", code="seen = y\nv = w.outcome"),
        _item("a", code="x = 0\ny += 1"),
        _item("b", code="x += 1"),
        _item("w"),
        code_init="y = 0",
    )
    order = proposed_order(asking_order(_state(running))).order
    assert order.index("a") < order.index("b") and order.index("s") < order.index("a")


def _give_way_of(items: list[str], init: str) -> tuple[tuple[str, ...], tuple[str, ...], dict]:
    """``(dependency order, proposed order, why each proposed edge gave
    way)``; a cyclic questionnaire has no dependency order, and its file
    order stands in, which is what it proposes."""
    computed = asking_order(_state(_doc(*items, code_init=init)))
    proposal = proposed_order(computed)
    return computed.dependency_order or computed.census.items, proposal.order, dict(proposal.give_way)

def test_the_third_review_shapes_keep_file_order_with_the_reason():
    """Each shape the third cross-model review found crashing or overwriting
    an answer once a binder edge moved a block: the whitelist now leaves the
    file order (the read stays a ``code_reads_later`` warning) and names why."""
    shapes = {
        # ``w`` reads the ``z`` it sets afterwards: moved first, it raises.
        "a moved block reads what it binds later": (
            [_item("b", code="z = 1\nflag = w.outcome"), _item("w", code="copy = z\nz = 2"), _item("r", pre="flag == 1")],
            "flag = 0", ("b", "w", "r"), {("b", "w"): GIVE_WAY_CODE},
        ),
        # codeInit may leave ``z`` unset.
        "a conditional codeInit, read": (
            [_item("b", code="z = x"), _item("w", code="x = w.outcome\ny = z"), _item("r", pre="z > 0")],
            "x = 0\nif False:\n    z = 0", ("b", "w", "r"), {("b", "w"): GIVE_WAY_CODE},
        ),
        "a conditional codeInit, bound": (
            [_item("b", code="z = w.outcome"), _item("w"), _item("r", pre="z > 0")],
            "if False:\n    z = 0", ("b", "w", "r"), {("b", "w"): GIVE_WAY_INIT},
        ),
        # ``w`` stores into ``m``'s answer before it is given.
        "a store into an answer not given yet": (
            [_item("m", code="flag = w.outcome"), _item("w", code="m.outcome = 1\nother = m.outcome"),
             _item("r", pre="flag == 1 and other == 1")],
            "flag = 0\nother = 0", ("m", "w", "r"), {("m", "w"): GIVE_WAY_CODE},
        ),
        # Asked after ``w``, ``q``'s store would overwrite the respondent's answer.
        "a store under an if before the read": (
            [_item("q", code="if q.outcome == 1:\n    w.outcome = 1\nflag = w.outcome"), _item("w"), _item("r", pre="flag == 1")],
            "flag = 0", ("q", "w", "r"), {("q", "w"): GIVE_WAY_CODE},
        ),
        # ``a`` sets the ``z`` ``y`` reads: carrying ``a`` past ``y`` would raise.
        "a moved block sets what another reads": (
            [_item("b", pre="d.outcome == 1"), _item("a", code="z = 1\nflag = b.outcome"),
             _item("y", code="v = z\nt = d.outcome"), _item("d"), _item("r", pre="flag == 1")],
            "flag = 0", ("a", "y", "d", "b", "r"), {("a", "b"): GIVE_WAY_SHARED},
        ),
    }
    for name, (items, init, order, give_way) in shapes.items():
        asked, proposed, why = _give_way_of(items, init)
        assert asked == proposed == order, name
        assert {edge: why.get(edge) for edge in give_way} == give_way, name


def test_a_simple_block_is_proposed_first_and_a_cycle_is_named_as_one():
    order, proposal, give_way = _give_way_of(
        [_item("q", code="raw = w.outcome\ntotal = raw + 1"), _item("w"), _item("r", pre="total > 0")], "total = 0"
    )
    assert (order, proposal, give_way) == (("q", "w", "r"), ("w", "q", "r"), {})
    order, proposal, give_way = _give_way_of(
        [_item("q", code="total = w.outcome + 1"), _item("w", pre="total > 0")], "total = 0"
    )
    assert (order, proposal, give_way) == (("q", "w"), ("q", "w"), {("q", "w"): GIVE_WAY_CYCLE})
    # ``s`` stores into ``w``'s answer between them: proposing ``q`` past
    # ``s`` would change what it reads.
    order, proposal, give_way = _give_way_of(
        [_item("q", code="total = w.outcome"), _item("s", code="w.outcome = 1"), _item("w"), _item("r", pre="total > 0")],
        "total = 0",
    )
    assert order == proposal == ("q", "s", "w", "r") and give_way[("q", "w")] == GIVE_WAY_SHARED

def test_the_fourth_review_shapes_keep_a_safe_and_stable_order():
    """The fourth cross-model review's shapes: a coupled pair the conditions
    already reversed is held as they ask it, an answer read in code is
    coupled to the item that answers it, a reader is moved after all it
    reads or not at all, and a proposed order is reproduced once the file is
    rewritten in it."""
    shapes = {
        # ``y`` reads the ``z`` ``a`` sets; the conditions ask ``a`` first.
        "a pair the conditions reversed": (
            {"y": _item("y", pre="d.outcome == 1", code="v = z"), "a": _item("a", code="z = 1\nflag = w.outcome"),
             "d": _item("d"), "w": _item("w"), "r": _item("r", pre="flag == 1")},
            "flag = 0", ("a", "d", "y", "w", "r"), {("a", "w"): GIVE_WAY_SHARED},
        ),
        # ``s`` reads ``a``'s answer: moving ``a`` past ``s`` changes what it reads.
        "an answer read in code and its item": (
            {"m": _item("m"), "a": _item("a", code="flag = w.outcome"),
             "s": _item("s", code="seen = a.outcome\nif seen is None:\n    m.outcome = 1"), "w": _item("w"),
             "r": _item("r", pre="flag == 1 and seen == 1")},
            "flag = 0\nseen = 0", ("m", "a", "s", "w", "r"), {("a", "w"): GIVE_WAY_SHARED},
        ),
        # Asked after ``w`` but before ``p``, ``q`` would add a given answer to None.
        "a reader moved after part of what it reads": (
            {"q": _item("q", code="total = w.outcome + p.outcome if w.outcome is not None else 0"), "w": _item("w"),
             "p": _item("p", code="if p.outcome == 1:\n    x = 1"), "r": _item("r", pre="total > 0")},
            "total = 0", ("q", "w", "p", "r"), {("q", "w"): GIVE_WAY_WITH, ("q", "p"): GIVE_WAY_CODE},
        ),
        "a proposal a rewrite would move": (
            {"p": _item("p", pre="a.outcome == 1", code="t = 1\njunk = w.outcome"),
             "q": _item("q", pre="w.outcome == 1", code="t = 2"), "a": _item("a", code="flag = w.outcome"),
             "w": _item("w"), "r": _item("r", pre="flag == 1")},
            "flag = 0", ("a", "p", "w", "q", "r"), {("a", "w"): None},
        ),
    }
    for name, (items, init, order, give_way) in shapes.items():
        asked, _, why = _give_way_of(list(items.values()), init)
        assert asked == order, name
        assert {edge: why.get(edge) for edge in give_way} == give_way, name
        proposal, adopted, again = _adopted(items, init)
        assert adopted == proposal and again == proposal, name


def test_a_read_of_a_variable_set_only_later_stays_a_reported_late_read():
    # The order the conditions give runs ``q`` before ``p`` binds ``x``, as
    # before conditioned binders were enforced; the read is reported.
    computed = asking_order(_state(_doc(
        _item("q", code="total = x + 1"), _item("p", code="x = p.outcome"), _item("r", pre="total > 0"),
        code_init="total = 0",
    )))
    assert computed.dependency_order == ("q", "p", "r") and proposed_order(computed).give_way == {("q", "p"): GIVE_WAY_CODE}
    assert [(late.reader, late.name) for late in proposed_order(computed).late_reads] == [("q", "x")]


def test_a_proposal_no_rewrite_reproduces_is_withdrawn(monkeypatch):
    # Force every rewrite to come back in the other order: no proposal holds,
    # so there is none, and the read says why.
    import askalot_qml.core.asking_order as module

    real = module._rewritten
    monkeypatch.setattr(module, "_rewritten", lambda found, order: real(found, tuple(reversed(tuple(order)))))
    computed = asking_order(_state(_doc(_item("q", code="total = w.outcome + 1"), _item("w"))))
    proposal = proposed_order(computed)
    assert proposal.order == computed.dependency_order == ("q", "w") and proposal.advice is None
    assert proposal.give_way == {("q", "w"): module.GIVE_WAY_UNSTABLE}


def test_the_fifth_review_shapes_name_the_right_reason():
    """The fifth cross-model review's shapes: each read keeps file order and
    its warning names the reason that applies to it, not one borrowed from
    another read or another rule."""
    shapes = {
        # ``p``'s gate reads ``q``: only the read of ``p`` would close a cycle.
        "two reads, one on a cycle": (
            [_item("q", code="x = w.outcome\ny = p.outcome"), _item("w"), _item("p", pre="q.outcome == 1"),
             _item("r", pre="x > 0 and y > 0")],
            "x = 0\ny = 0", {("q", "w"): GIVE_WAY_WITH, ("q", "p"): GIVE_WAY_CYCLE},
        ),
        # ``q`` and ``w`` both set ``t``, which ``s`` divides by.
        "a shared variable beside the read": (
            [_item("q", code="x = w.outcome\nt = 0"), _item("w", code="t = 1"), _item("s", code="result = 1 // t"),
             _item("r", pre="x > 0")],
            "x = 0\nt = 1", {("q", "w"): GIVE_WAY_SHARED},
        ),
        # ``q`` and ``w`` gate on each other: the cycle decides their order.
        "a read on a dependency cycle": (
            [_item("q", pre="w.outcome is None", code="x = w.outcome"), _item("w", pre="q.outcome is not None"),
             _item("r", pre="x > 0")],
            "x = 0", {("q", "w"): GIVE_WAY_ON_CYCLE},
        ),
    }
    for name, (items, init, give_way) in shapes.items():
        asked, proposed, why = _give_way_of(items, init)
        assert asked == proposed, name
        assert {edge: why.get(edge) for edge in give_way} == give_way, name


def test_a_read_after_a_store_in_the_same_branch_is_a_read_of_the_store():
    text = _doc(_item("q", code="if q.outcome == 1:\n    w.outcome = 2\n    x = w.outcome"), _item("w"))
    computed = asking_order(_state(text))
    assert computed.census.code_reads["q"] == set()
    assert proposed_order(computed).late_reads == ()


def test_a_proposal_never_moves_an_item_out_of_its_block():
    # ``q`` sits alone in a block gated on ``t``; asking ``w`` before it would
    # interleave the two blocks, which no rewrite of the file can express.
    text = (
        'qmlVersion: "2.0"\nquestionnaire:\n  title: T\n  codeInit: |\n    x = 0\n  blocks:\n'
        "    - id: first\n      title: F\n      precondition:\n        - predicate: \"t.outcome == 1\"\n      items:\n"
        + _item("q", code="x = w.outcome")
        + "    - id: second\n      title: S\n      items:\n"
        + _item("s") + _item("t") + _item("w", pre="t.outcome == 1") + _item("u", pre="x > 0")
    )
    computed = asking_order(_state(text))
    proposal = proposed_order(computed)
    assert proposal.order == computed.dependency_order
    assert proposal.give_way[("q", "w")] == GIVE_WAY_BLOCK


def test_a_condition_reading_a_later_answer_is_a_file_order_conflict_with_a_proposed_fix():
    computed = asking_order(_state(_doc(_item("q2", pre="q5.outcome == 1"), _item("q3"), _item("q5"))))
    assert file_order_conflicts(computed) == (
        OrderConflict(reader="q2", answers=("q5",), variables=(), suppliers=("q5",), feeders=(), setters=()),
    )
    proposal = proposed_order(computed)
    assert proposal.advice == ["q3", "q5", "q2"] and proposal.clears


def test_a_later_writer_of_a_variable_a_condition_reads_is_a_conflict_the_proposal_clears():
    computed = asking_order(_state((_FIXTURES / "b390" / "1989-later-writer-asked-first.qml").read_text()))
    assert file_order_conflicts(computed) == (OrderConflict(reader="q", answers=(), variables=("x",), suppliers=("t",), feeders=(), setters=()),)
    proposal = proposed_order(computed)
    assert proposal.advice == ["t", "q", "r"] and proposal.clears
    assert file_order_conflicts(_ordered(_rewritten(computed.census, proposal.order))) == ()


def test_the_block_counter_is_no_file_order_conflict():
    computed = asking_order(_state((_FIXTURES / "b390" / "1891-block-counter.qml").read_text()))
    assert file_order_conflicts(computed) == ()


def test_a_cycle_is_no_file_order_conflict_and_gets_no_proposed_order():
    computed = asking_order(_state((_FIXTURES / "defect_cycle.qml").read_text()))
    assert computed.has_cycles
    assert file_order_conflicts(computed) == ()
    proposal = proposed_order(computed)
    assert proposal.advice is None and not proposal.clears


def test_two_later_suppliers_of_one_reader_are_one_conflict_in_file_order():
    text = _doc(_item("r", pre="a.outcome + b.outcome > 0"), _item("b"), _item("a"))
    assert file_order_conflicts(asking_order(_state(text))) == (
        OrderConflict(reader="r", answers=("b", "a"), variables=(), suppliers=("b", "a"), feeders=(), setters=()),
    )


def test_a_conflict_names_only_the_reads_that_reach_a_later_supplier():
    # ``r`` reads ``e`` (earlier) and ``v``, which ``late`` binds from ``e``.
    text = _doc(_item("e"), _item("r", pre="e.outcome > 0 and v > 0"), _item("late", code="v = e.outcome"), code_init="v = 0")
    assert file_order_conflicts(asking_order(_state(text))) == (
        OrderConflict(reader="r", answers=(), variables=("v",), suppliers=("late",), feeders=(), setters=()),
    )


def test_a_codeblock_read_of_a_later_answer_is_no_conflict():
    computed = asking_order(_state(_doc(_item("q", code="total = w.outcome + 1"), _item("w"))))
    assert file_order_conflicts(computed) == ()


def test_a_late_codeblock_read_is_measured_against_file_order():
    # ``r``'s gate waits for ``t``, so the dependency order asks ``s`` before
    # ``r``; the file writes ``s`` after ``r``, so ``r``'s read of it is late.
    computed = asking_order(_state(_doc(_item("r", pre="t.outcome > 0", code="x = s.outcome"), _item("s"), _item("t"))))
    assert computed.dependency_order == ("s", "t", "r")
    assert proposed_order(computed).late_reads == (
        LateRead(reader="r", name="s", variable=False, suppliers=("s",), conditions=()),
    )


def test_a_condition_never_waits_for_what_its_own_codeblock_reads():
    # ``r``'s gate sees ``x`` before its own codeBlock sets it from the later
    # ``s``: that read is a codeBlock read, which never blocks.
    text = _doc(_item("r", pre="x == 0", code="x = s.outcome"), _item("s"), code_init="x = 0")
    assert file_order_conflicts(asking_order(_state(text))) == ()


def test_an_items_fixed_limit_is_no_answer_read():
    for text in (
        _doc(_item("r", code="r.outcome = s.max"), _item("s")),
        _doc(_item("r", pre="s.max > 0"), _item("s")),
    ):
        assert file_order_conflicts(asking_order(_state(text))) == ()


def test_a_proposal_that_splits_a_block_is_withheld():
    # ``r`` in ``b2`` reads ``s`` in ``b3`` and ``d`` in ``b3`` reads ``a`` in
    # ``b2``: only interleaving the blocks satisfies both.
    text = (
        'qmlVersion: "2.0"\nquestionnaire:\n  title: T\n  blocks:\n'
        "    - id: b1\n      title: B1\n      items:\n" + _item("p")
        + "    - id: b2\n      title: B2\n      precondition:\n        - predicate: \"p.outcome == 1\"\n      items:\n"
        + _item("a") + _item("r", pre="s.outcome == 1")
        + "    - id: b3\n      title: B3\n      items:\n" + _item("s") + _item("d", pre="a.outcome == 1")
    )
    computed = asking_order(_state(text))
    assert [conflict.reader for conflict in file_order_conflicts(computed)] == ["r"]
    proposal = proposed_order(computed)
    assert not proposal.clears and proposal.advice is None


def test_duplicate_ids_get_no_proposed_order():
    proposal = proposed_order(asking_order(_state(_doc(_item("r"), _item("r"), _item("s")))))
    assert not proposal.clears and proposal.advice is None


def test_a_block_read_ahead_is_fixed_by_moving_the_whole_block():
    # ``r`` in ``b2`` reads ``s`` in ``b3``: asking ``s`` first would split
    # ``b3``, so the proposal moves ``b3`` whole before ``b2``.
    text = (
        'qmlVersion: "2.0"\nquestionnaire:\n  title: T\n  blocks:\n'
        "    - id: b1\n      title: B1\n      items:\n" + _item("p")
        + "    - id: b2\n      title: B2\n      items:\n" + _item("a") + _item("r", pre="s.outcome == 1")
        + "    - id: b3\n      title: B3\n      items:\n" + _item("s") + _item("d")
    )
    proposal = proposed_order(asking_order(_state(text)))
    assert proposal.clears and proposal.advice == ["p", "s", "d", "a", "r"]


def test_the_kahn_order_of_a_cyclic_graph_is_none():
    assert stable_order(("a", "b", "c"), {"a": {"b"}, "b": {"a"}}) is None
    assert stable_order(("a", "b", "c"), {"a": {"c"}}) == ["b", "c", "a"]


def test_two_blocks_waiting_on_each_other_through_acyclic_items_get_no_whole_block_order():
    """``a2`` reads ``b1`` and ``b2`` reads ``a1``: no item waits for itself,
    but block A waits for block B and B for A, so no order keeps both blocks
    whole. The conflict is reported, and nothing is proposed."""
    text = (
        'qmlVersion: "2.0"\nquestionnaire:\n  title: T\n  blocks:\n'
        "    - id: A\n      title: A\n      items:\n"
        + _item("a1") + _item("a2", pre="b1.outcome == 1")
        + "    - id: B\n      title: B\n      items:\n"
        + _item("b1") + _item("b2", pre="a1.outcome == 1")
    )
    computed = asking_order(_state(text))
    assert not computed.has_cycles and computed.dependency_order == ("a1", "b1", "a2", "b2")
    assert _block_order(computed.census, computed.dependencies) is None
    assert [conflict.reader for conflict in file_order_conflicts(computed)] == ["a2"]
    proposal = proposed_order(computed)
    assert not proposal.clears and proposal.advice is None


def test_a_title_reading_a_later_answer_is_a_file_order_conflict():
    computed = asking_order(_state(_doc(_item("a"), _item("r", title='Is {{s.outcome or "x"}} right?'), _item("s"))))
    assert computed.census.graph["r"] == frozenset({"s"})
    assert [(conflict.reader, conflict.answers) for conflict in file_order_conflicts(computed)] == [("r", ("s",))]


def test_a_block_postcondition_hint_reading_a_later_answer_waits_for_it_in_each_member():
    text = _doc(_item("a"), _item("r"), _item("s"), block_post="a.outcome > 0", block_hint='Not {{s.outcome or "x"}}')
    graph = asking_order(_state(text)).census.graph
    # ``a`` is the predicate's own item, so only the hint's read is an edge for it.
    assert graph["a"] == frozenset({"s"})
    assert graph["r"] == frozenset({"a", "s"})


def test_a_refusal_message_reading_its_own_items_answer_makes_no_edge():
    text = _doc(_item("a"), _item("r", post="r.outcome > 0", hint='Not {{r.outcome or "x"}}'), _item("s"))
    assert asking_order(_state(text)).census.graph["r"] == frozenset()


def test_a_title_reading_a_variable_waits_for_its_earlier_binder():
    text = _doc(_item("a", code="x = 1"), _item("r", title='Is {{x or "n"}}?'), _item("s"))
    computed = asking_order(_state(text))
    assert computed.census.graph["r"] == frozenset({"var:x"})
    assert file_order_conflicts(computed) == ()
    late = _doc(_item("r", title='Is {{x or "n"}}?'), _item("a", code="x = 1"))
    assert [(c.reader, c.variables) for c in file_order_conflicts(asking_order(_state(late)))] == [("r", ("x",))]


def test_a_fixed_attribute_in_a_title_is_no_answer_read():
    text = _doc(_item("a"), _item("r", title='Up to {{s.max or "?"}}'), _item("s"))
    assert asking_order(_state(text)).census.graph["r"] == frozenset()


def test_a_comprehension_variable_in_a_title_is_no_read_of_an_item_it_shares_a_name_with():
    """A displayed text reads what code reads: ``s`` bound by the
    comprehension is no read of the later item ``s``."""
    title = '{{sum(s for s in [a.outcome or 0]) or "x"}}'
    computed = asking_order(_state(_doc(_item("a"), _item("r", title=title), _item("s"))))
    assert computed.census.graph["r"] == frozenset({"a"})
    assert not file_order_conflicts(computed)

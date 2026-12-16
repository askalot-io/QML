"""
The static verdicts never claim more than the runtime does, on generated questionnaires.

Tests the soundness of ``ValidationProcessor``'s verdicts against the real
runtime (``FlowProcessor``), over questionnaires ``tests/helpers/soundness_fuzz``
generates from a seed (2-4 items with whole-number and text answers, variables,
matrix cells and rows, codeInit and codeBlock stores, conditions inside the
verified grammar comparing them), over the same questionnaires with one
item gated by a condition outside that grammar, and over questionnaires whose
codeBlocks write variables and answers in verified and unverified forms:
- no item the validator calls NEVER (or ``unreachable_item``) is reached by a walk
- no postcondition it calls INFEASIBLE is met by an answer a walk gives
- no item it calls ALWAYS is skipped by a walk, unless it says the verdict is
  withheld (an inexact or skipped condition, an unbound name, a cycle)
- no postcondition it calls TAUTOLOGICAL refuses an answer a walk gives
- every condition the generator draws lies inside the verified grammar
- a condition outside the grammar is reported as a ``skipped_condition``, and
  its item gets no NEVER, INFEASIBLE or ALWAYS verdict
- where a statement outside the code grammar may leave text, ``None``, a
  list's member or an aliased item's answer in what a condition reads, no
  verdict a walk refutes is claimed, every condition left out for such a
  read is reported, and the loader and the publish gate take every such
  questionnaire on its shape
- the code-value lane's statements lie on the side of the code grammar their
  list says, and 1000 seeds draw every category outside it; its oracle wants
  one finding for each condition left out
- a fixed CI set of seeds, plus the seeds that found a counterexample before
  #2300 (an unanswered cell of a written matrix) and #2315 (a codeBlock reads
  an unanswered cell)
- ``QML_SOUNDNESS_FUZZ_CASES`` widens the range for a local run
- a Checkbox lane: one or two Checkbox items read through ``&`` masks in the
  forms authors write, every condition inside the grammar, no verdict a walk
  refutes
- a compound-read lane: a Range's ends and a QuestionGroup's members (one
  maybe unanswered) read by gates and checks, inside the grammar, no verdict
  a walk refutes
- a blocks lane: two or three Group blocks, later ones gated and checked by
  block-level conditions, items reading answers of a block a walk skipped
- a controls lane: Dropdown, Switch and Slider answers, an external item
  asked and answered from outside the interview, and items gated by a fold
  (``any`` / ``all`` / ``len``), which is outside the grammar and claims nothing
- a repeated-block lane: a Roster walked once per ticked key and a Group
  that asks at most ``count`` of its members, read by a later gate
- accumulated dead code (on questionnaires of at most ``DEEP_ITEMS`` items)
  and "no valid completion" are held against the walks, and the seeds draw both
- a blank lane: every scalar may be left blank, codeBlocks share variables,
  branch on an ordering of a possibly blank read and read an answer asked
  later; nothing is redrawn through a grammar, and a violation must be one a
  pinned issue recognises
- a precision ratchet: per lane, the number of items whose reachability
  verdict is exactly what the walks show equals the record, so a change
  that makes verdicts vaguer but still sound fails, and a gain is recorded
- the lanes draw the same questionnaires as when their digests were
  recorded (a new construct goes into a new lane), and the CI seeds draw the
  constructs the census lists

These integration tests walk every combination of a small answer domain per
item through the runtime, on a copy of the state at each branch, so the ground
truth is what a respondent can actually reach, not a model of it. Each
counterexample is also written out as a named test in
``test_validation_to_issues.py``.
"""

import ast
import copy
import json
import os
import re
from collections import Counter
from pathlib import Path

import pytest
from askalot_qml.core.publish_gate import evaluate_publish_gate_content
from askalot_qml.core.python_runner import sandbox_names
from askalot_qml.core.qml_loader import QMLLoader
from askalot_qml.core.validation_processor import ValidationProcessor
from askalot_qml.models.qml_state import QMLState
from askalot_qml.z3.grammar import outside_code_grammar, outside_grammar

from tests.helpers.soundness_fuzz import (
    _FOLDS,
    DEEP_ITEMS,
    OUTSIDE_ITEM,
    OUTSIDE_WRITES,
    VALUE_READER,
    VERIFIED_WRITES,
    Case,
    blank_case,
    block_case,
    case,
    census,
    check,
    check_code_values,
    check_controls,
    check_lane,
    checkbox_case,
    code_value_case,
    compound_case,
    controls_case,
    explore,
    known_blank,
    lane_digest,
    outside_case,
    outside_claims,
    precision,
    qml_source,
    roster_case,
    unreported,
    unverified_conditions,
    violations,
)

#: CI runs this file as its own unit (``make test-fuzz``, the ``qml_fuzz`` job).
pytestmark = pytest.mark.fuzz

#: Seeds that found a counterexample: a matrix cell left unanswered beside one
#: a codeBlock writes (#2300), and a codeBlock reading such a cell (#2315).
#: Each still draws a matrix beside a codeBlock, not the questionnaire it found;
#: the named tests in ``test_validation_to_issues.py`` hold those.
_FOUND = [1791, 2142, 3159, 4389, 4583]

_CASES = int(os.environ.get("QML_SOUNDNESS_FUZZ_CASES", "200"))

_SEEDS = sorted(set(range(_CASES)) | set(_FOUND))

#: The seeds of the lanes added for #2566: half the main lane's in CI (each
#: lane's mutants die below seed 20), the widened range on a local run.
_LANE_CASES = _CASES if "QML_SOUNDNESS_FUZZ_CASES" in os.environ else 100

#: #2792: Level 2 and Level 4 take a Roster item's check as always applied.
_KNOWN_ROSTER_CHECK = re.compile(
    r"^(a walk completed, but the validator says the questionnaire has no valid completion"
    r"|[a-z]: reached, but the validator says the checks before it leave no way there \(dead code\))$"
)

#: #2789: an external item answered from outside though its gate reads an
#: answer that does not exist yet, which the validator calls NEVER, or dead
#: code when only the checks before it close the way.
_KNOWN_PREFILL = re.compile(
    r"^e: reached, but the validator says (it never is \(NEVER\)|the checks before it leave no way there \(dead code\))"
    r" \(e answered from outside"
)

#: The check side of #2789: an external item answered from outside though its
#: check reads an answer that does not exist yet, so the check is waived at
#: survey start, and the validator calls it INFEASIBLE.
_PREFILL_CHECK_VIOLATION = "e: an answer meets its postcondition, but the validator says none does (INFEASIBLE)"
_KNOWN_PREFILL_CHECK = re.compile("^" + re.escape(f"{_PREFILL_CHECK_VIOLATION} (e answered from outside"))

#: The check side of #2789 seen from a later item: past the waived check the
#: walk reaches an item the checks before it close, which the validator
#: rightly calls dead code.
_PREFILL_DEAD_CODE_VIOLATION = "s: reached, but the validator says the checks before it leave no way there (dead code)"
_KNOWN_PREFILL_DEAD_CODE = re.compile(
    r"^[a-z]: reached, but the validator says the checks before it leave no way there \(dead code\)"
    r" \(e answered from outside"
)

#: The check side of #2789 at the end of the walk: past the waived check a
#: walk completes, though the validator rightly says the check no asked answer
#: meets leaves no valid completion.
_PREFILL_UNSAT_VIOLATION = "a walk completed, but the validator says the questionnaire has no valid completion"
_KNOWN_PREFILL_UNSAT = re.compile("^" + re.escape(f"{_PREFILL_UNSAT_VIOLATION} (e answered from outside"))

_LANE_DIGESTS = Path(__file__).resolve().parent.parent / "fixtures" / "soundness_known" / "lane_digests.json"


@pytest.mark.parametrize("seed", range(_LANE_CASES))
def test_the_verdicts_hold_on_checkbox_masks(seed):
    """Every verdict on Checkbox case ``seed`` holds on every walk: a gate or
    a check reading which keys were ticked (``x.outcome & 2``) claims nothing
    an answer refutes."""
    assert check_lane(checkbox_case, seed) == []


def test_the_checkbox_lane_draws_masks_inside_the_grammar():
    """Every condition of the lane lies inside the verified grammar given its
    Checkbox items, and the CI seeds draw a Checkbox and a mask."""
    outside = {}
    drawn: set[str] = set()
    predicates: list[str] = []
    for seed in range(200):
        doc = checkbox_case(seed).doc
        drawn |= census(doc)
        items = {item["id"] for item in doc["items"]}
        checkboxes = {item["id"] for item in doc["items"] if item["input"]["control"] == "Checkbox"}
        for item in doc["items"]:
            for kind in ("precondition", "postcondition"):
                for condition in item.get(kind) or []:
                    predicates.append(condition["predicate"])
                    found = outside_grammar(
                        ast.parse(condition["predicate"], mode="eval"),
                        items=items, textareas=(), checkboxes=checkboxes, ranges=(),
                    )
                    if found is not None:
                        outside[(seed, item["id"], condition["predicate"])] = found
    assert outside == {}
    assert drawn >= {"control:Checkbox", "&", "is None", "is not None", "//"}
    # The forms the template library writes, each drawn by some CI seed.
    for form in (
        r"\w\.outcome & \w\.outcome",  # two Checkbox answers
        r"is not None and \w\.outcome & \d == \d",  # a mask behind a None guard
        r"\(\w\.outcome & 2\) // 2",  # a count of ticked keys
        r"== 1 and \w\.outcome & 1 > 0",  # a chosen code that must be a ticked key
    ):
        assert any(re.search(form, predicate) for predicate in predicates), form


@pytest.mark.parametrize("seed", range(_LANE_CASES))
def test_the_verdicts_hold_on_range_ends_and_group_members(seed):
    """Every verdict on compound-read case ``seed`` holds on every walk: a
    gate or a check reading a Range end or a QuestionGroup member, one of
    which may be unanswered, claims nothing an answer refutes."""
    assert check_lane(compound_case, seed, max_runs=2000) == []


@pytest.mark.parametrize("seed", range(_LANE_CASES))
def test_the_verdicts_hold_across_gated_blocks(seed):
    """Every verdict on block case ``seed`` holds on every walk: an item
    takes its block's gate and check with its own, and a condition reading an
    answer of a block the walk skipped claims nothing a walk refutes."""
    assert check_lane(block_case, seed, max_runs=2000) == []


def test_the_block_lane_draws_gated_blocks_the_validator_verifies():
    """The CI seeds draw gated and checked blocks (the first one too), a
    block check on the block's own answer and code-written gates, every
    condition inside the grammar; walks skip whole blocks and the items get
    every reachability verdict. No condition is skipped or inexact, but for
    #2786: a variable stored under a None test in a codeBlock is inside the
    code grammar and read inexactly. Once none is, the allowance goes."""
    known = re.compile(r"^if .*\bis (not )?None\b")
    drawn: set[str] = set()
    unexplained = {}
    outside = {}
    verdicts: set[str] = set()
    gated = first_gated = checked = allowed = skipping = 0
    for seed in range(100):
        c = block_case(seed)
        drawn |= census(c.doc)
        items = {item["id"] for item in c.doc["items"]}
        gated += sum(1 for block in c.doc["blocks"] if block.get("precondition"))
        first_gated += bool(c.doc["blocks"][0].get("precondition"))
        checked += sum(1 for block in c.doc["blocks"] if block.get("postcondition"))
        for owner in [*c.doc["blocks"], *c.doc["items"]]:
            for kind in ("precondition", "postcondition"):
                for condition in owner.get(kind) or []:
                    found = outside_grammar(
                        ast.parse(condition["predicate"], mode="eval"),
                        items=items, textareas=(), checkboxes=(), ranges=(),
                    )
                    if found is not None:
                        outside[(seed, owner["id"], condition["predicate"])] = found
        if left := unverified_conditions(c):
            none_tested = any(known.search(item.get("codeBlock") or "") for item in c.doc["items"])
            if none_tested and all(entry.endswith("inexact_condition") for entry in left):
                allowed += 1
            else:
                unexplained[seed] = left
        skipping += bool(explore(c).skipped)
        processor = ValidationProcessor(QMLState(copy.deepcopy(c.doc)))
        verdicts |= {
            (entry.get("precondition") or {}).get("status") for entry in processor.get_item_classifications().values()
        }
    assert outside == {}
    assert unexplained == {}
    assert allowed, "#2786 no longer reproduces: drop the allowance and close the issue"
    assert drawn >= {"second_block", "block_condition", "codeBlock"}
    assert gated >= 50 and first_gated >= 10 and checked >= 10
    assert skipping >= 25
    assert verdicts >= {"ALWAYS", "NEVER", "CONDITIONAL"}


@pytest.mark.parametrize("seed", range(_LANE_CASES))
def test_the_verdicts_hold_on_the_remaining_controls_and_an_external_item(seed):
    """Every verdict on controls case ``seed`` holds on every walk, with the
    external item asked and with it answered from outside by each code, and
    a fold-gated item is reported skipped with no verdict."""
    known = (_KNOWN_PREFILL, _KNOWN_PREFILL_CHECK, _KNOWN_PREFILL_DEAD_CODE, _KNOWN_PREFILL_UNSAT)
    assert [found for found in check_controls(seed) if not any(k.search(found) for k in known)] == []


def test_a_prefill_answers_an_item_every_walk_skips():
    """#2789: at seed 219 the external item's gate reads an answer that does
    not exist yet at survey start, so the prefill answers an item the
    validator rightly calls NEVER for every walk. Pinned here; once it stops
    reproducing, this test and ``_KNOWN_PREFILL`` go."""
    found = check_controls(219)
    assert found and all(_KNOWN_PREFILL.search(violation) for violation in found), found


def test_a_prefill_meets_a_check_no_asked_answer_meets():
    """The check side of #2789, which controls seeds 2924 and 3675 draw: the
    external item's check reads ``d``'s answer, which does not exist at survey
    start, so the check is waived and the prefill is taken, though no walk
    gets past ``d`` and the validator rightly calls the check INFEASIBLE.
    Pinned on a hand-built questionnaire, since a lane's draw moves a seed;
    once it stops reproducing, this test and ``_KNOWN_PREFILL_CHECK`` go."""
    radio = {"control": "Radio", "labels": {1: "one", 2: "two"}}
    item = {"blockId": "b1", "kind": "Question", "input": radio}
    doc = {
        "title": "a prefill past a check",
        "codeInit": "w = 0",
        "blocks": [{"id": "b1", "kind": "Group", "title": "B"}],
        "items": [
            {**item, "id": "d", "title": "d", "postcondition": [{"predicate": "w == 1", "hint": "h"}]},
            {
                **item,
                "id": "e",
                "title": "e",
                "external": True,
                "postcondition": [{"predicate": "d.outcome * 2 == w", "hint": "h"}],
            },
        ],
    }
    c = Case(-1, doc, {"d": [1, 2], "e": [1, 2]})

    asked, prefilled = explore(c), explore(c, prefill={"e": 1})

    assert violations(c, asked) == []
    assert prefilled.prefilled == {"e"}
    assert violations(c, prefilled) == [_PREFILL_CHECK_VIOLATION], (
        "the check side of #2789 no longer reproduces: drop this test and _KNOWN_PREFILL_CHECK"
    )


def test_a_prefill_past_a_waived_check_reaches_dead_code():
    """The check side of #2789 on a later item, which controls seeds 1090 and
    4624 draw: the external item's check reads ``d``'s answer, which does not
    exist at survey start, so the check is waived and the prefill is taken.
    The walk then answers ``d`` with the code the check refuses and reaches
    ``s``, which the validator rightly calls dead code: asked in its place,
    ``e`` lets no walk past with that code. Pinned on a hand-built
    questionnaire, since a lane's draw moves a seed; once it stops
    reproducing, this test and ``_KNOWN_PREFILL_DEAD_CODE`` go."""
    radio = {"control": "Radio", "labels": {1: "one", 2: "two"}}
    item = {"blockId": "b1", "kind": "Question", "input": radio}
    doc = {
        "title": "a prefill past a check, on to dead code",
        "blocks": [{"id": "b1", "kind": "Group", "title": "B"}],
        "items": [
            {**item, "id": "d", "title": "d"},
            {
                **item,
                "id": "e",
                "title": "e",
                "external": True,
                "postcondition": [{"predicate": "d.outcome > 1", "hint": "h"}],
            },
            {**item, "id": "s", "title": "s", "precondition": [{"predicate": "d.outcome < 2"}]},
        ],
    }
    c = Case(-1, doc, {"d": [1, 2], "e": [1, 2], "s": [1, 2]})

    asked, prefilled = explore(c), explore(c, prefill={"e": 1})
    # A prefilled item is never presented, which is no skip.
    prefilled.skipped -= prefilled.prefilled

    assert violations(c, asked) == []
    assert prefilled.prefilled == {"e"}
    assert violations(c, prefilled) == [_PREFILL_DEAD_CODE_VIOLATION], (
        "the check side of #2789 no longer reaches dead code: drop this test and _KNOWN_PREFILL_DEAD_CODE"
    )


def test_a_prefill_past_a_waived_check_completes_what_no_asked_walk_does():
    """The check side of #2789 at the end of the walk, which controls seeds
    7765 and 12318 draw: the external item's check reads ``d``'s answer, which
    does not exist at survey start, and asks for a code ``e`` does not have.
    Asked, ``e`` refuses every answer and no walk completes, so the validator
    rightly says there is no valid completion; answered from outside, its
    check is waived and every walk completes. Pinned on a hand-built
    questionnaire, since a lane's draw moves a seed; once it stops
    reproducing, this test and ``_KNOWN_PREFILL_UNSAT`` go."""
    radio = {"control": "Radio", "labels": {1: "one", 2: "two"}}
    item = {"blockId": "b1", "kind": "Question", "input": radio}
    doc = {
        "title": "a prefill past a check, on to the end",
        "blocks": [{"id": "b1", "kind": "Group", "title": "B"}],
        "items": [
            {**item, "id": "d", "title": "d"},
            {
                **item,
                "id": "e",
                "title": "e",
                "external": True,
                "postcondition": [{"predicate": "d.outcome > 0 and e.outcome == 0", "hint": "h"}],
            },
        ],
    }
    c = Case(-1, doc, {"d": [1, 2], "e": [1, 2]})

    asked, prefilled = explore(c), explore(c, prefill={"e": 1})
    # A prefilled item is never presented, which is no skip.
    prefilled.skipped -= prefilled.prefilled

    assert violations(c, asked) == [] and not asked.completed
    assert prefilled.prefilled == {"e"} and prefilled.completed
    assert violations(c, prefilled) == [_PREFILL_CHECK_VIOLATION, _PREFILL_UNSAT_VIOLATION], (
        "the check side of #2789 no longer completes a walk: drop this test and _KNOWN_PREFILL_UNSAT"
    )


def test_the_controls_lane_draws_each_control_an_external_item_and_folds():
    """The CI seeds draw a Dropdown, a Switch, a Slider and an external item;
    answering that item from outside changes some walk; the folds lie
    outside the condition grammar; and nothing but a fold-gated item is
    skipped or inexact."""
    drawn: set[str] = set()
    left = {}
    prefilled = 0
    for seed in range(100):
        c = controls_case(seed)
        drawn |= census(c.doc)
        if found := [entry for entry in unverified_conditions(c) if not entry.startswith(f"{OUTSIDE_ITEM} ")]:
            left[seed] = found
        if "external" in c.drawn:
            prefilled += "e" in explore(c, prefill={"e": 1}).prefilled
    assert left == {}
    assert drawn >= {"control:Dropdown", "control:Switch", "control:Slider", "external", "any", "all", "len"}
    assert prefilled >= 20
    for fold in _FOLDS:
        judged = outside_grammar(
            ast.parse(fold.format(a="d.outcome", b="s.outcome"), mode="eval"),
            items={"d", "s"}, textareas=(), checkboxes=(), ranges=(),
        )
        assert judged is not None and judged.startswith("a call"), fold


@pytest.mark.parametrize("seed", range(_LANE_CASES))
def test_the_verdicts_hold_on_a_roster_and_a_capped_group(seed):
    """Every verdict on repeated-block case ``seed`` holds on every walk: an
    item asked once per ticked key, or left out by its Group's cap, is never
    called ALWAYS, and a gate reading one claims nothing a walk refutes."""
    found = check_lane(roster_case, seed, max_runs=4000)
    # #2792: a Roster item's check no answer passes is read as no valid
    # completion, and as dead code after it, though ticking nothing skips it.
    # Only such a seed is excused: one whose Roster item the validator calls
    # INFEASIBLE, a verdict ``check_lane`` has just held against the walks.
    if found:
        c = roster_case(seed)
        classes = ValidationProcessor(QMLState(copy.deepcopy(c.doc))).get_item_classifications()
        if any(
            item.get("_roster_block_id")
            and (classes[item["id"]].get("postcondition") or {}).get("invariant") == "INFEASIBLE"
            for item in c.doc["items"]
        ):
            found = [violation for violation in found if not _KNOWN_ROSTER_CHECK.search(violation)]
    assert found == []


def test_the_roster_lane_walks_iterations_and_a_cap():
    """The CI seeds draw a Roster and a capped Group the loader stamped: the
    Roster's items are skipped when nothing is ticked and presented more than
    once when two keys are, a cap leaves a member out, and none of them is
    ALWAYS. No condition is skipped or inexact, but for #2784: a None test of
    a Roster item's or a capped member's answer is inside the grammar and
    skipped. Once none is, the allowance goes."""
    known = re.compile(r"\b[pqcdf]\.outcome is (not )?None\b")
    drawn: set[str] = set()
    unexplained = {}
    allowed = unticked = repeated = capped = 0
    for seed in range(100):
        c = roster_case(seed)
        drawn |= census(c.doc)
        for entry in unverified_conditions(c):
            item_id, _, rest = entry.partition(" ")
            kind = rest.split(":")[0]
            item = next(i for i in c.doc["items"] if i["id"] == item_id)
            predicates = [p["predicate"] for p in item.get(kind) or []]
            if entry.endswith("skipped_condition") and any(known.search(predicate) for predicate in predicates):
                allowed += 1
            else:
                unexplained[(seed, entry)] = predicates
        processor = ValidationProcessor(QMLState(copy.deepcopy(c.doc)))
        classes = processor.get_item_classifications()
        scoped = [i["id"] for i in c.doc["items"] if i.get("_roster_block_id") or i.get("_group_block_id")]
        assert scoped and not [i for i in scoped if (classes[i].get("precondition") or {}).get("status") == "ALWAYS"]
        if seed < 30:
            # An ungated member a walk skips was left out by the cap alone.
            members = [i["id"] for i in c.doc["items"] if i.get("_group_block_id") and not i.get("precondition")]
            unticked += "p" in explore(Case(seed, c.doc, {**c.answers, "x": [0]}), 4000).skipped
            twice = explore(Case(seed, c.doc, {**c.answers, "x": [6]}), 4000)
            once = explore(Case(seed, c.doc, {**c.answers, "x": [1]}), 4000)
            repeated += twice.runs > once.runs
            capped += any(member in once.skipped for member in members)
    assert unexplained == {}
    assert allowed, "#2784 no longer reproduces for Roster items and capped members: drop the allowance"
    assert drawn >= {"roster", "capped_group", "control:Checkbox"}
    assert unticked == 30 and repeated >= 20 and capped >= 8


#: The blank lane's seeds below 2,000 that show an open defect, by issue. The
#: lane draws through no grammar and no walk, so its seeds do not move with
#: the product; a seed leaves this list when it stops violating, and a wider
#: run that meets a new one is triaged with ``known_blank`` and pinned here.
_BLANK_PINS: dict[int, int] = {}


@pytest.mark.parametrize("seed", range(_LANE_CASES))
def test_the_verdicts_hold_with_blank_answers_and_shared_variables(seed):
    """Every verdict on blank case ``seed`` holds on every walk, blanks
    included. A pinned seed is held by its own test; nothing else is excused."""
    if seed in _BLANK_PINS:
        pytest.skip(f"pinned to #{_BLANK_PINS[seed]}")
    assert check_lane(blank_case, seed, max_runs=600) == []


#: Seeds above the CI range that showed a blank defect now fixed, by issue:
#: a codeBlock read an answer asked later and the gate refused what the walks
#: pass (#2775); a block read a variable another block left holding a copied
#: blank as a number (#2772).
_FIXED_BLANK_SEEDS: dict[int, int] = {
    **dict.fromkeys((673, 712, 872, 1261, 1589, 1885, 1959), 2775),
    741: 2772,
}


@pytest.mark.parametrize(("seed", "issue"), sorted(_FIXED_BLANK_SEEDS.items()))
def test_a_fixed_blank_defect_no_longer_violates(seed, issue):
    assert check_lane(blank_case, seed, max_runs=600) == [], f"#{issue} is back"


@pytest.mark.parametrize(("seed", "issue"), sorted(_BLANK_PINS.items()))
def test_a_known_blank_defect_still_shows_on_the_lane(seed, issue):
    """A pinned seed still violates, on the last item only, and the violation
    is consistent with its issue (``known_blank``). When it stops reproducing, the seed goes from ``_BLANK_PINS``."""
    c = blank_case(seed)
    found = check_lane(blank_case, seed, max_runs=600)
    assert found and {known_blank(c, violation) for violation in found} == {issue}, found


def test_the_blank_lane_draws_blanks_shared_variables_and_early_reads():
    """The CI seeds leave every scalar blank on some walk, share a variable
    between two codeBlocks, order a possibly blank read in an ``if`` test,
    read an answer asked later, and the validator still claims verdicts on
    the last item (NEVER, CONDITIONAL, and a check called TAUTOLOGICAL or
    INFEASIBLE), so the lane compares something."""
    shared = later = variable_mode = 0
    verdicts: Counter[str] = Counter()
    for seed in range(100):
        c = blank_case(seed)
        ids = [item["id"] for item in c.doc["items"]]
        blocks = [item.get("codeBlock") or "" for item in c.doc["items"]]
        assert all(None in c.answers[item] for item in ids if item != "g" and item != "m" and item != "e"), seed
        assert any(re.search(r"^\s*if .*[<>]", code, re.M) for code in blocks), seed
        # One block stores a variable that a later block reads.
        shared += any(
            re.search(rf"(^\s*if .*\b{name}\b|= .*\b{name}\b)", after, re.M)
            for i, code in enumerate(blocks)
            for name in re.findall(r"^\s*([xytuv]) = ", code, re.M)
            for after in blocks[i + 1 :]
        )
        later += any(f"{name}.outcome" in code for i, code in enumerate(blocks) for name in ids[i + 1 :])
        variable_mode += "a" in ids
        entry = ValidationProcessor(QMLState(copy.deepcopy(c.doc))).get_item_classifications()["g"]
        verdicts[str((entry.get("precondition") or {}).get("status"))] += 1
        verdicts[str((entry.get("postcondition") or {}).get("invariant"))] += 1
    assert shared >= 5 and later >= 15 and 30 <= variable_mode <= 70, (shared, later, variable_mode)
    assert verdicts["NEVER"] >= 5 and verdicts["CONDITIONAL"] >= 15, verdicts
    assert verdicts["TAUTOLOGICAL"] + verdicts["INFEASIBLE"] >= 1, verdicts


#: Each lane with the walk bound its cases need, for the precision ratchet.
_PRECISION_LANES = {
    "case": (case, 400),
    "outside_case": (outside_case, 400),
    "code_value_case": (code_value_case, 400),
    "checkbox_case": (checkbox_case, 400),
    "compound_case": (compound_case, 2000),
    "block_case": (block_case, 2000),
    "controls_case": (controls_case, 400),
    "roster_case": (roster_case, 4000),
    "blank_case": (blank_case, 600),
}
_PRECISION_FLOORS = json.loads((_LANE_DIGESTS.parent / "precision.json").read_text())
_PRECISION_SEEDS = range(60)


def _against_the_record(name: str, tight: int, total: int) -> str | None:
    """What is wrong with ``tight`` of ``total`` exact verdicts on lane
    ``name`` against ``precision.json``, or None. The record is a pin, not
    only a floor: a gain left unrecorded would let a later loss of the same
    size pass."""
    record = _PRECISION_FLOORS[name]
    if total != record["total"]:
        return f"{name} judges {total} items, the record was taken on {record['total']}: re-record precision.json"
    if tight < record["tight"]:
        return (
            f"{name}: {tight} of {total} verdicts are exact, {record['tight']} were: a loss of precision. "
            "Fix it, or lower precision.json as a reviewed decision"
        )
    if tight > record["tight"]:
        return f"{name}: {tight} of {total} verdicts are exact, up from {record['tight']}: record the gain in precision.json"
    return None


@pytest.mark.parametrize("name", sorted(_PRECISION_LANES))
def test_the_share_of_tight_verdicts_does_not_fall(name):
    """slow: walks and classifies 60 cases of the lane. The number of items
    whose reachability verdict is exactly what the walks show equals the
    record in ``precision.json``: a fall is a loss of precision, a rise is
    recorded so the next fall is seen."""
    lane, max_runs = _PRECISION_LANES[name]

    tight, total = precision(lane, _PRECISION_SEEDS, max_runs)

    assert _against_the_record(name, tight, total) is None


def test_the_precision_record_names_every_lane():
    assert set(_PRECISION_FLOORS) == set(_PRECISION_LANES)
    assert all(0 < record["tight"] <= record["total"] for record in _PRECISION_FLOORS.values())


def test_a_validator_that_calls_everything_conditional_is_a_loss_on_every_lane():
    """The mutation the ratchet exists for: every verdict weakened to
    CONDITIONAL is still sound, and no lane's verdict tests would notice."""

    class AllConditional(ValidationProcessor):
        def get_item_classifications(self):
            classes = super().get_item_classifications()
            for entry in classes.values():
                if entry.get("precondition"):
                    entry["precondition"]["status"] = "CONDITIONAL"
            return classes

    for name, (lane, max_runs) in _PRECISION_LANES.items():
        tight, total = precision(
            lane, _PRECISION_SEEDS, max_runs, processor_of=lambda doc: AllConditional(QMLState(copy.deepcopy(doc)))
        )
        assert "a loss of precision" in (_against_the_record(name, tight, total) or ""), (name, tight, total)


def test_a_gain_or_a_moved_lane_is_reported_too():
    record = _PRECISION_FLOORS["case"]
    assert "record the gain" in (_against_the_record("case", record["tight"] + 1, record["total"]) or "")
    assert "re-record" in (_against_the_record("case", record["tight"], record["total"] + 1) or "")
    assert _against_the_record("case", record["tight"], record["total"]) is None


def test_the_seeds_draw_dead_code_and_no_valid_completion():
    """The verdict checks of the lanes also hold ``accumulated_dead_code``
    and ``global_unsat`` against the walks (``violations``); here the
    blocks lane's CI seeds are shown to draw both, on questionnaires small
    enough for the deep pass, so those checks compare something."""
    drawn: Counter[str] = Counter()
    for seed in range(80):
        c = block_case(seed)
        assert len(c.doc["items"]) <= DEEP_ITEMS
        issues = ValidationProcessor(QMLState(copy.deepcopy(c.doc))).to_issues(deep=True)
        drawn.update({issue["type"] for issue in issues})
    assert drawn["accumulated_dead_code"] >= 5 and drawn["global_unsat"] >= 2, drawn


def test_the_validator_verifies_what_the_checkbox_lane_draws():
    """No condition of the Checkbox lane is skipped or read inexactly: its
    verdict checks judge conditions the validator verified."""
    left = {seed: found for seed in range(200) if (found := unverified_conditions(checkbox_case(seed)))}
    assert left == {}


def test_the_validator_verifies_what_the_compound_lane_draws():
    """No condition of the compound lane is skipped or read inexactly, but
    for #2784: a None test of a whole Range answer is inside the grammar and
    skipped by the validator. Every condition left out is a skipped one that
    holds that test itself (a gate holding it does not excuse the item's
    check); once none is left out, the allowance goes."""
    known = re.compile(r"\br\.outcome is (not )?None\b")
    unexplained = {}
    allowed = 0
    for seed in range(200):
        c = compound_case(seed)
        for entry in unverified_conditions(c):
            owner, kind = entry.split(": ")[0].split(" ")
            item = next(i for i in c.doc["items"] if i["id"] == owner)
            predicates = [p["predicate"] for p in item.get(kind) or []]
            if entry.endswith(": skipped_condition") and any(known.search(predicate) for predicate in predicates):
                allowed += 1
            else:
                unexplained[(seed, entry)] = predicates
    assert unexplained == {}
    assert allowed, "#2784 no longer reproduces: drop the allowance and close the issue"


def test_the_compound_lane_draws_ends_and_members_inside_the_grammar():
    """Every condition of the lane lies inside the verified grammar given its
    Range, and the CI seeds draw each form."""
    outside = {}
    drawn: set[str] = set()
    predicates: list[str] = []
    for seed in range(200):
        doc = compound_case(seed).doc
        drawn |= census(doc)
        items = {item["id"] for item in doc["items"]}
        ranges = {item["id"] for item in doc["items"] if item["input"]["control"] == "Range"}
        for item in doc["items"]:
            for kind in ("precondition", "postcondition"):
                for condition in item.get(kind) or []:
                    predicates.append(condition["predicate"])
                    found = outside_grammar(
                        ast.parse(condition["predicate"], mode="eval"),
                        items=items, textareas=(), checkboxes=(), ranges=ranges,
                    )
                    if found is not None:
                        outside[(seed, item["id"], condition["predicate"])] = found
    assert outside == {}
    assert drawn >= {"control:Range", "kind:QuestionGroup", "range_end", "subscript", "is None", "is not None"}
    for form in (
        r"r\.outcome\.high - r\.outcome\.low",  # the width of a Range
        r"g\.outcome\[0\] (==|!=) g\.outcome\[1\]",  # two members
        r"g\.outcome\[\d\] is not None and g\.outcome\[\d\] > 1",  # a member behind a None guard
        r"g\.outcome\[\d\] (==|<=) r\.outcome\.(low|high)",  # a member against an end
        r"g\.outcome is None or",  # a None guard on the whole group
        r"r\.outcome\.low > r\.outcome\.high",  # a check no Range answer meets
    ):
        assert any(re.search(form, predicate) for predicate in predicates), form


@pytest.mark.parametrize(
    "lane",
    [case, outside_case, code_value_case, checkbox_case, compound_case, block_case, controls_case, roster_case, blank_case],
    ids=lambda lane: lane.__name__,
)
def test_a_lane_draws_the_questionnaires_its_digest_records(lane):
    """A seed's questionnaire is the same as when the digest was recorded: a
    new construct goes into a new lane, never into a draw of this one, which
    would change what every seed (the ``_FOUND`` ones too) tests. A draw also
    follows the product: a condition ``z3/grammar.py`` refuses is drawn again,
    and the walk's order decides which conditions stay, so a change to either
    moves the lane as well. Record a new digest (the failure prints it) only
    with a change that means to move the lane."""
    recorded = json.loads(_LANE_DIGESTS.read_text())
    drawn = lane_digest(lane, [*range(recorded["seeds"]), *recorded["found"]])
    assert drawn == recorded[lane.__name__], (
        f"{lane.__name__} no longer draws the questionnaires its digest records (it now gives {drawn}). "
        "Either a draw of the lane changed, or the grammar or the walk's order it follows did: "
        f"record the new digest in {_LANE_DIGESTS.name} only when the change means to move the lane"
    )


def test_the_ci_seeds_draw_the_constructs_the_census_lists():
    """The main lane's 200 CI seeds draw each of these, read off the finished
    questionnaires."""
    drawn = set().union(*(census(case(seed).doc) for seed in range(200)))
    assert drawn >= {
        "control:Radio", "control:Editbox", "control:Textarea", "kind:MatrixQuestion", "codeInit", "codeBlock",
        "is None", "is not None", "%", "//", "subscript",
    }


@pytest.mark.parametrize("seed", _SEEDS)
def test_the_static_verdicts_hold_on_every_walk(seed):
    """Every verdict the validator gives on case ``seed`` holds on every walk
    of the runtime over the answers it tries."""
    assert check(seed) == []


def test_the_generator_draws_only_inside_the_grammar():
    """Every pre- and postcondition of every case lies inside the verified
    grammar, so the soundness cases exercise the lowering, not the skip."""
    outside = {}
    for seed in _SEEDS:
        doc = case(seed).doc
        items = {item["id"] for item in doc["items"]}
        textareas = {item["id"] for item in doc["items"] if item["input"]["control"] == "Textarea"}
        for item in doc["items"]:
            for kind in ("precondition", "postcondition"):
                for condition in item.get(kind) or []:
                    tree = ast.parse(condition["predicate"], mode="eval")
                    found = outside_grammar(
                        tree, items=items, textareas=textareas, checkboxes=(), ranges=()
                    )
                    if found is not None:
                        outside[(seed, item["id"], condition["predicate"])] = found
    assert outside == {}


@pytest.mark.parametrize("seed", _SEEDS)
def test_a_condition_outside_the_grammar_is_skipped_and_claims_nothing(seed):
    """The item gated by a construct outside the grammar is reported as a
    skipped condition and gets no NEVER, INFEASIBLE or ALWAYS verdict."""
    assert outside_claims(outside_case(seed)) == []


@pytest.mark.parametrize("seed", range(_CASES))
def test_the_verdicts_hold_on_what_code_writes_in_any_form(seed):
    """Every verdict on code-value case ``seed`` holds on every walk: a
    variable or an answer a statement outside the code grammar may have left
    text, ``None`` or a list's member in is read as no number, and a
    condition left out for reading one is reported."""
    assert check_code_values(seed) == []


def test_the_code_value_lane_draws_both_sides_of_the_code_grammar():
    """Each ``VERIFIED_WRITES`` form is inside the code grammar and each
    ``OUTSIDE_WRITES`` form outside it, and 1000 seeds draw every category
    outside it, a stopped codeInit included."""
    fill = {"x": "v", "y": "w", "n": "1", "q": "a", "p": "a", "r": "a.outcome", "c": "m.outcome[0][0]"}

    def judged(form: str) -> str | None:
        return outside_code_grammar(
            ast.parse(form.format(**fill)),
            items={"a", "b", "c", "m", "r", "g", "z"},
            textareas=(),
            checkboxes=(),
            ranges={"r"},
            cells={"m": 2, "g": 1},
            reserved=sandbox_names(),
            rebound=(),
        )

    assert [form for form in VERIFIED_WRITES if judged(form) is not None] == []
    assert [form for forms in OUTSIDE_WRITES.values() for form in forms if judged(form) is None] == []
    drawn = set().union(*(code_value_case(seed).drawn for seed in range(1000)))
    assert drawn == {*OUTSIDE_WRITES, "init_stop"}


def test_the_oracle_wants_a_finding_for_each_condition_left_out():
    """A gate and a check of one item both left out for an unverified read
    need a finding each: the gate's alone does not report the check."""
    radio = {"control": "Radio", "labels": {1: "one", 2: "two"}}
    item = {"blockId": "b1", "kind": "Question", "input": radio}
    doc = {
        "title": "two conditions left out",
        "codeInit": "v = 0",
        "blocks": [{"id": "b1", "kind": "Group", "title": "B"}],
        "items": [
            {**item, "id": "a", "title": "a", "codeBlock": 'v = "x"'},
            {
                **item,
                "id": VALUE_READER,
                "title": "z",
                "precondition": [{"predicate": "v == 1"}],
                "postcondition": [{"predicate": "v != 1"}],
            },
        ],
    }
    c = Case(-1, doc, {"a": [1, 2], VALUE_READER: [1, 2]})

    class GateFindingOnly(ValidationProcessor):
        def to_issues(self, *, deep: bool = False):
            return [
                issue for issue in super().to_issues(deep=deep) if "has a postcondition that" not in issue["message"]
            ]

    assert unreported(c, ValidationProcessor(QMLState(copy.deepcopy(doc)))) == []
    (missing,) = unreported(c, GateFindingOnly(QMLState(copy.deepcopy(doc))))
    assert "postcondition" in missing


def test_the_loader_and_the_gate_take_every_code_value_case_on_its_shape():
    """Each code-value case loads as a QML document, and the publish gate
    refuses none for its shape (a frozen variable, an undefined name, unsafe
    code): what it refuses, it refuses on a verdict."""
    shape = {"frozen_variable", "undefined_name", "unsafe_code"}
    refused = {}
    for seed in range(min(_CASES, 200)):
        source = qml_source(code_value_case(seed).doc)
        QMLLoader().load_from_string(source)
        found = {issue["type"] for issue in evaluate_publish_gate_content(source).issues} & shape
        if found:
            refused[seed] = sorted(found)
    assert refused == {}

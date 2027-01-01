"""
The five measures of a questionnaire's shape that the QML alone decides.

Tests askalot_qml.core.questionnaire_shape through the publish gate:
- Length adds no two branches one respondent cannot both take, however the
  branch is written, and equals the plain cost of a linear questionnaire
- A condition the model does not hold counts as shown and leaves the length
  inexact; an undecided maximum is the plain sum, never a model's number
- Exclusive branches in two chunks leave a bound that is too high and a longest
  interview found that is right
- A check that rules a branch out lowers what was found, not the bound
- No interview is longer than the bound where a Roster's passes differ, an item
  is asked late, a gate is held in part, or the model admits no world
- Costs: a Comment, free text, a group, a matrix, a Roster and a capped Group
- Tailoring, own words, typed numbers and cross-checks, and the blocks that
  contribute most
- A measure that cannot be taken carries a reason: a withheld or unfinished
  analysis, an analysis that crashed, content that does not load
- Each measure carries the counts and the questions behind it
- Two runs give one report, and measuring changes no verdict of the analysis

These unit tests run the real pipeline over small documents, because the
numbers are read off the analysis and a stand-in for it would test nothing.
"""

from typing import Any

import pytest
import yaml
from askalot_qml.core import questionnaire_shape as shape
from askalot_qml.core.publish_gate import evaluate_publish_gate_content
from askalot_qml.core.qml_loader import QMLLoader
from askalot_qml.core.validation_processor import ValidationProcessor
from askalot_qml.models.qml_state import QMLState
from askalot_qml.z3.item_classifier import ItemClassifier
from askalot_qml.z3.static_builder import StaticBuilder
from z3 import BoolVal

from tests.helpers.soundness_fuzz import Case, explore

pytestmark = [pytest.mark.unit, pytest.mark.z3]

RADIO = {"control": "Radio", "labels": {1: "one", 2: "two", 3: "three"}}
NUMBER = {"control": "Editbox", "min": 0, "max": 10}
TEXT = {"control": "Textarea"}


def item(item_id: str, gate: str | None = None, check: str | None = None, **keys: Any) -> dict[str, Any]:
    """One item, a three-way choice Question unless ``keys`` say otherwise."""
    found: dict[str, Any] = {"id": item_id, "kind": "Question", "title": item_id, "input": RADIO, **keys}
    if found["kind"] == "Comment":
        del found["input"]
    if gate:
        found["precondition"] = [{"predicate": gate}]
    if check:
        found["postcondition"] = [{"predicate": check, "hint": "h"}]
    return found


def block(block_id: str, *items: dict[str, Any], **keys: Any) -> dict[str, Any]:
    return {"id": block_id, "title": f"Block {block_id}", "items": list(items), **keys}


def document(*blocks: dict[str, Any], code_init: str | None = None) -> str:
    body: dict[str, Any] = {"title": "Shape", "blocks": list(blocks)}
    if code_init:
        body["codeInit"] = code_init
    return yaml.safe_dump({"qmlVersion": "2.0", "questionnaire": body})


def processor(qml: str) -> ValidationProcessor:
    return ValidationProcessor(QMLState(QMLLoader().load_from_string(qml)))


def measures(qml: str) -> dict[str, Any]:
    result = evaluate_publish_gate_content(qml)
    assert not [i for i in result.issues if i["type"] == "load_error"], result.issues
    return result.quality_report["measures"]


def length(qml: str) -> tuple[Any, bool, Any]:
    found = measures(qml)["length"]
    return found["value"], found["exact"], found["found"]


def branches(count_a: int, count_b: int, gate_a: str = "s.outcome == 1", gate_b: str = "s.outcome == 2") -> list[Any]:
    return [
        *(item(f"a{i}", gate_a) for i in range(count_a)),
        *(item(f"b{i}", gate_b) for i in range(count_b)),
    ]


class TestLength:
    def test_exclusive_branches_are_not_added_together(self):
        assert length(document(block("b", item("s"), *branches(5, 3)))) == (6, True, 6)

    def test_branches_one_respondent_can_both_take_are_added(self):
        assert length(document(block("b", item("s"), item("t"), *branches(5, 3, gate_b="t.outcome == 2")))) == (10, True, 10)

    @pytest.mark.parametrize(
        ("gate_a", "gate_b"),
        [("v == 1", "v != 1"), ("a_q.outcome is not None", "a_q.outcome is None")],
        ids=["through a variable", "through a skipped question"],
    )
    def test_a_branch_taken_indirectly_is_exclusive_too(self, gate_a, gate_b):
        first = item("s", codeBlock="if s.outcome == 1:\n    v = 1\nelse:\n    v = 2")
        second = item("a_q", "s.outcome == 1", "a_q.outcome is not None")
        qml = document(block("b", first, second, *branches(5, 3, gate_a, gate_b)), code_init="v = 0")
        assert length(qml) == (7, True, 7)

    def test_a_linear_questionnaire_is_as_long_as_it_costs(self):
        assert length(document(block("b", item("a"), item("b", input=TEXT), item("c")))) == (5, True, 5)

    def test_a_condition_the_model_does_not_hold_counts_as_shown(self):
        qml = document(block("b", item("s"), item("a", "str(s.outcome) == '1'"), item("c", "s.outcome == 2")))
        # What was found leaves out the question nothing says the showing of.
        assert length(qml) == (3, False, 2)

    def test_an_undecided_maximum_is_the_plain_sum(self, monkeypatch):
        """A model's number is a lower bound, so it is never the value."""
        monkeypatch.setattr(shape, "CHECK_WORK", 1)
        assert length(document(block("b", item("s"), *branches(5, 3))))[:2] == (9, False)

    def test_nothing_is_solved_where_the_analysis_had_to_stop_by_the_clock(self, monkeypatch):
        """Work counts no seconds there, so the solver could run without end."""
        found = processor(document(block("b", item("s"), *branches(5, 3))))
        found.get_item_classifications()
        found.engine.static_builder.solver_budget._verdicts.gave_up = True
        monkeypatch.setattr(shape, "_solve", lambda *_: pytest.fail("solved"))
        assert found.get_shape_report()["measures"]["length"]["value"] == 9

    def test_branches_in_two_chunks_are_told_apart_by_what_was_found(self, monkeypatch):
        monkeypatch.setattr(shape, "CHUNK_GATES", 1)
        # The shorter branch comes first, which a search part by part takes for good.
        assert length(document(block("b", item("s"), *branches(3, 8)))) == (12, False, 9)

    def test_branches_connected_only_through_code_are_exclusive_too(self):
        """Neither gate reads what the other does."""
        first = item("s", codeBlock="v = s.outcome")
        assert length(document(block("b", first, *branches(5, 3, gate_b="v == 2")), code_init="v = 0")) == (6, True, 6)

    def test_a_check_lowers_what_was_found_and_not_the_bound(self):
        """A respondent can be asked up to the check that stops them."""
        qml = document(block("b", item("s"), item("t", None, "s.outcome != 1"), *branches(5, 3)))
        assert length(qml) == (7, False, 5)

    def test_a_questionnaire_nobody_can_complete_has_no_interview_found(self):
        qml = document(block("b", item("s"), item("t", None, "s.outcome > 5"), item("u", "s.outcome == 1")))
        assert length(qml) == (3, False, None)

    def test_an_item_nobody_is_asked_is_not_counted(self):
        assert length(document(block("b", item("s"), item("x", "s.outcome == 9")))) == (1, True, 1)

    def test_what_each_kind_of_item_costs(self):
        rows = {"rows": ["r1", "r2"], "columns": ["c1", "c2", "c3"]}
        questions = {"questions": ["q1", "q2", "q3", "q4"]}
        assert shape.answer_cost(item("c", kind="Comment")) == 0
        assert shape.answer_cost(item("t", input=TEXT)) == 3
        assert shape.answer_cost(item("m", kind="MatrixQuestion", **rows)) == 6
        assert shape.answer_cost(item("g", kind="QuestionGroup", **questions)) == 4
        assert shape.answer_cost(item("g", kind="QuestionGroup", input=TEXT, **questions)) == 12
        assert shape.answer_cost(item("n", input=NUMBER)) == 1

    def test_a_roster_counts_once_per_label(self):
        labels = {1: "Ann", 2: "Bob", 4: "Cid"}
        who = item("who", input={"control": "Checkbox", "labels": labels})
        roster = block("r", item("p"), item("q", input=TEXT), kind="Roster", iterateOver="who.outcome", labels=labels)
        assert length(document(block("b", who), roster)) == (13, True, 13)

    def household(self, *members: dict[str, Any]) -> str:
        labels = {1: "Ann", 2: "Bob", 4: "Cid"}
        who = item("who", input={"control": "Checkbox", "labels": labels})
        return document(
            block("b", who), block("r", *members, kind="Roster", iterateOver="who.outcome", labels=labels), code_init="t = 0"
        )

    def test_code_in_a_roster_opens_no_question_without_a_condition(self):
        questions = [item(f"q{i}") for i in range(21)]
        assert length(self.household(*questions)) == (64, True, 64)
        questions[0]["codeBlock"] = "t = 1"
        assert length(self.household(*questions)) == (64, True, 64)

    def test_a_roster_check_on_a_value_each_pass_changes_is_not_vouched_for(self):
        """The first pass satisfies it and the second does not."""
        counted = item("q", None, "t < 1", codeBlock="t = t + 1")
        value, exact, found = length(self.household(counted))
        assert (value, exact) == (4, False) and (found or 0) <= 1

    @pytest.mark.parametrize("count", [15, 65])
    def test_blocks_behind_one_answer_each_are_one_exact_problem(self, count):
        """65 gates on one answer: the solver is told that it has one value."""
        first = item("s", input={"control": "Radio", "labels": {n: f"label {n}" for n in range(count)}})
        gated = [block(f"b{n}", *(item(f"q{n}_{k}", f"s.outcome == {n}") for k in range(5))) for n in range(count)]
        assert length(document(block("b", first), *gated)) == (6, True, 6)

    def test_branches_nothing_connects_are_solved_apart(self):
        parts = [
            block(f"b{n}", item(f"s{n}"), *(item(f"q{n}_{k}", f"s{n}.outcome == {k % 3 + 1}") for k in range(7)))
            for n in range(30)
        ]
        assert length(document(*parts)) == (120, True, 120)

    def test_a_capped_group_counts_its_costliest_members(self):
        group = block("g", item("p", input=TEXT), item("q"), item("r", input=TEXT), kind="Group", count=2)
        value, _, found = length(document(block("b", item("s")), group))
        # The interview takes the first two, which cost less than the two costliest.
        assert (value, found) == (7, 5)

    def test_a_capped_group_leaves_out_members_kept_away(self):
        group = block("g", item("p", "s.outcome == 1", input=TEXT), item("q"), item("r"), kind="Group", count=2)
        assert length(document(block("b", item("s"), item("t", "s.outcome == 2", input=TEXT)), group)) == (6, True, 6)


class TestWhatNoTieMayClaim:
    """Shapes where one world cannot hold what one interview does: a tie of the
    wrong item would make the bound less than an interview that exists. Each
    is walked, every answer tried, so the longest interview is not assumed."""

    def longest_and_length(self, qml: str, answers: dict[str, list[Any]]) -> tuple[int, int]:
        loaded = QMLLoader().load_from_string(qml)
        facts = explore(Case(-1, loaded, answers), max_runs=20_000)
        assert facts.exhaustive
        return facts.longest, length(qml)[0]

    def test_a_roster_answers_differently_in_each_pass(self):
        labels = {1: "Ann", 2: "Bob"}
        who = item("who", input={"control": "Checkbox", "labels": labels})
        roster = block("r", item("p"), item("q", "p.outcome == 1"), kind="Roster",
                       iterateOver="who.outcome", labels=labels)
        after = block("c", item("y", "p.outcome == 2", input=TEXT))
        # The first pass takes one branch, and the last answer opens the other.
        longest, value = self.longest_and_length(
            document(block("b", who), roster, after), {"who": [3], "p": [1, 2], "q": [1], "y": ["x"]}
        )
        assert longest == 7 and longest <= value

    def test_an_item_asked_late_was_skipped_before(self):
        """Skipped for the two after it, and asked once the second opened it."""
        unasked = "late.outcome is None"
        qml = document(
            block("b", item("late", "v == 1"), item("r", unasked, input=TEXT), item("w", unasked, codeBlock="v = 1")),
            code_init="v = 0",
        )
        longest, value = self.longest_and_length(qml, {"late": [1], "r": ["x"], "w": [1]})
        assert longest == 5 and longest <= value

    def test_a_gate_the_model_holds_in_part_decides_no_skip(self):
        qml = document(block("b", item("s"), item("x", "str(s.outcome) == '1'"), item("r", "x.outcome is None", input=TEXT)))
        longest, value = self.longest_and_length(qml, {"s": [1, 2], "x": [1], "r": ["x"]})
        assert longest == 4 and longest <= value

    def test_a_world_that_cannot_hold_counts_everything(self, monkeypatch):
        """Every maximum over an impossible world would be nought."""
        monkeypatch.setattr(StaticBuilder, "get_full_base", lambda self: BoolVal(False, self.ctx))
        found = processor(document(block("b", item("s"), *branches(5, 3))))
        monkeypatch.setattr(ItemClassifier, "classify_all_items", lambda _, results: results.update(
            {item_id: {"precondition": {"status": "CONDITIONAL"}} for item_id in found.engine.get_items()}))
        measured = found.get_shape_report()["measures"]["length"]
        assert (measured["value"], measured["exact"], measured["found"]) == (9, False, None)


class TestShares:
    def test_a_linear_questionnaire_is_not_tailored(self):
        found = measures(document(block("b", item("a"), item("b"))))["tailoring"]
        assert found == {
            "value": 0.0, "exact": True, "reason": None, "blocks": [], "count": 0, "of": 2, "examples": [],
        }

    def test_shares_are_of_questions_and_comments_are_none(self):
        found = measures(
            document(
                block("b1", item("s"), item("n", kind="Comment"), item("t", "s.outcome == 1", input=TEXT)),
                block("b2", item("x", "s.outcome == 2", input=NUMBER), item("y", "s.outcome == 2")),
            )
        )
        assert found["tailoring"]["value"] == 75.0
        assert found["tailoring"]["blocks"] == [
            {"id": "b2", "title": "Block b2", "value": 50.0},
            {"id": "b1", "title": "Block b1", "value": 25.0},
        ]
        assert (found["own_words"]["value"], found["typed_numbers"]["value"]) == (25.0, 25.0)

    def tailoring(self, *blocks: dict[str, Any]) -> tuple[Any, bool]:
        found = measures(document(*blocks))["tailoring"]
        return found["value"], found["exact"]

    def test_a_group_member_everyone_or_no_one_gets_is_not_tailored(self):
        """The cap takes the first two, always."""
        assert self.tailoring(block("g", item("p"), item("q"), item("r"), kind="Group", count=2)) == (0.0, True)

    def test_a_group_member_another_s_gate_lets_in_is_tailored(self):
        group = block("g", item("p", "s.outcome == 1"), item("q"), kind="Group", count=1)
        assert self.tailoring(block("b", item("s"), item("t")), group) == (50.0, True)

    def test_a_roster_asked_of_everyone_is_not_tailored(self):
        labels = {1: "Ann", 2: "Bob"}
        who = item("who", input={"control": "Checkbox", "labels": labels})

        def roster(mask: str) -> dict[str, Any]:
            return block("r", item("p"), kind="Roster", iterateOver=mask, labels=labels)

        assert self.tailoring(block("b", who), roster("3")) == (0.0, True)
        assert self.tailoring(block("b", who), roster("who.outcome")) == (50.0, True)

    def test_a_gate_the_model_does_not_hold_leaves_tailoring_open(self):
        assert self.tailoring(block("b", item("s"), item("x", "str(s.outcome) == '1'"))) == (50.0, False)

    def test_at_most_five_blocks_are_named(self):
        found = measures(document(*(block(f"b{i}", *(item(f"q{i}_{k}") for k in range(i + 1))) for i in range(7))))
        assert [entry["id"] for entry in found["length"]["blocks"]] == ["b6", "b5", "b4", "b3", "b2"]

    def test_an_item_left_undecided_is_left_out_of_tailoring(self):
        found = processor(document(block("b", item("s"), item("x", "s.outcome == 1"), item("y", "s.outcome == 2"))))
        found.get_item_classifications()
        found.engine.static_builder.solver_budget.undecided["x"] = ["reachability"]
        tailoring = found.get_shape_report()["measures"]["tailoring"]
        assert (tailoring["value"], tailoring["exact"]) == (50.0, False)


class TestCrossChecks:
    def rate(self, *items: dict[str, Any], **keys: Any) -> float:
        return measures(document(block("b", *items, **keys.pop("on_block", {})), **keys))["cross_checks"]["value"]

    def test_a_check_against_another_answer_counts(self):
        assert self.rate(item("a", input=NUMBER), item("b", None, "b.outcome <= a.outcome", input=NUMBER)) == 50.0

    def test_a_check_against_a_computed_value_counts(self):
        first = item("a", input=NUMBER, codeBlock="half = a.outcome // 2")
        assert self.rate(first, item("b", None, "b.outcome >= half", input=NUMBER), code_init="half = 0") == 50.0

    @pytest.mark.parametrize(
        "check",
        ["b.outcome >= 0 and b.outcome <= 10", "b.outcome > 2", "b.outcome <= limit", "b.outcome + a.outcome >= 0",
         "b.outcome + a.outcome > 50"],
        ids=["repeats the input limits", "one answer alone", "a constant", "always holds", "can never hold"],
    )
    def test_what_compares_no_answers_does_not(self, check):
        # An answer left blank waives a check, so none always holds over one.
        first = item("a", None, "a.outcome is not None", input=NUMBER)
        assert self.rate(first, item("b", None, check, input=NUMBER), code_init="limit = 8") == 0.0

    def several(self, *checks: str) -> dict[str, Any]:
        first = item("a", None, "a.outcome is not None", input=NUMBER)
        second = item("b", input=NUMBER, postcondition=[{"predicate": check, "hint": "h"} for check in checks])
        return measures(document(block("b", first, second)))["cross_checks"]

    def test_each_of_several_checks_is_judged_alone(self):
        found = self.several("b.outcome <= a.outcome", "a.outcome + b.outcome >= 0", "a.outcome + b.outcome > 50")
        assert (found["value"], found["exact"]) == (50.0, True)

    def test_a_check_written_twice_is_one(self):
        assert self.several("b.outcome <= a.outcome", "b.outcome  <=  a.outcome")["value"] == 50.0
        assert self.several("b.outcome <= a.outcome", "b.outcome != a.outcome")["value"] == 100.0

    def test_a_check_of_one_other_answer_compares_nothing(self):
        assert self.several("a.outcome > 3")["value"] == 0.0
        alone = [{"predicate": "a.outcome > 3", "hint": "h"}]
        assert self.rate(item("a", input=NUMBER), item("b", input=NUMBER), on_block={"postcondition": alone}) == 0.0

    def test_a_check_on_a_block_counts_once(self):
        check = [{"predicate": "a.outcome + b.outcome <= 10", "hint": "h"}]
        assert self.rate(item("a", input=NUMBER), item("b", input=NUMBER), on_block={"postcondition": check}) == 50.0


class TestWhatAMeasureIsMadeOf:
    def test_a_share_names_its_counts_and_its_first_questions(self):
        gated = [item(f"q{i}", "s.outcome == 1", input=TEXT, title=f"**Why** {i}?") for i in range(3)]
        found = measures(document(block("b", item("s"), item("n", kind="Comment"), *gated)))
        first = [{"id": "q0", "title": "Why 0?"}, {"id": "q1", "title": "Why 1?"}]
        for name in ("tailoring", "own_words"):
            assert (found[name]["count"], found[name]["of"], found[name]["examples"]) == (3, 4, first)
        assert (found["typed_numbers"]["count"], found["typed_numbers"]["examples"]) == (0, [])

    def test_the_length_names_its_costliest_questions(self):
        grid = item("m", kind="MatrixQuestion", rows=["a", "b"], columns=["c", "d"])
        never = item("x", "s.outcome == 9", input=TEXT)
        found = measures(document(block("b", item("s"), never, item("t", input=TEXT), grid)))["length"]
        assert [entry["id"] for entry in found["examples"]] == ["m", "t"]
        assert (found["count"], found["of"]) == (None, None)

    def test_a_cross_check_is_counted_and_found_at_its_question(self):
        pair = [{"predicate": "a.outcome != c.outcome", "hint": "h"}]
        found = measures(
            document(
                block("b1", item("a"), item("b", None, "b.outcome != a.outcome")),
                block("b2", item("c"), postcondition=pair),
            )
        )["cross_checks"]
        assert (found["count"], found["of"]) == (2, 3)
        assert [entry["id"] for entry in found["examples"]] == ["b", "c"]


class TestNotAvailable:
    QML = document(block("b", item("s"), item("a", "s.outcome == 1")))

    def reasons(self, report: dict[str, Any]) -> dict[str, Any]:
        return {name: found["reason"] for name, found in report["measures"].items() if found["value"] is None}

    def test_a_withheld_analysis_has_no_length_and_no_tailoring(self):
        report = evaluate_publish_gate_content(
            document(block("b", item("a", "s.outcome == 1"), item("s")))
        ).quality_report
        assert self.reasons(report) == dict.fromkeys(("length", "tailoring"), shape.REASON_ORDER_CONFLICT)
        assert report["measures"]["length"]["found"] is None

    def test_an_analysis_cut_short_has_none_either(self):
        found = processor(self.QML)
        found.get_item_classifications()
        found.engine.static_builder.solver_budget._verdicts.out_of_work = True
        assert self.reasons(found.get_shape_report()) == dict.fromkeys(("length", "tailoring"), shape.REASON_CUT_SHORT)

    def test_a_classification_that_failed_has_none_either(self, monkeypatch):
        def fail(*_):
            raise RuntimeError("boom")

        monkeypatch.setattr(ItemClassifier, "classify_all_items", fail)
        report = evaluate_publish_gate_content(self.QML).quality_report
        assert self.reasons(report) == dict.fromkeys(("length", "tailoring"), shape.REASON_CUT_SHORT)

    def test_content_that_does_not_load_says_so_in_every_measure(self):
        result = evaluate_publish_gate_content("questionnaire: [unterminated")
        assert not result.ok
        assert self.reasons(result.quality_report) == dict.fromkeys(shape.REPORT_DIMENSIONS, shape.REASON_NOT_LOADED)
        assert result.quality_report["rules"] == shape.SHAPE_RULES

    def test_a_measurement_that_fails_costs_no_publication(self, monkeypatch):
        def fail(*_, **__):
            raise RuntimeError("boom")

        monkeypatch.setattr(shape, "compute_shape_report", fail)
        result = evaluate_publish_gate_content(self.QML)
        assert result.ok
        assert self.reasons(result.quality_report) == dict.fromkeys(shape.REPORT_DIMENSIONS, shape.REASON_FAILED)

    def test_a_questionnaire_of_comments_has_nothing_to_measure(self):
        report = evaluate_publish_gate_content(document(block("b", item("c", kind="Comment")))).quality_report
        assert report["item_count"] == 1
        assert self.reasons(report) == dict.fromkeys(shape.REPORT_DIMENSIONS, shape.REASON_NO_QUESTIONS)


class TestTheReport:
    QML = document(block("b", item("s"), *branches(4, 2), item("t", None, "t.outcome >= s.outcome")))

    def test_it_names_its_rules_and_holds_the_five_dimensions(self):
        report = evaluate_publish_gate_content(self.QML).quality_report
        assert (report["rules"], report["item_count"]) == ("shape/2", 8)
        assert tuple(report["measures"]) == shape.REPORT_DIMENSIONS == shape.DIMENSIONS[:5]
        keys = {"value", "exact", "reason", "blocks", "count", "of", "examples"}
        assert all(set(found) - {"found"} == keys for found in report["measures"].values())

    def test_two_runs_give_one_report(self):
        first, second = (evaluate_publish_gate_content(self.QML).quality_report for _ in range(2))
        assert first == second

    def test_measuring_first_changes_no_finding_and_spends_none_of_the_analysis(self):
        measured, plain = processor(self.QML), processor(self.QML)
        measured.get_item_classifications()
        budget = measured.engine.static_builder.solver_budget
        before = (budget._verdicts.spent, dict(budget.undecided), budget.cut_short)
        measured.get_shape_report()
        assert (budget._verdicts.spent, dict(budget.undecided), budget.cut_short) == before
        assert measured.to_issues(deep=True) == plain.to_issues(deep=True)

"""
The two dimensions of a questionnaire's shape that need its item inventory.

Tests askalot_qml.inventory.shape:
- Depth is questions per construct over opinions, feelings, evaluations,
  intentions and knowledge; facts and behaviours are left out
- Construct names that differ by case and space are one construct
- Each row of a battery is a question with its own facts
- Focus is the share of questions that name a KPI, and a question without an
  entry serves none
- Depth names the construct with the fewest questions, each wording once, and
  focus the items that name no KPI in any row
- Without an inventory, or with nothing to measure, a reason stands in
  for the number

These unit tests load real QML and write entries through the model's patch, so
the counts run over the shapes production holds.
"""

import pytest
from askalot_qml.core.qml_loader import QMLLoader
from askalot_qml.inventory import apply_patch, depth_measure, empty_inventory, focus_measure
from askalot_qml.inventory.shape import REASON_NO_CONSTRUCTS, REASON_NO_INVENTORY

pytestmark = pytest.mark.unit

_CHOICE = "{control: Radio, labels: {1: Disagree, 2: Agree}}"
QML = QMLLoader().load_from_string(f"""
qmlVersion: "2.0"
questionnaire:
  title: Service study
  blocks:
    - id: b_trust
      title: Trust
      items:
        - {{id: q_intro, kind: Comment, title: Welcome}}
        - {{id: q_trust, kind: QuestionGroup, title: Agree, questions: [One, Two, Three], input: {_CHOICE}}}
    - id: b_rest
      title: The rest
      items:
        - {{id: q_again, kind: Question, title: Again, input: {_CHOICE}}}
        - {{id: q_member, kind: Question, title: Member, input: {_CHOICE}}}
""")


def inventory(*entries: dict):
    patched = apply_patch(empty_inventory(), upsert=list(entries), remove=[], rename=[], qml=QML)
    assert patched.refusals == []
    return patched.inventory


STATED = inventory(
    {"item_id": "q_trust", "construct": "Trust", "kind": "opinion", "kpis": ["K1"],
     "rows": {3: {"construct": " trust ", "kpis": []}}},
    {"item_id": "q_again", "construct": "Return", "kind": "intention"},
    {"item_id": "q_member", "construct": "Membership", "kind": "fact", "kpis": ["K9"]},
)


def test_depth_counts_questions_per_construct():
    found = depth_measure(QML, STATED)
    # Trust has three questions and Return one; membership is a fact.
    assert (found["value"], found["exact"], found["reason"]) == (2.0, True, None)
    assert [(entry["id"], entry["value"]) for entry in found["blocks"]] == [("b_trust", 3), ("b_rest", 1)]
    assert (found["count"], found["of"]) == (4, 2)
    # Return has the fewest questions.
    assert found["smallest"] == 1
    assert found["examples"] == [{"id": "q_again", "title": "Again"}]


def test_focus_is_the_share_of_questions_that_name_a_kpi():
    found = focus_measure(QML, STATED)
    # Two of three statements and the membership question, of five questions.
    assert (found["value"], found["count"], found["of"]) == (60.0, 3, 5)
    # Two rows of the battery name one, so it is no question without a KPI.
    assert found["examples"] == [{"id": "q_again", "title": "Again"}]
    assert found["blocks"] == [
        {"id": "b_trust", "title": "Trust", "value": 40.0},
        {"id": "b_rest", "title": "The rest", "value": 20.0},
    ]


def test_an_item_linked_in_part_is_never_an_example_of_one_without_a_kpi():
    linked = inventory(
        {"item_id": "q_trust", "construct": "Trust", "kind": "opinion", "kpis": ["K1"], "rows": {3: {"kpis": []}}},
        {"item_id": "q_again", "construct": "Return", "kind": "intention", "kpis": ["K1"]},
        {"item_id": "q_member", "construct": "Membership", "kind": "fact", "kpis": ["K9"]},
    )
    assert focus_measure(QML, linked)["examples"] == []


def test_the_smallest_topic_counts_rows_and_says_each_wording_once():
    battery = inventory({"item_id": "q_trust", "construct": "Trust", "kind": "opinion"})
    found = depth_measure(QML, battery)
    assert (found["smallest"], found["examples"]) == (3, [{"id": "q_trust", "title": "Agree"}])

    alike = {**QML, "items": [{**item, "title": "<b>Same</b>"} for item in QML["items"]]}
    pair = inventory(
        {"item_id": "q_again", "construct": "Return", "kind": "intention"},
        {"item_id": "q_member", "construct": "Return", "kind": "intention"},
    )
    found = depth_measure(alike, pair)
    assert (found["smallest"], found["examples"]) == (2, [{"id": "q_again", "title": "Same"}])


@pytest.mark.parametrize("measured", [depth_measure, focus_measure])
def test_without_an_inventory_there_is_a_reason_and_no_number(measured):
    found = measured(QML, None)
    assert found.pop("smallest", None) is None
    assert found == {"value": None, "exact": False, "reason": REASON_NO_INVENTORY, "blocks": [],
                                   "count": None, "of": None, "examples": []}


def test_an_inventory_that_names_no_such_construct():
    empty = inventory({"item_id": "q_member", "construct": "Membership", "kind": "fact"})
    assert depth_measure(QML, empty)["reason"] == REASON_NO_CONSTRUCTS
    assert focus_measure(QML, empty)["value"] == 0.0

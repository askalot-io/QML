"""
Expressions in displayed text: the scanner, the loader's checks and the stamp.

Tests what ``core/display_text.py`` and ``QMLLoader`` do with ``{{…}}``:
- the scanner finds the shortest span that parses (strings and single braces
  inside an expression), refuses an unclosed ``{{``, and leaves single braces
  and a stray ``}}`` as text
- an answer read with no fallback is refused naming the item and the field;
  with an ``or "<literal>"`` fallback it loads (``{{(q.outcome or 0) * 10}}``
  too, ``{{q.outcome * 10 or "x"}}`` not)
- the Roster ``subjectFrom`` exemption holds only for a bare read inside that
  Roster
- an unknown name, a fraction and a sandbox refusal are refused; a
  comprehension's own variable and a codeBlock variable are known names
- a whole QuestionGroup or Range answer is refused, a cell or an end loads
- an expression inside an HTML tag is refused, one between tags loads
- option labels, precondition hints and block titles are not scanned
- every owner with expressions is stamped (field path, expression, span,
  label read, subject read, fallback), one without carries no stamp
- a Comment title holding ``?`` only inside an expression raises no
  ``comment_titled_as_question``

These unit tests load small questionnaires built as dictionaries through the
real loader, so each refusal is the one the publish gate, the editor's
validation route and every walk give.
"""

import copy

import pytest
import yaml
from askalot_qml.core import display_text
from askalot_qml.core.display_text import DisplayTextError, mask, scan
from askalot_qml.core.qml_loader import QMLLoader


def _doc(*, title="Plain", **overrides):
    """A three-block questionnaire: a coded and a text question, a Roster
    with ``subjectFrom: q_name``, and compound answers. ``title`` is the
    last question's title; ``overrides`` replace that item's keys."""
    target = {"id": "q_target", "kind": "Question", "title": title, "input": {"control": "Editbox", "min": 0, "max": 9}}
    target.update(overrides)
    return {
        "qmlVersion": "2.10.0",
        "questionnaire": {
            "title": "T",
            "codeInit": "total = 0",
            "blocks": [
                {
                    "id": "b",
                    "items": [
                        {"id": "q_brand", "kind": "Question", "title": "Brand", "input": {"control": "Textarea"}},
                        {
                            "id": "q_act",
                            "kind": "Question",
                            "title": "Activity",
                            "input": {"control": "Radio", "labels": {1: "Working", 3: "Retired"}},
                            "codeBlock": "score = 1",
                        },
                        {
                            "id": "g",
                            "kind": "QuestionGroup",
                            "title": "Group",
                            "questions": ["a", "b"],
                            "input": {"control": "Editbox", "min": 0, "max": 9},
                        },
                        {
                            "id": "r",
                            "kind": "Question",
                            "title": "Range",
                            "input": {"control": "Range", "min": 0, "max": 9},
                        },
                    ],
                },
                {
                    "id": "people",
                    "kind": "Roster",
                    "iterateOver": "3",
                    "labels": {1: "Person 1", 2: "Person 2"},
                    "subjectFrom": "q_name",
                    "items": [
                        {"id": "q_name", "kind": "Question", "title": "Name", "input": {"control": "Textarea"}},
                        {"id": "q_age", "kind": "Question", "title": "Age", "input": {"control": "Editbox", "min": 0, "max": 120}},
                    ],
                },
                {"id": "last", "items": [target]},
            ],
        },
    }


def _load(document):
    return QMLLoader().load_from_string(yaml.safe_dump(document, allow_unicode=True))


def _item(loaded, item_id):
    return next(item for item in loaded["items"] if item["id"] == item_id)


def _refused(document) -> str:
    with pytest.raises(ValueError) as caught:
        _load(document)
    return str(caught.value)


@pytest.mark.unit
class TestTheScanner:
    def test_the_shortest_span_that_parses_closes_an_expression(self):
        text = 'A {{"}}" if x else y}} and {{ {1: 2}[1] }} end'
        found = scan(text)
        assert [e.source for e in found] == ['"}}" if x else y', "{1: 2}[1]"]
        assert text[found[0].start : found[0].end] == '{{"}}" if x else y}}'

    def test_single_braces_and_a_stray_close_are_text(self):
        assert scan("In your main job {do/did} you }} rest") == []

    def test_an_unclosed_opener_is_refused(self):
        with pytest.raises(DisplayTextError, match="never closed"):
            scan("How old is {{q_name.outcome")
        with pytest.raises(DisplayTextError, match="not one Python expression"):
            scan("How old is {{ q_name. }}")

    def test_mask_hides_the_expression(self):
        assert mask('Name {{q.outcome or "?"}} now') == "Name … now"


@pytest.mark.unit
class TestTheFallbackRule:
    def test_a_read_without_fallback_is_refused_naming_item_and_field(self):
        """Covers AE3."""
        message = _refused(_doc(title="You said {{q_brand.outcome}}."))
        assert "the title of 'q_target'" in message
        assert "q_brand.outcome" in message and "fallback" in message

    def test_a_read_with_fallback_loads(self):
        """Covers AE3."""
        _load(_doc(title='You said {{q_brand.outcome or "nothing"}}.'))

    def test_the_fallback_must_cover_the_read_itself(self):
        _load(_doc(title="{{(q_act.outcome or 0) * 10}}"))
        assert "q_act.outcome" in _refused(_doc(title='{{q_act.outcome * 10 or "x"}}'))

    def test_a_blank_fallback_is_no_fallback(self):
        _refused(_doc(title='{{q_brand.outcome or ""}}'))
        _refused(_doc(title="{{q_brand.outcome or None}}"))

    def test_a_variable_needs_no_fallback(self):
        _load(_doc(title="Score {{score}} of {{total}}"))

    def test_the_subject_read_is_exempt_only_inside_its_roster(self):
        """Covers AE4."""
        document = _doc()
        roster = document["questionnaire"]["blocks"][1]
        roster["items"][1]["title"] = "How old is {{q_name.outcome}}?"
        loaded = _load(document)
        [field] = _item(loaded, "q_age")["_text_expressions"]
        assert field["expressions"][0]["subject_read"] is True

        no_subject = copy.deepcopy(document)
        del no_subject["questionnaire"]["blocks"][1]["subjectFrom"]
        assert "the title of 'q_age'" in _refused(no_subject)

        assert "the title of 'q_target'" in _refused(_doc(title="How old is {{q_name.outcome}}?"))

    def test_the_exemption_is_for_the_bare_read_only(self):
        document = _doc()
        document["questionnaire"]["blocks"][1]["items"][1]["title"] = "{{q_name.outcome + '!'}}"
        _refused(document)


@pytest.mark.unit
class TestNamesAndTheSandbox:
    def test_an_unknown_name_is_refused(self):
        assert "'q_nope'" in _refused(_doc(title='{{q_nope.outcome or "x"}}'))

    def test_a_comprehension_variable_is_local(self):
        _load(_doc(title="{{sum(k for k in [1, 2])}}"))

    def test_a_fraction_is_refused_with_the_whole_number_message(self):
        message = _refused(_doc(title="{{(q_act.outcome or 1) / 2}}"))
        assert "QML arithmetic is whole numbers" in message
        assert "the expression in the title of 'q_target'" in message

    def test_the_sandbox_refusal_is_given(self):
        message = _refused(_doc(title='{{__import__("os") or "x"}}'))
        assert "refused by the sandbox" in message and "__import__" in message

    def test_an_impure_expression_is_refused(self):
        assert "must not change an answer" in _refused(_doc(title='{{q_brand.outcome.clear() or "x"}}'))

    def test_an_unclosed_opener_is_refused_by_the_loader(self):
        assert "the title of 'q_target'" in _refused(_doc(title="How old is {{q_name.outcome"))

    def test_single_braces_load_as_text(self):
        loaded = _load(_doc(title="In your main job {do/did} you }}"))
        assert "_text_expressions" not in _item(loaded, "q_target")


@pytest.mark.unit
class TestWholeAnswers:
    def test_a_whole_group_or_range_answer_is_refused(self):
        assert "whole answer of 'g'" in _refused(_doc(title='{{g.outcome or "x"}}'))
        assert "whole answer of 'r'" in _refused(_doc(title='{{r.outcome or "x"}}'))
        assert "itself as a value" in _refused(_doc(title='{{q_brand or "x"}}'))

    def test_a_cell_or_an_end_loads(self):
        _load(_doc(title='{{g.outcome[0] or "x"}} {{r.outcome.low or "?"}}'))


@pytest.mark.unit
class TestHtmlPosition:
    def test_an_expression_inside_a_tag_is_refused(self):
        assert "inside an HTML tag" in _refused(_doc(title='<a href="{{q_brand.outcome or "x"}}">link</a>'))

    def test_an_expression_between_tags_loads(self):
        _load(_doc(title='<b>{{q_brand.outcome or "x"}}</b> is 3 < 5'))

    def test_a_plain_text_field_is_not_judged_as_html(self):
        _load(_doc(input={"control": "Editbox", "min": 0, "max": 9, "left": '<{{q_brand.outcome or "x"}}'}))


@pytest.mark.unit
class TestFieldsNotScanned:
    def test_option_labels_precondition_hints_and_block_titles_stay_text(self):
        """Covers AE8 (option labels shown literally in this version)."""
        document = _doc(
            input={"control": "Radio", "labels": {1: "Same as {{q_partner.outcome}}"}},
            precondition=[{"predicate": "True", "hint": "{{q_nope.outcome"}],
        )
        document["questionnaire"]["blocks"][2]["title"] = "{{q_nope.outcome}}"
        loaded = _load(document)
        assert "_text_expressions" not in _item(loaded, "q_target")


@pytest.mark.unit
class TestTheStamp:
    def test_each_field_is_stamped_with_its_expressions(self):
        document = _doc(
            title='You said {{q_act.outcome or "nothing"}}.',
            kind="QuestionGroup",
            questions=["plain", 'For {{q_brand.outcome or "it"}}'],
            postcondition=[{"predicate": "True", "hint": "Score {{score}}"}],
        )
        document["questionnaire"]["blocks"][1]["postcondition"] = [
            {"predicate": "True", "hint": "{{q_name.outcome}} would have started before age 15. Please check."}
        ]
        loaded = _load(document)
        title, caption, hint = _item(loaded, "q_target")["_text_expressions"]
        assert title == {
            "field": ["title"],
            "expressions": [
                {
                    "expression": 'q_act.outcome or "nothing"',
                    "start": 9,
                    "end": 39,
                    "label_of": "q_act",
                    "subject_read": False,
                    "fallback": "nothing",
                }
            ],
        }
        assert caption["field"] == ["questions", 1] and caption["expressions"][0]["label_of"] is None
        assert hint["field"] == ["postcondition", 0, "hint"] and hint["expressions"][0]["fallback"] is None
        [block_hint] = next(b for b in loaded["blocks"] if b["id"] == "people")["_text_expressions"]
        assert block_hint["expressions"][0]["subject_read"] is True
        assert "_text_expressions" not in _item(loaded, "q_brand")

    def test_a_computed_read_of_a_coded_answer_is_no_label_read(self):
        loaded = _load(_doc(title="{{(q_act.outcome or 0) * 10}}"))
        [field] = _item(loaded, "q_target")["_text_expressions"]
        assert field["expressions"][0]["label_of"] is None



@pytest.mark.unit
class TestReviewedEdges:
    """Edges a cross-model review found: what reaches the server's output, a
    tag a quoted ``>`` hides, a slice shown as one cell, and a forged stamp."""

    def test_print_is_refused(self):
        assert "print" in _refused(_doc(title='{{print(q_brand.outcome) or "x"}}'))

    def test_a_quoted_greater_than_does_not_close_the_tag(self):
        assert "inside an HTML tag" in _refused(_doc(title='<a title="1 > 0" href="{{q_brand.outcome or 0}}">x</a>'))
        _load(_doc(title='a > b {{q_brand.outcome or "x"}}'))

    def test_a_slice_of_a_group_answer_is_refused(self):
        assert "slice" in _refused(_doc(title='{{g.outcome[0:2] or "x"}}'))

    def test_a_stamp_written_into_the_document_is_refused(self):
        """The stamp is the loader's alone: the closed Item schema refuses one
        an author writes, so no expression runs that no judge has seen."""
        forged = [{"field": ["title"], "expressions": [{"expression": "q_brand.outcome", "start": 0, "end": 0}]}]
        with pytest.raises(Exception, match="_text_expressions"):
            _load(_doc(title="Plain", _text_expressions=forged))

    def test_a_respaced_expression_in_a_translated_title_is_filled(self):
        """The translation check accepts re-spacing inside ``{{…}}``, so the
        fill matches the same way and never shows the expression raw."""
        item = copy.deepcopy(_item(_load(_doc(title='Hi {{q_brand.outcome or "x"}}')), "q_target"))
        item["title"] = 'Szia {{q_brand.outcome  or "x"}}'
        faults = display_text.fill(
            item, evaluate=lambda source: "Acme", labels_of=lambda item_id: (None, {}), subject_label=lambda: None
        )
        assert faults == [] and item["title"] == "Szia Acme"

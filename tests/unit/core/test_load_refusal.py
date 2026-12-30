"""
What an author is told when a questionnaire does not load.

Tests ``askalot_qml.core.load_refusal`` and its use by the publish gate:
- a YAML fault names the problem and its line, and quotes none of the document
- a control character is named with its line and column, and a quote or bracket
  left open with the place it opens
- a value its tag cannot hold is a YAML fault with a place, and is not quoted
- a schema fault names the path; the loader's own ``StatedValueError`` keeps its sentence
- any other error has no author sentence, a ``ValueError`` that does not say it is a
  refusal included
- the publish gate refuses in all these cases, and an error nobody worded, in the
  load or in the analysis, is only logged

These unit tests load real broken documents through the real loader, so the
exceptions are the ones production meets.
"""

import logging
from unittest.mock import patch

import pytest
from askalot_qml.core.load_refusal import load_refusal
from askalot_qml.core.publish_gate import evaluate_publish_gate_content
from askalot_qml.core.qml_loader import QMLLoader

_MARKER = "marker: relation users at db-host 6432"
_VALID = """qmlVersion: "2.8.0"
questionnaire:
  title: T
  blocks:
    - id: b
      items:
        - id: q1
          kind: Comment
          title: Hello
"""


def _refusal(content: str) -> str | None:
    with pytest.raises(Exception) as raised:
        QMLLoader().load_from_string(content)
    return load_refusal(raised.value)


@pytest.mark.unit
class TestLoadRefusal:
    def test_a_yaml_fault_names_the_line_and_quotes_nothing(self):
        said = _refusal("questionnaire:\n  title: *private_name\n")
        assert said.startswith("the text is not YAML: ")
        assert "line 2" in said
        assert "private_name" not in said

    def test_a_control_character_names_its_line(self):
        said = _refusal("qmlVersion: '2.0'\nquestionnaire:\n  title: \x07private\n")
        assert said == (
            "the text is not YAML: unacceptable character #x0007: special characters are not allowed (line 3, column 10)"
        )

    @pytest.mark.parametrize(
        ("opened", "kind"), [('"private', "quote"), ("'private", "quote"), ("[private, b", "bracket"), ("{a: private", "bracket")]
    )
    def test_a_quote_or_bracket_left_open_names_where_it_opens(self, opened, kind):
        said = _refusal(f"questionnaire:\n  title: {opened}\n  codeInit: x\n  blocks: []\n")
        assert said.endswith(f"; the {kind} it stands in opens at line 2, column 10")
        assert "private" not in said

    @pytest.mark.parametrize(
        ("value", "kind"),
        [("!!int private", "int"), ("2026-13-45", "timestamp"), ("!!bool private", "bool"), ("!!timestamp private", "timestamp")],
    )
    def test_a_value_its_tag_cannot_hold_names_the_line_and_quotes_nothing(self, value, kind):
        said = _refusal(f"qmlVersion: '2.0'\nquestionnaire: {value}\n")
        assert said == f"the text is not YAML: this value cannot be read as {kind} (line 2, column 16)"

    def test_a_schema_fault_names_the_path(self):
        assert "the QML schema refuses it at 'questionnaire" in _refusal(_VALID.replace("blocks", "blocs"))

    def test_the_loaders_own_sentence_is_kept(self):
        said = _refusal(_VALID.replace('"2.8.0"', '"two"'))
        assert said.startswith("Malformed qmlVersion 'two'"), said

    def test_any_other_error_has_no_sentence(self):
        assert load_refusal(RuntimeError(_MARKER)) is None

    def test_a_librarys_kind_of_value_error_has_no_sentence(self):
        with pytest.raises(UnicodeDecodeError) as raised:
            b"\xff".decode("utf-8")
        assert load_refusal(raised.value) is None
        assert load_refusal(ValueError("invalid literal for int(): 'private'")) is None


@pytest.mark.unit
class TestThePublishGateAnswersNoExceptionText:
    @pytest.mark.parametrize(
        ("broken", "issue_type"),
        [
            ("askalot_qml.core.publish_gate.QMLLoader.load_from_string", "load_error"),
            ("askalot_qml.core.publish_gate.ValidationProcessor", "validation_error"),
        ],
    )
    def test_the_verdict_refuses_and_only_the_log_holds_it(self, caplog, broken, issue_type):
        with patch(broken, side_effect=RuntimeError(_MARKER)):
            verdict = evaluate_publish_gate_content(_VALID, logger=logging.getLogger("gate-test"))
        assert not verdict.ok
        assert issue_type in str(verdict)
        assert _MARKER not in str(verdict)
        assert _MARKER in caplog.text

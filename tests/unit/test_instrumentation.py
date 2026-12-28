"""
The engine is timed by whoever runs it, and by nobody when no one asks.

Tests askalot_qml.instrumentation:
- with nothing installed a validation finishes, logs nothing about timing, and a
  block passes its exception through
- an installed implementation receives every block and span with its name and
  tags, whether the engine module was imported before the install or after
- the same implementation may be installed again; a second, different one is
  refused and leaves the first in place

These unit tests restore the process's own implementation afterwards, because
the seam holds one per process.
"""

import logging
from contextlib import contextmanager

import pytest
from askalot_qml import instrumentation
from askalot_qml.core import QMLLoader, ValidationProcessor
from askalot_qml.models import QMLState

pytestmark = pytest.mark.unit

_QML = """
qmlVersion: "2.0"
questionnaire:
  title: Timed
  blocks:
    - id: main
      kind: Group
      items:
        - id: q1
          kind: Question
          title: Do you smoke?
          input: {control: Radio, labels: {1: "Yes", 2: "No"}}
        - id: q2
          kind: Question
          title: How many a day?
          precondition:
            - predicate: q1.outcome == 1
          input: {control: Editbox, min: 0, max: 100}
"""


def _classify() -> dict:
    return ValidationProcessor(QMLState(QMLLoader().load_from_string(_QML))).get_item_classifications()


@pytest.fixture(autouse=True)
def nothing_installed(monkeypatch):
    monkeypatch.setattr(instrumentation, "_installed", None)


def _recorder(seen: list):
    @contextmanager
    def timer(name, tags=None):
        seen.append((name, tags))
        yield

    return timer


class TestWithNothingInstalled:
    def test_a_validation_finishes_and_says_nothing_about_timing(self, caplog):
        with caplog.at_level(logging.DEBUG):
            classifications = _classify()
        assert classifications["q2"]["precondition"]["status"] == "CONDITIONAL"
        assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == []
        assert "instrumentation" not in caplog.text

    @pytest.mark.parametrize("timer", [instrumentation.profile_block, instrumentation.create_span])
    def test_a_block_passes_its_exception_through(self, timer):
        with pytest.raises(ZeroDivisionError), timer("name", {"item_id": "q1"}):
            raise ZeroDivisionError


class TestInstalled:
    def test_the_engine_reports_its_blocks_and_spans(self):
        blocks, spans = [], []
        instrumentation.install(profile_block=_recorder(blocks), create_span=_recorder(spans))
        _classify()
        assert ("z3_classify_item", {"item_id": "q2"}) in blocks
        assert spans == [("qml.z3_validation", {"item_count": 2})]

    def test_the_same_implementation_again_changes_nothing(self):
        block, span = _recorder([]), _recorder([])
        instrumentation.install(profile_block=block, create_span=span)
        instrumentation.install(profile_block=block, create_span=span)

    def test_a_second_implementation_is_refused_and_the_first_stays(self):
        seen, ignored = [], []
        block, span = _recorder(seen), _recorder([])
        instrumentation.install(profile_block=block, create_span=span)
        with pytest.raises(RuntimeError, match="already installed"):
            instrumentation.install(profile_block=_recorder(ignored), create_span=span)
        with instrumentation.profile_block("still_the_first"):
            pass
        assert seen == [("still_the_first", None)] and ignored == []

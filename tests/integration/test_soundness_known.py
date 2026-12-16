"""
Known soundness violations stay pinned to their issues until they are fixed.

Tests the documents under ``tests/fixtures/soundness_known/``:
- each pinned questionnaire still shows the violation its issue describes,
  when every answer combination is walked through the runtime
- a pinned questionnaire whose violation is gone fails, naming the issue to
  close and the fixture to delete
- every fixture carries an issue number, a title, the violation text, the
  answers the oracle tries and the questionnaire, and is walked to the end
- a fixture with a Roster or a capped Group is read through the loader

These integration tests walk the real runtime (``FlowProcessor``) and run the
real validator, so a pin is a fact about the product: it documents a defect
the soundness fuzzer would otherwise report on every run, and it turns the
day the defect is fixed into a failing test instead of a stale note.
"""

import logging
from pathlib import Path

import pytest
import yaml

from tests.helpers.soundness_fuzz import Case, _loaded, explore, violations

_KNOWN = Path(__file__).resolve().parent.parent / "fixtures" / "soundness_known"
_FIXTURES = sorted(_KNOWN.glob("*.yaml"))


def _reported(fixture: dict) -> list[str]:
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        doc = fixture["doc"]
        # A Roster or a capped Group walks as one only once the loader has
        # stamped its items.
        if any(block.get("kind") == "Roster" or "count" in block for block in doc["blocks"]):
            doc = _loaded(doc)
        c = Case(-1, doc, fixture["answers"])
        facts = explore(c)
        assert facts.exhaustive, "a pinned questionnaire must be walked to the end"
        return violations(c, facts)
    finally:
        logging.disable(previous)


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize("path", _FIXTURES, ids=lambda path: path.stem)
def test_a_pinned_violation_is_still_reported(path):
    """The fixture's violation is reported; when it is not, the defect is
    fixed and the fixture goes."""
    fixture = yaml.safe_load(path.read_text())
    assert set(fixture) == {"issue", "title", "violation", "answers", "doc"}
    assert str(fixture["issue"]) == path.stem
    assert fixture["violation"] in _reported(fixture), (
        f"#{fixture['issue']} no longer reproduces: delete {path.name} and close the issue in the PR that fixed it"
    )

"""
Every exact CONDITIONAL gate has a walk that shows the item and one that skips it.

Tests the validator's gates against the runtime by witness replay
(``tests/helpers/witness_replay.py``):
- over the questionnaires of ``tests/fixtures/`` and ``tests/fixtures/b390/``
  that load and carry no author code: no witness shows an item its gate's
  negation was meant to skip, or the reverse

These integration tests ask Z3 for a model of each gate and of its negation
and drive ``FlowProcessor`` with the decoded answers, because the soundness
fuzzer walks only questionnaires it draws: this holds the same agreement on
written ones, whose answer spaces are too large to enumerate. They run in CI's
``qml_fuzz`` unit (the ``fuzz`` marker). Askalot replays its template library
the same way, outside this suite.
"""

from collections import Counter
from pathlib import Path

import pytest
from askalot_qml.core.qml_loader import QMLLoader

from tests.helpers.witness_replay import MISMATCH, NOT_DRIVABLE, REALIZED, replay_gates

pytestmark = [pytest.mark.fuzz, pytest.mark.integration, pytest.mark.z3]

_FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def _replays(paths: list[Path]) -> tuple[Counter, list[str], int]:
    """The outcome counts over ``paths``, each mismatch described, and how
    many questionnaires loaded."""
    outcomes: Counter = Counter()
    mismatches: list[str] = []
    loaded = 0
    for path in paths:
        try:
            doc = QMLLoader().load_from_string(path.read_text(encoding="utf-8"))
        except Exception:
            # A fixture that is meant not to load holds no gate to replay.
            continue
        loaded += 1
        for replay in replay_gates(doc):
            outcomes[replay.outcome] += 1
            if replay.outcome == MISMATCH:
                verb = "shown" if replay.want else "skipped"
                mismatches.append(f"{path.name}: {replay.item_id} was to be {verb}; given {list(replay.answers)[-4:]}")
    return outcomes, mismatches, loaded


class TestEveryConditionalGateHasAWalk:
    def test_on_the_fixture_questionnaires(self):
        """slow: solves and walks every gate of about forty fixtures."""
        paths = sorted(_FIXTURES.glob("*.qml")) + sorted((_FIXTURES / "b390").glob("*.qml"))

        outcomes, mismatches, loaded = _replays(paths)

        assert mismatches == []
        assert loaded >= 30 and outcomes[REALIZED] >= 30, (loaded, outcomes)
        assert outcomes[NOT_DRIVABLE] <= 8, outcomes

"""
Every exact CONDITIONAL gate has a walk that shows the item and one that skips it.

Tests the validator's gates against the runtime by witness replay
(``tests/helpers/witness_replay.py``):
- over the questionnaires of ``tests/fixtures/`` and ``tests/fixtures/b390/``
  that load and carry no author code: no witness shows an item its gate's
  negation was meant to skip, or the reverse
- over the template library (``content/templates/``, found by walking up from
  this file) when it is present: the same on every template, every gate
  called CONDITIONAL has a model of each polarity, every template loads, and the share of
  witnesses the runtime stops before the item stays at or under the
  recorded bound
- with the library absent (the public mirror ships ``tests/`` without it),
  the library half is skipped and says why

These integration tests ask Z3 for a model of each gate and of its negation
and drive ``FlowProcessor`` with the decoded answers, because the soundness
fuzzer walks only questionnaires it draws: this holds the same agreement on
the 836 real ones, whose answer spaces are far too large to enumerate. They
run in CI's ``qml_fuzz`` unit (the ``fuzz`` marker).
"""

from collections import Counter
from pathlib import Path

import pytest
from askalot_qml.core.qml_loader import QMLLoader

from tests.helpers.witness_replay import MISMATCH, NO_MODEL, NOT_DRIVABLE, REALIZED, replay_gates

pytestmark = [pytest.mark.fuzz, pytest.mark.integration, pytest.mark.z3]

_FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"

#: The share of library witnesses the runtime may stop before the item (an
#: answer of the model refused by an earlier check). Measured 5.9% (233 of
#: 3,924) on 2026-12-12; a rise means the witness formula and the runtime
#: drifted apart, a fall is recorded here.
NOT_DRIVABLE_BOUND = 0.07


def _library() -> Path | None:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "content" / "templates"
        if candidate.is_dir():
            return candidate
    return None


def _replays(paths: list[Path], must_load: bool) -> tuple[Counter, list[str], int]:
    """The outcome counts over ``paths``, each mismatch described, and how
    many questionnaires loaded. ``must_load``: a questionnaire that does not
    load fails the run instead of being left out (the library's all load)."""
    outcomes: Counter = Counter()
    mismatches: list[str] = []
    loaded = 0
    for path in paths:
        try:
            doc = QMLLoader().load_from_string(path.read_text(encoding="utf-8"))
        except Exception:
            if must_load:
                raise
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

        outcomes, mismatches, loaded = _replays(paths, must_load=False)

        assert mismatches == []
        assert loaded >= 30 and outcomes[REALIZED] >= 30, (loaded, outcomes)
        assert outcomes[NOT_DRIVABLE] <= 8, outcomes

    def test_on_the_template_library(self):
        """slow: solves and walks every gate of the 836 library templates."""
        library = _library()
        if library is None:
            pytest.skip("no content/templates above this file: the template library is not part of this checkout")

        outcomes, mismatches, loaded = _replays(sorted(library.rglob("*.qml")), must_load=True)

        total = sum(outcomes.values())
        assert mismatches == []
        assert outcomes[NO_MODEL] == 0, outcomes
        assert loaded >= 800 and total >= 3500, (loaded, total)
        assert outcomes[NOT_DRIVABLE] / total <= NOT_DRIVABLE_BOUND, outcomes

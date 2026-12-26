#!/usr/bin/env python3
"""Integration tests for MatrixQuestion runtime postcondition enforcement.

Covers the three matrix constraint patterns documented in the Designer skill
``qml-syntax/matrix-constraint-patterns.md``:

1. Matrix Symmetry — ``S[j][k] == S[k][j]`` for j < k (factor-relationship
   matrix).
2. Fixed-Sum Allocation — each row sums to a fixed total (quarterly budget).
3. Ranking / Distinctness — each row is a permutation of ``[1..k]`` (product
   attribute ranks).

For each pattern the test submits:

- a valid matrix outcome → ``FlowProcessor.process_item`` returns
  ``{'success': True, ...}``.
- a matrix that violates the constraint → ``process_item`` returns
  ``{'success': False, 'message': <hint>}``.

``TestDeclaredListLengthsRuntime`` (#1782) checks that ``len(m.rows)``,
``len(m.columns)`` and ``len(qg.questions)`` evaluate at runtime to the bounds
the static builder unrolls, through ``FlowProcessor`` and ``ItemClassifier``.

These tests exercise the runtime path. The interview evaluates a fold as the
cell-by-cell rule it unfolds to (``predicate_ast.parse_condition``, #3004), the
tree the validator proves; ``test_matrix_static_gap.py`` covers that side.
``TestAFoldIsEvaluatedAsItsCells`` holds where the two readings would differ: a
row the answer breaks refuses it although a later row has an empty cell.

Reference:
- ``shared/modules/askalot_ai/askalot_ai/plugin/skills/qml-syntax/matrix-constraint-patterns.md``
- ``shared/modules/askalot_qml/askalot_qml/core/python_runner.py``
  (safe_builtins expose ``all``, ``any``, ``sum``, ``len``, ``set``,
  ``range``, ``map``, ``filter``, ``sorted``, ``list``, …).
- ``shared/modules/askalot_qml/askalot_qml/models/item_proxy.py``
  (``_set_matrix_outcome`` validates ``List[List[Any]]`` shape against
  ``rows`` / ``columns``).
"""

from pathlib import Path

import pytest
from askalot_qml.core.flow_processor import FlowProcessor
from askalot_qml.core.qml_loader import QMLLoader
from askalot_qml.models.qml_state import SOURCE_RESPONDENT, QMLState

FIXTURES_DIR = Path(__file__).parent.parent / "fixtures"


def load_qml_fixture(filename: str) -> QMLState:
    loader = QMLLoader(schema_path=None)
    data = loader.load_from_path(str(FIXTURES_DIR / filename))
    return QMLState(data)


@pytest.mark.integration
@pytest.mark.flow
class TestMatrixSymmetryRuntime:
    """Pattern 1 — symmetric relationship matrix (S[j][k] == S[k][j])."""

    FIXTURE = "matrix_symmetry.qml"
    ITEM_ID = "factor_relationships"

    def test_symmetric_matrix_accepted(self):
        """A fully symmetric 4x4 matrix passes the symmetry postcondition."""
        state = load_qml_fixture(self.FIXTURE)
        processor = FlowProcessor(state)
        processor.get_current_item(state)

        symmetric = [
            [10, 7, 3, 5],
            [7, 10, 6, 4],
            [3, 6, 10, 8],
            [5, 4, 8, 10],
        ]
        result = processor.process_item(state, self.ITEM_ID, symmetric, source=SOURCE_RESPONDENT)
        assert result["success"] is True, result

    def test_asymmetric_matrix_rejected_with_hint(self):
        """An asymmetric entry (S[0][1] != S[1][0]) is rejected with the hint."""
        state = load_qml_fixture(self.FIXTURE)
        processor = FlowProcessor(state)
        processor.get_current_item(state)

        asymmetric = [
            [10, 7, 3, 5],
            [2, 10, 6, 4],  # [1][0] = 2, but [0][1] = 7 → violates symmetry
            [3, 6, 10, 8],
            [5, 4, 8, 10],
        ]
        result = processor.process_item(state, self.ITEM_ID, asymmetric, source=SOURCE_RESPONDENT)
        assert result["success"] is False
        assert "relationship" in result["message"].lower()


@pytest.mark.integration
@pytest.mark.flow
class TestMatrixFixedSumRuntime:
    """Pattern 2 — each row sums to a fixed total (100)."""

    FIXTURE = "matrix_fixed_sum.qml"
    ITEM_ID = "quarterly_budget"

    def test_each_row_sums_to_100_accepted(self):
        """Every row summing to exactly 100 passes the fixed-sum postcondition."""
        state = load_qml_fixture(self.FIXTURE)
        processor = FlowProcessor(state)
        processor.get_current_item(state)

        budget = [
            [40, 20, 30, 10],
            [25, 25, 25, 25],
            [50, 10, 30, 10],
            [10, 40, 40, 10],
        ]
        result = processor.process_item(state, self.ITEM_ID, budget, source=SOURCE_RESPONDENT)
        assert result["success"] is True, result

    def test_row_sum_not_100_rejected_with_hint(self):
        """A row that doesn't sum to 100 is rejected with the hint."""
        state = load_qml_fixture(self.FIXTURE)
        processor = FlowProcessor(state)
        processor.get_current_item(state)

        bad_budget = [
            [40, 20, 30, 10],  # sum = 100 ✓
            [25, 25, 25, 20],  # sum = 95 ✗
            [50, 10, 30, 10],  # sum = 100 ✓
            [10, 40, 40, 10],  # sum = 100 ✓
        ]
        result = processor.process_item(state, self.ITEM_ID, bad_budget, source=SOURCE_RESPONDENT)
        assert result["success"] is False
        assert "sum" in result["message"].lower()


@pytest.mark.integration
@pytest.mark.flow
class TestMatrixRankingRuntime:
    """Pattern 3 — each row is a permutation of [1..n] (no duplicate ranks)."""

    FIXTURE = "matrix_ranking.qml"
    ITEM_ID = "product_attribute_ranks"

    def test_each_row_a_permutation_accepted(self):
        """Rows that are valid permutations of [1..4] pass the distinctness check."""
        state = load_qml_fixture(self.FIXTURE)
        processor = FlowProcessor(state)
        processor.get_current_item(state)

        ranks = [
            [1, 2, 3, 4],
            [4, 3, 2, 1],
            [2, 4, 1, 3],
        ]
        result = processor.process_item(state, self.ITEM_ID, ranks, source=SOURCE_RESPONDENT)
        assert result["success"] is True, result

    def test_duplicate_rank_rejected_with_hint(self):
        """A row with duplicate ranks (tie) is rejected with the hint."""
        state = load_qml_fixture(self.FIXTURE)
        processor = FlowProcessor(state)
        processor.get_current_item(state)

        ranks = [
            [1, 2, 3, 4],
            [1, 1, 2, 2],  # duplicates — set has size 2, not 4
            [2, 4, 1, 3],
        ]
        result = processor.process_item(state, self.ITEM_ID, ranks, source=SOURCE_RESPONDENT)
        assert result["success"] is False
        assert "rank" in result["message"].lower() or "once" in result["message"].lower()


@pytest.mark.integration
@pytest.mark.flow
class TestAFoldIsEvaluatedAsItsCells:
    """``all([A, B])`` in Python evaluates B although A is false, so an empty
    cell read by B made the whole check raise, and a check that raises is
    waived. Unfolded to ``A and B``, the row A already refuses the answer."""

    def test_a_broken_row_refuses_although_a_later_row_is_not_filled_in(self):
        state = load_qml_fixture("matrix_fixed_sum.qml")
        processor = FlowProcessor(state)
        processor.get_current_item(state)

        answer = [[40, 20, 30, 20], [25, 25, 25, None], [50, 10, 30, 10], [10, 40, 40, 10]]
        result = processor.process_item(state, "quarterly_budget", answer, source=SOURCE_RESPONDENT)
        assert result["success"] is False, result
        assert "sum" in result["message"].lower()

    def test_an_empty_cell_counts_as_a_value_of_a_ranking(self):
        state = load_qml_fixture("matrix_ranking.qml")
        processor = FlowProcessor(state)
        processor.get_current_item(state)

        def submit(first_row):
            rows = [first_row, [4, 3, 2, 1], [2, 4, 1, 3]]
            return processor.process_item(state, "product_attribute_ranks", rows, source=SOURCE_RESPONDENT)

        assert submit([1, 2, None, None])["success"] is False
        assert submit([1, 2, 3, None])["success"] is True


def _submit(item: dict, answer, *, before: dict | None = None, earlier: dict | None = None) -> tuple[dict, QMLState]:
    """``answer`` submitted to ``item``, on a walk that answered ``before`` first."""
    earlier = earlier or {"id": "p", "kind": "Question", "title": "P", "input": {"control": "Editbox"}}
    items = [*([earlier] if before is not None else []), item]
    state = QMLState({"title": "T", "blocks": [{"id": "b1", "title": "B"}], "items": [{**i, "blockId": "b1"} for i in items]})
    processor = FlowProcessor(state)
    for item_id, value in (before or {}).items():
        processor.get_current_item(state)
        assert processor.process_item(state, item_id, value, source=SOURCE_RESPONDENT)["success"]
    processor.get_current_item(state)
    return processor.process_item(state, item["id"], answer, source=SOURCE_RESPONDENT), state


def _checked(kind: str, predicate: str) -> dict:
    """An Editbox item ``x`` of ``kind`` (a 1 x 4 matrix, a group of 2)."""
    shape = {"MatrixQuestion": {"rows": ["r"], "columns": list("abcd")}, "QuestionGroup": {"questions": ["a", "b"]}}
    return {
        "id": "x",
        "kind": kind,
        "title": "X",
        "input": {"control": "Editbox", "min": 0, "max": 100},
        "postcondition": [{"predicate": predicate, "hint": "Fill it in"}],
        **shape.get(kind, {}),
    }


_ROW_SUM_CELLS = "x.outcome[0][0] + x.outcome[0][1] + x.outcome[0][2] + x.outcome[0][3] == 100"
_ROW_SUM_FOLD = "all([sum([x.outcome[j][k] for k in range(4)]) == 100 for j in range(1)])"


@pytest.mark.integration
@pytest.mark.flow
class TestAMissingAnswerDoesNotEscapeItsRule:
    """#3005 (owner decision 2026-12-25): a check that cannot be evaluated
    because the answer it checks is blank, or has an empty cell where the check
    reads it, refuses the answer with its hint, for every item kind. A check
    that accepts a blank keeps accepting it, and one that fails for a reason
    the respondent cannot clear is still waived."""

    @pytest.mark.parametrize(
        ("kind", "predicate", "answer"),
        [
            ("MatrixQuestion", _ROW_SUM_CELLS, [[20, 20, 20, None]]),
            ("MatrixQuestion", _ROW_SUM_CELLS, None),
            ("MatrixQuestion", _ROW_SUM_FOLD, [[20, 20, 20, None]]),
            ("MatrixQuestion", _ROW_SUM_FOLD, None),
            ("QuestionGroup", "x.outcome[0] < x.outcome[1]", [5, None]),
            ("QuestionGroup", "x.outcome[0] != 5", None),
            ("Question", "x.outcome > 5", None),
            ("Question", "not (x.outcome <= 5 or x.outcome == 7)", None),
            ("Question", "max([x.outcome, 3]) > 5", None),
            ("Question", "(x.outcome is None) == (x.outcome > 5)", None),
            ("QuestionGroup", "1 in x.outcome", None),
            ("QuestionGroup", "(x.outcome[0] is x.outcome[1]) and max(x.outcome) > 1", [None, None]),
            ("QuestionGroup", "sum(x.outcome) == 100", [5, None]),
            ("MatrixQuestion", "sum(x.outcome[0]) == 100", [[20, 20, 20, None]]),
        ],
    )
    def test_the_answer_is_refused_with_the_hint(self, kind, predicate, answer):
        result, state = _submit(_checked(kind, predicate), answer)

        assert (result["success"], result.get("message")) == (False, "Fill it in")
        assert not state.get("warnings")

    @pytest.mark.parametrize(
        ("kind", "predicate", "answer"),
        [
            ("Question", "x.outcome is None or x.outcome > 5", None),
            ("Question", "x.outcome != 5", None),
            ("MatrixQuestion", "x.outcome is None or x.outcome[0][0] > 5", None),
            ("MatrixQuestion", "x.outcome[0][0] is None or x.outcome[0][0] > 5", [[None, 1, 1, 1]]),
            ("MatrixQuestion", "x.outcome[0][0] > 5", [[6, None, None, None]]),
        ],
    )
    def test_a_check_that_accepts_the_missing_answer_still_does(self, kind, predicate, answer):
        result, state = _submit(_checked(kind, predicate), answer)

        assert result["success"] is True, result
        assert not state.get("warnings")

    def test_a_blank_text_and_a_blank_range_are_refused_too(self):
        for control, predicate in (
            ({"control": "Textarea"}, "re.fullmatch('[0-9]*', x.outcome) is not None"),
            ({"control": "Textarea"}, "x.outcome in 'abc'"),
            ({"control": "Range", "min": 0, "max": 9}, "x.outcome.high - x.outcome.low > 2"),
            ({"control": "Radio", "labels": {1: "a", 2: "b"}}, "10 // x.outcome > 5"),
        ):
            item = {**_checked("Question", predicate), "input": control}
            result, state = _submit(item, None)

            assert (result["success"], result.get("message")) == (False, "Fill it in"), predicate
            assert not state.get("warnings")

    def test_a_blank_beside_a_skipped_item_is_waived(self):
        """The other item was never asked: filling this one in would not let
        the check run."""
        for predicate in ("x.outcome <= s.outcome", "s.outcome + x.outcome < 5"):
            skipped = {"id": "s", "kind": "Question", "title": "S", "input": {"control": "Editbox"}, "precondition": [{"predicate": "1 > 2"}]}
            result, state = _submit(_checked("Question", predicate), None, before={}, earlier=skipped)

            assert result["success"] is True, result
            assert _submit(_checked("Question", predicate), 2, before={}, earlier=skipped)[1]["warnings"]
            assert state["warnings"]

    def test_a_comment_is_never_refused(self):
        """It takes no answer, so nobody could clear the refusal."""
        result, state = _submit({"id": "x", "kind": "Comment", "title": "X", "postcondition": [{"predicate": "x.outcome >= 0"}]}, None)

        assert result["success"] is True, result
        assert state["warnings"]

    def test_the_part_that_raised_first_decides(self):
        """An empty cell of an earlier group stops the chain before the item's
        own blank is read; and an unrelated empty cell of the item's own
        answer is not what a dynamic index read."""
        group = {"id": "p", "kind": "QuestionGroup", "title": "P", "questions": ["a", "b"], "input": {"control": "Editbox"}}
        for item, answer in (
            (_checked("Question", "p.outcome[0] > 9 > x.outcome"), None),
            (_checked("QuestionGroup", "x.outcome[len([])] == 1 + p.outcome[0]"), [1, None]),
        ):
            result, state = _submit(item, answer, before={"p": [None, 1]}, earlier=group)

            assert result["success"] is True, result
            assert state["warnings"]

    @pytest.mark.parametrize(
        ("predicate", "answer", "before"),
        [
            ("x.outcome > undefined_name", 6, None),
            ("undefined_name > 1 and x.outcome > 5", None, None),
            ("x.outcome != 1 and undefined_name > 1", None, None),
            ("bool(x.outcome) == undefined_name", None, None),
            ("(x.outcome is None or x.outcome > 5) and undefined_name > 1", None, None),
            ("x.outcome + p.outcome > 5", None, {"p": None}),
            ("x.outcome > 1 and x.outcome.bit_length() > 1", None, None),
        ],
    )
    def test_a_check_failing_for_another_reason_is_waived(self, predicate, answer, before):
        """The author's name, or another item's missing answer: filling this
        one in would not let the check be evaluated."""
        result, state = _submit(_checked("Question", predicate), answer, before=before)

        assert result["success"] is True, result
        assert state["warnings"]


def _declared_lists_state() -> QMLState:
    """A 2 x 3 Editbox matrix ``m`` whose postcondition bounds every cell
    through ``range(len(m.rows))`` / ``range(len(m.columns))``, a three-question
    group ``qg``, and ``q_after``, gated on folds over all three declared
    lengths."""
    return QMLState(
        {
            "title": "Declared lists",
            "blocks": [{"id": "b1", "title": "B"}],
            "items": [
                {
                    "id": "m",
                    "blockId": "b1",
                    "kind": "MatrixQuestion",
                    "title": "M",
                    "rows": ["r1", "r2"],
                    "columns": ["c1", "c2", "c3"],
                    "input": {"control": "Editbox", "min": 0, "max": 10},
                    "postcondition": [
                        {
                            "predicate": "all([m.outcome[j][k] <= 5 for j in range(len(m.rows)) "
                            "for k in range(len(m.columns))])",
                            "hint": "at most 5",
                        }
                    ],
                },
                {
                    "id": "qg",
                    "blockId": "b1",
                    "kind": "QuestionGroup",
                    "title": "G",
                    "questions": ["a", "b", "c"],
                    "input": {"control": "Radio", "labels": {1: "y", 2: "n"}},
                },
                {
                    "id": "q_after",
                    "blockId": "b1",
                    "kind": "Question",
                    "title": "After",
                    "input": {"control": "Editbox", "min": 0, "max": 10},
                    "precondition": [
                        {
                            "predicate": "sum([m.outcome[j][k] for j in range(len(m.rows)) "
                            "for k in range(len(m.columns))]) <= 30 and "
                            "all([qg.outcome[i] != 9 for i in range(len(qg.questions))])"
                        }
                    ],
                },
            ],
        }
    )


@pytest.mark.integration
@pytest.mark.flow
class TestDeclaredListLengthsRuntime:
    """``len(m.rows)``, ``len(m.columns)`` and ``len(qg.questions)`` evaluate
    at runtime to the declared lists (#1782): ItemProxy exposes them, so such
    a gate is not a raise for every respondent, and the validator reads the
    same lengths."""

    def test_a_postcondition_over_the_declared_lengths_is_enforced(self):
        state = _declared_lists_state()
        processor = FlowProcessor(state)
        processor.get_current_item(state)

        over = processor.process_item(state, "m", [[1, 2, 3], [4, 5, 9]], source=SOURCE_RESPONDENT)
        assert over["success"] is False, over
        # Unfolded with the declared lengths too: the broken cell comes first.
        unfinished = processor.process_item(state, "m", [[1, 9, 3], [4, 5, None]], source=SOURCE_RESPONDENT)
        assert unfinished["success"] is False, unfinished
        assert processor.process_item(
            state, "m", [[1, 2, 3], [4, 5, 5]], source=SOURCE_RESPONDENT
        )["success"] is True

    def test_a_gate_on_the_declared_lengths_holds(self):
        state = _declared_lists_state()
        processor = FlowProcessor(state)
        processor.get_current_item(state)
        processor.process_item(state, "m", [[1, 1, 1], [1, 1, 1]], source=SOURCE_RESPONDENT)
        processor.process_item(state, "qg", [1, 2, 1], source=SOURCE_RESPONDENT)

        assert processor.get_current_item(state)["id"] == "q_after"
        assert not state.get("warnings")

    def test_a_comprehension_variable_shadowing_an_item_has_no_declared_list(self):
        """``for qg in range(1)`` rebinds ``qg`` to an int, so
        ``len(qg.questions)`` raises at runtime; Z3 must not read the group's
        declared length through the shadowing name (a comprehension whose
        target names an item does not lower)."""
        from askalot_qml.core.qml_engine import QMLEngine

        state = _declared_lists_state()
        state["items"][2]["precondition"] = [
            {"predicate": "all([len(set([1])) == len(qg.questions) for qg in range(1)])"}
        ]
        builder = QMLEngine(state).static_builder

        assert builder.coverage_gaps.get("q_after")


if __name__ == "__main__":
    pytest.main([__file__, "-v", "-s"])

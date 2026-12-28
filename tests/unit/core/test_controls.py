"""
Unit tests for the shared control-value helpers (askalot_qml.core.controls).

`coerce_scalar`, `label_keys` and `checkbox_mask` are pure functions shared by
several call sites (ItemProxy, the external-input domain validator, the
external-item enumerator, the Z3 Checkbox domain), so a regression in any would
otherwise only surface indirectly via unrelated test files. These direct tests
pin their edge behavior:

- coerce_scalar: string→int/float for non-text controls, a whole-valued float
  →int, a Switch's bool →int, Textarea preserves strings, other non-strings pass through,
  unparseable strings stay strings.
- label_keys: int keys kept, string keys coerced, bool keys skipped, missing /
  non-dict labels yield [].
- answer_codes: the label keys, {0, 1} for a Switch without any, none for a
  Radio without any or a numeric control (#2787).
- checkbox_mask: ORs the declared keys (string keys coerced); 0 with no keys.
"""

import pytest
from askalot_qml.core.controls import answer_codes, checkbox_mask, coerce_scalar, label_keys


@pytest.mark.unit
class TestCoerceScalar:
    def test_numeric_string_to_int(self):
        assert coerce_scalar("7", "Radio") == 7

    def test_numeric_string_to_float(self):
        assert coerce_scalar("3.5", "Slider") == 3.5

    def test_textarea_preserves_string(self):
        assert coerce_scalar("7", "Textarea") == "7"

    def test_textarea_case_insensitive(self):
        assert coerce_scalar("7", "textarea") == "7"

    def test_non_string_passes_through(self):
        assert coerce_scalar(7, "Radio") == 7
        assert coerce_scalar(True, "Radio") is True
        assert coerce_scalar(None, "Radio") is None

    def test_a_whole_valued_float_answer_is_stored_as_an_int(self):
        """#2776: ``1.0`` from a JSON client is the int ``1`` every answer is
        modelled as; a fraction, infinity and a Textarea's value are kept."""
        for control in ("Editbox", "Slider", "Radio", "Dropdown", None):
            coerced = coerce_scalar(1.0, control)
            assert coerced == 1 and type(coerced) is int
        assert coerce_scalar(2.5, "Editbox") == 2.5
        assert coerce_scalar(float("inf"), "Editbox") == float("inf")
        assert type(coerce_scalar(1.0, "Textarea")) is float

    def test_a_float_past_the_safe_integers_is_kept(self):
        """#2776 (Codex): past ``MAX_SAFE_INTEGER`` decoding may already have
        rounded the number, so it is not taken for an int."""
        assert type(coerce_scalar(2.0**53 + 2, "Checkbox")) is float
        assert type(coerce_scalar(float(2**53 - 1), "Checkbox")) is int

    def test_a_control_that_is_no_string_is_not_text(self):
        assert coerce_scalar(1.0, 1) == 1

    def test_unparseable_string_stays_string(self):
        assert coerce_scalar("hello", "Editbox") == "hello"

    def test_none_control_still_coerces(self):
        assert coerce_scalar("42", None) == 42


    def test_a_switch_bool_is_its_code(self):
        assert [type(coerce_scalar(value, "Switch")) for value in (True, False)] == [int, int]
        assert (coerce_scalar(True, "Switch"), coerce_scalar(False, "Switch")) == (1, 0)


@pytest.mark.unit
class TestLabelKeys:
    def test_int_keys(self):
        assert sorted(label_keys({"labels": {1: "A", 2: "B"}})) == [1, 2]

    def test_string_keys_coerced(self):
        assert sorted(label_keys({"labels": {"1": "A", "2": "B"}})) == [1, 2]

    def test_bool_keys_skipped(self):
        # A bool is an int subclass but never a valid domain code. (Use 2, not
        # 1: a `{True: ...}` dict literal would collapse with a `1:` key since
        # True == 1 in Python — keep them distinct to prove the bool is skipped.)
        assert label_keys({"labels": {True: "yes", 2: "two"}}) == [2]

    def test_non_coercible_key_dropped(self):
        assert label_keys({"labels": {"x": "A", 2: "B"}}) == [2]

    def test_no_labels(self):
        assert label_keys({}) == []
        assert label_keys({"labels": None}) == []
        assert label_keys({"labels": "notadict"}) == []


@pytest.mark.unit
class TestAnswerCodes:
    @pytest.mark.parametrize(
        ("input_spec", "codes"),
        [
            ({"control": "Switch"}, [0, 1]),
            ({"control": "Switch", "on": "Yes", "off": "No"}, [0, 1]),
            ({"control": "Switch", "labels": {3: "a", 4: "b"}}, [3, 4]),
            ({"control": "Radio", "labels": {2: "b", "1": "a"}}, [2, 1]),
            ({"control": "Radio"}, []),
            ({"control": "Slider", "min": 0, "max": 1}, []),
            ({}, []),
        ],
    )
    def test_the_codes_a_control_answers(self, input_spec, codes):
        assert answer_codes(input_spec) == codes


@pytest.mark.unit
class TestCheckboxMask:
    def test_ors_the_declared_keys(self):
        assert checkbox_mask({"labels": {1: "A", 2: "B", 8: "D"}}) == 11

    def test_string_keys_coerced(self):
        assert checkbox_mask({"labels": {"1": "A", "16": "E"}}) == 17

    def test_no_labels_is_zero(self):
        assert checkbox_mask({}) == 0
        assert checkbox_mask({"labels": {}}) == 0

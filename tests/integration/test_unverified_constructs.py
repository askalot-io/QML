"""
Which codeBlock constructs the static validator verifies, and the warning for the rest.

Tests a postcondition no answer can satisfy (``v > 100`` with ``v`` at most 5)
when a codeBlock computes ``v`` with each construct:
- each verified form (arithmetic, ``//`` / ``%`` by a literal, ``+=``,
  ``abs()``, a ternary, ``if`` / ``elif`` / ``else``, ``int(<comparison>)``,
  ``sum([...])`` over listed values, ``sum`` over a comprehension on
  ``range()`` with literal bounds) is refused as ``infeasible_postcondition``
- each unverified form (``bool()``, ``while``, ``for``, tuple unpacking,
  ``len()``, a comprehension it cannot unroll, ``min()`` / ``max()`` /
  ``round()``, ``**``) passes the gate with an ``inexact_condition`` warning naming
  ``v`` and the construct, and D4 counts the condition as degraded (#2492)
- the construct is carried through a copy (``w = bool(k)``, ``v = w + 1``)
  and through a write that may not run (``if k > 9: v = 0``), and a later
  verified write on every path (``v = k`` after ``v = bool(k)``) clears it
- a warning never becomes a refusal

``VERIFIED`` and ``UNVERIFIED`` are the one list of verified codeBlock forms:
the public QML syntax page (docs/public/knowledge-base/guide/qml-syntax.md)
and the qml-syntax plugin skill (§6.4-6.5) cite this file (#2452). These
integration tests run each construct through the publish gate, so the list
says what the validator does, not what it is believed to do.
"""

import pytest
from askalot_qml.core.publish_gate import evaluate_publish_gate_content

#: codeBlock lines computing ``v`` from ``k`` (``q_a``'s answer, 0 to 5) that
#: the static model lowers: an impossible check through ``v`` is found.
VERIFIED: dict[str, str] = {
    "assignment": "v = k + 0",
    "abs": "v = abs(k)",
    "ternary": "v = k if k > 2 else 0",
    "if_else": "if k > 2:\n    v = k\nelse:\n    v = 0",
    "if_elif_else": "if k > 3:\n    v = k\nelif k > 1:\n    v = 1\nelse:\n    v = 0",
    "floor_division_and_modulo_by_a_literal": "v = k // 2 + k % 3",
    "augmented_assignment": "v = 1\nv += k\nv -= 1\nv *= 2",
    "int_of_comparison": "v = int(k > 3)",
    "sum_of_listed_values": "v = sum([k, 1])",
    "sum_over_range_comprehension": "v = sum([k for i in range(3)])",
}

#: codeBlock lines computing ``v`` that run but that the static model does
#: not lower, with the construct the warning names. ``v`` is then free, so an
#: impossible check through it is not found.
UNVERIFIED: dict[str, tuple[str, str]] = {
    "bool": ("v = bool(k)", "bool()"),
    "while_loop": ("v = 0\nwhile v < k:\n    v = v + 1", "a while loop"),
    "for_loop": ("v = 0\nfor i in range(3):\n    v = v + k", "a for loop"),
    "tuple_unpacking": ("v, w = k, 0", "tuple unpacking"),
    "len": ("v = len([k, 1])", "len()"),
    "comprehension": ("v = sum([x for x in [k, 1]])", "a comprehension"),
    "min": ("v = min(k, 3)", "min()"),
    "max": ("v = max(k, 3)", "max()"),
    "round": ("v = round(k)", "round()"),
    "power": ("v = k ** 2", "'**'"),
}


def _document(code: str) -> str:
    """``q_a`` (Editbox 0 to 5, always answered) computes ``v`` with ``code``
    from ``k = q_a.outcome``; ``q_b``'s postcondition ``v > 100`` can never
    hold. codeInit binds ``v`` so no read of it raises (#2258)."""
    body = "\n".join(f"            {line}" for line in ["k = q_a.outcome", *code.splitlines()])
    return f"""qmlVersion: "2.0"
questionnaire:
  title: Unverified constructs
  codeInit: |
    v = 0
  blocks:
    - id: b
      title: B
      items:
        - id: q_a
          kind: Question
          title: "A?"
          input: {{control: Editbox, min: 0, max: 5}}
          postcondition:
            - predicate: q_a.outcome is not None
              hint: Please answer
          codeBlock: |
{body}
        - id: q_b
          kind: Question
          title: "B?"
          input: {{control: Editbox, min: 0, max: 10}}
          postcondition:
            - predicate: v > 100
              hint: Too big
"""


def _issues(result, issue_type: str) -> list[dict]:
    return [
        issue
        for issue in result.issues
        if issue["type"] == issue_type and issue["item_id"] == "q_b"
    ]


def _degraded(result) -> int:
    return result.quality_report["dimensions"]["verification_coverage"]["metrics"][
        "degraded_predicates"
    ]


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize("code", list(VERIFIED.values()), ids=list(VERIFIED))
def test_verified_form_refuses_an_impossible_check(code: str) -> None:
    result = evaluate_publish_gate_content(_document(code))

    assert not result.ok
    assert _issues(result, "infeasible_postcondition"), result.issues
    assert not _issues(result, "inexact_condition"), result.issues


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.parametrize(("code", "construct"), list(UNVERIFIED.values()), ids=list(UNVERIFIED))
def test_condition_reading_an_unlowered_variable_is_flagged(code: str, construct: str) -> None:
    result = evaluate_publish_gate_content(_document(code))

    # A warning, never a refusal: what publishes today keeps publishing.
    assert result.ok, result.errors
    assert not _issues(result, "infeasible_postcondition")
    warnings = _issues(result, "inexact_condition")
    assert len(warnings) == 1, result.issues
    assert warnings[0]["severity"] == "warning"
    assert "'v'" in warnings[0]["message"]
    assert construct in warnings[0]["message"]
    assert _degraded(result) > 0


@pytest.mark.integration
@pytest.mark.z3
def test_a_copy_carries_the_construct_and_a_verified_write_clears_it() -> None:
    copied = evaluate_publish_gate_content(_document("u = bool(k)\nv = u + 1"))
    warnings = _issues(copied, "inexact_condition")
    assert len(warnings) == 1 and "bool()" in warnings[0]["message"], copied.issues

    for code in ("v = bool(k)\nif k > 9:\n    v = 0", "v = 0\nfor i in range(3):\n    v = v + k\nif k > 9:\n    v = 1"):
        partly = evaluate_publish_gate_content(_document(code))
        warnings = _issues(partly, "inexact_condition")
        assert len(warnings) == 1 and "'v'" in warnings[0]["message"], partly.issues

    overwritten = evaluate_publish_gate_content(_document("v = bool(k)\nv = k"))
    assert _issues(overwritten, "infeasible_postcondition"), overwritten.issues
    assert not _issues(overwritten, "inexact_condition"), overwritten.issues
    assert _degraded(overwritten) == 0

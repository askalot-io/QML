"""Integration tests for ValidationProcessor.to_issues().

Covers the Z3-classification → graded-issues policy that maps each per-item
classification (and block-level coverage gap) into a structured issue with a
severity (error/warning), machine type, human message, and suggestion:

- A clean questionnaire (all TAUTOLOGICAL/NONE postconditions) yields no errors.
- An INFEASIBLE postcondition surfaces as an ``error`` issue with the documented
  message + suggestion.
- A NEVER-reachable item surfaces as an ``unreachable_item`` ``error``.
- A tautological postcondition surfaces as a ``warning``, not an ``error``.
- An undefined name in a precondition surfaces as an ``undefined_name`` ``error``
  naming the identifier, with a ``q_<name>.outcome`` suggestion when that item
  exists.
- The three U3 hygiene lints (all ``warning``): a write-only variable, a
  pass-through alias (single bare-outcome assignment) with a use-the-outcome
  suggestion, and a postcondition that merely restates its control's min/max
  (duplicate_input_bound) — while transformed derivations, consolidated
  two-producer variables, and tighter-than-bound postconditions are NOT flagged.
  Their order is the same under every hash seed (#1138).
- A Textarea item's ``.outcome`` referenced in a precondition/postcondition or a
  codeBlock surfaces as a ``textarea_in_predicate`` ``warning`` naming the
  Textarea item and the referencing location; an unreferenced Textarea is silent.
  A text leaf lowers on its own (#2241): a check that the text is not empty is
  undecided, not infeasible or globally false, and a gate comparing the text
  with a string is not unreachable; one comparing it with a number (a negative
  one included), or ``in`` a list of numbers or an empty list, is decided
  (unless a codeBlock stores into the Textarea); one comparison is one fact in
  every condition, so two gates on it agree and ``== c or != c`` always holds;
  and an infeasible check on a coded answer stays an error beside the text, in
  its own condition or the same one.
- A comparison with a string literal is decided as Python decides it (#2243):
  a coded answer equals no string (``0 != ""`` holds, ``q.outcome == "1"`` on
  code 1 gates an unreachable item, ``in [1, "x"]`` is ``in [1]``), a variable
  assigned text compares by its text (``mode = "short"`` makes
  ``mode == "long"`` NEVER), its numbers never meet a string however large,
  and ``""`` is falsy; two reads of one answer are one value, also when a
  store may put text into it; a value the model does not hold exactly (a
  call's result, a name no code assigns, an unconstrained version, an answer
  a store may put text into, what a codeBlock assigns after an undecided
  test) is undecided, claims no guarantee and says so in one
  ``inexact_condition`` warning (none beside a decided verdict, and D4 counts
  only what is shown; a block's names every member's reads), also when the
  string model cannot be read; a condition left out for a string, or whose
  lowering fails, is a skipped condition; no finding prints a literal; the
  findings are the same under every ``PYTHONHASHSEED``; and every
  counterexample the soundness fuzzer found (a row store, an encoded variable
  against a value that may hold text, an ordering of what may hold text, a
  name that may be unbound) holds on every walk of the runtime; a compile
  from the compile cache records the gaps a cold one does.
- Every codeBlock write into an answer is a version of its own (#2257, D122):
  an item's own postcondition reads the answer as submitted, not what its
  codeBlock writes; a later gate reads the last of two writes; a written
  number outside the domain (#2255), into an answer or a matrix cell, is read
  after the write; a Range write versions both ends; a code-written total
  keeps its verdicts; ``+=`` versions an answer as ``=`` does; a matrix
  cell emptied by code or stored through a negative index is read after it;
  a chained assignment gives every target the one value; a subscript of a
  blank matrix stops its codeBlock; and on a dependency cycle, where the walk
  may reorder the writers, a written version is left free.
- The validator agrees with the runtime walk (D123): a condition's
  ordering read of a variable that may be ``None``, or any read of one that
  may be unbound, raises and follows the condition kind (#2258: ``v += 1``
  reads ``v``, a codeInit raise unbinds what follows it, a codeInit copy of
  an answer is ``None``, a comprehension's own ``v`` hides no outer one), while a
  variable that always holds a number keeps its verdicts; an item a codeBlock
  answers before the walk reaches it is never asked and reported as a
  ``code_answered_item`` warning, not ``unreachable_item`` (one whose own gate
  is false stays an error, one code answers on some walks only is CONDITIONAL
  with no finding, and the diagram draws it as a warning), a ``None`` store
  answers nothing, nor does one of the value codeInit set or one a later
  store in the block undoes (#2259); an item skipped at its place is
  reachable once a later codeBlock makes its gate true, through a variable or
  a written answer, bounded by what later writers write, and a verdict only
  that later state withholds is reported (#2260).
- Language neutrality (#1973 R10, #2106 R5): an ``en`` questionnaire and its
  twin in every other supported locale (same ids, codes and conditions; every
  title and label translated; a missing twin fails) get identical Z3
  classifications and identical issues, including the two lints that read
  item text — a "none" Checkbox option, an inscription-style Comment and an
  undeclared agree/disagree item are flagged in every language, and their
  negatives, the non-substantive
  "don't know" / "no answer" options among them, in none.
- An "other" questionnaire language (#2200): with ``language`` outside the
  supported locales the word-list lints do not run and one
  ``language_not_judged`` warning names them (only when a Comment or a
  Checkbox gives them something to read), the ``?`` arm of
  ``comment_titled_as_question`` still flags, Z3 is unchanged, a supported
  language or none keeps the word lists, a malformed language is refused, and
  the publish gate passes the language on without changing ``ok``.
- One rating-scale authoring warning: ordering the answer of a declared item
  that has out-of-scale answers warns, naming the operator and the codes and
  never a label, once against a block, and suggesting a bound on the exact
  read (a QuestionGroup slot, a MatrixQuestion cell) that silences it; equality, an ordering no out-of-scale
  code satisfies, the same ordering on an item with none or with no declared
  scale do not; undeclared agree/disagree labels in English or Hungarian
  produce no finding; the warning alone does not block the publish gate.
- Three Demo-instrument authoring warnings (#559): a codeBlock statement that
  assigns something to itself, a postcondition admitting exactly one answer of
  a choice control, and a Checkbox "none of the above" option that can be
  ticked beside the others — each beside the shapes it must leave alone.
- A ``len(set([...])) == k`` over Questions that may be unanswered is a
  ``skipped_condition`` naming them and the guard that proves it (#1799);
  the guarded form raises no warning.
- A condition that lowers wider than it is (a raise on None the model cannot
  place) is an ``inexact_condition`` warning naming the item and the guard of
  its kind, not repeated on a dead item's postcondition nor recorded for a
  codeBlock guard; no item in any fixture, the B390 edge cases included, is
  inexact without a warning or an error (#1815).
- A block condition the builder records once per item is reported once,
  against the block, naming every read any member finds wide, and counted
  once by verification coverage (#1817).
- An item id that conditions cannot name is refused by the loader (#1783).
- A Checkbox's Z3 domain is a bitmask (#1140): a gate on a combination of
  ticked keys, or on nothing ticked, is reachable; one on an undeclared bit or
  above the sum of the keys is not.
- A condition skipped for a division Z3 reads differently from Python (#1767)
  names the operator and suggests multiplying out.
- Postcondition coverage statistics count relational vs local postconditions and
  surface them in ``get_statistics()`` and the validation report text.
- Issue dicts carry exactly the five contract keys (item_id, severity, type,
  message, suggestion).
- Validation hierarchy Levels 2–4 (#164): a globally-UNSAT questionnaire (no
  valid completion — every respondent trapped) surfaces as a ``global_unsat``
  error; a dependency cycle surfaces as a ``dependency_cycle`` error; and, under
  ``deep=True`` (the publish-gate path), an accumulated-dead-code item surfaces
  as an ``accumulated_dead_code`` warning while the default fast path omits the
  O(items²) pass.
- Uninitialized-read lint (#1024): a variable read where a respondent can
  arrive with no earlier assignment having run — read before its only
  assignment, assigned on one branch, or assigned by an item its own gate can
  skip — is a ``warning`` whose message names the runtime consequence per read
  site, and a block-level condition is reported once against the block; a read
  gated like its assignment, an earlier unconditional, both-branch or
  complementary-branch assignment, a same-block read after assignment, a
  codeInit default and a comprehension local are not.
- Sandbox-admissibility lint (#729): a `codeBlock`, `codeInit` or predicate the
  Python sandbox will refuse surfaces as an ``unsafe_code`` **error** before
  fielding, carrying the runner's own message; the undefined-name lint wins
  where the two overlap on a disallowed call; and a corpus sweep asserts no
  other committed fixture is refused, because the publish gate blocks on any
  error and a false positive would make a live questionnaire unpublishable.
- Frozen-variable lint (#169): a variable initialized in codeInit, never
  reassigned, but read by a gate surfaces as a ``frozen_variable`` error naming
  the root cause and the affected gates — symmetrically for the always-false
  polarity (which also yields the downstream ``unreachable_item`` errors) and the
  always-true polarity (which otherwise produced zero diagnostics).
- VACUOUS-before-TAUTOLOGICAL (#169): a NEVER-reachable item's postcondition is
  reported only as ``unreachable_item``, never mislabeled ``tautological_``/
  ``vacuous_postcondition`` — the classifier's TAUTOLOGICAL label there is an
  artifact of unreachability.
- Name-collision scoping: a comprehension / generator / lambda local in one unit
  does not leak, so it must not suppress an undefined_name, frozen-gate
  unreachable_item, or write_only finding for a same-named variable in an
  unrelated unit (the file-wide-union suppression class).
- Census non-Name producers: a variable produced via tuple-unpack / for / walrus
  / with-as is seen by the read/write census — so a legitimate second producer is
  not a pass-through alias, and a non-Name-only unread producer is still write-only.
- Reserved sentinel item ids: item ids ``__init__`` and ``codeInit`` collide with
  internal sentinels and are rejected by the loader, as is an id no condition
  can name (not an NFKC identifier, a keyword, or a sandbox builtin name).
- None-unsafe reference lint (#659): a condition that ORDERS on an item not asked
  on every path reaching it surfaces as a ``none_unsafe_reference`` ``warning``,
  while equality against the same item, an explicit ``is not None`` guard, and
  ordering against an ALWAYS-reachable item are all silent. The suggested guard
  points the way the RUNTIME fails (``is not None and`` for a precondition,
  ``is None or`` for a postcondition), and one block-level condition yields one
  finding against the block rather than one per member item.
- Questionnaire-level condition lint (#559): a root-level ``precondition`` or
  ``postcondition`` key surfaces as a ``questionnaire_level_condition``
  ``warning`` (one per key), and a questionnaire with neither is silent.
- Duplicate-id lint (#2448): a block id used twice, and an item id used twice
  across blocks or within one block, is a ``duplicate_id`` **error** naming the
  id and every position, so the publish gate refuses it while the document
  still loads; distinct ids are silent.
- Hygiene owner fallback: a codeInit-only hygiene finding carries the ``"codeInit"``
  owner label, never ``item_id=None``.
- Publish gate (``evaluate_publish_gate_content``): the soundness gate every
  publish door — passes clean and warning-only files, blocks on error-severity
  issues, and fails closed (file_not_found / load_error) when the file cannot
  be loaded or analyzed at all.
- Merge gate (``merge_qml`` / ``evaluate_merge_gate``, plan 2026-07-21-001 U3):
  the same gate applied to a 3-way merge result — a textually clean merge that
  breaks the skip graph is downgraded to a conflict and never promoted, a valid
  merge stamps the per-version validation verdict, a textual conflict never
  reaches Z3, and a fast-forward / no-op deliberately skips the gate (R16).
- The judging merge (``merge_qml_judged``): the same textual merge with the
  gate's verdict attached and never acted on — a clean merge that breaks the
  skip graph stays clean and carries a failing verdict, a textual conflict, a
  fast-forward and a no-op carry none.
- The save ladder (``askalot_common.documents.save``) given ``merge_qml``: a
  moved head with disjoint sound edits lands merged with the gate's verdict on
  the version, an unsound merge ends ``LogicRefused`` with nothing written, and
  a same-region edit is an overlap. Given ``merge_qml_judged``, the unsound
  merge lands and the version stores the failing verdict.

These integration tests run the real Z3 classification pipeline against the
thesis/matrix fixtures, so they exercise the actual classification shapes the
mapping consumes (not hand-built dicts) and lock the MCP issue contract.
"""

import ast
import copy
import functools
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
import yaml
from askalot_common.i18n import SUPPORTED_LOCALES
from askalot_qml.core.publish_gate import evaluate_publish_gate_content
from askalot_qml.core.qml_loader import QMLLoader
from askalot_qml.core.validation_processor import (
    _CHECKBOX_NONE_LABEL,
    _COMMENT_ASKS_INSCRIPTION,
    ValidationProcessor,
    _admitted_outcomes,
    _none_unsafe_item_references,
)
from askalot_qml.models.qml_state import QMLState
from askalot_qml.z3.static_builder import StaticBuilder, _StringModel
from z3 import Int

from tests.helpers.soundness_fuzz import unsound

FIXTURES_DIR = Path(__file__).parent.parent / "fixtures"

#: Every supported questionnaire language but the English reference; each has
#: a ``language_neutral_<code>.qml`` twin compared against the English one.
TRANSLATED_LOCALES = [code for code in SUPPORTED_LOCALES if code != "en"]


def _dump_yaml(raw: dict[str, Any]) -> str:
    """Serialize a raw questionnaire dict to YAML for QMLLoader.load_from_string.

    Used by the reserved-item-id tests, which must exercise the loader's
    validation path (where the reserved-id guard lives) rather than constructing
    a QMLState directly.
    """
    return yaml.safe_dump(raw, sort_keys=False)

# Fixtures spanning clean, error, and warning classifications. Each is loaded
# without schema validation (schema_path=None) to match the validation-hierarchy
# suite and keep the focus on the classification → issues mapping.
FIXTURE_SUITE = [
    "basic.qml",
    "classification.qml",
    "scoring.qml",
    "thesis_driving_experience.qml",
    "thesis_conflicting_postconditions.qml",
    "thesis_dead_code_simple.qml",
    "thesis_dead_code_income.qml",
    "matrix_infeasible_sum.qml",
    "matrix_fixed_sum.qml",
    "question_group.qml",
]


def _processor(filename: str) -> ValidationProcessor:
    """Load a QML fixture and build a ValidationProcessor for it."""
    loader = QMLLoader(schema_path=None)
    data = loader.load_from_path(str(FIXTURES_DIR / filename))
    return ValidationProcessor(QMLState(data))


@pytest.mark.integration
class TestToIssuesScenarios:
    """Targeted scenarios for the severity-and-message policy."""

    def test_clean_questionnaire_has_no_errors(self):
        """basic.qml has no postconditions → no error-severity issues."""
        issues = _processor("basic.qml").to_issues()
        errors = [i for i in issues if i["severity"] == "error"]
        assert errors == [], f"clean questionnaire produced errors: {errors}"

    def test_infeasible_postcondition_is_error(self):
        """An infeasible postcondition surfaces as an error with documented text."""
        issues = _processor("matrix_infeasible_sum.qml").to_issues()
        infeasible = [i for i in issues if i["type"] == "infeasible_postcondition"]
        assert infeasible, "expected an infeasible_postcondition issue"
        for issue in infeasible:
            assert issue["severity"] == "error"
            assert "infeasible postcondition" in issue["message"]
            assert issue["suggestion"]

    def test_unreachable_item_is_error(self):
        """A NEVER-reachable item surfaces as an unreachable_item error."""
        # thesis_dead_code_simple has a CONDITIONAL-but-dead item; classification.qml
        # is the dedicated NEVER fixture. Search both; at least one must produce it.
        produced = []
        for fixture in ("classification.qml", "thesis_dead_code_simple.qml"):
            produced += [
                i for i in _processor(fixture).to_issues() if i["type"] == "unreachable_item"
            ]
        if not produced:
            pytest.skip("no NEVER-reachable item in the available fixtures")
        for issue in produced:
            assert issue["severity"] == "error"
            assert "unreachable" in issue["message"]

    def test_tautological_postcondition_is_warning_not_error(self):
        """A tautological postcondition is a warning, never an error."""
        produced = []
        for fixture in FIXTURE_SUITE:
            produced += [
                i
                for i in _processor(fixture).to_issues()
                if i["type"] == "tautological_postcondition"
            ]
        if not produced:
            pytest.skip("no tautological postcondition in the available fixtures")
        for issue in produced:
            assert issue["severity"] == "warning"

    def test_issue_dicts_carry_exact_contract_keys(self):
        """Every issue dict has exactly the five MCP-contract keys."""
        expected_keys = {"item_id", "severity", "type", "message", "suggestion"}
        for fixture in FIXTURE_SUITE:
            for issue in _processor(fixture).to_issues():
                assert set(issue.keys()) == expected_keys, (
                    f"{fixture}: issue keys {set(issue.keys())} != {expected_keys}"
                )
                assert issue["severity"] in ("error", "warning")


@pytest.mark.integration
class TestUndefinedNameLint:
    """U1: undefined identifiers in predicates surface as undefined_name errors."""

    def test_phantom_precondition_name_is_single_error_with_suggestion(self):
        """lint_undefined_name.qml: bare `smoking_status` where `q_smoking_status`
        exists → exactly one undefined_name error naming the identifier, with a
        suggestion pointing at `q_smoking_status.outcome`, on the gated item."""
        issues = _processor("lint_undefined_name.qml").to_issues()

        undefined = [i for i in issues if i["type"] == "undefined_name"]
        assert len(undefined) == 1, f"expected exactly one undefined_name issue, got {undefined}"

        issue = undefined[0]
        assert issue["severity"] == "error"
        assert issue["item_id"] == "q_cigarettes_per_day"
        assert "smoking_status" in issue["message"]
        assert "precondition" in issue["message"]
        assert "q_smoking_status.outcome" in issue["suggestion"]

    def test_phantom_name_is_the_only_error(self):
        """The fixture is otherwise clean: the undefined_name error is the only
        error-severity issue (no spurious unreachable/infeasible classifications)."""
        issues = _processor("lint_undefined_name.qml").to_issues()
        errors = [i for i in issues if i["severity"] == "error"]
        assert len(errors) == 1, f"expected only the undefined_name error, got {errors}"
        assert errors[0]["type"] == "undefined_name"

    def test_undefined_name_issue_carries_contract_keys(self):
        """The undefined_name issue matches the five-key MCP contract."""
        expected_keys = {"item_id", "severity", "type", "message", "suggestion"}
        for issue in _processor("lint_undefined_name.qml").to_issues():
            assert set(issue.keys()) == expected_keys

    def test_yaml_boolean_literal_gets_a_targeted_suggestion(self):
        """#201: `== false` in a predicate is an undefined name, not a boolean.

        The generic suggestion ("reference an item's outcome, or add a codeBlock
        that produces it") is unactionable here — nobody intended a variable
        named `false`. Two live dev campaigns fielded exactly this shape, and
        the AI designer keeps reproducing the YAML spelling, so the fix has to
        be named."""
        issues = _processor("lint_yaml_boolean_predicate.qml").to_issues()
        undefined = {
            i["item_id"]: i for i in issues if i["type"] == "undefined_name"
        }

        assert set(undefined) == {"q_pillar1_full", "q_pillar1_simplified"}

        false_issue = undefined["q_pillar1_full"]
        assert false_issue["severity"] == "error"
        assert "'False'" in false_issue["suggestion"]
        assert "Python expressions" in false_issue["suggestion"]
        # The unactionable generic advice must NOT be what the author reads.
        assert "add a codeBlock" not in false_issue["suggestion"]

        true_issue = undefined["q_pillar1_simplified"]
        assert "'True'" in true_issue["suggestion"]

    def test_targeted_suggestion_does_not_displace_a_real_outcome_match(self):
        """A phantom that DOES resolve to an existing `q_<name>` still gets the
        outcome suggestion — the literal table is a fallback, not an override."""
        issues = _processor("lint_undefined_name.qml").to_issues()
        undefined = [i for i in issues if i["type"] == "undefined_name"]
        assert "q_smoking_status.outcome" in undefined[0]["suggestion"]

    def test_block_level_precondition_phantom_is_attributed_to_block(self):
        """A phantom in a block-level precondition (kept on the block per R25)
        surfaces via the synthetic block-keyed classification entry as an
        undefined_name error attributed to the block id."""
        state = QMLState(
            {
                "title": "block-phantom",
                "blocks": [
                    {
                        "id": "emp",
                        "kind": "Group",
                        "title": "Employment",
                        "precondition": [{"predicate": "employment_status == 1"}],
                    }
                ],
                "items": [
                    {
                        "id": "q_emp",
                        "blockId": "emp",
                        "kind": "Question",
                        "title": "Employed?",
                        "input": {"control": "Radio", "labels": {1: "Yes", 2: "No"}},
                    }
                ],
            }
        )
        undefined = [i for i in ValidationProcessor(state).to_issues() if i["type"] == "undefined_name"]
        assert len(undefined) == 1, f"expected one block-level undefined_name issue, got {undefined}"
        issue = undefined[0]
        assert issue["item_id"] == "emp"
        assert issue["severity"] == "error"
        assert "employment_status" in issue["message"]


@pytest.mark.integration
class TestNoneUnsafeReferenceLint:
    """#659: ordering against an item that may never have been asked.

    An unasked item's outcome is None. Equality survives that; ordering and
    arithmetic raise, and the runtime then skips the gated item or accepts the
    answer unchecked. The lint's whole value is telling those two apart, so
    every test here pairs a flagged shape with the safe shape it resembles.
    """

    def _findings(self) -> list[dict[str, Any]]:
        return [
            i
            for i in _processor("lint_none_unsafe_reference.qml").to_issues()
            if i["type"] == "none_unsafe_reference"
        ]

    def test_ordering_on_a_conditional_item_is_flagged(self):
        """Both the postcondition and the precondition shape, at warning severity."""
        findings = self._findings()
        assert {i["item_id"] for i in findings} == {"q_age", "q_gated"}
        assert {i["severity"] for i in findings} == {"warning"}

    def test_message_names_both_items_and_the_suggestion_offers_the_guard(self):
        """The author needs to know WHICH reference is unsafe, not just that one is."""
        finding = next(i for i in self._findings() if i["item_id"] == "q_age")
        assert "q_dx_age.outcome" in finding["message"]
        assert "not asked on every path" in finding["message"]
        assert "q_dx_age.outcome is None or" in finding["suggestion"]

    def test_none_safe_shapes_are_silent(self):
        """The three ways to reference a conditional item correctly.

        Equality (``!= 1``), an explicit ``is not None`` guard, and ordering
        against an item Z3 proves ALWAYS-reachable. Asserted as absences from
        the same fixture as the positives, so a lint that fired on everything
        could not pass the class.
        """
        flagged = {i["item_id"] for i in self._findings()}
        assert "q_equality" not in flagged
        assert "q_guarded" not in flagged
        assert "q_always" not in flagged

    def test_the_suggested_guard_does_not_re_trip_the_lint(self):
        """A remedy that reproduces the finding is not a remedy.

        The suggestion wraps the predicate in ``Y.outcome is None or …``, which
        leaves the ordering comparison in the AST — so the lint has to read the
        None test as the author's acknowledgement rather than count operators.
        """
        assert _none_unsafe_item_references(
            "q_dx_age.outcome is None or q_age.outcome >= q_dx_age.outcome"
        ) == {"q_age"}

    def test_chained_comparison_reports_only_the_ordering_half(self):
        """``a == b < c`` raises on b and c, never on a."""
        assert _none_unsafe_item_references("q_a.outcome == q_b.outcome < q_c.outcome") == {
            "q_b",
            "q_c",
        }

    def test_arithmetic_operands_count_as_unsafe(self):
        """``None + 1`` raises exactly as ``None > 1`` does."""
        assert _none_unsafe_item_references("q_a.outcome + q_b.outcome > 3") == {"q_a", "q_b"}

    def test_an_unparseable_predicate_yields_nothing(self):
        """The syntax error is another lint's finding; guessing at a broken AST
        would stack noise on top of it. Matches ``_scan_predicate``'s stance in
        ``static_builder``."""
        assert _none_unsafe_item_references("q_a.outcome >=") == set()

    def test_the_guard_points_the_way_the_runtime_fails(self):
        """A precondition guard must EXCLUDE the unasked case; a postcondition
        guard must ADMIT it.

        The two runtime directions are opposite (see
        ``_UNEVALUATABLE_CONDITION_POLICY``), so one guard form cannot serve
        both. Emitting the postcondition form for a precondition writes #658
        back into the remedy: ``Y.outcome is None or <gate>`` is TRUE for
        exactly the respondents the gate excludes, so the module is
        administered to all of them.
        """
        findings = {i["item_id"]: i["suggestion"] for i in self._findings()}
        assert "is not None and (q_dx_age.outcome >= 40)" in findings["q_gated"]
        assert "is None or (q_age.outcome >= q_dx_age.outcome)" in findings["q_age"]

    def test_the_guard_is_parenthesised(self):
        """``and`` binds tighter than ``or``, so an unparenthesised precondition
        guard lets the unguarded branch through.

        ``A is not None and X or Y`` parses as ``(A is not None and X) or Y``,
        which is True whenever Y is — the guard is bypassed entirely.
        """
        suggestion = {i["item_id"]: i["suggestion"] for i in self._findings()}["q_gated"]
        guard = suggestion.split("'")[1]
        assert eval(guard.replace("q_dx_age.outcome", "None"), {}, {}) is False

    def test_one_block_level_condition_yields_one_finding(self):
        """A block condition is composed onto every member, so the naive loop
        reports it once per member — N problems that are one line in one block,
        each keyed to an item that declares nothing."""
        issues = [
            i
            for i in _processor("lint_none_unsafe_block_gate.qml").to_issues()
            if i["type"] == "none_unsafe_reference"
        ]
        assert len(issues) == 1
        assert issues[0]["item_id"] == "b_gated"
        assert "block 'b_gated'" in issues[0]["message"]


def _item(item_id: str, extra: str = "") -> str:
    """One Radio item for the inline #1024 questionnaires; *extra* is YAML
    at the item's key indentation (precondition / codeBlock)."""
    return (
        f"        - id: {item_id}\n          kind: Question\n          title: {item_id}\n"
        f"{extra}          input:\n            control: Radio\n"
        f"            labels:\n              2: Low\n              9: High\n"
    )


def _gate(predicate: str) -> str:
    return f'          precondition:\n            - predicate: "{predicate}"\n              hint: h\n'


def _code(line: str) -> str:
    return "          codeBlock: |\n" + "".join(f"            {x}\n" for x in line.split("\n"))


def _uninitialized_read_issues(*items: str, init: str = "", blocks: str = "") -> list[dict]:
    """Every ``uninitialized_read`` issue the questionnaire yields. *items* go in
    one ``main`` block; *blocks* is extra block YAML appended after it."""
    qml = (
        "questionnaire:\n  title: t\n"
        + (f'  codeInit: "{init}"\n' if init else "")
        + "  blocks:\n    - id: main\n      items:\n"
        + "".join(items)
        + blocks
    )
    processor = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(qml)))
    return [i for i in processor.to_issues() if i["type"] == "uninitialized_read"]


def _uninitialized_reads(*items: str, init: str = "") -> set[tuple[str, str]]:
    """(reader, variable) for every ``uninitialized_read`` the questionnaire yields."""
    return {
        (i["item_id"], i["message"].split("variable '")[1].split("'")[0])
        for i in _uninitialized_read_issues(*items, init=init)
    }


@pytest.mark.integration
class TestUninitializedVariableRead:
    """#1024: a variable read where no assignment is guaranteed to have run.

    ``undefined_name`` knows only whether a name is bound ANYWHERE; this lint
    asks, per read, whether a respondent can reach it with no earlier assigner
    having run — path-sensitively, so a read gated like its assignment stays
    silent. Every flagged shape is paired with the safe one it resembles.
    """

    def test_a_read_before_its_only_assignment_is_flagged(self):
        found = _uninitialized_reads(
            _item("q_b", _gate("threshold > 10")), _item("q_z", _code("threshold = 20"))
        )
        assert found == {("q_b", "threshold")}

    def test_a_one_branch_assignment_is_flagged(self):
        found = _uninitialized_reads(
            _item("q_b", _code("if q_b.outcome > 5:\n    risk = 1")),
            _item("q_c", _gate("risk == 1")),
        )
        assert found == {("q_c", "risk")}

    def test_an_assigner_its_own_gate_can_skip_is_flagged(self):
        found = _uninitialized_reads(
            _item("q_a"),
            _item("q_z", _gate("q_a.outcome == 2") + _code("threshold = 20")),
            _item("q_b", _gate("threshold > 10")),
        )
        assert found == {("q_b", "threshold")}

    def test_a_read_gated_like_its_assignment_is_not_flagged(self):
        found = _uninitialized_reads(
            _item("q_b", _code("if q_b.outcome > 5:\n    risk = 1")),
            _item("q_c", _gate("q_b.outcome > 5 and risk == 1")),
        )
        assert found == set()

    def test_an_earlier_unconditional_assignment_is_not_flagged(self):
        found = _uninitialized_reads(
            _item("q_b", _code("risk = 1")), _item("q_c", _gate("risk == 1"))
        )
        assert found == set()

    def test_a_read_after_its_own_assignment_in_one_block_is_not_flagged(self):
        found = _uninitialized_reads(
            _item("q_b", _code("t = 1\nu = t + 1")), _item("q_c", _gate("u == 2"))
        )
        assert found == set()

    def test_both_branches_assigning_is_not_flagged(self):
        found = _uninitialized_reads(
            _item("q_b", _code("if q_b.outcome > 5:\n    risk = 1\nelse:\n    risk = 0")),
            _item("q_c", _gate("risk == 1")),
        )
        assert found == set()

    def test_a_codeinit_default_exempts_the_variable(self):
        found = _uninitialized_reads(
            _item("q_b", _code("if q_b.outcome > 5:\n    risk = 1")),
            _item("q_c", _gate("risk == 1")),
            init="risk = 0",
        )
        assert found == set()

    def test_a_reader_gate_z3_cannot_express_is_not_judged(self):
        """A reader gate the solver drops would read as True and flag a read the
        gate protects; the lint says nothing rather than something false."""
        found = _uninitialized_reads(
            _item("q_b", _code("if q_b.outcome > 5:\n    risk = 1")),
            _item("q_c", _gate("str(q_b.outcome) == '9' and risk == 1")),
        )
        assert found == set()

    def test_a_comprehension_local_is_not_a_read(self):
        found = _uninitialized_reads(
            _item("q_b", _code("x = 1")),
            _item("q_c", _gate("any(x > 1 for x in [q_b.outcome])")),
            _item("q_z", _code("x = 2")),
        )
        assert found == set()

    def test_complementary_one_branch_assignments_are_not_flagged(self):
        found = _uninitialized_reads(
            _item(
                "q_b",
                _code("if q_b.outcome > 5:\n    risk = 1\nif q_b.outcome <= 5:\n    risk = 0"),
            ),
            _item("q_c", _gate("risk == 1")),
        )
        assert found == set()

    def test_a_loop_beside_a_one_branch_assignment_counts_as_assigning(self):
        found = _uninitialized_reads(
            _item("q_b", _code("if q_b.outcome > 5:\n    risk = 1\nfor k in [1]:\n    risk = k")),
            _item("q_c", _gate("risk == 1")),
        )
        assert found == set()

    def test_a_block_condition_is_reported_once_against_the_block(self):
        issues = _uninitialized_read_issues(
            _item("q_b", _code("if q_b.outcome > 5:\n    risk = 1")),
            blocks=(
                "    - id: gated\n      precondition:\n"
                '        - predicate: "risk == 1"\n          hint: h\n      items:\n'
                + _item("q_c")
                + _item("q_d")
                + _item("q_e")
            ),
        )
        assert [i["item_id"] for i in issues] == ["gated"]
        assert "block 'gated'" in issues[0]["message"]

    def test_the_message_names_what_the_runtime_does_at_each_site(self):
        pre, post = (
            _uninitialized_read_issues(
                _item("q_b", _gate("threshold > 10")), _item("q_z", _code("threshold = 20"))
            )[0],
            _uninitialized_read_issues(
                _item(
                    "q_b",
                    '          postcondition:\n            - predicate: "x > 0"\n'
                    "              hint: h\n" + _code("x = 1"),
                )
            )[0],
        )
        assert "skipped (recorded degraded)" in pre["message"]
        assert "accepted unchecked (recorded critical" in post["message"]
        assert "its own codeBlock" in post["message"]

    def test_the_finding_is_a_warning(self):
        finding = _uninitialized_read_issues(
            _item("q_b", _gate("threshold > 10")), _item("q_z", _code("threshold = 20"))
        )[0]
        assert finding["severity"] == "warning"
        assert "codeInit" in finding["suggestion"]


@pytest.mark.integration
class TestDuplicateIdLint:
    """#2448: ids key every condition, outcome and dataset column, so a block
    id or an item id used twice leaves which one a reference means undefined.
    A validator error, not a load refusal: the publish gate refuses the
    document, while a stored one that already carries a duplicate still loads.
    """

    @staticmethod
    def _document(blocks: list[tuple[str, list[str]]]) -> str:
        """A QML document with one Editbox Question per item id, per block."""
        return _dump_yaml(
            {
                "qmlVersion": "2.0",
                "questionnaire": {
                    "title": "Dup",
                    "blocks": [
                        {
                            "id": block_id,
                            "title": block_id,
                            "items": [
                                {
                                    "id": item_id,
                                    "kind": "Question",
                                    "title": f"{item_id}?",
                                    "input": {"control": "Editbox", "min": 0, "max": 10},
                                }
                                for item_id in item_ids
                            ],
                        }
                        for block_id, item_ids in blocks
                    ],
                },
            }
        )

    def _duplicates(self, blocks: list[tuple[str, list[str]]]) -> list[dict[str, Any]]:
        result = evaluate_publish_gate_content(self._document(blocks))
        return [i for i in result.issues if i["type"] == "duplicate_id"]

    def test_duplicate_block_id(self):
        """The issue's document: block ``b_one`` twice, each holding ``q_a``."""
        result = evaluate_publish_gate_content(self._document([("b_one", ["q_a"]), ("b_one", ["q_a"])]))

        assert not result.ok
        findings = {i["item_id"]: i for i in result.issues if i["type"] == "duplicate_id"}
        assert set(findings) == {"b_one", "q_a"}
        assert findings["b_one"]["severity"] == "error"
        assert "Block id 'b_one'" in findings["b_one"]["message"]
        assert "blocks 1 and 2" in findings["b_one"]["message"]

    def test_duplicate_item_id(self):
        """Across blocks and within one block, every position is named."""
        across = self._duplicates([("b_one", ["q_a"]), ("b_two", ["q_x", "q_a"])])
        assert len(across) == 1 and across[0]["severity"] == "error"
        assert "Item id 'q_a'" in across[0]["message"]
        assert "items 1 and 3" in across[0]["message"]
        assert "'b_one' and 'b_two'" in across[0]["message"]

        within = self._duplicates([("b_one", ["q_a", "q_b", "q_a", "q_a"])])
        assert len(within) == 1
        assert "items 1, 3 and 4" in within[0]["message"]
        assert "block 'b_one'" in within[0]["message"]

    def test_the_document_still_loads(self):
        """A stored questionnaire with a duplicate keeps loading: the refusal
        is the publish gate's, never the loader's."""
        data = QMLLoader(schema_path=None).load_from_string(self._document([("b", ["q_a", "q_a"])]))
        assert [item["id"] for item in data["items"]] == ["q_a", "q_a"]

    def test_distinct_ids_are_silent(self):
        assert self._duplicates([("b_one", ["q_a"]), ("b_two", ["q_b"])]) == []


@pytest.mark.integration
class TestQuestionnaireLevelConditionLint:
    """#559: a root-level condition key that nothing evaluates.

    Conditions are composed from the block and the item only. The schema
    advertised two root-level keys no layer ever read, so an author who wrote
    one got a gate that silently enforced nothing. The keys are gone from the
    schema at 2.4.1; this lint exists because the schema does not reject
    unknown keys, so removal alone would leave the same silence.
    """

    def _issues(self, raw: dict) -> list[dict[str, Any]]:
        loader = QMLLoader(schema_path=None)
        state = QMLState(loader.load_from_string(_dump_yaml(raw)))
        return [
            i for i in ValidationProcessor(state).to_issues()
            if i["type"] == "questionnaire_level_condition"
        ]

    def _questionnaire(self, **root) -> dict:
        return {
            "questionnaire": {
                "title": "Root-level gate",
                **root,
                "blocks": [
                    {
                        "id": "main",
                        "kind": "Group",
                        "items": [
                            {
                                "id": "q1",
                                "kind": "Question",
                                "title": "First",
                                "input": {"control": "Radio", "labels": {1: "A", 2: "B"}},
                            }
                        ],
                    }
                ],
            }
        }

    def test_a_root_level_precondition_is_flagged(self):
        issues = self._issues(
            self._questionnaire(precondition=[{"predicate": "1 == 1", "hint": "never runs"}])
        )
        assert len(issues) == 1
        assert issues[0]["severity"] == "warning"
        assert "precondition" in issues[0]["message"]
        assert "never runs" in issues[0]["message"]

    def test_a_root_level_postcondition_is_flagged(self):
        issues = self._issues(
            self._questionnaire(postcondition=[{"predicate": "1 == 1", "hint": "never runs"}])
        )
        assert len(issues) == 1
        assert "postcondition" in issues[0]["message"]

    def test_both_keys_yield_one_finding_each(self):
        """Two dead keys are two defects, not one — each needs its own move."""
        issues = self._issues(
            self._questionnaire(
                precondition=[{"predicate": "1 == 1", "hint": "a"}],
                postcondition=[{"predicate": "2 == 2", "hint": "b"}],
            )
        )
        assert len(issues) == 2

    def test_a_questionnaire_with_neither_key_is_silent(self):
        """The negative control: a lint that fired on every questionnaire would
        pass all three tests above."""
        assert self._issues(self._questionnaire()) == []

    def test_block_level_conditions_are_not_flagged(self):
        """Block-level conditions ARE evaluated (composed before each item's
        own), so flagging them would be exactly backwards."""
        raw = self._questionnaire()
        raw["questionnaire"]["blocks"][0]["precondition"] = [
            {"predicate": "1 == 1", "hint": "this one really runs"}
        ]
        assert self._issues(raw) == []


@pytest.mark.integration
class TestHygieneLints:
    """U3: write-only, pass-through-alias, and duplicate-input-bound WARNs.

    All three come from ``lint_hygiene.qml`` (a single fixture exercising every
    positive and negative case), plus one inline state for the tighter-bound
    negative that would otherwise inflate the fixture's local-postcondition count.
    """

    def test_pass_through_alias_warns_with_outcome_suggestion(self):
        """AE5: `num_children = q_a1_num_children.outcome`, read once → one
        pass_through_alias warning suggesting the direct outcome reference."""
        issues = _processor("lint_hygiene.qml").to_issues()
        alias = [i for i in issues if i["type"] == "pass_through_alias"]
        assert len(alias) == 1, f"expected exactly one alias warning, got {alias}"
        issue = alias[0]
        assert issue["severity"] == "warning"
        assert "num_children" in issue["message"]
        assert "q_a1_num_children.outcome" in issue["suggestion"]

    def test_transformed_derivation_is_not_an_alias(self):
        """`months = q_age.outcome * 12` transforms the outcome → not an alias."""
        alias = [
            i for i in _processor("lint_hygiene.qml").to_issues()
            if i["type"] == "pass_through_alias"
        ]
        assert all("months" not in i["message"] for i in alias)

    def test_two_producers_are_not_an_alias(self):
        """`status` has two mutually exclusive producers → consolidation, not an
        alias (exempt)."""
        alias = [
            i for i in _processor("lint_hygiene.qml").to_issues()
            if i["type"] == "pass_through_alias"
        ]
        assert all("status" not in i["message"] for i in alias)

    def test_write_only_variable_warns(self):
        """`path` is assigned in two codeBlocks and never read → write_only WARN."""
        issues = _processor("lint_hygiene.qml").to_issues()
        write_only = [i for i in issues if i["type"] == "write_only_variable"]
        assert len(write_only) == 1, f"expected one write_only warning, got {write_only}"
        assert write_only[0]["severity"] == "warning"
        assert "path" in write_only[0]["message"]

    def test_read_variables_are_not_write_only(self):
        """num_children / months / status are read somewhere → not write-only."""
        write_only = [
            i for i in _processor("lint_hygiene.qml").to_issues()
            if i["type"] == "write_only_variable"
        ]
        for name in ("num_children", "months", "status"):
            assert all(name not in i["message"] for i in write_only)

    def test_duplicate_input_bound_warns(self):
        """q_pct's postcondition restates the Slider's exact min/max → WARN."""
        issues = _processor("lint_hygiene.qml").to_issues()
        dup = [i for i in issues if i["type"] == "duplicate_input_bound"]
        assert len(dup) == 1, f"expected one duplicate_input_bound warning, got {dup}"
        assert dup[0]["severity"] == "warning"
        assert dup[0]["item_id"] == "q_pct"

    def test_relational_postcondition_is_not_duplicate_bound(self):
        """A postcondition referencing another item (q_falls <= q_total_falls) is
        never flagged duplicate_input_bound even though a bound is involved."""
        dup = [
            i for i in _processor("lint_hygiene.qml").to_issues()
            if i["type"] == "duplicate_input_bound"
        ]
        assert all(i["item_id"] != "q_falls" for i in dup)

    def test_tighter_bound_local_postcondition_not_flagged(self):
        """A local postcondition tighter than the control min (`own.outcome >= 1`
        over a min=0 control) restates nothing exactly → not duplicate_input_bound.

        Kept inline rather than in lint_hygiene.qml: embedding a second local
        postcondition there would make its local-postcondition count 2 and break
        the `relational: 2, local: 1` coverage assertion.
        """
        state = QMLState(
            {
                "title": "tighter-bound",
                "blocks": [{"id": "b", "kind": "Group", "title": "B"}],
                "items": [
                    {
                        "id": "q_score",
                        "blockId": "b",
                        "kind": "Question",
                        "title": "Score",
                        "input": {"control": "Slider", "min": 0, "max": 100},
                        "postcondition": [{"predicate": "q_score.outcome >= 1"}],
                    }
                ],
            }
        )
        dup = [i for i in ValidationProcessor(state).to_issues() if i["type"] == "duplicate_input_bound"]
        assert dup == [], f"a tighter bound must not be flagged, got {dup}"

    def test_hygiene_only_file_has_no_errors(self):
        """Scenario 7: every hygiene finding is a warning, so a file with only
        hygiene issues yields no error-severity issue (stays is_valid=True through
        Portor's error-only gate)."""
        errors = [i for i in _processor("lint_hygiene.qml").to_issues() if i["severity"] == "error"]
        assert errors == [], f"hygiene fixture produced errors: {errors}"

    def test_hygiene_issues_carry_contract_keys(self):
        """Every issue (including the three new warning types) has exactly the
        five MCP-contract keys."""
        expected_keys = {"item_id", "severity", "type", "message", "suggestion"}
        for issue in _processor("lint_hygiene.qml").to_issues():
            assert set(issue.keys()) == expected_keys


#: The fixtures whose hygiene findings reordered across hash seeds (#1138).
_SEED_SENSITIVE_FIXTURES = (
    "defect_unsupported_python.qml",
    "lint_hygiene.qml",
    "quality_tautology_only.qml",
)

_ORDER_PROBE = """
import json, logging, sys
logging.disable(logging.CRITICAL)
from askalot_qml.core.qml_loader import QMLLoader
from askalot_qml.core.validation_processor import ValidationProcessor
from askalot_qml.models.qml_state import QMLState
issues = ValidationProcessor(
    QMLState(QMLLoader(schema_path=None).load_from_path(sys.argv[1]))
).to_issues()
print(json.dumps([[i["type"], i["item_id"], i["message"]] for i in issues]))
"""


@pytest.mark.integration
class TestLintOrderIsStable:
    """#1138: the same document yields the same issue list, in the same order,
    whatever ``PYTHONHASHSEED`` the process started with. The census the
    write-only and pass-through-alias lints walk was seeded from a set."""

    @pytest.mark.parametrize("fixture", _SEED_SENSITIVE_FIXTURES)
    def test_issue_order_does_not_depend_on_the_hash_seed(self, fixture):
        import json
        import os
        import subprocess
        import sys

        orders = set()
        for seed in ("1", "2", "3", "5", "8"):
            out = subprocess.run(
                [sys.executable, "-c", _ORDER_PROBE, str(FIXTURES_DIR / fixture)],
                capture_output=True,
                text=True,
                check=True,
                env={**os.environ, "PYTHONHASHSEED": seed},
            ).stdout
            orders.add(out)
        assert len(orders) == 1, f"{fixture}: {len(orders)} different issue orders across seeds"
        hygiene = {t for t, _item, _msg in json.loads(orders.pop())}
        assert hygiene & {"write_only_variable", "pass_through_alias"}, (
            f"{fixture} no longer exercises the census lints"
        )


@pytest.mark.integration
class TestPostconditionCoverageStatistics:
    """U3/R12: relational vs local postcondition counts in stats + report."""

    def test_relational_and_local_counts(self):
        """lint_hygiene.qml has 2 relational (q_falls → item, q_diag_age → var)
        and 1 local (q_pct) item-level postconditions."""
        stats = _processor("lint_hygiene.qml").get_statistics()
        assert stats["relational_postconditions"] == 2
        assert stats["local_postconditions"] == 1

    def test_report_includes_coverage_counts(self):
        """The validation report text carries the coverage counts."""
        report = _processor("lint_hygiene.qml").generate_validation_report()
        assert "Relational: 2" in report
        assert "Local: 1" in report


@pytest.mark.integration
class TestAnOtherLanguageIsNotJudgedByWordLists:
    """#2200: a word list cannot read an "other" language, so it says so instead
    of answering a clean verdict. Uses the English twin: its word-list positives
    are what the lints would otherwise flag."""

    @staticmethod
    def _issues(language: str | None, filename: str = "language_neutral_en.qml"):
        loader = QMLLoader(schema_path=None)
        data = loader.load_from_path(str(FIXTURES_DIR / filename))
        processor = ValidationProcessor(QMLState(data), language=language)
        return processor, processor.to_issues(deep=True)

    def test_the_word_lists_are_replaced_by_one_notice(self):
        _, issues = self._issues("it")
        kinds = [i["type"] for i in issues]
        assert "combinable_none_option" not in kinds
        assert "comment_titled_as_question" not in kinds
        notices = [i for i in issues if i["type"] == "language_not_judged"]
        assert len(notices) == 1
        assert notices[0]["severity"] == "warning"
        assert "Italian (it)" in notices[0]["message"]
        assert "combinable_none_option" in notices[0]["message"]

    @pytest.mark.parametrize("language", [None, "en", "de-AT"])
    def test_a_supported_language_or_none_keeps_the_word_lists(self, language):
        _, issues = self._issues(language)
        kinds = [i["type"] for i in issues]
        assert "language_not_judged" not in kinds
        assert kinds.count("combinable_none_option") == 3
        assert kinds.count("comment_titled_as_question") == 3

    def test_z3_is_the_same_in_any_language(self):
        other, _ = self._issues("pt-BR")
        none, _ = self._issues(None)
        assert other.get_item_classifications() == none.get_item_classifications()

    def test_a_question_mark_in_a_comment_is_still_flagged(self):
        data = QMLLoader(schema_path=None).load_from_string(
            """
questionnaire:
  title: "Indagine"
  blocks:
    - id: b
      items:
        - id: c_nome
          kind: Comment
          title: "Come si chiama? (Cognome, Nome)"
        - id: c_scriva
          kind: Comment
          title: "Scriva il suo nome qui sotto."
"""
        )
        issues = ValidationProcessor(QMLState(data), language="it").to_issues()
        assert {i["item_id"] for i in issues if i["type"] == "comment_titled_as_question"} == {"c_nome"}

    def test_no_notice_when_nothing_would_have_been_read(self):
        """A questionnaire with no Comment and no Checkbox gives the word lists nothing to read."""
        data = QMLLoader(schema_path=None).load_from_string(
            """
questionnaire:
  title: "Indagine"
  blocks:
    - id: b
      items:
        - id: q_eta
          kind: Question
          title: "Quanti anni ha?"
          input:
            control: Editbox
            min: 18
            max: 99
"""
        )
        issues = ValidationProcessor(QMLState(data), language="it").to_issues()
        assert "language_not_judged" not in [i["type"] for i in issues]

    def test_a_malformed_language_is_refused(self):
        loader = QMLLoader(schema_path=None)
        data = loader.load_from_path(str(FIXTURES_DIR / "language_neutral_en.qml"))
        with pytest.raises(ValueError, match="BCP-47"):
            ValidationProcessor(QMLState(data), language="english")

    def test_the_publish_gate_passes_the_language_on_without_changing_ok(self):
        from askalot_qml.core.publish_gate import ISSUE_TYPE_LABELS, evaluate_publish_gate_content

        content = (FIXTURES_DIR / "language_neutral_en.qml").read_text(encoding="utf-8")
        plain = evaluate_publish_gate_content(content)
        other = evaluate_publish_gate_content(content, language="it")
        assert other.ok == plain.ok
        assert [i["type"] for i in other.issues].count("language_not_judged") == 1
        assert "language_not_judged" in ISSUE_TYPE_LABELS


@pytest.mark.integration
class TestLanguageNeutralVerdicts:
    """#1973 R10 / #2106 R5: a questionnaire's language never changes a verdict.

    ``language_neutral_en.qml`` and ``language_neutral_<code>.qml`` for every
    other supported locale are one instrument in several languages. Z3 never
    sees text, so its side holds by construction; the advisory lints read
    titles and labels, so they hold only while every supported language has
    its alternations, and while no "none" pattern catches a non-substantive
    option ("No sé", "Keine Angabe", "Aucune idée") in any of them.
    """

    @staticmethod
    @functools.cache
    def _verdicts(language: str) -> tuple[dict[str, Any], list[tuple[str, str, str]]]:
        processor = _processor(f"language_neutral_{language}.qml")
        issues = [(i["item_id"], i["severity"], i["type"]) for i in processor.to_issues(deep=True)]
        return processor.get_item_classifications(), issues

    def test_every_supported_locale_has_a_twin(self):
        """A locale added to SUPPORTED_LOCALES without its twin fixture fails
        here, rather than leaving its lint coverage unproven."""
        missing = [
            code
            for code in SUPPORTED_LOCALES
            if not (FIXTURES_DIR / f"language_neutral_{code}.qml").is_file()
        ]
        assert not missing, f"no language_neutral_<code>.qml for: {missing}"

    @pytest.mark.parametrize("language", TRANSLATED_LOCALES)
    def test_z3_classifications_are_identical(self, language):
        assert self._verdicts(language)[0] == self._verdicts("en")[0]

    @pytest.mark.parametrize("language", TRANSLATED_LOCALES)
    def test_issues_are_identical(self, language):
        """Compared by item, severity and type: the messages quote the titles."""
        assert self._verdicts(language)[1] == self._verdicts("en")[1]

    @pytest.mark.parametrize("language", SUPPORTED_LOCALES)
    def test_the_text_lints_fire_on_each_language(self, language):
        """The comparison above is not vacuous: each language flags exactly the
        fixture's positives and leaves its negatives (the non-substantive
        options of q_channels and q_trust among them) alone."""
        _, issues = self._verdicts(language)
        flagged = {(item_id, kind) for item_id, _, kind in issues}
        assert {item_id for item_id, kind in flagged if kind == "combinable_none_option"} == {
            "q_insurance",
            "q_symptoms",
            "q_vehicles",
        }
        assert {item_id for item_id, kind in flagged if kind == "comment_titled_as_question"} == {
            "c_postcode",
            "c_contact",
            "c_list",
        }

    @pytest.mark.parametrize(
        ("label", "denies"),
        [
            ("No vehicle", True),
            ("Ningún vehículo", True),
            ("Aucun", True),
            ("Kein Fahrzeug", True),
            ("Don't know", False),
            ("Prefer not to say", False),
            ("Nem tudom", False),
            ("No sé", False),
            ("No lo sé", False),
            ("No aplica", False),
            ("Ne sais pas", False),
            ("Sans opinion", False),
            ("Aucune idée", False),
            ("Weiß nicht", False),
            ("Keine Angabe", False),
            ("Keine Ahnung", False),
            ("No estoy seguro", False),
            ("No recuerdo", False),
            ("No lo sabe", False),
            ("No opina", False),
            ("Ninguna opinión", False),
            ("Aucun avis", False),
            ("Aucune opinion", False),
        ],
    )
    def test_none_label_reads_denials_not_non_answers(self, label, denies):
        """A leading denial reads as "none" in every language; a "don't know"
        or "no answer" option never does, though several share its stem."""
        assert bool(_CHECKBOX_NONE_LABEL.search(label)) is denies

    @pytest.mark.parametrize(
        ("title", "asks"),
        [
            ("Fill in your name.", True),
            ("Rellene su nombre.", True),
            ("Introduzca su nombre.", True),
            ("Remplissez le formulaire.", True),
            ("Veuillez saisir votre nom.", True),
            ("Füllen Sie das Formular aus.", True),
            ("Geben Sie Ihr Alter ein.", True),
            ("Hinweis: Geben Sie keine persönlichen Daten an.", False),
            ("Tragen Sie hier nichts ein.", False),
            ("Bitte tragen Sie ein Namensschild.", False),
            ("Bitte tragen Sie Ihren Namen ein.", True),
            ("Geben Sie an, wie oft Sie pendeln.", True),
            ("Bitte lesen Sie die Anweisungen.", False),
        ],
    )
    def test_inscription_verbs_cover_every_language(self, title, asks):
        """"Fill in" and "enter" read as a request to write in every language;
        an instruction NOT to write, or to read, does not."""
        assert bool(_COMMENT_ASKS_INSCRIPTION.search(title)) is asks


@pytest.mark.integration
class TestAuthoringLints:
    """#532: a Comment titled as a request, and a Roster subject that cannot answer.

    Both come from ``lint_comment_title.qml``, a single fixture carrying every
    positive and negative case, so a predicate that widens too far fails on the
    negatives rather than passing silently.
    """

    def test_comment_with_question_mark_warns(self):
        """A Comment carries no outcome, so a '?' in its title asks for something
        the item cannot record — even when the mark is mid-title, as in
        'What is this person's name? (Last name, First name, MI)'."""
        issues = _processor("lint_comment_title.qml").to_issues()
        flagged = {
            i["item_id"] for i in issues if i["type"] == "comment_titled_as_question"
        }
        assert "q_ask_name" in flagged

    def test_comment_with_inscription_verb_warns(self):
        """'Please print …' asks for something written down and carries no
        question mark — the shape a trailing-'?' rule would miss entirely."""
        issues = _processor("lint_comment_title.qml").to_issues()
        asked = [
            i
            for i in issues
            if i["type"] == "comment_titled_as_question" and i["item_id"] == "q_ask_contact"
        ]
        assert len(asked) == 1, f"expected one warning for q_ask_contact, got {asked}"
        assert asked[0]["severity"] == "warning"
        # The suggestion has to name BOTH repairs: the item may be meant to
        # collect an answer, or meant not to ask at all.
        assert "Textarea" in asked[0]["suggestion"]
        assert "reword" in asked[0]["suggestion"]

    def test_instructional_comments_are_not_flagged(self):
        """A Comment EXISTS to instruct. 'Please answer … honestly' and 'Please
        read …' are exactly right, and 'a list of household expenses' uses the
        verb as a noun — none may warn, or the lint fires on correct authoring."""
        issues = _processor("lint_comment_title.qml").to_issues()
        flagged = {
            i["item_id"] for i in issues if i["type"] == "comment_titled_as_question"
        }
        for item_id in (
            "q_instruction",
            "q_instruction_read",
            "q_section_header",
            "q_describes_a_list",
        ):
            assert item_id not in flagged, f"{item_id} was flagged but is correct authoring"

    def test_question_titled_with_a_question_mark_is_not_flagged(self):
        """The lint is Comment-only: a Question asking a question is the point."""
        issues = _processor("lint_comment_title.qml").to_issues()
        flagged = {
            i["item_id"] for i in issues if i["type"] == "comment_titled_as_question"
        }
        assert "q_real_question" not in flagged

    def test_roster_subject_naming_a_comment_warns(self):
        """subjectFrom names the item whose ANSWER titles each iteration. A
        Comment supplies none, so the subject can never resolve and
        FlowProcessor falls back to the static label forever — silently."""
        issues = _processor("lint_comment_title.qml").to_issues()
        subject = [i for i in issues if i["type"] == "roster_subject_not_answerable"]
        assert len(subject) == 1, f"expected one subjectFrom warning, got {subject}"
        issue = subject[0]
        assert issue["severity"] == "warning"
        # Owned by the BLOCK: the defect is the roster's declaration, not the
        # Comment's own authoring.
        assert issue["item_id"] == "b_broken_roster"
        assert "q_roster_note" in issue["message"]
        assert "Comment" in issue["message"]

    def test_roster_subject_naming_an_answerable_item_is_not_flagged(self):
        """b_good_roster points at a Textarea Question inside itself — correct."""
        issues = _processor("lint_comment_title.qml").to_issues()
        flagged = {
            i["item_id"] for i in issues if i["type"] == "roster_subject_not_answerable"
        }
        assert "b_good_roster" not in flagged

    def test_authoring_lints_never_flip_is_valid(self):
        """Both are advisory: an instrument that runs, just not as its wording
        promises. Portor's gate is error-only, so a warning here must not reach
        it — an authoring nit that blocked publishing would be worse than the nit."""
        issues = _processor("lint_comment_title.qml").to_issues()
        assert [i for i in issues if i["type"] == "comment_titled_as_question"]
        assert [i for i in issues if i["type"] == "roster_subject_not_answerable"]
        assert not [i for i in issues if i["severity"] == "error"]


@functools.cache
def _lint_559_issues() -> tuple[dict[str, Any], ...]:
    """``lint_authoring_559.qml``'s issues, validated once for the whole class."""
    return tuple(_processor("lint_authoring_559.qml").to_issues())


def _flagged(issue_type: str) -> dict[str, list[dict[str, Any]]]:
    """``lint_authoring_559.qml``'s issues of one type, grouped by item."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for issue in _lint_559_issues():
        if issue["type"] == issue_type:
            grouped.setdefault(issue["item_id"], []).append(issue)
    return grouped


@pytest.mark.integration
class TestDemoInstrumentAuthoringLints:
    """#559: three defects the Demo-instrument review found by reading.

    All three come from ``lint_authoring_559.qml``, which carries each lint's
    positive next to the shapes it must leave alone, so a rule that widens
    fails on a negative instead of passing on the positive alone.
    """

    def test_self_assignment_warns_once_naming_the_statement(self):
        """``q_building.outcome = q_building.outcome`` (the ACS shape) changes
        nothing, nested under an ``if`` (q_nested) too; ``rooms = rooms + 0``
        and a plain copy are real statements."""
        flagged = _flagged("self_assignment")
        assert set(flagged) == {"q_building", "q_nested"}
        (issue,) = flagged["q_building"]
        assert issue["severity"] == "warning"
        assert "'q_building.outcome'" in issue["message"]

    def test_postcondition_admitting_one_answer_warns(self):
        """A Switch and a two-option Radio each admit one answer, and q_tier's
        two postconditions admit one of three between them: the other answers
        hold the respondent on the item and are never recorded."""
        flagged = _flagged("mandated_answer_postcondition")
        assert set(flagged) == {"q_consent", "q_outsourced", "q_tier"}
        assert "only the answer 3 of 3" in flagged["q_tier"][0]["message"]
        consent = flagged["q_consent"][0]
        assert "only the answer 1 of 2" in consent["message"]
        # The remedy is routing, and it names the gate to write.
        assert "q_consent.outcome == 1" in consent["suggestion"]
        assert "screen-out" in consent["suggestion"]

    def test_postconditions_that_admit_more_or_relate_answers_are_silent(self):
        """Two of three admitted is a real restriction, not a mandate; a numeric
        control is not a choice; a relational rule is a consistency check, even
        one (q_confirm) that admits a single answer for most respondents."""
        flagged = _flagged("mandated_answer_postcondition")
        for item_id in ("q_region", "q_age", "q_match", "q_confirm"):
            assert item_id not in flagged

    def test_combinable_none_option_warns(self):
        """"No health insurance" ticked beside a plan is an answer that
        contradicts itself, and nothing on q_cover refuses it."""
        flagged = _flagged("combinable_none_option")
        (issue,) = flagged["q_cover"]
        assert "bit 4" in issue["message"]
        # The suggested guard must itself satisfy the lint, or the author who
        # follows it is told the same thing again.
        assert "(q_cover.outcome // 4) % 2 == 0 or q_cover.outcome == 4" in issue["suggestion"]

    def test_a_guard_that_still_admits_a_combination_warns(self):
        """The lint reads the guard, not just its presence: '>= 4' lets "None"
        plus Medicare (5) through, so q_cover_leaky still warns."""
        assert "q_cover_leaky" in _flagged("combinable_none_option")

    def test_guarded_unreadable_and_non_denial_options_are_silent(self):
        """The suggested guard clears the lint, on the item or on its block; a
        postcondition reading another item may already exclude the combination;
        "Not sure" denies nothing; a QuestionGroup's list outcome is not a
        bitmask the suggested guard could test."""
        flagged = _flagged("combinable_none_option")
        assert set(flagged) == {"q_cover", "q_cover_leaky"}

    @pytest.mark.parametrize(
        "predicate",
        [
            "q.outcome == 1",
            "q.outcome != 1 and q.outcome != 2",
            "(q.outcome == 1 or 2) == 2",
            "q.outcome == 1 or (1, 2) != [1, 2]",
            "q.outcome in {1, 3}",
            "not (q.outcome // 2) % 2 == 0",
            "q.outcome & 2 == 0",
        ],
    )
    def test_the_interpreter_agrees_with_python(self, predicate):
        """The answer set is read by a small interpreter, so it must agree
        with Python on what Python itself decides — and/or return operands
        and short-circuit, and a tuple is not a list."""
        values = [1, 2, 3]
        expected = {
            v
            for v in values
            if eval(predicate, {"__builtins__": {}}, {"q": SimpleNamespace(outcome=v)})
        }
        assert _admitted_outcomes(predicate, "q", values) == expected

    def test_a_reference_hidden_behind_a_short_circuit_is_still_relational(self):
        """Locality is structural: 'or (False and other.outcome == 1)' never
        evaluates the foreign read, but the rule still names another item."""
        predicate = "q.outcome == 1 or (False and other.outcome == 1)"
        assert _admitted_outcomes(predicate, "q", [1, 2]) is None

    def test_an_evaluation_error_is_silence_not_an_exception(self):
        """to_issues feeds the publish gate, which turns an exception into a
        blocking validation_error — an advisory lint must never refuse a publish."""
        assert _admitted_outcomes('("%" % q.outcome) == "x"', "q", [1, 2]) is None

    def test_none_of_the_three_flips_is_valid(self):
        """Each describes an instrument that runs, so each is a warning: an
        authoring nit that blocked publishing would be worse than the nit."""
        mine = [
            i
            for i in _lint_559_issues()
            if i["type"]
            in {"self_assignment", "mandated_answer_postcondition", "combinable_none_option"}
        ]
        assert {i["type"] for i in mine} == {
            "self_assignment",
            "mandated_answer_postcondition",
            "combinable_none_option",
        }
        assert all(i["severity"] == "warning" for i in mine)


def _scale_doc(items_yaml: str, *, block_yaml: str = "") -> str:
    """One block of ``items_yaml`` (indented as block items), then ``block_yaml`` (whole blocks)."""
    return (
        'qmlVersion: "2.9.0"\n'
        "questionnaire:\n"
        "  title: Scales\n"
        "  blocks:\n"
        "    - id: b\n"
        "      items:\n" + items_yaml + block_yaml
    )


def _rated(item_id: str, labels: list[str], *, codes: list[int] | None = None, scale: str | None = None) -> str:
    """A Radio Question offering ``labels`` under ``codes`` (1..N by default), declaring ``scale`` if given."""
    codes = codes or list(range(1, len(labels) + 1))
    entries = "".join(f'              {code}: "{label}"\n' for code, label in zip(codes, labels, strict=True))
    return (
        f"        - id: {item_id}\n"
        "          kind: Question\n"
        f'          title: "Rate {item_id}"\n'
        + (f"          scale: {scale}\n" if scale else "")
        + "          input:\n"
        "            control: Radio\n"
        "            labels:\n" + entries
    )


def _gated(item_id: str, condition: str, predicate: str) -> str:
    """A Yes/No Question carrying one ``condition`` (precondition/postcondition)."""
    return (
        f"        - id: {item_id}\n"
        "          kind: Question\n"
        f'          title: "Follow {item_id}"\n'
        f"          {condition}:\n"
        f'            - predicate: "{predicate}"\n'
        "          input:\n"
        "            control: Radio\n"
        '            labels: {1: "Yes", 2: "No"}\n'
    )


_OUT_OF_SCALE = "ordered_comparison_with_out_of_scale"
_BIPOLAR_5 = "{polarity: bipolar, points: 5}"


def _scale_issues(items_yaml: str, *, block_yaml: str = "") -> list[dict[str, Any]]:
    """The out-of-scale ordering findings of a document."""
    data = QMLLoader().load_from_string(_scale_doc(items_yaml, block_yaml=block_yaml))
    return [i for i in ValidationProcessor(QMLState(data)).to_issues() if i["type"] == _OUT_OF_SCALE]


AGREE_EN = ["Strongly disagree", "Disagree", "Neither agree nor disagree", "Agree", "Strongly agree"]
AGREE_HU = [
    "Egyáltalán nem értek egyet",
    "Nem értek egyet",
    "Egyet is értek, meg nem is",
    "Egyetértek",
    "Teljes mértékben egyetértek",
]


def _with_dont_know(item_id: str = "q") -> str:
    """A declared five-point item with one out-of-scale answer at code 8."""
    return _rated(item_id, [*AGREE_EN, "Don't know"], codes=[1, 2, 3, 4, 5, 8], scale=_BIPOLAR_5)


@pytest.mark.integration
class TestRatingScaleAuthoringLints:
    """The one advisory finding about a declared rating scale.

    ``ordered_comparison_with_out_of_scale``: ordering the answer of an item
    that has out-of-scale answers admits their codes, which sit above every
    point. The validator reads the codes from the lowered options and never a
    label, so it suggests no declaration from wording.
    """

    def test_ordering_an_answer_with_an_out_of_scale_code_warns(self):
        items = _with_dont_know() + _gated("q_next", "precondition", "q.outcome >= 4")
        (issue,) = _scale_issues(items)
        assert issue["item_id"] == "q_next"
        assert issue["severity"] == "warning"
        assert "q.outcome >= 4" in issue["message"]
        assert "with '>='" in issue["message"]
        assert "codes 8" in issue["message"]
        assert "Don't know" not in issue["message"] + issue["suggestion"]
        assert "q.outcome <= 5" in issue["suggestion"]

    @pytest.mark.parametrize(
        ("predicate", "operator"),
        [
            ("q.outcome > 3", ">"),
            ("3 < q.outcome", ">"),
            ("q.outcome >= 4 or q.outcome <= 1", ">="),
            ("q.outcome >= r.outcome", ">="),
        ],
        ids=["greater", "reversed-sides", "either-side", "against-another-answer"],
    )
    def test_an_ordering_an_out_of_scale_code_can_satisfy_warns(self, predicate, operator):
        items = _with_dont_know() + _gated("q_next", "precondition", predicate)
        (issue,) = _scale_issues(items)
        assert f"with '{operator}'" in issue["message"]

    @pytest.mark.parametrize(
        "predicate",
        ["m.outcome[0][1] >= 4", "m.outcome[0][0] <= 5 and m.outcome[0][1] >= 4"],
        ids=["matrix-cell", "other-cell-bounded"],
    )
    def test_ordering_a_matrix_cell_warns(self, predicate):
        items = (
            "        - id: m\n"
            "          kind: MatrixQuestion\n"
            '          title: "Rate"\n'
            "          rows: [r1]\n"
            "          columns: [c1, c2]\n"
            "          scale: {polarity: bipolar, points: 5}\n"
            "          input:\n"
            "            control: Radio\n"
            "            labels: {1: a, 2: b, 3: c, 4: d, 5: e, 8: f}\n"
        )
        items += _gated("q_next", "precondition", predicate)
        (issue,) = _scale_issues(items)
        # The bound names the cell: bounding the whole answer would compare a
        # matrix with a number.
        assert "'m.outcome[0][1]' with '>='" in issue["message"]
        assert "'and m.outcome[0][1] <= 5'" in issue["suggestion"]

    def test_following_the_suggested_bound_silences_the_warning(self):
        items = (
            "        - id: g\n"
            "          kind: QuestionGroup\n"
            '          title: "Rate"\n'
            "          questions: [one, two]\n"
            "          scale: {polarity: bipolar, points: 5}\n"
            "          input:\n"
            "            control: Radio\n"
            "            labels: {1: a, 2: b, 3: c, 4: d, 5: e, 8: f}\n"
        )
        predicate = "g.outcome[1] >= 4"
        (issue,) = _scale_issues(items + _gated("q_next", "precondition", predicate))
        bound = re.search(r"'and (.+?)'", issue["suggestion"]).group(1)
        assert bound == "g.outcome[1] <= 5"
        assert _scale_issues(items + _gated("q_next", "precondition", f"{predicate} and {bound}")) == []

    @pytest.mark.parametrize(
        "predicate",
        [
            "q.outcome >= 4 and q.outcome <= 5",
            "q.outcome >= 4 and q.outcome not in (8,)",
            "q.outcome <= 2",
            "q.outcome < 5",
            "4 <= q.outcome <= 5",
            "q.outcome == 4",
            "q.outcome != 8",
        ],
        ids=[
            "bounded-above",
            "out-of-scale-excluded",
            "below-the-points",
            "below-the-top",
            "chained-bound",
            "equality",
            "inequality",
        ],
    )
    def test_a_condition_that_admits_no_out_of_scale_code_is_silent(self, predicate):
        items = _with_dont_know() + _gated("q_next", "precondition", predicate)
        assert _scale_issues(items) == []

    def test_every_out_of_scale_code_is_named_and_must_be_left_out(self):
        item = _rated(
            "q", [*AGREE_EN, "Don't know", "Refused"], codes=[1, 2, 3, 4, 5, 8, 9], scale=_BIPOLAR_5
        )
        (issue,) = _scale_issues(item + _gated("q_next", "precondition", "q.outcome >= 4 and q.outcome != 8"))
        assert "codes 8, 9" in issue["message"]

    def test_a_block_condition_warns_once_against_the_block(self):
        block = (
            "    - id: b_follow\n"
            "      precondition:\n"
            '        - predicate: "4 <= q.outcome"\n'
            "      items:\n" + _gated("q_a", "precondition", "True") + _gated("q_b", "precondition", "True")
        )
        issues = _scale_issues(_with_dont_know(), block_yaml=block)
        assert [i["item_id"] for i in issues] == ["b_follow"]

    def test_a_declared_item_with_no_out_of_scale_code_is_silent(self):
        items = _rated("q", AGREE_EN, scale=_BIPOLAR_5) + _gated("q_next", "precondition", "q.outcome >= 4")
        assert _scale_issues(items) == []

    def test_an_undeclared_item_is_silent_even_with_a_high_code(self):
        items = _rated("q", [*AGREE_EN, "Don't know"], codes=[1, 2, 3, 4, 5, 8])
        assert _scale_issues(items + _gated("q_next", "precondition", "q.outcome >= 4")) == []

    @pytest.mark.parametrize("labels", [AGREE_EN, AGREE_HU], ids=["en", "hu"])
    def test_undeclared_agree_disagree_labels_produce_no_finding(self, labels):
        data = QMLLoader().load_from_string(_scale_doc(_rated("q", labels)))
        assert ValidationProcessor(QMLState(data)).to_issues() == []

    def test_the_warning_alone_does_not_block_the_publish_gate(self):
        from askalot_qml.core import evaluate_publish_gate_content

        items = _with_dont_know() + _gated("q_next", "precondition", "q.outcome >= 4")
        result = evaluate_publish_gate_content(_scale_doc(items))
        assert result.ok, result.errors
        assert {i["type"] for i in result.issues} == {_OUT_OF_SCALE}


_CHECKBOX_GATE_QML = """
qmlVersion: "2.0"
questionnaire:
  title: "Checkbox gate"
  blocks:
    - id: b
      title: b
      items:
        - id: q_cb
          kind: Question
          title: "Which apply?"
          input:
            control: Checkbox
            labels: {labels}
        - id: q_gated
          kind: Question
          title: "Follow-up"
          precondition:
            - predicate: "{predicate}"
          input:
            control: Radio
            labels: {{1: "Yes", 2: "No"}}
"""


def _checkbox_gate_errors(
    predicate: str, labels: str = '{1: "A", 2: "B", 8: "D"}'
) -> list[tuple[str, str]]:
    """Error findings for an item gated on a Checkbox (keys {1, 2, 8} by default)."""
    qml = _CHECKBOX_GATE_QML.format(predicate=predicate, labels=labels)
    data = QMLLoader().load_from_string(qml)
    issues = ValidationProcessor(QMLState(data)).to_issues()
    return [(i["type"], i["item_id"]) for i in issues if i["severity"] == "error"]


@pytest.mark.integration
class TestCheckboxBitmaskDomain:
    """#1140: a Checkbox answers the sum of its ticked keys, not one key.

    Enumerating the keys (as for a Radio) made a gate on a real combination
    classify NEVER — an ``unreachable_item`` ERROR, which the publish gate
    refuses — for an instrument that runs correctly.
    """

    @pytest.mark.parametrize(
        "predicate",
        ["q_cb.outcome == 3", "q_cb.outcome == 11", "q_cb.outcome == 0"],
    )
    def test_a_combination_or_nothing_ticked_is_reachable(self, predicate):
        """A+B (3), all three (11) and nothing ticked (0, the control's
        initial value) are all answers the runtime accepts."""
        assert _checkbox_gate_errors(predicate) == []

    @pytest.mark.parametrize(
        "predicate",
        ["q_cb.outcome == 4", "q_cb.outcome == 12", "q_cb.outcome > 11"],
    )
    def test_an_undeclared_bit_or_an_overflow_stays_unreachable(self, predicate):
        """4 is not a declared key and 12 carries it; nothing exceeds 1+2+8.
        Widening the domain to 'any integer' would pass the test above and
        lose these."""
        assert _checkbox_gate_errors(predicate) == [("unreachable_item", "q_gated")]

    def test_every_bit_of_a_longer_undeclared_run_stays_clear(self):
        """Keys {1, 16} leave 2, 4 and 8 undeclared, cleared as ONE run: 5
        (1 + 4) sets its middle bit and 9 (1 + 8) its top bit; 17 is a real
        answer."""
        labels = '{1: "A", 16: "E"}'
        for undeclared in ("q_cb.outcome == 5", "q_cb.outcome == 9"):
            assert _checkbox_gate_errors(undeclared, labels) == [
                ("unreachable_item", "q_gated")
            ]
        assert _checkbox_gate_errors("q_cb.outcome == 17", labels) == []


@pytest.mark.integration
class TestTextareaInPredicateLint:
    """A Textarea outcome referenced in a predicate/codeBlock surfaces as a
    ``textarea_in_predicate`` WARNING.

    A Textarea has a string outcome with no Z3 integer variable. A leaf
    comparing the text with a literal lowers on its own (#2241): a free Bool,
    so a verdict resting on it alone is undecided, or False / True where no
    text equals the literal (a number); the rest of the condition still
    lowers, so a contradiction on a coded answer is still an error. WARNING
    (not error) so stored files that already do this still save. Built from
    inline states — no parity fixture uses a Textarea outcome in logic.
    """

    def _state(self, gate: dict[str, Any]) -> QMLState:
        """One Textarea item plus a second item carrying ``gate`` (a precondition
        or codeBlock referencing — or not — the Textarea outcome)."""
        return QMLState(
            {
                "title": "textarea-lint",
                "blocks": [{"id": "b1", "kind": "Group", "title": "B"}],
                "items": [
                    {
                        "id": "q_comment",
                        "blockId": "b1",
                        "kind": "Question",
                        "title": "Any comments?",
                        "input": {"control": "Textarea"},
                    },
                    {
                        "id": "q_follow",
                        "blockId": "b1",
                        "kind": "Question",
                        "title": "Follow up?",
                        "input": {"control": "Radio", "labels": {1: "Yes", 2: "No"}},
                        **gate,
                    },
                ],
            }
        )

    def test_precondition_referencing_textarea_outcome_warns(self):
        """A precondition on ``q_comment.outcome`` → one textarea_in_predicate
        warning attributed to the referencing item, naming the Textarea item."""
        state = self._state({"precondition": [{"predicate": "q_comment.outcome >= 0"}]})
        issues = ValidationProcessor(state).to_issues()

        textarea = [i for i in issues if i["type"] == "textarea_in_predicate"]
        assert len(textarea) == 1, f"expected one textarea_in_predicate warning, got {issues}"
        issue = textarea[0]
        assert issue["severity"] == "warning"
        assert issue["item_id"] == "q_follow"
        assert "q_comment" in issue["message"]
        assert "precondition" in issue["message"]
        assert set(issue.keys()) == {"item_id", "severity", "type", "message", "suggestion"}

    def test_textarea_outcome_never_referenced_no_warning(self):
        """A Textarea whose outcome is not referenced in any predicate/codeBlock
        yields no textarea_in_predicate warning."""
        state = self._state({})
        issues = ValidationProcessor(state).to_issues()
        assert [i for i in issues if i["type"] == "textarea_in_predicate"] == []

    def test_codeblock_read_of_textarea_outcome_warns(self):
        """A codeBlock reading ``q_comment.outcome`` → one textarea_in_predicate
        warning with condition_kind ``codeBlock``, attributed to the item."""
        state = self._state({"codeBlock": "seen = q_comment.outcome + 1"})
        issues = ValidationProcessor(state).to_issues()

        textarea = [i for i in issues if i["type"] == "textarea_in_predicate"]
        assert len(textarea) == 1, f"expected one textarea_in_predicate warning, got {issues}"
        issue = textarea[0]
        assert issue["severity"] == "warning"
        assert issue["item_id"] == "q_follow"
        assert "codeBlock" in issue["message"]

    def test_a_check_on_the_textareas_own_text_is_undecided_not_an_error(self):
        """``q_comment.outcome != ""`` on the Textarea itself ("please type in an
        answer", #2241) is satisfiable by any text: the model holds no text, so
        the check is undecided, CONSTRAINING (the warning says so), never
        infeasible nor globally false."""
        state = self._state({})
        state.get_item("q_comment")["postcondition"] = [{"predicate": 'q_comment.outcome != ""'}]
        processor = ValidationProcessor(state)
        issues = processor.to_issues()

        assert [i for i in issues if i["severity"] == "error"] == [], issues
        textarea = [i for i in issues if i["type"] == "textarea_in_predicate"]
        assert [(i["item_id"], i["severity"]) for i in textarea] == [("q_comment", "warning")]
        assert processor.get_item_classifications()["q_comment"]["postcondition"] == {
            "invariant": "CONSTRAINING",
            "vacuous": False,
            "global": {"q_globally_true": False, "q_globally_false": False},
        }

    def test_a_gate_on_textarea_text_is_not_proven_unreachable(self):
        """A precondition comparing the text to a literal holds for that text, so
        the item it gates is not proven unreachable (#2241)."""
        state = self._state({"precondition": [{"predicate": 'q_comment.outcome == "yes"'}]})
        issues = ValidationProcessor(state).to_issues()

        assert [i for i in issues if i["severity"] == "error"] == [], issues
        assert [i["type"] for i in issues if i["item_id"] == "q_follow"] == ["textarea_in_predicate"]

    def test_a_contradiction_beside_a_textarea_is_still_an_error(self):
        """An infeasible check on a coded answer stays an error in a questionnaire
        that also reads free text: only the text is left undecided."""
        state = self._state({"postcondition": [{"predicate": "q_follow.outcome == 3"}]})
        state.get_item("q_comment")["postcondition"] = [{"predicate": 'q_comment.outcome != ""'}]
        issues = ValidationProcessor(state).to_issues()

        errors = {(i["item_id"], i["type"]) for i in issues if i["severity"] == "error"}
        # No completion satisfies q_follow's check, so Level 2 says so too.
        assert errors == {
            ("q_follow", "infeasible_postcondition"),
            ("q_follow", "globally_false_postcondition"),
            (None, "global_unsat"),
        }

    def test_a_coded_contradiction_beside_a_text_read_in_one_check_is_an_error(self):
        """``q_follow.outcome == 3 and q_comment.outcome != ""``: whatever the text,
        no answer to q_follow (1 or 2) is 3, so the check is infeasible. The
        text leaf lowers on its own, so it does not hide the contradiction."""
        state = self._state(
            {"postcondition": [{"predicate": 'q_follow.outcome == 3 and q_comment.outcome != ""'}]}
        )
        issues = ValidationProcessor(state).to_issues()

        errors = {(i["item_id"], i["type"]) for i in issues if i["severity"] == "error"}
        assert errors == {
            ("q_follow", "infeasible_postcondition"),
            ("q_follow", "globally_false_postcondition"),
            (None, "global_unsat"),
        }
        assert [i["type"] for i in issues if i["severity"] == "warning"] == ["textarea_in_predicate"]

    def test_a_gate_comparing_the_text_with_a_number_is_unreachable(self):
        """A Textarea answer is a string and a skipped one None; neither equals
        1, so ``q_comment.outcome == 1`` is never True and the item it gates is
        unreachable, as the runtime makes it."""
        state = self._state({"precondition": [{"predicate": "q_comment.outcome == 1"}]})
        issues = ValidationProcessor(state).to_issues()

        errors = [(i["item_id"], i["type"]) for i in issues if i["severity"] == "error"]
        assert errors == [("q_follow", "unreachable_item")]

    def test_a_number_a_codeblock_stores_in_the_textarea_keeps_the_gate_reachable(self):
        """A codeBlock may store a number in a Textarea's outcome, so there the
        comparison with a number is not decided and the gate is not refused."""
        state = self._state({"precondition": [{"predicate": "q_comment.outcome == 1"}]})
        state.get_item("q_comment")["codeBlock"] = "q_comment.outcome = 1"
        issues = ValidationProcessor(state).to_issues()

        assert [i for i in issues if i["severity"] == "error"] == [], issues

    @staticmethod
    def _items(*items: dict[str, Any]) -> QMLState:
        """A one-block questionnaire of ``items`` (each ``{"id", "input", ...}``)."""
        return QMLState(
            {
                "title": "textarea-lint",
                "blocks": [{"id": "b1", "kind": "Group", "title": "B"}],
                "items": [{"blockId": "b1", "kind": "Question", "title": i["id"], **i} for i in items],
            }
        )

    def _own_check(self, predicate: str) -> str:
        """The invariant of ``predicate`` as the Textarea's own postcondition:
        its own item is no unknown there, so the text leaf alone decides."""
        state = self._items({"id": "t", "input": {"control": "Textarea"}, "postcondition": [{"predicate": predicate}]})
        return ValidationProcessor(state).get_item_classifications()["t"]["postcondition"]["invariant"]

    def test_one_comparison_in_two_gates_is_one_fact(self):
        """``y`` and ``x`` are both asked when ``t.outcome == "yes"``, so ``x``'s
        check on ``y``'s answer reads an item asked wherever ``x`` is: no
        ``none_unsafe_reference``. The two gates share one Bool for the text."""
        gate = [{"predicate": 't.outcome == "yes"'}]
        number = {"control": "Editbox", "min": 0, "max": 10}
        state = self._items(
            {"id": "t", "input": {"control": "Textarea"}},
            {"id": "y", "input": number, "precondition": gate},
            {"id": "x", "input": number, "precondition": gate, "postcondition": [{"predicate": "x.outcome <= y.outcome"}]},
        )
        issues = ValidationProcessor(state).to_issues()

        assert [i["type"] for i in issues if i["type"] != "textarea_in_predicate"] == [], issues

    def test_a_comparison_or_its_negation_always_holds(self):
        """``!=`` is the negation of the ``==`` of the same literal, so either
        one holds for every text: the check is tautological."""
        assert self._own_check('t.outcome == "a" or t.outcome != "a"') == "TAUTOLOGICAL"

    def test_a_negative_number_is_a_number(self):
        """``-1`` folds to a literal, so no text equals it: the coded
        contradiction beside it is still infeasible, and a gate on ``== -1``
        or ``in [-1, 99]`` is never true."""
        state = self._state({"postcondition": [{"predicate": "q_follow.outcome == 3 and q_comment.outcome != -1"}]})
        errors = {(i["item_id"], i["type"]) for i in ValidationProcessor(state).to_issues() if i["severity"] == "error"}
        assert ("q_follow", "infeasible_postcondition") in errors

        assert self._own_check("t.outcome == -1") == "INFEASIBLE"
        assert self._own_check("t.outcome not in [-1, 99]") == "TAUTOLOGICAL"

    def test_membership_in_numbers_only_is_decided(self):
        """No text is in ``[1, 2]``: ``in`` is never true (its gate unreachable)
        and ``not in`` always is."""
        assert self._own_check("t.outcome in [1, 2]") == "INFEASIBLE"
        assert self._own_check("t.outcome not in [1, 2]") == "TAUTOLOGICAL"
        state = self._state({"precondition": [{"predicate": "q_comment.outcome in [1, 2]"}]})
        errors = [(i["item_id"], i["type"]) for i in ValidationProcessor(state).to_issues() if i["severity"] == "error"]
        assert errors == [("q_follow", "unreachable_item")]

    def test_membership_in_a_list_holding_a_string_is_undecided(self):
        """A text may be ``"a"``, so a list holding it decides nothing, its
        numbers dropped or not."""
        assert self._own_check('t.outcome in ["a", 1]') == "CONSTRAINING"
        assert self._own_check('t.outcome not in ["a", "b"]') == "CONSTRAINING"

    def test_membership_in_an_empty_list_is_decided(self):
        """Nothing is in ``[]``."""
        assert self._own_check("t.outcome in []") == "INFEASIBLE"
        assert self._own_check("t.outcome not in []") == "TAUTOLOGICAL"


@pytest.mark.integration
class TestStringLiteralComparison:
    """A comparison with a string literal is decided as Python decides it.

    A coded answer equals no string; a variable that may hold text keeps
    numbers and strings apart in its value, so two strings are equal exactly
    when their text is, a number never equals a string however large, the
    empty string is the one falsy string, and no verdict depends on
    ``hash()``. A value the model does not
    hold exactly (a call's result, a name no code assigns, an unconstrained
    version, an answer a codeBlock may store text into) leaves what a
    condition decides about it undecided, and says so.
    """

    @staticmethod
    def _qml(
        control: dict[str, Any], predicate: str, code: str | None = None, init: str | None = None
    ) -> dict[str, Any]:
        """Item ``q`` (``control``, optionally a codeBlock) and item ``g`` gated
        on ``predicate``, optionally after a codeInit."""
        q: dict[str, Any] = {"id": "q", "blockId": "b1", "kind": "Question", "title": "q", "input": control}
        if code is not None:
            q["codeBlock"] = code
        gated = {
            "id": "g",
            "blockId": "b1",
            "kind": "Question",
            "title": "g",
            "input": {"control": "Editbox", "min": 0, "max": 9},
            "precondition": [{"predicate": predicate}],
        }
        doc: dict[str, Any] = {
            "title": "string-literals",
            "blocks": [{"id": "b1", "kind": "Group", "title": "B"}],
            "items": [q, gated],
        }
        if init is not None:
            doc["codeInit"] = init
        return doc

    def _issues(self, control: dict[str, Any], predicate: str, code: str | None = None, init: str | None = None):
        processor = ValidationProcessor(QMLState(self._qml(control, predicate, code, init)))
        return processor, processor.to_issues()

    def _gate(
        self, control: dict[str, Any], predicate: str, code: str | None = None, init: str | None = None
    ) -> tuple[str, list[str]]:
        """``g``'s reachability and the types of its error findings."""
        processor, issues = self._issues(control, predicate, code, init)
        errors = [i["type"] for i in issues if i["severity"] == "error" and i["item_id"] == "g"]
        return processor.get_item_classifications()["g"]["precondition"]["status"], errors

    def _findings(self, control: dict[str, Any], predicate: str, code: str | None = None, init: str | None = None):
        """The types of ``g``'s findings."""
        return [i["type"] for i in self._issues(control, predicate, code, init)[1] if i["item_id"] == "g"]

    @staticmethod
    def _radio(*codes: int) -> dict[str, Any]:
        return {"control": "Radio", "labels": {code: f"Option {code}" for code in codes}}

    def test_an_empty_string_does_not_equal_an_answer_of_zero(self):
        """``0 != ""`` is True, so a gate asking for an answer of 0 that is not
        the empty string is reachable."""
        status, errors = self._gate({"control": "Editbox", "min": 0, "max": 0}, 'q.outcome != "" and q.outcome == 0')

        assert errors == []
        assert status == "CONDITIONAL"

    def test_a_coded_answer_never_equals_a_string(self):
        """``1 == "1"`` is False, so ``q.outcome == "1"`` gates an unreachable
        item whatever the codes, a code equal to the text's hash in this
        process included."""
        alias = hash("1") % 1000000
        for control in (self._radio(1, 2), self._radio(1, 2, alias)):
            assert self._gate(control, 'q.outcome == "1"') == ("NEVER", ["unreachable_item"]), control
            assert self._gate(control, '"1" == q.outcome') == ("NEVER", ["unreachable_item"]), control

    @pytest.mark.parametrize(
        ("predicate", "expected"),
        [
            ('q.outcome in [3, "x"]', ("NEVER", ["unreachable_item"])),
            ('q.outcome in [1, "x"] and q.outcome != 1', ("NEVER", ["unreachable_item"])),
            ('q.outcome not in [1, 2, "x"]', ("CONDITIONAL", [])),
            ('q.outcome not in [1, "x"] and q.outcome != 2', ("CONDITIONAL", [])),
        ],
    )
    def test_membership_drops_the_strings_of_its_list(self, predicate, expected):
        """``q.outcome in [k, "x"]`` is ``q.outcome in [k]``: no answer is
        ``"x"``, so only the numbers decide, also when an answer's code equals
        the hash of ``"x"`` in this process."""
        control = self._radio(1, 2, hash("x") % 1000000)

        assert self._gate(control, predicate) == expected
        assert self._gate(control, predicate.replace(', "x"', "")) == expected

    def test_membership_in_strings_only_is_decided(self):
        """With every member a string, ``in`` is never true, whatever the
        answers' codes."""
        control = self._radio(1, 2, hash("a") % 1000000)
        assert self._gate(control, 'q.outcome in ["a", "b"]') == ("NEVER", ["unreachable_item"])

    @pytest.mark.parametrize(
        ("init", "predicate", "status"),
        [
            ('mode = "short"', 'mode == "long"', "NEVER"),
            ('mode = "short"', 'mode == "short"', "ALWAYS"),
            ('mode = "short"', 'mode != "long"', "ALWAYS"),
            ('mode = "short"', 'mode in ["long", 1]', "NEVER"),
            ('mode = "short" if True else 1', "mode == 1", "NEVER"),
            ('mode = "short" if True else 1', 'mode == 1 or mode == "short"', "ALWAYS"),
        ],
    )
    def test_a_variable_holding_text_compares_by_its_text(self, init, predicate, status):
        """A variable assigned only literals (or coded answers) compares
        exactly: two strings are equal when their text is, and a string never
        equals a number. A gate on such a codeInit value is decided, and the
        frozen-variable lint says so too."""
        processor, issues = self._issues(self._radio(1, 2), predicate, init=init)

        assert processor.get_item_classifications()["g"]["precondition"]["status"] == status
        assert ("codeInit", "frozen_variable") in [(i["item_id"], i["type"]) for i in issues]
        assert "inexact_condition" not in [i["type"] for i in issues]

    @pytest.mark.parametrize(
        ("init", "predicate", "status"),
        [
            ('label = ""', "not label", "ALWAYS"),
            ('label = ""', "label", "NEVER"),
            ('label = "x"', "label", "ALWAYS"),
            ('label = "x"', "not label", "NEVER"),
        ],
    )
    def test_the_empty_string_is_the_one_falsy_string(self, init, predicate, status):
        """``bool("")`` is False and ``bool("x")`` True."""
        assert self._gate(self._radio(1, 2), predicate, init=init)[0] == status

    @pytest.mark.parametrize(
        ("predicate", "code", "named"),
        [
            ('v == "zebra"', "v = str(q.outcome)", "v"),
            ('v in [1, "zebra"]', "v = str(q.outcome)", "v"),
            ('q.outcome == "zebra"', 'q.outcome = "zebra"', "q"),
            ('any(x == 5 for x in range(2)) or x == "zebra"', None, "x"),
        ],
    )
    def test_an_undecided_comparison_is_a_visible_warning(self, predicate, code, named):
        """A value the model does not hold exactly leaves the comparison
        undecided: one warning on the condition, naming its owner, the value
        and the condition kind, never the literal."""
        _, issues = self._issues(self._radio(1, 2), predicate, code)
        inexact = [i for i in issues if i["type"] == "inexact_condition"]

        assert [i["item_id"] for i in inexact] == ["g"], issues
        message = inexact[0]["message"]
        assert f"'{named}'" in message and "precondition" in message and "'g'" in message
        assert "zebra" not in message + inexact[0]["suggestion"]

    def test_an_undecided_comparison_beside_never_raises_no_warning(self):
        """Beside NEVER nothing is withheld: the error speaks."""
        assert self._findings(self._radio(1, 2), 'v == "zebra" and q.outcome == 7', "v = str(q.outcome)") == [
            "unreachable_item"
        ]

    @pytest.mark.parametrize(
        ("control", "predicate"),
        [
            ({"control": "Editbox", "min": 0, "max": 9}, 'q.outcome != ""'),
            ({"control": "Radio", "labels": {1: "Yes", 2: "No"}}, 'q.outcome == "1"'),
            ({"control": "Radio", "labels": {1: "Yes", 2: "No"}}, 'q.outcome in [1, "x"]'),
            ({"control": "Radio", "labels": {1: "Yes", 2: "No"}}, '1 == "1" or q.outcome == 1'),
        ],
    )
    def test_a_decided_comparison_raises_no_warning(self, control, predicate):
        """A coded answer or a literal compared with a string is decided, so
        nothing is withheld and nothing is said."""
        assert "inexact_condition" not in self._findings(control, predicate)

    @pytest.mark.parametrize(
        ("predicate", "expected"),
        [
            ('0 < q.outcome == "x"', ("NEVER", ["unreachable_item"])),
            ('1 < q.outcome != "x"', ("CONDITIONAL", [])),
        ],
    )
    def test_a_chain_holding_text_is_read_pair_by_pair(self, predicate, expected):
        """``0 < q.outcome == "x"`` is ``0 < q.outcome and q.outcome == "x"``:
        a coded answer is never ``"x"``, so the gate is decided as Python
        decides it."""
        assert self._gate(self._radio(1, 2), predicate) == expected

    @pytest.mark.parametrize(
        ("predicate", "init"),
        [
            ('q.outcome < "x"', None),
            ('0 < mode == "short"', 'mode = "short"'),
            ('0 < q.outcome in ["a", None]', None),
            ('q.outcome in ["a", None]', None),
            ('q.outcome in "abc"', None),
            ("mode < 3", 'mode = "short"'),
            ("mode + 1 == 3", 'mode = "short"'),
        ],
    )
    def test_a_condition_left_out_for_a_string_is_reported(self, predicate, init):
        """An ordering with text (it raises against a number), also as one
        pair of a chain, a list member the model holds no value for
        (``None``), ``in`` a string and arithmetic on text do not lower, and
        each is a skipped condition, never a silent one."""
        processor, issues = self._issues(self._radio(1, 2), predicate, init=init)

        assert [i["type"] for i in issues if i["item_id"] == "g"] == ["skipped_condition"], issues
        assert processor.get_item_classifications()["g"]["precondition"]["status"] == "CONDITIONAL"

    @pytest.mark.parametrize(
        ("predicate", "code"),
        [
            ('q.outcome["walrusnote"] == "zebra"', None),
            ('q.outcome["walrusnote"] == "zebra"', "q.outcome = 1"),
            ('v == "zebra"', "v = str(q.outcome)"),
            ('q.outcome < "zebra"', None),
        ],
    )
    def test_no_finding_prints_a_literal(self, predicate, code):
        """A finding names items, variables and condition kinds; the text of a
        literal is the author's data and never appears."""
        _, issues = self._issues(self._radio(1, 2), predicate, code)

        assert issues
        for issue in issues:
            text = issue["message"] + (issue["suggestion"] or "")
            assert "zebra" not in text and "walrusnote" not in text, issue

    @pytest.mark.parametrize(
        "labels",
        [{1: "①", 2: "②"}, {1: "One", "--5": "Minus", "²": "Square"}],
    )
    def test_label_text_that_is_no_ascii_number_reads_as_text(self, labels):
        """A label key or text that only looks numeric (circled digits, a
        superscript, a doubled sign) is no number: the comparison with text is
        still decided."""
        assert self._gate({"control": "Radio", "labels": labels}, 'q.outcome == "x"') == (
            "NEVER",
            ["unreachable_item"],
        )

    def test_a_string_model_that_cannot_be_read_leaves_text_comparisons_visible(self):
        """When reading the questionnaire's strings fails, every comparison
        with text is undecided and said so, never dropped silently."""
        with patch.object(_StringModel, "_profile", side_effect=RuntimeError("unreadable")):
            processor, issues = self._issues(self._radio(1, 2), 'q.outcome == "x"')

        assert processor.get_item_classifications()["g"]["precondition"]["status"] != "NEVER"
        assert "inexact_condition" in [i["type"] for i in issues if i["item_id"] == "g"]

    @pytest.mark.parametrize(
        ("code", "predicate"),
        [
            ('q.outcome = ""', "not q.outcome"),
            ('q.outcome = "x"', "q.outcome != 1 and q.outcome != 2"),
            ('q.outcome = "x"', "q.outcome == 7"),
        ],
    )
    def test_text_stored_into_an_answer_frees_every_read_of_it(self, code, predicate):
        """Once a codeBlock may store text into a coded answer, the answer's
        domain no longer bounds it: a number comparison or truth test on it is
        not proven from the domain, and the condition says so."""
        processor, issues = self._issues(self._radio(1, 2), predicate, code)

        assert processor.get_item_classifications()["g"]["precondition"]["status"] == "CONDITIONAL"
        assert [i["type"] for i in issues if i["item_id"] == "g"] == ["inexact_condition"], issues

    @pytest.mark.parametrize("predicate", ["a == b and q.outcome == 7", "a in [b, 3] and q.outcome == 7"])
    def test_text_and_arithmetic_in_one_variable_compare_exactly(self, predicate):
        """A variable holding text on one path and arithmetic on another
        compares exactly with another that holds text: its number and a
        string never share a value, so the contradiction beside it stands."""
        assert self._gate(self._radio(1, 2), predicate, "a = q.outcome + 1", init='a = "x"\nb = "y"') == (
            "NEVER",
            ["unreachable_item"],
        )

    @staticmethod
    def _items(*specs: dict[str, Any], init: str | None = None) -> QMLState:
        """A one-block questionnaire of ``specs`` (each ``{"id", "input", ...}``)."""
        return QMLState(TestStringLiteralComparison._doc(*specs, init=init))

    @staticmethod
    def _doc(*specs: dict[str, Any], init: str | None = None) -> dict[str, Any]:
        """The document ``_items`` wraps."""
        doc: dict[str, Any] = {
            "title": "string-literals",
            "blocks": [{"id": "b1", "kind": "Group", "title": "B"}],
            "items": [{"blockId": "b1", "kind": "Question", "title": s["id"], **s} for s in specs],
        }
        if init is not None:
            doc["codeInit"] = init
        return doc

    def _judged(self, *specs: dict[str, Any], init: str | None = None) -> tuple[dict[str, Any], list[str]]:
        """``g``'s classification entry and finding types, after checking the
        questionnaire against every walk of the runtime (``unsound``)."""
        doc = self._doc(*specs, init=init)
        assert unsound(copy.deepcopy(doc)) == []
        processor = ValidationProcessor(QMLState(doc))
        findings = [i["type"] for i in processor.to_issues() if i["item_id"] == "g"]
        return processor.get_item_classifications()["g"], findings

    def test_a_large_number_never_meets_a_string(self):
        """``mode`` holds text from codeInit and a number from an answer with
        no lower bound; ``r.outcome * 1000`` reaches any multiple of 1000 down
        to -9000. A number in ``mode`` equal to it is a real walk, so the gate
        is reachable: text and numbers are told apart, not cut by a bound."""
        state = self._items(
            {"id": "q", "input": {"control": "Editbox", "max": 10}, "codeBlock": "mode = q.outcome"},
            {"id": "r", "input": {"control": "Editbox", "min": -9, "max": 9}},
            {
                "id": "g",
                "input": self._radio(1, 2),
                "precondition": [{"predicate": "mode == r.outcome * 1000 and r.outcome < -2"}],
            },
            init='mode = "a"',
        )
        processor = ValidationProcessor(state)

        assert processor.get_item_classifications()["g"]["precondition"]["status"] == "CONDITIONAL"
        assert [i for i in processor.to_issues() if i["severity"] == "error"] == []

    @pytest.mark.parametrize("store", ['q.outcome = "x"', "x = q\nx.outcome = 1"])
    def test_one_answer_is_one_value_in_a_condition(self, store):
        """Two reads of one answer are one term, also when a store may put
        text into it (or any item, through an alias), so a contradiction on it
        still stands. (An ordering on an answer that may hold text raises in
        Python, so it is refused rather than compared.)"""
        state = self._items(
            {"id": "q", "input": {"control": "Editbox", "min": 0, "max": 9}},
            {"id": "p", "input": self._radio(1, 2), "codeBlock": store},
            {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": "q.outcome == 5 and q.outcome == 3"}]},
        )
        errors = [(i["item_id"], i["type"]) for i in ValidationProcessor(state).to_issues() if i["severity"] == "error"]

        assert ("g", "unreachable_item") in errors

    def test_a_number_stored_through_an_alias_keeps_the_answers_domain(self):
        """``x.outcome = 1`` may write any item, but only a number: every
        answer stays bound by its domain, so no answer to ``q`` exceeds 9."""
        state = self._items(
            {"id": "q", "input": {"control": "Editbox", "min": 0, "max": 9}},
            {"id": "p", "input": self._radio(1, 2), "codeBlock": "x = q\nx.outcome = 1"},
            {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": "q.outcome > 9"}]},
        )

        assert ValidationProcessor(state).get_item_classifications()["g"]["precondition"]["status"] == "NEVER"

    def test_an_answer_text_may_be_stored_into_reads_alike_in_code_and_conditions(self):
        """``x`` is assigned exactly when ``q.outcome == 1``, and ``g`` asks for
        both: the codeBlock's read and the gate's read of ``q`` are one value,
        so the read of ``x`` is never uninitialized."""
        state = self._items(
            {"id": "q", "input": self._radio(1, 2)},
            {"id": "p", "input": self._radio(1, 2), "codeBlock": 'q.outcome = "x"'},
            {"id": "a", "input": self._radio(1, 2), "codeBlock": "if q.outcome == 1:\n    x = 1"},
            {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": "q.outcome == 1 and x == 1"}]},
        )

        assert "uninitialized_read" not in [i["type"] for i in ValidationProcessor(state).to_issues()]

    def test_a_string_model_that_cannot_be_read_still_lowers_text_assignments(self):
        """The degraded model takes ``mode = "short"`` without failing, and the
        gate on it is undecided and said so."""
        with patch.object(_StringModel, "_profile", side_effect=RuntimeError("unreadable")):
            processor, issues = self._issues(self._radio(1, 2), 'mode == "short"', init='mode = "short"')

        assert processor.get_item_classifications()["g"]["precondition"]["status"] == "CONDITIONAL"
        assert "inexact_condition" in [i["type"] for i in issues if i["item_id"] == "g"]

    def test_a_fault_while_lowering_a_condition_is_reported(self):
        """A condition whose lowering fails is a skipped condition, never one
        that is dropped silently."""
        with patch.object(StaticBuilder, "_lower_string_compare", side_effect=RuntimeError("fault")):
            _, issues = self._issues(self._radio(1, 2), 'q.outcome == "x"')

        assert "skipped_condition" in [i["type"] for i in issues if i["item_id"] == "g"]

    def test_an_undecided_gate_claims_no_guarantee(self):
        """``v`` is ``"yes"`` exactly when ``z.outcome == 1`` (else a call's text),
        so ``g`` is asked only when ``y`` is; the model holds the call's text as
        anything, so it cannot prove ``y`` asked and says so as an undecided
        read, never as a ``none_unsafe_reference`` on ``y``."""
        state = self._items(
            {"id": "z", "input": self._radio(1, 2), "codeBlock": 'v = "yes" if z.outcome == 1 else str(z.outcome)'},
            {
                "id": "y",
                "input": {"control": "Editbox", "min": 0, "max": 9},
                "precondition": [{"predicate": "z.outcome == 1"}],
            },
            {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": 'v == "yes" and y.outcome > 3'}]},
        )
        types = [(i["item_id"], i["type"]) for i in ValidationProcessor(state).to_issues()]

        assert ("g", "none_unsafe_reference") not in types, types
        assert ("g", "inexact_condition") in types

    @pytest.mark.parametrize("value", ["str(q.outcome)", "foo()"])
    def test_a_variable_a_block_assigns_after_an_undecided_test_is_undecided(self, value):
        """``flag`` depends on a comparison with text the codeBlock cannot
        decide: the gate on ``flag`` says so."""
        state = self._items(
            {
                "id": "q",
                "input": self._radio(1, 2),
                "codeBlock": f'mode = {value}\nif mode == "a":\n    flag = 1\nelse:\n    flag = 0',
            },
            {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": "flag == 1"}]},
        )

        assert "inexact_condition" in [i["type"] for i in ValidationProcessor(state).to_issues() if i["item_id"] == "g"]

    def test_verification_coverage_counts_only_what_the_report_shows(self):
        """An undecided read beside NEVER withholds nothing and is not shown,
        so it does not lower verification coverage either."""
        processor, issues = self._issues(self._radio(1, 2), 'v == "zebra" and q.outcome == 7', "v = str(q.outcome)")
        d4 = processor.get_quality_report()["dimensions"]["verification_coverage"]

        assert "inexact_condition" not in [i["type"] for i in issues]
        assert d4["metrics"]["degraded_predicates"] == 0, d4

    def test_a_comparison_with_an_unconstrained_version_is_said_to_be_undecided(self):
        """``x = mode or "b"`` gives ``x`` no value in the model, though it
        holds only text: the comparison through it is undecided and said so."""
        _, issues = self._issues(self._radio(1, 2), 'x == "b"', init='mode = ""\nx = mode or "b"')

        assert "inexact_condition" in [i["type"] for i in issues if i["item_id"] == "g"]

    def test_a_name_no_code_assigns_holds_anything(self):
        """``lang = other`` (``other`` assigned nowhere) may hold any text, so
        ``lang == "en"`` is undecided and said so, never NEVER."""
        processor, issues = self._issues(self._radio(1, 2), 'lang == "en"', "lang = other")

        assert processor.get_item_classifications()["g"]["precondition"]["status"] == "CONDITIONAL"
        assert [(i["type"], i["severity"]) for i in issues if i["item_id"] == "g"] == [("inexact_condition", "warning")]

    def test_a_block_finding_names_every_members_reads(self):
        """A block condition is reported once, naming the union of its members'
        reads: a member whose own read is answered there cannot hide the read
        another member finds wide."""
        radio = self._radio(1, 2)
        doc = {
            "title": "string-literals",
            "blocks": [
                {"id": "b0", "kind": "Group", "title": "A"},
                {
                    "id": "blk",
                    "kind": "Group",
                    "title": "B",
                    "precondition": [{"predicate": 'v == "zebra" or abs(m1.outcome) > 0'}],
                },
            ],
            "items": [
                {"id": "z", "blockId": "b0", "kind": "Question", "title": "z", "input": radio, "codeBlock": "v = str(z.outcome)"},
                {
                    "id": "m1",
                    "blockId": "blk",
                    "kind": "Question",
                    "title": "m1",
                    "input": radio,
                    "precondition": [{"predicate": "z.outcome == 1"}],
                },
                {"id": "m2", "blockId": "blk", "kind": "Question", "title": "m2", "input": radio},
            ],
        }
        inexact = [i for i in ValidationProcessor(QMLState(doc)).to_issues() if i["type"] == "inexact_condition"]

        assert [i["item_id"] for i in inexact] == ["blk"], inexact
        assert "'m1', which may be unanswered" in inexact[0]["message"]
        assert "reads 'v'" in inexact[0]["message"]

    @staticmethod
    def _matrix(code: str) -> dict[str, Any]:
        """A 2x1 Radio matrix ``m`` (codes 1, 2) with ``code`` as its codeBlock."""
        return {
            "id": "m",
            "kind": "MatrixQuestion",
            "rows": ["r1", "r2"],
            "columns": ["c1"],
            "input": {"control": "Radio", "labels": {1: "a", 2: "b"}},
            "codeBlock": code,
        }

    @pytest.mark.parametrize("stored", ['"x"', "None"])
    def test_each_matrix_cell_a_store_reaches_is_its_own_value(self, stored):
        """A store into one cell frees that cell only: two cells are two
        values (``m.outcome[0][0] == 1 and m.outcome[1][0] == 2`` is
        reachable), and a cell no store reaches keeps its domain (``== 7`` is
        NEVER). Storing ``None`` frees nothing and leaves no warning."""
        both = self._items(
            self._matrix(f"m.outcome[0][0] = {stored}"),
            {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": "m.outcome[0][0] == 1 and m.outcome[1][0] == 2"}]},
        )
        unreached = self._items(
            self._matrix(f"m.outcome[0][0] = {stored}"),
            {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": "m.outcome[1][0] == 7"}]},
        )
        processor = ValidationProcessor(both)
        issues = processor.to_issues()

        assert processor.get_item_classifications()["g"]["precondition"]["status"] == "CONDITIONAL"
        assert "unreachable_item" not in [i["type"] for i in issues]
        assert ("inexact_condition" in [i["type"] for i in issues]) == (stored != "None")
        processor = ValidationProcessor(unreached)
        assert processor.get_item_classifications()["g"]["precondition"]["status"] == "NEVER"
        assert [i["type"] for i in processor.to_issues() if i["item_id"] == "g"] == ["unreachable_item"]

    def test_two_cells_text_is_stored_into_are_two_values(self):
        """A store through a computed row reaches every cell, and each cell
        read is still its own value: the two cells may hold 1 and 2."""
        state = self._items(
            self._matrix('for r in range(2):\n    m.outcome[r][0] = "x"'),
            {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": "m.outcome[0][0] == 1 and m.outcome[1][0] == 2"}]},
        )
        processor = ValidationProcessor(state)

        assert processor.get_item_classifications()["g"]["precondition"]["status"] == "CONDITIONAL"
        assert "unreachable_item" not in [i["type"] for i in processor.to_issues()]

    def test_a_value_that_may_hold_anything_copied_into_a_text_variable_is_undecided(self):
        """``y`` (a call's result) may be ``"a"``, so after ``x = y`` the
        postcondition ``x == "a"`` is not infeasible: it is undecided and said
        so."""
        state = self._items(
            {"id": "g", "input": self._radio(1, 2), "postcondition": [{"predicate": 'x == "a"'}]},
            init="x = ''\ny = sorted(['a'])[0]\nx = y",
        )
        processor = ValidationProcessor(state)
        issues = processor.to_issues()

        assert processor.get_item_classifications()["g"]["postcondition"]["invariant"] == "CONSTRAINING"
        assert {"infeasible_postcondition", "globally_false_postcondition"}.isdisjoint(i["type"] for i in issues)
        assert "inexact_condition" in [i["type"] for i in issues if i["item_id"] == "g"]

    @pytest.mark.parametrize(("stored", "inexact"), [("1", False), ('"x"', True)])
    def test_an_unpacking_store_pairs_element_by_element(self, stored, inexact):
        """``q.outcome, unused = 1, 0`` stores a number, so ``q.outcome == 5``
        stays NEVER with no warning; storing ``"x"`` that way frees the
        answer, and the gate says so."""
        state = self._items(
            {"id": "q", "input": self._radio(1, 2), "codeBlock": f"q.outcome, unused = {stored}, 0"},
            {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": "q.outcome == 5"}]},
        )
        processor = ValidationProcessor(state)
        findings = [i["type"] for i in processor.to_issues() if i["item_id"] == "g"]

        assert processor.get_item_classifications()["g"]["precondition"]["status"] == ("CONDITIONAL" if inexact else "NEVER")
        assert ("inexact_condition" in findings) == inexact

    def test_storing_none_into_an_answer_keeps_its_domain(self):
        """``q.outcome = None`` is the None model's, not text: ``q.outcome ==
        5`` stays NEVER, with no inexact warning."""
        state = self._items(
            {"id": "q", "input": self._radio(1, 2), "codeBlock": "if q.outcome == 2:\n    q.outcome = None"},
            {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": "q.outcome == 5"}]},
        )
        processor = ValidationProcessor(state)

        assert processor.get_item_classifications()["g"]["precondition"]["status"] == "NEVER"
        assert [i["type"] for i in processor.to_issues() if i["item_id"] == "g"] == ["unreachable_item"]

    def test_a_predicate_that_does_not_parse_is_reported_once(self):
        """A syntax error is ``unsafe_code``'s finding alone, never also a
        skipped condition."""
        _, issues = self._issues(self._radio(1, 2), "q.outcome ==")

        assert [i["type"] for i in issues if i["item_id"] == "g"] == ["unsafe_code"]

    def test_a_fault_lowering_a_predicate_the_sandbox_refuses_is_reported_once(self):
        """A predicate the sandbox refuses is ``unsafe_code``'s finding; a
        fault while lowering it adds no skipped condition."""
        with patch.object(StaticBuilder, "_lower_predicate", side_effect=RuntimeError("fault")):
            _, issues = self._issues(self._radio(1, 2), 'eval("1") == 1')
        findings = [i["type"] for i in issues if i["item_id"] == "g"]

        assert "unsafe_code" in findings
        assert "skipped_condition" not in findings

    @pytest.mark.parametrize("failing", ["_code_trees", "_is_textarea"])
    def test_a_string_model_whose_reading_fails_degrades_without_reading_again(self, failing):
        """When reading the code or the Textarea items fails, the degraded
        model reads neither again: the build completes, and the gate on text is
        undecided and said so."""
        reading = {"inside": False}
        original_init = _StringModel.__init__

        def init(model, builder, **kwargs):
            reading["inside"] = True
            try:
                original_init(model, builder, **kwargs)
            finally:
                reading["inside"] = False

        original = getattr(StaticBuilder, failing)

        def fail(builder, *args):
            if reading["inside"]:
                raise RuntimeError("unreadable")
            return original(builder, *args)

        with patch.object(_StringModel, "__init__", init), patch.object(StaticBuilder, failing, fail):
            processor, issues = self._issues(self._radio(1, 2), 'mode == "short"', init='mode = "short"')

        assert processor.get_item_classifications()["g"]["precondition"]["status"] == "CONDITIONAL"
        assert "inexact_condition" in [i["type"] for i in issues if i["item_id"] == "g"]

    @pytest.mark.parametrize(
        "test",
        ['foo() and mode == "a"', 'any(k == "a" for k in [q.outcome]) or foo()'],
    )
    def test_a_test_left_out_for_no_text_reason_leaves_what_it_assigns_decided(self, test):
        """``mode == "a"`` (``mode`` holds only ``"a"``) and ``k == "a"`` (``k``
        a number the comprehension binds) are decided: the test is left out for
        the call alone, as without text, so the gate on ``flag`` gets no
        inexact warning."""
        state = self._items(
            {
                "id": "q",
                "input": self._radio(1, 2),
                "codeBlock": f'mode = "a"\nif {test}:\n    flag = 1\nelse:\n    flag = 0',
            },
            {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": "flag == 1"}]},
        )

        assert "inexact_condition" not in [i["type"] for i in ValidationProcessor(state).to_issues()]

    # Each test below is a counterexample the soundness fuzzer
    # (``tests/helpers/soundness_fuzz.py``) or the review found, written out:
    # the static verdict must hold on every walk of the runtime.

    def test_an_encoded_variable_against_a_value_that_may_hold_text_is_undecided(self):
        """``mode == y`` with ``y = str(q.outcome)``: ``y`` may be ``"1"``, so
        the gate is reachable; comparing ``mode``'s encoding with ``y`` doubled
        proved it NEVER. It is undecided, and said so."""
        entry, findings = self._judged(
            {"id": "q", "input": self._radio(1, 2), "codeBlock": "y = str(q.outcome)"},
            {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": "mode == y"}]},
            init='mode = "1"\ny = 0',
        )

        assert entry["precondition"]["status"] == "CONDITIONAL"
        assert "inexact_condition" in findings

    def test_a_ternary_tested_on_text_lowers_or_is_reported(self):
        """A ternary whose test is a truth test of text lowers (``"a"`` is
        truthy, so the gate always holds); one whose test refuses (an ordering
        of text) is a skipped condition, never a silent drop."""
        code = 'if q.outcome == 2:\n    mode = ""'
        entry, findings = self._judged(
            {"id": "q", "input": self._radio(1, 2)},
            {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": "(1 if mode else 2) == 1"}]},
            init='mode = "a"',
        )
        assert entry["precondition"]["status"] == "ALWAYS"
        assert findings == []

        _, findings = self._judged(
            {"id": "q", "input": self._radio(1, 2), "codeBlock": code},
            {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": "(1 if mode < 3 else 2) == 1"}]},
            init='mode = "a"',
        )
        assert findings == ["skipped_condition"]

    def test_a_comprehension_reads_each_cell_at_its_own_index(self):
        """Only cell ``[1][0]`` holds text, so ``any(m.outcome[r][0] == "x"
        ...)`` reads cell 0 decided and cell 1 undecided: one reading memoised
        for both indices proved it NEVER."""
        entry, findings = self._judged(
            self._matrix('m.outcome[1][0] = "x"'),
            {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": 'any([m.outcome[r][0] == "x" for r in range(2)])'}]},
        )

        assert entry["precondition"]["status"] != "NEVER"
        assert "unreachable_item" not in findings

    def test_a_row_store_reaches_the_cells_of_the_row(self):
        """``m.outcome[0] = ["b"]`` stores text into cell ``[0][0]``, so
        ``m.outcome[0][0] == "b"`` is reachable (fuzzer seed 3009 on the round-6
        head)."""
        entry, findings = self._judged(
            self._matrix('m.outcome[0] = ["b"]'),
            {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": 'm.outcome[0][0] == "b"'}]},
        )

        assert entry["precondition"]["status"] == "CONDITIONAL"
        assert "unreachable_item" not in findings

    @pytest.mark.parametrize(
        ("init", "code", "check"),
        [
            (None, 'q.outcome = "x"', "q.outcome < 0 and q.outcome > 0"),
            ('w = 0', 'w = sorted(["a", "b"])[0]', "w < 0 and w > 0"),
        ],
    )
    def test_an_ordering_of_what_may_hold_text_is_refused(self, init, code, check):
        """An ordering of an answer text is stored into, or of a variable that
        may hold anything, raises in Python on text, and a postcondition that
        raises is waived: comparing the free Int proved the check INFEASIBLE
        (fuzzer seeds 1324, 1650). It is a skipped condition."""
        entry, findings = self._judged(
            {"id": "q", "input": self._radio(1, 2), "codeBlock": code},
            {"id": "g", "input": self._radio(1, 2), "postcondition": [{"predicate": check}]},
            init=init,
        )

        assert entry["postcondition"]["invariant"] != "INFEASIBLE"
        assert "skipped_condition" in findings

    def test_a_name_that_may_be_unbound_is_no_decided_comparison(self):
        """``v`` is bound only when ``q`` is asked, and ``v != "a"`` raises
        (NameError) when it is not, which skips ``g``: a number never equals
        text, but the gate is not ALWAYS."""
        entry, findings = self._judged(
            {"id": "p", "input": self._radio(1, 2)},
            {"id": "q", "input": self._radio(1, 2), "precondition": [{"predicate": "p.outcome == 1"}], "codeBlock": "v = 1"},
            {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": 'v != "a"'}]},
        )

        assert entry["precondition"]["status"] == "CONDITIONAL"
        assert "inexact_condition" in findings

    def test_a_gate_the_code_refutes_leaves_an_undecided_check_vacuous(self):
        """``g`` is gated on ``v == "a"``, which ``a``'s codeBlock makes false
        for everyone, and checks a value read undecided: no answer is ever
        judged, so the check is vacuous (TAUTOLOGICAL, as beside a NEVER gate),
        never an INFEASIBLE error (fuzzer seeds 142, 163)."""
        entry, findings = self._judged(
            {"id": "a", "input": self._radio(1, 2), "codeBlock": 'v = "b"\ny = str(a.outcome)'},
            {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": 'v == "a"'}],
             "postcondition": [{"predicate": 'g.outcome == 1 and y != "x"'}]},
            init='v = "a"\ny = 0',
        )

        assert entry["postcondition"]["invariant"] == "TAUTOLOGICAL"
        assert "infeasible_postcondition" not in findings

    def test_a_name_no_code_assigns_copied_into_a_text_variable_is_no_number(self):
        """``x = other`` (``other`` assigned nowhere) may leave ``x`` anything,
        here ``""`` (the codeInit stops there): it is no doubled number, so
        ``x == ""`` is not NEVER."""
        entry, findings = self._judged(
            {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": 'x == ""'}]},
            init='x = ""\nx = other',
        )

        assert entry["precondition"]["status"] != "NEVER"
        assert "unreachable_item" not in findings

    def test_a_cached_compile_records_the_gaps_a_cold_one_does(self):
        """``g``'s three conditions read a value undecided, fault while
        lowering, and read a stored answer. Compiled from cold, and compiled
        again from the compile cache after a ``compile_conditions`` call
        (which records nothing) filled it, they record the same gaps and give
        the same formula and exactness: the cache replays the undecided reads
        and the ``Error`` gap as it replays the wide ones."""
        conditions = [{"predicate": 'v == "a"'}, {"predicate": "w > 0"}, {"predicate": "q.outcome == 1"}]
        doc = self._doc(
            {"id": "q", "input": self._radio(1, 2), "codeBlock": 'v = str(q.outcome)\nq.outcome = "x"'},
            {"id": "g", "input": self._radio(1, 2), "precondition": conditions},
            init="v = 0\nw = 1",
        )
        original = StaticBuilder._lower_predicate

        def lower(builder, node, context, kind, *args, **kwargs):
            if isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) and node.left.id == "w":
                raise RuntimeError("fault")
            return original(builder, node, context, kind, *args, **kwargs)

        def compiled(warm: bool) -> tuple[str, bool, list[dict[str, Any]]]:
            builder = StaticBuilder(QMLState(copy.deepcopy(doc)))
            builder.coverage_gaps.pop("g", None)
            with patch.object(StaticBuilder, "_lower_predicate", lower):
                if warm:
                    builder.compile_conditions("g", conditions, kind="precondition")
                    assert builder.coverage_gaps.get("g") in (None, [])
                formula, exact = builder.compile_conditions_exactly("g", conditions, kind="precondition")
            # A hit re-mints the fresh symbols (``#n``), so compare up to them.
            return re.sub(r"#\d+", "#n", str(formula)), exact, builder.coverage_gaps.get("g", [])

        cold, hit = compiled(warm=False), compiled(warm=True)

        assert hit == cold
        assert cold[1] is False
        assert [gap.get("undecided_reads") for gap in cold[2] if gap.get("undecided_reads")] == [["v"], ["q"]]
        assert any("Error" in gap.get("unsupported_nodes", []) for gap in cold[2]), cold[2]

    def test_a_cached_compile_mints_its_own_open_read_comparison(self):
        """A comparison with text through an open read (a variable with no
        value at the reading item's submission) is a fresh Bool per lowering,
        so a compile from the cache mints its own (``_mint``, ``_remint``);
        the shared text symbols (``str@`` per term and literal set) stay one
        per builder."""
        builder = StaticBuilder(self._items({"id": "g", "input": self._radio(1, 2), "codeBlock": "v = str(g.outcome)"}))
        node = ast.parse("v", mode="eval").body
        value = Int("open@g@v", builder.ctx)
        builder._open_reads, builder._minting = {"v": value}, []
        fresh = builder._string_choice(node, value, frozenset({"a"}))
        minted = tuple(builder._minting)
        builder._open_reads, builder._minting = {}, []
        shared = builder._string_choice(node, value, frozenset({"a"}))
        builder._minting = None

        assert [made for made, _ in minted] == [fresh]
        assert str(builder._remint(fresh, minted)) != str(fresh)
        assert builder._string_choice(node, value, frozenset({"a"})) is shared

    def test_each_roster_iteration_reads_its_own_stored_answer(self):
        """A Roster member text is stored into is one free Int per iteration
        where its own conditions read it (each iteration's own Int,
        ``item_q@iter{K}``): one Int for every iteration would tie answers the
        runtime keeps apart."""
        qml = (
            'qmlVersion: "2.0"\nquestionnaire:\n  title: T\n  blocks:\n'
            "    - id: b0\n      title: B0\n      items:\n"
            "        - id: pick\n          kind: Question\n          title: Pick\n"
            "          input: {control: Checkbox, labels: {1: A, 2: B}}\n"
            "    - id: b1\n      title: B1\n      kind: Roster\n      iterateOver: \"pick.outcome\"\n"
            "      labels: {1: A, 2: B}\n      items:\n"
            "        - id: q\n          kind: Question\n          title: Q\n"
            "          input: {control: Radio, labels: {1: X, 2: Y}}\n"
            "          codeBlock: \"q.outcome = 'x'\"\n"
            "          postcondition:\n            - predicate: \"q.outcome != 5\"\n"
        )
        builder = StaticBuilder(QMLState(QMLLoader().load_from_string(qml)))

        assert {"item_q@iter1", "item_q@iter2"} <= set(builder._stored_reads), sorted(builder._stored_reads)

    def test_a_compile_nested_in_another_keeps_its_bookkeeping_apart(self):
        """A compile inside another (a postcondition's blank acceptance) keeps
        its own failure and leaves the outer compile's: its undecided reads
        join the outer ones, since its formula is part of the outer one, but
        its failure does not."""
        builder = StaticBuilder(
            self._items(
                {"id": "q", "input": self._radio(1, 2), "codeBlock": "v = str(q.outcome)"},
                {"id": "g", "input": self._radio(1, 2)},
            )
        )
        builder._undecided_reads, builder._compile_failed = ["outer"], False

        builder._compile_predicate('v == "a"', "g", "precondition")
        with patch.object(StaticBuilder, "_lower_predicate", side_effect=RuntimeError("fault")):
            builder._compile_predicate("q.outcome == 1", "g", "precondition")

        assert builder._last_compile == ([], True, [])
        assert builder._compile_failed is False
        assert builder._undecided_reads == ["outer", "v"]

    def test_only_what_an_undecided_branch_assigns_is_undecided(self):
        """``flag`` is assigned under a test on text the block cannot decide;
        ``other`` is assigned outside it, from a number, and stays decided."""
        q = {
            "id": "q",
            "input": self._radio(1, 2),
            "codeBlock": 'mode = str(q.outcome)\nif mode == "a":\n    flag = 1\nelse:\n    flag = 0\nother = 5',
        }
        _, flag = self._judged(q, {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": "flag == 1"}]})
        _, other = self._judged(q, {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": "other == 5"}]})

        assert "inexact_condition" in flag
        assert "inexact_condition" not in other

    def test_the_verdict_does_not_depend_on_the_hash_seed(self, tmp_path):
        """The same file judged in processes started with different
        ``PYTHONHASHSEED`` gets the same findings. Under seed 0 ``hash("a")``
        falls inside the Editbox's domain and under seed 1 outside it."""
        import json
        import os
        import subprocess
        import sys

        state = self._qml({"control": "Editbox", "min": 0, "max": 499999}, 'q.outcome == "a"')
        items = [{k: v for k, v in item.items() if k != "blockId"} for item in state["items"]]
        block = {**state["blocks"][0], "items": items}
        path = tmp_path / "seeded.qml"
        path.write_text(_dump_yaml({"questionnaire": {"title": state["title"], "blocks": [block]}}))
        findings = {
            subprocess.run(
                [sys.executable, "-c", _ORDER_PROBE, str(path)],
                capture_output=True,
                text=True,
                check=True,
                env={**os.environ, "PYTHONHASHSEED": seed},
            ).stdout
            for seed in ("0", "1")
        }

        assert len(findings) == 1, findings
        assert [(t, item) for t, item, _ in json.loads(findings.pop())] == [("unreachable_item", "g")]


@pytest.mark.integration
class TestCodeWrittenAnswerVersions:
    """Every codeBlock write into an answer is a version of its own (#2257,
    D122): the item's own conditions read the answer as submitted, every read
    after the write the written value, each write a new version, unbound by
    the answer's domain (#2255). Each questionnaire is also walked through the
    runtime (``unsound``)."""

    _RADIO = {"control": "Radio", "labels": {1: "one", 2: "two"}}

    @staticmethod
    def _editbox(low: int, high: int) -> dict[str, Any]:
        return {"control": "Editbox", "min": low, "max": high}

    def _judge(self, *specs: dict[str, Any], walk: bool = True) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Every item's classification entry and the issues, after checking
        the questionnaire against every walk of the runtime when ``walk``."""
        doc = TestStringLiteralComparison._doc(*specs)
        if walk:
            assert unsound(copy.deepcopy(doc)) == []
        processor = ValidationProcessor(QMLState(doc))
        return processor.get_item_classifications(), processor.to_issues()

    @staticmethod
    def _errors(issues: list[dict[str, Any]], item_id: str) -> list[str]:
        return [i["type"] for i in issues if i["item_id"] == item_id and i["severity"] == "error"]

    def test_an_own_postcondition_reads_the_submitted_answer(self):
        """``a.outcome == 2`` holds on the answer 2 the runtime checks before
        the codeBlock's ``a.outcome = 1`` runs: not INFEASIBLE."""
        classes, issues = self._judge(
            {
                "id": "a",
                "input": self._RADIO,
                "postcondition": [{"predicate": "a.outcome == 2"}],
                "codeBlock": "a.outcome = 1",
            },
        )

        assert classes["a"]["postcondition"]["invariant"] in ("CONSTRAINING", "TAUTOLOGICAL")
        assert [i for i in issues if i["severity"] == "error"] == []

    def test_a_later_gate_reads_the_last_of_two_writes(self):
        """``a.outcome = 2`` then ``a.outcome = 1``: two versions, not one Int
        equal to both, so the model is not vacuous and a later gate is decided
        on the last value."""
        classes, issues = self._judge(
            {"id": "a", "input": self._RADIO, "codeBlock": "a.outcome = 2\na.outcome = 1"},
            {"id": "b", "input": self._RADIO, "precondition": [{"predicate": "a.outcome == 1"}]},
            {"id": "c", "input": self._RADIO, "precondition": [{"predicate": "a.outcome == 2"}]},
        )

        assert classes["c"]["precondition"]["status"] == "NEVER"
        assert classes["b"]["precondition"]["status"] != "NEVER"
        assert self._errors(issues, "b") == []

    def test_a_written_number_outside_the_domain_is_read_after_the_write(self):
        """``a.outcome = 0`` on a Radio of codes 1 and 2 (#2255): the written
        version is no answer, so a gate asking for 0 is reachable and the
        questionnaire keeps a valid completion."""
        classes, issues = self._judge(
            {"id": "a", "input": self._RADIO, "codeBlock": "a.outcome = 0"},
            {"id": "b", "input": self._RADIO, "precondition": [{"predicate": "a.outcome == 0"}]},
        )

        assert classes["b"]["precondition"]["status"] != "NEVER"
        assert [i for i in issues if i["severity"] == "error"] == []

    def test_a_code_written_total_keeps_its_verdicts(self):
        """``q_total.outcome = q1.outcome + q2.outcome`` over two answers of at
        most 5: a later gate above 10 is still NEVER, one above 3 and one at
        most 10 CONDITIONAL (a blank answer stops the block)."""
        classes, issues = self._judge(
            {"id": "q1", "input": self._editbox(0, 5)},
            {"id": "q2", "input": self._editbox(0, 5)},
            {"id": "q_total", "input": self._editbox(0, 10), "codeBlock": "q_total.outcome = q1.outcome + q2.outcome"},
            {"id": "r", "input": self._RADIO, "precondition": [{"predicate": "q_total.outcome > 3"}]},
            {"id": "s", "input": self._RADIO, "precondition": [{"predicate": "q_total.outcome > 10"}]},
            {"id": "t", "input": self._RADIO, "precondition": [{"predicate": "q_total.outcome <= 10"}]},
            walk=False,
        )

        assert classes["r"]["precondition"]["status"] == "CONDITIONAL"
        assert classes["s"]["precondition"]["status"] == "NEVER"
        assert self._errors(issues, "s") == ["unreachable_item"]
        assert classes["t"]["precondition"]["status"] == "CONDITIONAL"

    def test_a_range_write_is_a_version_of_its_own(self):
        """``q.outcome = [1, 2]`` on a Range: its own ``q.outcome.low == 5``
        reads the submitted pair (not INFEASIBLE), a later gate the written one."""
        range_input = {"control": "Range", "min": 0, "max": 10}
        classes, issues = self._judge(
            {
                "id": "q",
                "input": range_input,
                "postcondition": [{"predicate": "q.outcome.low == 5"}],
                "codeBlock": "q.outcome = [1, 2]",
            },
            {"id": "r", "input": self._RADIO, "precondition": [{"predicate": "q.outcome.low == 1"}]},
            {"id": "s", "input": self._RADIO, "precondition": [{"predicate": "q.outcome.low == 5"}]},
            walk=False,
        )

        assert classes["q"]["postcondition"]["invariant"] == "CONSTRAINING"
        assert self._errors(issues, "q") == []
        assert classes["r"]["precondition"]["status"] != "NEVER"
        assert classes["s"]["precondition"]["status"] == "NEVER"

    def test_a_chained_assignment_gives_every_target_the_one_value(self):
        """``a.outcome = b.outcome = a.outcome + 1``: Python evaluates the
        value once, so both answers become ``a + 1`` (3 from 2); lowering the
        value again for ``b`` over ``a``'s new version proved the gate NEVER."""
        classes, issues = self._judge(
            {"id": "b", "input": self._RADIO},
            {"id": "a", "input": self._RADIO, "codeBlock": "a.outcome = b.outcome = a.outcome + 1"},
            {"id": "g", "input": self._RADIO, "precondition": [{"predicate": "a.outcome == 3 and b.outcome == 3"}]},
        )

        assert classes["g"]["precondition"]["status"] != "NEVER"
        assert self._errors(issues, "g") == []

    def test_a_subscript_of_a_blank_matrix_stops_the_block(self):
        """``m`` submitted blank: its codeBlock's ``m.outcome[0][0] = 1``
        raises (``None[0]``), so ``a.outcome = 2`` after it never runs and
        ``a`` keeps its answer 1, which a later gate reads (the fuzzer's
        oracle submits no blank matrix, so the walk is driven here)."""
        from askalot_qml.core.flow_processor import FlowProcessor
        from askalot_qml.models.qml_state import SOURCE_RESPONDENT

        specs = (
            {"id": "a", "input": self._RADIO},
            {
                "id": "m",
                "kind": "MatrixQuestion",
                "rows": ["r1", "r2"],
                "columns": ["c1"],
                "input": self._RADIO,
                "codeBlock": "m.outcome[0][0] = 1\na.outcome = 2",
            },
            {"id": "g", "input": self._RADIO, "precondition": [{"predicate": "a.outcome == 1"}]},
        )
        state = QMLState(TestStringLiteralComparison._doc(*specs))
        FlowProcessor(state)
        for item_id, answer in (("a", 1), ("m", None)):
            assert FlowProcessor.from_cached_state(state).process_item(
                state, item_id, answer, source=SOURCE_RESPONDENT
            )["success"]
        assert FlowProcessor.from_cached_state(state).get_current_item(state, backward=False)["id"] == "g"

        classes, issues = self._judge(*specs)

        assert classes["g"]["precondition"]["status"] != "NEVER"
        assert self._errors(issues, "g") == []

    def _walk_to(self, specs, answers, expected):
        """Drive the runtime through ``answers`` and assert the next item."""
        from askalot_qml.core.flow_processor import FlowProcessor
        from askalot_qml.models.qml_state import SOURCE_RESPONDENT

        state = QMLState(TestStringLiteralComparison._doc(*specs))
        FlowProcessor(state)
        for item_id, answer in answers:
            assert FlowProcessor.from_cached_state(state).process_item(
                state, item_id, answer, source=SOURCE_RESPONDENT
            )["success"]
        assert FlowProcessor.from_cached_state(state).get_current_item(state, backward=False)["id"] == expected

    def _matrix(self, input_: dict[str, Any] | None = None) -> dict[str, Any]:
        return {"id": "m", "kind": "MatrixQuestion", "rows": ["r1", "r2"], "columns": ["c1"], "input": input_ or self._RADIO}

    def test_a_raising_read_of_an_unanswered_cell_stops_the_store(self):
        """#2315 (fuzzer seed 4583): ``m``'s second cell left unanswered reads
        ``None``, ``+ 1`` raises, so ``c`` is never written and the runtime
        asks it: not NEVER. ``c``'s gate reads ``m``, keeping only the walks
        where ``m`` was answered."""
        specs = (
            self._matrix(),
            {"id": "a", "input": self._RADIO, "codeBlock": "c.outcome = m.outcome[1][0] + 1"},
            {"id": "c", "input": self._RADIO, "precondition": [{"predicate": "m.outcome[0][0] < 2"}]},
        )
        self._walk_to(specs, (("m", [[1], [None]]), ("a", 1)), "c")

        classes, _ = self._judge(*specs)

        assert classes["c"]["precondition"]["status"] != "NEVER"

    def test_a_value_compared_on_an_unanswered_cell_is_not_read_in_domain(self):
        """``None not in [1, 2]`` holds, so the block writes ``a.outcome = 1``
        where the in-domain cell would give 0: a later gate on ``a.outcome == 1``
        is reachable."""
        specs = (
            self._matrix(),
            {"id": "a", "input": self._RADIO, "codeBlock": "a.outcome = 1 if m.outcome[1][0] not in [1, 2] else 0"},
            {"id": "g", "input": self._RADIO, "precondition": [{"predicate": "m.outcome[0][0] < 2 and a.outcome == 1"}]},
        )
        self._walk_to(specs, (("m", [[1], [None]]), ("a", 2)), "g")

        classes, _ = self._judge(*specs)

        assert classes["g"]["precondition"]["status"] != "NEVER"

    @pytest.mark.parametrize("code", ["c.outcome = m.outcome[1][0].low + 1", "x = m.outcome[1][0].low\nc.outcome = 2"])
    def test_a_range_cell_end_read_of_an_unanswered_cell_stops_the_store(self, code):
        """A Range matrix's unanswered cell: ``.low`` of ``None`` raises however
        it is read (a copy included), so ``c`` is never written and is asked."""
        specs = (
            self._matrix({"control": "Range", "min": 0, "max": 10}),
            {"id": "a", "input": self._RADIO, "codeBlock": code},
            {"id": "c", "input": self._RADIO, "precondition": [{"predicate": "m.outcome[0][0].low < 2"}]},
        )
        self._walk_to(specs, (("m", [[[1, 2]], [None]]), ("a", 1)), "c")

        classes, _ = self._judge(*specs)

        assert classes["c"]["precondition"]["status"] != "NEVER"

    def test_a_cell_read_after_a_store_keeps_the_store(self):
        """A copy of a cell that cannot raise, after ``c.outcome = 1`` in the
        same branch, leaves that store trusted: ``c`` stays NEVER."""
        classes, _ = self._judge(
            self._matrix(),
            {"id": "a", "input": self._RADIO, "codeBlock": "if True:\n    c.outcome = 1\n    x = m.outcome[1][0]"},
            {"id": "c", "input": self._RADIO},
        )

        assert classes["c"]["precondition"]["status"] == "NEVER"

    def test_writes_the_walk_reorders_on_a_cycle_are_left_free(self):
        """A dependency cycle (``p`` / ``q``) keeps the build in file order,
        where ``w1``'s ``u.outcome = 2`` is lowered before ``w2`` reads ``u``;
        the walk asks ``w2`` first (``w1`` waits for ``z``), so ``t`` follows
        the answer to ``u`` and ``t.outcome == 1`` is reached. Equating ``t``'s
        version with the file-order value proved ``r`` NEVER."""
        classes, issues = self._judge(
            {"id": "u", "input": self._RADIO},
            {"id": "t", "input": self._RADIO},
            {"id": "w1", "input": self._RADIO, "codeBlock": "u.outcome = 2 if z.outcome else 2"},
            {"id": "w2", "input": self._RADIO, "codeBlock": "t.outcome = 1 if u.outcome == 1 else 2"},
            {"id": "r", "input": self._RADIO, "precondition": [{"predicate": "t.outcome == 1"}]},
            {"id": "z", "input": self._RADIO},
            {"id": "p", "input": self._RADIO, "precondition": [{"predicate": "q.outcome != 5"}]},
            {"id": "q", "input": self._RADIO, "precondition": [{"predicate": "p.outcome != 5"}]},
        )

        assert classes["r"]["precondition"]["status"] != "NEVER"
        assert self._errors(issues, "r") == []

    def test_a_written_cell_outside_the_domain_is_read_after_the_write(self):
        """``m.outcome[0][0] = 0`` on a matrix of codes 1 and 2 (fuzzer seed
        3246): the written cell is a version of its own, so a gate asking for
        0 there is reachable."""
        classes, _ = self._judge(
            {
                "id": "m",
                "kind": "MatrixQuestion",
                "rows": ["r1", "r2"],
                "columns": ["c1"],
                "input": self._RADIO,
                "codeBlock": "m.outcome[0][0] = 0",
            },
            {"id": "g", "input": self._RADIO, "precondition": [{"predicate": "not (m.outcome[0][0])"}]},
        )

        assert classes["g"]["precondition"]["status"] != "NEVER"

    def test_an_augmented_write_is_a_version_of_its_own(self):
        """``a.outcome += 10`` on an Editbox of at most 5 writes a number
        outside the domain as ``=`` does: a later gate above 5 is reachable."""
        classes, issues = self._judge(
            {"id": "a", "input": self._editbox(0, 5), "codeBlock": "a.outcome += 10"},
            {"id": "b", "input": self._RADIO, "precondition": [{"predicate": "a.outcome > 5"}]},
        )

        assert classes["b"]["precondition"]["status"] != "NEVER"
        assert self._errors(issues, "b") == []

    def _matrix_write(self, code: str, gate: str) -> dict[str, Any]:
        classes, _ = self._judge(
            {
                "id": "m",
                "kind": "MatrixQuestion",
                "rows": ["r1", "r2"],
                "columns": ["c1"],
                "input": self._RADIO,
                "codeBlock": code,
            },
            {"id": "g", "input": self._RADIO, "precondition": [{"predicate": gate}]},
        )
        return classes["g"]["precondition"]

    def test_a_cell_emptied_by_code_reads_none(self):
        """``m.outcome[0][0] = None`` empties the cell, so ``not in [1, 2]``
        holds there although every answer lies in the domain."""
        verdict = self._matrix_write("m.outcome[0][0] = None", "m.outcome[0][0] not in [1, 2]")

        assert verdict["status"] != "NEVER"

    def test_a_negative_index_store_reaches_its_cell(self):
        """``m.outcome[-1][0] = 0`` writes the last row's cell, so a gate
        asking for 0 there is reachable."""
        verdict = self._matrix_write("m.outcome[-1][0] = 0", "not (m.outcome[1][0])")

        assert verdict["status"] != "NEVER"

    def test_a_cell_no_code_writes_may_be_left_unanswered(self):
        """``m.outcome[0][0] = 1`` writes one cell (#2300): the respondent may
        leave ``[1][0]`` unanswered, where it reads ``None``, so ``not in
        [1, 2]`` on it is reached. The written cell keeps its version: a gate
        asking it not to be 1 or 2 stays NEVER."""
        unwritten = self._matrix_write("m.outcome[0][0] = 1", "m.outcome[1][0] not in [1, 2]")
        written = self._matrix_write("m.outcome[0][0] = 1", "m.outcome[0][0] not in [1, 2]")

        assert unwritten["status"] != "NEVER"
        assert written["status"] == "NEVER"

    def test_a_cell_some_store_may_reach_keeps_no_unanswered_choice(self):
        """Every store or alias that may reach a cell takes it out of the
        cells that keep an unanswered choice (``_unwritten_cells``): a row
        store, an index that does not resolve, a negative one, the whole
        answer, a ``del``, a row held as a value (it can be mutated in
        place), and a store through anything but an item id; a None test or
        ``len`` of a row only inspects it."""
        for code, unwritten in (
            ("m.outcome[0][0] = 1", {(1, 0)}),
            ("m.outcome[0] = [1]", {(1, 0)}),
            ("if m.outcome is not None and len(m.outcome[1]) == 1:\n    m.outcome[0][0] = 1", {(1, 0)}),
            ("i = 1\nm.outcome[i][0] = 1", set()),
            ("m.outcome[-1][0] = 1", set()),
            ("m.outcome = [[1], [2]]", set()),
            ("m.outcome[0][0] = 1\ndel m.outcome[0][0]", set()),
            ("m.outcome[0][0] = 1\nrow = m.outcome[1]", set()),
            ("m.outcome[0][0] = 1\nm.outcome[1].append(2)", set()),
            ("m.outcome[0][0] = 1\n[m][0].outcome[1][0] = 2", set()),
            ("m.outcome[0][0] = 1\n(m if True else m).outcome = [[1], [2]]", set()),
        ):
            doc = TestStringLiteralComparison._doc(
                {
                    "id": "m",
                    "kind": "MatrixQuestion",
                    "rows": ["r1", "r2"],
                    "columns": ["c1"],
                    "input": self._RADIO,
                    "codeBlock": code,
                }
            )

            assert StaticBuilder(QMLState(doc))._unwritten_cells("m") == unwritten, code


@pytest.mark.integration
class TestTheWalkIsTheSpecification:
    """The validator agrees with the runtime walk (D123): a read that raises
    at runtime follows the condition kind (#2258), an item code answered
    before the walk reached it is never asked (#2259), and an item skipped at
    its place is asked later once a later codeBlock makes its gate true
    (#2260). Each questionnaire is also walked through the runtime
    (``unsound``)."""

    _RADIO = {"control": "Radio", "labels": {1: "one", 2: "two"}}

    def _judge(self, *specs: dict[str, Any], init: str | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Every item's classification entry and the issues, after checking
        the questionnaire against every walk of the runtime."""
        doc = TestStringLiteralComparison._doc(*specs, init=init)
        assert unsound(copy.deepcopy(doc)) == []
        processor = ValidationProcessor(QMLState(doc))
        return processor.get_item_classifications(), processor.to_issues()

    @staticmethod
    def _errors(issues: list[dict[str, Any]], item_id: str) -> list[str]:
        return [i["type"] for i in issues if i["item_id"] == item_id and i["severity"] == "error"]

    def test_a_postcondition_ordering_a_none_variable_is_waived(self):
        """#2258: ``0 < v and v < 0`` over codeInit ``v = None`` raises
        ``TypeError``, so the check is waived and every answer is accepted:
        not INFEASIBLE."""
        classes, issues = self._judge(
            {"id": "a", "input": self._RADIO, "postcondition": [{"predicate": "0 < v and v < 0"}]}, init="v = None"
        )

        assert classes["a"]["postcondition"]["invariant"] != "INFEASIBLE"
        assert self._errors(issues, "a") == []

    def test_a_variable_a_skipped_writer_binds_may_be_unbound(self):
        """#2258: only the gated ``w`` assigns ``v``; where ``w`` was skipped
        any read of ``v`` raises ``NameError``, so ``v >= 0 or v < 0`` is no
        ALWAYS gate and ``v > 5 and v < 2`` no INFEASIBLE check."""
        classes, issues = self._judge(
            {"id": "a", "input": self._RADIO},
            {"id": "w", "input": self._RADIO, "precondition": [{"predicate": "a.outcome == 1"}], "codeBlock": "v = 3"},
            {"id": "b", "input": self._RADIO, "precondition": [{"predicate": "v >= 0 or v < 0"}]},
            {"id": "c", "input": self._RADIO, "postcondition": [{"predicate": "v > 5 and v < 2"}]},
        )

        assert classes["b"]["precondition"]["status"] == "CONDITIONAL"
        assert classes["c"]["postcondition"]["invariant"] != "INFEASIBLE"
        assert self._errors(issues, "c") == []

    def test_a_variable_that_always_holds_a_number_keeps_its_verdicts(self):
        """#2258's constraint: the ungated ``a`` always assigns ``v = 3``, so
        no read of ``v`` raises: ``v >= 0 or v < 0`` stays ALWAYS and
        ``v > 5`` stays INFEASIBLE."""
        classes, issues = self._judge(
            {"id": "a", "input": self._RADIO, "codeBlock": "v = 3"},
            {"id": "b", "input": self._RADIO, "precondition": [{"predicate": "v >= 0 or v < 0"}]},
            {"id": "c", "input": self._RADIO, "postcondition": [{"predicate": "v > 5"}]},
        )

        assert classes["b"]["precondition"]["status"] == "ALWAYS"
        assert classes["c"]["postcondition"]["invariant"] == "INFEASIBLE"
        assert "infeasible_postcondition" in self._errors(issues, "c")

    def test_an_item_code_answers_before_the_walk_reaches_it_is_never_asked(self):
        """#2259: ``a``'s codeBlock stores ``b.outcome = 1``, so the runtime
        marks ``b`` visited and never presents it; ``b`` is NEVER, not ALWAYS."""
        from askalot_qml.core.flow_processor import FlowProcessor
        from askalot_qml.models.qml_state import SOURCE_RESPONDENT

        specs = ({"id": "a", "input": self._RADIO, "codeBlock": "b.outcome = 1"}, {"id": "b", "input": self._RADIO})
        state = QMLState(TestStringLiteralComparison._doc(*specs))
        FlowProcessor(state)
        assert FlowProcessor.from_cached_state(state).process_item(state, "a", 2, source=SOURCE_RESPONDENT)["success"]
        after = FlowProcessor.from_cached_state(state).get_current_item(state, backward=False)
        assert after is None or after.get("isLast")

        classes, issues = self._judge(*specs)

        assert classes["b"]["precondition"]["status"] == "NEVER"
        # Its answer exists, so it is not unreachable: a warning, no error.
        assert [(i["type"], i["severity"]) for i in issues if i["item_id"] == "b"] == [
            ("code_answered_item", "warning")
        ]

    def test_a_code_answered_item_whose_gate_is_false_is_still_unreachable(self):
        """#2259: ``b``'s own gate never holds (``a.outcome == 3`` on codes 1
        and 2), so it is NEVER whatever code stores: ``unreachable_item``,
        an error, not the code-answered warning."""
        _, issues = self._judge(
            {"id": "a", "input": self._RADIO, "codeBlock": "b.outcome = 1"},
            {"id": "b", "input": self._RADIO, "precondition": [{"predicate": "a.outcome == 3"}]},
        )

        assert [i["type"] for i in issues if i["item_id"] == "b"] == ["unreachable_item"]

    def test_an_item_code_answers_in_some_walks_is_conditional_with_no_finding(self):
        """#2259: ``a`` stores into ``b`` only when it is answered 1, so ``b``
        is asked on the other walks: CONDITIONAL, and nothing is reported."""
        classes, issues = self._judge(
            {"id": "a", "input": self._RADIO, "codeBlock": "if a.outcome == 1:\n    b.outcome = 1"},
            {"id": "b", "input": self._RADIO},
        )

        assert classes["b"]["precondition"]["status"] == "CONDITIONAL"
        assert [i["type"] for i in issues if i["item_id"] == "b"] == []

    def test_a_store_of_none_answers_nothing(self):
        """#2259: ``b.outcome = None`` changes nothing, so ``b`` is not marked
        visited and the walk still asks it: ALWAYS."""
        classes, _ = self._judge(
            {"id": "a", "input": self._RADIO, "codeBlock": "b.outcome = None"}, {"id": "b", "input": self._RADIO}
        )

        assert classes["b"]["precondition"]["status"] == "ALWAYS"

    def test_a_store_undone_in_the_same_block_answers_nothing(self):
        """#2259 (Codex on #2303): ``b.outcome = 1`` then ``b.outcome = None``
        leaves ``b`` as it was, and the runtime judges the outcome the block
        leaves, so ``b`` stays unvisited and is asked: not NEVER, no
        ``code_answered_item``."""
        classes, issues = self._judge(
            {"id": "a", "input": self._RADIO, "codeBlock": "b.outcome = 1\nb.outcome = None"},
            {"id": "b", "input": self._RADIO},
        )

        assert classes["b"]["precondition"]["status"] != "NEVER"
        assert [i["type"] for i in issues if i["item_id"] == "b"] == []

    def test_a_comprehension_local_does_not_hide_the_outer_variable(self):
        """#2258 (Codex on #2303): the ``v`` a comprehension binds is its own;
        the outer ``v > 5 and v < 2`` still reads codeInit's ``None``, raises
        and is waived: not INFEASIBLE."""
        classes, issues = self._judge(
            {
                "id": "a",
                "input": self._RADIO,
                "postcondition": [{"predicate": "v > 5 and v < 2 and all(v >= 0 for v in range(2))"}],
            },
            init="v = None",
        )

        assert classes["a"]["postcondition"]["invariant"] != "INFEASIBLE"
        assert self._errors(issues, "a") == []

    def test_a_later_write_bounds_the_answer_it_leaves(self):
        """#2260 (Codex on #2303): the later ``c`` writes ``a = 2``, so ``a``
        is 1 or 2 when the walk could ask ``b`` again, never 3: ``b``'s
        ``a.outcome == 3`` stays NEVER, an ``unreachable_item``."""
        classes, issues = self._judge(
            {"id": "a", "input": self._RADIO, "codeBlock": "a.outcome = 1"},
            {"id": "b", "input": self._RADIO, "precondition": [{"predicate": "a.outcome == 3"}]},
            {"id": "c", "input": self._RADIO, "codeBlock": "a.outcome = 2"},
        )

        assert classes["b"]["precondition"]["status"] == "NEVER"
        assert self._errors(issues, "b") == ["unreachable_item"]

    def test_a_verdict_only_the_later_state_withholds_is_reported(self):
        """#1815 through #2260: ``b``'s ``mode == "a"`` is decided where the
        walk first reaches ``b``, but ``c``'s later write leaves ``mode`` free
        if ``b`` is asked after it, which withholds TAUTOLOGICAL; that is an
        ``inexact_condition`` on ``b``, never silent."""
        _, issues = self._judge(
            {"id": "a", "input": self._RADIO},
            {
                "id": "b",
                "input": self._RADIO,
                "precondition": [{"predicate": "a.outcome == 1 or v > 2"}],
                "postcondition": [{"predicate": 'mode == "a"'}],
            },
            {"id": "c", "input": self._RADIO, "precondition": [{"predicate": "b.outcome != 5"}],
             "codeBlock": 'mode = "b"\nv = 3'},
            init='mode = "a"\nv = 0',
        )

        assert "inexact_condition" in [i["type"] for i in issues if i["item_id"] == "b"]

    def test_a_code_answered_item_is_drawn_as_a_warning(self):
        """#2259: the diagram IR names a code-answered item ``code_answered``,
        not ``never`` (QML Explorer draws that as the warning mustard rim)."""
        doc = TestStringLiteralComparison._doc(
            {"id": "a", "input": self._RADIO, "codeBlock": "b.outcome = 1"}, {"id": "b", "input": self._RADIO}
        )
        graph = ValidationProcessor(QMLState(doc)).generate_validation_graph()

        assert {item["id"]: item["classification"] for item in graph["items"]}["b"] == "code_answered"

    def test_an_item_a_later_codeblock_makes_reachable_is_not_never(self):
        """#2260, fuzzer seed 3943's numeric form: ``b`` (``v > 2``) is
        skipped at its place, and ``c``'s ``v = c.outcome + 1`` makes ``v``
        3, after which the walk asks ``b``: not NEVER, no ``unreachable_item``."""
        classes, issues = self._judge(
            {"id": "a", "input": self._RADIO},
            {"id": "b", "input": self._RADIO, "precondition": [{"predicate": "v > 2"}],
             "codeBlock": "if w not in [1, 0]:\n    v = 2"},
            {"id": "c", "input": self._RADIO,
             "codeBlock": "if 9 == v:\n    b.outcome = 3 - b.outcome\nelse:\n    w = 2\nv = c.outcome + 1"},
            {"id": "d", "input": self._RADIO},
            init="v = 2\nw = 5",
        )

        assert classes["b"]["precondition"]["status"] != "NEVER"
        assert self._errors(issues, "b") == []

    def test_a_later_code_written_answer_reasks_the_item(self):
        """#2260 through an answer (Codex on #2298): ``a`` writes ``a = 1``,
        ``b`` is gated on ``a == 2``, and the ungated ``c`` writes ``a = 2``,
        after which the walk asks ``b``: not NEVER."""
        classes, issues = self._judge(
            {"id": "a", "input": self._RADIO, "codeBlock": "a.outcome = 1"},
            {"id": "b", "input": self._RADIO, "precondition": [{"predicate": "a.outcome == 2"}]},
            {"id": "c", "input": self._RADIO, "codeBlock": "a.outcome = 2"},
        )

        assert classes["b"]["precondition"]["status"] != "NEVER"
        assert self._errors(issues, "b") == []

    @pytest.mark.parametrize("init", [None, "v = None"])
    def test_an_augmented_read_that_raises_stops_the_store_after_it(self, init):
        """#2258/#2259: ``v += 1`` reads ``v`` first, so unbound or ``None``
        it raises and the store after it never runs: ``b`` is asked."""
        classes, issues = self._judge(
            {"id": "a", "input": self._RADIO, "codeBlock": "v += 1\nb.outcome = 1"},
            {"id": "b", "input": self._RADIO},
            init=init,
        )

        assert classes["b"]["precondition"]["status"] != "NEVER"
        assert [i["type"] for i in issues if i["item_id"] == "b"] == []

    def test_a_codeinit_raise_leaves_a_later_name_unbound(self):
        """#2258: codeInit stops at ``int('z')``, so ``v = 0`` never runs and
        ``v == 0`` raises: no ALWAYS gate."""
        classes, _ = self._judge(
            {"id": "a", "input": self._RADIO},
            {"id": "b", "input": self._RADIO, "precondition": [{"predicate": "v == 0"}]},
            init="x = int('z')\nv = 0",
        )

        assert classes["b"]["precondition"]["status"] != "ALWAYS"

    def test_a_codeinit_copy_of_an_answer_is_none(self):
        """#2258: codeInit runs before any answer, so ``v = a.outcome`` is
        ``None`` and ``v > 0`` raises: no ALWAYS gate."""
        classes, _ = self._judge(
            {"id": "a", "input": self._RADIO},
            {"id": "b", "input": self._RADIO, "precondition": [{"predicate": "v > 0"}]},
            init="v = a.outcome",
        )

        assert classes["b"]["precondition"]["status"] != "ALWAYS"

    def test_a_store_of_the_value_codeinit_set_answers_nothing(self):
        """#2259: the runtime marks an item visited only when a codeBlock
        changes its outcome; ``b.outcome = 1`` over codeInit's ``1`` does not,
        so ``b`` is asked: not NEVER."""
        classes, issues = self._judge(
            {"id": "a", "input": self._RADIO, "codeBlock": "b.outcome = 1"},
            {"id": "b", "input": self._RADIO},
            init="b.outcome = 1",
        )

        assert classes["b"]["precondition"]["status"] != "NEVER"
        assert [i["type"] for i in issues if i["item_id"] == "b"] == []


@pytest.mark.integration
class TestNameCollisionScoping:
    """The lint name oracles must be scope-aware, not a file-wide flattened union.

    A comprehension / generator / lambda local does not leak out of its own
    expression in Python 3, so reusing such a name in one unit must NOT define,
    un-freeze, or count-as-read a same-named variable that lives in an unrelated
    unit. These lock the fix for the file-wide-union suppression class: an
    unrelated ``[... for X in ...]`` elsewhere in the document silently erased a
    real undefined_name error (#1), a frozen-gate unreachable_item error (#2),
    and a write_only warning (#3/#4).
    """

    def test_phantom_survives_unrelated_comprehension_reuse(self):
        """A genuine phantom stays an undefined_name error even when an unrelated
        item's codeBlock binds the same name as a comprehension local."""
        state = QMLState(
            {
                "title": "collision-phantom",
                "blocks": [{"id": "b", "kind": "Group", "title": "B"}],
                "items": [
                    {
                        "id": "q_gate",
                        "blockId": "b",
                        "kind": "Question",
                        "title": "gated on a phantom",
                        "input": {"control": "Editbox", "min": 0, "max": 10},
                        "precondition": [{"predicate": "smoking_status == 1"}],
                    },
                    {
                        "id": "q_other",
                        "blockId": "b",
                        "kind": "Question",
                        "title": "unrelated comprehension reuses the name",
                        "input": {"control": "Editbox", "min": 0, "max": 10},
                        "codeBlock": "counts = [smoking_status * 2 for smoking_status in [1, 2, 3]]",
                    },
                ],
            }
        )
        undefined = [i for i in ValidationProcessor(state).to_issues() if i["type"] == "undefined_name"]
        assert len(undefined) == 1, (
            f"phantom suppressed by an unrelated comprehension-local reuse; got {undefined}"
        )
        assert undefined[0]["item_id"] == "q_gate"
        assert "smoking_status" in undefined[0]["message"]

    def test_frozen_gate_survives_unrelated_comprehension_reuse(self):
        """A frozen-gate unreachable_item error stays fired even when an unrelated
        item's comprehension binds the frozen variable's name."""
        state = QMLState(
            {
                "title": "collision-frozen",
                "codeInit": "has_partner = 0",
                "blocks": [{"id": "b", "kind": "Group", "title": "B"}],
                "items": [
                    {
                        "id": "q_partner_name",
                        "blockId": "b",
                        "kind": "Question",
                        "title": "gated on a frozen constant",
                        "input": {"control": "Editbox", "min": 0, "max": 10},
                        "precondition": [{"predicate": "has_partner == 1"}],
                    },
                    {
                        "id": "q_other",
                        "blockId": "b",
                        "kind": "Question",
                        "title": "unrelated comprehension reuses the name",
                        "input": {"control": "Editbox", "min": 0, "max": 10},
                        "codeBlock": "flags = [has_partner for has_partner in [0, 1, 1]]",
                    },
                ],
            }
        )
        unreachable = [
            i for i in ValidationProcessor(state).to_issues() if i["type"] == "unreachable_item"
        ]
        assert any(i["item_id"] == "q_partner_name" for i in unreachable), (
            f"frozen-gate dead code suppressed by an unrelated comprehension-local reuse; "
            f"got {unreachable}"
        )

    def test_write_only_survives_unrelated_comprehension_reuse(self):
        """A write-only variable stays flagged even when an unrelated item's
        comprehension-local shadow reuses its name (a comprehension local is not
        a read of the outer variable)."""
        state = QMLState(
            {
                "title": "collision-write-only",
                "codeInit": "path = 0",
                "blocks": [{"id": "b", "kind": "Group", "title": "B"}],
                "items": [
                    {
                        "id": "q_a",
                        "blockId": "b",
                        "kind": "Question",
                        "title": "assigns the write-only var",
                        "input": {"control": "Editbox", "min": 0, "max": 10},
                        "codeBlock": "path = 1",
                    },
                    {
                        "id": "q_other",
                        "blockId": "b",
                        "kind": "Question",
                        "title": "unrelated comprehension reuses the name",
                        "input": {"control": "Editbox", "min": 0, "max": 10},
                        "codeBlock": "doubled = [path * 2 for path in [1, 2, 3]]",
                    },
                ],
            }
        )
        write_only = [
            i for i in ValidationProcessor(state).to_issues() if i["type"] == "write_only_variable"
        ]
        assert any(i["message"] and "path" in i["message"] for i in write_only), (
            f"write-only var suppressed by an unrelated comprehension-local shadow; got {write_only}"
        )


@pytest.mark.integration
class TestCensusNonNameProducers:
    """The read/write census must see producers bound via non-Name targets.

    ``_scan_code`` originally recorded only ``ast.Name`` assignment targets, so a
    variable produced via tuple-unpack / for-loop / walrus / with-as was invisible
    to the census: a legitimate second producer looked like a single-assignment
    alias (#6), and a non-Name-only producer that is never read escaped the
    write-only lint entirely (#7).
    """

    def test_non_name_second_producer_is_not_a_pass_through_alias(self):
        """One bare-outcome Name assignment PLUS a tuple-unpack producer is a
        two-producer consolidation, not a pass-through alias."""
        state = QMLState(
            {
                "title": "census-consolidation",
                "blocks": [{"id": "b", "kind": "Group", "title": "B"}],
                "items": [
                    {
                        "id": "q_src",
                        "blockId": "b",
                        "kind": "Question",
                        "title": "source",
                        "input": {"control": "Editbox", "min": 0, "max": 10},
                    },
                    {
                        "id": "q_a",
                        "blockId": "b",
                        "kind": "Question",
                        "title": "bare-outcome producer",
                        "input": {"control": "Editbox", "min": 0, "max": 10},
                        "codeBlock": "consolidated = q_src.outcome",
                    },
                    {
                        "id": "q_b",
                        "blockId": "b",
                        "kind": "Question",
                        "title": "tuple-unpack second producer",
                        "input": {"control": "Editbox", "min": 0, "max": 10},
                        "codeBlock": "consolidated, spare = 5, 6",
                    },
                    {
                        "id": "q_c",
                        "blockId": "b",
                        "kind": "Question",
                        "title": "reads the consolidated var",
                        "input": {"control": "Editbox", "min": 0, "max": 10},
                        "precondition": [{"predicate": "consolidated >= 0"}],
                    },
                ],
            }
        )
        alias = [
            i for i in ValidationProcessor(state).to_issues() if i["type"] == "pass_through_alias"
        ]
        assert all("consolidated" not in (i["message"] or "") for i in alias), (
            f"a two-producer consolidation was mis-flagged a pass-through alias; got {alias}"
        )

    def test_non_name_only_producer_is_write_only_when_unread(self):
        """A variable produced ONLY via a tuple-unpack target, never read, is
        write-only — the census must see the non-Name producer to flag it."""
        state = QMLState(
            {
                "title": "census-nonname-writeonly",
                "blocks": [{"id": "b", "kind": "Group", "title": "B"}],
                "items": [
                    {
                        "id": "q_src",
                        "blockId": "b",
                        "kind": "Question",
                        "title": "source",
                        "input": {"control": "Editbox", "min": 0, "max": 10},
                    },
                    {
                        "id": "q_a",
                        "blockId": "b",
                        "kind": "Question",
                        "title": "produces dead_var only via tuple-unpack, never read",
                        "input": {"control": "Editbox", "min": 0, "max": 10},
                        "codeBlock": "dead_var, spare = q_src.outcome, 0",
                    },
                ],
            }
        )
        write_only = [
            i for i in ValidationProcessor(state).to_issues() if i["type"] == "write_only_variable"
        ]
        assert any("dead_var" in (i["message"] or "") for i in write_only), (
            f"a non-Name-only unread producer escaped the write-only lint; got {write_only}"
        )


@pytest.mark.integration
class TestReservedSentinelItemIds:
    """Item ids ``__init__`` and ``codeInit`` collide with internal sentinels, and
    an id that is not a Python identifier can be named by no condition; both
    are rejected by the loader (#3 full-base gating corruption / frozen-oracle
    pollution; #5 hygiene-owner misroute to item_id=None)."""

    @pytest.mark.parametrize("reserved", ["__init__", "codeInit"])
    def test_reserved_item_id_is_rejected(self, reserved):
        raw = {
            "questionnaire": {
                "title": "reserved-id",
                "blocks": [
                    {
                        "id": "b",
                        "kind": "Group",
                        "title": "B",
                        "items": [
                            {
                                "id": reserved,
                                "kind": "Question",
                                "title": "misnamed",
                                "input": {"control": "Editbox", "min": 0, "max": 10},
                            }
                        ],
                    }
                ],
            }
        }
        loader = QMLLoader(schema_path=None)
        with pytest.raises(ValueError, match="reserved"):
            loader.load_from_string(_dump_yaml(raw))

    @pytest.mark.parametrize("item_id", ["m@0@0", "q-1", "1q", "if", "\ufb01rst", "len", "math"])
    def test_an_id_conditions_cannot_name_is_rejected(self, item_id):
        """``m@0@0`` would share matrix ``m``'s Z3 cell (#1783); no condition
        could read any of these as ``<id>.outcome``: Python parses
        ``\ufb01rst.outcome`` (a ligature) as ``first``, and an item ``len`` or
        ``math`` would shadow the sandbox builtin in every condition."""
        raw = {
            "questionnaire": {
                "title": "bad-id",
                "blocks": [
                    {
                        "id": "b",
                        "kind": "Group",
                        "title": "B",
                        "items": [
                            {
                                "id": item_id,
                                "kind": "Question",
                                "title": "misnamed",
                                "input": {"control": "Editbox", "min": 0, "max": 10},
                            }
                        ],
                    }
                ],
            }
        }
        with pytest.raises(ValueError, match="not a name conditions can read"):
            QMLLoader(schema_path=None).load_from_string(_dump_yaml(raw))


@pytest.mark.integration
class TestDistinctOverSkippableIsExplained:
    """#1799: a ``len(set([...])) == k`` the Z3 model refuses because its
    Questions may be unanswered (#1785) names those items and the guard that
    keeps it proven, instead of a generic could-not-lower message."""

    _SET = "len(set([q1.outcome, q2.outcome, q3.outcome])) == 3"
    _GUARDED = (
        "q1.outcome is not None and q2.outcome is not None and q3.outcome is not None and " + _SET
    )

    def _state(self, predicate: str) -> QMLState:
        radio = {"control": "Radio", "labels": {1: "A", 2: "B", 3: "C"}}
        items = [
            {"id": "g", "blockId": "b", "kind": "Question", "title": "g",
             "input": {"control": "Radio", "labels": {1: "y", 2: "n"}}},
            *(
                {"id": f"q{i}", "blockId": "b", "kind": "Question", "title": f"q{i}",
                 "input": radio, "precondition": [{"predicate": "g.outcome == 1"}]}
                for i in (1, 2, 3)
            ),
            {"id": "r", "blockId": "b", "kind": "Question", "title": "r", "input": radio,
             "precondition": [{"predicate": predicate}]},
        ]
        return QMLState({"title": "t", "blocks": [{"id": "b", "title": "B"}], "items": items})

    def _skipped(self, predicate: str) -> list[dict]:
        return [
            i for i in ValidationProcessor(self._state(predicate)).to_issues()
            if i["type"] == "skipped_condition" and i["item_id"] == "r"
        ]

    def test_the_warning_names_the_items_and_the_guard(self):
        issues = self._skipped(self._SET)

        assert len(issues) == 1, issues
        assert "'q1', 'q2', 'q3'" in issues[0]["message"]
        assert "q1.outcome is not None and q2.outcome is not None" in issues[0]["suggestion"]

    def test_the_suggested_guard_is_proven(self):
        assert self._skipped(self._GUARDED) == []

    def test_a_set_check_the_pattern_never_lowers_names_no_item(self):
        """``>=`` is no distinct-values pattern, so a guard would not prove it."""
        issues = self._skipped("len(set([q1.outcome, q2.outcome, q3.outcome])) >= 2")

        assert issues and "distinct-values" not in issues[0]["message"], issues

    @pytest.mark.parametrize("comparator", ["2", "x"])
    def test_a_set_check_a_guard_would_not_prove_names_no_item(self, comparator):
        """``== 2`` over three items is no all-distinct check and ``== x`` no
        build-time count, so the guarded form fails too: no guard suggested."""
        issues = self._skipped(f"len(set([q1.outcome, q2.outcome, q3.outcome])) == {comparator}")

        assert issues and "distinct-values" not in issues[0]["message"], issues

    @staticmethod
    def _capped(state: QMLState, *item_ids: str) -> QMLState:
        """Move *item_ids* into a ``count: 1`` Group block."""
        state["blocks"].append({"id": "cg", "title": "CG", "kind": "Group", "count": 1})
        for item in state["items"]:
            if item["id"] in item_ids:
                item.update(blockId="cg", _group_block_id="cg", _group_count=1)
        return state

    def test_a_code_block_refusal_is_not_blamed_on_a_condition(self):
        """Codex on PR #1803: the capped-Group pass rebuilds a member's
        conditions after its codeBlock was lowered, so the codeBlock's refused
        distinct check must not be reported against a condition holding none."""
        state = self._capped(self._state("r.outcome is not None"), "r")
        state["items"][-1]["codeBlock"] = (
            "x = 1 if len(set([q1.outcome, q2.outcome, q3.outcome])) == 3 else 0"
        )

        gaps = StaticBuilder(state).coverage_gaps.get("r", [])

        assert not any(g.get("skippable_items") for g in gaps), gaps

    def test_no_guard_is_suggested_for_capped_group_members(self):
        """A None test on a Roster or capped-Group member never lowers, so a
        guard on it would not prove the check: the items are not named."""
        state = self._capped(self._state(self._SET), "q1", "q2", "q3")

        gaps = StaticBuilder(state).coverage_gaps.get("r", [])

        assert gaps and not any(g.get("skippable_items") for g in gaps), gaps

    def test_a_guarded_set_is_not_blamed_when_something_else_fails(self):
        """A guarded distinct check beside a division (which never lowers)
        is a gap for the division; its guarded items are not named."""
        issues = self._skipped(self._GUARDED + " and g.outcome / 2 > 0")

        assert issues and "distinct-values" not in issues[0]["message"], issues


@pytest.mark.integration
class TestEveryInexactConditionIsVisible:
    """#1815: a condition that lowers wider than it is (a raise on a skipped
    item's None the model cannot place, #1775) makes the classifier withhold
    ALWAYS / TAUTOLOGICAL, and the author is told so: an ``inexact_condition``
    warning naming the item it reads. Over every fixture, each item whose
    pre- or postcondition is inexact carries an ``inexact_condition`` or
    ``skipped_condition`` warning, or an error.

    Since #1779 a raise is placed exactly wherever a condition leaf certainly
    evaluates it (under ``not``, in any ``or`` operand, in a postcondition);
    a read through a call is not placed, so ``_WIDE`` is the wide example
    (``abs(None)`` raises, so the wide formula is sound). A read through a
    ternary branch is refused instead (#1867, a ``skipped_condition``)."""

    _WIDE = "abs(q.outcome) >= 0"

    def _state(self, predicate: str, kind: str = "precondition") -> QMLState:
        items = [
            {"id": "g", "blockId": "b", "kind": "Question", "title": "g",
             "input": {"control": "Radio", "labels": {1: "y", 2: "n"}}},
            {"id": "q", "blockId": "b", "kind": "Question", "title": "q",
             "input": {"control": "Editbox", "min": 0, "max": 9},
             "precondition": [{"predicate": "g.outcome == 1"}]},
            {"id": "r", "blockId": "b", "kind": "Question", "title": "r",
             "input": {"control": "Editbox", "min": 0, "max": 9},
             kind: [{"predicate": predicate}]},
        ]
        return QMLState({"title": "t", "blocks": [{"id": "b", "title": "B"}], "items": items})

    def _inexact(self, predicate: str, kind: str = "precondition") -> list[dict]:
        return [
            i for i in ValidationProcessor(self._state(predicate, kind)).to_issues()
            if i["type"] == "inexact_condition" and i["item_id"] == "r"
        ]

    def test_a_raise_through_a_call_is_a_warning_naming_the_item(self):
        issues = self._inexact(self._WIDE)

        assert len(issues) == 1, issues
        assert issues[0]["severity"] == "warning"
        assert "'q'" in issues[0]["message"] and "ALWAYS" in issues[0]["message"]
        assert "q.outcome is not None and" in issues[0]["suggestion"]

    def test_a_raising_postcondition_through_a_call_is_a_warning(self):
        issues = self._inexact("abs(q.outcome) + r.outcome < 20", kind="postcondition")

        assert len(issues) == 1 and "'q'" in issues[0]["message"], issues

    def test_a_group_slot_raise_names_the_group(self):
        """The group is answered, but a slot may be blank: the raise sits in a
        comprehension under ``not``, so the warning names the group."""
        state = self._state("qg.outcome is not None and not all(qg.outcome[i] > 1 for i in range(2))")
        state["items"].insert(2, {
            "id": "qg", "blockId": "b", "kind": "QuestionGroup", "title": "qg",
            "questions": ["A", "B"], "input": {"control": "Radio", "labels": {1: "y", 2: "n"}},
        })
        issues = [
            i for i in ValidationProcessor(QMLState(dict(state))).to_issues()
            if i["type"] == "inexact_condition" and i["item_id"] == "r"
        ]

        assert len(issues) == 1 and "'qg'" in issues[0]["message"], issues

    def test_a_textarea_owner_is_warned_too(self):
        """The build pass skips Textarea owners, so the gap
        is recorded where exactness is decided, not where the model is built."""
        state = self._state(self._WIDE)
        state["items"][-1]["input"] = {"control": "Textarea"}
        issues = [
            i for i in ValidationProcessor(state).to_issues()
            if i["type"] == "inexact_condition" and i["item_id"] == "r"
        ]

        assert len(issues) == 1, issues

    def test_an_empty_group_fold_is_exact(self):
        """A fold over a group with no questions reads no
        slot, so nothing is waived and the postcondition stays TAUTOLOGICAL."""
        state = self._state(
            "qg.outcome is None or sum(qg.outcome[i] for i in range(len(qg.questions))) == 0",
            kind="postcondition",
        )
        state["items"].insert(2, {
            "id": "qg", "blockId": "b", "kind": "QuestionGroup", "title": "qg",
            "questions": [], "input": {"control": "Radio", "labels": {1: "y", 2: "n"}},
        })
        processor = ValidationProcessor(QMLState(dict(state)))

        assert processor.get_item_classifications()["r"]["postcondition"]["invariant"] == "TAUTOLOGICAL"
        assert not any(i["type"] == "inexact_condition" for i in processor.to_issues())

    def test_the_suggested_postcondition_guard_is_exact(self):
        assert self._inexact("q.outcome is None or (q.outcome + r.outcome < 20)", kind="postcondition") == []

    def test_a_proven_never_withholds_nothing(self):
        """A wider formula still proves NEVER: the error speaks, no warning."""
        processor = ValidationProcessor(self._state(f"{self._WIDE} and g.outcome == 3"))
        issues = [i for i in processor.to_issues() if i["item_id"] == "r"]

        assert [i["type"] for i in issues] == ["unreachable_item"], issues

    def test_an_unreachable_items_postcondition_withholds_nothing(self):
        """A dead item's postcondition is vacuous: ``unreachable_item`` speaks."""
        state = self._state("abs(q.outcome) + r.outcome < 20", kind="postcondition")
        state["items"][-1]["precondition"] = [{"predicate": "g.outcome == 3"}]
        issues = [i for i in ValidationProcessor(state).to_issues() if i["item_id"] == "r"]

        assert [i["type"] for i in issues] == ["unreachable_item"], issues

    def test_the_postcondition_suggestion_is_the_waiving_guard(self):
        """A postcondition that fails on None blocks the respondent, so the
        guard suggested for one is ``is None or``, never ``is not None and``."""
        issues = self._inexact("abs(q.outcome) + r.outcome < 20", kind="postcondition")

        assert "q.outcome is None or (…)" in issues[0]["suggestion"], issues
        assert "is not None and" not in issues[0]["suggestion"], issues

    def test_a_skippable_read_through_a_ternary_is_a_warning_naming_the_item(self):
        """#1867: the ternary passes q's None on to ``in``, which reads it
        without raising, so the condition is refused (not proven NEVER) and
        the ``skipped_condition`` warning names q and its guard."""
        processor = ValidationProcessor(self._state("not ((q.outcome if g.outcome == 1 else 0) in [0, 1, 2])"))
        issues = [i for i in processor.to_issues() if i["item_id"] == "r"]

        assert [i["type"] for i in issues] == ["skipped_condition"], issues
        assert "'q'" in issues[0]["message"] and "ternary" in issues[0]["message"]
        assert "q.outcome is not None and (…)" in issues[0]["suggestion"]

    def test_a_ternary_postcondition_is_guarded_the_way_it_fails(self):
        """A postcondition is waived on None, so its guard is ``is None or``."""
        processor = ValidationProcessor(
            self._state("(q.outcome if g.outcome == 1 else 0) == r.outcome", kind="postcondition")
        )
        issues = [i for i in processor.to_issues() if i["item_id"] == "r" and i["type"] == "skipped_condition"]

        assert issues and "q.outcome is None or (…)" in issues[0]["suggestion"], issues

    def test_a_codeblock_guard_is_no_gap_on_its_item(self):
        """The ``uninitialized_read`` lint compiles a codeBlock ``if`` guard under
        its item's id; a wide guard is not the item's precondition #0."""
        state = self._state("g.outcome == 1")
        state["items"][-1]["codeBlock"] = f"if {self._WIDE}:\n    v = 1\n"
        state["items"].append({
            "id": "z", "blockId": "b", "kind": "Question", "title": "z",
            "input": {"control": "Editbox", "min": 0, "max": 9},
            "precondition": [{"predicate": "v == 1"}],
        })
        processor = ValidationProcessor(state)
        processor.to_issues()

        assert "r" not in processor.engine.static_builder.coverage_gaps

    @pytest.mark.parametrize(
        "predicate",
        [
            "q.outcome > 3",
            "g.outcome == 1 and q.outcome > 3",
            "g.outcome == 2 or q.outcome > 3",
            "q.outcome is not None and not (q.outcome >= 0)",
            "q.outcome > 3 or g.outcome == 2",
            "not (q.outcome >= 0) or g.outcome == 2",
            "0 <= q.outcome <= 9 or g.outcome == 2",
            "q.outcome % 2 or g.outcome == 2",
        ],
    )
    def test_an_exact_lowering_raises_no_warning(self, predicate):
        """A raise placed exactly (#1779: under ``and``, ``not``, in any ``or``
        operand, a chain, a truth-tested arithmetic leaf, or behind a None
        guard) withholds nothing."""
        assert self._inexact(predicate) == []

    @pytest.mark.parametrize(
        "filename", sorted(str(p.relative_to(FIXTURES_DIR)) for p in FIXTURES_DIR.rglob("*.qml"))
    )
    def test_every_inexact_condition_in_a_fixture_is_reported(self, filename):
        try:
            processor = _processor(filename)
        except Exception:
            pytest.skip(f"{filename} does not load (a load-failure fixture)")
        # Only a finding that speaks to the condition's verification counts:
        # another warning on the same item (none_unsafe_reference) must not
        # stand in for the missing one.
        flagged = {
            i["item_id"] for i in processor.to_issues()
            if i["severity"] == "error" or i["type"] in ("inexact_condition", "skipped_condition")
        }
        builder = processor.engine.static_builder
        # Judged per condition, against its owner: a block's condition is
        # reported on the block, and a finding on the block must not stand in
        # for an item's own inexact condition.
        silent = [
            (item_id, kind, idx)
            for item_id, details in builder.item_details.items()
            for kind, key in (("precondition", "preconditions"), ("postcondition", "postconditions"))
            for idx, condition in enumerate(details.get(key) or [])
            if not builder._compile_conditions(item_id, [condition], kind, record_wide=False)[1]
            and builder.condition_owner(item_id, kind, idx)[0] not in flagged
        ]

        assert silent == [], silent


@pytest.mark.integration
class TestABlockConditionIsReportedOnce:
    """#1817: a block's condition is composed into each of its items, so the
    builder records its gap per item; the finding is reported once, against the
    block, and verification coverage counts it once."""

    def _state(self, block_pre: str, item_pre: str | None = None) -> QMLState:
        radio = {"control": "Radio", "labels": {1: "y", 2: "n"}}
        items = [
            {"id": "g", "blockId": "b1", "kind": "Question", "title": "g", "input": radio},
            {"id": "q", "blockId": "b1", "kind": "Question", "title": "q",
             "input": {"control": "Editbox", "min": 0, "max": 9},
             "precondition": [{"predicate": "g.outcome == 1"}]},
            *(
                {"id": f"x{i}", "blockId": "b2", "kind": "Question", "title": f"x{i}", "input": radio,
                 **({"precondition": [{"predicate": item_pre}]} if item_pre else {})}
                for i in range(3)
            ),
        ]
        blocks = [{"id": "b1", "title": "B1"},
                  {"id": "b2", "title": "B2", "precondition": [{"predicate": block_pre}]}]
        return QMLState({"title": "t", "blocks": blocks, "items": items})

    _WIDE = TestEveryInexactConditionIsVisible._WIDE

    @pytest.mark.parametrize(("block_pre", "issue_type"), [
        (TestEveryInexactConditionIsVisible._WIDE, "inexact_condition"),
        ("len(set([g.outcome, q.outcome])) >= 1", "skipped_condition"),
    ])
    def test_one_finding_against_the_block(self, block_pre, issue_type):
        issues = [i for i in ValidationProcessor(self._state(block_pre)).to_issues() if i["type"] == issue_type]

        assert [i["item_id"] for i in issues] == ["b2"], issues
        assert issues[0]["message"].startswith("Block 'b2' has a precondition")

    def test_items_that_disagree_on_it_still_give_one_finding(self):
        """The same block predicate can lower differently per item (here q's
        own outcome is a self-read for q, a skippable read for r): one finding,
        the stronger, against the block."""
        radio = {"control": "Radio", "labels": {1: "y", 2: "n"}}
        editbox = {"control": "Editbox", "min": 0, "max": 9}
        state = QMLState({
            "title": "t",
            "blocks": [{"id": "b0", "title": "B0"},
                       {"id": "b", "title": "B", "precondition": [{"predicate": "g.outcome == 1"}],
                        "postcondition": [{"predicate": "len(set([q.outcome])) == 1 and r.outcome > 0"}]}],
            "items": [
                {"id": "g", "blockId": "b0", "kind": "Question", "title": "g", "input": radio},
                {"id": "q", "blockId": "b", "kind": "Question", "title": "q", "input": editbox},
                {"id": "r", "blockId": "b", "kind": "Question", "title": "r", "input": editbox},
            ],
        })
        found = [
            (i["item_id"], i["type"]) for i in ValidationProcessor(state).to_issues()
            if i["type"] in ("inexact_condition", "skipped_condition")
        ]

        assert found == [("b", "skipped_condition")], found

    def test_the_block_finding_guards_every_read_any_item_finds_wide(self):
        """Each member answers its own read, so q's gap names r and r's names
        q; the block's one finding names and guards both."""
        editbox = {"control": "Editbox", "min": 0, "max": 9}
        state = QMLState({
            "title": "t",
            "blocks": [{"id": "b0", "title": "B0"},
                       {"id": "b", "title": "B",
                        "postcondition": [{"predicate": (
                            "abs(q.outcome) + abs(r.outcome) > 6"
                        )}]}],
            "items": [
                {"id": "g", "blockId": "b0", "kind": "Question", "title": "g",
                 "input": {"control": "Radio", "labels": {1: "y", 2: "n"}}},
                {"id": "q", "blockId": "b", "kind": "Question", "title": "q", "input": editbox,
                 "precondition": [{"predicate": "g.outcome == 1"}]},
                {"id": "r", "blockId": "b", "kind": "Question", "title": "r", "input": editbox,
                 "precondition": [{"predicate": "g.outcome == 2"}]},
            ],
        })
        issues = [i for i in ValidationProcessor(state).to_issues() if i["type"] == "inexact_condition"]

        assert [i["item_id"] for i in issues] == ["b"], issues
        assert "it reads 'r', 'q'" in issues[0]["message"] or "it reads 'q', 'r'" in issues[0]["message"]
        assert "q.outcome is None" in issues[0]["suggestion"]
        assert "r.outcome is None" in issues[0]["suggestion"]

    def test_an_item_condition_beside_it_stays_the_items(self):
        issues = [
            i for i in ValidationProcessor(self._state("g.outcome == 1", self._WIDE)).to_issues()
            if i["type"] == "inexact_condition"
        ]

        assert sorted(i["item_id"] for i in issues) == ["x0", "x1", "x2"], issues

    def test_verification_coverage_counts_it_once(self):
        report = ValidationProcessor(self._state(self._WIDE)).get_quality_report()
        d4 = report["dimensions"]["verification_coverage"]

        assert d4["metrics"]["degraded_predicates"] == 1, d4
        assert [o["item_id"] for o in d4["offenders"]] == ["b2"]


@pytest.mark.integration
class TestHygieneOwnerFallback:
    """A hygiene issue for a variable assigned only in codeInit carries the
    ``"codeInit"`` owner label, never ``item_id=None`` (#8 — every issue type must
    populate item_id with a real owner string)."""

    def test_codeinit_only_write_only_owner_is_codeinit(self):
        state = QMLState(
            {
                "title": "codeinit-only-writeonly",
                "codeInit": "orphan = 7",
                "blocks": [{"id": "b", "kind": "Group", "title": "B"}],
                "items": [
                    {
                        "id": "q_a",
                        "blockId": "b",
                        "kind": "Question",
                        "title": "reads nothing relevant",
                        "input": {"control": "Editbox", "min": 0, "max": 10},
                    }
                ],
            }
        )
        write_only = [
            i for i in ValidationProcessor(state).to_issues() if i["type"] == "write_only_variable"
        ]
        orphan = [i for i in write_only if "orphan" in (i["message"] or "")]
        assert len(orphan) == 1, f"expected one write_only for the codeInit-only var; got {write_only}"
        assert orphan[0]["item_id"] == "codeInit", (
            f"codeInit-only hygiene owner must be the 'codeInit' label, not {orphan[0]['item_id']!r}"
        )


@pytest.mark.integration
class TestPublishGate:
    """evaluate_publish_gate_content — the soundness gate every publish door runs.

    The gate blocks on error-severity issues only (warnings pass), and fails
    CLOSED on anything that prevents analysis (YAML/schema failure, a non-string
    argument) — a structurally broken work-in-progress questionnaire is saveable
    but never publishable.

    It takes CONTENT, never a path: QML is canonical in the document store, and
    a merge candidate is synthesised in memory and never belongs on disk.
    """

    # Documents below use the full QML DOCUMENT shape (qmlVersion + nested
    # questionnaire.blocks[].items[]) — the gate runs the real QMLLoader,
    # unlike the flattened dicts the other classes feed ValidationProcessor
    # directly.
    _CLEAN_DOC: dict[str, Any] = {
        "qmlVersion": "2.0",
        "questionnaire": {
            "title": "publish gate clean",
            "blocks": [
                {
                    "id": "b",
                    "kind": "Group",
                    "title": "B",
                    "items": [
                        {
                            "id": "q_age",
                            "kind": "Question",
                            "title": "Age",
                            "input": {"control": "Editbox", "min": 18, "max": 99},
                        }
                    ],
                }
            ],
        },
    }

    @staticmethod
    def _qml(doc: dict[str, Any]) -> str:
        return yaml.safe_dump(doc)

    def test_clean_content_passes(self):
        from askalot_qml.core import evaluate_publish_gate_content

        result = evaluate_publish_gate_content(self._qml(self._CLEAN_DOC))
        assert result.ok, f"clean QML must pass the gate; issues: {result.issues}"
        assert result.errors == []

    def test_fails_closed_on_broken_yaml(self):
        from askalot_qml.core import evaluate_publish_gate_content

        result = evaluate_publish_gate_content("questionnaire: [unterminated")

        assert result.ok is False
        assert any(i["type"] == "load_error" for i in result.issues)
        # No artifacts were produced — a null report is the "not assessed"
        # signal publish doors persist (R7).
        assert result.quality_report is None

    def test_refuses_a_non_string_instead_of_reading_it(self):
        """A stream-like non-string must be refused, never handed to PyYAML.

        PyYAML duck-types any object exposing ``read`` as a stream and calls it
        until it returns empty. An object that answers every attribute never
        does, so the reader grows its buffer without bound and the process dies
        of memory exhaustion rather than raising — an OOM kill, not a refusal.
        """
        from unittest.mock import MagicMock

        from askalot_qml.core import evaluate_publish_gate_content

        result = evaluate_publish_gate_content(MagicMock(), source_label="probe")

        assert result.ok is False
        assert any(i["type"] == "load_error" for i in result.issues)
        assert result.quality_report is None

    def test_phantom_name_blocks(self):
        from askalot_qml.core import evaluate_publish_gate_content

        doc = copy.deepcopy(self._CLEAN_DOC)
        doc["questionnaire"]["blocks"][0]["items"][0]["precondition"] = [
            {"predicate": "phantom_flag == 1"}
        ]
        result = evaluate_publish_gate_content(self._qml(doc))
        assert not result.ok
        assert any(i["type"] == "undefined_name" for i in result.errors), result.errors

    def test_warnings_only_passes(self):
        from askalot_qml.core import evaluate_publish_gate_content

        # write-only variable -> hygiene warning, must NOT block publication
        doc = {
            "qmlVersion": "2.0",
            "questionnaire": {
                "title": "publish gate warn-only",
                "codeInit": "unused_counter = 0",
                "blocks": [
                    {
                        "id": "b",
                        "kind": "Group",
                        "title": "B",
                        "items": [
                            {
                                "id": "q_a",
                                "kind": "Question",
                                "title": "A",
                                "input": {"control": "Editbox", "min": 0, "max": 10},
                                "codeBlock": "unused_counter = 1",
                            }
                        ],
                    }
                ],
            },
        }
        result = evaluate_publish_gate_content(self._qml(doc))
        assert result.ok, f"warning-only findings must pass the gate; got {result.errors}"
        assert any(i["severity"] == "warning" for i in result.issues)

    def test_clean_content_carries_quality_report(self):
        # The gate computes the advisory D2-D8 scorecard from the same
        # ValidationProcessor artifacts, so sound content carries a report.
        from askalot_qml.core import evaluate_publish_gate_content

        result = evaluate_publish_gate_content(self._qml(self._CLEAN_DOC))
        assert result.ok
        assert isinstance(result.quality_report, dict)
        assert "dimensions" in result.quality_report

    def test_error_severity_content_still_carries_quality_report(self):
        # Content that loads and analyzes but has an error-severity issue is
        # unsound (ok=False) yet still analyzable — the scorecard is
        # soundness-independent, so the report is present (R7 distinction).
        from askalot_qml.core import evaluate_publish_gate_content

        doc = copy.deepcopy(self._CLEAN_DOC)
        doc["questionnaire"]["blocks"][0]["items"][0]["precondition"] = [
            {"predicate": "phantom_flag == 1"}
        ]
        result = evaluate_publish_gate_content(self._qml(doc))
        assert not result.ok
        assert isinstance(result.quality_report, dict)
        assert "dimensions" in result.quality_report

    def test_unparseable_yaml_fails_closed(self):
        from askalot_qml.core import evaluate_publish_gate_content

        result = evaluate_publish_gate_content("title: [unclosed\nitems: - half a sketch:\n")
        assert not result.ok
        assert result.errors[0]["type"] == "load_error"
        assert result.quality_report is None

    def test_schema_invalid_fails_closed(self):
        from askalot_qml.core import evaluate_publish_gate_content

        # parses as YAML but violates the QML JSON schema (blocks not a list)
        doc = {"qmlVersion": "2.0", "questionnaire": {"title": "bad", "blocks": {"not": "a list"}}}
        result = evaluate_publish_gate_content(self._qml(doc))
        assert not result.ok
        assert result.errors[0]["type"] == "load_error"


@pytest.mark.integration
class TestValidationHierarchy:
    """#164: Levels 2–4 of the validation hierarchy reach the issue channel.

    Before #164 only Level 1 (per-item classification) reached ``to_issues``, so
    a questionnaire that traps every respondent (globally UNSAT) or has a
    dependency cycle passed the publish gate. Level 4 accumulated dead code is
    O(items²) solver work, gated behind ``deep`` so the interactive validate loop
    stays fast; the publish gate opts in.
    """

    def test_globally_unsat_questionnaire_is_error(self):
        """thesis_conflicting_postconditions.qml has no valid completion (F is
        UNSAT) → a ``global_unsat`` error even though no single item is
        INFEASIBLE."""
        issues = _processor("thesis_conflicting_postconditions.qml").to_issues()
        gu = [i for i in issues if i["type"] == "global_unsat"]
        assert len(gu) == 1, f"expected one global_unsat error, got {gu}"
        assert gu[0]["severity"] == "error"
        assert gu[0]["item_id"] is None
        assert set(gu[0].keys()) == {"item_id", "severity", "type", "message", "suggestion"}

    def test_dependency_cycle_is_error_naming_the_loop_closed_once(self):
        """Two items whose codeBlocks/preconditions read each other's produced
        variable form a cycle → a ``dependency_cycle`` error naming the loop,
        its path closed once (``a → b → a``, #1979)."""
        state = QMLState(
            {
                "title": "cycle",
                "codeInit": "pa = 0\npb = 0",
                "blocks": [{"id": "b", "kind": "Group", "title": "B"}],
                "items": [
                    {
                        "id": "q_a",
                        "blockId": "b",
                        "kind": "Question",
                        "title": "A",
                        "input": {"control": "Editbox", "min": 0, "max": 10},
                        "precondition": [{"predicate": "pb == 1"}],
                        "codeBlock": "pa = 1",
                    },
                    {
                        "id": "q_b",
                        "blockId": "b",
                        "kind": "Question",
                        "title": "B",
                        "input": {"control": "Editbox", "min": 0, "max": 10},
                        "precondition": [{"predicate": "pa == 1"}],
                        "codeBlock": "pb = 1",
                    },
                ],
            }
        )
        cycle = [i for i in ValidationProcessor(state).to_issues() if i["type"] == "dependency_cycle"]
        assert cycle, "expected a dependency_cycle error"
        for issue in cycle:
            assert issue["severity"] == "error"
            assert "q_a" in issue["message"] and "q_b" in issue["message"]
        # The stored cycle is already closed (#1979): the message path names the
        # first item twice, at its start and its end, never three times.
        for issue in cycle:
            first = issue["item_id"]
            other = "q_b" if first == "q_a" else "q_a"
            assert f"({first} → {other} → {first}):" in issue["message"], issue["message"]

    def test_accumulated_dead_code_is_deep_only(self):
        """thesis_dead_code_simple.qml has a CONDITIONAL-but-accumulated-dead item.
        The default (fast) path omits the O(items²) Level 4 pass; ``deep=True``
        surfaces it as an ``accumulated_dead_code`` warning."""
        default_types = {i["type"] for i in _processor("thesis_dead_code_simple.qml").to_issues()}
        assert "accumulated_dead_code" not in default_types

        deep = [
            i
            for i in _processor("thesis_dead_code_simple.qml").to_issues(deep=True)
            if i["type"] == "accumulated_dead_code"
        ]
        assert deep, "deep validation must surface accumulated dead code"
        for issue in deep:
            assert issue["severity"] == "warning"
            assert set(issue.keys()) == {"item_id", "severity", "type", "message", "suggestion"}


@pytest.mark.integration
class TestFrozenVariableLint:
    """#169: a frozen variable read by a gate surfaces as a ``frozen_variable``
    error naming the root cause — symmetrically in both polarities.

    A frozen variable (initialized in codeInit, never reassigned by any
    codeBlock) is a compile-time constant, so every gate on it is statically
    decided. The always-false polarity ALSO yields downstream ``unreachable_item``
    errors; the always-true polarity produced ZERO diagnostics before #169.
    """

    def _frozen_state(self, init: str, predicate: str) -> QMLState:
        return QMLState(
            {
                "title": "frozen",
                "codeInit": init,
                "blocks": [{"id": "b", "kind": "Group", "title": "B"}],
                "items": [
                    {
                        "id": "q_gate",
                        "blockId": "b",
                        "kind": "Question",
                        "title": "gated on a frozen constant",
                        "input": {"control": "Editbox", "min": 0, "max": 10},
                        "precondition": [{"predicate": predicate}],
                    }
                ],
            }
        )

    def test_always_false_frozen_gate_names_root_cause(self):
        """`has_partner = 0` frozen, gate `has_partner == 1` → the item is
        unreachable AND a frozen_variable error names the root cause and the
        affected gate."""
        issues = ValidationProcessor(self._frozen_state("has_partner = 0", "has_partner == 1")).to_issues()
        frozen = [i for i in issues if i["type"] == "frozen_variable"]
        assert len(frozen) == 1, f"expected one frozen_variable error, got {frozen}"
        assert frozen[0]["severity"] == "error"
        assert "has_partner" in frozen[0]["message"]
        assert "q_gate" in frozen[0]["message"]
        # The downstream symptom stays visible (grouped, not replaced).
        assert any(i["type"] == "unreachable_item" and i["item_id"] == "q_gate" for i in issues)

    def test_always_true_frozen_gate_is_caught(self):
        """`has_kids = 0` frozen, gate `has_kids == 0` classifies ALWAYS (no
        unreachable_item) — before #169 this produced zero diagnostics; now the
        frozen_variable error catches the silently-dead gate."""
        issues = ValidationProcessor(self._frozen_state("has_kids = 0", "has_kids == 0")).to_issues()
        frozen = [i for i in issues if i["type"] == "frozen_variable"]
        assert len(frozen) == 1, f"expected one frozen_variable error, got {frozen}"
        assert frozen[0]["severity"] == "error"
        assert "has_kids" in frozen[0]["message"]

    def test_suggestion_names_external_flag(self):
        """QML External Inputs U8 / R5: the frozen_variable suggestion points
        authors at the sanctioned `external: true` resolution (not the
        `ADMIN:`-preamble workaround it named before)."""
        issues = ValidationProcessor(self._frozen_state("has_kids = 0", "has_kids == 0")).to_issues()
        frozen = [i for i in issues if i["type"] == "frozen_variable"]
        assert len(frozen) == 1
        suggestion = frozen[0]["suggestion"]
        assert "external: true" in suggestion
        # The retired ADMIN-preamble phrasing must be gone from this suggestion.
        assert "admin/preamble" not in suggestion

    def test_produced_variable_is_not_frozen(self):
        """A variable reassigned by a codeBlock is produced, not frozen — its gate
        stays conditional and yields no frozen_variable error."""
        state = QMLState(
            {
                "title": "produced",
                "codeInit": "flag = 0",
                "blocks": [{"id": "b", "kind": "Group", "title": "B"}],
                "items": [
                    {
                        "id": "q_src",
                        "blockId": "b",
                        "kind": "Question",
                        "title": "produces flag",
                        "input": {"control": "Radio", "labels": {1: "Yes", 2: "No"}},
                        "codeBlock": "flag = q_src.outcome",
                    },
                    {
                        "id": "q_gate",
                        "blockId": "b",
                        "kind": "Question",
                        "title": "gated on the produced flag",
                        "input": {"control": "Editbox", "min": 0, "max": 10},
                        "precondition": [{"predicate": "flag == 1"}],
                    },
                ],
            }
        )
        assert [i for i in ValidationProcessor(state).to_issues() if i["type"] == "frozen_variable"] == []


@pytest.mark.integration
class TestWriteOnlyMultiSite:
    """#167: a write-only variable's finding enumerates EVERY writer site.

    The finding used to name only the first assigning item, so a fixer removed
    one dead write and left the rest.
    """

    def test_write_only_lists_all_writer_sites(self):
        """`path` written by two codeBlocks and never read → one write_only
        warning whose message names both writer items."""
        state = QMLState(
            {
                "title": "multi-site-writeonly",
                "blocks": [{"id": "b", "kind": "Group", "title": "B"}],
                "items": [
                    {
                        "id": "q_p1",
                        "blockId": "b",
                        "kind": "Question",
                        "title": "writer one",
                        "input": {"control": "Radio", "labels": {1: "Yes", 2: "No"}},
                        "codeBlock": "path = 1",
                    },
                    {
                        "id": "q_p2",
                        "blockId": "b",
                        "kind": "Question",
                        "title": "writer two",
                        "input": {"control": "Radio", "labels": {1: "Yes", 2: "No"}},
                        "codeBlock": "path = 2",
                    },
                ],
            }
        )
        write_only = [
            i for i in ValidationProcessor(state).to_issues() if i["type"] == "write_only_variable"
        ]
        assert len(write_only) == 1, f"expected one write_only warning, got {write_only}"
        msg = write_only[0]["message"]
        assert "q_p1" in msg and "q_p2" in msg, f"message must list both writer sites: {msg}"


@pytest.mark.integration
class TestDuplicateInputBoundDedup:
    """#167: one duplicate_input_bound warning per ITEM, and no overlapping
    tautological_postcondition for the same authoring defect."""

    def test_two_bound_restatements_yield_one_warning_no_tautological(self):
        """An item that restates its min in one postcondition and its max in
        another (both redundant with the [0,100] Slider domain) is ONE defect:
        exactly one duplicate_input_bound warning and no tautological_postcondition
        (the more specific finding wins)."""
        state = QMLState(
            {
                "title": "dup-bound",
                "blocks": [{"id": "b", "kind": "Group", "title": "B"}],
                "items": [
                    {
                        "id": "q_pct",
                        "blockId": "b",
                        "kind": "Question",
                        "title": "pct",
                        "input": {"control": "Slider", "min": 0, "max": 100},
                        "postcondition": [
                            {"predicate": "q_pct.outcome >= 0"},
                            {"predicate": "q_pct.outcome <= 100"},
                        ],
                    }
                ],
            }
        )
        issues = ValidationProcessor(state).to_issues()
        dup = [i for i in issues if i["type"] == "duplicate_input_bound"]
        taut = [i for i in issues if i["type"] == "tautological_postcondition"]
        assert len(dup) == 1, f"expected one duplicate_input_bound, got {dup}"
        assert taut == [], f"tautological must be suppressed when duplicate_input_bound fires: {taut}"


@pytest.mark.integration
class TestSkippedConditionLint:
    """#165: a pre/postcondition the static translator cannot lower to Z3 is
    surfaced as a ``skipped_condition`` WARNING instead of being silently dropped.

    The gap was RECORDED in ``coverage_gaps`` but no ``to_issues`` branch surfaced
    it, so the author saw a clean file while the item's classification fell back to
    a trivial default and only the runtime enforced the rule. The canonical
    trigger is a call the lowering does not know (``min``). A QuestionGroup read
    the model does not hold (#184) names the group and the forms that are proven.
    """

    def _state(self, gate: dict[str, Any]) -> QMLState:
        return QMLState(
            {
                "title": "skipped-condition",
                "blocks": [{"id": "b", "kind": "Group", "title": "B"}],
                "items": [
                    {
                        "id": "qg_conditions",
                        "blockId": "b",
                        "kind": "QuestionGroup",
                        "title": "conds",
                        "questions": ["Asthma", "Diabetes", "Arthritis"],
                        "input": {"control": "Radio", "labels": {1: "Yes", 2: "No"}},
                    },
                    {
                        "id": "q_followup",
                        "blockId": "b",
                        "kind": "Question",
                        "title": "followup",
                        "input": {"control": "Radio", "labels": {1: "Yes", 2: "No"}},
                        **gate,
                    },
                ],
            }
        )

    def test_unlowerable_precondition_surfaces_warning(self):
        """A precondition ``min(...) == 1`` → one skipped_condition warning
        naming the item and the unsupported node, never an error (runtime still
        enforces it)."""
        state = self._state({"precondition": [{"predicate": "min(qg_conditions.outcome[0], 2) == 1"}]})
        issues = ValidationProcessor(state).to_issues()
        skipped = [i for i in issues if i["type"] == "skipped_condition"]
        assert len(skipped) == 1, f"expected one skipped_condition warning, got {issues}"
        issue = skipped[0]
        assert issue["severity"] == "warning"
        assert issue["item_id"] == "q_followup"
        assert "precondition" in issue["message"]
        assert "Call" in issue["message"]
        assert set(issue.keys()) == {"item_id", "severity", "type", "message", "suggestion"}
        assert [i for i in issues if i["severity"] == "error"] == []

    def test_a_division_z3_reads_differently_says_how_to_rewrite_it(self):
        """#1767: ``//`` by a negative divisor floors differently in Z3, so it
        is not lowered; the warning names the operator and suggests
        multiplying out instead."""
        state = self._state({"precondition": [{"predicate": "qg_conditions.outcome[0] // -2 >= 1"}]})
        (issue,) = [
            i for i in ValidationProcessor(state).to_issues() if i["type"] == "skipped_condition"
        ]
        assert "FloorDiv" in issue["message"]
        assert "multiply out" in issue["suggestion"]

    def test_lowerable_condition_yields_no_skipped_warning(self):
        """A fully-supported precondition (one QuestionGroup answer, #184) is
        lowered, so no skipped_condition warning is produced."""
        state = self._state({"precondition": [{"predicate": "qg_conditions.outcome[0] == 1"}]})
        skipped = [
            i for i in ValidationProcessor(state).to_issues() if i["type"] == "skipped_condition"
        ]
        assert skipped == []

    def test_a_whole_group_read_names_the_group_and_the_proven_form(self):
        """#184: ``qg.outcome == 1`` compares a list with a number; it carries
        no Subscript or Call, yet it is reported, naming the group."""
        state = self._state({"precondition": [{"predicate": "qg_conditions.outcome == 1"}]})
        (issue,) = [
            i for i in ValidationProcessor(state).to_issues() if i["type"] == "skipped_condition"
        ]
        assert "QuestionGroup 'qg_conditions'" in issue["message"]
        assert "qg.outcome[i]" in issue["suggestion"]


@pytest.mark.integration
class TestUndefinedNameSuggestionOrder:
    """#167: the undefined_name fallback suggestion leads with the endorsed fix,
    not the frozen-variable / pass-through anti-patterns the other lints ban."""

    def test_fallback_suggestion_leads_with_outcome_reference(self):
        """A phantom with no matching `q_<name>` item takes the fallback branch;
        the suggestion must recommend referencing an existing outcome / adding an
        admin question BEFORE creating a codeInit or codeBlock variable."""
        state = QMLState(
            {
                "title": "undef-fallback",
                "blocks": [{"id": "b", "kind": "Group", "title": "B"}],
                "items": [
                    {
                        "id": "q_x",
                        "blockId": "b",
                        "kind": "Question",
                        "title": "gated on an external flag",
                        "input": {"control": "Editbox", "min": 0, "max": 10},
                        "precondition": [{"predicate": "external_flag == 1"}],
                    }
                ],
            }
        )
        undefined = [i for i in ValidationProcessor(state).to_issues() if i["type"] == "undefined_name"]
        assert len(undefined) == 1
        suggestion = undefined[0]["suggestion"]
        # The endorsed options come first; the codeInit/codeBlock variable option
        # is last (it was the misleading lead-in before #167).
        outcome_pos = suggestion.find("outcome directly")
        admin_pos = suggestion.find("admin/preamble question")
        variable_pos = suggestion.find("introduce a variable")
        assert 0 <= outcome_pos < variable_pos, suggestion
        assert 0 <= admin_pos < variable_pos, suggestion


@pytest.mark.integration
class TestMergeGate:
    """merge_qml / evaluate_merge_gate — the publish gate applied to merge results.

    A canonical merge is machine-synthesised content no human ever reviewed, so
    R16/KTD3 puts the Z3 gate in front of it: a textually clean merge that
    breaks the logic graph is downgraded to a conflict and never promoted. The
    asymmetry is deliberate — a user-authored fast-forward is content the user
    just wrote and looked at, so it skips the gate.
    """

    # A three-block corpus whose edit regions sit far enough apart that a diff3
    # edit in each is genuinely disjoint. Written as literal YAML (not a dumped
    # dict) because the merge under test is line-oriented.
    BASE_QML = """qmlVersion: "2.0"
questionnaire:
  title: merge gate corpus
  blocks:
    - id: b_demo
      kind: Group
      title: Demographics
      items:
        - id: q_age
          kind: Question
          title: Age
          input:
            control: Editbox
            min: 18
            max: 99
        - id: q_region
          kind: Question
          title: Region
          input:
            control: Radio
            labels:
              1: North
              2: South
        - id: q_income
          kind: Question
          title: Monthly income
          input:
            control: Editbox
            min: 0
            max: 1000
"""

    @staticmethod
    def _edit(text: str, old: str, new: str) -> str:
        assert text.count(old) == 1, f"fixture drift: {old!r} is not unique"
        return text.replace(old, new)

    # Head adds a gate on q_income that references q_region.
    _INCOME_GATE = """            max: 1000
          precondition:
            - predicate: "q_region.outcome == 1"
"""

    def test_clean_merge_that_breaks_the_skip_graph_is_a_conflict(self):
        """Covers AE3 — Z3 failure downgrades a textually clean merge."""
        from askalot_common.documents.merge import MergeStatus
        from askalot_qml.core import merge_qml

        # Head gates q_income on q_region (valid on its own).
        head = self._edit(self.BASE_QML, "            max: 1000\n", self._INCOME_GATE)
        # Workspace renames q_region in a disjoint region (valid on its own).
        workspace = self._edit(self.BASE_QML, "        - id: q_region\n", "        - id: q_area\n")

        result = merge_qml(base=self.BASE_QML, head=head, workspace=workspace)

        assert result.merge.status is MergeStatus.CONFLICT
        assert result.promotable is False
        # The collision is semantic, not textual — no markers were produced.
        assert result.merge.conflict_count == 0
        assert result.verdict is not None and result.verdict.ok is False
        assert any(i["type"] == "undefined_name" for i in result.verdict.issues), result.verdict.issues
        assert result.reason and "q_region" in result.reason

    def test_clean_valid_merge_is_promotable_and_stamps_validation(self):
        from askalot_common.documents.merge import MergeStatus
        from askalot_qml.core import merge_qml

        head = self._edit(self.BASE_QML, "            max: 1000\n", self._INCOME_GATE)
        workspace = self._edit(self.BASE_QML, "            max: 99\n", "            max: 120\n")

        result = merge_qml(base=self.BASE_QML, head=head, workspace=workspace)

        assert result.merge.status is MergeStatus.CLEAN, result.merge.content
        assert result.promotable is True
        # Both sides' edits survive into the promotable content.
        assert "max: 120" in result.merge.content
        assert "q_region.outcome == 1" in result.merge.content
        assert result.verdict is not None and result.verdict.ok is True
        assert result.verdict.validation["ok"] is True
        assert result.verdict.validation["checked_at"]
        assert result.verdict.validation["source"] == "merge_gate"

    def test_textual_conflict_never_reaches_the_gate(self):
        from askalot_common.documents.merge import MergeStatus
        from askalot_qml.core import merge_qml

        head = self._edit(self.BASE_QML, "            max: 99\n", "            max: 120\n")
        workspace = self._edit(self.BASE_QML, "            max: 99\n", "            max: 65\n")

        result = merge_qml(base=self.BASE_QML, head=head, workspace=workspace)

        assert result.merge.status is MergeStatus.CONFLICT
        assert result.merge.conflict_count == 1
        assert "<<<<<<<" in result.merge.content
        # Marker-annotated text is not valid QML; running Z3 on it would only
        # produce a misleading second diagnosis.
        assert result.verdict is None

    def test_fast_forward_skips_the_gate(self):
        """R16 asymmetry — a user-authored fast-forward is not machine-synthesised."""
        from askalot_common.documents.merge import MergeStatus
        from askalot_qml.core import evaluate_merge_gate, merge_qml

        workspace = self._edit(
            self.BASE_QML,
            "            max: 1000\n",
            '            max: 1000\n          precondition:\n            - predicate: "phantom_flag == 1"\n',
        )
        # The skip is only meaningful if this content would actually be refused.
        assert evaluate_merge_gate(workspace).ok is False

        result = merge_qml(base=self.BASE_QML, head=self.BASE_QML, workspace=workspace)

        assert result.merge.status is MergeStatus.CLEAN
        assert result.merge.fast_forward is True
        assert result.promotable is True
        assert result.verdict is None

    def test_no_op_skips_the_gate(self):
        from askalot_qml.core import merge_qml

        head = self._edit(self.BASE_QML, "            max: 99\n", "            max: 120\n")

        result = merge_qml(base=self.BASE_QML, head=head, workspace=head)

        assert result.merge.no_op is True
        assert result.promotable is True
        assert result.verdict is None

    def test_the_judging_merge_attaches_a_passing_verdict_to_a_sound_merge(self):
        from askalot_common.documents.merge import MergeStatus
        from askalot_qml.core import merge_qml_judged

        head = self._edit(self.BASE_QML, "            max: 1000\n", self._INCOME_GATE)
        workspace = self._edit(self.BASE_QML, "            max: 99\n", "            max: 120\n")

        result = merge_qml_judged(base=self.BASE_QML, head=head, workspace=workspace)

        assert result.merge.status is MergeStatus.CLEAN, result.merge.content
        assert "max: 120" in result.merge.content
        assert "q_region.outcome == 1" in result.merge.content
        assert result.verdict is not None and result.verdict.ok is True
        assert result.verdict.validation["ok"] is True
        assert result.verdict.validation["source"] == "merge_gate"
        assert result.verdict.quality_report is not None
        assert result.reason is None

    def test_the_judging_merge_keeps_an_unsound_merge_clean(self):
        """The verdict says the merge is unsound; the merge is not downgraded."""
        from askalot_common.documents.merge import MergeStatus
        from askalot_qml.core import merge_qml_judged

        head = self._edit(self.BASE_QML, "            max: 1000\n", self._INCOME_GATE)
        workspace = self._edit(self.BASE_QML, "        - id: q_region\n", "        - id: q_area\n")

        result = merge_qml_judged(base=self.BASE_QML, head=head, workspace=workspace)

        assert result.merge.status is MergeStatus.CLEAN
        assert result.promotable is True
        assert "- id: q_area" in result.merge.content
        assert "q_region.outcome == 1" in result.merge.content
        assert result.verdict is not None and result.verdict.ok is False
        assert result.verdict.validation["ok"] is False
        assert any(i["type"] == "undefined_name" for i in result.verdict.issues)
        assert result.reason is None

    def test_the_judging_merge_never_judges_marker_text(self):
        from askalot_common.documents.merge import MergeStatus
        from askalot_qml.core import merge_qml_judged

        head = self._edit(self.BASE_QML, "            max: 99\n", "            max: 120\n")
        workspace = self._edit(self.BASE_QML, "            max: 99\n", "            max: 65\n")

        result = merge_qml_judged(base=self.BASE_QML, head=head, workspace=workspace)

        assert result.merge.status is MergeStatus.CONFLICT
        assert result.merge.conflict_count == 1
        assert result.verdict is None
        assert result.reason is None

    def test_the_judging_merge_judges_neither_a_fast_forward_nor_a_no_op(self):
        from askalot_qml.core import merge_qml_judged

        edited = self._edit(self.BASE_QML, "            max: 99\n", "            max: 120\n")

        fast_forward = merge_qml_judged(base=self.BASE_QML, head=self.BASE_QML, workspace=edited)
        no_op = merge_qml_judged(base=self.BASE_QML, head=edited, workspace=edited)

        assert fast_forward.merge.fast_forward is True and fast_forward.verdict is None
        assert no_op.merge.no_op is True and no_op.verdict is None

    def test_gate_fails_closed_on_unloadable_candidate(self):
        """A candidate that cannot be validated is never reported as promotable."""
        from askalot_qml.core import evaluate_merge_gate

        verdict = evaluate_merge_gate("questionnaire: [unterminated\n")

        assert verdict.ok is False
        assert any(i["type"] == "load_error" for i in verdict.issues), verdict.issues
        assert verdict.validation["ok"] is False
        assert verdict.quality_report is None

    def test_gate_passes_warning_only_candidate(self):
        """Warnings are surfaced, not blocking — same severity policy as publish."""
        from askalot_qml.core import evaluate_merge_gate

        candidate = self._edit(
            self.BASE_QML,
            "  title: merge gate corpus\n",
            "  title: merge gate corpus\n  codeInit: |\n    unused_counter = 0\n",
        )
        candidate = self._edit(
            candidate,
            "            max: 1000\n",
            "            max: 1000\n          codeBlock: |\n            unused_counter = 1\n",
        )

        verdict = evaluate_merge_gate(candidate)

        assert verdict.ok is True, verdict.issues
        assert any(i["severity"] == "warning" for i in verdict.issues)
        assert verdict.validation["ok"] is True


@pytest.mark.integration
class TestSaveLadderWithTheGatedMerge:
    """What a save ends as when the ladder's merge function is ``merge_qml``.

    The ladder lives in a module that cannot import this one, so its own tests
    give it a stub with a gated merge's shape. These run it with the real gate
    over the shared document-store fake, which is the pairing a caller that
    must not store an unsound merge uses.
    """

    DOCUMENT_ID = "dddddddd-4444-4444-8444-dddddddddddd"

    @pytest.fixture
    def store(self):
        from askalot_common.repository.document_store_fake import BASE_QML, FakeDocumentStore

        store = FakeDocumentStore()
        store.seed_document(
            document_id=self.DOCUMENT_ID, kind="qml", mutability="user_editable", content=BASE_QML
        )
        return store

    def _base_id(self, store) -> str:
        return store.versions_of(self.DOCUMENT_ID)[0].id

    def _move_head(self, store, content: str) -> str:
        """Another author's version lands on the head."""
        from askalot_common.repository.document_store_fake import OTHER_USER_ID

        return store._insert(
            self.DOCUMENT_ID,
            content,
            author_type="user",
            origin="workspace_sync",
            author_user_id=OTHER_USER_ID,
        )

    def _save(self, store, content: str, base_version_id: str, merge=None):
        from askalot_common.documents.save import save_document_content
        from askalot_common.repository.document_store_fake import PROJECT_ID, USER_ID
        from askalot_qml.core.merge_gate import merge_qml

        return save_document_content(
            store,
            document_id=self.DOCUMENT_ID,
            content=content,
            base_version_id=base_version_id,
            author_type="user",
            author_user_id=USER_ID,
            fast_forward_origin="workspace_sync",
            merged_origin="merge",
            merge=merge or merge_qml,
            authorized_project_id=PROJECT_ID,
        )

    def test_disjoint_edits_land_merged_with_the_gates_verdict(self, store):
        from askalot_common.documents.save import Landed
        from askalot_common.repository.document_store_fake import HEAD_EDIT, WORKSPACE_EDIT

        base_id = self._base_id(store)
        self._move_head(store, HEAD_EDIT)

        outcome = self._save(store, WORKSPACE_EDIT, base_id)

        head = store.get_document_content(self.DOCUMENT_ID)
        assert isinstance(outcome, Landed)
        assert "How old are you?" in head.content
        assert "Thanks for your time." in head.content
        assert head.origin == "merge"
        assert head.validation["ok"] is True
        assert head.validation["source"] == "merge_gate"
        assert (outcome.version_id, outcome.version_number) == (head.id, 3)
        assert outcome.origin == "merge"
        assert outcome.validation == head.validation
        assert outcome.quality_report is not None
        assert outcome.created is True
        assert outcome.merged is True
        assert outcome.content_changed is True
        assert outcome.content == head.content

    def test_the_same_region_is_an_overlap_and_writes_nothing(self, store):
        from askalot_common.documents.save import Overlap
        from askalot_common.repository.document_store_fake import (
            HEAD_SAME_LINE,
            WORKSPACE_SAME_LINE,
        )

        base_id = self._base_id(store)
        moved_id = self._move_head(store, HEAD_SAME_LINE)

        outcome = self._save(store, WORKSPACE_SAME_LINE, base_id)

        assert isinstance(outcome, Overlap)
        assert len(store.versions_of(self.DOCUMENT_ID)) == 2
        assert (outcome.head_version_id, outcome.head_version_number) == (moved_id, 2)
        assert outcome.head_content == HEAD_SAME_LINE
        assert "<<<<<<<" in outcome.marker_text
        assert "Please state your age." in outcome.marker_text
        assert "How old are you (in years)?" in outcome.marker_text
        assert outcome.conflict_count == 1

    def test_an_unsound_merge_is_refused_and_writes_nothing(self, store):
        from askalot_common.documents.save import LogicRefused
        from askalot_common.repository.document_store_fake import HEAD_EDIT, WORKSPACE_UNSOUND

        base_id = self._base_id(store)
        moved_id = self._move_head(store, HEAD_EDIT)

        outcome = self._save(store, WORKSPACE_UNSOUND, base_id)

        assert isinstance(outcome, LogicRefused)
        assert len(store.versions_of(self.DOCUMENT_ID)) == 2
        assert (outcome.head_version_id, outcome.head_version_number) == (moved_id, 2)
        assert outcome.head_content == HEAD_EDIT
        assert "q_region.outcome == 1" in outcome.candidate
        assert "Thanks for your time." in outcome.candidate
        assert "<<<<<<<" not in outcome.candidate
        assert "failed logic validation" in outcome.reason

    def test_an_unsound_merge_lands_with_its_failing_verdict_under_the_judging_merge(self, store):
        """A caller whose save must never block on validation passes the judging
        merge: the same unsound merge is stored, and the version says so."""
        from askalot_common.documents.save import Landed
        from askalot_common.repository.document_store_fake import HEAD_EDIT, WORKSPACE_UNSOUND
        from askalot_qml.core.merge_gate import merge_qml_judged

        base_id = self._base_id(store)
        self._move_head(store, HEAD_EDIT)

        outcome = self._save(store, WORKSPACE_UNSOUND, base_id, merge=merge_qml_judged)

        head = store.get_document_content(self.DOCUMENT_ID)
        assert isinstance(outcome, Landed)
        assert outcome.created is True and outcome.merged is True
        assert len(store.versions_of(self.DOCUMENT_ID)) == 3
        assert "q_region.outcome == 1" in head.content
        assert "Thanks for your time." in head.content
        assert head.validation["ok"] is False
        assert head.validation["source"] == "merge_gate"
        assert outcome.validation == head.validation


@pytest.mark.integration
class TestUnsafeCodeLint:
    """Code the sandbox will refuse is refused at validation time (#729).

    ``PythonRunner.validate_code`` / ``validate_expr`` were reachable only from
    ``run_code`` / ``eval_expr``, so nothing static ever asked whether a body was
    admissible. A ``codeBlock`` containing ``import os`` passed validation,
    passed the publish gate, and was fielded — and then every respondent
    reaching that item tripped the same refusal, the block was skipped whole,
    and any item gated on a variable it should have assigned took the wrong
    branch with nothing said.
    """

    def _unsafe(self, filename: str) -> list[dict[str, Any]]:
        return [i for i in _processor(filename).to_issues() if i["type"] == "unsafe_code"]

    def test_a_forbidden_import_is_an_error_before_fielding(self):
        findings = self._unsafe("defect_unsupported_python.qml")
        assert len(findings) == 1, findings
        finding = findings[0]
        assert finding["severity"] == "error"
        assert finding["item_id"] == "q_age"
        # The runner's own words, not a paraphrase: the static path and the
        # runtime path must not have two vocabularies for one refusal.
        assert "Disallowed node type: Import" in finding["message"]

    def test_the_finding_carries_the_contract_keys(self):
        finding = self._unsafe("defect_unsupported_python.qml")[0]
        assert set(finding) == {"item_id", "severity", "type", "message", "suggestion"}
        assert finding["suggestion"]

    def test_a_clean_questionnaire_yields_none(self):
        assert self._unsafe("basic.qml") == []
        assert self._unsafe("branching_flow.qml") == []

    def test_a_call_refusal_is_worded_without_accusing_the_author(self):
        """A typo and ``__import__`` produce the SAME runner string.

        ``_check_ast_safety``'s Call-to-Name branch asks only whether the name is
        in the safe set, so "Call to disallowed function: X" cannot distinguish a
        misspelling from an escape. Reporting it with the sandbox's security
        wording accuses an author who mistyped. The message must name what is
        true of both — the name is unavailable — and must not claim a refusal
        the runner did not actually characterise.
        """
        issues = _processor("malformed_precondition.qml").to_issues()
        unsafe = [
            i for i in issues if i["item_id"] == "q_malformed" and i["type"] == "unsafe_code"
        ]
        assert len(unsafe) == 1, unsafe
        message = unsafe[0]["message"]
        assert "undefined_function" in message
        assert "does not provide" in message
        # The security framing belongs to unambiguous refusals only.
        assert "will be refused by the execution sandbox" not in message

    def test_both_lints_report_a_typo_because_they_say_different_things(self):
        """No suppression: ``undefined_name`` and ``unsafe_code`` both fire.

        They are not duplicates. The name lint says a name does not resolve; this
        one says the UNIT WILL NOT RUN — the block is skipped for every
        respondent. An earlier revision dropped the second when the first covered
        the same owner, and that is what let an escape hide behind a typo
        (``test_an_escape_behind_a_typo_is_still_reported``).
        """
        issues = _processor("malformed_precondition.qml").to_issues()
        types = {i["type"] for i in issues if i["item_id"] == "q_malformed"}
        assert {"undefined_name", "unsafe_code"} <= types

    def test_an_escape_behind_a_typo_is_still_reported(self):
        """A real escape must not be swallowed by a call refusal in front of it.

        ``_check_ast_safety`` returns on its FIRST refusal, so a predicate
        reading ``math.__dict__ == 1 and undefined_fn(1)`` reports the CALL. The
        suppression this replaced dropped that finding because ``undefined_fn``
        carried an ``undefined_name`` on the same item — leaving the attribute
        escape behind it with no error at all, and the publish gate open.
        """
        raw = {
            "qmlVersion": "2.0",
            "questionnaire": {
                "title": "Escape behind a typo",
                "blocks": [
                    {
                        "id": "b1",
                        "kind": "Group",
                        "title": "B",
                        "items": [
                            {
                                "id": "q_gated",
                                "kind": "Question",
                                "title": "Gated?",
                                "precondition": [
                                    {"predicate": "math.__dict__ == 1 and undefined_fn(1)"}
                                ],
                                "input": {"control": "Editbox"},
                            }
                        ],
                    }
                ],
            },
        }
        state = QMLState(QMLLoader(schema_path=None).load_from_string(yaml.safe_dump(raw)))
        issues = ValidationProcessor(state).to_issues()
        unsafe = [i for i in issues if i["type"] == "unsafe_code" and i["item_id"] == "q_gated"]
        assert unsafe, "the unit is refused by the sandbox and must carry an error"
        assert unsafe[0]["severity"] == "error"

    def test_a_syntax_error_is_not_reported_as_a_sandbox_refusal(self):
        """``validate_expr`` refuses unparseable code as "Syntax error on line N".

        The sandbox never got as far as judging what the code DOES, so the
        security wording and "use only the modules the sandbox declares" send
        the author hunting for a permissions problem in code that does not
        parse. The consequence is the same (the unit is skipped), so it is still
        an error — but it must say what is actually wrong.
        """
        raw = {
            "qmlVersion": "2.0",
            "questionnaire": {
                "title": "Syntax",
                "blocks": [
                    {
                        "id": "b1",
                        "kind": "Group",
                        "title": "B",
                        "items": [
                            {
                                "id": "q_one",
                                "kind": "Question",
                                "title": "One?",
                                "input": {"control": "Editbox"},
                            },
                            {
                                "id": "q_two",
                                "kind": "Question",
                                "title": "Two?",
                                "precondition": [{"predicate": "q_one.outcome == "}],
                                "input": {"control": "Editbox"},
                            },
                        ],
                    }
                ],
            },
        }
        state = QMLState(QMLLoader(schema_path=None).load_from_string(yaml.safe_dump(raw)))
        unsafe = [
            i for i in ValidationProcessor(state).to_issues() if i["type"] == "unsafe_code"
        ]
        assert len(unsafe) == 1, unsafe
        finding = unsafe[0]
        assert "is not valid Python" in finding["message"]
        assert "will be refused by the execution sandbox" not in finding["message"]
        assert "modules and builtins the sandbox declares" not in finding["suggestion"]

    def test_a_fault_in_this_lint_does_not_discard_the_other_nineteen(self):
        """The degrade boundary every other lint in ``to_issues`` already has.

        ``to_issues`` is called by the validation endpoint, whose tail turns any
        exception into a 500. Unwrapped, one fault here would take the other
        lints' findings AND the endpoint down with it — so the failure mode is a
        blank Problems panel and a broken diagram, not a missing lint.
        """
        processor = _processor("defect_unsupported_python.qml")
        healthy = processor.to_issues()
        assert healthy, "fixture must produce findings for this test to mean anything"

        broken = _processor("defect_unsupported_python.qml")
        with patch.object(
            ValidationProcessor,
            "_sandbox_admissibility_issues",
            side_effect=RuntimeError("boom"),
        ):
            degraded = broken.to_issues()

        assert degraded, "a fault in one lint discarded every other lint's findings"
        assert not [i for i in degraded if i["type"] == "unsafe_code"]
        # Everything the other lints found is still reported.
        assert {i["type"] for i in degraded} == {i["type"] for i in healthy} - {"unsafe_code"}

    def test_a_roster_iterateOver_is_linted(self):
        """``iterateOver`` is author Python the same sandbox evaluates (#729).

        At fielding, ``flow_processor._prime_roster_pass`` catches the refusal,
        records it as ``informational`` and skips the WHOLE roster pass — so
        nothing error-severity ever reaches the publish gate. The block walk
        originally read only ``precondition``/``postcondition``, which left this
        third code unit on a Block completely unlinted.
        """
        raw = {
            "qmlVersion": "2.0",
            "questionnaire": {
                "title": "Roster",
                "blocks": [
                    {
                        "id": "roster_blk",
                        "kind": "Roster",
                        "title": "Roster",
                        "iterateOver": "3 if math.__dict__ else 1",
                        "items": [
                            {
                                "id": "q_name",
                                "kind": "Question",
                                "title": "Name?",
                                "input": {"control": "Editbox"},
                            }
                        ],
                    }
                ],
            },
        }
        state = QMLState(QMLLoader(schema_path=None).load_from_string(yaml.safe_dump(raw)))
        unsafe = [
            i for i in ValidationProcessor(state).to_issues() if i["type"] == "unsafe_code"
        ]
        assert len(unsafe) == 1, unsafe
        assert unsafe[0]["item_id"] == "roster_blk"
        assert unsafe[0]["severity"] == "error"
        assert "iterateOver" in unsafe[0]["message"]
        # An attribute refusal IS unambiguous, so it keeps the sandbox's words.
        assert "Access to disallowed attribute" in unsafe[0]["message"]

    def test_an_unsafe_codeInit_is_caught(self):
        """`codeInit` runs through the same sandbox and owns no item.

        It is walked by the lint and was covered by nothing: the fixture that
        exercises this lint carries its forbidden construct in an item's
        `codeBlock`, so a regression that dropped the codeInit branch would
        have left every test green.
        """
        raw = {
            "qmlVersion": "2.0",
            "questionnaire": {
                "title": "Unsafe codeInit",
                "codeInit": "import os\nbase = 1\n",
                "blocks": [
                    {
                        "id": "b1",
                        "kind": "Group",
                        "items": [
                            {
                                "id": "q_one",
                                "kind": "Question",
                                "title": "A question",
                                "input": {"control": "Radio", "labels": {1: "Yes", 2: "No"}},
                            }
                        ],
                    }
                ],
            },
        }
        loader = QMLLoader(schema_path=None)
        processor = ValidationProcessor(QMLState(loader.load_from_string(_dump_yaml(raw))))
        findings = [i for i in processor.to_issues() if i["type"] == "unsafe_code"]
        assert findings, "an unsafe codeInit must be refused before fielding"
        # The owner is not an item, and that is within the contract: `item_id`
        # is the classification key, not a promise the value names an item.
        assert findings[0]["item_id"] == "codeInit"
        assert "Import" in findings[0]["message"]

    def test_an_unsafe_block_level_predicate_is_caught(self):
        """Block conditions are composed at evaluation time and run in the sandbox.

        They live on the block, not on its items (R25), so a walk over items
        alone would miss them — and a block precondition gates every item
        inside it, which makes it the more consequential of the two.
        """
        raw = {
            "qmlVersion": "2.0",
            "questionnaire": {
                "title": "Unsafe block condition",
                "blocks": [
                    {
                        "id": "b_gated",
                        "kind": "Group",
                        "precondition": [{"predicate": "math.__dict__ == 1"}],
                        "items": [
                            {
                                "id": "q_one",
                                "kind": "Question",
                                "title": "A question",
                                "input": {"control": "Radio", "labels": {1: "Yes", 2: "No"}},
                            }
                        ],
                    }
                ],
            },
        }
        loader = QMLLoader(schema_path=None)
        processor = ValidationProcessor(QMLState(loader.load_from_string(_dump_yaml(raw))))
        findings = [i for i in processor.to_issues() if i["type"] == "unsafe_code"]
        assert findings, "an unsafe block-level predicate must be refused"
        assert findings[0]["item_id"] == "b_gated"
        assert "block precondition" in findings[0]["message"]

    def test_a_forbidden_predicate_is_caught_as_well_as_a_body(self):
        """Predicates run through the sandbox too (``eval_expr``).

        The predicate reaches for a member of an allowlisted module rather than
        calling a forbidden function, and that is deliberate: a disallowed CALL
        is suppressed in favour of the name lint (see above), so a test written
        with ``__import__(...)`` would assert the suppression rather than the
        coverage it means to prove.

        Built here rather than committed as a fixture: the corpus guard below
        asserts no committed fixture fires, and a fixture added for this case
        would have to be exempted from it.
        """
        raw = {
            "qmlVersion": "2.0",
            "questionnaire": {
                "title": "Predicate the sandbox refuses",
                "blocks": [
                    {
                        "id": "b1",
                        "kind": "Group",
                        "items": [
                            {
                                "id": "q_one",
                                "kind": "Question",
                                "title": "A question",
                                "input": {"control": "Radio", "labels": {1: "Yes", 2: "No"}},
                            },
                            {
                                "id": "q_two",
                                "kind": "Question",
                                "title": "Gated",
                                "precondition": [{"predicate": "math.__dict__ == 1"}],
                                "input": {"control": "Radio", "labels": {1: "Yes", 2: "No"}},
                            },
                        ],
                    }
                ],
            },
        }
        loader = QMLLoader(schema_path=None)
        processor = ValidationProcessor(QMLState(loader.load_from_string(_dump_yaml(raw))))
        findings = [i for i in processor.to_issues() if i["type"] == "unsafe_code"]
        assert findings, "a predicate the sandbox refuses must be an error before fielding"
        assert findings[0]["item_id"] == "q_two"
        assert "precondition" in findings[0]["message"]


@pytest.mark.integration
class TestUnsafeCodeLintFiresOnNothingElse:
    """The corpus sweep, because a false positive here blocks publishing.

    ``publish_gate`` refuses any error-severity finding, so a lint that misjudged
    one legitimate predicate would make an existing questionnaire unpublishable
    — fleet-wide, and only discovered by the researcher it stopped.

    Measured before this shipped: of 49 committed fixtures, 48 parse and 46 of
    those are clean; and on the live dev corpus (74 head QML versions, 30 of
    which declare an ``iterateOver``) the lint fires on NONE. The second half of
    that measurement is the one that matters — no stored questionnaire becomes
    unpublishable — and it cannot be pinned by a test, so this pins the fixture
    half and the number above records the rest.
    """

    #: The committed fixtures that may fire; anything else is a false positive.
    #: ``defect_unsupported_python.qml`` carries constructs the sandbox refuses.
    #: ``malformed_precondition.qml`` calls ``undefined_function(...)``, which the
    #: sandbox genuinely refuses at fielding — it fires because no suppression
    #: hides it any more, and it already carried an error-severity
    #: ``undefined_name``, so the publish gate's verdict on it is unchanged.
    EXPECTED = {"defect_unsupported_python.qml", "malformed_precondition.qml"}

    #: The only fixture that does not parse — it exists to BE unparseable, so it
    #: never reaches this lint. Named rather than caught, because a blanket
    #: ``except: continue`` cannot tell it from a fixture the sweep has silently
    #: stopped measuring: a loader regression would drop the corpus to a handful
    #: and the sweep would still report success.
    DOES_NOT_PARSE = {"defect_syntax_error.qml"}

    def test_no_other_committed_fixture_is_refused(self):
        loader = QMLLoader(schema_path=None)
        fixtures = sorted(FIXTURES_DIR.glob("*.qml"))
        firing, swept = set(), 0
        for path in fixtures:
            try:
                processor = ValidationProcessor(QMLState(loader.load_from_path(str(path))))
                issues = processor.to_issues()
            except Exception as exc:
                if path.name in self.DOES_NOT_PARSE:
                    continue
                raise AssertionError(
                    f"{path.name} dropped out of the sweep: {type(exc).__name__}: {exc}. "
                    f"Either it is newly unparseable, or the sweep has stopped measuring it."
                ) from exc
            swept += 1
            if any(i["type"] == "unsafe_code" for i in issues):
                firing.add(path.name)
        # Exact, not a floor: every fixture is either swept or named above.
        assert swept == len(fixtures) - len(self.DOES_NOT_PARSE), (
            f"swept {swept} of {len(fixtures)} fixtures"
        )
        assert firing == self.EXPECTED, f"unexpected refusals: {firing - self.EXPECTED}"

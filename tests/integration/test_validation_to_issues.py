"""Integration tests for ValidationProcessor.to_issues().

Covers the Z3-classification → graded-issues policy that maps each per-item
classification (and block-level coverage gap) into a structured issue with a
severity (error/warning), machine type, human message, and suggestion:

- A clean questionnaire (all TAUTOLOGICAL/NONE postconditions) yields no errors.
- An INFEASIBLE postcondition surfaces as an ``error`` issue with the documented
  message + suggestion.
- A NEVER-reachable item surfaces as an ``unreachable_item`` ``error``.
- A tautological postcondition surfaces as a ``warning``, not an ``error``; one
  that refuses a blank makes the question required (one that refuses some
  blanks only can), so its finding does not advise removing it (#3195), nor does
  the one on a check that repeats its control's limits (#3203).
- A variable a codeBlock may leave unset where it is read, on a branch, at a
  missing answer, in a Roster's mask or in the codeBlock that sets it, is an ``uninitialized_read``; where the
  model does not hold what decides it, the finding says it was not checked (#3199).
- A check that raises is said in the result (#3188): one whose finding could
  block publication blocks it (``validation_incomplete``), any other is a
  ``check_not_run`` ``warning``, and both name what was looked for. What was
  proven before the failure stands, and a later call makes the check again.
- An undefined name in a precondition surfaces as an ``undefined_name`` ``error``
  naming the identifier, with a ``q_<name>.outcome`` suggestion when that item
  exists.
- The three U3 hygiene lints (all ``warning``): a write-only variable, a
  pass-through alias (single bare-outcome assignment) with a use-the-outcome
  suggestion, and a postcondition that merely restates its control's min/max
  (duplicate_input_bound) — while transformed derivations, consolidated
  two-producer variables, and tighter-than-bound postconditions are NOT flagged.
  Their order is the same under every hash seed (#1138). A variable read
  only by a ``{{…}}`` in displayed text is read, not write-only.
- A Textarea item's ``.outcome`` referenced in a precondition/postcondition or a
  codeBlock surfaces as a ``textarea_in_predicate`` ``warning`` naming the
  Textarea item and the referencing location; an unreferenced Textarea is silent.
  A comparison of the text with text is outside the verified grammar and
  reported once, as a skipped condition; one comparing it with a number (a
  negative one included), or ``in`` a list of numbers or an empty list, is
  decided (#2241, unless a codeBlock stores into the Textarea); and an
  infeasible check on a coded answer stays an error beside the text.
- A Roster item or capped-Group member whose own gate no answer satisfies is
  an ``unreachable_item`` (#2856), and a codeBlock that reads a Roster item's
  ``.outcomes`` leaves the conditions on its answer verified (#2864).
- Inside a Roster or a capped Group: an answer a codeBlock stores is not the
  submitted one (#3088), an empty cell and a gate's own unanswered item read
  ``None``, and a check reads what an earlier iteration wrote (#3089).
- Text a codeBlock or codeInit writes has no Int: a variable written text is
  unverified and a condition reading it is left out with one
  ``inexact_condition`` naming "a text value"; an ordering on it is never
  claimed infeasible; an answer a store may leave text in, or an alias of
  its item may write, is unverified too, so a condition on it claims nothing,
  a contradiction or a bound of its domain included; a condition
  whose lowering fails is a skipped condition, one that does not parse or
  that the sandbox refuses is reported once; no finding prints a literal; and
  every counterexample the soundness fuzzer found holds on every walk of the
  runtime.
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
  store in the block undoes (#2259), and text stored for certain answers its
  item as a number does, while a text store that may not stand claims nothing
  (#2764); a variable a codeBlock stores under a None test, a copy the test
  guards included, is verified (#2786), and so is a None test of a Range's
  whole answer (#2784); answers arrive in the walk's order, and a gated
  Roster item the last iteration skips is missing after the pass whatever its
  own check refuses; an item skipped at its place is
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
- An "other" questionnaire language (#2200): with ``language`` outside
  ``JUDGED_LANGUAGES`` the word-list lints do not run and one
  ``language_not_judged`` warning names the language in English, or by its code
  when it has no English name, and the lints (only when a Comment or a
  Checkbox gives them something to read), the ``?`` arm of
  ``comment_titled_as_question`` still flags (an expression in displayed
  text is masked first, so a ``?`` inside it asks nothing), Z3 is unchanged, a judged
  language or none keeps the word lists, and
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
- A condition left out of the model (outside the verified grammar) is a
  ``skipped_condition`` naming the construct, on a Textarea owner too, and
  never recorded for a codeBlock guard; every raise of an in-grammar condition
  is placed, so it raises no warning; no item in any fixture, the B390 edge
  cases included, is inexact without a warning or an error (#1815).
- A block condition the builder records once per item is reported once,
  against the block, and counted once by verification coverage (#1817).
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
  arrive with no earlier assignment having run — assigned on one branch, or
  assigned by an item its own gate can skip — is a ``warning`` whose message names the runtime consequence per read
  site, and a block-level condition is reported once against the block; a read
  whose only assignment is later in the file (the walk asks the assigner
  first, unless a Roster or capped Group may leave it out), a read gated like its assignment, an earlier unconditional, both-branch or
  complementary-branch assignment, a same-block read after assignment, a
  codeInit default and a comprehension local are not.
- Late codeBlock-read lint: a codeBlock written before the item
  whose answer it reads, or before a binder of a variable it reads, is a
  ``code_reads_later`` ``warning`` naming the reader, the read and the
  supplier and the conditions that read what it sets; it points at the
  proposed order, or says why the read cannot move (a cycle, a block that is
  not plain assignments of answers and constants, code sharing a variable),
  never claiming a cycle that is not one and never a ``dependency_cycle``; a read ``uninitialized_read`` reports is left to it; the block
  counter and a questionnaire without code yield none.
- File-order conflict: an item whose condition reads a later answer, or a
  variable a later item sets again, is a blocking ``file_order_conflict``
  error naming the read and the supplier, whose suggestion and payload carry
  the proposed order; a codeBlock's late read stays a warning that passes
  the gate; the block counter, a cycle, a condition beside its own
  codeBlock's later read, an item's fixed limit and a store into an unknown
  item yield none; a value set from a later answer names the item that
  sets it; and a crash of the check or of the proposal is a
  ``validation_incomplete`` error, never a silently missing one.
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

These integration tests run the real Z3 classification pipeline against the
thesis/matrix fixtures, so they exercise the actual classification shapes the
mapping consumes (not hand-built dicts) and lock the MCP issue contract.
"""

import ast
import copy
import functools
import re
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
import yaml
from askalot_qml.core import qml_topology, validation_processor
from askalot_qml.core.flow_processor import FlowProcessor
from askalot_qml.core.publish_gate import evaluate_publish_gate_content
from askalot_qml.core.qml_loader import QMLLoader
from askalot_qml.core.validation_processor import (
    _CHECKBOX_NONE_LABEL,
    _COMMENT_ASKS_INSCRIPTION,
    JUDGED_LANGUAGES,
    ValidationProcessor,
    _admitted_outcomes,
    _denies_every_other_option,
    _none_unsafe_item_references,
)
from askalot_qml.models.qml_state import SOURCE_RESPONDENT, SOURCE_SYNTHETIC, QMLState
from askalot_qml.z3.global_formula import GlobalFormula
from askalot_qml.z3.item_classifier import ItemClassifier
from askalot_qml.z3.solver_budget import WITHHELD_ORDER_UNCHECKED, SolverBudget
from askalot_qml.z3.static_builder import StaticBuilder
from z3 import Int, unknown

from tests.helpers.flow_walker import walk_and_answer
from tests.helpers.refused_fixtures import REFUSED_AT_LOAD
from tests.helpers.soundness_fuzz import unsound

FIXTURES_DIR = Path(__file__).parent.parent / "fixtures"

#: Every judged questionnaire language but the English reference; each has
#: a ``language_neutral_<code>.qml`` twin compared against the English one.
TRANSLATED_LOCALES = sorted(JUDGED_LANGUAGES - {"en"})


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


def _tree(predicate: str) -> ast.AST | None:
    """``predicate`` as the lints are given it, folds unfolded; None when it does not parse."""
    return StaticBuilder(QMLState({"title": "t", "blocks": [], "items": []})).condition_tree(predicate)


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
        assert produced, "no NEVER-reachable item in the fixtures"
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
        assert produced, "no tautological postcondition in the fixtures"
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
        be named. The fix is the answer's code, not `True` / `False`: a boolean
        literal is outside the verified condition grammar."""
        issues = _processor("lint_yaml_boolean_predicate.qml").to_issues()
        undefined = {
            i["item_id"]: i for i in issues if i["type"] == "undefined_name"
        }

        assert set(undefined) == {"q_pillar1_full", "q_pillar1_simplified"}

        false_issue = undefined["q_pillar1_full"]
        assert false_issue["severity"] == "error"
        assert "'== 0'" in false_issue["suggestion"]
        assert "Python expressions" in false_issue["suggestion"]
        # The unactionable generic advice must NOT be what the author reads.
        assert "add a codeBlock" not in false_issue["suggestion"]

        true_issue = undefined["q_pillar1_simplified"]
        assert "'== 1'" in true_issue["suggestion"]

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

    @pytest.mark.parametrize("scope", ["", "kind: Roster, iterateOver: start.outcome, labels: {1: one, 2: two, 8: eight}, "])
    def test_a_guard_in_a_condition_of_its_own_is_silent(self, scope):
        """A gate that finds ``q`` answered is reached only where ``q`` was asked,
        so an ordering beside it is safe; an unguarded one is flagged."""
        for guard, flagged in (("q.outcome is not None", []), ("start.outcome == 2", ["reader"])):
            qml = (
                "questionnaire:\n  title: t\n  blocks:\n    - id: main\n      items:\n"
                + _item("start")
                + f"    - {{id: s, {scope}title: s, items: [{{id: q, kind: Question, title: q, "
                "precondition: [{predicate: start.outcome == 9}], input: {control: Editbox, min: 0, max: 3}}]}\n"
                + "    - id: later\n      items:\n"
                + _item("reader", _gate(guard) + '          postcondition:\n            - predicate: "q.outcome > 1"\n              hint: h\n')
            )
            issues = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(qml))).to_issues()
            assert [i["item_id"] for i in issues if i["type"] == "none_unsafe_reference"] == flagged, guard

    def test_a_guard_after_the_read_guards_nothing(self):
        """The gate's conditions run in order: the ordering raises before a later
        None test is reached, and an earlier one keeps it from running."""
        read, guard = "q.outcome > 0", "q.outcome is not None"
        for order, flagged in (((read, guard), ["reader"]), ((guard, read), [])):
            gate = "          precondition:\n" + "".join(f'            - predicate: "{p}"\n' for p in order)
            qml = _main_block(_item("start"), _item("q", _gate("1 == 2")), _item("reader", gate))
            issues = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(qml))).to_issues()
            assert [i["item_id"] for i in issues if i["type"] == "none_unsafe_reference"] == flagged, order

    def test_the_suggested_guard_does_not_re_trip_the_lint(self):
        """A remedy that reproduces the finding is not a remedy.

        The suggestion wraps the predicate in ``Y.outcome is None or …``, which
        leaves the ordering comparison in the AST — so the lint has to read the
        None test as the author's acknowledgement rather than count operators.
        """
        assert _none_unsafe_item_references(_tree("q_dx_age.outcome is None or q_age.outcome >= q_dx_age.outcome")) == {"q_age"}

    def test_chained_comparison_reports_only_the_ordering_half(self):
        """``a == b < c`` raises on b and c, never on a."""
        assert _none_unsafe_item_references(_tree("q_a.outcome == q_b.outcome < q_c.outcome")) == {
            "q_b",
            "q_c",
        }

    def test_arithmetic_operands_count_as_unsafe(self):
        """``None + 1`` raises exactly as ``None > 1`` does."""
        assert _none_unsafe_item_references(_tree("q_a.outcome + q_b.outcome > 3")) == {"q_a", "q_b"}

    def test_a_fold_is_read_as_the_rule_it_stands_for(self):
        """``sum([a, b])`` adds, and ``any([...])`` compares, as the interview does."""
        assert _none_unsafe_item_references(_tree("sum([q_a.outcome, q_b.outcome]) > 3")) == {"q_a", "q_b"}
        assert _admitted_outcomes(_tree("any([q.outcome == i for i in range(2)])"), "q", [1, 2]) == {1}

    def test_an_unparseable_predicate_yields_nothing(self):
        """The syntax error is another lint's finding; guessing at a broken AST
        would stack noise on top of it. Matches ``_scan_predicate``'s stance in
        ``static_builder``."""
        assert _none_unsafe_item_references(_tree("q_a.outcome >=")) == set()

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


def _gate(*predicates: str) -> str:
    return "          precondition:\n" + "".join(
        f'            - predicate: "{predicate}"\n              hint: h\n' for predicate in predicates
    )


def _check(predicate: str) -> str:
    return f'          postcondition:\n            - predicate: "{predicate}"\n              hint: h\n'


def _code(line: str) -> str:
    return "          codeBlock: |\n" + "".join(f"            {x}\n" for x in line.split("\n"))


def _main_block(*items: str, init: str = "") -> str:
    """A questionnaire of ``items`` in one ``main`` block."""
    return (
        'qmlVersion: "2.0"\nquestionnaire:\n  title: t\n'
        + (f'  codeInit: "{init}"\n' if init else "")
        + "  blocks:\n    - id: main\n      title: Main\n      items:\n"
        + "".join(items)
    )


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


def _name_errors(qml: str, answers: tuple[Any, ...] = (2, 9, None)) -> set[str]:
    """The items at which some walk of *qml*, over *answers* to every item,
    records a ``NameError``."""
    found: set[str] = set()

    def walk(state: QMLState) -> None:
        shown = FlowProcessor.from_cached_state(state).get_current_item(state)
        found.update(w["item_id"] for w in state.get("warnings") or [] if "NameError" in str(w))
        if shown is None or shown["id"] in state.get("walked", ()):
            return
        for answer in answers:
            after = QMLState(copy.deepcopy(dict(state)))
            if FlowProcessor.from_cached_state(after).process_item(after, shown["id"], answer, source=SOURCE_RESPONDENT)["success"]:
                after["walked"] = [*state.get("walked", ()), shown["id"]]
                walk(after)

    start = QMLState(QMLLoader(schema_path=None).load_from_string(qml))
    FlowProcessor(start)
    walk(start)
    return found


def _says_unset(qml: str, name: str) -> list[tuple[str, str]]:
    """``(item, "unset" | "unchecked")`` per finding that says variable *name*
    may be unset or was not checked."""
    issues = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(qml))).to_issues()
    return [
        (issue["item_id"], "unchecked" if unchecked else "unset")
        for issue in issues
        if f"variable '{name}'" in issue["message"]
        and ((unchecked := "was not checked" in issue["message"]) or issue["type"] == "uninitialized_read")
    ]


def _uninitialized_reads(*items: str, init: str = "") -> set[tuple[str, str]]:
    """(reader, variable) for every ``uninitialized_read`` the questionnaire yields."""
    return {
        (i["item_id"], i["message"].split("variable '")[1].split("'")[0])
        for i in _uninitialized_read_issues(*items, init=init)
    }


@pytest.mark.integration
class TestAFailedCheckIsSaid:
    """#3188: a check that raises must not pass for one that found nothing."""

    LINTS = (*ValidationProcessor._LINTS, ValidationProcessor._UNDECIDED_LINT)

    #: The lints whose findings can block publication. Written out, because the
    #: table's own flag decides both the verdict and the severity.
    BLOCKING = {
        "_classification_issues",
        "_frozen_variable_issues",
        "_unsafe_code_issues",
        "_duplicate_id_issues",
        "_undecided_check_issues",
    }

    #: Each solver check asked of one item inside a lint: a questionnaire where
    #: ``y`` and then ``z`` need it, what the lint looks for and what it finds.
    INNER = {
        "reference_safety": (
            _main_block(
                _item("s"),
                _item("t"),
                _item("a", _gate("t.outcome == 9")),
                _item("y", _gate("s.outcome == 2", "a.outcome > 5")),
                _item("z", _gate("s.outcome == 9", "a.outcome > 5")),
            ),
            "conditions that read an answer that may be missing",
            "none_unsafe_reference",
        ),
        "uninitialized_read": (
            _main_block(
                _item("s"),
                _item("t"),
                _item("a", _gate("t.outcome == 9") + _code("v = 1")),
                _item("y", _gate("s.outcome == 2", "v == 1")),
                _item("z", _gate("s.outcome == 9", "v == 1")),
            ),
            "variables read before they are set",
            "uninitialized_read",
        ),
        "blank_answer": (
            _main_block(_item("y", _check("y.outcome + 1 > 0")), _item("z", _check("z.outcome + 1 > 0"))),
            "answer checks that only make a question required",
            "tautological_postcondition",
        ),
    }

    @pytest.mark.parametrize("lint", LINTS, ids=lambda lint: lint.method)
    def test_the_gate_names_a_lint_that_raised_and_refuses_when_it_could_block(self, lint):
        sound = _main_block(_item("s"), _item("a", _gate("s.outcome == 9")))
        assert evaluate_publish_gate_content(sound).ok
        with patch.object(ValidationProcessor, lint.method, side_effect=RuntimeError("boom")):
            result = evaluate_publish_gate_content(sound)

        [said] = [i for i in result.issues if lint.looks_for in i["message"]]
        assert "boom" not in said["message"]
        blocking = lint.method in self.BLOCKING
        assert result.ok is not blocking
        expected = ("validation_incomplete", "error") if blocking else ("check_not_run", "warning")
        assert (said["type"], said["severity"]) == expected

    @pytest.mark.parametrize("what", INNER)
    def test_a_solver_check_that_raises_inside_a_lint_is_said(self, what):
        """The missing warning is named, and the lint goes on: what it finds of
        ``z`` stands, on a solver the failed check of ``y`` left nothing on."""
        qml, looked_for, found = self.INNER[what]
        whole = [i for i in evaluate_publish_gate_content(qml).issues if i["type"] in ("check_not_run", found)]
        assert [(i["type"], i["item_id"]) for i in whole] == [(found, "y"), (found, "z")]
        check = SolverBudget.check

        def failing(budget, solver, **asked):
            if asked["what"] == what and asked["item_id"] == "y":
                raise RuntimeError("boom")
            return check(budget, solver, **asked)

        with patch.object(SolverBudget, "check", failing):
            result = evaluate_publish_gate_content(qml)

        assert result.ok
        assert [looked_for in i["message"] for i in result.issues if i["type"] == "check_not_run"] == [True]
        assert whole[1] in result.issues

    @staticmethod
    def _failing_on_call(function, number: int):
        """``function``, but its call ``number`` (from 1) raises."""
        calls = count(1)

        def failing(*args, **kwargs):
            if next(calls) == number:
                raise RuntimeError("boom")
            return function(*args, **kwargs)

        return failing

    def test_an_order_check_that_fails_only_in_the_build_blocks(self):
        """The build then withholds every verdict, the impossible check's too,
        while the same order check succeeds for its own findings."""
        impossible = _main_block(_item("s"), _item("a", _check("a.outcome > 5000")))
        assert "infeasible_postcondition" in {i["type"] for i in evaluate_publish_gate_content(impossible).errors}
        failing = self._failing_on_call(qml_topology.file_order_conflicts, 1)
        with patch.object(qml_topology, "file_order_conflicts", failing):
            result = evaluate_publish_gate_content(impossible)
        assert not result.ok
        assert [i["type"] for i in result.errors] == ["validation_incomplete"]

    def test_a_proven_global_conflict_stands_when_naming_it_fails(self):
        qml = (FIXTURES_DIR / "thesis_conflicting_postconditions.qml").read_text()
        with patch.object(GlobalFormula, "get_conflicting_items", side_effect=RuntimeError("boom")):
            result = evaluate_publish_gate_content(qml)
        errors = [i for i in result.errors if i["type"] in ("global_unsat", "validation_incomplete")]
        assert [i["type"] for i in errors] == ["global_unsat", "validation_incomplete"]
        assert "The conflict involves" not in errors[0]["message"]

    def test_every_file_order_conflict_stands_when_quoting_the_order_fails(self):
        qml = _main_block(_item("a", _gate("c.outcome == 2")), _item("b", _gate("c.outcome == 9")), _item("c"))
        failing = self._failing_on_call(validation_processor._proposal_excerpt, 2)
        with patch.object(validation_processor, "_proposal_excerpt", failing):
            result = evaluate_publish_gate_content(qml)
        conflicts = [i for i in result.errors if i["type"] == "file_order_conflict"]
        assert [i["item_id"] for i in conflicts] == ["a", "b"]
        assert ["The proposed order" in i["suggestion"] for i in conflicts] == [True, False]

    def test_a_proven_verdict_stands_when_a_later_item_fails(self):
        """And the scorecard grades no part of the verdicts."""
        qml = _main_block(_item("a", _check("a.outcome > 5000")), _item("b"))
        classify = ItemClassifier.classify_item

        def failing(classifier, item_id, **solvers):
            if item_id == "b":
                raise RuntimeError("boom")
            return classify(classifier, item_id, **solvers)

        with patch.object(ItemClassifier, "classify_item", failing):
            result = evaluate_publish_gate_content(qml)
        assert {"infeasible_postcondition", "validation_incomplete"} <= {i["type"] for i in result.errors}
        for name in ("quality_gate_density", "path_diversity", "burden_balance"):
            dimension = result.quality_report["dimensions"][name]
            assert (dimension["grade"], dimension["metrics"]["reason"]) == ("not_applicable", "no Z3 classifications")

    @pytest.mark.parametrize(
        "owner, method",
        [(ItemClassifier, "classify_all_items"), (validation_processor, "proposed_order"), (GlobalFormula, "check")],
        ids=["verdicts", "proposal", "global"],
    )
    def test_a_failure_is_said_by_the_call_it_happened_in(self, owner, method):
        """A second ``to_issues`` makes the check again: it neither repeats a
        failure that is over nor takes the failed run for a finished one."""
        qml = _main_block(_item("s"), _item("a", _gate("s.outcome == 9")))
        processor = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(qml)))
        with patch.object(owner, method, side_effect=RuntimeError("boom")):
            for _ in range(2):
                assert [i["type"] for i in processor.to_issues()] == ["validation_incomplete"]
        assert processor.to_issues() == []

    def test_the_scorecard_does_not_grade_what_a_failed_lint_would_have_counted(self):
        """D2 counts the hygiene lint's findings: none from a lint that raised is no ``strong``."""
        dead = _main_block(_item("a", _code("dead = a.outcome * 2")))
        economy = evaluate_publish_gate_content(dead).quality_report["dimensions"]["instrument_economy"]
        assert economy["grade"] == "weak"
        with patch.object(ValidationProcessor, "_hygiene_issues", side_effect=RuntimeError("boom")):
            result = evaluate_publish_gate_content(dead)
        economy = result.quality_report["dimensions"]["instrument_economy"]
        assert (economy["grade"], economy["metrics"]) == ("not_applicable", {"reason": "the logic check did not finish"})

    def test_the_scorecard_grades_no_burden_on_a_classification_that_failed(self):
        """Without verdicts nothing reads as guaranteed, which is no ``adequate``."""
        with patch("askalot_qml.core.validation_processor.ItemClassifier", side_effect=RuntimeError("boom")):
            result = evaluate_publish_gate_content(_main_block(_item("a"), _item("b", _gate("a.outcome == 9"))))
        grades = {name: d["grade"] for name, d in result.quality_report["dimensions"].items()}
        for name in ("quality_gate_density", "path_diversity", "burden_balance"):
            assert grades[name] == "not_applicable", name

    def test_a_lint_that_does_not_block_makes_no_error(self):
        """A lint declared advisory that made an error would fail open: the
        declaration is held against every fixture."""
        advisory = [lint for lint in self.LINTS if not lint.blocking]
        found = 0
        for path in sorted(FIXTURES_DIR.glob("*.qml")):
            if path.name in REFUSED_AT_LOAD:
                continue
            processor = _processor(path.name)
            for lint in advisory:
                issues: list[dict] = []
                getattr(processor, lint.method)(issues)
                found += len(issues)
                assert {i["severity"] for i in issues} <= {"warning"}, (path.name, lint.method)
        assert found


@pytest.mark.integration
class TestAPostconditionThatOnlyRequiresAnAnswer:
    """#3195: every given answer meets the check, so it is TAUTOLOGICAL, but it
    refuses a blank: removing it would make the question optional."""

    @staticmethod
    def _finding(*items: str) -> dict[str, Any]:
        processor = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(_main_block(*items))))
        [finding] = [i for i in processor.to_issues() if i["type"] == "tautological_postcondition"]
        verdict = processor.get_item_classifications()[finding["item_id"]]["postcondition"]["invariant"]
        assert (verdict, finding["severity"]) == ("TAUTOLOGICAL", "warning")
        return finding

    @pytest.mark.parametrize(
        "check", ["n.outcome + 1 != 0", "n.outcome + 1 > 0", "(-2) ** n.outcome != 0", "n.outcome + v > 0"]
    )
    def test_a_check_that_refuses_a_blank_is_not_advised_away(self, check):
        finding = self._finding(_item("a", _code("v = 3")), _item("n", _check(check)))
        assert "makes the question required" in finding["message"]
        assert "remove" not in finding["suggestion"]

    def test_a_check_that_refuses_only_some_blanks_does_not_claim_the_question_is_required(self):
        """A blank passes where ``s`` is 2 and is refused where it is 9."""
        finding = self._finding(_item("s"), _item("n", _check("s.outcome == 2 or n.outcome + 1 > 0")))
        assert "can do is refuse a blank, depending on other answers" in finding["message"]
        assert "makes the question required" not in finding["message"]
        assert "remove" not in finding["suggestion"]

    def test_a_check_that_fails_to_lower_on_a_blank_is_claimed_neither_way(self):
        """Left out of the conjunction, it would prove that a blank passes."""
        lower = StaticBuilder._lower_predicate

        def failing(builder, tree, context, kind, **options):
            if builder._own_none == "n" and builder._built:
                raise RuntimeError("boom")
            return lower(builder, tree, context, kind, **options)

        with patch.object(StaticBuilder, "_lower_predicate", failing):
            finding = self._finding(_item("n", _check("n.outcome + 1 > 0")))
        assert "could not tell whether it refuses a blank" in finding["message"]
        assert "removed" not in finding["suggestion"]

    @pytest.mark.parametrize("check", ["n.outcome != 1", "n.outcome is None or n.outcome + 1 > 0"])
    def test_a_check_that_accepts_a_blank_can_be_removed(self, check):
        finding = self._finding(_item("n", _check(check)))
        assert "always true, redundant" in finding["message"]
        assert "safely removed" in finding["suggestion"]

    def test_a_block_check_that_requires_one_item_is_not_advised_away_by_its_neighbour(self):
        """The block's check is ``b``'s too, where it is always true: removing it
        would make ``a`` optional."""
        block = '      postcondition:\n        - predicate: "%s"\n          hint: h\n      items:\n'
        qml = _main_block(_item("a"), _item("b")).replace("      items:\n", block % "a.outcome + 1 > 0", 1)
        processor = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(qml)))
        found = {i["item_id"]: i for i in processor.to_issues() if i["type"] == "tautological_postcondition"}
        assert set(found) == {"a", "b"}
        assert not [i for i in found.values() if "safely removed" in i["suggestion"]]
        assert "may refuse a blank for 'a'" in found["b"]["message"]

    def test_a_block_check_that_requires_two_items_names_both(self):
        """``a``'s own finding must not say that only ``a`` is required."""
        block = '      postcondition:\n        - predicate: "%s"\n          hint: h\n      items:\n'
        check = block % "a.outcome + 1 > 0 and b.outcome + 1 > 0"
        qml = _main_block(_item("a"), _item("b"), _item("c")).replace("      items:\n", check, 1)
        processor = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(qml)))
        found = {i["item_id"]: i for i in processor.to_issues() if i["type"] == "tautological_postcondition"}
        assert "may refuse a blank for 'a' and 'b'" in found["c"]["message"]
        assert "also refuse a blank for 'b'" in found["a"]["suggestion"]
        assert "also refuse a blank for 'a'" in found["b"]["suggestion"]

    def test_an_undecided_blank_is_claimed_neither_way(self):
        check = SolverBudget.check

        def undecided(budget, solver, **asked):
            return unknown if asked["what"] == "blank_answer" else check(budget, solver, **asked)

        with patch.object(SolverBudget, "check", undecided):
            finding = self._finding(_item("n", _check("n.outcome != 99")))
        assert "could not tell whether it refuses a blank" in finding["message"]
        assert "removed" not in finding["suggestion"]

    def test_a_gated_roster_items_check_is_judged_on_its_own_blank(self):
        """The model bounds no blank of such an item, since the last iteration may
        skip it; its check still refuses one in the iteration that asks it."""
        qml = _main_block(_item("s"), _item("a")) + (
            "    - id: r\n      kind: Roster\n      title: R\n      iterateOver: '3'\n"
            "      labels:\n        1: One\n        2: Two\n      items:\n"
        )
        gate = _gate("s.outcome == 9")
        for check, advised in (("p.outcome + 1 > 0", False), ("p.outcome != 1", True)):
            text = qml + _item("p", gate + _check(check))
            processor = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(text)))
            [finding] = [i for i in processor.to_issues() if i["type"] == "tautological_postcondition"]
            assert ("safely removed" in finding["suggestion"]) is advised


@pytest.mark.integration
class TestUninitializedVariableRead:
    """#1024: a variable read where no assignment is guaranteed to have run.

    ``undefined_name`` knows only whether a name is bound ANYWHERE; this lint
    asks, per read, whether a respondent can reach it with no earlier assigner
    having run — path-sensitively, so a read gated like its assignment stays
    silent. Every flagged shape is paired with the safe one it resembles.
    """

    def test_a_forward_assigner_the_draw_may_leave_out_is_flagged(self):
        """The assigner is asked before the reader, but a capped Group may
        draw the other member instead, so the read can still find the
        variable unset."""
        issues = _uninitialized_read_issues(
            _item("start"),
            blocks="    - id: grp\n      count: 1\n      items:\n" + _item("first") + _item("w", _code("x = 1"))
            + "    - id: later\n      items:\n"
            + _item("reader", '          postcondition:\n            - predicate: "x == 2"\n              hint: h\n'),
        )
        assert [i["item_id"] for i in issues] == ["reader"]

    def test_a_read_before_its_only_assignment_in_the_file_is_a_file_order_conflict(self):
        """A condition waits for every codeBlock that may bind what it reads,
        wherever it sits in the file; the file asks ``q_b`` first, so the
        read is a ``file_order_conflict`` (which blocks), not an
        uninitialized read."""
        qml = (
            "questionnaire:\n  title: t\n  blocks:\n    - id: main\n      items:\n"
            + _item("q_b", _gate("threshold > 10")) + _item("q_z", _code("threshold = 20"))
        )
        issues = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(qml))).to_issues()
        assert [i["item_id"] for i in issues if i["type"] == "file_order_conflict"] == ["q_b"]
        assert [i for i in issues if i["type"] == "uninitialized_read"] == []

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

    @pytest.mark.parametrize(
        ("code", "said"),
        [
            ("x = x + 1", "unset"),
            ("x += 1", "unset"),
            ("y = x\nx = 1", "unset"),
            ("if r.outcome == 9:\n    x = x + 1", "unset"),
            ("if r.outcome == 9:\n    x = 1\ny = x", "unset"),
            ("for k in [1, 2]:\n    x = x + k", "unchecked"),
            ("y = x + 1 if r.outcome == 9 else 0\nx = 1", "unchecked"),
            ("if not x:\n    x = x\nif r.outcome * 2 == 4:\n    x = 1", "unset"),
            ("x = 1\nx = x + 1", None),
            ("match r.outcome:\n    case x:\n        y = x", None),
            ("x = 1\nx += 1", None),
            ("if r.outcome == 9:\n    x = 1\nelse:\n    x = 2\nx = x + 1", None),
            ("if r.outcome == 9:\n    x = 1\nif r.outcome == 9:\n    x = x + 1", None),
            ("if r.outcome is None:\n    x = 1\nif r.outcome is not None:\n    x = 2\ny = x", None),
            ("for k in [1, 2]:\n    x = k\nx = x + 1", None),
            ("x = 0\nfor k in [1, 2]:\n    x = x + k", None),
            ("try:\n    x = r.outcome + 1\nexcept:\n    x = 0\nx = x + 1", None),
            ("for k in [1, 2]:\n    x = max([x for x in [1, 2]])\ny = x", None),
            ("for k in [1, 2]:\n    x = k\n    break\ny = x", None),
            ("for k in [1, 2]:\n    if r.outcome == 9:\n        x = 1\n        continue\n    x = k\ny = x", None),
            ("try:\n    x = 1\nfinally:\n    y = x", None),
            ("try:\n    x = 0\n    x = r.outcome + 1\nexcept:\n    y = x", None),
            ("x = [x for x in [1, 2]]\ny = x", None),
            ("x = [x for x in x]", "unset"),
            # A blank answer stops the block at the first test, before the read.
            ("if r.outcome > 5:\n    x = 1\nif r.outcome <= 5:\n    x = 2\ny = x", None),
            ("if r.outcome > 5:\n    x = 1\ny = x", "unset"),
        ],
    )
    def test_a_block_that_builds_on_its_own_variable_needs_a_value_for_it(self, code, said):
        """#3213: a codeBlock may set the variable it reads; the read still fails
        where nothing set it before. A start value in codeInit or in an earlier
        codeBlock silences it."""
        reader = _item("r", _code(code))
        assert _says_unset(_main_block(reader), "x") == ([("r", said)] if said else [])
        assert ("r" in _name_errors(_main_block(reader))) is (said is not None)
        for started in (_main_block(reader, init="x = 0"), _main_block(_item("a", _code("x = 0")), reader)):
            assert _says_unset(started, "x") == []
            assert _name_errors(started) == set()

    def test_a_running_count_is_warned_about_until_every_walk_starts_it(self):
        """The start value counts as far as the walk sets it: on one branch, behind
        a gate or stopped by a blank answer, some walk reaches the count without it."""
        count = _item("r", _code("x = x + 1"))
        for starts, said in (
            ([_item("a", _code("x = 0"))], []),
            ([_item("a", _code("if a.outcome == 9:\n    x = 0"))], [("r", "unset")]),
            ([_item("a"), _item("b", _gate("a.outcome == 9") + _code("x = 0"))], [("r", "unset")]),
            ([_item("a", _code("x = a.outcome + 1"))], [("r", "unset")]),
            ([_item("a", _check("a.outcome is not None") + _code("x = a.outcome + 1"))], []),
            ([_item("a", _code("for k in [1]:\n    x = k"))], [("r", "unchecked")]),
        ):
            qml = _main_block(*starts, count)
            assert _says_unset(qml, "x") == said
            assert ("r" in _name_errors(qml)) is (("r", "unset") in said)

    def test_a_count_nothing_starts_is_reported_once(self):
        """The block that starts the count wrong is named, not every one after it."""
        counts = [_item(name, _code("x = x + 1")) for name in ("a", "b", "c")]
        assert _says_unset(_main_block(*counts, _item("d", _gate("x == 2"))), "x") == [("a", "unset")]

    @pytest.mark.parametrize(
        "code", ["try:\n    y = x\nexcept:\n    y = 0", "if (k := r.outcome) == 7:\n    y = x"], ids=["try", "unverified_branch"]
    )
    def test_a_read_that_may_not_run_is_not_claimed_to_fail(self, code):
        """The one codeBlock that sets ``x`` comes later in the file, which is said; that
        this block stops at the read is not."""
        qml = _main_block(_item("r", _code(code)), _item("z", _code("x = 1")))
        assert _says_unset(qml, "x") == []
        assert _name_errors(qml) == set()
        issues = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(qml))).to_issues()
        assert [i["type"] for i in issues if i["item_id"] == "r" and "'x'" in i["message"]] == ["code_reads_later"]

    def test_a_late_read_with_no_earlier_value_is_said_to_stop_the_block(self):
        """The model does not follow the branch, so ``code_reads_later`` alone reports the
        read: it must not promise an earlier value where nothing sets one."""
        reader, later = _item("r", _code("if r.outcome <= 5:\n    y = x")), _item("z", _code("x = 1"))
        for items, init, stops in (((reader, later), "", True), ((reader, later), "x = 0", False), ((_item("a", _code("x = 0")), reader, later), "", False)):
            qml = _main_block(*items, init=init)
            issues = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(qml))).to_issues()
            (late,) = [i["message"] for i in issues if i["type"] == "code_reads_later"]
            assert ("nothing sets it before" in late, "its earlier value" in late) == (stops, not stops)
            assert ("r" in _name_errors(qml)) is stops

    def test_a_blank_that_stops_the_block_inside_a_branch_is_no_unset_read(self):
        """The nested test raises on the blank before the read; whether it does is only
        bounded by the model, so the finding claims no walk."""
        code = "if r.outcome != 2:\n    if r.outcome > 5:\n        x = 1\n    y = x\nelse:\n    x = 1"
        qml = _main_block(_item("r", _code(code)))
        assert _name_errors(qml) == set()
        assert _says_unset(qml, "x") == [("r", "unchecked")]

    def test_a_codeinit_that_sets_the_variable_only_on_a_branch_is_no_start(self):
        """The branch is not followed, so nothing is claimed of it; codeInit that
        sets it on both branches is a start value."""
        count, reader = _item("r", _code("x += 1")), _item("g", _gate("x == 1"))
        for init, failing, said in (
            ("if 1 > 2:\\n    x = 0", {"r"}, "unchecked"),
            ("if 1 > 2:\\n    x = 0\\nelse:\\n    x = 1", set(), None),
            ("for k in range(2):\\n    x = k", set(), None),
        ):
            qml = _main_block(count, init=init)
            assert _name_errors(qml) == failing
            assert _says_unset(qml, "x") == ([("r", said)] if said else [])
            assert _says_unset(_main_block(reader, init=init), "x") == ([("g", said)] if said else [])

    def test_a_block_whose_check_refuses_the_blank_has_set_its_variable(self):
        code = _code("if r.outcome is not None:\n    x = 1\ny = x")
        for check, said in (("", [("r", "unset")]), (_check("r.outcome is not None"), [])):
            qml = _main_block(_item("r", check + code))
            assert _says_unset(qml, "x") == said
            assert bool(_name_errors(qml)) is bool(said)

    def test_the_message_of_a_self_setting_block_says_what_sets_the_variable(self):
        alone, later = (
            _uninitialized_read_issues(_item("r", _code("x = x + 1")), *more)[0] for more in ([], [_item("z", _code("x = 2"))])
        )
        assert "the codeBlock itself sets it only after that read or on a branch not taken. At runtime" in alone["message"]
        assert "on a branch not taken, and 'z' later in the file. At runtime" in later["message"]
        assert "'x = 0'" in alone["suggestion"] and alone["severity"] == "warning"

    def test_a_read_after_its_own_assignment_in_one_block_is_not_flagged(self):
        found = _uninitialized_reads(
            _item("q_b", _code("t = 1\nu = t + 1")), _item("q_c", _gate("u == 2"))
        )
        assert found == set()

    @pytest.mark.parametrize(
        "code",
        [
            "if q_b.outcome > 5:\n    risk = 1\nelse:\n    risk = 0",
            "if q_b.outcome > 5:\n    risk = 1\nif q_b.outcome <= 5:\n    risk = 0",
        ],
        ids=["both_branches", "complementary"],
    )
    def test_a_code_that_assigns_for_every_answer_leaves_only_a_blank(self, code):
        """``None > 5`` raises, so a blank ``q_b`` takes neither branch; a check
        that refuses the blank leaves nothing to report."""
        for check, flagged in (("", {("q_c", "risk")}), (_check("q_b.outcome is not None"), set())):
            items = _item("q_b", check + _code(code)), _item("q_c", _gate("risk == 1"))
            assert _uninitialized_reads(*items) == flagged
            assert bool(_name_errors(_main_block(*items))) is bool(flagged)

    def test_a_codeinit_default_exempts_the_variable(self):
        found = _uninitialized_reads(
            _item("q_b", _code("if q_b.outcome > 5:\n    risk = 1")),
            _item("q_c", _gate("risk == 1")),
            init="risk = 0",
        )
        assert found == set()

    def test_a_reader_gate_z3_cannot_express_is_not_claimed(self):
        """A reader gate the solver drops would read as True and flag a read the
        gate protects; the gate's own finding says that it was not checked."""
        items = _item("q_b", _code("if q_b.outcome > 5:\n    risk = 1")), _item("q_c", _gate("str(q_b.outcome) == '9' and risk == 1"))
        assert _uninitialized_reads(*items) == set()
        assert _says_unset(_main_block(*items), "risk") == [("q_c", "unchecked")]

    def test_a_comprehension_local_is_not_a_read(self):
        found = _uninitialized_reads(
            _item("q_b", _code("x = 1")),
            _item("q_c", _gate("any(x > 1 for x in [q_b.outcome])")),
            _item("q_z", _code("x = 2")),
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
                _item("q_b", _code("if q_b.outcome > 5:\n    risk = 1")), _item("q_c", _gate("risk == 1"))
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

    @pytest.mark.parametrize(
        ("blocks", "answer"),
        [
            ("    - id: s\n      items:\n" + _item("w", _gate("start.outcome == 9") + _code("x = 1")), "w"),
            (
                "    - id: s\n      items:\n"
                + _item("w", _gate("start.outcome == 9") + _code("x = 1")).replace(
                    "control: Radio\n            labels:\n              2: Low\n              9: High", "control: Range\n            min: 0\n            max: 3"
                ),
                "w",
            ),
            ("    - id: s\n      count: 1\n      items:\n" + _item("first") + _item("w", _code("x = 1")), "w"),
            (
                "    - id: s\n      kind: Roster\n      iterateOver: \"start.outcome\"\n      labels: {1: one, 2: two, 8: eight}\n"
                "      items:\n" + _item("w", _gate("start.outcome == 9") + _code("x = 1")),
                "w",
            ),
        ],
        ids=["gated", "range", "capped_member", "roster_item"],
    )
    def test_a_read_behind_a_none_test_of_its_assigner_is_silent(self, blocks, answer):
        """An answered item was asked, so its codeBlock ran: a reader gated on
        its answer being there finds the variable set. One gated on its
        answer missing does not."""
        for test, flagged in (("is not None", []), ("is None", ["reader"])):
            issues = _uninitialized_read_issues(
                _item("start"),
                blocks=blocks + "    - id: later\n      items:\n" + _item("reader", _gate(f"{answer}.outcome {test}") + _code("y = x + 1")),
            )
            assert [i["item_id"] for i in issues] == flagged, test

    @pytest.mark.parametrize(
        ("code", "flagged"),
        [
            ("x = 1", []),
            ("k = 2\nx = w.outcome + 1", []),
            ("x = start.outcome", []),
            ("if w.outcome is None:\n    x = 1", ["reader"]),
            ("if w.outcome == 2:\n    x = 1", ["reader"]),
            ("x = start.outcome + 1", ["reader"]),
        ],
        ids=["constant", "own_answer", "copy", "none_tested_branch", "branch", "may_raise"],
    )
    def test_an_answered_assigner_binds_only_what_its_code_certainly_binds(self, code, flagged):
        """A gate that finds ``w`` answered says its codeBlock ran, not that a
        branch was taken or that no statement raised (``start`` may be blank)."""
        issues = _uninitialized_read_issues(
            _item("start"),
            _item("w", _gate("start.outcome == 9") + _code(code)),
            _item("reader", _gate("w.outcome is not None") + _code("y = x")),
        )
        assert [i["item_id"] for i in issues] == flagged

    def test_a_guard_on_the_assigner_counts_only_before_the_read(self):
        read, guard = "x == 1", "w.outcome is not None"
        for order, flagged in (((f"{guard} and {read}",), []), ((guard, read), []), ((read, guard), ["reader"])):
            gate = "          precondition:\n" + "".join(f'            - predicate: "{p}"\n' for p in order)
            issues = _uninitialized_read_issues(
                _item("start"), _item("w", _gate("start.outcome == 9") + _code("x = 1")), _item("reader", gate)
            )
            assert [i["item_id"] for i in issues] == flagged, order

    @pytest.mark.parametrize(
        "scope", ["", "      count: 1\n", "      kind: Roster\n      iterateOver: \"start.outcome\"\n      labels: {1: one, 2: two, 8: eight}\n"]
    )
    def test_an_assigner_asked_where_another_is_unanswered_covers_it(self, scope):
        """``other`` sets the variable wherever ``w`` was left unasked, so one of
        the two always ran; asked on some other answer, it does not."""
        for gate, flagged in (("w.outcome is None", []), ("start.outcome == 2", ["reader"])):
            issues = _uninitialized_read_issues(
                _item("start"),
                blocks=f"    - id: s\n{scope}      items:\n" + _item("w", _gate("start.outcome == 9") + _code("x = 1")) + _item("w2")
                + "    - id: later\n      items:\n" + _item("other", _gate(gate) + _code("x = 5")) + _item("reader", _gate("x == 1")),
            )
            assert [i["item_id"] for i in issues] == flagged, gate

    @pytest.mark.parametrize(
        ("more", "code"),
        [
            ("", "x = u.outcome + 1"),
            ("", "x = other.outcome + 1"),
            ("", "if u.outcome is None:\n    x = 5"),
            ("            - predicate: \"str(u.outcome) == '1'\"\n", "x = 5"),
        ],
        ids=["blank_answer", "own_blank", "none_tested_branch", "unverified_gate"],
    )
    def test_an_assigner_that_may_not_bind_covers_nothing(self, more, code):
        """``other`` is asked where ``w`` was left unasked, but its codeBlock may
        stop at a blank answer or take no branch, or its gate asks for more than
        the model holds: the read raises."""
        issues = _uninitialized_read_issues(
            _item("start"),
            _item("u"),
            _item("w", _gate("start.outcome == 9") + _code("x = 1")),
            _item("other", '          precondition:\n            - predicate: "w.outcome is None"\n' + more + _code(code)),
            _item("reader", _gate("x == 1")),
        )
        assert [i["item_id"] for i in issues] == ["reader"]

    @pytest.mark.parametrize("kind", ["precondition", "postcondition"])
    @pytest.mark.parametrize(
        ("predicates", "flagged"),
        [
            (["w.outcome is None or x == 1"], []),
            (["start.outcome == 2 or w.outcome is None or x == 1"], []),
            (["w.outcome is not None and x == 1"], []),
            (["w.outcome is None or x == 1", "x != 2"], ["reader"]),
            # A blank ``start`` decides nothing, and the read runs.
            (["start.outcome != 9 or x == 1"], ["reader"]),
        ],
    )
    def test_a_none_test_beside_the_read_guards_it(self, kind, predicates, flagged):
        """``or`` reads on only where ``w`` was found answered, so its codeBlock
        ran; each condition of a list is judged on its own guard."""
        conditions = f"          {kind}:\n" + "".join(f'            - predicate: "{p}"\n              hint: h\n' for p in predicates)
        issues = _uninitialized_read_issues(
            _item("start"), _item("w", _gate("start.outcome == 9") + _code("x = 1")), _item("reader", conditions)
        )
        assert [i["item_id"] for i in issues] == flagged

    _ON_NONE = "if start.outcome is None:\n    x = 5"

    @pytest.mark.parametrize(
        ("code", "later", "init", "flagged"),
        [
            (_ON_NONE, "", "", True),
            (_ON_NONE + "\nelse:\n    x = 6", "", "", False),
            (_ON_NONE + "\nelif start.outcome == 2:\n    x = 6", "", "", True),
            ("if start.outcome is not None:\n    x = 5", "", "", True),
            (_ON_NONE + "\nif start.outcome is not None:\n    x = 6", "", "", False),
            (_ON_NONE, "x = 1", "", False),
            (_ON_NONE, "", "x = 0", False),
            ("x = 2 ** start.outcome", "", "", True),
        ],
        ids=["is_none", "else_sets", "elif_leaves", "is_not_none", "both_tests", "later_assigner", "code_init", "power_of_a_blank"],
    )
    @pytest.mark.parametrize("site", ["precondition", "postcondition", "codeBlock"])
    def test_a_branch_a_none_test_skips_leaves_the_variable_unset(self, site, code, later, init, flagged):
        """The None test and the power are verified, so no ``inexact_condition``
        stands on the reader: it is told that a walk leaves ``x`` unset."""
        reads = _code("y = x") if site == "codeBlock" else f'          {site}:\n            - predicate: "x == 5"\n              hint: h\n'
        issues = _uninitialized_read_issues(
            _item("start"), _item("other", _code(code)), _item("last", _code(later) if later else ""), _item("reader", reads), init=init
        )
        assert [i["item_id"] for i in issues] == (["reader"] if flagged else [])

    @pytest.mark.parametrize(
        ("gate", "flagged"),
        [("start.outcome is None and x == 5", False), ("start.outcome is not None and x == 5", True), ("start.outcome == 2 and x == 5", True)],
    )
    def test_a_read_on_the_branch_of_the_none_test_is_silent(self, gate, flagged):
        issues = _uninitialized_read_issues(_item("start"), _item("other", _code(self._ON_NONE)), _item("reader", _gate(gate)))
        assert [i["item_id"] for i in issues] == (["reader"] if flagged else [])

    def test_a_skipped_item_is_tied_to_its_gate(self):
        """``w`` is unanswered only where it was skipped, and there ``other`` sets ``x``."""
        for gate, flagged in (("start.outcome == 2 and x == 5", []), ("x == 5", ["reader"])):
            issues = _uninitialized_read_issues(
                _item("start"),
                _item("w", _gate("start.outcome == 9")),
                _item("other", _code("if w.outcome is None:\n    x = 5")),
                _item("reader", _gate(gate)),
            )
            assert [i["item_id"] for i in issues] == flagged, gate

    @pytest.mark.parametrize("read", ["2 ** start.outcome > 3 or x == 1", "k == 1 and x == 1"])
    def test_a_condition_verified_by_its_own_new_form_is_judged_too(self, read):
        """``x += 1`` never sets an unset variable; the power, or the variable a
        None test sets, no longer leaves the reading condition out."""
        issues = _uninitialized_read_issues(
            _item("start", _code("x += 1")), _item("other", _code("k = 1 if start.outcome is None else 0")), _item("reader", _gate(read))
        )
        assert "reader" in [i["item_id"] for i in issues]

    _READS = {"precondition": _gate("x == 5"), "postcondition": _check("x == 5"), "codeBlock": _code("y = x")}
    _SET_ON_2 = _item("w", _gate("s.outcome == 2") + _code("x = 1"))

    @pytest.mark.parametrize("site", _READS)
    @pytest.mark.parametrize(
        ("code", "said"),
        [
            ("x = s.outcome + 1", "unset"),
            ("if s.outcome == 2:\n    if s.outcome != 9:\n        x = 5\nif s.outcome == 9:\n    x = 5", "unset"),
            ("for k in range(s.outcome - 2):\n    x = 5", "unchecked"),
            ("x = 4 // s.outcome", "unchecked"),
            ("try:\n    x = s.outcome + 1\nexcept TypeError:\n    k = 1", "unchecked"),
        ],
        ids=["arithmetic", "nested_if", "loop", "floor_division", "try"],
    )
    def test_code_that_may_not_reach_its_assignment_is_said(self, site, code, said):
        """#3199 A: a blank ``s`` stops the block or takes no branch. A form the
        model does not hold claims nothing and says so."""
        items = _item("s"), _item("o", _code(code)), _item("r", self._READS[site])
        assert _says_unset(_main_block(*items), "x") == [("r", said)]
        assert "r" in _name_errors(_main_block(*items))
        assert _says_unset(_main_block(*items, init="x = 0"), "x") == []

    def test_a_loop_that_may_assign_too_is_not_claimed_to_leave_it_unset(self):
        items = _item("s"), _item("o", _code("if s.outcome == 2:\n    x = 1\nfor k in [1]:\n    x = k")), _item("r", _code("y = x"))
        assert _says_unset(_main_block(*items), "x") == [("r", "unchecked")]
        assert _name_errors(_main_block(*items)) == set()

    @pytest.mark.parametrize("target", ["x, k", "[x, *k]"])
    def test_an_unpacking_that_may_assign_too_is_not_claimed_to_leave_it_unset(self, target):
        items = _item("s"), _item("o", _code(f"if s.outcome == 2:\n    x = 1\n{target} = [1, 2]")), _item("r", _code("y = x"))
        assert _says_unset(_main_block(*items), "x") == [("r", "unchecked")]
        assert _name_errors(_main_block(*items)) == set()

    def test_judging_a_read_records_no_gap_of_its_own(self):
        """The verification grade counts the gaps, each by its condition's place."""
        reader = _gate("s.outcome == 2 and str(s.outcome) == '2' and x == 1", "s.outcome != 9")
        items = _item("s"), _item("o", _gate("s.outcome == 2") + _code("x = 1")), _item("r", reader)
        processor = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(_main_block(*items))))
        processor.to_issues()
        gaps = processor.engine.static_builder.coverage_gaps["r"]
        assert [(gap["kind"], gap["condition_idx"]) for gap in gaps] == [("precondition", 0)]

    def test_a_check_that_refuses_the_blank_leaves_nothing_unset(self):
        for check, said in (("s.outcome is not None", []), ("s.outcome != 7", [("r", "unset")])):
            items = _item("s", _check(check)), _item("o", _code("x = s.outcome + 1")), _item("r", _gate("x == 5"))
            assert _says_unset(_main_block(*items), "x") == said
            assert bool(_name_errors(_main_block(*items))) is bool(said)

    def test_a_check_that_may_refuse_the_blank_is_not_claimed_either_way(self):
        """The check is outside the grammar, so whether ``s`` can be blank is unknown."""
        check = _check("s.outcome is not None and str(s.outcome) != '7'")
        items = _item("s", check), _item("o", _code("x = s.outcome + 1")), _item("r", _gate("x == 5"))
        assert _says_unset(_main_block(*items), "x") == [("r", "unchecked")]
        assert _name_errors(_main_block(*items)) == set()

    @pytest.mark.parametrize(
        "gate",
        [
            "w.outcome is not None or x == 1",
            "str(s.outcome) == '9' and x == 1",
            "(w.outcome is None and s.outcome == 2) or x == 1",
            "x == 1 if w.outcome is None else s.outcome == 9",
            "not (w.outcome is None and x == 1)",
            "r.outcome is None and x == 1",
        ],
    )
    def test_a_gate_that_is_not_verified_names_the_variable_it_reads(self, gate):
        """#3199 B: one sentence in the finding that says the gate was left out."""
        items = _item("s"), self._SET_ON_2, _item("r", _gate(gate))
        assert _says_unset(_main_block(*items), "x") == [("r", "unchecked")]
        issues = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(_main_block(*items)))).to_issues()
        assert [i["type"] for i in issues if i["item_id"] == "r"] == ["skipped_condition"]
        assert "r" in _name_errors(_main_block(*items))
        assert _says_unset(_main_block(*items, init="x = 0"), "x") == []

    def test_a_read_its_own_gate_protects_stays_silent(self):
        items = _item("s"), self._SET_ON_2, _item("r", _gate("s.outcome == 2 and x == 1"))
        assert _says_unset(_main_block(*items), "x") == []
        assert _name_errors(_main_block(*items)) == set()

    @pytest.mark.parametrize("gate", [("s.outcome == 2 and x == 1",), ("s.outcome == 2", "x == 1")])
    def test_a_later_store_into_an_answer_does_not_open_the_gate(self, gate):
        """The walk may ask ``r`` after ``t``, where what guards the read holds as well."""
        items = _item("s"), self._SET_ON_2, _item("r", _gate(*gate)), _item("t", _code("u.outcome = 2")), _item("u")
        assert _says_unset(_main_block(*items), "x") == []
        assert _name_errors(_main_block(*items)) == set()

    @pytest.mark.parametrize(
        ("sets", "opens", "said"),
        [
            (_SET_ON_2, "s.outcome == 2", []),
            (_SET_ON_2, "s.outcome == 9", [("r", "unset")]),
            (_item("w", _code("x = s.outcome + 1")), "s.outcome is not None", []),
            (_item("w", _code("x = s.outcome + 1")), "w.outcome == 2", [("r", "unset")]),
        ],
    )
    def test_a_reader_asked_after_a_later_item_is_judged_in_that_state(self, sets, opens, said):
        """``k`` opens ``r``'s gate, so the walk asks ``r`` after it."""
        gate = _gate("v == 2", opens, "x == 1") + _code("v += 10")
        items = _item("s", _code("v += 1")), sets, _item("r", gate), _item("k", _gate("v < 9") + _code("v += 1"))
        assert _says_unset(_main_block(*items, init="v = 0"), "x") == said
        assert ("r" in _name_errors(_main_block(*items, init="v = 0"))) is bool(said)

    def test_a_read_on_the_branch_that_sets_the_variable_is_silent(self):
        branch = "if s.outcome == 2:\n    "
        for read, said in ((branch + "y = x", []), ("y = x", [("r", "unset")])):
            items = _item("s", _code(branch + "x = 1")), _item("r", _code(read))
            assert _says_unset(_main_block(*items), "x") == said
            assert bool(_name_errors(_main_block(*items))) is bool(said)

    @pytest.mark.parametrize(("first", "said"), [("s.outcome is not None", []), ("r.outcome is not None", [("r", "unset")])])
    def test_a_check_that_refused_keeps_a_later_one_from_reading(self, first, said):
        checks = f'          postcondition:\n            - predicate: "{first}"\n            - predicate: "x == 3"\n'
        items = _item("s", _code("x = s.outcome + 1")), _item("r", checks)
        assert _says_unset(_main_block(*items), "x") == said
        assert bool(_name_errors(_main_block(*items))) is bool(said)

    def test_an_item_code_answered_first_sets_nothing(self):
        """``w`` is never asked, so its codeBlock never runs and the Roster asks nobody."""
        roster = "    - id: team\n      kind: Roster\n      title: T\n      iterateOver: x\n      labels: {1: a, 2: b}\n      items:\n" + _item("p")
        for first, said in (("w.outcome = 2", [("team", "unset")]), ("k = 2", [])):
            qml = _main_block(_item("c", _code(first)), _item("w", _code("x = 1"))) + roster
            assert _says_unset(qml, "x") == said
            assert bool(_name_errors(qml, (2,))) is bool(said)

    @pytest.mark.parametrize("site", _READS)
    def test_an_assigner_behind_an_unverified_gate_is_said_at_the_reader(self, site):
        """#3199 C: the reader has no other finding, so it gets one of its own."""
        items = _item("s"), _item("o", _gate("str(s.outcome) == '2'") + _code("x = 5")), _item("r", self._READS[site])
        assert _says_unset(_main_block(*items), "x") == [("r", "unchecked")]
        assert "r" in _name_errors(_main_block(*items))
        assert _says_unset(_main_block(*items, init="x = 0"), "x") == []

    @pytest.mark.parametrize(
        ("code", "said"),
        [
            ("if s.outcome is not None:\n    y = x", []),
            ("if s.outcome == 9:\n    y = x", []),
            ("if s.outcome is None:\n    y = x", [("r", "unset")]),
            # Whether Python reaches the read is not followed inside a ternary.
            ("y = x if s.outcome is not None else 0", [("r", "unchecked")]),
        ],
    )
    def test_a_codeblock_reads_only_on_the_branch_it_takes(self, code, said):
        items = _item("s"), _item("o", _code("x = s.outcome + 1")), _item("r", _code(code))
        assert _says_unset(_main_block(*items), "x") == said
        assert ("r" in _name_errors(_main_block(*items))) is (("r", "unset") in said)

    @pytest.mark.parametrize(
        "reader",
        [
            _gate("c.outcome == 2 and x == 5"),
            _gate("c.outcome == 2") + _code("y = x"),
            # The blank that leaves ``x`` unset stops this block before the read.
            _code("z = s.outcome + 1\ny = x"),
        ],
        ids=["gate", "codeBlock", "stopped_before_the_read"],
    )
    def test_a_read_no_walk_reaches_unset_is_silent(self, reader):
        """``c`` is asked only where ``s`` was answered, which its own gate says."""
        items = _item("s"), _item("o", _code("x = s.outcome + 1")), _item("c", _gate("s.outcome is not None")), _item("r", reader)
        assert _says_unset(_main_block(*items), "x") == []
        assert _name_errors(_main_block(*items)) == set()

    @pytest.mark.parametrize(
        "items",
        [
            (_item("a", _gate("s.outcome == 2") + _code("k = 1")), _item("o", _gate("s.outcome == 2") + _code("x = k")), _item("r", _gate("s.outcome == 2 and x == 1"))),
            (_item("o", _code("if s.outcome == 2:\n    j = s.outcome + 1\nx = 1")), _item("r", _gate("x == 1"))),
        ],
        ids=["a_variable_that_may_be_unset", "a_raise_on_a_branch"],
    )
    def test_a_raise_the_model_only_bounds_is_not_claimed(self, items):
        """No walk stops the block, but the model holds only what may cause it."""
        qml = _main_block(_item("s"), *items)
        assert _says_unset(qml, "x") == [("r", "unchecked")]
        assert _name_errors(qml) == set()

    @pytest.mark.parametrize(
        ("code", "said"),
        [
            ("m = 2 ** n.outcome - 1", []),
            ("if n.outcome is not None:\n    m = 3", [("team", "unset")]),
            ("for k in range(n.outcome):\n    m = 3", [("team", "unchecked")]),
        ],
        ids=["guide_form", "branch", "loop"],
    )
    def test_a_roster_mask_a_branch_leaves_unset_is_said(self, code, said):
        """#3199 E: the Roster asks nobody then. The guide's own form stops at a
        blank count, which its codeBlock records, and gets no warning."""
        count = _item("n", _code(code)).replace(
            "control: Radio\n            labels:\n              2: Low\n              9: High", "control: Editbox\n            min: 0\n            max: 3"
        )
        roster = "    - id: team\n      kind: Roster\n      title: T\n      iterateOver: m\n      labels: {1: a, 2: b, 4: c}\n      items:\n" + _item("p")
        assert _says_unset(_main_block(count) + roster, "m") == said
        assert _name_errors(_main_block(count) + roster, (2, None)) == {"p"}
        assert _says_unset(_main_block(count, init="m = 0") + roster, "m") == []

    def test_a_roster_mask_both_branches_set_names_the_missing_answer(self):
        """``None > 5`` raises, so only a blank leaves ``m`` unset: neither a gate nor a branch does."""
        roster = "    - id: team\n      kind: Roster\n      title: T\n      iterateOver: m\n      labels: {1: a, 2: b}\n      items:\n" + _item("p")
        code = _code("if n.outcome > 5:\n    m = 3\nelse:\n    m = 1")
        [finding] = _uninitialized_read_issues(_item("n", code), blocks=roster)
        assert finding["item_id"] == "team" and "stopped at a missing answer" in finding["message"]
        assert _uninitialized_read_issues(_item("n", _check("n.outcome is not None") + code), blocks=roster) == []

    def test_the_finding_is_a_warning(self):
        finding = _uninitialized_read_issues(
            _item("q_b", _code("if q_b.outcome > 5:\n    risk = 1")), _item("q_c", _gate("risk == 1"))
        )[0]
        assert finding["severity"] == "warning"
        assert "codeInit" in finding["suggestion"]


def _late_read_issues(*items: str, init: str = "") -> list[dict]:
    """Every ``code_reads_later`` issue the questionnaire yields (one ``main`` block)."""
    qml = (
        "questionnaire:\n  title: t\n"
        + (f'  codeInit: "{init}"\n' if init else "")
        + "  blocks:\n    - id: main\n      items:\n"
        + "".join(items)
    )
    processor = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(qml)))
    return [i for i in processor.to_issues() if i["type"] == "code_reads_later"]


@pytest.mark.integration
class TestLateCodeReadLint:
    """A codeBlock the asking order runs before the item that answers or binds
    what it reads: a warning naming the reader, the read and the supplier."""

    def test_a_read_of_a_later_answer_is_a_warning_naming_reader_read_and_supplier(self):
        [finding] = _late_read_issues(_item("q", _code("total = w.outcome + 1")), _item("w"))
        assert (finding["item_id"], finding["severity"]) == ("q", "warning")
        assert "the answer of 'w'" in finding["message"] and "codeBlock of item 'q'" in finding["message"]
        assert "proposed order" in finding["suggestion"]

    def test_a_conditioned_binder_stays_in_place_and_points_at_the_proposed_order(self):
        [finding] = _late_read_issues(
            _item("q", _code("total = w.outcome + 1")),
            _item("w"),
            _item("r", _gate("total > 3")),
            init="total = 0",
        )
        assert "conditions of 'r'" in finding["message"]
        assert "as the proposed order does" in finding["suggestion"]

    def test_a_conditioned_binder_no_order_can_honour_is_a_warning_and_no_cycle(self):
        # ``w``'s gate reads ``total``, which ``q`` computes from ``w``'s answer.
        qml = (
            'questionnaire:\n  title: t\n  codeInit: "total = 0"\n  blocks:\n    - id: main\n      items:\n'
            + _item("q", _code("total = w.outcome + 1"))
            + _item("w", _gate("total > 3"))
        )
        issues = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(qml))).to_issues()
        [finding] = [i for i in issues if i["type"] == "code_reads_later"]
        assert finding["severity"] == "warning" and "conditions of 'w'" in finding["message"]
        assert "would close a dependency cycle" in finding["suggestion"]
        assert "dependency_cycle" not in [i["type"] for i in issues]

    def test_a_read_that_cannot_move_says_so(self):
        [finding] = _late_read_issues(_item("q", _code("total = w.outcome + 1")), _item("w", _gate("q.outcome == 2")))
        assert "would close a dependency cycle" in finding["suggestion"]

    def test_a_read_left_early_names_its_real_reason_not_a_cycle(self):
        # ``a`` sets the ``z`` that ``y`` reads, so asking ``b`` before ``a``
        # would carry ``a`` past ``y``; no cycle is involved. ``b`` stands
        # after the ``d`` its gate reads, so no file-order conflict moves it.
        findings = _late_read_issues(
            _item("a", _code("z = 1\nflag = b.outcome")),
            _item("y", _code("v = z\nt = d.outcome")),
            _item("d"),
            _item("b", _gate("d.outcome == 2")),
            _item("r", _gate("flag == 2")),
            init="flag = 0",
        )
        [finding] = [f for f in findings if f["item_id"] == "a"]
        assert "share a variable or an answer" in finding["message"] + finding["suggestion"]
        assert "cycle" not in finding["message"] + finding["suggestion"]
        [other] = [f for f in findings if f["item_id"] == "y"]
        assert "plain assignments of answers and constants" in other["suggestion"]

    def test_a_read_uninitialized_read_reports_is_left_to_it(self):
        items = (_item("r", _code("y = x + 1")), _item("b", _code("if b.outcome > 5:\n    x = 1")))
        assert _late_read_issues(*items) == []
        assert ("r", "x") in _uninitialized_reads(*items)
        assert [i["item_id"] for i in _late_read_issues(*items, init="x = 0")] == ["r"]

    def test_the_block_counter_and_code_free_questionnaires_yield_none(self):
        counter = _processor("b390/1891-block-counter.qml")
        assert "code_reads_later" not in [i["type"] for i in counter.to_issues()]
        assert _late_read_issues(_item("a"), _item("b", _gate("a.outcome == 2"))) == []


@pytest.mark.integration
class TestFileOrderConflict:
    """An item written before what its conditions read is a blocking
    ``file_order_conflict`` naming the reader, the read and the later
    supplier, with the proposed order that clears it."""

    def test_a_condition_reading_a_later_answer_blocks_and_carries_the_proposed_order(self):
        qml = _main_block(_item("q2", _gate("q5.outcome == 2")), _item("q3"), _item("q5"))
        processor = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(qml)))
        [finding] = [i for i in processor.to_issues() if i["type"] == "file_order_conflict"]
        assert (finding["item_id"], finding["severity"]) == ("q2", "error")
        assert "the answer of 'q5'" in finding["message"] and "'q5'" in finding["suggestion"]
        assert finding["suggestion"].endswith("clears every such conflict: …, q5, q2.")
        assert processor.get_proposed_order().advice == ["q3", "q5", "q2"]
        gate = evaluate_publish_gate_content(qml)
        assert [i["type"] for i in gate.errors] == ["file_order_conflict"]

    def test_a_later_writer_of_a_variable_names_the_variable_and_its_writer(self):
        [finding] = [i for i in _processor("b390/1989-later-writer-asked-first.qml").to_issues() if i["type"] == "file_order_conflict"]
        assert finding["item_id"] == "q"
        assert "variable 'x'" in finding["message"] and "'t'" in finding["message"]

    def test_a_codeblock_read_of_a_later_answer_stays_a_warning_and_passes_the_gate(self):
        qml = _main_block(_item("q", _code("total = w.outcome + 1")), _item("w"))
        result = evaluate_publish_gate_content(qml)
        assert result.ok
        assert [i["type"] for i in result.issues if i["type"] in ("code_reads_later", "file_order_conflict")] == [
            "code_reads_later"
        ]

    def test_the_block_counter_and_a_cycle_yield_none(self):
        assert "file_order_conflict" not in [i["type"] for i in _processor("b390/1891-block-counter.qml").to_issues()]
        cyclic = [i["type"] for i in _processor("defect_cycle.qml").to_issues()]
        assert "dependency_cycle" in cyclic and "file_order_conflict" not in cyclic

    def test_a_value_computed_from_a_later_answer_names_the_item_that_sets_it(self):
        # ``k`` reads ``x``, which ``r`` sets from ``s``'s later answer: ``r``
        # sets it, ``s`` only feeds it.
        qml = _main_block(
            _item("r", _code("x = s.outcome")), _item("k", _gate("x == 2")), _item("s"), init="x = 0"
        )
        processor = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(qml)))
        [finding] = [i for i in processor.to_issues() if i["type"] == "file_order_conflict"]
        assert finding["item_id"] == "k"
        assert "'s' answers or sets it" not in finding["message"]
        assert "'r'" in finding["message"] and "'s'" in finding["message"]

    def test_a_store_into_an_unknown_item_does_not_crash_the_check(self):
        qml = _main_block(_item("q", _code("missing.outcome += 2")), _item("w"))
        issues = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(qml))).to_issues()
        assert "validation_incomplete" not in [i["type"] for i in issues]

    def test_a_failing_proposal_is_validation_incomplete_not_a_crash(self):
        qml = _main_block(_item("q", _code("total = w.outcome + 1")), _item("w"))
        processor = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(qml)))
        with patch("askalot_qml.core.validation_processor.proposed_order", side_effect=RuntimeError("boom")):
            issues = processor.to_issues()
            assert processor.get_proposed_order().advice is None
        assert [i["type"] for i in issues if i["severity"] == "error"] == ["validation_incomplete"]

    def test_a_failing_conflict_check_is_validation_incomplete_not_silence(self):
        qml = _main_block(_item("q2", _gate("q5.outcome == 2")), _item("q5"))
        with patch("askalot_qml.core.qml_topology.file_order_conflicts", side_effect=RuntimeError("boom")):
            processor = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(qml)))
            issues = processor.to_issues()
        # The builder fails closed too: an unchecked order withholds every verdict.
        assert processor.engine.static_builder.solver_budget.withheld_reason == WITHHELD_ORDER_UNCHECKED
        assert "file_order_conflict" not in [i["type"] for i in issues]
        [incomplete] = [i for i in issues if i["type"] == "validation_incomplete"]
        assert incomplete["severity"] == "error"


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

    def test_a_variable_shown_in_displayed_text_is_read(self):
        """``months`` is read by no condition and no codeBlock, only by a
        ``{{…}}`` in a title: the respondent reads it, so it is not write-only."""
        qml = """
qmlVersion: "2.10"
questionnaire:
  title: Shown only
  blocks:
    - id: b
      items:
        - id: q_age
          kind: Question
          title: How old are you?
          input: {control: Editbox, min: 0, max: 120}
          codeBlock: |
            months = q_age.outcome * 12
        - id: q_ok
          kind: Question
          title: "That is {{months}} months. Right?"
          input: {control: Radio, labels: {1: "Yes", 2: "No"}}
"""
        issues = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(qml))).to_issues()
        assert [i for i in issues if i["type"] == "write_only_variable"] == []

    @pytest.mark.parametrize("fixture", ["roster_household_showcase.qml", "roster_numeric.qml"])
    def test_a_roster_counted_by_a_power_has_no_finding(self, fixture):
        """#3090: the showcase the guide and the story draw from, its mask
        ``2 ** n - 1`` read off the answer, and the guide's own example, the
        same mask in a variable a codeBlock sets."""
        assert _processor(fixture).to_issues() == []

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

    def test_the_notice_names_the_language_and_what_did_not_run(self):
        _, issues = self._issues("it")
        [notice] = [i for i in issues if i["type"] == "language_not_judged"]
        assert notice["message"] == (
            "The questionnaire is written in Italian (it), which the word-based checks cannot read: "
            "comment_titled_as_question (its wording arm; a '?' in a Comment title is still checked) "
            "and combinable_none_option were not run."
        )

    @pytest.mark.parametrize(
        ("language", "named"),
        [("pt-BR", "Portuguese (Brazil) (pt-BR)"), ("zh-Hant", "Chinese (Traditional) (zh-Hant)"), ("qaa", "QAA (qaa)")],
    )
    def test_a_language_is_named_in_english_or_by_its_code(self, language, named):
        _, issues = self._issues(language)
        [notice] = [i for i in issues if i["type"] == "language_not_judged"]
        assert notice["message"].startswith(f"The questionnaire is written in {named}, which")

    @pytest.mark.parametrize("language", [None, "en", "de"])
    def test_a_judged_language_or_none_keeps_the_word_lists(self, language):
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
    other judged language are one instrument in several languages. Z3 never
    sees text, so its side holds by construction; the advisory lints read
    titles and labels, so they hold only while every judged language has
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
        """A language added to JUDGED_LANGUAGES without its twin fixture fails
        here, rather than leaving its lint coverage unproven."""
        missing = [
            code
            for code in sorted(JUDGED_LANGUAGES)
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

    @pytest.mark.parametrize("language", sorted(JUDGED_LANGUAGES))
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
        ("label", "language", "denies"),
        [
            ("No lo necesito", "es", False),
            ("No tuve tiempo suficiente", "es", False),
            ("No", "es", True),
            ("No, ninguno", "es", True),
            ("Ninguno de estos", "es", True),
            ("Nada", "es", True),
            ("No vehicle", "en", True),
            ("No vehicle", None, True),
        ],
    )
    def test_a_spanish_sentence_opening_with_no_is_not_a_none_option(self, label, language, denies):
        """Spanish "No" before a word opens a sentence, so a questionnaire known
        to be Spanish does not read a reason such as "No lo necesito" as "none"."""
        assert _denies_every_other_option(label, language) is denies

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
            ("Inscrivez votre nom.", True),
            ("Inscrivez-vous aux webinaires.", False),
            ("Veuillez vous inscrire ici.", False),
            ("Tragen Sie sich hier für das Webinar ein.", False),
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

    def test_a_question_mark_inside_an_expression_asks_nothing(self):
        """An expression in a Comment title is masked before the lint reads
        it: ``{{q.outcome or "?"}}`` is code, not a question; a '?' in the
        author's own wording around it still warns."""
        def comment(item_id: str, title: str) -> dict[str, Any]:
            return {"id": item_id, "kind": "Comment", "title": title}

        raw = {
            "questionnaire": {
                "title": "T",
                "blocks": [
                    {
                        "id": "b",
                        "items": [
                            {"id": "q", "kind": "Question", "title": "Name", "input": {"control": "Textarea"}},
                            comment("c_masked", 'Thank you, {{q.outcome or "?"}}.'),
                            comment("c_asks", 'Is {{q.outcome or "it"}} right?'),
                        ],
                    }
                ],
            }
        }
        state = QMLState(QMLLoader(schema_path=None).load_from_string(_dump_yaml(raw)))
        flagged = {
            i["item_id"] for i in ValidationProcessor(state).to_issues() if i["type"] == "comment_titled_as_question"
        }
        assert flagged == {"c_asks"}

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

    @pytest.mark.parametrize(
        ("change", "reason"),
        [
            ({}, None),
            ({"labels": {1: "A", 2: "B", 4: "C", 8: "D", 16: "E"}}, "without the label keys 16"),
            ({"subjectFrom": "q_consent"}, "outside any Roster"),
            ({"subjectFrom": "q_nowhere"}, "names no item"),
        ],
        ids=["same-people", "more-people", "not-a-roster-item", "missing"],
    )
    def test_a_subject_from_an_earlier_roster_needs_all_its_label_keys(self, change, reason):
        """#2859: the labour Roster takes the names the demographics Roster asked."""
        raw = yaml.safe_load((FIXTURES_DIR / "roster_household_labour.qml").read_text())
        labour = next(b for b in raw["questionnaire"]["blocks"] if b["id"] == "member_labour")
        labour.update(change)
        assert self._subject_warning(raw, "member_labour", reason)

    def test_a_subject_from_a_later_roster_warns(self):
        raw = yaml.safe_load((FIXTURES_DIR / "roster_household_labour.qml").read_text())
        first = next(b for b in raw["questionnaire"]["blocks"] if b["id"] == "member_demographics")
        first["subjectFrom"] = "q_activity_status"
        assert self._subject_warning(raw, "member_demographics", "a Roster asked later")

    @staticmethod
    def _subject_warning(raw, block_id, reason):
        """Whether ``to_issues`` warns about *block_id*'s subject for *reason* (``None``: not at all)."""
        state = QMLState(QMLLoader(schema_path=None).load_from_string(_dump_yaml(raw)))
        messages = [
            i["message"]
            for i in ValidationProcessor(state).to_issues()
            if i["type"] == "roster_subject_not_answerable" and i["item_id"] == block_id
        ]
        return messages == [] if reason is None else len(messages) == 1 and reason in messages[0]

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
        assert _admitted_outcomes(_tree(predicate), "q", values) == expected

    def test_a_reference_hidden_behind_a_short_circuit_is_still_relational(self):
        """Locality is structural: 'or (False and other.outcome == 1)' never
        evaluates the foreign read, but the rule still names another item."""
        predicate = "q.outcome == 1 or (False and other.outcome == 1)"
        assert _admitted_outcomes(_tree(predicate), "q", [1, 2]) is None

    def test_an_evaluation_error_is_silence_not_an_exception(self):
        """to_issues feeds the publish gate, which turns an exception into a
        blocking validation_error — an advisory lint must never refuse a publish."""
        assert _admitted_outcomes(_tree('("%" % q.outcome) == "x"'), "q", [1, 2]) is None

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

    def test_each_cell_read_by_a_negative_index_keeps_its_own_name(self):
        """A bound on one cell read from the end does not silence the
        ordering of another: each negative index names its own cell."""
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
        items += _gated("q_next", "precondition", "m.outcome[0][-2] <= 5 and m.outcome[0][-1] >= 4")
        (issue,) = _scale_issues(items)
        assert "'m.outcome[0][-1]' with '>='" in issue["message"]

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
    comparing it with whole numbers is decided, since no text equals a
    number (#2241), and the rest of the condition still lowers, so a
    contradiction on a coded answer is still an error. A comparison of the
    text with text is outside the verified grammar: one skipped condition,
    and no second warning. WARNING (not error) so stored files that already
    do this still save. Built from inline states — no parity fixture uses a
    Textarea outcome in logic.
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

    def test_a_check_on_the_textareas_own_text_is_skipped_not_an_error(self):
        """``q_comment.outcome != ""`` on the Textarea itself ("please type in an
        answer", #2241) compares text with text: outside the verified
        grammar, so it is one skipped condition, never an error."""
        state = self._state({})
        state.get_item("q_comment")["postcondition"] = [{"predicate": 'q_comment.outcome != ""'}]
        issues = ValidationProcessor(state).to_issues()

        assert [i for i in issues if i["severity"] == "error"] == [], issues
        assert [i["type"] for i in issues if i["item_id"] == "q_comment"] == ["skipped_condition"]

    def test_a_gate_on_textarea_text_is_not_proven_unreachable(self):
        """A precondition comparing the text to a literal holds for that text, so
        the item it gates is not proven unreachable (#2241): a text comparison
        is outside the verified condition grammar, left out whole and reported
        once, as a skipped condition."""
        state = self._state({"precondition": [{"predicate": 'q_comment.outcome == "yes"'}]})
        issues = ValidationProcessor(state).to_issues()

        assert [i for i in issues if i["severity"] == "error"] == [], issues
        assert [i["type"] for i in issues if i["item_id"] == "q_follow"] == ["skipped_condition"]

    def test_a_contradiction_beside_a_textarea_is_still_an_error(self):
        """An infeasible check on a coded answer stays an error in a questionnaire
        that also reads free text: only the text check is left out."""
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

    def test_membership_in_an_empty_list_is_decided(self):
        """Nothing is in ``[]``."""
        assert self._own_check("t.outcome in []") == "INFEASIBLE"
        assert self._own_check("t.outcome not in []") == "TAUTOLOGICAL"


@pytest.mark.integration
class TestTextCodeWrites:
    """Text that a codeBlock or codeInit writes has no Int in the model.

    A variable version that may hold text is no verified whole number and
    carries the construct ("a text value") into what is computed from it: a
    condition reading it is left out whole, with an ``inexact_condition``
    naming it, so a postcondition an ordering on it waives at runtime is
    never claimed INFEASIBLE. An answer a store may leave text in is
    unverified as a whole, every cell of a matrix with it, and so is one an
    alias of its item may write. A comparison of text in a
    condition is outside the verified grammar
    (``test_unverified_constructs.py``). The counterexamples the soundness
    fuzzer found are checked against every walk of the runtime (``unsound``).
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
            "title": "text-writes",
            "blocks": [{"id": "b1", "kind": "Group", "title": "B"}],
            "items": [q, gated],
        }
        if init is not None:
            doc["codeInit"] = init
        return doc

    def _issues(self, control: dict[str, Any], predicate: str, code: str | None = None, init: str | None = None):
        processor = ValidationProcessor(QMLState(self._qml(control, predicate, code, init)))
        return processor, processor.to_issues()

    @staticmethod
    def _radio(*codes: int) -> dict[str, Any]:
        return {"control": "Radio", "labels": {code: f"Option {code}" for code in codes}}

    @staticmethod
    def _items(*specs: dict[str, Any], init: str | None = None) -> QMLState:
        """A one-block questionnaire of ``specs`` (each ``{"id", "input", ...}``)."""
        return QMLState(TestTextCodeWrites._doc(*specs, init=init))

    @staticmethod
    def _doc(*specs: dict[str, Any], init: str | None = None) -> dict[str, Any]:
        """The document ``_items`` wraps."""
        doc: dict[str, Any] = {
            "title": "text-writes",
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

    @pytest.mark.parametrize(
        "code",
        ['x = "a"', 'x = "a" - 1', 'x = "a" * 2', 'x = -"a"', 'x = "a" if q.outcome == 1 else 5', 'x -= "a"'],
    )
    def test_a_text_write_leaves_the_variable_unverified_and_says_so(self, code):
        """After ``x = 5`` in codeInit a text write (or arithmetic on text,
        which raises or builds text, #2048) leaves no number in ``x``: the
        gate ``x == 5`` is reachable, and its warning names the text value."""
        processor, issues = self._issues(self._radio(1, 2), "x == 5", code, init="x = 5")
        inexact = [i for i in issues if i["item_id"] == "g" and i["type"] == "inexact_condition"]

        assert processor.get_item_classifications()["g"]["precondition"]["status"] == "CONDITIONAL"
        assert len(inexact) == 1 and "a text value" in inexact[0]["message"], issues

    @pytest.mark.parametrize(
        ("init", "code", "check"),
        [
            ('w = 0', 'w = "a"', "w < 0 and w > 0"),
            ('w = 0', 'w = sorted(["a", "b"])[0]', "w < 0 and w > 0"),
        ],
    )
    def test_an_ordering_of_what_may_hold_text_is_never_infeasible(self, init, code, check):
        """An ordering of a variable that may hold text raises in Python, and a
        postcondition that raises is waived: no number stands for the text,
        so the check is never proven INFEASIBLE (fuzzer seeds 1324, 1650)."""
        entry, findings = self._judged(
            {"id": "q", "input": self._radio(1, 2), "codeBlock": code},
            {"id": "g", "input": self._radio(1, 2), "postcondition": [{"predicate": check}]},
            init=init,
        )

        assert entry["postcondition"]["invariant"] != "INFEASIBLE"
        assert "infeasible_postcondition" not in findings

    def test_a_variable_compared_with_one_that_may_hold_text_is_not_decided(self):
        """``mode == y`` with ``mode = "1"`` and ``y = str(q.outcome)``: ``y`` may
        be ``"1"``, so the gate is reachable, and the warning says it reads
        values the model does not hold."""
        entry, findings = self._judged(
            {"id": "q", "input": self._radio(1, 2), "codeBlock": "y = str(q.outcome)"},
            {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": "mode == y"}]},
            init='mode = "1"\ny = 0',
        )

        assert entry["precondition"]["status"] == "CONDITIONAL"
        assert "inexact_condition" in findings

    def test_a_variable_written_text_then_a_number_reaches_any_number(self):
        """``mode`` holds text from codeInit and then a number from an answer
        with no lower bound; ``r.outcome * 1000`` reaches any multiple of 1000
        down to -9000. A number in ``mode`` equal to it is a real walk, so the
        gate is reachable."""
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

    @pytest.mark.parametrize(
        ("code", "predicate"),
        [
            ('q.outcome = ""', "not q.outcome"),
            ('q.outcome = "x"', "q.outcome != 1 and q.outcome != 2"),
        ],
    )
    def test_text_stored_into_an_answer_leaves_it_unverified(self, code, predicate):
        """Once a codeBlock stores text into a coded answer, the answer is no
        verified number: a number comparison or truth test on it is not
        decided from the answer's domain."""
        processor, issues = self._issues(self._radio(1, 2), predicate, code)

        assert processor.get_item_classifications()["g"]["precondition"]["status"] == "CONDITIONAL"
        assert [i for i in issues if i["severity"] == "error"] == [], issues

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
        """A finding names items, variables, constructs and condition kinds;
        the text of a literal is the author's data and never appears."""
        _, issues = self._issues(self._radio(1, 2), predicate, code)

        assert issues
        for issue in issues:
            text = issue["message"] + (issue["suggestion"] or "")
            assert "zebra" not in text and "walrusnote" not in text, issue

    @pytest.mark.parametrize("store", ['q.outcome = "x"', "x = q\nx.outcome = 1"])
    @pytest.mark.parametrize("predicate", ["q.outcome == 5 and q.outcome == 3", "q.outcome > 9"])
    def test_a_condition_on_an_answer_a_store_leaves_unverified_claims_nothing(self, store, predicate):
        """Once a store may put text into an answer, or an alias of its item
        may write it, no number stands for the answer: a condition reading it
        is left out whole and reported, a contradiction on it and a bound
        outside its domain included."""
        processor = ValidationProcessor(
            self._items(
                {"id": "q", "input": {"control": "Editbox", "min": 0, "max": 9}},
                {"id": "p", "input": self._radio(1, 2), "codeBlock": store},
                {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": predicate}]},
            )
        )
        findings = [i for i in processor.to_issues() if i["item_id"] == "g"]

        assert processor.get_item_classifications()["g"]["precondition"]["status"] == "CONDITIONAL"
        assert [i["type"] for i in findings] == ["inexact_condition"]
        assert "'q.outcome'" in findings[0]["message"]

    def test_an_answer_text_is_stored_into_reads_alike_in_code_and_conditions(self):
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

    def test_a_fault_while_lowering_a_condition_is_reported(self):
        """A condition whose lowering fails is a skipped condition, never one
        that is dropped silently."""
        with patch.object(StaticBuilder, "_lower_kleene", side_effect=RuntimeError("fault")):
            _, issues = self._issues(self._radio(1, 2), "q.outcome == 1")

        assert "skipped_condition" in [i["type"] for i in issues if i["item_id"] == "g"]

    @pytest.mark.parametrize(
        ("stored", "unreached_status", "unreached_findings"),
        [
            ("m.outcome[1][0] + 0", "NEVER", ["unreachable_item"]),
            ("None", "CONDITIONAL", ["inexact_condition"]),
            ('"x"', "CONDITIONAL", ["inexact_condition"]),
        ],
    )
    def test_each_matrix_cell_a_store_reaches_is_its_own_value(self, stored, unreached_status, unreached_findings):
        """A store into one cell frees that cell only: two cells are two
        values (``m.outcome[0][0] == 1 and m.outcome[1][0] == 2`` is
        reachable), and a cell no store reaches keeps its domain (``== 7`` is
        NEVER). A store of ``None`` or of text is outside the code grammar
        and leaves the whole answer unverified, the cell it does not reach
        included: a condition on it claims nothing."""
        both = self._items(
            self._matrix(f"m.outcome[0][0] = {stored}"),
            {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": "m.outcome[0][0] == 1 and m.outcome[1][0] == 2"}]},
        )
        unreached = self._items(
            self._matrix(f"m.outcome[0][0] = {stored}"),
            {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": "m.outcome[1][0] == 7"}]},
        )
        processor = ValidationProcessor(both)

        assert processor.get_item_classifications()["g"]["precondition"]["status"] == "CONDITIONAL"
        assert "unreachable_item" not in [i["type"] for i in processor.to_issues()]
        processor = ValidationProcessor(unreached)
        assert processor.get_item_classifications()["g"]["precondition"]["status"] == unreached_status
        assert [i["type"] for i in processor.to_issues() if i["item_id"] == "g"] == unreached_findings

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

    def test_storing_none_into_an_answer_leaves_it_unverified(self):
        """``q.outcome = None`` is outside the code grammar: a gate on
        ``q.outcome`` is left out and reported, and claims no NEVER."""
        state = self._items(
            {"id": "q", "input": self._radio(1, 2), "codeBlock": "if q.outcome == 2:\n    q.outcome = None"},
            {"id": "g", "input": self._radio(1, 2), "precondition": [{"predicate": "q.outcome == 5"}]},
        )
        processor = ValidationProcessor(state)

        assert processor.get_item_classifications()["g"]["precondition"]["status"] == "CONDITIONAL"
        assert [i["type"] for i in processor.to_issues() if i["item_id"] == "g"] == ["inexact_condition"]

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
        doc = TestTextCodeWrites._doc(*specs)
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
        """``q.outcome = [1, 2]`` on a Range is outside the code grammar: its
        own ``q.outcome.low == 5`` reads the submitted pair (not INFEASIBLE),
        and a later gate on the answer is left out and reported, whatever it
        compares the end with."""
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
        for reader in ("r", "s"):
            assert classes[reader]["precondition"]["status"] == "CONDITIONAL"
            assert [i["type"] for i in issues if i["item_id"] == reader] == ["inexact_condition"]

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
        state = QMLState(TestTextCodeWrites._doc(*specs))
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

        state = QMLState(TestTextCodeWrites._doc(*specs))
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
            {"id": "a", "input": self._RADIO, "codeBlock": "if 1 == 1:\n    c.outcome = 1\n    x = m.outcome[1][0]"},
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
            doc = TestTextCodeWrites._doc(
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
        doc = TestTextCodeWrites._doc(*specs, init=init)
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
        state = QMLState(TestTextCodeWrites._doc(*specs))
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

    _TEXT = {"control": "Textarea"}

    def _answered(self, specs, answers, init=None):
        """The state after ``answers`` (item, value) were submitted in the order
        given and every one was accepted, else ``None``."""
        from askalot_qml.core.flow_processor import FlowProcessor
        from askalot_qml.models.qml_state import SOURCE_RESPONDENT

        state = QMLState(TestTextCodeWrites._doc(*specs, init=init))
        FlowProcessor(state)
        for item, value in answers:
            if not FlowProcessor.from_cached_state(state).process_item(state, item, value, source=SOURCE_RESPONDENT)["success"]:
                return None
        return state

    def _shown_after(self, specs, answer, init=None):
        """The id of the item the walk shows after ``a`` is answered."""
        from askalot_qml.core.flow_processor import FlowProcessor

        state = self._answered(specs, [("a", answer)], init=init)
        assert state is not None
        return FlowProcessor.from_cached_state(state).get_current_item(state, backward=False)["id"]

    @pytest.mark.parametrize("control", ["_TEXT", "_RADIO"])
    @pytest.mark.parametrize(
        "code",
        ['t.outcome = "hi"', 'v = 1\nt.outcome = "hi"\nw = a.outcome + 1'],
        ids=["alone", "beside_statements_that_cannot_undo_it"],
    )
    def test_a_text_question_code_answers_first_is_never_asked(self, code, control):
        """#2764: ``a``'s codeBlock stores text into ``t`` whenever it runs, so
        no walk asks ``t``, as for a stored number: NEVER, a warning. What
        follows the store may stop the block (``a`` left blank); the text stays."""
        specs = (
            {"id": "a", "input": self._RADIO, "codeBlock": code},
            {"id": "t", "input": getattr(self, control)},
            {"id": "z", "input": self._RADIO},
        )
        assert [self._shown_after(specs, answer) for answer in (1, 2, None)] == ["z"] * 3

        classes, issues = self._judge(*specs)

        assert classes["t"]["precondition"]["status"] == "NEVER"
        assert [(i["type"], i["severity"]) for i in issues if i["item_id"] == "t"] == [("code_answered_item", "warning")]
        assert classes["z"]["precondition"]["status"] == "ALWAYS"

    @pytest.mark.parametrize(
        ("code", "answer"),
        [
            ('if a.outcome == 1:\n    t.outcome = "hi"', 2),
            ('w = a.outcome + 1\nt.outcome = "hi"', None),
            ('w = 1 // (a.outcome - 1)\nt.outcome = "hi"', 1),
            ('t.outcome = "hi"\nt.outcome = None', 1),
            ('t.outcome = "hi"\nt.from_outcome(None)', 1),
            ('al = t\nt.outcome = "hi"\nal.outcome = None', 1),
            ('t.outcome = "hi"\nimport os', 1),
        ],
        ids=["under_a_test", "after_a_raise", "after_a_division", "undone", "undone_by_a_call", "undone_by_an_alias", "refused_block"],
    )
    def test_a_text_store_that_may_not_stand_claims_nothing(self, code, answer):
        """#2764: on some walk each of these leaves ``t`` unanswered, so the
        walk asks it: a wrong NEVER would be an error-grade verdict."""
        specs = (
            {"id": "a", "input": self._RADIO, "codeBlock": code},
            {"id": "t", "input": self._TEXT},
            {"id": "z", "input": self._RADIO},
        )
        assert self._shown_after(specs, answer) == "t"

        processor = ValidationProcessor(QMLState(TestTextCodeWrites._doc(*specs)))

        assert processor.get_item_classifications()["t"]["precondition"]["status"] == "CONDITIONAL"
        assert "code_answered_item" not in {i["type"] for i in processor.to_issues()}

    def test_a_text_store_a_later_copy_may_empty_claims_nothing(self):
        """#2764: ``t`` takes text, then a copy of ``a``, which a blank ``a``
        makes ``None``: the walk then asks ``t``."""
        code = 't.outcome = "hi"\nt.outcome = a.outcome'
        specs = ({"id": "a", "input": self._RADIO, "codeBlock": code}, {"id": "t", "input": self._RADIO})
        assert self._shown_after(specs, None) == "t"

        classes, _ = self._judge(*specs)

        assert classes["t"]["precondition"]["status"] == "CONDITIONAL"

    def test_a_power_by_an_answer_code_writes_claims_nothing(self):
        """#3090: code leaves 5 in ``n``, whose answers end at 3, so
        ``2 ** n.outcome > 8`` holds: no case of the power stands for it, and
        the gate is reported as left out."""
        specs = (
            {"id": "n", "input": {"control": "Editbox", "min": 0, "max": 3}},
            {"id": "a", "input": self._RADIO, "codeBlock": "n.outcome = 5"},
            {"id": "b", "input": self._RADIO, "precondition": [{"predicate": "2 ** n.outcome > 8"}]},
        )

        classes, issues = self._judge(*specs)

        assert classes["b"]["precondition"]["status"] == "CONDITIONAL"
        (left_out,) = [i["message"] for i in issues if i["item_id"] == "b" and i["type"] == "skipped_condition"]
        # The power is a form the grammar holds; what did not lower is this answer.
        assert "'**'" not in left_out and "could not lower it" in left_out

    def test_a_text_store_of_a_gated_writer_or_over_codeinits_claims_nothing(self):
        """#2764: a writer some walks skip answers ``t`` on the others only,
        and codeInit's text is the baseline the store may repeat."""
        gated = {"id": "b", "input": self._RADIO, "precondition": [{"predicate": "a.outcome == 1"}], "codeBlock": 't.outcome = "hi"'}
        classes, _ = self._judge({"id": "a", "input": self._RADIO}, gated, {"id": "t", "input": self._TEXT})
        assert classes["t"]["precondition"]["status"] == "CONDITIONAL"

        classes, _ = self._judge(
            {"id": "a", "input": self._RADIO, "codeBlock": 't.outcome = "hi"'},
            {"id": "t", "input": self._TEXT},
            init='t.outcome = "hi"',
        )
        assert classes["t"]["precondition"]["status"] == "CONDITIONAL"

    @pytest.mark.parametrize("init", ['t.from_outcome("hi")', 'al = t\nal.from_outcome("hi")'], ids=["method", "alias"])
    def test_a_text_codeinit_already_put_there_answers_nothing(self, init):
        """codeInit's method call sets the same text, so the store changes
        nothing and the walk asks ``t``: not NEVER, no finding."""
        specs = (
            {"id": "a", "input": self._RADIO, "codeBlock": 't.outcome = "hi"'},
            {"id": "t", "input": self._TEXT},
        )
        assert self._shown_after(specs, 1, init=init) == "t"

        classes, issues = self._judge(*specs, init=init)

        assert classes["t"]["precondition"]["status"] == "CONDITIONAL"
        assert "code_answered_item" not in {i["type"] for i in issues}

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

    def test_a_store_of_none_is_never_taken_for_an_answer(self):
        """#2259: ``b.outcome = None`` changes nothing, so ``b`` is not marked
        visited and the walk still asks it. The store is outside the code
        grammar, so when it answers ``b`` is not known: never NEVER, and no
        code-answered finding."""
        specs = ({"id": "a", "input": self._RADIO, "codeBlock": "b.outcome = None"}, {"id": "b", "input": self._RADIO})
        TestCodeWrittenAnswerVersions()._walk_to(specs, (("a", 1),), "b")

        classes, issues = self._judge(*specs)

        assert classes["b"]["precondition"]["status"] == "CONDITIONAL"
        assert [i["type"] for i in issues if i["item_id"] == "b"] == []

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

    @pytest.mark.parametrize(
        "code",
        ["b.outcome = a.outcome", "x = a.outcome\nb.outcome = x", "b.outcome = a.outcome if a.outcome != 2 else 1"],
        ids=["copy", "through_a_variable", "ternary"],
    )
    def test_a_copy_of_an_answer_left_blank_answers_nothing(self, code):
        """#2562 (fuzzer seed 971): a respondent who leaves ``a`` blank makes
        the block store ``None`` into ``b``, which answers nothing, and the
        walk asks ``b``. So ``b`` is asked exactly when ``a`` is blank:
        CONDITIONAL, with no ``code_answered_item``."""
        from askalot_qml.core.flow_processor import FlowProcessor
        from askalot_qml.models.qml_state import SOURCE_RESPONDENT

        specs = ({"id": "a", "input": self._RADIO, "codeBlock": code}, {"id": "b", "input": self._RADIO})
        state = QMLState(TestTextCodeWrites._doc(*specs))
        FlowProcessor(state)
        assert FlowProcessor.from_cached_state(state).process_item(state, "a", None, source=SOURCE_RESPONDENT)["success"]
        after = FlowProcessor.from_cached_state(state).get_current_item(state, backward=False)
        assert after is not None and after["id"] == "b"

        classes, issues = self._judge(*specs)

        assert classes["b"]["precondition"]["status"] == "CONDITIONAL"
        assert [i["type"] for i in issues if i["item_id"] == "b"] == []

    def test_a_copy_of_a_comments_outcome_answers_nothing(self):
        """#2562 (Codex on #2817): a Comment is never answered, so its
        codeBlock's ``b.outcome = c.outcome`` stores ``None`` and the walk
        asks ``b``: not NEVER, no ``code_answered_item``."""
        from askalot_qml.core.flow_processor import FlowProcessor
        from askalot_qml.models.qml_state import SOURCE_RESPONDENT

        specs = (
            {"id": "a", "input": self._RADIO},
            {"id": "c", "kind": "Comment", "codeBlock": "b.outcome = c.outcome"},
            {"id": "b", "input": self._RADIO},
        )
        state = QMLState(TestTextCodeWrites._doc(*specs))
        FlowProcessor(state)
        assert FlowProcessor.from_cached_state(state).process_item(state, "a", 1, source=SOURCE_RESPONDENT)["success"]
        shown = FlowProcessor.from_cached_state(state).get_current_item(state, backward=False)
        if shown is not None and shown["id"] == "c":
            assert FlowProcessor.from_cached_state(state).process_item(state, "c", None, source=SOURCE_RESPONDENT)["success"]
            shown = FlowProcessor.from_cached_state(state).get_current_item(state, backward=False)
        assert shown is not None and shown["id"] == "b"

        # The fuzzer's oracle walks Questions only; the walk above is this case's.
        processor = ValidationProcessor(QMLState(TestTextCodeWrites._doc(*specs)))
        classes, issues = processor.get_item_classifications(), processor.to_issues()

        assert classes["b"]["precondition"]["status"] != "NEVER"
        assert [i["type"] for i in issues if i["item_id"] == "b"] == []

    @pytest.mark.parametrize(
        ("code", "check"),
        [
            ("if not (g.outcome is None):\n    v = g.outcome", "v > 2"),
            ("if g.outcome is None:\n    v = 5\nelse:\n    v = 6", "v == 7"),
            ("v = g.outcome if g.outcome is not None else 0", "v > 2"),
            ("if g.outcome is not None and g.outcome > 1:\n    v = g.outcome", "v == 1"),
            ("v = int(g.outcome is None)", "v > 1"),
        ],
        ids=["guarded_copy", "both_branches", "guarded_ternary", "guarded_ordering", "as_a_number"],
    )
    def test_a_variable_stored_under_a_none_test_is_verified(self, code, check):
        """#2786: ``g`` is asked on some walks only; what a codeBlock stores
        where it tested that is a number either way, so an impossible check
        reading it is found and nothing is left out. (``g`` is required: a
        blank one would mark a copy of it unknown, which waives the check.)"""
        gate, required = [{"predicate": "a.outcome == 1"}], [{"predicate": "g.outcome is not None"}]
        classes, issues = self._judge(
            {"id": "a", "input": self._RADIO},
            {"id": "g", "input": self._RADIO, "precondition": gate, "postcondition": required},
            {"id": "h", "input": self._RADIO, "codeBlock": code},
            {"id": "z", "input": self._RADIO, "postcondition": [{"predicate": check}]},
            init="v = 0",
        )

        assert classes["z"]["postcondition"]["invariant"] == "INFEASIBLE"
        assert not {i["type"] for i in issues} & {"inexact_condition", "skipped_condition"}

    def test_a_copy_no_none_test_guards_stays_unverified(self):
        """#2786's other side: the test must say the answer is there. A copy
        in the branch where it is missing, or beside the test, may be ``None``."""
        for code in (
            "if g.outcome is None:\n    v = g.outcome",
            "if g.outcome is not None or a.outcome == 2:\n    v = g.outcome",
            "if g.outcome is not None:\n    pass\nv = g.outcome",
        ):
            classes, issues = self._judge(
                {"id": "a", "input": self._RADIO},
                {"id": "g", "input": self._RADIO, "precondition": [{"predicate": "a.outcome == 1"}]},
                {"id": "h", "input": self._RADIO, "codeBlock": code},
                {"id": "z", "input": self._RADIO, "postcondition": [{"predicate": "v > 2"}]},
                init="v = 0",
            )

            assert classes["z"]["postcondition"]["invariant"] == "CONSTRAINING", code
            assert "inexact_condition" in {i["type"] for i in issues if i["item_id"] == "z"}, code

    def test_a_none_test_after_a_store_reads_what_the_store_left(self):
        """#2786: a blank ``a`` is filled by its own codeBlock, so the second
        test finds an answer where the first found none, and ``v == 1`` holds:
        not INFEASIBLE."""
        code = (
            "u = 0\nif a.outcome is None:\n    a.outcome = 1\n    u = 1\n"
            "if a.outcome is not None:\n    v = u"
        )
        classes, issues = self._judge(
            {"id": "a", "input": self._RADIO, "codeBlock": code},
            {"id": "z", "input": self._RADIO, "postcondition": [{"predicate": "v == 1"}]},
            init="v = 0",
        )

        assert classes["z"]["postcondition"]["invariant"] == "CONSTRAINING"
        # Verified, not left out: the verdict is the model's own.
        assert not {i["type"] for i in issues if i["item_id"] == "z"}
        specs = (
            {"id": "a", "input": self._RADIO, "codeBlock": code},
            {"id": "z", "input": self._RADIO, "postcondition": [{"predicate": "v == 1"}]},
        )
        assert self._answered(specs, [("a", None), ("z", 1)], init="v = 0")

    def test_a_blank_an_expression_tests_and_hands_on_is_a_plain_none(self):
        """``v = a.outcome if a.outcome is None else 0`` stores the blank itself,
        and the runtime marks no variable unknown whose own expression tests
        the answer: ``not v and v != 0`` opens, so it is not NEVER, and the
        gate is reported as left out."""
        code = "v = a.outcome if a.outcome is None else 0"
        gate = [{"predicate": "not v and v != 0"}]
        specs = ({"id": "a", "input": self._RADIO, "codeBlock": code}, {"id": "z", "input": self._RADIO, "precondition": gate})
        assert self._shown_after(specs, None, init="v = 1") == "z"

        classes, issues = self._judge(*specs, init="v = 1")

        assert classes["z"]["precondition"]["status"] == "CONDITIONAL"
        assert "inexact_condition" in {i["type"] for i in issues if i["item_id"] == "z"}

    @pytest.mark.parametrize("missing", ["a.outcome is None", "a.outcome is None and not a.outcome"])
    def test_a_none_test_reads_an_answer_in_the_order_the_walk_asks(self, missing):
        """``a`` refuses a blank: a codeBlock after it never finds it missing, one
        written before it always does. Every way to answer keeps that order
        (docs/validation.md, "The order of the answers")."""
        a = {"id": "a", "input": self._RADIO, "postcondition": [{"predicate": "a.outcome is not None"}]}
        b = {"id": "b", "input": self._RADIO, "codeBlock": f"v = 1 if {missing} else 0"}
        z = {"id": "z", "input": self._RADIO, "postcondition": [{"predicate": "v == 1"}]}
        for specs, verdict in (((a, b, z), "INFEASIBLE"), ((b, a, z), "CONSTRAINING")):
            classes, _ = self._judge(*specs, init="v = 0")
            assert classes["z"]["postcondition"]["invariant"] == verdict
            walked = self._answered(specs, [(s["id"], 1) for s in specs], init="v = 0")
            assert (walked is None) == (verdict == "INFEASIBLE")

    def test_a_power_no_exponent_gives_is_impossible(self):
        """``n`` refuses a blank and is asked first, so ``(-2) ** n`` is -2 or 4 at ``z``."""
        specs = (
            {"id": "n", "input": self._RADIO, "postcondition": [{"predicate": "n.outcome is not None"}]},
            {"id": "z", "input": self._RADIO, "postcondition": [{"predicate": "(-2) ** n.outcome == 3"}]},
        )
        classes, _ = self._judge(*specs)

        assert classes["z"]["postcondition"]["invariant"] == "INFEASIBLE"
        assert self._answered(specs, [("n", 1), ("z", 1)]) is None

    @pytest.mark.parametrize("check", ["(-2) ** n.outcome != 0", "n.outcome + 1 != 0"])
    def test_an_own_power_is_judged_on_real_answers_as_a_sum_is(self, check):
        """TAUTOLOGICAL speaks of the answers given: both checks hold for each
        of them, and both refuse a blank."""
        specs = ({"id": "n", "input": self._RADIO, "postcondition": [{"predicate": check}]},)
        classes = ValidationProcessor(QMLState(TestTextCodeWrites._doc(*specs))).get_item_classifications()

        assert classes["n"]["postcondition"]["invariant"] == "TAUTOLOGICAL"
        assert self._answered(specs, [("n", 1)]) is not None
        assert self._answered(specs, [("n", None)]) is None

    @pytest.mark.parametrize("check", ["(-2) ** p.outcome == -2", "p.outcome + 1 == 2", "p.outcome is not None"])
    def test_a_roster_answer_the_last_iteration_skips_is_missing_after_the_pass(self, check):
        """``p`` is asked in the first iteration and skipped in the second, so ``z``
        reads it as a blank although its own check refuses one, and its check
        is waived: not INFEASIBLE."""
        from askalot_qml.core.flow_processor import FlowProcessor
        from askalot_qml.models.qml_state import SOURCE_RESPONDENT

        def question(item_id, **more):
            return {"id": item_id, "kind": "Question", "title": item_id, "input": self._RADIO, **more}

        p = question("p", precondition=[{"predicate": "a.outcome == 1"}], postcondition=[{"predicate": check, "hint": "h"}])
        z = question("z", postcondition=[{"predicate": "p.outcome == 9", "hint": "h"}])
        roster = {"id": "r", "kind": "Roster", "title": "R", "iterateOver": "3", "labels": {1: "x", 2: "y"}}
        blocks = [{**roster, "items": [question("a"), p]}, {"id": "last", "kind": "Group", "title": "L", "items": [z]}]
        qml = _dump_yaml({"qmlVersion": "2.0", "questionnaire": {"title": "t", "blocks": blocks}})
        processor = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(qml)))

        assert processor.get_item_classifications()["z"]["postcondition"]["invariant"] == "CONSTRAINING"
        assert "global_unsat" not in [i["type"] for i in processor.to_issues()]
        state = QMLState(QMLLoader(schema_path=None).load_from_string(qml))
        FlowProcessor(state)
        for item, value in (("a", 1), ("p", 1), ("a", 2), ("z", 1)):
            step = FlowProcessor.from_cached_state(state)
            assert step.get_current_item(state, backward=False)["id"] == item
            assert step.process_item(state, item, value, source=SOURCE_RESPONDENT)["success"]

    @pytest.mark.parametrize(
        "code",
        ["v = " + "1" + "0" * 100 + " ** n.outcome", "v = 0x" + "f" * 5000, "v = n.outcome + 0x" + "f" * 5000],
        ids=["base", "literal", "operand"],
    )
    def test_a_number_too_long_to_write_out_stops_no_analysis(self, code):
        """Python refuses to turn a number of over 4,300 digits into the text a
        solver constant is made from: such a value is left out, not a crash."""
        specs = (
            {"id": "n", "input": {"control": "Editbox", "min": 49, "max": 64}, "codeBlock": code},
            {"id": "z", "input": self._RADIO, "precondition": [{"predicate": "v > 1"}]},
        )
        classes = ValidationProcessor(QMLState(TestTextCodeWrites._doc(*specs, init="v = 0"))).get_item_classifications()

        assert classes["z"]["precondition"]["status"] == "CONDITIONAL"

    @pytest.mark.parametrize(
        ("predicate", "gate", "check"),
        [
            ("r.outcome is not None and r.outcome.low >= 9", "NEVER", "INFEASIBLE"),
            ("r.outcome is None or r.outcome.low >= 0", "ALWAYS", "TAUTOLOGICAL"),
            ("r.outcome is None or r.outcome.low >= 9", "CONDITIONAL", "CONSTRAINING"),
        ],
    )
    def test_a_none_test_of_a_range_answer_is_verified(self, predicate, gate, check):
        """#2784: as a later item's gate and as the Range's own check. The last
        one accepts a blank, as the same check of a scalar does. (The fuzzer's
        compound lane walks these forms; ``unsound`` draws no Range answer.)"""
        span = {"id": "r", "input": {"control": "Range", "min": 0, "max": 2}}

        def judge(*specs):
            processor = ValidationProcessor(QMLState(TestTextCodeWrites._doc(*specs)))
            return processor.get_item_classifications(), processor.to_issues()

        classes, issues = judge(span, {"id": "b", "input": self._RADIO, "precondition": [{"predicate": predicate}]})
        assert classes["b"]["precondition"]["status"] == gate
        assert "skipped_condition" not in {i["type"] for i in issues}

        classes, issues = judge({**span, "postcondition": [{"predicate": predicate}]})
        assert classes["r"]["postcondition"]["invariant"] == check
        assert "skipped_condition" not in {i["type"] for i in issues}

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

    def test_a_code_answered_item_is_drawn_as_a_warning(self):
        """#2259: the diagram IR names a code-answered item ``code_answered``,
        not ``never`` (QML Explorer draws that as the warning mustard rim)."""
        doc = TestTextCodeWrites._doc(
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
class TestEveryInexactConditionIsVisible:
    """#1815: a condition left out of the model makes the classifier withhold
    ALWAYS / TAUTOLOGICAL, and the author is told so. Over every fixture, each
    item whose pre- or postcondition is inexact carries an
    ``inexact_condition`` or ``skipped_condition`` warning, or an error.

    A raise is placed exactly wherever a condition leaf evaluates it (#1779:
    under ``not``, in any ``or`` operand, in a postcondition), and every
    raise of a condition inside the verified grammar sits on such a leaf; a
    condition holding a call or a ternary is outside that grammar, left out
    whole with a ``skipped_condition``. ``_WIDE`` is such a condition."""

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

    def test_a_textarea_owner_is_warned_too(self):
        """The build pass skips Textarea owners, so the gap
        is recorded where exactness is decided, not where the model is built."""
        state = self._state(self._WIDE)
        state["items"][-1]["input"] = {"control": "Textarea"}
        issues = [
            i for i in ValidationProcessor(state).to_issues()
            if i["type"] == "skipped_condition" and i["item_id"] == "r"
        ]

        assert len(issues) == 1, issues
        assert "uses a call (abs)" in issues[0]["message"]

    def test_the_suggested_postcondition_guard_is_exact(self):
        assert self._inexact("q.outcome is None or (q.outcome + r.outcome < 20)", kind="postcondition") == []

    def test_a_codeblock_guard_is_no_gap_on_its_item(self):
        """The ``uninitialized_read`` lint compiles a codeBlock ``if`` guard under
        its item's id; a guard left out is not the item's precondition #0."""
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
        "filename", sorted({str(p.relative_to(FIXTURES_DIR)) for p in FIXTURES_DIR.rglob("*.qml")} - REFUSED_AT_LOAD)
    )
    def test_every_inexact_condition_in_a_fixture_is_reported(self, filename):
        processor = _processor(filename)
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
            if not builder._compile_conditions(item_id, [condition], kind, record_gaps=False)[1]
            and builder.condition_owner(item_id, kind, idx)[0] not in flagged
        ]

        assert silent == [], silent


def _household(activity_gate: str = "q_age.outcome >= 15", hours_gate: str | None = None, cap: bool = False) -> str:
    """A Checkbox of who is present; a Roster over it asking age, activity
    (gated) and hours (gated); and, with ``cap``, a Group of ``count: 1`` whose
    second member is gated on a code its first item's control does not have."""
    radio = {"control": "Radio", "labels": {1: "a", 2: "b", 3: "c", 4: "d", 5: "e"}}

    def item(item_id: str, control: dict, gate: str | None = None) -> dict:
        entry = {"id": item_id, "kind": "Question", "title": item_id, "input": control}
        return {**entry, "precondition": [{"predicate": gate}]} if gate else entry

    blocks = [
        {"id": "b1", "kind": "Group", "title": "B", "items": [
            item("q_present", {"control": "Checkbox", "labels": {1: "one", 2: "two"}}), item("q_type", radio)]},
        {"id": "people", "kind": "Roster", "title": "R", "iterateOver": "q_present.outcome",
         "labels": {1: "one", 2: "two"}, "items": [
             item("q_age", {"control": "Editbox", "min": 0, "max": 120}),
             item("q_activity", radio, activity_gate),
             item("q_hours", {"control": "Editbox", "min": 0, "max": 80},
                  hours_gate or "q_age.outcome >= 15 and q_activity.outcome == 1")]},
    ]
    if cap:
        blocks.append({"id": "module", "kind": "Group", "title": "M", "count": 1, "items": [
            item("q_first", radio), item("q_second", radio, "q_type.outcome == 9"), item("q_third", radio)]})
    return _dump_yaml({"qmlVersion": "2.0", "questionnaire": {"title": "t", "blocks": blocks}})


@pytest.mark.integration
class TestRosterInnerGateNeverTrue:
    """#2856: an item inside a Roster or a capped Group whose own gate no answer
    satisfies is reported as an ordinary unreachable item is; one the mask or
    the cap alone may leave out is CONDITIONAL and reported as nothing."""

    def _unreachable(self, source: str) -> list[str]:
        issues = ValidationProcessor(QMLState(QMLLoader().load_from_string(source))).to_issues()
        assert {i["type"] for i in issues} <= {"unreachable_item"}, issues
        return [i["item_id"] for i in issues]

    def test_the_sound_roster_reports_nothing(self):
        source = _household()

        assert self._unreachable(source) == []
        classes = ValidationProcessor(QMLState(QMLLoader().load_from_string(source))).get_item_classifications()
        assert {classes[i]["precondition"]["status"] for i in ("q_age", "q_activity", "q_hours")} == {"CONDITIONAL"}

    def test_a_gate_on_a_code_the_control_does_not_have(self):
        assert self._unreachable(_household(hours_gate="q_age.outcome >= 15 and q_activity.outcome == 6")) == ["q_hours"]

    def test_a_gate_past_the_maximum(self):
        assert self._unreachable(_household(activity_gate="q_age.outcome >= 150")) == ["q_activity"]

    def test_a_capped_member_with_an_impossible_gate(self):
        assert self._unreachable(_household(cap=True)) == ["q_second"]


@pytest.mark.integration
class TestReadingOutcomesComputesNoAnswer:
    """#2864: a codeBlock that reads ``X.outcomes``, a Roster item's answers by
    iteration, writes nothing into ``X.outcome``, so the conditions reading it
    stay verified. One that may write ``X.outcome`` still leaves them out."""

    _LOOP = "n = 0\nfor bit in [1, 2]:\n    if q_age.outcomes.get(bit) is not None:\n        n = n + 1\n"

    def _inexact(self, code: str) -> set[str]:
        raw = yaml.safe_load(_household())
        raw["questionnaire"]["blocks"].append({"id": "end", "kind": "Group", "title": "E", "items": [
            {"id": "q_end", "kind": "Question", "title": "end", "codeBlock": code,
             "input": {"control": "Radio", "labels": {1: "a", 2: "b"}}}]})
        processor = ValidationProcessor(QMLState(QMLLoader().load_from_string(_dump_yaml(raw))))
        return {i["item_id"] for i in processor.to_issues() if i["type"] == "inexact_condition"}

    def test_the_household_labour_roster_is_verified(self):
        issues = _processor("roster_household_labour.qml").to_issues()

        assert [i["item_id"] for i in issues if i["type"] in ("inexact_condition", "skipped_condition")] == []

    @pytest.mark.parametrize(
        "code",
        [
            _LOOP,
            "n = sum([1 for k in range(2) if q_age.outcomes.get(2 ** k) is not None])",
            "ages = q_age.outcomes\nn = len(ages)",
            "n = max(q_age.outcomes.values())",
        ],
        ids=["loop", "comprehension", "bound", "values"],
    )
    def test_a_read_leaves_the_inner_conditions_verified(self, code):
        assert self._inexact(code) == set()

    @pytest.mark.parametrize(
        "code",
        [
            _LOOP + "for bit in [1, 2]:\n    q_age.outcome = q_age.outcomes.get(bit)",
            "a = q_age\nfor bit in [1, 2]:\n    a.outcome = bit",
            "a = [q_age, q_age.outcomes]",
        ],
        ids=["store", "alias", "held-in-a-list"],
    )
    def test_code_that_may_write_the_answer_still_leaves_them_out(self, code):
        assert self._inexact(code) == {"q_activity", "q_hours"}


_CHOICE = {"control": "Radio", "labels": {1: "a", 2: "b"}}


def _in_a_block(block: dict[str, Any], *items: dict[str, Any]) -> QMLState:
    """``items`` (Radios coded 1 and 2 unless they say otherwise) in ``block``, loaded."""
    entries = [{"kind": "Question", "title": item["id"], "input": _CHOICE, **item} for item in items]
    questionnaire = {"title": "t", "codeInit": "v = 0", "blocks": [{"id": "b", "title": "B", **block, "items": entries}]}
    return QMLState(QMLLoader().load_from_string(_dump_yaml({"qmlVersion": "2.0", "questionnaire": questionnaire})))


_ROSTER = {"kind": "Roster", "iterateOver": "1", "labels": {1: "one", 2: "two"}}
_TWICE = {**_ROSTER, "iterateOver": "3"}
_CAPPED = {"kind": "Group", "count": 1}
_PLAIN = {"kind": "Group"}


def _judged(state: QMLState, item: str) -> tuple[str, str, set[str]]:
    """``item``'s gate and check verdicts, and the warnings that say it is unverified."""
    processor = ValidationProcessor(state)
    entry = processor.get_item_classifications()[item]
    unverified = {
        i["type"] for i in processor.to_issues()
        if i["item_id"] == item and i["type"] in ("inexact_condition", "skipped_condition")
    }
    return entry["precondition"]["status"], entry["postcondition"]["invariant"], unverified


def _accepted(state: QMLState, *answers: tuple[str, Any]) -> list[bool]:
    """Whether each answer is accepted; each item must be the one the walk presents."""
    processor = FlowProcessor(state)
    accepted = []
    for item, answer in answers:
        assert processor.get_current_item(state)["id"] == item
        accepted.append(processor.process_item(state, item, answer, source=SOURCE_SYNTHETIC)["success"])
    return accepted


@pytest.mark.integration
class TestAnAnswerCodeStoresInARosterOrACappedGroup:
    """#3088: what a codeBlock stores into the answer of a Roster item or a
    capped-Group member is not the answer submitted. The item's own check is
    judged on the submitted one, and every other reader of it is left out of
    the checks and named."""

    @pytest.mark.parametrize("block", [_ROSTER, _CAPPED], ids=["roster", "capped"])
    @pytest.mark.parametrize(("check", "accepts"), [("q.outcome == 1", True), ("q.outcome == 2", False)])
    def test_the_items_own_check_reads_the_submitted_answer(self, block, check, accepts):
        def state():
            return _in_a_block(block, {"id": "q", "postcondition": [{"predicate": check, "hint": "h"}],
                                       "codeBlock": "q.outcome = 2"})

        assert _accepted(state(), ("q", 1)) == [accepts]
        assert _judged(state(), "q") == ("CONDITIONAL", "CONSTRAINING", {"inexact_condition"})
        types = {i["type"] for i in ValidationProcessor(state()).to_issues()}
        assert not types & {"infeasible_postcondition", "globally_false_postcondition", "tautological_postcondition"}

    def test_a_later_gate_on_the_stored_value_is_left_undecided_and_named(self):
        def state(code: str | None):
            stored = {"codeBlock": code} if code else {}
            return _in_a_block(
                _ROSTER, {"id": "s", "input": {"control": "Switch"}, **stored},
                {"id": "q", "precondition": [{"predicate": "s.outcome == 2"}]},
            )

        assert _accepted(state("s.outcome = 2"), ("s", 1), ("q", 1)) == [True, True]
        assert _judged(state("s.outcome = 2"), "q") == ("CONDITIONAL", "NONE", {"inexact_condition"})
        # Nothing stores into it: no answer of a Switch is 2.
        assert _judged(state(None), "q") == ("NEVER", "NONE", set())


@pytest.mark.integration
class TestAnEmptyAnswerOpensAGate:
    """An empty cell of an answer list, and the answer a gate reads of its own
    item, are ``None``, for which ``not in [1, 2]`` holds: no such gate is NEVER,
    in a Roster and a capped Group as in a plain one."""

    _LISTS = {
        "matrix": ({"kind": "MatrixQuestion", "rows": ["A"], "columns": ["B"]}, "m.outcome[0][0]", [[None]]),
        "group": ({"kind": "QuestionGroup", "questions": ["A"]}, "m.outcome[0]", [None]),
    }

    @pytest.mark.parametrize("block", [_ROSTER, _PLAIN], ids=["roster", "plain"])
    @pytest.mark.parametrize("shape", sorted(_LISTS))
    def test_an_empty_cell(self, block, shape):
        extra, read, empty = self._LISTS[shape]

        def state(predicate: str):
            return _in_a_block(block, {"id": "m", **extra}, {"id": "q", "precondition": [{"predicate": predicate}]})

        assert _accepted(state(f"{read} not in [1, 2]"), ("m", empty), ("q", 1)) == [True, True]
        assert _judged(state(f"{read} not in [1, 2]"), "q")[0] == "CONDITIONAL"
        # A code the control does not have stays impossible where the cell is modelled.
        if shape == "matrix" or block is _PLAIN:
            assert _judged(state(f"{read} == 3"), "q")[0] == "NEVER"

    def test_an_empty_cell_of_a_capped_member(self):
        blocks = [
            {"id": "g", "kind": "Group", "count": 1, "items": [
                {"id": "m", "kind": "MatrixQuestion", "title": "m", "rows": ["A"], "columns": ["B"], "input": _CHOICE}]},
            {"id": "e", "kind": "Group", "items": [
                {"id": "q", "kind": "Question", "title": "q", "input": _CHOICE,
                 "precondition": [{"predicate": "m.outcome[0][0] not in [1, 2]"}]}]},
        ]
        source = _dump_yaml({"qmlVersion": "2.0", "questionnaire": {"title": "t", "blocks": blocks}})

        assert _accepted(QMLState(QMLLoader().load_from_string(source)), ("m", [[None]]), ("q", 1)) == [True, True]
        assert _judged(QMLState(QMLLoader().load_from_string(source)), "q")[0] == "CONDITIONAL"

    @pytest.mark.parametrize(("block", "asked"), [(_ROSTER, "CONDITIONAL"), (_CAPPED, "CONDITIONAL"), (_PLAIN, "ALWAYS")],
                             ids=["roster", "capped", "plain"])
    def test_a_gate_on_its_own_items_answer(self, block, asked):
        def state(predicate: str):
            return _in_a_block(block, {"id": "a", "precondition": [{"predicate": predicate}]})

        assert _accepted(state("a.outcome not in [1, 2]"), ("a", 1)) == [True]
        assert _judged(state("a.outcome not in [1, 2]"), "a")[0] == asked
        # Never asked: the gate waits for the answer it would let in.
        assert _judged(state("a.outcome == 1"), "a")[0] == "NEVER"
        assert walk_and_answer(FlowProcessor(state("a.outcome == 1")), state("a.outcome == 1"), {}) == []

    def test_a_check_worded_like_the_gate_reads_the_answer(self):
        same = [{"predicate": "a.outcome != 1", "hint": "h"}]

        def state():
            return _in_a_block(_PLAIN, {"id": "a", "precondition": same, "postcondition": same})

        assert _accepted(state(), ("a", 1)) == [False]
        assert _judged(state(), "a") == ("ALWAYS", "CONSTRAINING", set())

    def test_a_member_its_own_gate_lets_in_takes_the_slot(self):
        impossible = {"id": "b", "postcondition": [{"predicate": "1 == 2", "hint": "h"}]}
        first = {"id": "a", "precondition": [{"predicate": "a.outcome not in [1, 2]"}]}
        issues = ValidationProcessor(_in_a_block(_CAPPED, first, impossible)).to_issues()

        assert "global_unsat" not in {i["type"] for i in issues}


@pytest.mark.integration
class TestAVariableAnEarlierIterationWrote:
    """#3089: a Roster item's gate and check read what an earlier iteration left
    in a variable, not only what it held before the Roster."""

    @pytest.mark.parametrize(("check", "code"), [("v == 0", "v = 1"), ("q.outcome + v <= 2", "v = v + 1")])
    def test_a_check_that_refuses_the_second_person_is_not_redundant(self, check, code):
        def state():
            return _in_a_block(_TWICE, {"id": "q", "postcondition": [{"predicate": check, "hint": "h"}], "codeBlock": code})

        assert _accepted(state(), ("q", 2 if "q" in check else 1), ("q", 2 if "q" in check else 1)) == [True, False]
        assert _judged(state(), "q")[1] == "CONSTRAINING"

    @staticmethod
    def _around(before: dict[str, Any], roster_item: dict[str, Any], after: dict[str, Any]) -> QMLState:
        """Three Switches: ``before`` a Roster of two people, in it, and after it."""
        blocks = [
            {"id": block, "title": block, **spec,
             "items": [{"kind": "Question", "title": item["id"], "input": {"control": "Switch"}, **item}]}
            for block, spec, item in (("g", _PLAIN, before), ("r", _TWICE, roster_item), ("e", _PLAIN, after))
        ]
        questionnaire = {"title": "t", "codeInit": "v = 1\nw = 1", "blocks": blocks}
        return QMLState(QMLLoader().load_from_string(_dump_yaml({"qmlVersion": "2.0", "questionnaire": questionnaire})))

    def test_a_check_reads_the_answer_an_earlier_iteration_stored(self):
        """``x`` must be answered 1; the first person's code stores 2 into it."""
        def state(code: str | None):
            q = {"id": "q", "postcondition": [{"predicate": "x.outcome != 2", "hint": "h"}]}
            x = {"id": "x", "postcondition": [{"predicate": "x.outcome == 1", "hint": "h"}]}
            return self._around(x, {**q, **({"codeBlock": code} if code else {})}, {"id": "z"})

        assert _accepted(state("x.outcome = 2"), ("x", 1), ("q", 1), ("q", 1)) == [True, True, False]
        assert _judged(state("x.outcome = 2"), "q")[1] == "CONSTRAINING"
        assert _judged(state(None), "q")[1] == "TAUTOLOGICAL"

    @pytest.mark.parametrize(
        ("code", "named"),
        [("w = v\nv = ''", {"inexact_condition"}), ("w = v\nv = 3", set())],
        ids=["text", "number"],
    )
    def test_a_copy_of_what_an_earlier_iteration_left_is_unverified(self, code, named):
        """``w = v`` copies the text the previous person's code left in ``v``."""
        def state():
            return self._around(
                {"id": "x"}, {"id": "p", "codeBlock": code},
                {"id": "a", "precondition": [{"predicate": "not w and w != 0"}]},
            )

        if named:
            assert _accepted(state(), ("x", 1), ("p", 1), ("p", 1), ("a", 1)) == [True] * 4
        status, _, unverified = _judged(state(), "a")
        assert (status, unverified) == ("CONDITIONAL" if named else "NEVER", named)

    def test_a_variable_only_the_items_before_the_roster_write_stays_exact(self):
        state = _in_a_block(_TWICE, {"id": "q", "postcondition": [{"predicate": "v == 0", "hint": "h"}]})

        assert _judged(state, "q")[1] == "TAUTOLOGICAL"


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

    def test_one_finding_against_the_block(self):
        block_pre = "len(set([g.outcome, q.outcome])) >= 1"
        issues = [i for i in ValidationProcessor(self._state(block_pre)).to_issues() if i["type"] == "skipped_condition"]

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

    def test_an_item_condition_beside_it_stays_the_items(self):
        issues = [
            i for i in ValidationProcessor(self._state("g.outcome == 1", "abs(q.outcome) >= 0")).to_issues()
            if i["type"] == "skipped_condition"
        ]

        assert sorted(i["item_id"] for i in issues) == ["x0", "x1", "x2"], issues

    def test_verification_coverage_counts_it_once(self):
        report = ValidationProcessor(self._state("abs(q.outcome) >= 0")).get_quality_report()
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

    @pytest.mark.parametrize(
        ("checks", "said"),
        [
            (["n.outcome >= 0"], "makes the question required"),
            (["n.outcome >= 0", "n.outcome <= 10"], "makes the question required"),
            (["n.outcome <= 10", "a.outcome == 2 or n.outcome != 3"], "makes the question required"),
            (["n.outcome >= 0", "a.outcome == 2 or n.outcome + 1 > 0"], "makes the question required"),
            (["n.outcome >= 0", "n.outcome is not None"], None),
            (["n.outcome >= 0", "n.outcome in [1, 2]"], None),
        ],
    )
    def test_a_bound_that_is_what_refuses_a_blank_is_not_advised_away(self, checks, said):
        """#3203: ``None >= 0`` refuses the blank, so without the check the
        question is optional, unless another check refuses it as well."""
        number = "control: Editbox\n            min: 0\n            max: 10"
        radio = "control: Radio\n            labels:\n              2: Low\n              9: High"
        conditions = "          postcondition:\n" + "".join(f'            - predicate: "{c}"\n' for c in checks)
        qml = _main_block(_item("a"), _item("n", conditions).replace(radio, number))
        document = QMLLoader(schema_path=None).load_from_string(qml)
        [finding] = [i for i in ValidationProcessor(QMLState(document)).to_issues() if i["type"] == "duplicate_input_bound"]

        assert ("Remove the postcondition" in finding["suggestion"]) is (said is None)
        assert said is None or said in finding["message"]

        def takes_a_blank(kept: list[str]) -> bool:
            doc = copy.deepcopy(document)
            doc["items"][1]["postcondition"] = [{"predicate": c} for c in kept]
            state = QMLState(doc)
            FlowProcessor(state)
            process = FlowProcessor.from_cached_state(state).process_item
            assert process(state, "a", 2, source=SOURCE_RESPONDENT)["success"]
            return process(state, "n", None, source=SOURCE_RESPONDENT)["success"]

        assert not takes_a_blank(checks)
        assert takes_a_blank([c for c in checks if c not in ("n.outcome >= 0", "n.outcome <= 10")]) is (said is not None)

    def test_a_bound_is_not_mistaken_for_its_blocks_check(self):
        """The block's check comes first in the composed list and takes a blank."""
        number = "control: Editbox\n            min: 0\n            max: 10"
        radio = "control: Radio\n            labels:\n              2: Low\n              9: High"
        qml = _main_block(_item("n", _check("n.outcome >= 0")).replace(radio, number)).replace(
            "      items:\n", '      postcondition:\n        - predicate: "n.outcome != 3"\n      items:\n'
        )
        issues = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(qml))).to_issues()
        [finding] = [i for i in issues if i["type"] == "duplicate_input_bound"]
        assert "makes the question required" in finding["message"]
        assert "Remove" not in finding["suggestion"]

    def test_a_bound_whose_blank_is_undecided_is_claimed_neither_way(self):
        check = SolverBudget.check

        def undecided(budget, solver, **asked):
            return unknown if asked["what"] == "blank_answer" else check(budget, solver, **asked)

        qml = _main_block(_item("n", _check("n.outcome >= 0")).replace("control: Radio\n            labels:\n              2: Low\n              9: High", "control: Editbox\n            min: 0\n            max: 10"))
        with patch.object(SolverBudget, "check", undecided):
            issues = ValidationProcessor(QMLState(QMLLoader(schema_path=None).load_from_string(qml))).to_issues()
        [finding] = [i for i in issues if i["type"] == "duplicate_input_bound"]
        assert "could not tell whether it refuses a blank" in finding["message"]
        assert "Remove" not in finding["suggestion"]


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
        assert "a call (min)" in issue["message"]
        assert set(issue.keys()) == {"item_id", "severity", "type", "message", "suggestion"}
        assert [i for i in issues if i["severity"] == "error"] == []

    def test_a_division_z3_reads_differently_says_how_to_rewrite_it(self):
        """#1767: ``//`` by a negative divisor floors differently in Z3, so it
        is outside the verified grammar; the warning names the operator and
        the suggestion states the divisor the grammar verifies."""
        state = self._state({"precondition": [{"predicate": "qg_conditions.outcome[0] // -2 >= 1"}]})
        (issue,) = [
            i for i in ValidationProcessor(state).to_issues() if i["type"] == "skipped_condition"
        ]
        assert "'//' by something other than a positive whole-number literal" in issue["message"]
        assert "'//' and '%' by a positive whole-number literal" in issue["suggestion"]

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
        with patch.object(ValidationProcessor, "_unsafe_code_issues", side_effect=RuntimeError("boom")):
            degraded = broken.to_issues()

        assert degraded, "a fault in one lint discarded every other lint's findings"
        assert not [i for i in degraded if i["type"] == "unsafe_code"]
        # Everything the other lints found is still reported, and the fault with it.
        assert {i["type"] for i in degraded} == {i["type"] for i in healthy} - {"unsafe_code"} | {"validation_incomplete"}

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

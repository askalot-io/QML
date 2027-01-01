"""
Publish gate — the shared soundness check run before QML content can be fielded.

Pinning a questionnaire version to a campaign is the act that puts an instrument
in front of a respondent, and the publish door runs this gate immediately before
it. The merge gate runs the same gate over a synthesised 3-way merge candidate —
content no human typed — and downgrades a failing merge to a conflict. Those two are the doors; the invariant "questionnaires are formally
verified before fielding" is therefore structural, not prompt discipline.

The gate is deliberately NOT applied at save time: a work-in-progress QML
(sketches, pasted fragments, half-finished logic) may be saved freely with
warnings; only *publication* requires soundness.

Severity policy: the gate blocks on ``error``-severity issues only (undefined
names, frozen-gate dead code, infeasible postconditions, load/schema
failures). ``warning``-severity findings (write-only variables, pass-through
aliases, duplicate input bounds, an ordered comparison that admits an
out-of-scale answer) pass the gate — they are
surfaced in the result for the caller to display. The gate fails CLOSED: if
the content cannot be loaded or the analysis itself crashes, the result is a
refusal, never a silent pass.

One entry point, and it takes CONTENT. ``evaluate_publish_gate_content`` is the
whole gate: QML is canonical in Postgres, and a merge candidate is synthesised
in memory and never belongs on disk at all, so neither caller holds a path.
Everything that defines "sound" — the severity policy, the ``deep=True``
hierarchy choice, the fail-closed branches, the advisory shape report — lives in
``_analyze``, reached only from here, so there is no second definition of
soundness to drift against.
"""

import logging
from dataclasses import dataclass, field
from typing import Any

from askalot_qml.core.load_refusal import load_refusal
from askalot_qml.core.qml_loader import QMLLoader
from askalot_qml.core.questionnaire_shape import (
    REASON_FAILED,
    REASON_NOT_LOADED,
    unavailable_shape_report,
)
from askalot_qml.core.validation_processor import ValidationProcessor
from askalot_qml.messages import N_
from askalot_qml.models import QMLState

#: Every validation issue ``type`` the gate can report, with the words a page
#: shows for it (#2166). The type is the stable machine identifier agents and
#: the editor read; the label is a msgid, translated where a page prints it.
#: The issue ``message`` stays the engine's English
#: detail for the editor's report and agents.
ISSUE_TYPE_LABELS: dict[str, str] = {
    "load_error": N_("The questionnaire could not be loaded"),
    "validation_error": N_("The logic check could not run"),
    "unreachable_item": N_("Item can never be shown"),
    "code_answered_item": N_("Item answered by code, so never asked"),
    "infeasible_postcondition": N_("Answer check that no answer can pass"),
    "tautological_postcondition": N_("Answer check that every answer passes"),
    "globally_false_postcondition": N_("Answer check that always fails"),
    "global_unsat": N_("No respondent can complete the questionnaire"),
    "global_unknown": N_("Completion could not be proven"),
    "undecided_check": N_("Condition the logic check could not decide"),
    "validation_incomplete": N_("The logic check did not finish"),
    "check_not_run": N_("A check that only warns did not finish"),
    "dependency_cycle": N_("Items depend on each other in a cycle"),
    "file_order_conflict": N_("An item is asked before what its conditions read"),
    "accumulated_dead_code": N_("Item unreachable once earlier answers are given"),
    "group_dependency": N_("Items in a capped group depend on each other"),
    "undefined_name": N_("Name that refers to nothing"),
    "uninitialized_read": N_("Variable read before it is set"),
    "code_reads_later": N_("Code reads a value set later"),
    "none_unsafe_reference": N_("Reads an answer that may be missing"),
    "frozen_variable": N_("Condition on a value that never changes"),
    "skipped_condition": N_("Condition the logic check could not verify"),
    "inexact_condition": N_("Condition verified only approximately"),
    "unsafe_code": N_("Code that is not allowed"),
    "duplicate_id": N_("Id used more than once"),
    "write_only_variable": N_("Variable set but never read"),
    "pass_through_alias": N_("Variable that only copies another"),
    "duplicate_input_bound": N_("Answer check repeats the input limits"),
    "textarea_in_predicate": N_("Condition reads free text"),
    "comment_titled_as_question": N_("Comment worded as a question"),
    "questionnaire_level_condition": N_("Questionnaire-level condition that nothing reads"),
    "roster_subject_not_answerable": N_("Repeated-question subject that cannot be answered"),
    "self_assignment": N_("Variable assigned to itself"),
    "mandated_answer_postcondition": N_("Answer check that allows only one choice"),
    "combinable_none_option": N_("A 'none' option that can be ticked with others"),
    "language_not_judged": N_("Wording checks not run for this language"),
    "ordered_comparison_with_out_of_scale": N_("Ordered comparison that includes out-of-scale answers"),
    # Raised by ``inventory.warnings`` beside the gate's issues, never by the gate.
    "item_without_entry": N_("Item with no inventory entry"),
    "entry_without_item": N_("Inventory entry for something the questionnaire does not ask"),
    "intent_missing": N_("Inventory entry that does not say what the item measures"),
    "rows_changed": N_("Rows changed since the inventory described them"),
    "unknown_kpi": N_("Inventory entry names a KPI the paper does not number"),
    "no_inventory": N_("The questionnaire has no item inventory"),
}


def error_issues(issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The blocking (error-severity) subset of a graded issue list.

    One definition of "which issues block", shared by every gate verdict that
    exposes an ``errors`` view (``PublishGateResult``, ``MergeGateVerdict``) so
    the severity filter cannot drift between them.
    """
    return [i for i in issues if i.get("severity") == "error"]


@dataclass(frozen=True)
class PublishGateResult:
    """Outcome of a publish-gate evaluation.

    ``ok`` is True iff no error-severity issue was found; ``issues`` carries
    the full graded list (same shape as ``ValidationProcessor.to_issues``:
    ``item_id`` / ``severity`` / ``type`` / ``message`` / ``suggestion``) so
    callers can render warnings even on a passing gate.

    ``quality_report`` is the questionnaire's shape, measured from the same
    validation artifacts (``questionnaire_shape.compute_shape_report``). It informs
    only and is there whether or not ``ok`` is True. It is never ``None``: where
    nothing could be measured (content that does not load, an analysis that
    crashed) every measure carries the reason, so a stored report says that the
    version was looked at.

    ``proposed_order`` is the validation answer's ``proposed_order``
    (``ProposedOrder.advice``), set only when ``issues`` holds a
    ``file_order_conflict``: the item order an author adopts to clear every
    such error. A refusing door hands it to the caller beside ``issues``, so
    the fix travels with the refusal. An order that only moves codeBlock reads
    (warnings) is not carried: beside an unrelated error it would read as the
    refusal's fix. The validation answer keeps it.
    """

    ok: bool
    issues: list[dict[str, Any]] = field(default_factory=list)
    quality_report: dict[str, Any] = field(default_factory=lambda: unavailable_shape_report(REASON_FAILED))
    proposed_order: list[str] | None = None

    @property
    def errors(self) -> list[dict[str, Any]]:
        """The blocking (error-severity) subset of ``issues``."""
        return error_issues(self.issues)


def _load_failure(kind: str, message: str, suggestion: str) -> PublishGateResult:
    """Build a fail-closed refusal for a file that never reached Z3 analysis."""
    return PublishGateResult(
        ok=False,
        issues=[
            {
                "item_id": None,
                "severity": "error",
                "type": kind,
                "message": message,
                "suggestion": suggestion,
            }
        ],
        quality_report=unavailable_shape_report(REASON_NOT_LOADED if kind == "load_error" else REASON_FAILED),
    )


def _analyze(
    qml_dict: dict[str, Any],
    source_label: str,
    log: logging.Logger,
    language: str | None,
) -> PublishGateResult:
    """Run Z3 static analysis on already-loaded QML and grade the result.

    The single definition of "sound". Both entry points reach it with a parsed
    document, so the verdict cannot depend on where the bytes came from.
    ``source_label`` only names the source in messages and logs.
    """
    try:
        processor = ValidationProcessor(QMLState(qml_dict), language=language)
        # deep=True runs the full validation hierarchy, including the O(items²)
        # Level 4 accumulated-dead-code pass. Publication is a deliberate,
        # infrequent action where soundness matters more than latency; the
        # interactive validate_qml_file tool keeps the default fast path.
        issues = processor.to_issues(deep=True)
    except Exception:
        # Fail closed: an analysis crash means soundness is unproven. Its text
        # is for the log: the issue is stored, and shown to whoever publishes.
        log.exception("Publish-gate Z3 analysis failed for %s", source_label)
        return _load_failure(
            "validation_error",
            f"Static validation of '{source_label}' could not be completed.",
            "Check the file structure; run validate_qml_file for details.",
        )

    # The shape informs only, so a failure to measure it is logged and said in
    # the report, and an otherwise sound questionnaire stays publishable.
    try:
        quality_report = processor.get_shape_report()
    except Exception as e:
        log.warning("Measuring the shape of %s failed: %s", source_label, e, exc_info=True)
        quality_report = unavailable_shape_report(REASON_FAILED)

    ok = not any(i.get("severity") == "error" for i in issues)
    # ``to_issues`` already computed the proposal (it fails closed into a
    # ``validation_incomplete`` there), so this reads the cached answer.
    conflicted = any(i.get("type") == "file_order_conflict" for i in issues)
    return PublishGateResult(
        ok=ok,
        issues=issues,
        quality_report=quality_report,
        proposed_order=processor.get_proposed_order().advice if conflicted else None,
    )


def evaluate_publish_gate_content(
    qml_content: str,
    *,
    source_label: str = "QML content",
    logger: logging.Logger | None = None,
    language: str | None = None,
) -> PublishGateResult:
    """Run the full publish gate on QML text held in memory.

    The real gate. Callers that already have content — a DB-canonical document,
    a synthesised merge candidate — reach soundness without a filesystem round
    trip.

    Args:
        qml_content: The QML YAML document.
        source_label: How the source is named in issue messages and logs.
        logger: Optional logger threaded into the loader/processor.
        language: The questionnaire's language when the caller holds its row;
            an "other" one turns the word-list lints into one
            ``language_not_judged`` warning (``ValidationProcessor``). The
            load itself reads no language.

    Returns:
        PublishGateResult — ``ok=False`` when publication must be refused.
    """
    log = logger or logging.getLogger(__name__)

    # Refuse a non-string before PyYAML sees it. PyYAML duck-types any object
    # exposing ``read`` as a *stream* and calls it until it returns empty — an
    # object that answers every attribute (a test double, a lazy proxy) never
    # does, so the reader grows its buffer without bound and exhausts memory
    # instead of raising. A type error must fail closed and loudly.
    if not isinstance(qml_content, str):
        return _load_failure(
            "load_error",
            f"{source_label} is {type(qml_content).__name__}, not QML text",
            "Pass the document's content as a string.",
        )

    try:
        # No qml_dir: a string load does no relative lookups, so the gate is
        # bound to no directory at all.
        loader = QMLLoader(logger=log)
        qml_dict = loader.load_from_string(qml_content)
    except Exception as e:
        # YAML syntax, JSON-schema, and qmlVersion failures all land here — a
        # structurally broken document is saveable but never publishable.
        problem = load_refusal(e)
        if problem is None:
            log.exception("%s failed to load", source_label)
            problem = "an unexpected fault, not one of the document's"
        return _load_failure(
            "load_error",
            f"{source_label} failed to load: {problem}",
            "Fix the YAML/schema errors, then run validate_qml_file until clean.",
        )

    return _analyze(qml_dict, source_label, log, language)

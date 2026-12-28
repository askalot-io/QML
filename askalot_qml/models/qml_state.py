from __future__ import annotations

import copy
import logging
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any, NotRequired, TypedDict

from askalot_common.i18n import N_, Paragraph, Sentence, gettext

from askalot_qml.models.item_proxy import shape_fault


def _now_ms() -> int:
    """Wall-clock epoch milliseconds — the timing log's only clock.

    Module-level so the whole log shares one time source (and so tests can
    drive it deterministically). Wall clock, not a monotonic counter: the
    presentation and submission moments of one answer are stamped in two
    separate HTTP requests, potentially served by different Gunicorn workers,
    so a per-process monotonic reference would not be comparable.
    """
    return int(time.time() * 1000)


#: Every degradation-warning type ``add_warning`` records, with the words a
#: page shows for it (#2166). The code is the stored identifier, read by
#: rollups and agents in English; the label is a msgid, translated where a page
#: prints it (:func:`warning_type_label`). ``add_warning`` refuses a type
#: missing here, so a new kind of degradation is named before it can be shown.
WARNING_TYPE_LABELS: dict[str, str] = {
    "codeblock": N_("Code block error"),
    "codeblock_misfit": N_("Code block left a value an item cannot hold"),
    "codeblock_fraction": N_("Code block computed a fraction"),
    "precondition": N_("Display condition could not be evaluated"),
    "postcondition": N_("Answer check could not be evaluated"),
    "precondition_unanswered_dependency": N_("Display condition reads an unanswered item"),
    "postcondition_unanswered_dependency": N_("Answer check reads an unanswered item"),
    "precondition_orphaned_answer": N_("Display condition reads an answer that is off the path"),
    "postcondition_orphaned_answer": N_("Answer check reads an answer that is off the path"),
    "item_missing": N_("Item not found"),
    "display_text": N_("Displayed text could not be filled in"),
    "roster_iterate_over": N_("Repeated-question list could not be read"),
    "roster_mask_undeclared": N_("Repeated-question list names undeclared options"),
    "external_prefill_not_external": N_("Supplied value ignored: the item takes no outside value"),
    "external_prefill_block_kind": N_("Supplied value ignored: the item is in a repeating block"),
    "external_prefill_domain": N_("Supplied value ignored: it is not a valid answer"),
    "external_prefill_postcondition": N_("Supplied value ignored: it fails the answer check"),
}


def warning_type_label(locale: str, warning_type: str) -> str:
    """The words a page shows for a stored warning type, in ``locale``.

    A warning stored before a type was renamed keeps its old code, so a code
    outside :data:`WARNING_TYPE_LABELS` reads as itself, never as a guess.
    """
    label = WARNING_TYPE_LABELS.get(warning_type)
    return gettext(locale, label) if label is not None else warning_type


#: The one warning variable that may hold a ``Sentence`` (#2194): a sandbox
#: refusal's reason (``CodeRefused.reason``), which is itself a translatable
#: sentence, possibly naming a construct that is one too. Every other variable
#: stays plain, so what a page rebuilds is never guessed from a value's shape.
_SENTENCE_SLOT = "reason"


def _stored_sentence(value: Any) -> Any:
    """The ``reason`` variable as stored JSON: a ``Sentence`` as ``{"msgid", "vars"}``
    (its own Sentence variables likewise), anything else as itself.

    A counted Sentence or a ``Paragraph`` is refused, as in any other slot:
    neither can be rebuilt from one msgid and its variables.
    """
    if isinstance(value, Paragraph) or (isinstance(value, Sentence) and value.plural_msgid is not None):
        raise TypeError("add_warning takes a singular Sentence with plain variables")
    if isinstance(value, Sentence):
        return {
            "msgid": value.msgid,
            "vars": {name: _stored_sentence(inner) for name, inner in value.variables.items()},
        }
    return value


def _rebuilt_sentence(value: Any) -> Any:
    """The inverse of :func:`_stored_sentence`; a plain value (a reason stored
    as text before #2194) is returned as it is."""
    if isinstance(value, dict) and set(value) == {"msgid", "vars"}:
        # Unpacked first: the catalog tool extracts every string literal inside
        # a ``Sentence(...)`` call, and would take a subscript's key for a msgid.
        msgid, variables = value["msgid"], value["vars"]
        return Sentence(msgid, **{name: _rebuilt_sentence(inner) for name, inner in variables.items()})
    return value


def warning_message_text(warning: dict[str, Any], locale: str) -> str:
    """A stored warning's detail as a page shows it, in ``locale`` (#2177).

    The ``Sentence`` :meth:`QMLState.add_warning` recorded is rebuilt from its
    stored ``message_msgid`` / ``message_vars`` and shown in ``locale``, its
    ``reason`` too when that was stored as a sentence (#2194); a warning stored
    before they existed reads as its stored English ``message``.
    """
    msgid = warning.get("message_msgid")
    if not msgid:
        return warning.get("message", "")
    variables = dict(warning.get("message_vars") or {})
    if _SENTENCE_SLOT in variables:
        variables[_SENTENCE_SLOT] = _rebuilt_sentence(variables[_SENTENCE_SLOT])
    return Sentence(msgid, **variables).in_locale(locale)


# Degradation-warning severities, ordered by data consequence (see add_warning).
WARNING_SEVERITIES = frozenset({"critical", "degraded", "informational"})

# The same vocabulary ranked least-to-most consequential. `add_warning`
# validates writes against the unordered WARNING_SEVERITIES; this orders that
# set so every consumer ranks 'critical' worst without re-hardcoding the scale.
# A severity added to WARNING_SEVERITIES but not here fails loudly at import —
# RuntimeError, not assert, because `python -O` strips asserts and an invariant
# that vanishes under an optimisation flag is the silent fallback this guards.
_SEVERITY_BY_CONSEQUENCE = ("informational", "degraded", "critical")
if set(_SEVERITY_BY_CONSEQUENCE) != WARNING_SEVERITIES:
    raise RuntimeError(
        f"SEVERITY_RANK is out of sync with WARNING_SEVERITIES: "
        f"ranked {sorted(_SEVERITY_BY_CONSEQUENCE)}, "
        f"vocabulary is {sorted(WARNING_SEVERITIES)}"
    )
SEVERITY_RANK: dict[str, int] = {
    severity: rank for rank, severity in enumerate(_SEVERITY_BY_CONSEQUENCE)
}


def worst_severity(severities: Iterable[str]) -> str | None:
    """The highest-consequence severity in an iterable, or None if empty.

    The single source for "which of these warnings matters most": the
    per-visit marker, the campaign rollup, and the Bronze ``_degradation``
    column all rank through here rather than re-deriving the scale.
    """
    return max(severities, key=SEVERITY_RANK.__getitem__, default=None)


# Timing-event source discriminators (R9) — what produced the answer being
# timed. Declared here, beside the log that validates them, so the drivers
# (SirWay's flow blueprint, Portor's survey capabilities, the mass-fill job,
# the external-input prefill) all spell the same four values.
#
# The distinction is what keeps a duration distribution interpretable: a
# synthetic fill answers in milliseconds and a prefill in none at all, so a
# median computed over an untagged log describes the filler, not the people.
SOURCE_RESPONDENT = "respondent"  # A person answering for themselves
SOURCE_INTERVIEWER = "interviewer"  # A person answering with an interviewer facilitating
SOURCE_EXTERNAL_PREFILL = "external_prefill"  # Injected from the respondent record at init
SOURCE_SYNTHETIC = "synthetic"  # Machine-produced (mass fill, API-driven completion)

TIMING_SOURCES = frozenset(
    {SOURCE_RESPONDENT, SOURCE_INTERVIEWER, SOURCE_EXTERNAL_PREFILL, SOURCE_SYNTHETIC}
)

# Timing-event channels — which surface put the item in front of a person.
# Orthogonal to the source: a respondent answering for themselves may do so in
# the web survey or in the AI-assisted view, and a survey can switch between
# them, so the channel is recorded per event rather than per survey. Only the
# flow service's presenting drivers state one; machine drivers (synthetic fill,
# external prefill) have no channel and their events carry no ``ch`` key.
CHANNEL_WEB = "web"  # SirWay's web survey
CHANNEL_AI = "ai"  # The respondent lane's survey view inside an AI assistant

TIMING_CHANNELS = frozenset({CHANNEL_WEB, CHANNEL_AI})


class Condition(TypedDict):
    """
    Condition structure for preconditions and postconditions.

    For preconditions: hint describes when the item is intended to show
    (useful for questionnaire design, not shown to respondents).

    For postconditions: hint contains the message shown to users when
    their answer doesn't satisfy the validation constraint, and ``invented``
    (postconditions only) marks a check derived rather than stated by the
    source. It is author metadata: no evaluation reads it.
    """

    predicate: str
    hint: NotRequired[str]
    invented: NotRequired[bool]


class ItemOption(TypedDict):
    """Option structure for radio/checkbox items."""

    value: Any
    label: str


class QuestionnaireItem(TypedDict):
    """
    Type structure for a questionnaire item.
    Items are the primary execution units in the functional flow.
    """

    # Core item properties
    id: str
    blockId: str  # Reference to the enclosing block
    kind: str  # 'Question', 'Comment', etc.
    title: str

    # Input configuration
    input: NotRequired[dict[str, Any]]  # Control type and configuration

    # Flow control
    precondition: NotRequired[list[Condition]]
    postcondition: NotRequired[list[Condition]]
    codeBlock: NotRequired[str]

    # Runtime state (added during execution)
    outcome: NotRequired[Any]  # User's answer/selection
    visited: NotRequired[bool]  # Has been shown to user


class QuestionnaireBlock(TypedDict):
    """
    Type structure for a questionnaire block.
    Blocks are logical groupings of items for organization.

    Block-level pre/postconditions stay on the block (R25, 2026-05-14) — the
    QMLLoader no longer copies them onto items during flattening. Consumers
    compose block + item conditions at evaluation time: FlowProcessor and
    StaticBuilder gate each item on (block conditions BEFORE item conditions),
    and qml_diagram_ir renders them at their natural scope.

    Roster kind extends Block with an integer bitmask `iterateOver` expression
    and a `labels` map (power-of-2 keys → display strings). The engine walks set
    bits in iterateOver from low to high, running inner items once per active bit
    whose key appears in labels. See docs/plans/2026-05-04-001-feat-roster-block-plan.md.

    Group kind (the default) asks each in-scope inner item once in canonical
    stable-Kahn order. An optional `count` (positive integer N — the loader
    rejects a non-positive value loudly) caps the block to the first N eligible
    items: a deterministic, precondition-gated first-N draw, not random
    selection. The draw order derives from the global navigation_path filtered to
    the block's members, so no per-block order is stored on the state.
    """

    id: str
    kind: NotRequired[str]  # 'Group' (default) or 'Roster'
    title: NotRequired[str]
    precondition: NotRequired[list[Condition]]
    postcondition: NotRequired[list[Condition]]
    # Roster-only fields:
    iterateOver: NotRequired[str]  # Python expression resolving to an int bitmask
    labels: NotRequired[dict[int, str]]  # power-of-2 keys → display strings
    # Group-only field:
    count: NotRequired[int]  # Group-only: optional positive integer N (first-N cap)


@dataclass(frozen=True)
class AnswerPath:
    """Which stored answers are the respondent's now, read off a walk's history.

    The one rule every reader of an answer asks (#1022, #2855): the engine's
    conditions and texts, the Roster subject, Bronze and completeness.
    """

    items: frozenset[str]
    cells: frozenset[tuple[str, int]]
    """``(item id, iteration)`` of every Roster entry."""
    iterations: frozenset[tuple[str, int]]
    """``(Roster block id, iteration)`` of every Roster entry."""

    @classmethod
    def of(cls, state: Mapping[str, Any]) -> AnswerPath:
        """The path of a walk state, or of its stored plain dict."""
        history = state.get("history", [])
        blocks = {item["id"]: item.get("_roster_block_id") for item in state.get("items", [])}
        cells = frozenset(
            (item_id, key)
            for item_id, key in zip(history, state.get("history_iter_key", []), strict=False)
            if key is not None
        )
        return cls(
            items=frozenset(history),
            cells=cells,
            iterations=frozenset(
                (block_id, key) for item_id, key in cells if (block_id := blocks.get(item_id))
            ),
        )

    def including(self, item: Mapping[str, Any], iter_key: int | None) -> AnswerPath:
        """This path with the entry being processed, which joins history afterwards."""
        if iter_key is None:
            return replace(self, items=self.items | {item["id"]})
        return AnswerPath(
            self.items | {item["id"]},
            self.cells | {(item["id"], iter_key)},
            self.iterations | {(item["_roster_block_id"], iter_key)},
        )

    def left(self, item: Mapping[str, Any], iter_key: Any) -> bool:
        """The respondent answered a Roster *item* for this person, and a
        backward edit has since taken that answer off the path. A value a
        codeBlock set there was never asked, and is not one of these."""
        return iter_key in item.get("_asked_in", ()) and (item["id"], iter_key) not in self.cells

    def holds(self, item: Mapping[str, Any], iter_key: Any) -> bool:
        """Whether the value stored for a Roster *item* and iteration counts:
        the path reaches that person, and it is not an answer that left it."""
        return (item.get("_roster_block_id"), iter_key) in self.iterations and not self.left(
            item, iter_key
        )


class QMLState(dict):
    """
    QML execution state with flat item structure and exposed types.

    Items reference their blocks rather than being nested inside them.
    Variables flow along history, not items: each history entry holds the
    variable state after that entry's codeBlock ran (see `history_state`).

    This class inherits from dict to maintain JSON serialization compatibility
    while providing type-safe access methods.
    """

    def __init__(self, state: dict[str, Any] = None):
        """
        Initialize QML state from dictionary.

        Args:
            state: Dictionary containing questionnaire data (from QML or saved state)
        """
        self.logger = logging.getLogger(__name__)
        super().__init__(state or {})

        # Ensure required fields exist
        self.setdefault("history", [])
        self.setdefault("visited_items", [])  # All items ever visited (never truncated)
        self.setdefault("blocks", [])
        self.setdefault("items", [])
        self.setdefault("variables", {})

        # O(1) lookups by id — items and blocks are loader-immutable after
        # construction (consumers mutate fields, not the lists). Each get_item
        # / get_block / get_items_by_block call previously did a full O(N)
        # scan; with N items called inside per-item loops (classify_all_items,
        # is_item_done's all_done check, the Group drawn-set walk,
        # process_item's all_drawn_visited check) the cost compounded to
        # O(N^2). The indices are rebuilt by reset() and any callsite that
        # replaces the items/blocks lists wholesale must also call
        # _rebuild_indices().
        self._rebuild_indices()

        # Degradation warnings collected during flow processing (R14, R19, R20).
        # One entry per (item, roster iteration, type) — see add_warning for the
        # record's fields and the severity scale.
        self.setdefault("warnings", [])

        # Per-answer response timing (R7-R10, R12).
        #
        #  * `response_timing`  Append-only list of timing events, one per
        #                       presentation-and-answer of an item. Written at
        #                       two different moments (presentation, then
        #                       submission) by open_timing_event /
        #                       close_timing_event below.
        #
        # Keyed by CONTENT, not by position: every event carries its own item id
        # and iteration key rather than being lockstep-indexed against
        # `history` (the way `history_iter_key` is). `pop_history` truncates
        # `history` on backward navigation while this log keeps growing, so a
        # positional pairing would misattribute every event after the first
        # back-navigation.
        #
        # Compact encoding is deliberate, not stylistic. The whole qml_state
        # JSONB column is rewritten by `upsert_survey` on EVERY navigation step,
        # so the per-event encoding is write amplification: at ~100 events a
        # verbose shape (ISO-8601 strings, spelled-out keys) costs ~23 KB per
        # survey against ~9 KB for this one. Hence epoch-millisecond integers
        # and single-letter keys:
        #
        #     i    item_id     the item that was presented
        #     k    iter_key    Roster iteration key (power-of-2 bit), None outside a Roster
        #     p    presented   epoch ms when the item was put in front of the answerer
        #     s    submitted   epoch ms when the answer came back; None while the event is open
        #     c    committed   True for an answer attempt, False when the answerer left the
        #                      item via backward navigation (time was spent, but it is not an
        #                      attempt); None while the event is open
        #     src  source      what drove the answer (R9) — respondent, interviewer,
        #                      external prefill, synthetic fill
        #     ch   channel     the surface that presented the item (``web`` or ``ai``).
        #                      Written only when the driver states one, so machine
        #                      events and events recorded before channels existed
        #                      have no ``ch`` key; read it with ``event.get("ch")``.
        #
        # `k` is a list ELEMENT, not a dict key, so JSON persistence preserves
        # its int type — no string-key coercion pass is needed here (contrast
        # `roster_outcomes` below).
        self.setdefault("response_timing", [])

        # Roster support (added in plan 2026-05-04-001 / U2).
        #
        # Storage choices, summarized:
        #
        #  * `roster_outcomes`  Per-iteration outcomes for items inside a Roster.
        #                       Shape: {block_id: {label_key: {item_id: value}}}.
        #                       label_key is the power-of-2 bit value (e.g. 1, 2, 4, 8).
        #                       Single keying scheme — no numeric-vs-list mode distinction.
        #                       Sibling map (NOT synthetic items in state['items']) so the
        #                       precomputed navigation_path invariant stays intact.
        #
        #  * `roster_iter`      Transient: which label_key the respondent is currently
        #                       answering for each block they're mid-pass on. Cleared
        #                       when the roster pass completes or on backward-exit.
        #
        #  * `roster_active_keys` The frozen sorted-low-to-high active label_keys for
        #                       the current pass. Computed once at roster entry (per
        #                       the iterateOver-evaluation invariant in the plan):
        #                       inner codeBlocks may modify outer variables, but the
        #                       active set for the current pass is fixed until exit.
        #
        #  * `history_iter_key` Parallel list to `history`, lockstep-indexed. Element
        #                       is the label_key for roster items, None for non-roster.
        #                       Chosen over a single dict-form history list (option c
        #                       in the plan's "Deferred to Implementation" section)
        #                       because get_history() can stay unchanged → all four
        #                       enumerated callsites (flow_blueprint stepper, navigate-
        #                       to-item, targetor path_data builder, survey_extractor
        #                       outcome-extraction loop) keep iterating List[str]
        #                       without any change. Legacy persisted state with
        #                       `history` but no `history_iter_key` is back-filled
        #                       below with [None]*len(history) so length stays in
        #                       lockstep without an Alembic migration.
        self.setdefault("roster_outcomes", {})
        self.setdefault("roster_iter", {})
        self.setdefault("roster_active_keys", {})
        self.setdefault("history_iter_key", [None] * len(self.get("history", [])))

        # Group `count`-cap pass state.
        #
        #  * `group_asked`    The inner item_ids that have CONSUMED an N slot
        #                     this pass (i.e. were actually presented because
        #                     their precondition held), in draw order.
        #                     Precondition-skipped items are passed over for
        #                     free and never appear here. The pass ends when
        #                     len(group_asked) == N or the eligible pool is
        #                     exhausted. Re-derived every pass — eligibility is
        #                     recomputed against current answers. There is NO
        #                     frozen per-block order: draw order comes from the
        #                     block's projection of the global navigation_path
        #                     (filter-to-block-members, preserving global
        #                     stable-Kahn order), so nothing here needs to
        #                     persist across passes.
        #                     Shape: {block_id: [item_id, ...]}.
        #
        # A Group has no per-iteration identity (unlike Roster's label-key),
        # so Group history entries use iter_key=None — `history_iter_key`
        # stays Roster-only and the parallel-list contract is unchanged.
        self.setdefault("group_asked", {})

        # External-input prefill state (QML External Inputs plan, U2).
        #
        #  * `external_provenance`  Per-item provenance marker for outcomes the
        #                           platform AUTO-ANSWERED in the walk from
        #                           an external source (respondent demographics
        #                           / custom_attributes). Shape:
        #                           {item_id: {"source": "<label>"}}. Read by
        #                           the Bronze extractor (U3) so an injected
        #                           value is distinguishable from a respondent's
        #                           own answer (R12). A normal answer is absent
        #                           here (unmarked). The `source` is a
        #                           human-readable mapping label (e.g.
        #                           "custom_attributes.rotate_out"), NOT the PII
        #                           value itself.
        #  * `external_inputs_applied`  One-shot sentinel: True once the U2
        #                           resolver has run for this survey. Both
        #                           runtimes re-construct the FlowProcessor on
        #                           every call, so the resolver checks this
        #                           before applying to avoid re-injecting (and
        #                           re-running external codeBlocks) on a
        #                           re-entrant init.
        #  * `external_values`     {item_id: [value, source label]}, held from
        #                           init for the walk's whole life, a completed
        #                           one included: a backward edit, after the
        #                           end too, can take an item off the path and
        #                           bring it back.
        self.setdefault("external_provenance", {})

        # Restore int keys for roster_outcomes after a JSON roundtrip. JSON
        # object keys are always strings, so a state that was persisted with
        # `{block_id: {1: {...}}}` comes back as `{block_id: {"1": {...}}}`.
        # Accessors and direct-dict callers (tests, FlowProcessor snapshot/
        # restore) expect native int keys, so re-key once at construction.
        # Non-digit keys are left untouched so we don't mangle unrelated data.
        for block_id, iter_map in list(self.get("roster_outcomes", {}).items()):
            if not isinstance(iter_map, dict):
                continue
            rekeyed: dict[Any, Any] = {}
            for k, v in iter_map.items():
                if isinstance(k, str) and k.lstrip("-").isdigit():
                    rekeyed[int(k)] = v
                else:
                    rekeyed[k] = v
            self["roster_outcomes"][block_id] = rekeyed

        # Variable state chain (#1021). A codeBlock variable lives in the state
        # of the HISTORY ENTRY that produced it, never on an item:
        #
        #  * `init_variables`  What codeInit left, the state before the first
        #                      entry.
        #  * `history_state`   Parallel list to `history`, lockstep-indexed like
        #                      `history_iter_key`. Entry i is
        #                      {"vars": {...}, "unknown": [names],
        #                       "outcome_undo": {item_id: [outcome, visited, written, asked]}}:
        #                      the variables after entry i's codeBlock ran, the
        #                      subset of them computed from an unanswered item
        #                      (#1044), and the prior value of every OTHER item's
        #                      outcome that codeBlock overwrote, beside the value
        #                      it wrote.
        #
        # An entry is created by cloning its predecessor's state when the walk
        # reaches the item (add_to_history), and replaced when the item is
        # processed. So the state an item sees is derived from the items that
        # actually ran before it: a value no longer produced is absent, not
        # stale, and truncating history IS the rollback — truncate_history also
        # replays `outcome_undo`, because a codeBlock-written outcome lives on the
        # item, not in the entry. A respondent's own answer is never in an undo
        # log; history truncation already takes it off the path.
        if "history_state" not in self and self.get("navigation_path"):
            self._upgrade_item_contexts()
        self.setdefault("init_variables", {})
        self.setdefault("history_state", [])

        # Repair length drift defensively. If a future bug ever stores history without
        # updating history_iter_key (or vice versa) we'd silently misattribute
        # iter_keys; keep both in lockstep here so all downstream callers can rely
        # on `history[i]` and `history_iter_key[i]` being paired.
        history_len = len(self.get("history", []))
        if len(self["history_iter_key"]) < history_len:
            self["history_iter_key"].extend([None] * (history_len - len(self["history_iter_key"])))
        elif len(self["history_iter_key"]) > history_len:
            self["history_iter_key"] = self["history_iter_key"][:history_len]
        while len(self["history_state"]) < history_len:
            self["history_state"].append(self._clone_entry(self["history_state"][-1:]))
        del self["history_state"][history_len:]

    def remove_values_no_answer_holds(self) -> list[str]:
        """Take every value its item cannot hold (``shape_fault``) out of the
        answers of a stored state, and name the items (#2763).

        ``ItemProxy`` refuses such a value where a codeBlock assigns it, so only
        a walk saved by an engine that let it through holds one, and every step
        of that walk would raise while building the item's proxy. The item reads
        as unanswered, and the caller records it (``FlowProcessor``). The Roster
        cells and both sides of the undo log go with it, so neither a re-entered
        iteration nor a step back restores the value, and a step back still
        finds its own write and restores the answer the code replaced. An item
        the walk never showed is unvisited again: only the write had marked it
        visited, and with the value gone it is still to be asked."""
        removed: dict[str, None] = {}

        def kept(item_id: str, value: Any) -> Any:
            item = self.get_item(item_id)
            if item is None or shape_fault(item, value) is None:
                return value
            removed[item_id] = None
            return None

        misfits = [
            item for item in self.get_items() if kept(item.get("id"), item.get("outcome")) is not item.get("outcome")
        ]
        # Read only where something misfits: every processor over a stored
        # state runs this, and a sound state has nothing to place on the path.
        shown = set(self.get_history_with_iter()) if misfits else set()
        walked = {(self.get_item(item_id) or {}).get("_roster_block_id") for item_id, _ in shown}
        for item in misfits:
            item["outcome"] = None
            block_id = item.get("_roster_block_id")
            iter_key = self.get_current_roster_iter(block_id) if block_id else None
            # After its pass a Roster item's flag says the pass is over; before
            # it, only the write had set the flag.
            over = block_id is not None and iter_key is None and block_id in walked
            if (item["id"], iter_key) not in shown and not over:
                item["visited"] = False
        for iterations in self["roster_outcomes"].values():
            for cells in iterations.values():
                for item_id in [i for i, value in cells.items() if kept(i, value) is not value]:
                    del cells[item_id]
        for entry in self["history_state"]:
            for item_id, undo in entry["outcome_undo"].items():
                undo[0], undo[2] = kept(item_id, undo[0]), kept(item_id, undo[2])
        return list(removed)

    def _upgrade_item_contexts(self) -> None:
        """Build the state chain for a survey persisted with per-item contexts.

        That shape broadcast every processed item's variables into the
        `context` of each later item, so the context an item holds is the
        merged state it was reached with. Entry i therefore takes the context
        of the item entry i+1 names. The last entry's item holds the state it
        was reached with, which lacks its own codeBlock's output once it has
        been answered, so a visited last item takes the context of the item
        after it on `navigation_path` — the one that received its broadcast.
        The survey sees exactly the variables it saw before the upgrade, and
        only the next backward edit starts deriving state the new way.
        """
        items = {item.get("id"): item for item in self.get("items", [])}
        history = self.get("history", [])
        path = self.get("navigation_path", [])

        def context_of(item_id: str | None) -> dict[str, Any]:
            return copy.deepcopy((items.get(item_id) or {}).get("context") or {})

        def after_last(item_id: str) -> str:
            if (items.get(item_id) or {}).get("visited") and item_id in path:
                position = path.index(item_id)
                if position + 1 < len(path):
                    return path[position + 1]
            return item_id

        first = history[0] if history else next(iter(items), None)
        self["init_variables"] = context_of(first)
        self["history_state"] = [
            {
                "vars": context_of(history[i + 1] if i + 1 < len(history) else after_last(item_id)),
                "unknown": [],
                "outcome_undo": {},
            }
            for i, item_id in enumerate(history)
        ]
        for item in items.values():
            item.pop("context", None)

    def _rebuild_indices(self) -> None:
        """Rebuild the id→item / id→block / blockId→[items] / kind→[blocks]
        indices.

        Call after any wholesale replacement of ``self["items"]`` or
        ``self["blocks"]``; field-level mutation on already-indexed dicts is
        safe because the indices store references, not copies.
        """
        self._item_index: dict[str, QuestionnaireItem] = {
            item["id"]: item for item in self.get_items() if "id" in item
        }
        self._block_index: dict[str, QuestionnaireBlock] = {
            block["id"]: block for block in self.get_blocks() if "id" in block
        }
        self._items_by_block: dict[str, list[QuestionnaireItem]] = {}
        for item in self.get_items():
            block_id = item.get("blockId")
            if block_id is not None:
                self._items_by_block.setdefault(block_id, []).append(item)
        # Cache by kind so process_item's pass-state-clearing loop can skip
        # whole branches when no Roster/Group blocks exist.
        self._blocks_by_kind: dict[str, list[QuestionnaireBlock]] = {}
        for block in self.get_blocks():
            kind = block.get("kind")
            if kind is not None:
                self._blocks_by_kind.setdefault(kind, []).append(block)

    def get_blocks_by_kind(self, kind: str) -> list[QuestionnaireBlock]:
        """Get blocks of a specific kind. O(1) via _blocks_by_kind.

        Returns an empty list when no blocks of that kind exist; callers can
        rely on the empty-list short-circuit to skip whole-pass branches
        (process_item's pass-state-clearing loop is the canonical caller).
        """
        return list(self._blocks_by_kind.get(kind, ()))

    def __str__(self) -> str:
        """String representation of the state."""
        return f"QMLState(items={len(self.get_items())}, blocks={len(self.get_blocks())})"

    def __repr__(self) -> str:
        """Detailed representation of the state."""
        return f"QMLState({super().__repr__()})"

    # Block access methods
    def get_blocks(self) -> list[QuestionnaireBlock]:
        """Get all block definitions."""
        return self.get("blocks", [])

    def get_block(self, block_id: str) -> QuestionnaireBlock | None:
        """Get a block by its ID. O(1) via _block_index."""
        return self._block_index.get(block_id)

    # Item access methods
    def get_items(self) -> list[QuestionnaireItem]:
        """
        Get all items in flat structure.

        Returns:
            List of all items with their blockId references
        """
        return self.get("items", [])

    def get_all_items(self) -> list[QuestionnaireItem]:
        """
        Alias for get_items() — returns the flat list of all items.

        Returns:
            List of all items
        """
        return self.get_items()

    def get_item(self, item_id: str) -> QuestionnaireItem | None:
        """Get an item by its ID. O(1) via _item_index."""
        return self._item_index.get(item_id)

    def get_items_by_block(self, block_id: str) -> list[QuestionnaireItem]:
        """Get items in the specified block. O(1) via _items_by_block.

        Returns a fresh list so callers can mutate it without disturbing the
        index; the items themselves remain shared references.
        """
        return list(self._items_by_block.get(block_id, ()))

    # Code access
    def get_code_init(self) -> str:
        """Get the initialization code for the questionnaire."""
        return self.get("codeInit", "")

    # Runtime state methods
    def add_to_history(self, item_id: str, iter_key: int | None = None) -> None:
        """
        Add an item to navigation history.

        Roster-aware: pass `iter_key` (the active Roster label-key, a positive
        power of 2) when the item is being shown inside a roster iteration. The
        value is stored in the parallel `history_iter_key` list keyed lockstep
        with `history`. Non-roster items get `iter_key=None` (the default).

        Args:
            item_id: The item identifier to add
            iter_key: Roster label-key for this iteration, or None for non-roster
        """
        self.setdefault("history", []).append(item_id)
        self.setdefault("history_iter_key", []).append(iter_key)
        # Pull-at-reach: the new entry starts from the state of the entry that
        # actually ran before it, whatever navigation_path position it holds.
        states = self.setdefault("history_state", [])
        states.append(self._clone_entry(states[-1:]))

    def _clone_entry(self, predecessor: list[dict[str, Any]]) -> dict[str, Any]:
        """A fresh history entry carrying *predecessor*'s variables and marks
        (a one-element list, empty for the first entry → `init_variables`)."""
        if predecessor:
            source = predecessor[0]
            return {
                "vars": copy.deepcopy(source["vars"]),
                "unknown": list(source["unknown"]),
                "outcome_undo": {},
            }
        return {
            "vars": copy.deepcopy(self.get("init_variables", {})),
            "unknown": [],
            "outcome_undo": {},
        }

    def entry_index(self, item_id: str, iter_key: int | None) -> int | None:
        """Index of the LAST history entry for `(item_id, iter_key)`, or None."""
        history = self.get("history", [])
        iter_keys = self.get("history_iter_key", [])
        for idx in range(len(history) - 1, -1, -1):
            if history[idx] == item_id and iter_keys[idx] == iter_key:
                return idx
        return None

    def state_before(self, idx: int) -> dict[str, Any]:
        """The entry the state at history index *idx* derives from: entry
        idx-1, or the codeInit state for the first entry. Returned by
        reference — callers copy before mutating."""
        if idx > 0:
            return self["history_state"][idx - 1]
        return {"vars": self.get("init_variables", {}), "unknown": [], "outcome_undo": {}}

    def tail_state(self) -> dict[str, Any]:
        """The state the walk is at now: the last history entry's, or codeInit's."""
        return self.state_before(len(self.get("history_state", [])))

    def undo_entry_outcomes(self, idx: int) -> None:
        """Restore every outcome entry *idx*'s codeBlock overwrote, and empty its log.

        An outcome that no longer holds the value the codeBlock wrote was
        replaced since — by a respondent's answer or a later entry's codeBlock —
        and is left alone: the undo rolls back the write, not what followed it.

        A Roster entry's write to an item of its own block also landed in that
        iteration's `roster_outcomes` cell (the snapshot after `process_item`),
        so the cell is rolled back the same way; otherwise re-entering the
        iteration restored the undone write from it. The live `item['outcome']`
        may show another iteration; whoever re-enters an iteration afterwards
        reloads it from the cells (`FlowProcessor._resume_roster_iteration`).
        """
        entry = self["history_state"][idx]
        iter_key = self["history_iter_key"][idx]
        entry_item = self.get_item(self["history"][idx])
        roster_block = entry_item.get("_roster_block_id") if entry_item else None
        for item_id, (outcome, visited, written, *asked) in entry["outcome_undo"].items():
            item = self.get_item(item_id)
            if item is None:
                continue
            if any(asked):
                self.mark_asked(item, iter_key if item.get("_roster_block_id") else None)
            if (
                iter_key is not None
                and roster_block is not None
                and item.get("_roster_block_id") == roster_block
            ):
                if self.get_roster_outcome(roster_block, iter_key, item_id) == written:
                    self._put_roster_cell(roster_block, iter_key, item_id, outcome)
            if item.get("outcome") == written:
                item["outcome"] = outcome
                item["visited"] = visited
        entry["outcome_undo"] = {}

    def truncate_history(self, length: int) -> list[tuple]:
        """Cut history to its first *length* entries; return the removed
        `(item_id, iter_key)` pairs, oldest first.

        The one way to shorten history from the middle-out: the three
        parallel lists stay in lockstep, and each removed entry's codeBlock
        outcome writes are undone newest first, so the state is what it was
        when the surviving tail entry was current.
        """
        history = self.get("history", [])
        removed = self.get_history_with_iter()[length:]
        for idx in range(len(history) - 1, length - 1, -1):
            self.undo_entry_outcomes(idx)
        del history[length:]
        del self["history_iter_key"][length:]
        del self["history_state"][length:]
        self._leave_roster_passes({item_id for item_id, _ in removed})
        return removed

    def _leave_roster_passes(self, removed: set[str]) -> None:
        """End the pass of every Roster the cut left without an entry, so the
        walk enters it again from its first iteration with a fresh mask. A pass
        left open resumed at the person it had reached and never asked the ones
        before again, whose answers had just left the path; one entered for
        nobody kept its empty mask."""
        for block in self.get_blocks_by_kind("Roster"):
            members = self.get_items_by_block(block["id"])
            ids = {item["id"] for item in members}
            if ids.isdisjoint(self["history"]) and (
                ids & removed or self.get_roster_active_keys(block["id"]) is not None
            ):
                for item in members:
                    item["visited"] = False
                self.clear_roster_iter_state(block["id"])

    @staticmethod
    def mark_asked(item: QuestionnaireItem, iter_key: int | None) -> None:
        """Tag *item*'s value (in one Roster iteration) as the respondent's answer."""
        item["_asked"] = True
        if iter_key is not None and iter_key not in item.setdefault("_asked_in", []):
            item["_asked_in"].append(iter_key)

    @staticmethod
    def unmark_asked(item: QuestionnaireItem, iter_key: int | None) -> bool:
        """Untag a value a codeBlock replaced; whether it was tagged."""
        if iter_key is None:
            return bool(item.pop("_asked", False))
        if iter_key not in item.get("_asked_in", ()):
            return False
        item["_asked_in"].remove(iter_key)
        return True

    def remove_history_entries(self, item_id: str) -> None:
        """Drop every history entry for *item_id* in place (capped-Group
        eviction). Later entries keep the state they were derived with."""
        keep = [i for i, hid in enumerate(self.get("history", [])) if hid != item_id]
        for key in ("history", "history_iter_key", "history_state"):
            self[key] = [self[key][i] for i in keep]

    def pop_history(self) -> tuple | None:
        """
        Pop the last (item_id, iter_key) pair from history.

        Returns the tuple `(item_id, iter_key)` for the popped entry, or None
        if history is empty. Centralized here so backward-navigation callers
        can't drift out of lockstep between `history` and `history_iter_key`.
        """
        history = self.get("history", [])
        if not history:
            return None
        return self.truncate_history(len(history) - 1)[0]

    def get_history(self) -> list[str]:
        """
        Get navigation history (item IDs only, lockstep with `history_iter_key`).

        Backward-compat shape: returns List[str]. Roster-aware consumers that need
        the iteration context for each entry should call `get_history_with_iter()`.
        """
        return self.get("history", [])

    def get_history_with_iter(self) -> list[tuple]:
        """
        Get navigation history paired with iteration keys.

        Returns a list of `(item_id, iter_key)` tuples. Non-roster entries carry
        `iter_key=None`. Used by FlowProcessor for roster-aware backward navigation
        (it needs to know which iteration to restore when popping a roster entry).
        """
        history = self.get("history", [])
        iter_keys = self.get("history_iter_key", [])
        return [
            (item_id, iter_keys[i] if i < len(iter_keys) else None)
            for i, item_id in enumerate(history)
        ]

    # Visited items methods (for direct navigation)
    def add_to_visited(self, item_id: str) -> None:
        """
        Add an item to the visited items set.
        Unlike history, visited_items is never truncated.

        Args:
            item_id: The item identifier to add
        """
        if "visited_items" not in self:
            self["visited_items"] = []
        if item_id not in self["visited_items"]:
            self["visited_items"].append(item_id)

    def get_visited_items(self) -> list[str]:
        """Get all visited items (never truncated, unlike history)."""
        return self.get("visited_items", [])

    def is_item_visited(self, item_id: str) -> bool:
        """Check if an item has ever been visited."""
        return item_id in self.get_visited_items()

    def reset(self) -> None:
        """
        Reset the QML state to its initial state.

        Clears all runtime state including:
        - Navigation path (triggers re-initialization with initCode)
        - Navigation history
        - Visited items
        - Warnings
        - Response timing log
        - Cached diagrams
        - Item outcomes and visited status; the variable state chain

        After reset, the FlowProcessor will re-initialize the questionnaire,
        including re-running the initCode block with fresh context.
        """
        # Clear navigation state
        self["history"] = []
        self["history_iter_key"] = []
        self["history_state"] = []
        self["init_variables"] = {}
        self["visited_items"] = []
        self["warnings"] = []
        self["response_timing"] = []

        # Clear roster runtime state. `roster_outcomes` is per-iteration answer
        # storage; `roster_iter` and `roster_active_keys` are transient pass state.
        self["roster_outcomes"] = {}
        self["roster_iter"] = {}
        self["roster_active_keys"] = {}

        # Clear Group `count`-cap runtime state. `group_asked` is the per-pass
        # drawn-slot list — wholly transient.
        self["group_asked"] = {}

        # Clear external-input prefill state so a reset re-injects from source
        # (the sentinel and per-item provenance markers must not survive a
        # wholesale outcome reset — the resolver re-runs on the next init).
        self["external_provenance"] = {}
        self.pop("external_values", None)
        self.pop("external_inputs_applied", None)

        # Clear navigation_path to trigger re-initialization in FlowProcessor
        # This ensures initCode is re-run with empty outcomes and fresh context
        self.pop("navigation_path", None)

        # Clear runtime state from all items
        for item in self.get_items():
            # Remove runtime fields
            for field in ("outcome", "visited", "_asked", "_asked_in", "_outcome_iter"):
                item.pop(field, None)

    def set_current_item(self, item_id: str) -> None:
        """
        Set the current active item.

        Args:
            item_id: The item identifier
        """
        self["current_item_id"] = item_id

    def get_current_item_id(self) -> str | None:
        """Get the current active item ID."""
        return self.get("current_item_id")

    # Navigation path methods
    def set_navigation_path(self, path: list[str]) -> None:
        """
        Set the pre-computed navigation path from Z3 topology analysis.

        Args:
            path: List of item IDs in topological order
        """
        self["navigation_path"] = path

    def get_navigation_path(self) -> list[str]:
        """Get the pre-computed navigation path."""
        return self.get("navigation_path", [])

    def get_navigation_index(self) -> dict[str, int]:
        """Return an ``{item_id: position}`` map for the navigation path.

        Cached and invalidated by the navigation_path list identity, so a
        wholesale path replacement (set_navigation_path / re-init) rebuilds it
        but field mutations on items do not. Callers that previously did
        ``nav_path.index(item_id)`` (O(N), making a full survey O(N^2)) use
        this for an O(1) position lookup with identical semantics — the index
        of the FIRST occurrence (``dict`` keeps the first write per key, and
        navigation_path entries are unique).
        """
        path = self.get_navigation_path()
        cached = getattr(self, "_nav_index", None)
        if cached is not None and self.__dict__.get("_nav_index_path_id") == id(path):
            return cached
        index = {item_id: pos for pos, item_id in enumerate(path)}
        self._nav_index = index
        self._nav_index_path_id = id(path)
        return index

    # ------------------------------------------------------------------
    # Roster outcome storage
    # ------------------------------------------------------------------
    #
    # Per-iteration outcomes for items inside a Roster are kept in a sibling
    # `roster_outcomes` map (NOT mixed into `state['items']`). The accessors below
    # are the ONLY way FlowProcessor / SurveyExtractor / ItemProxy should touch
    # roster_outcomes — direct dict mutation risks silent shape drift.

    def set_roster_outcome(self, block_id: str, iter_key: int, item_id: str, value: Any) -> None:
        """Record an inner-roster item's outcome for a specific iteration."""
        block_bucket = self.setdefault("roster_outcomes", {}).setdefault(block_id, {})
        iter_bucket = block_bucket.setdefault(iter_key, {})
        iter_bucket[item_id] = value

    def _put_roster_cell(self, block_id: str, iter_key: int, item_id: str, value: Any) -> None:
        """Set one cell, or drop it for ``None``: the snapshot stores no empty
        cell, so an undone write to an item the iteration left empty leaves none."""
        if value is None:
            self.get("roster_outcomes", {}).get(block_id, {}).get(iter_key, {}).pop(item_id, None)
        else:
            self.set_roster_outcome(block_id, iter_key, item_id, value)

    def get_roster_outcome(self, block_id: str, iter_key: int, item_id: str) -> Any:
        """Read one (block, iter, item) cell. Returns None if any level is missing."""
        return self.get("roster_outcomes", {}).get(block_id, {}).get(iter_key, {}).get(item_id)

    def get_roster_outcomes_for_iter(self, block_id: str, iter_key: int) -> dict[str, Any]:
        """All inner-item outcomes for one iteration of one block. Empty dict if absent."""
        return self.get("roster_outcomes", {}).get(block_id, {}).get(iter_key, {})

    def get_roster_outcomes_for_item(self, block_id: str, item_id: str) -> dict[int, Any]:
        """
        All iterations' outcomes for a single inner item, keyed by label_key.

        This is the dict-shape ItemProxy exposes via `q.outcomes` for outside-roster
        reads (e.g., `q_satisfaction.outcomes[4]` from a post-roster codeBlock to
        read the Dinner iteration's value).
        """
        block_bucket = self.get("roster_outcomes", {}).get(block_id, {})
        return {
            label_key: per_iter.get(item_id)
            for label_key, per_iter in block_bucket.items()
            if item_id in per_iter
        }

    def roster_subject(self, block_id: str, iter_key: int) -> str | None:
        """What the respondent answered to a Roster's ``subjectFrom`` item for one iteration.

        The item may sit in this Roster or in an earlier one over the same label
        keys, as a household's names asked once serve its later Rosters (#2859).
        ``None`` when it names no Roster item, when it has no answer yet, and
        when that answer is off the path (#2855): the caller then shows the
        iteration's static label.
        """
        subject_from = (self.get_block(block_id) or {}).get("subjectFrom")
        item = self.get_item(subject_from) if subject_from else None
        source = (item or {}).get("_roster_block_id")
        if source is None or not AnswerPath.of(self).holds(item, iter_key):
            return None
        value = self.get_roster_outcome(source, iter_key, subject_from)
        return None if value in (None, "") else str(value)

    def clear_roster_iter_state(self, block_id: str) -> None:
        """Clear transient pass state (current iter + frozen active keys) on roster exit."""
        self.get("roster_iter", {}).pop(block_id, None)
        self.get("roster_active_keys", {}).pop(block_id, None)

    def get_current_roster_iter(self, block_id: str) -> int | None:
        """Which label_key the respondent is currently answering, if mid-pass on this block."""
        return self.get("roster_iter", {}).get(block_id)

    def set_current_roster_iter(self, block_id: str, iter_key: int) -> None:
        """Record the active label_key for the current roster iteration in progress."""
        self.setdefault("roster_iter", {})[block_id] = iter_key

    def get_roster_active_keys(self, block_id: str) -> list[int] | None:
        """Frozen sorted-low-to-high active label_keys for the current pass, or None if not yet entered."""
        return self.get("roster_active_keys", {}).get(block_id)

    def set_roster_active_keys(self, block_id: str, keys: list[int]) -> None:
        """Freeze the active-keys list at roster entry (per the iterateOver-evaluation invariant)."""
        self.setdefault("roster_active_keys", {})[block_id] = list(keys)

    # ------------------------------------------------------------------
    # Group `count`-cap pass state
    # ------------------------------------------------------------------
    #
    # `group_asked` is the per-pass list of inner items that consumed an N slot
    # (precondition-true at draw time). There is NO frozen per-block order:
    # draw order derives from the block's projection of the global
    # navigation_path. These accessors are the ONLY supported way FlowProcessor
    # / cross-consumers touch the map.

    def get_group_asked(self, block_id: str) -> list[str]:
        """Inner item_ids that consumed an N slot this pass (draw order). Empty if none."""
        return self.get("group_asked", {}).get(block_id, [])

    def has_group_pass(self, block_id: str) -> bool:
        """True if a Group `count`-cap pass is currently ACTIVE for this block.

        Distinguishes "pass entered, drawn set computed (possibly empty —
        degenerate pass)" from "pass not entered / cleared on exit". This is
        the per-pass sentinel — the analogue of Roster's
        ``get_roster_active_keys(...) is not None``.
        """
        return block_id in self.get("group_asked", {})

    def set_group_asked(self, block_id: str, item_ids: list[str]) -> None:
        """Record the per-pass drawn-slot list (re-derived each pass from the
        navigation_path projection)."""
        self.setdefault("group_asked", {})[block_id] = list(item_ids)

    def clear_group_pass_state(self, block_id: str) -> None:
        """Clear the per-pass drawn-slot list on Group exit."""
        self.get("group_asked", {}).pop(block_id, None)

    # ------------------------------------------------------------------
    # External-input prefill state (QML External Inputs plan, U2)
    # ------------------------------------------------------------------

    def set_external_provenance(self, item_id: str, source: str) -> None:
        """Mark an item's outcome as externally supplied, recording its source.

        Called at the auto-answer seam (U2 resolver) after a successful
        ``process_item``. ``source`` is a non-PII mapping label — the respondent
        field / ``custom_attributes`` key the value came from — never the value.
        """
        self.setdefault("external_provenance", {})[item_id] = {"source": source}

    def clear_external_provenance(self, item_id: str) -> None:
        """Drop an item's provenance marker."""
        self.get("external_provenance", {}).pop(item_id, None)

    def get_external_provenance(self, item_id: str) -> dict[str, Any] | None:
        """The provenance marker for an item, or None if it was not prefilled."""
        return self.get("external_provenance", {}).get(item_id)

    def is_externally_supplied(self, item_id: str) -> bool:
        """True iff this item's outcome was auto-answered from an external source."""
        return item_id in self.get("external_provenance", {})

    def hold_external_value(self, item_id: str, value: Any, source: str) -> None:
        """Keep a value the platform holds for *item_id* until the walk reaches it."""
        self.setdefault("external_values", {})[item_id] = [value, source]

    def held_external_value(self, item_id: str) -> list[Any] | None:
        """``[value, source label]`` held for an item, or None."""
        return self.get("external_values", {}).get(item_id)

    def drop_external_value(self, item_id: str) -> None:
        """Forget an item's held value: its check refused it, or somebody answered."""
        self.get("external_values", {}).pop(item_id, None)

    def external_inputs_applied(self) -> bool:
        """True once the U2 resolver has run for this survey (re-entrancy guard)."""
        return bool(self.get("external_inputs_applied", False))

    def mark_external_inputs_applied(self) -> None:
        """Set the one-shot sentinel so a re-entrant init does not re-inject."""
        self["external_inputs_applied"] = True

    # ------------------------------------------------------------------
    # Per-answer response timing (R7-R10, R12)
    # ------------------------------------------------------------------
    #
    # The log is APPEND-ONLY: backward navigation closes an event as
    # uncommitted, it never removes one. An item answered, revisited, and
    # re-answered therefore carries several events, which is what makes
    # per-attempt durations and attempt counts recoverable. See the
    # `response_timing` block in __init__ for the event encoding.

    def current_iter_key(self, item_id: str) -> int | None:
        """The Roster iteration this item is currently being answered for.

        None outside a Roster pass, and for an item the state has no record of.
        Single-sited because every timing seam — the presentation endpoints, the
        navigation endpoints, and ``process_item`` — must derive the event's key
        the same way; a seam that derived it differently would open an event no
        other seam could ever close.
        """
        item = self.get_item(item_id)
        block_id = item.get("blockId") if item else None
        return self.get_current_roster_iter(block_id) if block_id else None

    def _find_open_timing_event(self, item_id: str, iter_key: int | None) -> dict[str, Any] | None:
        """The still-open event for this (item, iteration), or None.

        Open means presented but not yet submitted (``s`` is None). Scans from
        the end because the event being looked for is, in every runtime path,
        the most recent one for that pair.
        """
        for event in reversed(self.get("response_timing", [])):
            if event["i"] == item_id and event["k"] == iter_key and event["s"] is None:
                return event
        return None

    def open_timing_event(
        self, item_id: str, iter_key: int | None, source: str, *, channel: str | None = None
    ) -> None:
        """Stamp the presentation moment for an item — once per (item, iteration).

        Idempotent by design, and that is load-bearing: the flow's current-item
        endpoint is a GET that re-runs on every page render, refresh, and
        resume. A second call while the pair is still open keeps the ORIGINAL
        presentation moment, so a respondent who refreshes twice does not have
        their own clock reset under them. Re-stamping would systematically
        under-report duration while still producing entirely plausible numbers,
        which is why this guard lives here rather than in each caller.

        Args:
            item_id: The item being presented.
            iter_key: Roster iteration key (power-of-2 bit); None outside a Roster.
            source: What drives this answer (R9), one of ``TIMING_SOURCES``.
                Required — the caller's driver knows it and there is no
                defensible default.
            channel: The surface presenting the item, one of
                ``TIMING_CHANNELS``, or None for a driver that presents nothing
                (synthetic fill, external prefill). The flow service requires
                it of every presenting caller; None here writes no ``ch`` key.
                Like the presentation moment, it is fixed by whichever seam
                opened the event first.
        """
        if source not in TIMING_SOURCES:
            # Loud, for the same reason add_warning refuses an unknown severity:
            # source is what separates human timing from machine timing, so a
            # typo would quietly pull synthetic fills into a respondent-duration
            # median that still looks entirely plausible.
            raise ValueError(
                f"Unknown timing source {source!r}; expected one of {sorted(TIMING_SOURCES)}"
            )
        if channel is not None and channel not in TIMING_CHANNELS:
            raise ValueError(
                f"Unknown timing channel {channel!r}; expected one of {sorted(TIMING_CHANNELS)}"
            )

        if self._find_open_timing_event(item_id, iter_key) is not None:
            return
        event: dict[str, Any] = {
            "i": item_id,
            "k": iter_key,
            "p": _now_ms(),
            "s": None,
            "c": None,
            "src": source,
        }
        if channel is not None:
            event["ch"] = channel
        self.setdefault("response_timing", []).append(event)

    def close_timing_event(self, item_id: str, iter_key: int | None, committed: bool) -> None:
        """Stamp the submission moment on this (item, iteration)'s open event.

        Timestamps are recorded verbatim (R8) — no cap, trim, or idle
        adjustment. A long span is a real observation about the respondent, and
        deciding what counts as implausible belongs to the analysis layer that
        can see the distribution, not to the capture point.

        Args:
            item_id: The item being left.
            iter_key: Roster iteration key (power-of-2 bit); None outside a Roster.
            committed: True when this was an answer attempt; False when the
                answerer left via backward navigation — the time was genuinely
                spent (so the event stays, feeding visit totals) but it does not
                count as an attempt.
        """
        event = self._find_open_timing_event(item_id, iter_key)
        if event is None:
            # No open event means a submission seam fired without a matching
            # presentation seam. Nothing to stamp, and inventing a presentation
            # moment would fabricate a duration — log it so the gap is
            # detectable rather than silently absent from the log.
            self.logger.warning(
                "close_timing_event: no open timing event for item=%s iter_key=%s",
                item_id,
                iter_key,
            )
            return
        event["s"] = _now_ms()
        event["c"] = committed

    def discard_open_timing_event(self, item_id: str, iter_key: int | None) -> None:
        """Remove the open event of a supplied value its item refused.

        The one removal from the log: nobody was shown the item, so the event
        is no presentation, and left open it would carry the prefill's source
        onto the answer the respondent then gives.
        """
        event = self._find_open_timing_event(item_id, iter_key)
        if event is not None and event["src"] == SOURCE_EXTERNAL_PREFILL:
            self["response_timing"] = [e for e in self["response_timing"] if e is not event]

    def install_synthetic_timing(
        self,
        pairs: list[tuple[str, int | None]],
        spans_ms: list[int],
        end_at_ms: int | None = None,
    ) -> None:
        """Replace the timing log with a coherent synthetic timeline.

        Generated answers get generated durations. The live seams cannot supply
        them: a machine driver opens and closes an event inside one call, so
        every span it records is zero — honest, but it leaves a mass-filled
        tenant unable to show what the timeline looks like at all.

        Spans are laid end-to-end backwards from ``end_at_ms`` (normally the
        survey's completion moment), so the events read as one sitting rather
        than as overlapping intervals that no respondent could have produced.

        A supplied answer (``SOURCE_EXTERNAL_PREFILL``) keeps its own event ahead
        of the timeline: the fill did not generate it, and no person measured it.

        Refuses to touch a log containing any other event. That is the
        load-bearing guard: without it this method could overwrite a real
        respondent's measured timing with invented numbers that look exactly as
        plausible, and nothing downstream could tell the difference. Every event
        it writes is tagged ``SOURCE_SYNTHETIC``, which keeps the analysis layer
        excluding them from speeder detection and duration medians.

        Args:
            pairs: (item_id, iter_key) in the order they were answered.
            spans_ms: Duration for each pair; must be the same length.
            end_at_ms: Epoch ms the last span ends at; defaults to now, which
                is what a fill job wants. A backfill of historical surveys
                passes the survey's own completion moment instead, so the
                timeline does not claim the answers were given during the
                backfill run.

        Raises:
            ValueError: On a length mismatch, or when the existing log holds an
                event a person made.
        """
        if len(pairs) != len(spans_ms):
            raise ValueError(
                f"pairs and spans_ms must align; got {len(pairs)} pairs, {len(spans_ms)} spans"
            )

        existing = self.get("response_timing", [])
        supplied = [event for event in existing if event.get("src") == SOURCE_EXTERNAL_PREFILL]
        foreign = {event.get("src") for event in existing} - {
            SOURCE_SYNTHETIC,
            SOURCE_EXTERNAL_PREFILL,
        }
        if foreign:
            raise ValueError(
                f"refusing to synthesize timing over measured events from {sorted(foreign)}"
            )

        events = []
        cursor = _now_ms() if end_at_ms is None else end_at_ms
        for (item_id, iter_key), span in zip(reversed(pairs), reversed(spans_ms), strict=True):
            events.append(
                {
                    "i": item_id,
                    "k": iter_key,
                    "p": cursor - span,
                    "s": cursor,
                    "c": True,
                    "src": SOURCE_SYNTHETIC,
                }
            )
            cursor -= span
        events.reverse()
        self["response_timing"] = supplied + events

    def has_open_timing_event(self, item_id: str, iter_key: int | None) -> bool:
        """True while this (item, iteration) is presented but not yet submitted.

        Read by the navigation seams, which close an event only *if* one is
        open: a respondent who steps back has usually already had their answer
        saved (and the event closed) by the convenience save that precedes the
        step, so an unconditional close there would log a missing-event warning
        on every ordinary back navigation and drown the real signal.
        """
        return self._find_open_timing_event(item_id, iter_key) is not None

    def get_timing_events(self) -> list[dict[str, Any]]:
        """Every timing event, in the order they were opened."""
        return self.get("response_timing", [])

    def get_timing_events_for_item(self, item_id: str) -> list[dict[str, Any]]:
        """This item's timing events, in order, across every iteration.

        Consumers that need one Roster iteration's attempts filter the result on
        the event's ``k``; the same item under two iteration keys is two
        independent answers, not two attempts at one.
        """
        return [event for event in self.get("response_timing", []) if event["i"] == item_id]

    def count_timing_attempts(self, item_id: str, iter_key: int | None) -> int:
        """How many times this (item, iteration) was actually answered (R12).

        Counts committed events only, so a pass-through on backward navigation
        and a still-open event are both excluded — the single place the
        committed rule is applied, so consumers cannot each decide differently.
        """
        return sum(
            1
            for event in self.get("response_timing", [])
            if event["i"] == item_id and event["k"] == iter_key and event["c"]
        )

    def drop_timing_events_for_item(self, item_id: str) -> None:
        """Remove every timing event for an item, across all iterations.

        Called when a capped-Group draw evicts a previously-asked item: the log
        is append-only for the ordinary answer path, but an evicted item's
        answer is dropped from the record entirely (its outcome and history
        entry are cleared too), so its timing must go with it. Left behind, the
        orphaned events would be double-counted when the same item is re-drawn —
        both in per-visit totals and in the per-answer durations Bronze carries.
        A capped-Group item has no per-iteration identity (iter_key is always
        None), so dropping by item id removes all of its events.
        """
        self["response_timing"] = [
            event for event in self.get("response_timing", []) if event["i"] != item_id
        ]

    # ------------------------------------------------------------------
    # Degradation warnings (R14, R19, R20)
    # ------------------------------------------------------------------
    #
    # A warning records a point where the engine degraded instead of failing:
    # it kept an answer, a path, or a half-built variable state that its own
    # rules would have rejected. Severity is keyed on the DATA consequence, not
    # on which subsystem raised it, so a cosmetic label drop never ranks beside
    # a corrupted branch.

    def add_warning(
        self,
        item_id: str,
        warning_type: str,
        message: Sentence,
        *,
        severity: str,
    ) -> bool:
        """
        Record a degradation the engine absorbed during flow processing.

        Deduplicates on ``(item_id, iter_key, type)``: a repeat increments
        ``count`` and moves ``last_seen`` rather than appending. A re-answered
        item re-raises the same evaluation error on every pass, so without this
        one defect reads as several.

        ``block_id`` and ``iter_key`` are derived here from the state rather
        than passed in — every call site would otherwise have to re-derive the
        same two lookups, and a site that got them wrong would misattribute a
        warning to the wrong Roster iteration.

        Args:
            item_id: The item where the degradation occurred.
            warning_type: What degraded — 'precondition', 'postcondition',
                their '<kind>_unanswered_dependency' forms (a condition not
                evaluated because it reads an item left unanswered), their
                '<kind>_orphaned_answer' forms (a condition that read an answer
                a backward edit took off the path as None),
                'codeblock', 'codeblock_misfit' and 'codeblock_fraction' (what
                a block left behind, recorded beside its error if it had one),
                'roster_iterate_over', 'roster_mask_undeclared',
                'item_missing', 'display_text' (an expression in an item's
                displayed text that raised), or an 'external_prefill_<gate>'
                decline.
            message: The description as a ``Sentence`` (#2191): its English
                text is stored as ``message`` (what agents, logs and rollups
                read) and its msgid and variables as ``message_msgid`` /
                ``message_vars``, so a page shows it in its reader's language
                (:func:`warning_message_text`). A plain ``str`` is refused, so
                no writer can store a warning a page cannot translate. Its
                variables are JSON-safe and never a respondent's answer value
                (an exception is named by its class, never its text, #2190);
                the one exception to "plain" is ``reason``, a sandbox refusal,
                which may be a singular ``Sentence`` and is stored as its msgid
                and variables so it translates with the rest (#2194).
            severity: Data consequence, one of ``WARNING_SEVERITIES``.
                'critical' — the accepted data may be wrong (a code block that
                raised part-way); this is what excludes a survey from dataset
                construction. 'degraded' — the engine kept an answer or a path
                its own rules would have rejected. 'informational' — the
                dataset is unaffected.

        Returns:
            True when this is a new record, False when it only counted a repeat
            — so a caller logs an occurrence once rather than on every pass.
        """
        if not isinstance(message, Sentence):
            raise TypeError("add_warning takes a Sentence, so a page can translate the message")
        if message.plural_msgid is not None or any(
            isinstance(value, (Sentence, Paragraph))
            for name, value in message.variables.items()
            if name != _SENTENCE_SLOT
        ):
            # Only msgid + JSON variables are stored and warning_message_text
            # rebuilds a singular Sentence from them: a counted form would lose
            # its plural (and ``num``), a nested Sentence or Paragraph the
            # msgids it translates by. ``reason`` alone is stored nested
            # (``_stored_sentence``, which refuses the same two shapes).
            raise TypeError("add_warning takes a singular Sentence with plain variables")
        stored_vars = {
            name: _stored_sentence(value) if name == _SENTENCE_SLOT else value
            for name, value in message.variables.items()
        }
        if warning_type not in WARNING_TYPE_LABELS:
            # A type with no label would print as its raw code on every page
            # that shows warnings; name it in WARNING_TYPE_LABELS first.
            raise ValueError(
                f"Unknown warning type {warning_type!r}; add it to WARNING_TYPE_LABELS"
            )
        if severity not in WARNING_SEVERITIES:
            # Loud, because severity is what a dataset-exclusion gate reads: a
            # typo would silently downgrade a corrupted survey to noise.
            raise ValueError(
                f"Unknown warning severity {severity!r}; expected one of {sorted(WARNING_SEVERITIES)}"
            )

        item = self.get_item(item_id)
        block_id = item.get("blockId") if item else None
        # A Roster item's warning belongs to the iteration it happened in — the
        # same error under two iterations is two distinct occurrences, not one
        # repeated. None outside a Roster pass, and for an item the state has
        # no record of at all.
        iter_key = self.get_current_roster_iter(block_id) if block_id else None

        now = _now_ms()
        warnings = self.setdefault("warnings", [])
        for existing in warnings:
            if (
                existing["item_id"] == item_id
                and existing["iter_key"] == iter_key
                and existing["type"] == warning_type
            ):
                existing["count"] += 1
                existing["last_seen"] = now
                return False

        record: dict[str, Any] = {
            "item_id": item_id,
            "block_id": block_id,
            "iter_key": iter_key,
            "type": warning_type,
            "severity": severity,
            "message": str(message),
            "message_msgid": message.msgid,
            "message_vars": stored_vars,
            "count": 1,
            "first_seen": now,
            "last_seen": now,
        }
        warnings.append(record)
        return True

    def get_warnings(self) -> list[dict[str, Any]]:
        """Get all warnings collected during flow processing."""
        return self.get("warnings", [])

    def has_warnings(self) -> bool:
        """Check if any warnings were collected."""
        return len(self.get("warnings", [])) > 0

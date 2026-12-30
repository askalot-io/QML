"""Modern QML file loader with type safety and no Flask dependencies."""

import ast
import functools
import json
import keyword
import logging
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import yaml
from jsonschema.validators import validator_for

from askalot_qml.core import display_text
from askalot_qml.core.asking_order import _may_bind
from askalot_qml.core.domain_validator import default_refusal
from askalot_qml.core.python_runner import (
    WHOLE_NUMBER_FIX,
    PythonRunner,
    fractional_construct,
    impure_construct,
    sandbox_names,
)
from askalot_qml.core.scales import ScaleError, name_codes, parse_scale
from askalot_qml.schema import schema_refusal

from ..refusals import StatedValueError


class _Reader(yaml.SafeLoader):
    """``yaml.SafeLoader`` that names the place of a value its tag cannot hold.

    PyYAML converts a tagged value with the bare ``int()``, ``datetime()`` and the
    like, whose errors quote the value and carry no line: ``!!int private``, or
    a date in a thirteenth month.
    """

    def construct_object(self, node: yaml.Node, deep: bool = False) -> Any:
        try:
            return super().construct_object(node, deep=deep)
        except (ArithmeticError, AttributeError, LookupError, TypeError, ValueError):
            kind = node.tag.rpartition(":")[2]
            raise yaml.constructor.ConstructorError(
                None, None, f"this value cannot be read as {kind}", node.start_mark
            ) from None


def read_yaml(text: str) -> Any:
    """``yaml.safe_load`` whose every fault is a ``MarkedYAMLError`` (``load_refusal`` words it).

    A control character the YAML reader refuses is reported with an offset alone,
    which is a line and a column only here, beside the text.
    """
    try:
        return yaml.load(text, Loader=_Reader)
    except yaml.reader.ReaderError as fault:
        before = text[: fault.position]
        column = fault.position - (before.rfind("\n") + 1)
        mark = yaml.Mark("<unicode string>", fault.position, before.count("\n"), column, None, None)
        problem = f"unacceptable character #x{fault.character:04x}: {fault.reason}"
        raise yaml.scanner.ScannerError(None, None, problem, mark) from None


def _is_power_of_two(value: Any) -> bool:
    """
    True iff value is a positive integer that is a power of 2 (1, 2, 4, 8, …).

    Used by Roster block label validation and Checkbox label-key tightening.
    The bit-trick `n & (n - 1) == 0` matches all powers of 2 (including
    edge cases like 1 = 2**0); the `n > 0` guard rejects 0 and negatives.
    """
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and value > 0
        and (value & (value - 1)) == 0
    )


def _ast_referenced_names(expression: str, mode: str = "eval") -> set[str]:
    """
    Walk a Python AST and return the set of bare names AND
    `<name>.outcome` / `<name>.outcomes` attribute bases it references.

    ``mode`` selects the parse mode (``ast.parse(expression, mode=mode)``):

    - ``"eval"`` (default) for a single-expression predicate — Roster
      self-cycle validation: an iterateOver expression must not reference any
      item inside the same Roster block.
    - ``"exec"`` for a multi-statement codeBlock body — the capped-Group
      independence check, where a sibling reference may be a read OR a write
      target (``sibling.outcome = …``); ``ast.Name`` / ``ast.Attribute`` walking
      captures both load and store contexts uniformly. The eval-only mode would
      raise on a statement body and silently return nothing.

    Returns the empty set if the source cannot be parsed (defensive — runtime
    eval / the runner will surface the syntax error with a clearer message).
    """
    try:
        tree = ast.parse(expression, mode=mode)
    except SyntaxError:
        return set()

    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            # Capture the base name of `q_foo.outcome` / `q_foo.outcomes` etc.
            names.add(node.value.id)
    return names


def is_readable_item_id(item_id: Any) -> bool:
    """True when a condition can read ``item_id`` as ``<id>.outcome``.

    The rule ``QMLLoader._validate_reserved_item_ids`` enforces, apart from the
    reserved sentinels (``QMLLoader.RESERVED_ITEM_IDS``), which it refuses
    with their own message: a Python identifier in NFKC form that is neither a
    keyword nor a sandbox builtin or module name. The build record's source-id
    mapper builds its ids against this same function, so a mapped id is one
    the loader accepts.
    """
    return (
        isinstance(item_id, str)
        and item_id.isidentifier()
        and not keyword.iskeyword(item_id)
        and unicodedata.normalize("NFKC", item_id) == item_id
        and item_id not in sandbox_names()
    )


_UNSET = object()


def normalize_switch_input(spec: Any) -> None:
    """Give a Switch input its ``"on"`` / ``"off"`` label keys back, in place (#186).

    The schema and the skills spell a Switch's labels ``on:`` / ``off:``, and
    the stored corpus spells them ``true:`` / ``false:``. YAML 1.1 reads all four
    (and ``yes`` / ``no``) as booleans, so a Switch arrives as
    ``{True: <on label>, False: <off label>}`` and no reader asking for
    ``input["on"]`` finds anything. A string key the author quoted is already
    correct and wins over a coerced one, because it is the one YAML did not
    rewrite. Anything that is not a Switch input is left alone: another control's
    boolean key is not a label spelling this knows how to name.

    The label VALUES are retyped the same way. ``on: Yes`` / ``off: No`` is the
    natural way to write a Switch and YAML reads both sides as booleans; once the
    keys are named, the schema types ``on``/``off`` as strings and would refuse
    a document that loaded before. YAML has already discarded the author's exact
    word, so a boolean label becomes ``"Yes"`` / ``"No"``. A numeric label
    (``on: 1``) becomes its text, and an empty one (``on:``) is dropped — the
    Switch simply carries no label on that side, as the renderers already show
    it. Any other shape (a list, a mapping) is left for the schema to refuse.
    The ``left`` / ``right`` captions (schema 2.6.0) are retyped by the same
    rule: they are typed as strings too, and ``left: No`` is as natural to write.
    """
    if not isinstance(spec, dict) or spec.get("control") != "Switch":
        return
    for flag, name in ((True, "on"), (False, "off")):
        if flag in spec:
            label = spec.pop(flag)
            spec.setdefault(name, label)
    for name in ("on", "off", "left", "right"):
        label = spec.get(name)
        if isinstance(label, bool):
            spec[name] = "Yes" if label else "No"
        elif isinstance(label, (int, float)):
            spec[name] = str(label)
        elif name in spec and label is None:
            del spec[name]


@functools.lru_cache(maxsize=8)
def _schema_validator(schema_path: str, mtime_ns: int) -> Any:
    """The JSON-schema validator for the schema file at ``schema_path``, built
    once per process (#2246): the schema is the same for every document, so it
    is read, parsed and checked (``check_schema``) once, and each load only
    walks its document (``iter_errors``). Keyed by the file's modification
    time too, so a schema rewritten in place is read again. A validator holds
    no state between ``iter_errors`` calls, so the workers' threads share one."""
    with open(schema_path, encoding="utf-8") as schema_file:
        schema = json.load(schema_file)
    validator_class = validator_for(schema)
    validator_class.check_schema(schema)
    return validator_class(schema)


def _root_shape(value: Any) -> str:
    """How a refused document root reads to an author (#1819)."""
    if value is None:
        return "empty"
    if isinstance(value, list):
        return "a list"
    if isinstance(value, bool):
        return "a true/false value"
    if isinstance(value, (int, float)):
        return "a number"
    if isinstance(value, str):
        return "a line of text"
    return f"a {type(value).__name__}"


@dataclass(frozen=True)
class _DisplayText:
    """One field holding ``{{…}}`` expressions, as the loader found it:
    its owner (item or block mapping), where it is for a message, its path
    inside the owner, its text, whether renderers insert it as HTML, the
    ``subjectFrom`` of the Roster it sits in, and its scanned expressions."""

    owner: dict[str, Any]
    where: str
    path: tuple[Any, ...]
    text: str
    html: bool
    subject_from: str | None
    expressions: list[display_text.Expression]


@runtime_checkable
class QMLContentSource(Protocol):
    """What :class:`QMLLoader` needs to resolve a ``qml_name`` without a filesystem."""

    def read(self, qml_name: str) -> str:
        """Return the QML text for ``qml_name``.

        Raises:
            FileNotFoundError: nothing backs that name.
        """
        ...

    def list_names(self) -> list[str]:
        """Every ``qml_name`` this source can resolve, sorted."""
        ...


class QMLLoader:
    """
    Load and parse QML documents into dictionary structures.

    Modern implementation without Flask dependencies, using pathlib
    and comprehensive type hints.

    Where the bytes come from is a seam. Pass ``content_source`` (a
    :class:`QMLContentSource`, e.g. one that reads a document store) and
    ``load_from_file`` / ``list_available_files`` resolve names through it instead
    of the filesystem. Everything above the load call — parse, schema validation,
    kind/reserved-id checks, flattening — is identical either way, so a caller
    swapping storage changes one constructor argument and nothing else. Without
    a source the loader reads ``qml_dir``; that path serves fixtures and the
    CLI.

    There is no environment-derived default for ``qml_dir``. A caller that
    resolves names by path knows which tree it means (a fixture directory), and inventing a plausible-looking one for a caller that did not
    say would silently resolve into a directory holding no QML at all.
    """

    def __init__(
        self,
        qml_dir: str | Path | None = None,
        schema_path: str | Path | None = _UNSET,
        logger: logging.Logger | None = None,
        content_source: QMLContentSource | None = None,
    ):
        """
        Initialize QML loader.

        Args:
            qml_dir: Directory ``load_from_file`` resolves relative names
                     against. Ignored when ``content_source`` is given; unset
                     when neither is given, in which case ``load_from_file``
                     refuses rather than guessing a directory.
            schema_path: Omit to use the bundled schema from askalot_qml.
                         Pass None to disable schema validation.
                         Pass a Path to use a custom schema.
            logger: Optional logger instance
            content_source: Optional name→content resolver. When set, it — not
                the filesystem — answers ``load_from_file`` and
                ``list_available_files``.
        """
        self.logger = logger or logging.getLogger(__name__)
        self.content_source = content_source
        self.qml_dir = Path(qml_dir) if qml_dir else None

        if schema_path is _UNSET:
            from askalot_qml.schema import SCHEMA_PATH

            self.schema_path = SCHEMA_PATH
        elif schema_path is None:
            self.schema_path = None
        else:
            self.schema_path = Path(schema_path)

        self.qml_content: str | None = None
        self.parsed_yaml: dict[str, Any] | None = None

        self.logger.info(
            f"QMLLoader initialized with qml_dir={self.qml_dir}, schema_path={self.schema_path}"
        )

    def load_from_file(self, filename: str) -> dict[str, Any]:
        """
        Load and parse a QML document by name.

        Args:
            filename: QML name — a document name when ``content_source`` is
                set, otherwise a path relative to ``qml_dir``.

        Returns:
            Parsed questionnaire dictionary

        Raises:
            FileNotFoundError: nothing backs that name
            ValueError: neither a ``content_source`` nor a ``qml_dir`` was
                given, so the name resolves against nothing
            ValidationError: If QML doesn't match schema
        """
        if self.content_source is not None:
            self.logger.debug(f"Resolving QML document: {filename}")
            return self.load_from_string(self.content_source.read(filename))

        if self.qml_dir is None:
            raise ValueError(
                f"Cannot resolve QML name {filename!r}: this loader has neither a "
                "content_source nor a qml_dir. Pass RepositoryQMLSource to read the "
                "document store, or a qml_dir to read a fixture tree."
            )
        # ``qml_dir`` is a BOUNDARY, not a convenience prefix (#772).
        # ``Path.__truediv__`` discards the left operand entirely when the
        # right one is absolute, so an unchecked join would let
        # ``/etc/hostname`` or ``../../x.qml`` read outside the directory, and a
        # name that does not exist would answer differently from one that does,
        # an existence oracle over the whole filesystem.
        root = self.qml_dir.resolve()
        file_path = (self.qml_dir / filename).resolve()
        if not file_path.is_relative_to(root):
            # Deliberately does not echo the resolved path: the caller chose the
            # name and learning where it landed is itself the disclosure.
            raise StatedValueError(f"QML name {filename!r} resolves outside the QML directory")
        return self.load_from_path(file_path)

    def load_from_path(self, file_path: str | Path) -> dict[str, Any]:
        """
        Load and parse QML from absolute path.

        Args:
            file_path: Full path to QML file

        Returns:
            Parsed questionnaire dictionary

        Raises:
            FileNotFoundError: If file doesn't exist
            ValidationError: If QML doesn't match schema
        """
        file_path = Path(file_path)

        if not file_path.exists():
            raise FileNotFoundError(f"QML file not found: {file_path}")

        # Load file content
        self.qml_content = file_path.read_text(encoding="utf-8")
        self.logger.info(f"Loaded QML file: {file_path}")

        # Parse YAML, then run the shared post-parse pipeline.
        self.parsed_yaml = read_yaml(self.qml_content)
        return self._process_parsed(missing_section_label="QML file")

    def load_from_string(self, qml_content: str) -> dict[str, Any]:
        """
        Load and parse QML from string content.

        Args:
            qml_content: QML YAML content as string

        Returns:
            Parsed questionnaire dictionary

        Raises:
            ValidationError: If QML doesn't match schema
        """
        self.qml_content = qml_content
        self.parsed_yaml = read_yaml(qml_content)
        return self._process_parsed(missing_section_label="QML content")

    def _process_parsed(self, missing_section_label: str) -> dict[str, Any]:
        """Run the shared post-parse pipeline on ``self.parsed_yaml``.

        Both ``load_from_path`` and ``load_from_string`` acquire their input
        (file read vs. raw string) and parse it into ``self.parsed_yaml``, then
        delegate here. The exact ordering is contractually fixed:

        0. the root must be a mapping (#1819): a scalar or list root parsed as
           YAML is a document the rest of the pipeline cannot read, so it is
           refused with a sentence for the author, not left to fail as an
           ``AttributeError`` the validation endpoint can only answer with 500
        1. qmlVersion gate (BEFORE schema validation, so a legacy document gets
           a clear version error rather than a cryptic enum failure on the
           removed kinds)
        2. ``normalize_before_validation`` (BEFORE schema validation): bare
           True/False predicates become strings, and Switch label keys YAML
           read as booleans get their ``"on"``/``"off"`` names back
        3. JSON-Schema validation (when a schema is available)
        4. default missing ``kind`` to "Group" (the JSON-Schema ``default`` is
           not injected during validation)
        5. loader-level kind validation (legacy-kind rejection) + reserved
           item-id rejection (``__init__`` / ``codeInit`` collide with Z3
           static-builder sentinels) + every ``{{expression}}`` in displayed
           text scanned (``core/display_text.py``) + whole-number arithmetic
           (#1813), applied to those expressions too + each expression judged
           and its owner stamped
        6. Roster/Checkbox power-of-2 label keys + Group ``count`` positivity +
           iterateOver self-cycle, then every declared rating scale checked
           against its item's labels and lowered into ``input.options``, then
           every control ``default`` inside its answer domain (#1823) and no
           Radio ``layout`` on a MatrixQuestion
        7. capped-Group inner-item independence (direct sibling references)
        8. flatten the nested structure

        ``missing_section_label`` distinguishes the two callers' error text
        ("QML file" vs "QML content") on a missing ``questionnaire`` section.
        """
        # 0. Refuse a document whose root is not a mapping (#1819).
        if not isinstance(self.parsed_yaml, dict):
            raise StatedValueError(
                f"{missing_section_label} must be a YAML mapping with a 'questionnaire' section; "
                f"its root is {_root_shape(self.parsed_yaml)}."
            )

        # 1. Reject an incompatible declared qmlVersion before schema validation.
        self._validate_qml_version()

        # 2. Normalize predicates BEFORE schema validation so QML authors can
        # write bare boolean/numeric predicates (like `predicate: True`).
        if "questionnaire" in self.parsed_yaml:
            self.normalize_before_validation(self.parsed_yaml["questionnaire"])

        # 3. Validate against schema if available.
        if self.schema_path and self.schema_path.exists():
            self._validate_against_schema()
        else:
            self.logger.debug("Schema validation skipped (no schema available)")

        if "questionnaire" not in self.parsed_yaml:
            raise StatedValueError(f"{missing_section_label} must contain 'questionnaire' section")

        # 4. Default a missing `kind` to "Group" BEFORE any kind-specific work.
        self._default_block_kinds(self.parsed_yaml["questionnaire"])

        # 5-7. Loader-level validation that JSON Schema can't express cleanly.
        self._validate_block_kinds(self.parsed_yaml["questionnaire"])
        self._validate_reserved_item_ids(self.parsed_yaml["questionnaire"])
        texts = self._scan_display_text(self.parsed_yaml["questionnaire"])
        self._validate_whole_number_arithmetic(self.parsed_yaml["questionnaire"], texts)
        self._validate_display_text(self.parsed_yaml["questionnaire"], texts)
        self._validate_roster_and_checkbox_constraints(self.parsed_yaml["questionnaire"])
        self._lower_declared_scales(self.parsed_yaml["questionnaire"])
        self._validate_defaults_in_domain(self.parsed_yaml["questionnaire"])
        self._validate_radio_layout(self.parsed_yaml["questionnaire"])
        self._validate_group_independence(self.parsed_yaml["questionnaire"])

        # 8. Flatten the structure before returning.
        return self._flatten_questionnaire_structure(self.parsed_yaml["questionnaire"])

    def _validate_against_schema(self) -> None:
        """
        Validate loaded QML against JSON schema.

        Raises:
            ValidationError: If validation fails
        """
        if not self.parsed_yaml:
            raise StatedValueError("No QML content loaded")

        if not self.schema_path or not self.schema_path.exists():
            self.logger.warning(f"Schema file not found: {self.schema_path}")
            return

        validator = _schema_validator(str(self.schema_path), self.schema_path.stat().st_mtime_ns)
        error = schema_refusal(validator.iter_errors(self.parsed_yaml))
        if error is not None:
            self.logger.error(f"QML validation failed: {error}")
            raise error
        self.logger.info("QML validation successful")

    def _validate_qml_version(self) -> None:
        """
        Reject a document whose declared `qmlVersion` is an incompatible MAJOR.

        The schema contract uses Major.Minor.Patch compatibility semantics
        (askalot_qml.schema.QML_SCHEMA_VERSION). A declared MAJOR other than the
        supported one can no longer load — e.g. a legacy `qmlVersion: "1.0"`
        document built on the removed Sequence/Sample kinds. An absent
        `qmlVersion` is advisory here (the schema's own `required` list catches
        it on the validated path); only a declared mismatch is gated, and it is
        gated before schema validation so the author sees a version error rather
        than a cryptic enum failure.

        The declared value must be a dotted numeric version (``^\\d+(\\.\\d+)*$``
        — e.g. ``"2"``, ``"2.0"``, ``"2.0.0"``); a malformed value such as
        ``"2.x"``, ``"2."`` or ``""`` is rejected loudly rather than silently
        truncated by a bare ``split(".")[0]`` (which would accept ``"2.x"`` as
        major ``2``).
        """
        if not self.parsed_yaml:
            return
        declared = self.parsed_yaml.get("qmlVersion")
        if declared is None:
            return
        from askalot_qml.schema import QML_SCHEMA_VERSION

        declared_str = str(declared)
        if not re.fullmatch(r"\d+(\.\d+)*", declared_str):
            raise StatedValueError(
                f"Malformed qmlVersion '{declared}': expected a dotted numeric "
                f"version such as '2' or '2.0' (current schema "
                f"{QML_SCHEMA_VERSION})."
            )

        supported_major = QML_SCHEMA_VERSION.split(".")[0]
        if declared_str.split(".")[0] != supported_major:
            raise StatedValueError(
                f"Unsupported qmlVersion '{declared}': this engine supports QML "
                f"schema major version {supported_major} (current "
                f"{QML_SCHEMA_VERSION}). Migrate the document to "
                f"qmlVersion '{supported_major}.0'."
            )

    def list_available_files(self) -> list[str]:
        """
        List every QML name this loader can resolve.

        Answered by ``content_source`` when one is set (the organization's QML
        documents), otherwise by scanning ``qml_dir``.

        Returns:
            Sorted list of QML names
        """
        if self.content_source is not None:
            return self.content_source.list_names()

        if self.qml_dir is None:
            raise ValueError(
                "Cannot list QML names: this loader has neither a content_source "
                "nor a qml_dir."
            )

        if not self.qml_dir.exists():
            self.logger.warning(f"QML directory does not exist: {self.qml_dir}")
            return []

        qml_files = [f.name for f in self.qml_dir.glob("*.qml")]
        self.logger.info(f"Found {len(qml_files)} QML files")

        return sorted(qml_files)

    # Recognized block kinds, all wired into the engine:
    #   - 'Group':  visit each in-scope inner item once in canonical
    #               (stable-Kahn topological) order; an optional `count` caps
    #               the block to the first N eligible items. Default kind.
    #   - 'Roster': repeat inner items per set bit in an `iterateOver` bitmask.
    # `kind` is optional and defaults to 'Group' (the loader injects it before
    # propagation/validation run). No reserved-future kinds remain.
    SUPPORTED_BLOCK_KINDS = ("Group", "Roster")
    RESERVED_BLOCK_KINDS = ()

    # Item ids that collide with internal sentinels in the Z3 static builder:
    # ``__init__`` is the codeInit assignment context (an item so named would be
    # treated as codeInit — its codeBlock assignment goes in unconditionally
    # instead of ``Implies``-gated, corrupting full-base soundness and the
    # frozen-variable oracle), and ``codeInit`` is the census/hygiene owner label
    # for "assigned in codeInit, not an item" (an item so named misroutes its
    # hygiene findings to item_id=None). Both are rejected at load time so the
    # collision can never reach the builder. See docs/plans review findings #3/#5.
    RESERVED_ITEM_IDS = ("__init__", "codeInit")

    def _default_block_kinds(self, questionnaire: dict[str, Any]) -> None:
        """
        Inject the default ``kind: "Group"`` onto any block that omits `kind`.

        `kind` is optional in the schema with a declared ``default`` of
        ``Group``, but JSON-Schema defaults are *not* applied during validation
        — the validator never mutates the instance. So the loader owns the
        default: it runs before kind-validation and ``_propagate_block_inheritance``
        so every downstream consumer sees a concrete `kind` and never has to
        re-derive "absent means Group". Mutates the nested questionnaire in place.

        Args:
            questionnaire: Nested questionnaire dictionary (pre-flatten).
        """
        for block in questionnaire.get("blocks", []):
            if "kind" not in block:
                block["kind"] = "Group"

    def _validate_block_kinds(self, questionnaire: dict[str, Any]) -> None:
        """
        Reject any block whose `kind` is not one the loader supports.

        `kind` is optional and defaults to ``Group`` (the default is injected by
        ``_flatten_questionnaire_structure`` before this check runs, and again by
        the schema; see the absent-kind handling in ``_default_block_kinds``).
        By the time this runs every block therefore carries an explicit `kind`,
        so a missing `kind` is no longer an error.

        This is defence-in-depth for callers that bypass schema validation
        (``schema_path=None``): the legacy ``Sequence``/``Sample`` kinds and any
        other unrecognized literal are rejected loudly here even when the JSON
        schema enum never runs. ``Sequence`` collapsed into ``Group`` and
        ``Sample`` became the optional ``count`` attribute on ``Group`` — there
        is no back-compat alias, so the author must migrate.

        Raises:
            ValueError: when `kind` is unknown (including the retired
                ``Sequence``/``Sample`` literals).
        """
        for block in questionnaire.get("blocks", []):
            block_id = block.get("id", "<unknown>")
            # The default is injected upstream; fall back here too so a caller
            # that hands a raw nested dict to this method directly is consistent.
            kind = block.get("kind", "Group")
            if kind not in self.SUPPORTED_BLOCK_KINDS:
                # Schema enum should already have caught this, but defend in
                # depth for callers that bypass schema validation. Name the two
                # supported kinds and the migration for the retired literals so
                # the message is author-actionable.
                hint = ""
                if kind == "Sequence":
                    hint = " ('Sequence' is now 'Group' — rename it or omit kind)."
                elif kind == "Sample":
                    hint = (
                        " ('Sample' is removed — use 'Group' with an optional "
                        "'count' to ask the first N items)."
                    )
                raise StatedValueError(
                    f"Block '{block_id}': unknown kind {kind!r}. Allowed: "
                    f"{list(self.SUPPORTED_BLOCK_KINDS)}.{hint}"
                )

    def _lower_declared_scales(self, questionnaire: dict[str, Any]) -> None:
        """Check every declared rating scale against its item's labels and write its ordered options.

        A declaration states structure only; the author writes every label.
        The item is an ordinary Radio or Dropdown to every later reader (the
        answer check, Z3, external items, the walk, extraction): its answer
        codes are its label keys, declared or not. Lowering happens once,
        here, and adds two things to the item:

        - ``scale``: the declaration with every key spelled out (``start`` and
          ``order`` defaulted);
        - ``input.options``: ``{code, label, outOfScale}`` in display order,
          the points as declared and then the out-of-scale answers ascending,
          because a JSON object cannot carry an order of integer keys.

        ``input.labels`` stays as written.

        Refused, naming the item and the codes (the first few, then a count)
        and never a label's text, in this order: a malformed declaration; a control other than Radio or
        Dropdown; a label key that is not a whole number; a label coded below
        the scale's first code; a point of the scale with no label; a
        ``default`` that is not a point (a hint suggests a point, never an
        out-of-scale answer).

        Raises:
            ValueError: for any of the above.
        """
        for block in questionnaire.get("blocks", []):
            for item in block.get("items", []):
                raw = item.get("scale")
                if raw is None:
                    continue
                item_id = item.get("id")
                try:
                    scale = parse_scale(raw)
                except ScaleError as e:
                    raise StatedValueError(f"Item {item_id!r}: {e}.") from e
                declared_input = item.get("input")
                control = declared_input.get("control") if isinstance(declared_input, dict) else None
                if control not in ("Radio", "Dropdown"):
                    raise StatedValueError(
                        f"Item {item_id!r}: a rating scale is declared on a Radio or Dropdown "
                        f"control, not on {control!r}."
                    )
                # Fresh mappings: a YAML alias shares one ``input``, or one
                # ``labels``, between items, and neither the options written
                # for one item nor a translation of its labels is another's.
                input_spec = dict(declared_input)
                item["input"] = input_spec
                labels = input_spec.get("labels") or {}
                if isinstance(labels, dict):
                    labels = dict(labels)
                    input_spec["labels"] = labels
                not_whole = [key for key in labels if isinstance(key, bool) or not isinstance(key, int)]
                if not_whole:
                    raise StatedValueError(
                        f"Item {item_id!r}: label key {name_codes(repr(key) for key in not_whole)} "
                        f"is not a whole number. Every label of a declared scale is keyed by its code."
                    )
                first, last = scale.start, scale.top
                below = sorted(code for code in labels if code < first)
                if below:
                    raise StatedValueError(
                        f"Item {item_id!r}: label code {name_codes(below)} is below "
                        f"{first}, the first code of its declared scale. The points are coded "
                        f"{first} to {last}, and an answer outside the scale takes a code above {last}."
                    )
                missing = [code for code in scale.point_codes if code not in labels]
                if missing:
                    raise StatedValueError(
                        f"Item {item_id!r}: its declared scale has {scale.points} points coded "
                        f"{first} to {last}, and code {name_codes(missing)} has no label. "
                        f"Write one label for each point."
                    )
                default = input_spec.get("default")
                if default is not None and default not in scale.point_codes:
                    raise StatedValueError(
                        f"Item {item_id!r}: its default {default!r} is not a point of its declared "
                        f"scale ({first} to {last}). A default suggests a point; remove it or name one."
                    )
                input_spec["options"] = [
                    {"code": code, "label": labels[code], "outOfScale": out_of_scale}
                    for code, out_of_scale in scale.display_order(labels)
                ]
                item["scale"] = scale.as_dict()

    def _validate_radio_layout(self, questionnaire: dict[str, Any]) -> None:
        """Refuse a Radio ``layout`` on a MatrixQuestion.

        The matrix is already a grid, so no renderer honours the key there, and
        a key that loads and does nothing would mislead its author.

        Raises:
            ValueError: naming the item.
        """
        for block in questionnaire.get("blocks", []):
            for item in block.get("items", []):
                input_spec = item.get("input")
                if (
                    item.get("kind") == "MatrixQuestion"
                    and isinstance(input_spec, dict)
                    and "layout" in input_spec
                ):
                    raise ValueError(
                        f"Item {item.get('id')!r}: `layout` arranges the options of a Question or "
                        f"QuestionGroup. A MatrixQuestion is already a grid; remove the key."
                    )

    def _validate_defaults_in_domain(self, questionnaire: dict[str, Any]) -> None:
        """Refuse a control ``default`` no answer to the item could match (#1823).

        The schema checks a default's type, not its domain: a Range
        ``default: [8, 2]`` or one past ``max``, a Slider or Editbox default
        outside its bounds, or a Radio / Dropdown default that is not a label
        key all loaded, and a respondent confirming that resting position
        submitted a value ``process_item`` refuses. The default is judged by
        the answer-domain rule itself (``domain_validator.default_refusal``),
        so the two can never disagree. A default stays a hint, never an answer
        (#1166); only one outside every answer is refused.

        Raises:
            ValueError: naming the item, its control and the domain.
        """
        for block in questionnaire.get("blocks", []):
            for item in block.get("items", []):
                input_spec = item.get("input")
                if not isinstance(input_spec, dict):
                    continue
                domain = default_refusal(input_spec)
                if domain is not None:
                    raise StatedValueError(
                        f"Item {item.get('id')!r}: its {input_spec.get('control')} default "
                        f"is outside the answers the item takes, which are {domain}. "
                        f"Move the default inside that domain or remove it."
                    )

    def _validate_reserved_item_ids(self, questionnaire: dict[str, Any]) -> None:
        """Reject any item whose id collides with a Z3 static-builder sentinel.

        ``__init__`` and ``codeInit`` (see ``RESERVED_ITEM_IDS``) are used
        internally as the codeInit assignment context and the codeInit hygiene
        owner label. The JSON schema places no reserved-word constraint on
        ``Item.id``, so an item legally named either string would silently
        corrupt full-base soundness / the frozen-variable oracle (``__init__``)
        or misroute hygiene findings to ``item_id=None`` (``codeInit``). Fail
        loud at load time so the collision can never reach the builder.

        An item id must also be a Python identifier that is not a keyword:
        a condition reads an item as ``<id>.outcome``, so no other id can be
        referenced, and the Z3 builder relies on it, joining an id and its
        scope parts with ``@`` (``item_m@0@0``) so a derived name never equals
        another item's own (#1783). It must be in NFKC form, because Python
        normalizes a name it parses (``ﬁrst.outcome`` reads ``first``), and
        must not be a sandbox builtin or module name (``len``, ``math``): the
        item would shadow it in every condition, which Z3 still reads as the
        builtin.

        Raises:
            ValueError: when an item id is a reserved sentinel string, or not
                an identifier conditions can name.
        """
        for block in questionnaire.get("blocks", []):
            for item in block.get("items", []):
                item_id = item.get("id")
                if item_id in self.RESERVED_ITEM_IDS:
                    raise StatedValueError(
                        f"Item id {item_id!r} is reserved: it collides with an "
                        f"internal Z3 static-builder sentinel. Rename the item "
                        f"(reserved ids: {list(self.RESERVED_ITEM_IDS)})."
                    )
                if not is_readable_item_id(item_id):
                    raise StatedValueError(
                        f"Item id {item_id!r} is not a name conditions can read: "
                        f"use letters, digits and underscores, not starting with a "
                        f"digit, and neither a Python keyword nor a built-in name "
                        f"such as 'len' or 'math'."
                    )

    def _scan_display_text(self, questionnaire: dict[str, Any]) -> list[_DisplayText]:
        """Every field of every item and block that carries a ``{{…}}``
        expression, scanned (``display_text.scan``).

        Raises:
            ValueError: an unclosed ``{{``, or one whose text is not one
                expression, naming the owner and the field.
        """
        found: list[_DisplayText] = []
        for block in questionnaire.get("blocks", []):
            subject = block.get("subjectFrom") if block.get("kind") == "Roster" else None
            owners = [(block, f"block '{block.get('id')}'", True)]
            owners += [(item, f"'{item.get('id')}'", False) for item in block.get("items", [])]
            for owner, name, is_block in owners:
                for path, text, html in display_text.text_fields(owner, block=is_block):
                    if display_text.OPEN not in text:
                        continue
                    where = f"the {display_text.field_name(path)} of {name}"
                    try:
                        expressions = display_text.scan(text)
                    except display_text.DisplayTextError as e:
                        raise StatedValueError(f"Displayed text: in {where}, {e.reason}.") from None
                    if expressions:
                        found.append(_DisplayText(owner, where, path, text, html, subject, expressions))
        return found

    def _validate_display_text(self, questionnaire: dict[str, Any], texts: list[_DisplayText]) -> None:
        """Judge every expression in displayed text and stamp its owner
        (``display_text`` holds the rules and the stamp's shape).

        In this order, per expression: the sandbox's refusal
        (``PythonRunner.validate_expr``), an expression inside an HTML tag of
        a field rendered as HTML, then ``display_text.judge``: a name the
        questionnaire does not have, an item or a whole answer shown, an
        answer read with no fallback. The names an expression may read are
        the item ids, every name codeInit or a codeBlock may bind (the census
        of ``asking_order``) and the sandbox's own.

        Raises:
            ValueError: naming the item or block, the field and the fault.
        """
        if not texts:
            return
        items: dict[str, tuple[str | None, str | None]] = {}
        code = [questionnaire.get("codeInit")]
        for block in questionnaire.get("blocks", []):
            code.append(block.get("codeBlock"))
            for item in block.get("items", []):
                spec = item.get("input") if isinstance(item.get("input"), dict) else {}
                items[item.get("id")] = (item.get("kind"), spec.get("control"))
                code.append(item.get("codeBlock"))
        variables: set[str] = set()
        for source in code:
            if not source:
                continue
            try:
                variables |= _may_bind(ast.parse(str(source), mode="exec"))
            except SyntaxError:
                continue
        known = display_text.Questionnaire(items=items, other_names=frozenset(variables) | sandbox_names())
        runner = PythonRunner()
        stamps: dict[int, tuple[dict[str, Any], list[dict[str, Any]]]] = {}
        for text in texts:
            entries = []
            for index, expression in enumerate(text.expressions):
                refusal = runner.validate_expr(expression.source)
                if refusal:
                    raise StatedValueError(f"Displayed text: the expression in {text.where} is refused by the sandbox: {refusal}.")
                if text.html and display_text.inside_a_tag(text.text, text.expressions, index):
                    raise StatedValueError(
                        f"Displayed text: in {text.where}, an expression stands inside an HTML tag; "
                        "an expression may stand only in the text between tags."
                    )
                try:
                    entries.append(display_text.judge(expression, known, subject_from=text.subject_from))
                except display_text.DisplayTextError as e:
                    raise StatedValueError(f"Displayed text: the expression in {text.where} is refused: {e.reason}.") from None
            stamps.setdefault(id(text.owner), (text.owner, []))[1].append({"field": list(text.path), "expressions": entries})
        for owner, fields in stamps.values():
            owner[display_text.STAMP_KEY] = fields

    def _validate_whole_number_arithmetic(self, questionnaire: dict[str, Any], texts: list[_DisplayText]) -> None:
        """Refuse author code that can produce a fraction (#1813), and a
        condition or ``iterateOver`` that can change an answer (#2779,
        ``impure_construct``).

        QML arithmetic is whole numbers (``python_runner.fractional_construct``
        names the constructs): every answer is whole and the Z3 model holds
        every value as an Int, so a ``/`` would run a computation the
        verification cannot represent. Checked here for every code unit:
        codeInit, each codeBlock, each block's and item's pre/postconditions,
        a Roster's ``iterateOver``, and every expression in displayed text
        (``texts``, pure as a condition is). A unit that does not parse is
        left to the layers that report syntax; a displayed-text expression
        always parses, since the scan refuses one that does not.

        Raises:
            ValueError: naming the construct, where it is, and the fix.
        """
        # (where, code, parse mode, whether it must be pure: a condition or an
        # iterateOver, #2779)
        units: list[tuple[str, Any, str, bool]] = []
        if questionnaire.get("codeInit"):
            units.append(("codeInit", questionnaire["codeInit"], "exec", False))
        for block in questionnaire.get("blocks", []):
            owners = [(f"block '{block.get('id')}'", block)] + [
                (f"'{item.get('id')}'", item) for item in block.get("items", [])
            ]
            if block.get("iterateOver"):
                units.append((f"the iterateOver of block '{block.get('id')}'", block["iterateOver"], "eval", True))
            for owner, entry in owners:
                if entry.get("codeBlock"):
                    units.append((f"the codeBlock of {owner}", entry["codeBlock"], "exec", False))
                for kind in ("precondition", "postcondition"):
                    for condition in entry.get(kind) or []:
                        predicate = condition.get("predicate") if isinstance(condition, dict) else None
                        if isinstance(predicate, str):
                            units.append((f"a {kind} of {owner}", predicate, "eval", True))
        for text in texts:
            units += [(f"the expression in {text.where}", e.source, "eval", True) for e in text.expressions]
        for where, code, mode, pure in units:
            try:
                tree = ast.parse(str(code), mode=mode)
            except SyntaxError:
                continue
            construct = fractional_construct(tree)
            if construct:
                raise StatedValueError(
                    f"QML arithmetic is whole numbers: {construct} in {where} can "
                    f"produce a fraction; {WHOLE_NUMBER_FIX}."
                )
            # Conditions and iterateOver are pure (#2779): one that could
            # change an answer is refused; the model reads them as reads only.
            impure = impure_construct(tree) if pure else None
            if impure:
                raise StatedValueError(
                    f"A condition must not change an answer: {impure} in {where}; "
                    "read the answer (for example 'q.outcome') instead."
                )

    def _validate_roster_and_checkbox_constraints(self, questionnaire: dict[str, Any]) -> None:
        """
        Enforce loader-level invariants the JSON schema cannot express cleanly:

        1. Roster `labels` keys must be positive powers of 2 (1, 2, 4, 8, …).
           This is the universe of possible iterations; the bitmask design relies
           on each key being a unique bit position.
        2. Checkbox `input.labels` keys must be positive powers of 2 (forward-tightening
           — see plan 2026-05-04-001 Key Technical Decisions). Aligns Checkbox
           outcome (sum of selected keys = bitmask integer) with Roster
           iterateOver, so a Checkbox outcome flows directly into a sibling
           Roster with no decode codeBlock.
        3. Roster `iterateOver` expression must NOT reference any item id that
           lives inside the same Roster — that would be a self-cycle that
           topology cycle-tolerance cannot reason about (it would produce vacuous
           SAT or silent INFEASIBLE in Z3 classification).
        4. Group `count` (the N cap) is OPTIONAL — omitted means "ask all
           in-scope items". But when present it must be a positive integer
           literal. The JSON schema's `minimum: 1` only fires for genuine
           integers; YAML may parse a quoted/expression value as a string, so we
           re-validate here and fail loud on a non-positive / non-integer / bool
           value — there is NO silent default that turns a malformed `count`
           into a 0-draw or full Group (monorepo "No Silent Fallbacks" rule).
           `count` only ever flows from the loader as an integer; runtime "ask up
           to N" semantics (asking fewer when the pool exhausts) are a U5
           concern, not a load-time one. A Roster must NOT carry `count` (the
           schema rejects it; mirrored here for the schema-less load path).

        Args:
            questionnaire: Nested questionnaire dictionary (pre-flatten)

        Raises:
            ValueError: with a clear, author-actionable error message
        """
        for block in questionnaire.get("blocks", []):
            block_id = block.get("id", "<unknown>")
            kind = block.get("kind")

            # Rule 1 + 3 — Roster-specific constraints.
            if kind == "Roster":
                labels = block.get("labels") or {}
                for key in labels.keys():
                    if not _is_power_of_two(key):
                        raise StatedValueError(
                            f"Roster block '{block_id}': label key {key!r} is not a positive "
                            f"power of 2. Allowed keys: 1, 2, 4, 8, 16, 32, ... "
                            f"(each iteration corresponds to one bit position in iterateOver)."
                        )

                iterate_over = block.get("iterateOver", "")
                inner_item_ids = {
                    item.get("id") for item in block.get("items", []) if item.get("id")
                }
                referenced = _ast_referenced_names(iterate_over)
                self_refs = referenced & inner_item_ids
                if self_refs:
                    raise StatedValueError(
                        f"Roster block '{block_id}': iterateOver expression references inner item(s) "
                        f"{sorted(self_refs)!r}. iterateOver must depend on items OUTSIDE the roster — "
                        f"a self-reference creates a cycle that static analysis cannot resolve."
                    )

                # A Roster's repetition universe is `labels`, not `count`. The
                # schema rejects `count` on a Roster; mirror that on the
                # schema-less path so a stray `count` never silently flows.
                if "count" in block:
                    raise StatedValueError(
                        f"Roster block '{block_id}': 'count' is a Group-only "
                        f"attribute and must not appear on a Roster. A Roster's "
                        f"iteration universe is its 'labels' bitmask, not a draw "
                        f"cap."
                    )

            # Rule 4 — Group `count` (the optional N cap) must be a positive
            # integer literal WHEN PRESENT. Omitting `count` is legal (ask all
            # in-scope items), so a missing `count` is NOT an error. But a
            # present `count` that is 0 / negative / non-int / bool fails loud
            # here so a malformed cap never silently behaves like a 0-draw or a
            # full Group. bool is an int subclass in Python (and YAML `true` →
            # True), so it is rejected explicitly — `count: true` is an
            # authoring error.
            if kind == "Group" and "count" in block:
                count = block.get("count")
                if isinstance(count, bool) or not isinstance(count, int) or count < 1:
                    raise StatedValueError(
                        f"Group block '{block_id}': 'count' must be a positive "
                        f"integer (got {count!r}). It caps the block to the first "
                        f"N eligible items; it cannot be zero, negative, or a "
                        f"non-integer. Omit 'count' entirely to ask all items."
                    )

            # Rule 2 — Checkbox label-key tightening on every item, regardless of block kind.
            for item in block.get("items", []):
                input_spec = item.get("input") or {}
                if input_spec.get("control") != "Checkbox":
                    continue
                checkbox_labels = input_spec.get("labels") or {}
                item_id = item.get("id", "<unknown>")
                for key in checkbox_labels.keys():
                    if not _is_power_of_two(key):
                        raise StatedValueError(
                            f"Checkbox control '{item_id}': label key {key!r} is not a positive "
                            f"power of 2. Allowed keys: 1, 2, 4, 8, 16, 32, ... "
                            f"(Checkbox outcome is the bitmask sum of selected keys, so each "
                            f"key must occupy a unique bit position)."
                        )

    def _validate_group_independence(self, questionnaire: dict[str, Any]) -> None:
        """Reject a ``count``-capped Group whose inner items are NOT independent
        (layer 1 of the two-layer R10 enforcement — the cheap structural case).

        A capped Group asks at most ``count`` of its inner items, drawn
        deterministically from the eligible pool; the draw can leave any inner
        item undrawn (``outcome=None``). If one inner item's precondition,
        postcondition, or codeBlock references a SIBLING inner item of the same
        Group, that reference may be evaluated against an undrawn sibling's
        ``None`` outcome at runtime. The runtime ``FlowProcessor`` draw path
        never invokes validation, so this rule must be enforced at the loader —
        the universal chokepoint — or a malformed capped Group reaches the draw
        and silently evaluates a predicate against an absent sibling.

        This is a STRUCTURAL name-match check: it parses each inner item's
        predicates / codeBlock with the same AST-name helper the loader already
        uses for the Roster self-cycle check (``_ast_referenced_names``) and
        flags any referenced name that equals a sibling inner item id. It only
        catches the common DIRECT-reference case; transitive / variable-mediated
        dependencies (item A writes a var in its codeBlock, item B reads it) are
        invisible to a name-match and are caught by the sound validation-time
        layer on the real ``StaticBuilder`` dependency graph
        (``_emit_capped_group_independence_gaps`` in ``z3/static_builder.py``).

        Scope notes:
        - Only ``count``-capped Groups are checked. An uncapped Group asks every
          in-scope item, so no item is ever drawn away — its inner items may
          depend on one another freely.
        - Cross-block dependencies (an inner item referencing an item OUTSIDE
          this Group) remain allowed and are intentionally not flagged here: the
          name must equal a SIBLING inner item id to trip the check.
        - Runs on the UN-flattened questionnaire so each block's ``items`` are
          still nested and a Group's sibling-id universe is exactly its own
          ``items`` (not the whole flat item list).

        Args:
            questionnaire: Nested questionnaire dictionary (pre-flatten).

        Raises:
            ValueError: when a capped-Group inner item directly references a
                sibling inner item, naming the offending item and the sibling.
        """
        for block in questionnaire.get("blocks", []):
            block_id = block.get("id", "<unknown>")
            # Only `count`-capped Groups enforce independence. `kind` is already
            # defaulted to "Group" upstream and `count` is loud-validated as a
            # positive int by `_validate_roster_and_checkbox_constraints`, which
            # runs before this method.
            if block.get("kind") != "Group" or "count" not in block:
                continue

            items = block.get("items", []) or []
            inner_item_ids = {item.get("id") for item in items if item.get("id")}

            for item in items:
                item_id = item.get("id")
                if not item_id:
                    continue

                # Collect every identifier name this inner item references in
                # its precondition predicates, postcondition predicates, and
                # codeBlock. Predicates parse as `eval`-mode expressions; the
                # codeBlock is a statement body, so it is parsed in `exec` mode
                # (the default eval mode would raise on a multi-statement body
                # and silently return nothing).
                referenced: set[str] = set()
                for condition_key in ("precondition", "postcondition"):
                    for condition in item.get(condition_key, []) or []:
                        predicate = condition.get("predicate")
                        if isinstance(predicate, str) and predicate:
                            referenced |= _ast_referenced_names(predicate)
                code_block = item.get("codeBlock")
                if isinstance(code_block, str) and code_block:
                    referenced |= _ast_referenced_names(code_block, mode="exec")

                # A sibling reference is any referenced name that is the id of
                # ANOTHER inner item in the same Group (self-references are not
                # dependencies — an item may read its own outcome).
                sibling_refs = (referenced & inner_item_ids) - {item_id}
                if sibling_refs:
                    raise StatedValueError(
                        f"Capped Group '{block_id}': inner item '{item_id}' "
                        f"references sibling inner item(s) "
                        f"{sorted(sibling_refs)!r} of the same Group. A "
                        f"`count`-capped Group draws at most {block['count']} of "
                        f"its items, so any inner item may be left undrawn — its "
                        f"siblings must be independent (no precondition / "
                        f"postcondition / codeBlock reference between them). Move "
                        f"the dependency to a separate block, or remove `count` "
                        f"to ask every item."
                    )

    def normalize_before_validation(self, questionnaire: dict[str, Any]) -> None:
        """Undo what YAML 1.1 did to a questionnaire before the schema reads it.

        One pass over the nested (not yet flattened) structure, modified in
        place. Public because the schema check is not only the loader's: Portor's
        save path validates a document against the same schema without loading
        it, and a document the loader accepts must not draw a schema warning
        there for a key YAML merely retyped.

        - Predicates: a bare ``predicate: True`` (or a number) becomes the string
          the Python runner parses, at block and item level.
        - Switch labels: ``normalize_switch_input`` gives each Switch input its
          ``"on"``/``"off"`` keys back (#186).

        Raises:
            ValueError: A predicate is a list or mapping, which is an authoring
                error rather than a YAML retyping.
        """
        # Shapes the schema will refuse (a string where a list of blocks belongs)
        # are skipped rather than walked: reporting them is the schema's job, and
        # a save path that calls this must not fail on a malformed draft.
        if not isinstance(questionnaire, dict):
            return
        blocks = questionnaire.get("blocks")
        for block in blocks if isinstance(blocks, list) else []:
            if not isinstance(block, dict):
                continue
            self._normalize_predicates(block)
            items = block.get("items")
            for item in items if isinstance(items, list) else []:
                if not isinstance(item, dict):
                    continue
                self._normalize_predicates(item)
                normalize_switch_input(item.get("input"))

    def _flatten_questionnaire_structure(self, questionnaire: dict[str, Any]) -> dict[str, Any]:
        """
        Flatten the nested block/item structure to a flat list of items.

        Transforms from:
            blocks: [{id: 'b1', items: [{id: 'q1', ...}, ...]}, ...]

        To:
            blocks: [{id: 'b1', ...}]  # Just block metadata
            items: [{id: 'q1', blockId: 'b1', ...}, ...]  # Flat list with blockId

        Args:
            questionnaire: Original questionnaire dictionary with nested structure

        Returns:
            Questionnaire dictionary with flat item structure
        """
        # Create a copy to avoid modifying the original
        result = dict(questionnaire)

        # Extract and flatten items
        flat_items = []
        flat_blocks = []

        for block in questionnaire.get("blocks", []):
            # Create block metadata without items
            block_metadata = {k: v for k, v in block.items() if k != "items"}
            flat_blocks.append(block_metadata)

            for item in block.get("items", []):
                item_with_block = dict(item)
                item_with_block["blockId"] = block["id"]
                self._propagate_block_inheritance(item_with_block, block)
                self._normalize_predicates(item_with_block)
                flat_items.append(item_with_block)

        # Update the result with flat structure
        result["blocks"] = flat_blocks
        result["items"] = flat_items

        self.logger.debug(
            f"Flattened questionnaire: {len(flat_blocks)} blocks, {len(flat_items)} items"
        )

        return result

    def _propagate_block_inheritance(self, item: dict[str, Any], block: dict[str, Any]) -> None:
        """
        Propagate block-level metadata onto a child item during flattening.

        Block-level pre/postconditions are intentionally NOT copied onto items
        anymore (R25, 2026-05-14). The block's ``precondition`` and
        ``postcondition`` lists stay where the author wrote them — on the
        block object. Downstream consumers compose block + item at evaluation
        time:

          - ``FlowProcessor`` walks ``(block.precondition or []) +
            (item.precondition or [])`` when gating an item.
          - ``StaticBuilder`` does the same when emitting Z3 constraints.
          - ``qml_diagram_ir`` renders block chiclets on the block and item
            chiclets on the item — no de-duplication required.

        The only thing this method still propagates is block-kind metadata:

          - Inner items in a ``Roster`` block get ``_roster_block_id``,
            ``_roster_iterate_over``, and ``_roster_labels``.
          - Inner items in a ``count``-capped ``Group`` block get
            ``_group_block_id`` and ``_group_count``.

        so FlowProcessor / Z3 / Bronze schema build can detect roster /
        capped-group items without re-walking the block tree. An **uncapped**
        Group (no ``count``) adds nothing — its items are asked unconditionally,
        so they need no draw-cap tag. The two tag families are mutually
        exclusive (a block has exactly one kind), so no item ever carries both.

        Mutates ``item`` in place; the caller is responsible for cloning
        before calling if isolation is required.
        """
        kind = block.get("kind")
        # Roster metadata propagation. Additive — non-roster items unaffected.
        if kind == "Roster":
            item["_roster_block_id"] = block["id"]
            item["_roster_iterate_over"] = block.get("iterateOver", "")
            item["_roster_labels"] = block.get("labels", {})
        # Capped-Group metadata propagation, mirroring the Roster branch. Only a
        # Group that declares `count` tags its items — an uncapped Group asks
        # all items, so there is no draw cap to carry. `count` is already
        # loud-validated as a positive int by
        # `_validate_roster_and_checkbox_constraints`, so `block["count"]` is a
        # safe direct index (no `.get` default — that would reintroduce a
        # silent fallback).
        elif kind == "Group" and "count" in block:
            item["_group_block_id"] = block["id"]
            item["_group_count"] = block["count"]

    def _normalize_predicates(self, item: dict[str, Any]) -> None:
        """
        Normalize predicates in preconditions and postconditions.

        YAML parses certain values as non-string types, but predicates must be
        strings for ast.parse() in the Python runner. This method converts
        scalar predicates to their string representation.

        Supported conversions:
        - bool: True/False → "True"/"False"
        - int: 123 → "123"
        - float: 1.5 → "1.5"

        Complex types (list, dict) raise ValueError as they likely indicate
        a QML authoring error.

        Args:
            item: Item dictionary to normalize (modified in place)

        Raises:
            ValueError: If predicate is a complex type (list, dict)
        """
        for condition_key in ("precondition", "postcondition"):
            conditions = item.get(condition_key)
            if isinstance(conditions, list):
                for condition in conditions:
                    if not isinstance(condition, dict):
                        continue
                    predicate = condition.get("predicate")
                    if predicate is None:
                        continue
                    if isinstance(predicate, str):
                        continue
                    if isinstance(predicate, (bool, int, float)):
                        condition["predicate"] = str(predicate)
                        self.logger.debug(
                            f"Normalized {type(predicate).__name__} predicate in "
                            f"{item.get('id', 'unknown')}.{condition_key}: "
                            f"{predicate!r} -> '{condition['predicate']}'"
                        )
                    else:
                        raise StatedValueError(
                            f"Invalid predicate type in {item.get('id', 'unknown')}.{condition_key}: "
                            f"expected string or scalar, got {type(predicate).__name__}: {predicate!r}"
                        )

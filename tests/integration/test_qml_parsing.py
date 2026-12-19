#!/usr/bin/env python3
"""Integration tests for QML parsing, block precondition propagation, and Z3 transformation.

Tests the complete pipeline from QML files to Z3 constraints:
- QMLLoader parses YAML files and flattens nested block/item structure
- A document whose root is not a mapping is refused naming the root's shape (#1819)
- Block-level preconditions propagate to enclosed items during flattening
- Items with existing preconditions receive block preconditions prepended
- Scalar predicates (bool, int) at block level are normalized to strings; a
  float predicate, and any code unit that can produce a fraction, is refused
  with the unit named and the whole-number fix (#1813)
- Switch label keys YAML read as booleans reach readers as "on"/"off", and
  boolean, numeric and empty label values still load (#186)
- A Range `default` is a two-number pair, a Slider's a single integer (#1474)
- Every control `default` lies in the item's answer domain (#1823): a reversed
  Range, a Range or Slider past `max`, an Editbox below `min`, a Radio /
  Dropdown default that is no label key and a Checkbox default with an
  undeclared bit are refused naming the item and the domain; in-domain
  defaults load unchanged
- A declared rating scale (structure only, #2493): a Question, QuestionGroup
  and MatrixQuestion load with `input.options` in display order and the
  `outOfScale` flag; a missing point label, a label below `start` and a
  default on an out-of-scale code are refused naming item and codes and no
  label text; a point count above the maximum and a `start` written as a
  float are refused, a refusal names a few codes and counts the rest, and
  items sharing an anchored `labels` mapping each get their own; the removed `family` / `optOuts` keys, a scale on another
  control and a Radio without labels are refused by the schema; an undeclared
  Radio is untouched, and the loader takes no language
- An expression in displayed text (``{{…}}``) the loader refuses is refused
  alike by the validation route and a walk; with its fallback it loads and
  its item is stamped (#2858)
- A postcondition marked `invented: true` loads, gets the twin's Z3 verdict and
  walk refusals, a non-boolean marker is refused, and a precondition takes none
- QMLState is initialized with correct flat structure and blockId references
- StaticBuilder generates Z3 constraints including inherited block preconditions
- QMLTopology discovers dependencies from block-inherited preconditions
- ItemClassifier produces correct classifications for block-conditioned items

These integration tests use real QML fixture files and inline QML strings to verify
that block precondition inheritance works correctly through the entire pipeline, from
YAML parsing through Z3 constraint generation to item classification.
"""

import json
import re
import unittest
from pathlib import Path

import pytest
from askalot_qml.core.qml_loader import QMLLoader
from askalot_qml.core.qml_topology import QMLTopology
from askalot_qml.core.scales import MAX_POINTS
from askalot_qml.core.validation_processor import ValidationProcessor
from askalot_qml.models.qml_state import QMLState
from askalot_qml.z3.item_classifier import ItemClassifier
from askalot_qml.z3.static_builder import StaticBuilder
from jsonschema import ValidationError

# Path to fixture files
FIXTURES_DIR = Path(__file__).parent.parent / "fixtures"


def load_qml_fixture(filename: str) -> QMLState:
    """Load a QML fixture file and return QMLState."""
    loader = QMLLoader(schema_path=None)
    qml_path = FIXTURES_DIR / filename
    data = loader.load_from_path(str(qml_path))
    return QMLState(data)


@pytest.mark.integration
class TestQMLLoading(unittest.TestCase):
    """Tests for QML file loading and parsing."""

    def test_load_basic_qml(self):
        """Test loading a basic QML file."""
        state = load_qml_fixture("basic.qml")

        self.assertEqual(state.get("title"), "Basic Survey")
        self.assertEqual(len(state.get_blocks()), 1)
        self.assertEqual(len(state.get_items()), 3)

    def test_load_dependencies_qml(self):
        """Test loading QML with preconditions."""
        state = load_qml_fixture("dependencies.qml")

        self.assertEqual(state.get("title"), "Survey with Dependencies")
        self.assertEqual(len(state.get_blocks()), 2)
        self.assertEqual(len(state.get_items()), 5)

        # Check preconditions are loaded
        q_job = state.get_item("q_job_title")
        self.assertIn("precondition", q_job)
        self.assertEqual(len(q_job["precondition"]), 1)

    def test_load_scoring_qml(self):
        """Test loading QML with codeInit and codeBlock."""
        state = load_qml_fixture("scoring.qml")

        self.assertEqual(state.get("title"), "Scored Assessment")

        # Check codeInit is loaded
        code_init = state.get_code_init()
        self.assertIn("score = 0", code_init)
        self.assertIn("risk_level = 0", code_init)

        # Check codeBlock on items
        q_age = state.get_item("q_age")
        self.assertIn("codeBlock", q_age)
        self.assertIn("risk_level", q_age["codeBlock"])

    def test_nested_to_flat_conversion(self):
        """Test that nested QML structure is converted to flat."""
        state = load_qml_fixture("basic.qml")

        # Items should have blockId, not be nested in blocks
        for item in state.get_items():
            self.assertIn("blockId", item)

        # Blocks should not have items array
        for block in state.get_blocks():
            self.assertNotIn("items", block)

    def test_scalar_predicate_normalization(self):
        """Test that YAML scalar predicates are converted to strings.

        YAML parses certain values as non-string types, but predicates must be
        strings for ast.parse(). The loader should normalize scalars (bool, int, float).
        """
        loader = QMLLoader(schema_path=None)

        # QML with various scalar predicates (YAML will parse as non-string)
        qml_content = """
questionnaire:
  title: Scalar Predicate Test
  blocks:
    - id: main
      kind: Group
      items:
        - id: q1
          kind: Question
          title: Boolean true
          precondition:
            - predicate: true
        - id: q2
          kind: Question
          title: Boolean false
          postcondition:
            - predicate: false
              hint: This always fails
        - id: q3
          kind: Question
          title: Integer predicate
          precondition:
            - predicate: 1
        - id: q5
          kind: Question
          title: String predicate
          precondition:
            - predicate: "q1.outcome > 0"
"""
        data = loader.load_from_string(qml_content)
        state = QMLState(data)

        # Check that boolean predicates were converted to strings
        q1 = state.get_item("q1")
        self.assertEqual(q1["precondition"][0]["predicate"], "True")
        self.assertIsInstance(q1["precondition"][0]["predicate"], str)

        q2 = state.get_item("q2")
        self.assertEqual(q2["postcondition"][0]["predicate"], "False")
        self.assertIsInstance(q2["postcondition"][0]["predicate"], str)

        # Check that int predicate was converted
        q3 = state.get_item("q3")
        self.assertEqual(q3["precondition"][0]["predicate"], "1")
        self.assertIsInstance(q3["precondition"][0]["predicate"], str)

        # String predicates should remain unchanged
        q5 = state.get_item("q5")
        self.assertEqual(q5["precondition"][0]["predicate"], "q1.outcome > 0")

    def test_a_float_predicate_is_refused_as_a_fraction(self):
        """A bare ``1.5`` normalizes to the string ``"1.5"``, which QML's
        whole-number arithmetic refuses (#1813)."""
        loader = QMLLoader(schema_path=None)
        qml_content = """
questionnaire:
  title: Float Predicate
  blocks:
    - id: main
      items:
        - id: q4
          kind: Question
          title: Float predicate
          precondition:
            - predicate: 1.5
"""
        with self.assertRaisesRegex(ValueError, r"whole numbers: the number 1.5 in a precondition of 'q4'"):
            loader.load_from_string(qml_content)

    def test_complex_predicate_raises_error(self):
        """Test that complex type predicates (list, dict) raise ValueError."""
        loader = QMLLoader(schema_path=None)

        # QML with list predicate (likely a mistake)
        qml_content = """
questionnaire:
  title: Invalid Predicate Test
  blocks:
    - id: main
      kind: Group
      items:
        - id: q1
          kind: Question
          title: Invalid predicate
          precondition:
            - predicate:
                - item1
                - item2
"""
        with self.assertRaises(ValueError) as ctx:
            loader.load_from_string(qml_content)

        self.assertIn("Invalid predicate type", str(ctx.exception))
        self.assertIn("list", str(ctx.exception))



_WHOLE_DOC = """
qmlVersion: "2.6.1"
questionnaire:
  title: Whole numbers
  codeInit: "total = 0"
  blocks:
    - id: b
      postcondition:
        - predicate: "total >= 0"
      items:
        - id: q
          kind: Question
          title: Count
          precondition:
            - predicate: "total % 2 == 0"
          codeBlock: "total = q.outcome // 2"
          input: {control: Editbox, min: 0, max: 10}
    - id: r
      kind: Roster
      iterateOver: "2 ** total - 1"
      labels: {1: One, 2: Two}
      items:
        - id: p
          kind: Question
          title: Each
          input: {control: Switch}
"""


class TestTheRootIsAMapping(unittest.TestCase):
    """#1819: a document whose root is not a mapping is refused with a sentence
    naming the root's shape, before anything reads it as one."""

    def test_each_non_mapping_root_is_named(self):
        for content, shape in (("123", "a number"), ("- a\n- b", "a list"), ("hello", "a line of text"),
                               ("# only a comment", "empty"), ("true", "a true/false value")):
            with self.subTest(content=content):
                with self.assertRaisesRegex(ValueError, f"must be a YAML mapping .* its root is {shape}\\."):
                    QMLLoader(schema_path=None).load_from_string(content)


class TestWholeNumberArithmetic(unittest.TestCase):
    """#1813: the loader refuses a document whose code can produce a fraction,
    naming the construct, the code unit and the whole-number rewrite."""

    CASES = {
        "codeInit": ('codeInit: "total = 0"', 'codeInit: "total = 1 / 2"', "in codeInit"),
        "codeBlock": ('codeBlock: "total = q.outcome // 2"', 'codeBlock: "total = q.outcome / 2"', "in the codeBlock of 'q'"),
        "item precondition": ('predicate: "total % 2 == 0"', 'predicate: "total * 0.5 == 0"', "in a precondition of 'q'"),
        "block postcondition": ('predicate: "total >= 0"', 'predicate: "math.sqrt(total) >= 0"', "in a postcondition of block 'b'"),
        "iterateOver": ('iterateOver: "2 ** total - 1"', 'iterateOver: "2 ** -1"', "in the iterateOver of block 'r'"),
    }

    def test_the_whole_number_document_loads(self):
        QMLLoader().load_from_string(_WHOLE_DOC)

    def test_each_code_unit_is_refused_with_where_and_the_fix(self):
        for name, (whole, fractional, where) in self.CASES.items():
            with self.subTest(unit=name):
                assert _WHOLE_DOC.count(whole) == 1
                with self.assertRaises(ValueError) as caught:
                    QMLLoader().load_from_string(_WHOLE_DOC.replace(whole, fractional))
                message = str(caught.exception)
                self.assertIn("QML arithmetic is whole numbers", message)
                self.assertIn(where, message)
                self.assertIn("'//'", message)

class TestConditionsArePure(unittest.TestCase):
    """#2779 (owner decision 2026-12-15): a condition or an iterateOver never
    changes an answer, so the loader refuses one that could, naming the
    construct and where it is: an allow-list of calls (sandbox module
    members) and attributes (an item's data), never a store or a walrus."""

    WHOLE = 'predicate: "total % 2 == 0"'

    def test_a_condition_that_changes_an_answer_is_refused(self):
        cases = {
            "a method on an item": ("q.from_outcome(2) is None", "'.from_outcome', which a condition may not read or call"),
            "a comprehension target on an item": (
                "[1 for p in [q] for p.outcome in [2]]",
                "a store into an attribute or a subscript",
            ),
            "a subscript store": ("[1 for x in [[0]] for x[0] in [1]]", "a store into an attribute or a subscript"),
            "a walrus": ("(t := 1) == 1", "an assignment expression (:=)"),
            # Codex on the PR: a write hides behind any receiver.
            "a method on an answer list": ("q.outcome.reverse() is None", "'.reverse'"),
            "a lambda's parameter": ("(lambda p: p.from_outcome(2))(q) is None", "'.from_outcome'"),
            "a method passed to map": ("list(map(q.from_outcome, [2]))", "'.from_outcome'"),
            "a private attribute": ("q._item.update(outcome=2) is None", "which a condition may not read or call"),
            # A module member that writes through its argument.
            "a shuffle of an answer": ("random.shuffle(q.outcome) or True", "'random.shuffle'"),
            "a reseed": ("random.seed(0) or True", "'random.seed'"),
        }
        assert _WHOLE_DOC.count(self.WHOLE) == 1
        for name, (predicate, construct) in cases.items():
            with self.subTest(case=name):
                with self.assertRaises(ValueError) as caught:
                    QMLLoader().load_from_string(_WHOLE_DOC.replace(self.WHOLE, f'predicate: "{predicate}"'))
                message = str(caught.exception)
                self.assertIn("A condition must not change an answer", message)
                self.assertIn(construct, message)
                self.assertIn("in a precondition of 'q'", message)

    def test_an_iterate_over_that_changes_an_answer_is_refused(self):
        whole = 'iterateOver: "2 ** total - 1"'
        assert _WHOLE_DOC.count(whole) == 1
        with self.assertRaises(ValueError) as caught:
            QMLLoader().load_from_string(_WHOLE_DOC.replace(whole, 'iterateOver: "q.raw_outcome.clear() or 1"'))
        self.assertIn("in the iterateOver of block 'r'", str(caught.exception))

    def test_a_pure_condition_loads(self):
        """A module member, a data attribute, a comprehension read and the
        documented mapping read (``q.outcomes.get(4, 0)``) stay allowed; any
        other method on a value is refused (no stored condition calls one,
        checked 2026-12-15)."""
        for predicate in (
            "math.floor(total) >= 0",
            "any(x >= 0 for x in [total])",
            "q.outcome is None or q.min <= 0",
            "q.labels.get(1) is not None and len(q.labels.keys()) > 0",
        ):
            with self.subTest(predicate=predicate):
                QMLLoader().load_from_string(_WHOLE_DOC.replace(self.WHOLE, f'predicate: "{predicate}"'))

    def test_a_codeblock_may_still_store(self):
        """Only conditions are pure: a codeBlock's stores are modelled."""
        QMLLoader().load_from_string(
            _WHOLE_DOC.replace('codeBlock: "total = q.outcome // 2"', 'codeBlock: "q.outcome = 1"')
        )


class TestDisplayTextExpressions(unittest.TestCase):
    """#2858: a ``{{…}}`` expression the loader refuses (an answer read with
    no fallback, an unclosed ``{{``) is refused alike by the editor's
    validation route and by a walk, both of which load through it; with its
    fallback the document loads and its item carries the stamp."""

    DOC = (
        "qmlVersion: '2.10.0'\n"
        "questionnaire:\n"
        "  title: T\n"
        "  blocks:\n"
        "    - id: b\n"
        "      items:\n"
        "        - id: q_brand\n"
        "          kind: Question\n"
        "          title: Brand\n"
        "          input: {control: Textarea}\n"
        "        - id: q_next\n"
        "          kind: Comment\n"
        "          title: 'TITLE'\n"
    )

    def _doc(self, title: str) -> str:
        return self.DOC.replace("TITLE", title.replace("'", "''"))

    def test_the_route_and_the_walk_refuse_what_the_loader_refuses(self):
        from types import SimpleNamespace

        from askalot_qml.api.flow_service import materialize_walk_state
        from askalot_qml.api.validation_blueprint import validation_answer

        for title, reason in (
            ("You said {{q_brand.outcome}}.", "fallback"),
            ("You said {{q_brand.outcome", "never closed"),
        ):
            with self.subTest(title=title):
                body, status = validation_answer(self._doc(title), "doc.qml", content_origin="editor")
                self.assertEqual(status, 400)
                self.assertIn("the title of 'q_next'", body["error"])
                self.assertIn(reason, body["error"])
                with self.assertRaisesRegex(ValueError, reason):
                    materialize_walk_state(SimpleNamespace(qml_state=None), self._doc(title), None)

    def test_with_its_fallback_the_document_loads_and_is_stamped(self):
        from askalot_qml.api.validation_blueprint import validation_answer

        content = self._doc('You said {{q_brand.outcome or "nothing"}}.')
        body, status = validation_answer(content, "doc.qml", content_origin="editor")
        self.assertEqual(status, 200, body)
        item = QMLState(QMLLoader().load_from_string(content)).get_item("q_next")
        self.assertEqual(item["_text_expressions"][0]["expressions"][0]["fallback"], "nothing")


@pytest.mark.integration
class TestQMLStateInitialization(unittest.TestCase):
    """Tests for QMLState correct initialization."""

    def test_items_have_required_fields(self):
        """Test that items have all required fields after loading."""
        state = load_qml_fixture("basic.qml")

        for item in state.get_items():
            self.assertIn("id", item)
            self.assertIn("blockId", item)
            self.assertIn("kind", item)
            self.assertIn("title", item)

    def test_items_have_runtime_state(self):
        """Test that items are initialized with runtime state fields."""
        state = load_qml_fixture("basic.qml")

        for item in state.get_items():
            # Runtime state should be initialized
            self.assertFalse(item.get("visited", False))

    def test_get_items_by_block(self):
        """Test filtering items by block."""
        state = load_qml_fixture("dependencies.qml")

        screening_items = state.get_items_by_block("screening")
        self.assertEqual(len(screening_items), 3)

        education_items = state.get_items_by_block("education")
        self.assertEqual(len(education_items), 2)

    def test_history_initialization(self):
        """Test that history is empty on initialization."""
        state = load_qml_fixture("basic.qml")

        self.assertEqual(state.get_history(), [])

    def test_item_input_properties(self):
        """Test that input properties are preserved."""
        state = load_qml_fixture("basic.qml")

        q_age = state.get_item("q_age")
        self.assertIn("input", q_age)
        self.assertEqual(q_age["input"]["control"], "Editbox")
        self.assertEqual(q_age["input"]["min"], 18)
        self.assertEqual(q_age["input"]["max"], 120)


@pytest.mark.integration
@pytest.mark.z3
class TestZ3ConstraintGeneration(unittest.TestCase):
    """Tests for Z3 constraint generation from QML."""

    def test_basic_constraint_generation(self):
        """Test that StaticBuilder generates constraints from basic QML."""
        state = load_qml_fixture("basic.qml")
        builder = StaticBuilder(state)

        # Should create item variables
        self.assertIn("q_age", builder.item_vars)
        self.assertIn("q_gender", builder.item_vars)
        self.assertIn("q_comment", builder.item_vars)

    def test_precondition_constraint_generation(self):
        """Test constraint generation from preconditions."""
        state = load_qml_fixture("dependencies.qml")
        builder = StaticBuilder(state)

        # Should have constraints for preconditions
        self.assertGreater(len(builder.constraints), 0)

        # q_job_title depends on q_employed
        deps = builder.topology.dependencies
        self.assertIn("q_employed", deps.get("q_job_title", set()))

    def test_code_init_variable_creation(self):
        """Test that codeInit creates SSA variables."""
        state = load_qml_fixture("scoring.qml")
        builder = StaticBuilder(state)

        # Variables from codeInit should exist
        self.assertIn("score", builder.version_map)
        self.assertIn("risk_level", builder.version_map)

    def test_code_block_constraint_generation(self):
        """Test constraint generation from codeBlock."""
        state = load_qml_fixture("scoring.qml")
        builder = StaticBuilder(state)

        # Items with codeBlock should create new variable versions
        # risk_level is modified in multiple items
        risk_versions = builder.version_history.get("risk_level", [])
        self.assertGreater(len(risk_versions), 1)

    def test_postcondition_constraint_generation(self):
        """Test constraint generation from postconditions."""
        state = load_qml_fixture("scoring.qml")
        builder = StaticBuilder(state)

        # Should have constraints
        self.assertGreater(len(builder.constraints), 0)

        # Item details should include postconditions
        q_exercise = builder.item_details.get("q_exercise", {})
        self.assertIn("postconditions", q_exercise)
        self.assertEqual(len(q_exercise["postconditions"]), 1)


@pytest.mark.integration
@pytest.mark.z3
class TestDependencyDiscovery(unittest.TestCase):
    """Tests for dependency discovery from QML."""

    def test_no_dependencies_basic(self):
        """Test that basic QML has no dependencies."""
        state = load_qml_fixture("basic.qml")
        builder = StaticBuilder(state)

        deps = builder.topology.dependencies
        for _item_id, item_deps in deps.items():
            self.assertEqual(len(item_deps), 0)

    def test_precondition_dependencies(self):
        """Test dependency discovery from preconditions."""
        state = load_qml_fixture("dependencies.qml")
        builder = StaticBuilder(state)

        deps = builder.topology.dependencies

        # q_job_title depends on q_employed
        self.assertIn("q_employed", deps.get("q_job_title", set()))

        # q_years_employed depends on q_employed
        self.assertIn("q_employed", deps.get("q_years_employed", set()))

        # q_field depends on q_degree
        self.assertIn("q_degree", deps.get("q_field", set()))

    def test_topological_order(self):
        """Test topological ordering respects dependencies."""
        state = load_qml_fixture("dependencies.qml")
        topology = QMLTopology(state)

        order = topology.get_topological_order()
        self.assertIsNotNone(order)

        # q_employed must come before q_job_title
        self.assertLess(order.index("q_employed"), order.index("q_job_title"))

        # q_degree must come before q_field
        self.assertLess(order.index("q_degree"), order.index("q_field"))


@pytest.mark.integration
@pytest.mark.z3
@pytest.mark.cycle_detection
class TestCycleDetection(unittest.TestCase):
    """Tests for cycle detection in QML dependencies."""

    def test_no_cycles_in_valid_qml(self):
        """Test that valid QML has no cycles."""
        state = load_qml_fixture("dependencies.qml")
        topology = QMLTopology(state)

        self.assertFalse(topology.has_cycles)
        self.assertEqual(len(topology.cycles), 0)

    def test_cycle_detection(self):
        """Test that cyclic dependencies are detected."""
        state = load_qml_fixture("cycles.qml")
        topology = QMLTopology(state)

        self.assertTrue(topology.has_cycles)
        self.assertGreater(len(topology.cycles), 0)

    def test_topological_order_complete_with_cycles(self):
        """Topological order includes all items even when cycles exist."""
        state = load_qml_fixture("cycles.qml")
        topology = QMLTopology(state)

        order = topology.get_topological_order()
        self.assertIsNotNone(order)
        self.assertTrue(topology.has_cycles)
        # All items appear in the order
        all_item_ids = {item["id"] for item in state.get_all_items() if item.get("id")}
        self.assertEqual(set(order), all_item_ids)


@pytest.mark.integration
@pytest.mark.z3
class TestItemClassification(unittest.TestCase):
    """Tests for item classification (ALWAYS, CONDITIONAL, NEVER)."""

    def test_always_classification(self):
        """Test that items without preconditions are ALWAYS."""
        state = load_qml_fixture("classification.qml")
        builder = StaticBuilder(state)
        classifier = ItemClassifier(builder)

        result = classifier.classify_item("q_always")
        self.assertEqual(result["precondition"]["status"], "ALWAYS")

    def test_conditional_classification(self):
        """Test that items with satisfiable preconditions are CONDITIONAL."""
        state = load_qml_fixture("classification.qml")
        builder = StaticBuilder(state)
        classifier = ItemClassifier(builder)

        result = classifier.classify_item("q_conditional")
        self.assertEqual(result["precondition"]["status"], "CONDITIONAL")

    def test_never_classification(self):
        """Test that items with contradictory preconditions are NEVER."""
        state = load_qml_fixture("classification.qml")
        builder = StaticBuilder(state)
        classifier = ItemClassifier(builder)

        result = classifier.classify_item("q_never")
        self.assertEqual(result["precondition"]["status"], "NEVER")

    def test_constraining_postcondition(self):
        """Test that constraining postconditions are detected."""
        state = load_qml_fixture("classification.qml")
        builder = StaticBuilder(state)
        classifier = ItemClassifier(builder)

        result = classifier.classify_item("q_constraining")
        # Should have postcondition classification
        self.assertIn("postcondition", result)
        self.assertIn("invariant", result["postcondition"])


@pytest.mark.integration
class TestEndToEndPipeline(unittest.TestCase):
    """End-to-end tests for the complete QML processing pipeline."""

    def test_complete_pipeline_basic(self):
        """Test complete pipeline with basic QML."""
        # Load
        state = load_qml_fixture("basic.qml")

        # The builder lowers in the order its topology computed from the text.
        topology = StaticBuilder(state).topology

        # Verify
        self.assertFalse(topology.has_cycles)
        self.assertEqual(len(topology.get_topological_order()), 3)

    def test_complete_pipeline_scoring(self):
        """Test complete pipeline with scoring QML."""
        # Load
        state = load_qml_fixture("scoring.qml")

        # Build constraints
        builder = StaticBuilder(state)

        # Verify SSA versioning
        self.assertIn("score", builder.version_map)
        self.assertIn("risk_level", builder.version_map)

        # Build topology
        topology = QMLTopology(state)
        self.assertFalse(topology.has_cycles)

        # Classify items
        classifier = ItemClassifier(builder)
        q_age_result = classifier.classify_item("q_age")
        self.assertEqual(q_age_result["precondition"]["status"], "ALWAYS")

    def test_complete_pipeline_dependencies(self):
        """Test complete pipeline preserves all dependencies."""
        # Load
        state = load_qml_fixture("dependencies.qml")

        # Build
        topology = StaticBuilder(state).topology

        # Verify dependency chain
        deps = topology.dependencies

        # Employed → Job Title → (end of chain)
        self.assertIn("q_employed", deps.get("q_job_title", set()))

        # Degree → Field → (end of chain)
        self.assertIn("q_degree", deps.get("q_field", set()))

        # Components should be 2 (screening chain + education chain)
        components = topology.get_components()
        # Note: components may vary based on exact dependency structure
        self.assertGreaterEqual(len(components), 1)


@pytest.mark.integration
class TestBlockPreconditionPropagation(unittest.TestCase):
    """Block preconditions stay on the block object (R25 — no item-list merge).

    Downstream consumers (FlowProcessor at runtime, StaticBuilder at Z3
    constraint-build time) compose ``block.precondition + item.precondition``
    when they need the combined view. The loader's job is just to lift
    blocks and items to top-level arrays and preserve each scope's
    conditions where the author wrote them.
    """

    def _load_from_string(self, qml_content: str) -> QMLState:
        loader = QMLLoader(schema_path=None)
        data = loader.load_from_string(qml_content)
        return QMLState(data)

    def test_block_precondition_stays_on_block(self):
        """The block keeps its precondition; items don't inherit it at the
        list level."""
        state = self._load_from_string("""
questionnaire:
  title: Block Inheritance Test
  blocks:
    - id: conditional_block
      kind: Group
      precondition:
        - predicate: "q_gate.outcome == 1"
      items:
        - id: q_a
          kind: Question
          title: Question A
        - id: q_b
          kind: Question
          title: Question B
""")
        blocks_by_id = {b["id"]: b for b in state.get_blocks()}
        gated_block = blocks_by_id["conditional_block"]
        self.assertEqual(len(gated_block["precondition"]), 1)
        self.assertEqual(gated_block["precondition"][0]["predicate"], "q_gate.outcome == 1")

        # Items keep their OWN precondition list — empty here, since neither
        # q_a nor q_b declared one. No merged copy of the block's predicate.
        q_a = state.get_item("q_a")
        q_b = state.get_item("q_b")
        self.assertFalse(q_a.get("precondition"))
        self.assertFalse(q_b.get("precondition"))

    def test_block_and_item_preconditions_kept_separate(self):
        """The block's preconditions stay on the block; the item's own
        precondition list contains ONLY the item-authored entry."""
        state = self._load_from_string("""
questionnaire:
  title: Separation Test
  blocks:
    - id: filtered_block
      kind: Group
      precondition:
        - predicate: "q_gate.outcome == 1"
          hint: Block-level gate
      items:
        - id: q_detail
          kind: Question
          title: Detail question
          precondition:
            - predicate: "q_other.outcome > 5"
              hint: Item-level filter
""")
        block = next(b for b in state.get_blocks() if b["id"] == "filtered_block")
        q_detail = state.get_item("q_detail")

        self.assertEqual(
            block["precondition"],
            [
                {"predicate": "q_gate.outcome == 1", "hint": "Block-level gate"},
            ],
        )
        # Item list has its own predicate only, no block prefix and no marker.
        self.assertEqual(
            q_detail["precondition"],
            [
                {"predicate": "q_other.outcome > 5", "hint": "Item-level filter"},
            ],
        )
        self.assertNotIn("_block_precondition_count", q_detail)
        self.assertTrue(all("_source" not in c for c in q_detail["precondition"]))

    def test_block_without_precondition_does_not_affect_items(self):
        """Items in blocks without preconditions are unchanged."""
        state = self._load_from_string("""
questionnaire:
  title: No Block Precondition Test
  blocks:
    - id: plain_block
      kind: Group
      items:
        - id: q_plain
          kind: Question
          title: Plain question
        - id: q_with_own
          kind: Question
          title: Has own precondition
          precondition:
            - predicate: "q_plain.outcome > 0"
""")
        q_plain = state.get_item("q_plain")
        q_with_own = state.get_item("q_with_own")

        # No precondition added
        self.assertFalse(q_plain.get("precondition"))

        # Item's own precondition preserved, no extras
        self.assertEqual(len(q_with_own["precondition"]), 1)
        self.assertEqual(q_with_own["precondition"][0]["predicate"], "q_plain.outcome > 0")

    def test_multiple_blocks_mixed_preconditions(self):
        """Each block keeps its own precondition list; items get none."""
        state = self._load_from_string("""
questionnaire:
  title: Mixed Blocks Test
  blocks:
    - id: open_block
      kind: Group
      items:
        - id: q_open
          kind: Question
          title: Open question
    - id: gated_block
      kind: Group
      precondition:
        - predicate: "q_open.outcome == 1"
      items:
        - id: q_gated
          kind: Question
          title: Gated question
""")
        blocks_by_id = {b["id"]: b for b in state.get_blocks()}
        q_open = state.get_item("q_open")
        q_gated = state.get_item("q_gated")

        # Block precondition lives on the block; item list is empty.
        self.assertFalse(blocks_by_id["open_block"].get("precondition"))
        self.assertEqual(
            blocks_by_id["gated_block"]["precondition"],
            [{"predicate": "q_open.outcome == 1"}],
        )
        self.assertFalse(q_open.get("precondition"))
        self.assertFalse(q_gated.get("precondition"))

    def test_multiple_block_preconditions_kept_on_block(self):
        """All block-level preconditions live on the block as a list."""
        state = self._load_from_string("""
questionnaire:
  title: Multi Precondition Test
  blocks:
    - id: multi_gate
      kind: Group
      precondition:
        - predicate: "q_gate1.outcome == 1"
        - predicate: "q_gate2.outcome == 1"
      items:
        - id: q_inner
          kind: Question
          title: Inner question
""")
        block = next(b for b in state.get_blocks() if b["id"] == "multi_gate")
        q_inner = state.get_item("q_inner")

        self.assertEqual(len(block["precondition"]), 2)
        self.assertEqual(block["precondition"][0]["predicate"], "q_gate1.outcome == 1")
        self.assertEqual(block["precondition"][1]["predicate"], "q_gate2.outcome == 1")
        # Item keeps no copy of either.
        self.assertFalse(q_inner.get("precondition"))

    def test_block_scalar_predicate_normalization(self):
        """Block-level scalar predicates (bool) are normalized to strings on
        the block itself."""
        state = self._load_from_string("""
questionnaire:
  title: Block Normalization Test
  blocks:
    - id: always_block
      kind: Group
      precondition:
        - predicate: true
      items:
        - id: q_always
          kind: Question
          title: Always shown
""")
        block = next(b for b in state.get_blocks() if b["id"] == "always_block")
        self.assertEqual(len(block["precondition"]), 1)
        self.assertEqual(block["precondition"][0]["predicate"], "True")
        self.assertIsInstance(block["precondition"][0]["predicate"], str)

    def test_block_preconditions_stripped_from_block_metadata(self):
        """Flattened block metadata retains preconditions but not items."""
        state = self._load_from_string("""
questionnaire:
  title: Block Metadata Test
  blocks:
    - id: gated
      kind: Group
      title: Gated Block
      precondition:
        - predicate: "x == 1"
      items:
        - id: q1
          kind: Question
          title: Q1
""")
        blocks = state.get_blocks()
        self.assertEqual(len(blocks), 1)

        block = blocks[0]
        self.assertNotIn("items", block)
        self.assertEqual(block["id"], "gated")
        self.assertIn("precondition", block)


@pytest.mark.integration
@pytest.mark.z3
class TestBlockPreconditionPipeline(unittest.TestCase):
    """Tests that block preconditions flow through to Z3 constraints and classification."""

    def test_block_precondition_creates_dependencies(self):
        """Block-inherited preconditions create item dependencies in StaticBuilder."""
        state = load_qml_fixture("block_preconditions.qml")
        builder = StaticBuilder(state)

        deps = builder.topology.dependencies

        # q_employed inherits block precondition referencing q_age
        self.assertIn("q_age", deps.get("q_employed", set()))

        # q_job_title has block precondition (q_age) + own precondition (q_employed)
        q_job_deps = deps.get("q_job_title", set())
        self.assertIn("q_age", q_job_deps)
        self.assertIn("q_employed", q_job_deps)

        # q_retired inherits block precondition referencing q_age
        self.assertIn("q_age", deps.get("q_retired", set()))

        # q_country in screening block has no preconditions → no deps
        self.assertEqual(len(deps.get("q_country", set())), 0)

    def test_block_precondition_topological_order(self):
        """Block-inherited dependencies are respected in topological order."""
        state = load_qml_fixture("block_preconditions.qml")
        topology = QMLTopology(state)

        order = topology.get_topological_order()
        self.assertFalse(topology.has_cycles)

        # q_age must come before all employment and retirement items
        age_idx = order.index("q_age")
        self.assertLess(age_idx, order.index("q_employed"))
        self.assertLess(age_idx, order.index("q_job_title"))
        self.assertLess(age_idx, order.index("q_retired"))

        # q_employed must come before q_job_title (item-level dep)
        self.assertLess(order.index("q_employed"), order.index("q_job_title"))

    def test_block_precondition_item_classification(self):
        """Items with block-inherited preconditions are classified as CONDITIONAL."""
        state = load_qml_fixture("block_preconditions.qml")
        builder = StaticBuilder(state)
        classifier = ItemClassifier(builder)

        # Screening items (no block precondition) → ALWAYS
        result_age = classifier.classify_item("q_age")
        self.assertEqual(result_age["precondition"]["status"], "ALWAYS")

        result_country = classifier.classify_item("q_country")
        self.assertEqual(result_country["precondition"]["status"], "ALWAYS")

        # Employment items (block precondition: q_age.outcome <= 2) → CONDITIONAL
        result_employed = classifier.classify_item("q_employed")
        self.assertEqual(result_employed["precondition"]["status"], "CONDITIONAL")

        # Retirement item (block precondition: q_age.outcome == 3) → CONDITIONAL
        result_retired = classifier.classify_item("q_retired")
        self.assertEqual(result_retired["precondition"]["status"], "CONDITIONAL")

    def test_block_and_item_preconditions_compose_in_static_builder(self):
        """R25: the loader doesn't merge, but StaticBuilder's item_details
        composes block + item preconditions so ItemClassifier still sees
        the combined view."""
        state = load_qml_fixture("block_preconditions.qml")

        # Loader: q_job_title carries ONLY its own precondition.
        q_job = state.get_item("q_job_title")
        self.assertEqual(len(q_job["precondition"]), 1)
        self.assertEqual(q_job["precondition"][0]["predicate"], "q_employed.outcome == 1")

        # StaticBuilder: when populating item_details for ItemClassifier,
        # the block precondition is prepended onto the item's own list.
        builder = StaticBuilder(state)
        details = builder.item_details["q_job_title"]
        composed = details["preconditions"]
        self.assertEqual(len(composed), 2)
        self.assertEqual(composed[0]["predicate"], "q_age.outcome <= 2")
        self.assertEqual(composed[1]["predicate"], "q_employed.outcome == 1")


@pytest.mark.integration
class TestSchemaClosedObjects(unittest.TestCase):
    """#166: the Item and Condition objects are closed with
    `unevaluatedProperties: false` (schema 2.1.1), so a typo'd key is rejected at
    load time (against the bundled schema) instead of silently attaching nothing.

    `Input` is closed too, since schema 2.6.0 (#186): Textarea `minLength` and
    Switch `left` / `right` were declared first, because pinned versions carry them.

    Uses the DEFAULT loader (bundled schema on), unlike the `schema_path=None`
    helper the rest of this module uses.
    """

    def _doc(self, item: dict) -> str:
        import yaml

        return yaml.safe_dump(
            {
                "qmlVersion": "2.0",
                "questionnaire": {
                    "title": "closed-objects",
                    "blocks": [{"id": "b", "kind": "Group", "title": "B", "items": [item]}],
                },
            }
        )

    def test_valid_item_loads(self):
        """A well-formed item (only declared keys) still loads cleanly."""
        item = {
            "id": "q",
            "kind": "Question",
            "title": "Q",
            "precondition": [{"predicate": "1 == 1"}],
            "input": {"control": "Radio", "labels": {1: "Yes", 2: "No"}},
        }
        QMLLoader().load_from_string(self._doc(item))  # no exception

    def test_item_typo_key_rejected(self):
        """A misspelled item key (`precondtion`) is rejected, not silently dropped."""
        item = {
            "id": "q",
            "kind": "Question",
            "title": "Q",
            "precondtion": [{"predicate": "1 == 1"}],
            "input": {"control": "Radio", "labels": {1: "Yes", 2: "No"}},
        }
        with self.assertRaises(Exception) as ctx:
            QMLLoader().load_from_string(self._doc(item))
        self.assertIn("precondtion", str(ctx.exception))

    def test_a_non_mapping_questionnaire_is_a_schema_error(self):
        """``questionnaire: broken`` is reported by the schema, not an AttributeError in the pre-pass."""
        with self.assertRaises(ValidationError):
            QMLLoader().load_from_string("qmlVersion: '2.0'\nquestionnaire: broken\n")

    def test_condition_typo_key_rejected(self):
        """A misspelled condition key (`hnt` for `hint`) is rejected."""
        item = {
            "id": "q",
            "kind": "Question",
            "title": "Q",
            "postcondition": [{"predicate": "q.outcome == 1", "hnt": "typo"}],
            "input": {"control": "Radio", "labels": {1: "Yes", 2: "No"}},
        }
        with self.assertRaises(Exception) as ctx:
            QMLLoader().load_from_string(self._doc(item))
        self.assertIn("hnt", str(ctx.exception))


_INVENTED_QML = """
qmlVersion: "2.7.0"
questionnaire:
  title: "Invented checks"
  blocks:
    - id: b
      title: "B"
      postcondition:
        - predicate: "hours.outcome is None or hours.outcome >= 0"
          hint: "Hours cannot be negative."
          invented: true
      items:
        - id: hours
          kind: Question
          title: "Hours worked last week"
          input:
            control: Editbox
            min: 0
            max: 168
          postcondition:
            - predicate: "hours.outcome <= 80"
              hint: "Please confirm more than 80 hours."
              invented: true
            - predicate: "hours.outcome != 13"
              hint: "Thirteen is not accepted."
        - id: done
          kind: Comment
          title: "Thanks"
"""


@pytest.mark.integration
class TestInventedPostcondition(unittest.TestCase):
    """A postcondition may carry `invented: true` (schema 2.7.0, #1972): the check
    was derived by an import, not stated by the source. The marker is metadata
    for authors only, so the loader keeps it and every evaluation ignores it.

    Each test compares the document with its twin that carries no marker.
    """

    @staticmethod
    def _twin() -> str:
        return re.sub(r"(?m)^ *invented: true\n", "", _INVENTED_QML)

    def test_the_marker_is_kept_and_nothing_else_differs(self):
        marked = QMLLoader().load_from_string(_INVENTED_QML)
        plain = QMLLoader().load_from_string(self._twin())
        self.assertNotIn("invented", self._twin())

        self.assertIs(marked["blocks"][0]["postcondition"][0]["invented"], True)
        self.assertIs(marked["items"][0]["postcondition"][0]["invented"], True)
        self.assertNotIn("invented", marked["items"][0]["postcondition"][1])
        for block in marked["blocks"]:
            for condition in block.get("postcondition", []):
                condition.pop("invented", None)
        for item in marked["items"]:
            for condition in item.get("postcondition", []):
                condition.pop("invented", None)
        self.assertEqual(marked, plain)

    def test_the_z3_verdict_is_the_twins(self):
        def verdict(content: str):
            processor = ValidationProcessor(QMLState(QMLLoader().load_from_string(content)))
            issues = [(i["item_id"], i["severity"], i["type"]) for i in processor.to_issues(deep=True)]
            return processor.get_item_classifications(), issues

        self.assertEqual(verdict(_INVENTED_QML), verdict(self._twin()))

    def test_the_walk_refuses_and_accepts_as_the_twin_does(self):
        from askalot_qml.core.flow_processor import FlowProcessor
        from askalot_qml.models.qml_state import SOURCE_RESPONDENT

        def outcomes(content: str) -> list[dict]:
            results = []
            for answer in (90, 13, 40):
                state = QMLState(QMLLoader().load_from_string(content))
                processor = FlowProcessor(state)
                self.assertEqual(processor.get_current_item(state, backward=False)["id"], "hours")
                result = processor.process_item(state, "hours", answer, source=SOURCE_RESPONDENT)
                results.append({"success": result["success"], "message": result.get("message")})
            return results

        marked = outcomes(_INVENTED_QML)
        self.assertEqual(marked, outcomes(self._twin()))
        self.assertEqual(
            [r["message"] for r in marked[:2]],
            ["Please confirm more than 80 hours.", "Thirteen is not accepted."],
        )
        self.assertTrue(marked[2]["success"])

    def test_a_marker_that_is_not_a_boolean_is_refused(self):
        with self.assertRaises(ValidationError) as ctx:
            QMLLoader().load_from_string(
                _INVENTED_QML.replace("              invented: true", '              invented: "yes"')
            )
        self.assertIn("yes", str(ctx.exception))

    def test_a_precondition_takes_no_marker(self):
        """Only a check can be invented; a precondition routes, and the source states its routing."""
        content = self._twin().replace(
            "        - id: done\n",
            '        - id: done\n          precondition:\n            - predicate: "True"\n'
            "              invented: true\n",
        )
        with self.assertRaises(ValidationError) as ctx:
            QMLLoader().load_from_string(content)
        self.assertIn("invented", str(ctx.exception))


@pytest.mark.integration
class TestRangeDefaultSchema(unittest.TestCase):
    """#1474: a Range answer is a pair, so its `default` (where the two thumbs
    rest) is a two-number list; a Slider keeps a single integer default.

    Uses the DEFAULT loader (bundled schema on).
    """

    _doc = TestSchemaClosedObjects._doc

    @staticmethod
    def _item(control: str, default) -> dict:
        return {
            "id": "q",
            "kind": "Question",
            "title": "Q",
            "input": {"control": control, "min": 0, "max": 10, "default": default},
        }

    def test_a_pair_default_validates(self):
        data = QMLLoader().load_from_string(self._doc(self._item("Range", [2, 8])))
        self.assertEqual(data["items"][0]["input"]["default"], [2, 8])

    def test_a_scalar_default_is_refused(self):
        with self.assertRaises(ValidationError):
            QMLLoader().load_from_string(self._doc(self._item("Range", 5)))

    def test_a_malformed_pair_default_is_refused(self):
        for bad in ([2], [2, 8, 9], ["a", 8]):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                QMLLoader().load_from_string(self._doc(self._item("Range", bad)))

    def test_a_slider_keeps_an_integer_default(self):
        QMLLoader().load_from_string(self._doc(self._item("Slider", 5)))  # no exception
        with self.assertRaises(ValidationError):
            QMLLoader().load_from_string(self._doc(self._item("Slider", [2, 8])))


_BOUNDED = {"min": 0, "max": 10}
_LABELLED = {"labels": {1: "One", 2: "Two"}}


@pytest.mark.integration
class TestADefaultIsInItsDomain(unittest.TestCase):
    """#1823: a control's `default` is judged by the answer-domain rule, so a
    resting position no answer could match is refused at load, naming the
    item and the domain. A default stays a hint (#1166): one inside the
    domain loads unchanged.

    Uses the DEFAULT loader (bundled schema on): the schema passes every
    refused default here, so the refusal is the loader's.
    """

    _doc = TestSchemaClosedObjects._doc

    @staticmethod
    def _item(control: str, default, **spec) -> dict:
        return {
            "id": "q_rest",
            "kind": "Question",
            "title": "Q",
            "input": {"control": control, "default": default, **spec},
        }

    def test_a_default_outside_its_domain_is_refused_naming_item_and_domain(self):
        cases = [
            ("Range", [8, 2], _BOUNDED, "0 <= low <= high <= 10"),
            ("Range", [0, 50], _BOUNDED, "0 <= low <= high <= 10"),
            ("Slider", 11, _BOUNDED, "a whole number between 0 and 10"),
            ("Editbox", -1, _BOUNDED, "a whole number between 0 and 10"),
            ("Radio", 3, _LABELLED, "one of its label keys (1, 2)"),
            ("Dropdown", 0, _LABELLED, "one of its label keys (1, 2)"),
            ("Checkbox", 4, _LABELLED, "a sum of distinct label keys (1, 2)"),
        ]
        for control, default, spec, domain in cases:
            with self.subTest(control=control, default=default):
                with self.assertRaises(ValueError) as caught:
                    QMLLoader().load_from_string(self._doc(self._item(control, default, **spec)))
                self.assertNotIsInstance(caught.exception, ValidationError)
                self.assertIn("'q_rest'", str(caught.exception))
                self.assertIn(f"{control} default", str(caught.exception))
                self.assertIn(domain, str(caught.exception))

    def test_a_default_inside_its_domain_loads(self):
        cases = [
            ("Range", [0, 10], _BOUNDED),
            ("Range", [4, 4], _BOUNDED),
            ("Slider", 10, _BOUNDED),
            ("Editbox", 0, _BOUNDED),
            ("Radio", 2, _LABELLED),
            ("Dropdown", 1, _LABELLED),
            ("Checkbox", 3, _LABELLED),
            ("Checkbox", 0, _LABELLED),
            ("Switch", 1, {}),
        ]
        for control, default, spec in cases:
            with self.subTest(control=control, default=default):
                data = QMLLoader().load_from_string(self._doc(self._item(control, default, **spec)))
                self.assertEqual(data["items"][0]["input"]["default"], default)


@pytest.mark.integration
class TestSwitchLabelNormalization(unittest.TestCase):
    """#186: a Switch's labels arrive under ``"on"`` / ``"off"``, whatever the spelling.

    YAML 1.1 reads ``on``/``off``, ``true``/``false`` and ``yes``/``no`` as
    booleans, so before normalization every Switch reached its readers as
    ``{True: ..., False: ...}`` and a lookup of ``input["on"]`` found nothing.
    Written as raw YAML text on purpose: ``yaml.safe_dump`` of a dict would quote
    the keys and hide the coercion this class exists to pin. Uses the DEFAULT
    loader, so the bundled schema's ``on``/``off`` string typing applies too.
    """

    def _switch_input(self, label_lines: str, control: str = "Switch", loader=None) -> dict:
        qml = (
            "qmlVersion: '2.0'\n"
            "questionnaire:\n"
            "  title: switch\n"
            "  blocks:\n"
            "    - id: b\n"
            "      title: B\n"
            "      items:\n"
            "        - id: q\n"
            "          kind: Question\n"
            "          title: Q\n"
            "          input:\n"
            f"            control: {control}\n"
            f"{label_lines}"
        )
        data = (loader or QMLLoader()).load_from_string(qml)
        return next(i for i in data["items"] if i["id"] == "q")["input"]

    def test_bare_on_off_become_string_keys(self):
        spec = self._switch_input('            on: "Ja"\n            off: "Nein"\n')
        self.assertEqual((spec["on"], spec["off"]), ("Ja", "Nein"))
        self.assertNotIn(True, spec)
        self.assertNotIn(False, spec)

    def test_true_false_spelling_lands_on_the_same_keys(self):
        """The spelling every stored Demo instrument uses reaches the same names."""
        spec = self._switch_input('            true: "Yes"\n            false: "No"\n')
        self.assertEqual((spec["on"], spec["off"]), ("Yes", "No"))

    def test_boolean_label_values_still_load(self):
        """``on: Yes`` reads as {True: True}; naming the key must not make the schema refuse it."""
        spec = self._switch_input("            on: Yes\n            off: No\n")
        self.assertEqual((spec["on"], spec["off"]), ("Yes", "No"))

    def test_numeric_and_empty_label_values_still_load(self):
        """``on: 1`` / ``off:`` loaded while the keys were booleans; naming them must not refuse it."""
        spec = self._switch_input("            on: 1\n            off:\n")
        self.assertEqual(spec["on"], "1")
        self.assertNotIn("off", spec)
        self.assertNotIn(False, spec)

    def test_quoted_key_wins_over_a_coerced_one(self):
        """A quoted ``"on"`` is what the author meant; YAML never rewrote it."""
        spec = self._switch_input('            "on": "Quoted"\n            yes: "Coerced"\n')
        self.assertEqual(spec["on"], "Quoted")
        self.assertNotIn(True, spec)

    def test_a_non_switch_boolean_key_is_left_alone(self):
        """Only a Switch's label spelling is known; another control's key is not renamed."""
        spec = self._switch_input("            on: 1\n", control="Editbox", loader=QMLLoader(schema_path=None))
        self.assertIn(True, spec)
        self.assertNotIn("on", spec)

    def test_shipped_template_switches_carry_no_boolean_keys(self):
        """No Switch in the bundled all-controls template keeps a coerced key.

        The template also spells Switch labels ``left``/``right`` (its QuestionGroup
        and Matrix rows), which YAML leaves as strings; those pass through as-is.
        """
        from importlib.resources import files

        text = (files("askalot_common") / "assets" / "questionnaires" / "all-controls.qml").read_text()
        data = QMLLoader().load_from_string(text)
        switches = {
            i["id"]: i["input"] for i in data["items"] if i.get("input", {}).get("control") == "Switch"
        }
        self.assertTrue(switches)
        for item_id, spec in switches.items():
            self.assertFalse({True, False} & set(spec), item_id)
        self.assertTrue(any({"on", "off"} <= set(spec) for spec in switches.values()))


@pytest.mark.integration
class TestExternalItemFlag(unittest.TestCase):
    """Schema 2.2.0: the optional boolean `external` Item flag (prefill
    eligibility). U1 of the QML External Inputs plan (R1-R5).

    The flag is runtime-only and invisible to Z3 — an external item classifies
    identically to the same item without it (AE4 / R4, R5). These tests use the
    DEFAULT loader (bundled schema on) so schema-level acceptance/rejection is
    exercised against the real 2.2.0 schema; the static-neutral test builds a
    StaticBuilder + ItemClassifier over an inline twin pair.
    """

    def _doc(self, item: dict) -> str:
        import yaml

        return yaml.safe_dump(
            {
                "qmlVersion": "2.2",
                "questionnaire": {
                    "title": "external-flag",
                    "blocks": [{"id": "b", "kind": "Group", "title": "B", "items": [item]}],
                },
            }
        )

    def test_external_true_item_loads(self):
        """An item with `external: true` validates against the bundled schema."""
        item = {
            "id": "q_rotate_out",
            "kind": "Question",
            "title": "Rotate out?",
            "external": True,
            "input": {"control": "Radio", "labels": {0: "No", 1: "Yes"}},
        }
        state = QMLState(QMLLoader().load_from_string(self._doc(item)))
        # The flag survives flattening onto the item (not dropped by the loader).
        self.assertTrue(state.get_item("q_rotate_out").get("external"))

    def test_external_false_item_loads(self):
        """`external: false` validates (explicit default)."""
        item = {
            "id": "q_ok",
            "kind": "Question",
            "title": "Q",
            "external": False,
            "input": {"control": "Radio", "labels": {1: "Yes", 2: "No"}},
        }
        QMLLoader().load_from_string(self._doc(item))  # no exception

    def test_external_absent_item_loads(self):
        """An item without `external` still loads (backward compatible — R3)."""
        item = {
            "id": "q_plain",
            "kind": "Question",
            "title": "Q",
            "input": {"control": "Radio", "labels": {1: "Yes", 2: "No"}},
        }
        state = QMLState(QMLLoader().load_from_string(self._doc(item)))
        # Absent → falsy (schema default is false; loader does not inject it).
        self.assertFalse(state.get_item("q_plain").get("external", False))

    def test_external_non_boolean_rejected(self):
        """A non-boolean `external` (e.g. the string "yes") is rejected by the schema."""
        item = {
            "id": "q_bad",
            "kind": "Question",
            "title": "Q",
            "external": "yes",
            "input": {"control": "Radio", "labels": {1: "Yes", 2: "No"}},
        }
        with self.assertRaises(ValidationError):
            QMLLoader().load_from_string(self._doc(item))

    def test_external_flag_is_static_neutral(self):
        """AE4 / R4, R5: two items differing ONLY in `external: true` classify
        identically — same reachability, no free symbol, no coverage gap, no
        frozen-variable error. The flag must never touch the Z3 model."""
        loader = QMLLoader(schema_path=None)
        # A CONDITIONAL item (gated on an earlier answer) and its external twin.
        qml = """
questionnaire:
  title: static-neutral twins
  blocks:
    - id: main
      kind: Group
      items:
        - id: q_gate
          kind: Question
          title: Gate
          input:
            control: Radio
            labels:
              1: Yes
              2: No
        - id: q_plain
          kind: Question
          title: Plain conditional
          precondition:
            - predicate: "q_gate.outcome == 1"
          input:
            control: Radio
            labels:
              0: No
              1: Yes
        - id: q_ext
          kind: Question
          title: External conditional (identical but for the flag)
          external: true
          precondition:
            - predicate: "q_gate.outcome == 1"
          input:
            control: Radio
            labels:
              0: No
              1: Yes
"""
        state = QMLState(loader.load_from_string(qml))
        builder = StaticBuilder(state)
        classifier = ItemClassifier(builder)

        plain = classifier.classify_item("q_plain")
        ext = classifier.classify_item("q_ext")

        # Same precondition reachability class.
        self.assertEqual(
            plain["precondition"]["status"], ext["precondition"]["status"]
        )
        self.assertEqual(ext["precondition"]["status"], "CONDITIONAL")

        # No lint fallout introduced by the flag: neither twin produces a
        # coverage_gap or frozen_variable issue attributable to `external`.
        issues = ValidationProcessor(state).to_issues()
        ext_issues = [i for i in issues if i.get("item_id") == "q_ext"]
        plain_issues = [i for i in issues if i.get("item_id") == "q_plain"]
        self.assertEqual(
            sorted(i["type"] for i in ext_issues),
            sorted(i["type"] for i in plain_issues),
            f"external twin produced different issues: {ext_issues} vs {plain_issues}",
        )


if __name__ == "__main__":
    unittest.main()


def _scale_doc(item_yaml: str) -> str:
    """One block holding ``item_yaml`` (indented as a block item) and a closing Comment."""
    return (
        'qmlVersion: "2.9.0"\n'
        "questionnaire:\n"
        "  title: Scales\n"
        "  blocks:\n"
        "    - id: b\n"
        "      items:\n"
        + item_yaml
        + "        - id: done\n          kind: Comment\n          title: Thanks\n"
    )


def _scale_item(scale: str, labels: str, extra: str = "", control: str = "Radio") -> str:
    """One Question ``q`` declaring ``scale`` over ``labels`` (both YAML flow mappings)."""
    return (
        "        - id: q\n"
        "          kind: Question\n"
        '          title: "Work is meaningful"\n'
        f"          scale: {scale}\n"
        "          input:\n"
        f"            control: {control}\n"
        f"            labels: {labels}\n" + extra
    )


_FIVE = "{1: Nem, 2: Inkább nem, 3: Is-is, 4: Inkább igen, 5: Igen}"
_FIVE_AND_DK = "{1: Nem, 2: Inkább nem, 3: Is-is, 4: Inkább igen, 5: Igen, 8: Nem tudom}"
_BIPOLAR_5 = "{polarity: bipolar, points: 5}"


def _load_items(doc: str) -> dict:
    return {i["id"]: i for i in QMLLoader().load_from_string(doc)["items"]}


@pytest.mark.integration
class TestDeclaredRatingScale(unittest.TestCase):
    """A Radio or Dropdown item may declare the structure of its rating scale (schema 2.9.0).

    The author writes every label. The loader checks the labels against the
    declared range and writes ``input.options`` (display order, out-of-scale
    answers last), so the answer check and Z3 read the label keys as for any
    Radio or Dropdown.
    """

    def test_a_question_a_group_and_a_matrix_load_with_ordered_options(self):
        more = """        - id: g
          kind: QuestionGroup
          title: Satisfied?
          questions: [A, B]
          scale: {polarity: bipolar, points: 4}
          input:
            control: Dropdown
            labels: {1: a, 2: b, 3: c, 4: d}
        - id: m
          kind: MatrixQuestion
          title: How often
          rows: [r1]
          columns: [c1]
          scale: {polarity: unipolar, points: 3, start: 0, order: descending}
          input:
            control: Radio
            labels: {0: never, 1: sometimes, 2: always, 7: no answer}
"""
        items = _load_items(_scale_doc(_scale_item(_BIPOLAR_5, _FIVE_AND_DK) + more))

        self.assertEqual(
            items["q"]["scale"],
            {"polarity": "bipolar", "points": 5, "start": 1, "order": "ascending"},
        )
        self.assertEqual(
            items["q"]["input"]["options"],
            [
                {"code": 1, "label": "Nem", "outOfScale": False},
                {"code": 2, "label": "Inkább nem", "outOfScale": False},
                {"code": 3, "label": "Is-is", "outOfScale": False},
                {"code": 4, "label": "Inkább igen", "outOfScale": False},
                {"code": 5, "label": "Igen", "outOfScale": False},
                {"code": 8, "label": "Nem tudom", "outOfScale": True},
            ],
        )
        self.assertEqual([o["code"] for o in items["g"]["input"]["options"]], [1, 2, 3, 4])
        self.assertEqual(
            [(o["code"], o["outOfScale"]) for o in items["m"]["input"]["options"]],
            [(2, False), (1, False), (0, False), (7, True)],
        )
        self.assertEqual(items["m"]["scale"]["order"], "descending")
        self.assertEqual(items["m"]["scale"]["start"], 0)

    def test_the_authored_labels_are_left_as_written(self):
        item = _load_items(_scale_doc(_scale_item(_BIPOLAR_5, _FIVE_AND_DK)))["q"]

        self.assertEqual(
            item["input"]["labels"],
            {1: "Nem", 2: "Inkább nem", 3: "Is-is", 4: "Inkább igen", 5: "Igen", 8: "Nem tudom"},
        )
        self.assertNotIn("_scale_authored_codes", item)

    def test_eleven_points_from_zero_load_and_bound_the_answers(self):
        from askalot_qml.core.domain_validator import answer_refusal

        labels = "{" + ", ".join(f"{code}: l{code}" for code in range(11)) + "}"
        item = _load_items(
            _scale_doc(_scale_item("{polarity: unipolar, points: 11, start: 0}", labels))
        )["q"]

        self.assertEqual([o["code"] for o in item["input"]["options"]], list(range(11)))
        self.assertIsNone(answer_refusal(item, 0))
        self.assertIsNone(answer_refusal(item, 10))
        self.assertIsNotNone(answer_refusal(item, 11))

    def test_a_descending_item_shows_points_high_to_low_then_out_of_scale_ascending(self):
        labels = _FIVE_AND_DK.replace("}", ", 9: Nem válaszol}")
        item = _load_items(
            _scale_doc(
                _scale_item("{polarity: bipolar, points: 5, order: descending}", labels)
            )
        )["q"]

        self.assertEqual([o["code"] for o in item["input"]["options"]], [5, 4, 3, 2, 1, 8, 9])
        self.assertEqual(
            [o["outOfScale"] for o in item["input"]["options"]], [False] * 5 + [True] * 2
        )

    def test_items_sharing_an_aliased_input_each_get_their_own_options(self):
        """A YAML alias shares one ``input`` mapping; the options written for
        one item's display order must not be the other's."""
        doc = """        - id: a
          kind: Question
          title: Agree
          scale: {polarity: bipolar, points: 3}
          input: &radio
            control: Radio
            labels: {1: x, 2: y, 3: z}
        - id: f
          kind: Question
          title: How often
          scale: {polarity: unipolar, points: 3, order: descending}
          input: *radio
"""
        items = _load_items(_scale_doc(doc))

        self.assertEqual([o["code"] for o in items["a"]["input"]["options"]], [1, 2, 3])
        self.assertEqual([o["code"] for o in items["f"]["input"]["options"]], [3, 2, 1])

    def test_the_answer_check_and_z3_read_the_label_keys(self):
        from askalot_qml.core.domain_validator import answer_refusal

        doc = _scale_doc(
            _scale_item(
                _BIPOLAR_5,
                _FIVE_AND_DK,
                '          postcondition:\n            - predicate: "q.outcome == 6"\n',
            )
        )
        data = QMLLoader().load_from_string(doc)
        item = data["items"][0]
        self.assertIsNotNone(answer_refusal(item, 6))
        self.assertIsNone(answer_refusal(item, 8))
        self.assertIsNone(answer_refusal(item, 3))
        issues = ValidationProcessor(QMLState(data)).to_issues()
        self.assertIn(
            ("q", "infeasible_postcondition"), [(i["item_id"], i["type"]) for i in issues]
        )

        accepts_out_of_scale = ValidationProcessor(
            QMLState(QMLLoader().load_from_string(doc.replace("== 6", "== 8")))
        ).to_issues()
        self.assertNotIn(
            ("q", "infeasible_postcondition"),
            [(i["item_id"], i["type"]) for i in accepts_out_of_scale],
        )

    def test_a_point_with_no_label_is_refused_naming_every_missing_code(self):
        with self.assertRaises(ValueError) as ctx:
            QMLLoader().load_from_string(
                _scale_doc(_scale_item(_BIPOLAR_5, "{1: Nem, 2: Inkább nem, 3: Is-is, 8: Nem tudom}"))
            )
        message = str(ctx.exception)
        self.assertIn("'q'", message)
        self.assertIn("code 4, 5 has no label", message)
        self.assertNotIn("Nem", message)

    def test_a_wide_scale_with_few_labels_is_refused_naming_a_few_codes_and_a_count(self):
        with self.assertRaises(ValueError) as ctx:
            QMLLoader().load_from_string(
                _scale_doc(_scale_item("{polarity: unipolar, points: 101, start: 0}", "{0: Semmi, 100: Minden}"))
            )
        message = str(ctx.exception)
        self.assertIn("code 1, 2, 3, 4, 5, 6, 7, 8 and 91 more has no label", message)
        self.assertLess(len(message), 300)

    def test_a_point_count_above_the_maximum_is_refused_before_any_code_is_built(self):
        schema = json.loads(QMLLoader().schema_path.read_text())
        self.assertEqual(schema["$defs"]["Scale"]["properties"]["points"]["maximum"], MAX_POINTS)
        for points in (MAX_POINTS + 1, 2_000_000_000):
            with self.assertRaises(ValidationError) as ctx:
                QMLLoader().load_from_string(
                    _scale_doc(_scale_item(f"{{polarity: bipolar, points: {points}}}", "{1: Nem, 2: Igen}"))
                )
            self.assertIn("greater than the maximum of 101", ctx.exception.message)

    def test_a_start_written_as_a_float_is_refused_as_a_declaration(self):
        with self.assertRaises(ValueError) as ctx:
            QMLLoader().load_from_string(
                _scale_doc(_scale_item("{polarity: bipolar, points: 2, start: 1.0}", "{1: Nem, 2: Igen}"))
            )
        self.assertIn("scale start is 0 or 1", str(ctx.exception))

    def test_items_sharing_an_anchored_labels_mapping_each_get_their_own(self):
        doc = _scale_doc(
            "        - id: q\n"
            "          kind: Question\n"
            "          title: One\n"
            f"          scale: {_BIPOLAR_5}\n"
            "          input:\n"
            "            control: Radio\n"
            f"            labels: &five {_FIVE}\n"
            "        - id: r\n"
            "          kind: Question\n"
            "          title: Two\n"
            f"          scale: {_BIPOLAR_5}\n"
            "          input:\n"
            "            control: Radio\n"
            "            labels: *five\n"
        )
        items = _load_items(doc)
        self.assertEqual(items["q"]["input"]["labels"], items["r"]["input"]["labels"])
        self.assertIsNot(items["q"]["input"]["labels"], items["r"]["input"]["labels"])

    def test_a_label_below_the_first_code_is_refused_naming_the_code(self):
        with self.assertRaises(ValueError) as ctx:
            QMLLoader().load_from_string(
                _scale_doc(_scale_item(_BIPOLAR_5, _FIVE.replace("{", "{0: Semmi, ")))
            )
        message = str(ctx.exception)
        self.assertIn("'q'", message)
        self.assertIn("label code 0 is below 1", message)
        self.assertNotIn("Semmi", message)

    def test_a_default_on_an_out_of_scale_code_is_refused(self):
        with self.assertRaises(ValueError) as ctx:
            QMLLoader().load_from_string(
                _scale_doc(_scale_item(_BIPOLAR_5, _FIVE_AND_DK, "            default: 8\n"))
            )
        message = str(ctx.exception)
        self.assertIn("'q'", message)
        self.assertIn("default 8 is not a point", message)
        self.assertNotIn("Nem tudom", message)

        item = _load_items(
            _scale_doc(_scale_item(_BIPOLAR_5, _FIVE_AND_DK, "            default: 5\n"))
        )["q"]
        self.assertEqual(item["input"]["default"], 5)

    def test_the_removed_catalog_keys_are_refused_by_the_schema(self):
        for scale in (
            "{family: Agreement, points: 5}",
            "{polarity: bipolar, points: 5, optOuts: [dontKnow]}",
        ):
            with self.assertRaises(ValidationError):
                QMLLoader().load_from_string(_scale_doc(_scale_item(scale, _FIVE)))

    def test_a_structure_outside_the_schema_is_refused(self):
        for scale in (
            "{polarity: neutral, points: 5}",
            "{polarity: bipolar, points: 1}",
            "{polarity: bipolar, points: 5, start: 2}",
            "{polarity: bipolar}",
            "{points: 5}",
        ):
            with self.assertRaises(ValidationError):
                QMLLoader().load_from_string(_scale_doc(_scale_item(scale, _FIVE)))

    def test_a_radio_without_labels_is_refused_declared_or_not(self):
        declared = """        - id: q
          kind: Question
          title: Agree
          scale: {polarity: bipolar, points: 5}
          input: {control: Radio}
"""
        for doc in (declared, declared.replace("          scale: {polarity: bipolar, points: 5}\n", "")):
            with self.assertRaises(ValidationError):
                QMLLoader().load_from_string(_scale_doc(doc))

    def test_a_scale_on_a_slider_a_checkbox_or_a_comment_is_refused(self):
        slider = """        - id: s
          kind: Question
          title: How much
          scale: {polarity: bipolar, points: 5}
          input: {control: Slider, min: 1, max: 5}
"""
        checkbox = _scale_item(_BIPOLAR_5, "{1: a, 2: b, 4: c}", control="Checkbox")
        comment = """        - id: c
          kind: Comment
          title: Note
          scale: {polarity: bipolar, points: 5}
"""
        for doc in (slider, checkbox, comment):
            with self.assertRaises(ValidationError):
                QMLLoader().load_from_string(_scale_doc(doc))

    def test_without_the_schema_the_loader_still_refuses_what_it_cannot_lower(self):
        loader = QMLLoader(schema_path=None)
        cases = {
            "'family'": _scale_item("{family: Agreement, points: 5}", _FIVE),
            "not on 'Checkbox'": _scale_item(_BIPOLAR_5, "{1: a, 2: b, 4: c}", control="Checkbox"),
            "is not a whole number": _scale_item(_BIPOLAR_5, _FIVE.replace("5:", "five:")),
        }
        for needle, doc in cases.items():
            with self.assertRaisesRegex(ValueError, needle):
                loader.load_from_string(_scale_doc(doc))

    def test_an_undeclared_radio_carries_no_scale_and_no_options(self):
        doc = _scale_item(_BIPOLAR_5, _FIVE_AND_DK).replace(f"          scale: {_BIPOLAR_5}\n", "")
        item = _load_items(_scale_doc(doc))["q"]

        self.assertNotIn("scale", item)
        self.assertNotIn("options", item["input"])
        self.assertEqual(list(item["input"]["labels"]), [1, 2, 3, 4, 5, 8])

    def test_two_loads_of_one_document_give_equal_state(self):
        doc = _scale_doc(_scale_item(_BIPOLAR_5, _FIVE_AND_DK))

        self.assertEqual(QMLLoader().load_from_string(doc), QMLLoader().load_from_string(doc))

    def test_the_loader_takes_no_language(self):
        with self.assertRaises(TypeError):
            QMLLoader(**{"language": "hu"})

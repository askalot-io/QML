# Questionnaire Markup Language Compiler and Validator

> License & usage posture. This repository is source-available, **not
> OSI-approved**, and licensed under PolyForm Shield 1.0.0. You may use,
> modify and redistribute the code for any purpose, commercial use
> included, except to provide a product that competes with this software
> or with a product Askalot provides using it. See [LICENSE](./LICENSE).
>
> The QML language specification and the theory behind its validation are
> licensed separately under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/):
> the [QML syntax reference](https://docs.askalot.io/guide/qml-syntax/) and the
> [theory pages](https://docs.askalot.io/theory/questionnaire-analysis/) on
> docs.askalot.io.

## Authorship & Intellectual Property

The **QML language specification** and the method behind it, a
**declarative questionnaire validated by an SMT solver**, were created by
**Peter Saghelyi**, who holds the intellectual property.

The language and its formal-validation model are described in a peer-reviewed
paper presented at ICAI 2026 and published in its conference proceedings
([doi:10.17048/icai.2026.227](https://doi.org/10.17048/icai.2026.227)). When you
use or build on the method, cite the paper and link back to this repository.

**Author:** Peter Saghelyi · [psaghelyi@askalot.io](mailto:psaghelyi@askalot.io) · [LinkedIn](https://www.linkedin.com/in/psaghelyi/)

## What QML is

QML is a YAML format for questionnaires. A document is `{ qmlVersion, questionnaire }`:
a questionnaire holds ordered `blocks`, blocks hold `items`, and questions carry
an `input` control. Blocks and items may carry `precondition` (when it is shown)
and `postcondition` (what answers are valid) predicates over earlier answers,
and Python `codeInit` / `codeBlock` snippets that run in a sandbox.

- **Block kinds:** `Group` (default; each in-scope item asked once, optionally
  capped to the first `count`) and `Roster` (inner items repeated per entity).
- **Item kinds:** `Comment`, `Question`, `QuestionGroup`, `MatrixQuestion`.
- **Controls:** `Switch`, `Radio`, `Dropdown`, `Checkbox`, `Editbox`,
  `Textarea`, `Slider`, `Range`.

Full reference: the [QML syntax guide](https://docs.askalot.io/guide/qml-syntax/).
The machine-readable contract is
[`askalot_qml/schema/qml-schema.json`](askalot_qml/schema/qml-schema.json)
(JSON Schema 2020-12, authoritative), with a W3C-EBNF rendering in
[`qml-grammar.w3c.ebnf`](askalot_qml/schema/qml-grammar.w3c.ebnf) for
railroad-diagram tools such as [bottlecaps.de/rr/ui](https://www.bottlecaps.de/rr/ui)
(start symbol `QMLDocument`). When the two disagree, the schema wins.

## What the package does

The `askalot_qml` package loads and checks QML, validates it with the Z3 SMT
solver, and runs it as an interview:

| Area | Entry point | Purpose |
|------|-------------|---------|
| Loading | [`core/qml_loader.py`](askalot_qml/core/qml_loader.py) | Parse, schema-check and flatten a document |
| Static validation | [`core/validation_processor.py`](askalot_qml/core/validation_processor.py), [`z3/`](askalot_qml/z3/) | Classify every item and find design errors before deployment |
| Runtime flow | [`core/flow_processor.py`](askalot_qml/core/flow_processor.py) | Walk a questionnaire answer by answer, with back navigation and pause/resume |
| Ordering | [`core/qml_topology.py`](askalot_qml/core/qml_topology.py) | Dependency graph and a stable, cycle-tolerant topological order |
| Sandbox | [`core/python_runner.py`](askalot_qml/core/python_runner.py) | AST-checked execution of `codeInit` / `codeBlock` |
| Web API | [`api/`](askalot_qml/api/) | Flask blueprints for validation and flow |

The module docstrings carry the design decisions and constraints of each part.

## Formal validation

A questionnaire is a tuple $G = (I, S, D, P, Q, I_{start})$: items, outcome
variables, their domains, preconditions and postconditions. With the base
constraint $B := \bigwedge_i D_i(S_i)$, validation runs at three levels:

| Level | Formula | Finds |
|-------|---------|-------|
| Per-item | $W_i = B \wedge P_i \wedge \neg Q_i$ | Items that are never reachable; postconditions that can never hold |
| Global | $F = B \wedge \bigwedge_i (P_i \Rightarrow Q_i)$ | Postconditions that conflict with each other |
| Path-based | $A_i = B \wedge \bigwedge_{j \in \mathrm{Pred}(i)} (P_j \Rightarrow Q_j)$ | Dead code made unreachable by earlier answers |

Each item is classified as ALWAYS / CONDITIONAL / NEVER reachable, and its
postcondition as TAUTOLOGICAL / CONSTRAINING / INFEASIBLE. The definitions,
theorems and proofs are in the [paper](https://doi.org/10.17048/icai.2026.227)
and on the [theory pages](https://docs.askalot.io/theory/questionnaire-analysis/).

## Examples & evaluation

- **[`tests/fixtures/`](tests/fixtures/)**: 58 runnable `.qml` files that double
  as the test suite, e.g. [`basic.qml`](tests/fixtures/basic.qml),
  [`branching_flow.qml`](tests/fixtures/branching_flow.qml),
  [`matrix_fixed_sum.qml`](tests/fixtures/matrix_fixed_sum.qml),
  [`group_traversal_basic.qml`](tests/fixtures/group_traversal_basic.qml),
  [`roster_numeric.qml`](tests/fixtures/roster_numeric.qml), and the
  `thesis_*.qml` cases from the paper.
- **[`evaluation/`](evaluation/)**: real, publicly available questionnaires
  (AUDIT, BRFSS, CCHS, DHS, NHIS, national censuses and more) across 13 domains.
  Twelve of them were converted by Askalot's questionnaire import and keep its
  output (`<NAME>.md`, `<NAME>.inventory.json`, `<NAME>.qml`). Sources and
  provenance: [`questionnaire_sources.md`](evaluation/questionnaire_sources.md);
  file layout: [`evaluation/CLAUDE.md`](evaluation/CLAUDE.md).
- **[`benchmark/`](benchmark/)**: how validation time and memory scale with
  items, preconditions, postconditions and dependency depth. Methodology and
  figures: [`benchmark/README.md`](benchmark/README.md). Z3's default `Solver`
  is used deliberately: in the benchmark, `QF_FD` returned wrong verdicts and
  `QF_LIA` was slower.

## Converting a questionnaire into QML

This repository holds the language, its validator and the corpus. It does not
convert questionnaires. To turn a printed questionnaire (a PDF or a Markdown
file) into QML, use Askalot's import:

- **In Askalot** ([askalot.io](https://askalot.io)): import the file into a
  project. The import builds a question inventory, writes the QML and checks it
  with the same validator, giving you a draft to review, edit and publish.
- **From an AI agent**: the [askalot-plugin](https://github.com/askalot-io/askalot-plugin)
  connects an agent to the same tools. In Claude Code, run
  `/plugin marketplace add askalot-io/askalot-plugin`, then
  `/plugin install askalot@askalot`. Claude Desktop and Claude.ai use a custom
  connector instead: [docs.askalot.io → Integrations → Claude](https://docs.askalot.io/integrations/claude/).

Either way the conversion runs in Askalot, under your account and its AI
provider settings.

## Development

```bash
make sync              # create .venv from uv.lock
make test              # all tests (make test-unit / make test-integration)
make benchmark         # quick benchmark sweep + figures
make help              # every target
```

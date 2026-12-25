# QML: Formally Verified Branching Questionnaires, Checklists and Procedures

**QML is a declarative YAML language for structured data collection that is
designed in one place and time and carried out in another.** The name comes from
*Questionnaire Markup Language*, its first application. Its validator uses the Z3 SMT solver to check the branching
logic mathematically *before* anyone runs it. It proves that there are no dead
ends, no isolated questions and no contradictions, and that there is always a
possible path from the beginning to the end.

Surveys are one application. The same language describes a start-up checklist, a
triage protocol, a compliance self-assessment or a troubleshooting guide:
anything that asks for values, branches on them and must not lead the person
following it into a dead end.

This repository contains the language schema, the compiler and validator, and the
runtime that walks a document step by step.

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

*This QML is not related to Qt's QML (Qt Modeling Language) or to quantum machine
learning.*

## The problem: the designer is not there when it runs

A branching procedure is written by an expert and followed later by someone
else, who often cannot ask the expert what to do. If the logic contains a
contradiction, it surfaces during execution, when it is most expensive to fix:
at a patient's bedside, halfway through a shutdown, or on a spacecraft with a
long signal delay.

Testing tries some of the routes. The number of routes grows exponentially with
the number of branches, so in a large document most are never tried. QML
translates the conditions into logical formulas, and the solver reasons about all
combinations of answers at once.

## Where QML fits

| Application | What is collected | What a logic error would cost |
|-------------|-------------------|-------------------------------|
| Start-up and shutdown sequences for critical systems | Readings, confirmations, interlock states | An operator stopped mid-sequence |
| Medical triage and clinical intake | Symptoms, vital signs, risk factors | A follow-up question that never appears |
| Remote troubleshooting and decision support (space missions, ships, offshore sites) | Observations, test results | No usable next step, and no expert within reach |
| Legal case intake and discovery | Facts, dates, documents held | A required question that is never asked |
| Compliance self-assessment and audit | Controls in place, evidence, exceptions | Contradictory or incomplete attestations |
| Incident response and emergency runbooks | Status, impact, actions taken | A dead end under time pressure |
| Field inspection and maintenance | Measurements, defects, pass/fail results | A repeat visit to the site |
| Eligibility, benefits and permit applications | Circumstances, income, entitlements | Applicants who cannot finish the form |
| Insurance claims and underwriting | Loss details, risk attributes | Claims stuck on conflicting rules |
| Guided data collection by AI agents | Structured answers from a conversation | An agent improvising around broken logic |
| Surveys, censuses and research interviews | Respondents' answers | Lost or biased data |

These are uses the language is suited to, not a list of deployments. The
documents converted to QML in this repository are surveys.

QML's vocabulary comes from surveys, but it carries over directly: a
*questionnaire* is the whole procedure, an *item* is a step, an *outcome* is the
recorded value, and the *respondent* is whoever carries it out.

## What is mathematically guaranteed

When validation finishes with no errors and no warnings, the following is proven
for the document's logic:

- **No dead ends.** No step carries a rule that every possible answer would
  violate, so no step is impossible to pass.
- **No isolated questions.** Every step can be reached by some combination of
  valid answers, also after the rules of all earlier steps are applied.
- **No contradictions.** The rules of the whole process can all be satisfied
  together.
- **A path from beginning to end.** At least one valid way to complete the whole
  process always exists.
- **No circular dependencies.** No step waits for a value that is produced only
  after it.

The process also cannot loop forever: steps are visited in the order they are
written, and there is no jump or `goto`.

### Guaranteeing that no route gets stuck

Because the process always moves forward, only one thing can hold someone at a
step: a postcondition that rejects their answer. The process **cannot get stuck,
whatever was answered before**, if validation is clean and every postcondition is
one of these:

1. **About its own answer only.** Validation has shown that some answer
   satisfies it, and earlier answers cannot change that.
2. **Dependent on earlier answers, with an answer that is always accepted**, such
   as "0 rpm", "abort" or "not applicable".

The validator does not check the second condition for you. A clean result alone
proves that a valid completion exists, not that every combination of earlier
answers leaves a valid next answer. If a rule compares an answer with an earlier
one, make sure it has such a fallback.

### Limits of the proof

- It covers the logic, not the content. It cannot tell whether a threshold is
  medically right or a procedure is safe, and it is not a safety certification.
- It covers whole-number and choice answers. Conditions the solver cannot model
  (such as text comparisons) or decide in time are reported as warnings that name
  the condition; they are checked only at run time.
- A step can be left unanswered unless its postcondition requires an answer
  (`q.outcome is not None`), and a rule that reads a missing answer is waived.
  The proof counts such completions as valid, so require the answers that your
  other rules depend on.

## Example: a pump start-up check

```yaml
qmlVersion: "2.0"
questionnaire:
  title: "Remote pump start-up"
  blocks:
    - id: b_start
      title: "Pre-start checks"
      items:
        - id: q_inlet
          kind: Question
          title: "Inlet pressure (kPa)"
          input: { control: Editbox, min: 0, max: 1000 }
          postcondition:
            - predicate: q_inlet.outcome is not None
              hint: "A pressure reading is required."

        - id: q_vented
          kind: Question
          title: "Pressure is high. Has the line been vented?"
          precondition:
            - predicate: q_inlet.outcome > 600
          input: { control: Switch }

        - id: q_speed
          kind: Question
          title: "Initial pump speed (rpm)"
          input: { control: Editbox, min: 0, max: 3000 }
          postcondition:
            - predicate: q_inlet.outcome >= 200 or q_speed.outcome == 0
              hint: "Below 200 kPa the pump must stay at 0 rpm."
```

This document validates cleanly. The speed rule depends on the pressure reading,
but 0 rpm is accepted at every pressure, so no reading can trap the operator.

Now suppose the venting threshold is mistyped as `6000`. The gauge range ends at
1000, so the step could never appear. The validator refuses the document:

```text
error  unreachable_item  Item 'q_vented' is unreachable (precondition is never satisfiable).
```

## The language

A QML document is `{ qmlVersion, questionnaire }`:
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
solver, and runs it step by step:

| Area | Entry point | Purpose |
|------|-------------|---------|
| Loading | [`core/qml_loader.py`](askalot_qml/core/qml_loader.py) | Parse, schema-check and flatten a document |
| Static validation | [`core/validation_processor.py`](askalot_qml/core/validation_processor.py), [`z3/`](askalot_qml/z3/) | Classify every item and find design errors before deployment |
| Runtime flow | [`core/flow_processor.py`](askalot_qml/core/flow_processor.py) | Walk a questionnaire answer by answer, with back navigation and pause/resume |
| Ordering | [`core/qml_topology.py`](askalot_qml/core/qml_topology.py) | The asking order (as written) and the dependency graph that checks it |
| Sandbox | [`core/python_runner.py`](askalot_qml/core/python_runner.py) | AST-checked execution of `codeInit` / `codeBlock` |
| Web API | [`api/`](askalot_qml/api/) | Flask blueprints for validation and flow |

The module docstrings carry the design decisions and constraints of each part.

## How the validation works

Formally, a questionnaire is a tuple $G = (I, S, D, P, Q, I_{start})$: items,
outcome variables, their domains, preconditions and postconditions. With the base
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

- **[`tests/fixtures/`](tests/fixtures/)**: `.qml` files used by the test
  suite, some of them broken on purpose, e.g. [`basic.qml`](tests/fixtures/basic.qml),
  [`branching_flow.qml`](tests/fixtures/branching_flow.qml),
  [`matrix_fixed_sum.qml`](tests/fixtures/matrix_fixed_sum.qml),
  [`group_traversal_basic.qml`](tests/fixtures/group_traversal_basic.qml),
  [`roster_numeric.qml`](tests/fixtures/roster_numeric.qml), and the
  `thesis_*.qml` cases from the paper.
- **[`evaluation/`](evaluation/)**: real, publicly available source
  documents: health surveys and national censuses, but also compliance
  self-assessments (PCI DSS, NIST CSF), safety-critical forms (NASA, IAEA, FEMA),
  legal forms and inspection checklists. Twelve of the surveys were converted by
  Askalot's questionnaire import and keep its output
  (`<NAME>.md`, `<NAME>.inventory.json`, `<NAME>.qml`). Sources and
  provenance: [`questionnaire_sources.md`](evaluation/questionnaire_sources.md);
  file layout: [`evaluation/CLAUDE.md`](evaluation/CLAUDE.md).
- **[`benchmark/`](benchmark/)**: how validation time and memory scale with
  items, preconditions, postconditions and dependency depth. Methodology and
  figures: [`benchmark/README.md`](benchmark/README.md). Z3's default `Solver`
  is used deliberately: in the benchmark, `QF_FD` returned wrong verdicts and
  `QF_LIA` was slower.

## Converting an existing document into QML

This repository holds the language, its validator and the corpus. It does not
convert documents. To turn an existing questionnaire (a PDF or a Markdown file)
into QML, use Askalot's import:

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

## Authorship & Intellectual Property

The **QML language specification** and the method behind it, a
**declarative questionnaire validated by an SMT solver**, were created by
**Peter Saghelyi**, who holds the intellectual property.

The language and its formal-validation model are described in a peer-reviewed
paper presented at ICAI 2026 and published in its conference proceedings
([doi:10.17048/icai.2026.227](https://doi.org/10.17048/icai.2026.227)). When you
use or build on the method, cite the paper and link back to this repository.

**Author:** Peter Saghelyi · [psaghelyi@askalot.io](mailto:psaghelyi@askalot.io) · [LinkedIn](https://www.linkedin.com/in/psaghelyi/)

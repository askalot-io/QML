# Matrix Constraint Pattern 2 — Fixed-Sum Allocation
# Reference: askalot_ai/askalot_ai/plugin/skills/qml-syntax/matrix-constraint-patterns.md
#
# A 4x4 quarterly budget matrix where each row must sum to exactly 100.
# The interview and the validator both unfold the all([sum([...]) == 100 ...])
# into one sum of cells per row (#3004); test_matrix_static_gap.py holds that it
# is proven, test_matrix_constraints.py that it is enforced.

qmlVersion: "2.0"

questionnaire:
  title: "Quarterly Budget Allocation"

  blocks:
    - id: block1
      kind: Group
      title: "Budget by quarter"
      items:
        - id: quarterly_budget
          kind: MatrixQuestion
          title: "Allocate 100 points across departments for each quarter (must sum to 100 per row)"
          rows:
            - "Q1"
            - "Q2"
            - "Q3"
            - "Q4"
          columns:
            - "Engineering"
            - "Marketing"
            - "Sales"
            - "Operations"
          input:
            control: Editbox
            min: 0
            max: 100
          postcondition:
            - predicate: |
                all([sum([quarterly_budget.outcome[j][k] for k in range(4)]) == 100
                     for j in range(4)])
              hint: "Each quarter's allocations must sum to exactly 100"

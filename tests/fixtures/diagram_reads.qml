# What a question depends on and no arrow of its own condition shows at first
# sight (#3193): a condition on a Roster's answers (q_adult), a codeBlock that
# reads other questions (q_total) and a variable set again after it was read
# (score: q_early reads what q_base set, never what q_reset sets later).
qmlVersion: "2.0"
questionnaire:
  title: "Reads the diagram draws"
  blocks:
    - id: household
      kind: Roster
      title: "Each person"
      iterateOver: "3"
      labels:
        1: "First person"
        2: "Second person"
      items:
        - id: q_age
          kind: Question
          title: "How old is this person?"
          input: {control: Editbox, min: 0, max: 120}
    - id: main
      kind: Group
      title: "Main"
      items:
        - id: q_adult
          kind: Question
          title: "Does the first person work?"
          precondition:
            - predicate: "q_age.outcomes.get(1, 0) > 17"
          input: {control: Radio, labels: {1: "Yes", 2: "No"}}
        - id: q_base
          kind: Question
          title: "How many rooms are there?"
          input: {control: Editbox, min: 0, max: 20}
          codeBlock: |
            score = q_base.outcome
        - id: q_early
          kind: Question
          title: "Which room is the largest?"
          precondition:
            - predicate: "score > 5"
          input: {control: Editbox, min: 1, max: 20}
        - id: q_reset
          kind: Question
          title: "How many windows are there?"
          input: {control: Editbox, min: 0, max: 50}
          codeBlock: |
            score = q_reset.outcome
        - id: q_total
          kind: Question
          title: "How many doors are there?"
          input: {control: Editbox, min: 0, max: 20}
          codeBlock: |
            total = q_base.outcome + score
        - id: q_large
          kind: Question
          title: "Is it a house?"
          precondition:
            - predicate: "total > 9"
          input: {control: Radio, labels: {1: "Yes", 2: "No"}}

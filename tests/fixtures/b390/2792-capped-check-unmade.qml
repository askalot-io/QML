# #2792: A capped Group member's check no answer passes, on a member the cap leaves out.
# Runtime: The Group asks a only, then z, and the questionnaire completes.
# Why: count: 1 is spent on a, whose gate always holds, so b is never presented and its check
# never made; assuming it reported global_unsat.
qmlVersion: "2.6.2"
questionnaire:
  title: capped check nobody is asked
  blocks:
    - id: g
      kind: Group
      title: One of two
      count: 1
      items:
        - id: a
          kind: Question
          title: First
          input:
            control: Radio
            labels: {1: 'Yes', 2: 'No'}
        - id: b
          kind: Question
          title: Second
          postcondition:
            - predicate: b.outcome == 0
              hint: Never true
          input:
            control: Radio
            labels: {1: 'Yes', 2: 'No'}
    - id: b2
      kind: Group
      title: End
      items:
        - id: z
          kind: Question
          title: Nobody?
          input:
            control: Radio
            labels: {1: 'Yes', 2: 'No'}

# #2792: A Roster item's check no answer passes, in a Roster a respondent may never enter.
# Runtime: Ticking nobody asks nothing in the Roster, z is asked and the questionnaire completes.
# Why: The Global and Path-based formulas assumed q's check as if q were always asked, so they
# reported global_unsat and called z dead code; the check applies only where q is presented.
qmlVersion: "2.6.2"
questionnaire:
  title: roster check nobody is asked
  blocks:
    - id: b1
      kind: Group
      title: Who
      items:
        - id: x
          kind: Question
          title: Who lives here?
          input:
            control: Checkbox
            labels: {1: Ann, 2: Ben}
    - id: r1
      kind: Roster
      title: Person
      iterateOver: x.outcome
      labels: {1: Ann, 2: Ben}
      items:
        - id: q
          kind: Question
          title: Works?
          postcondition:
            - predicate: q.outcome == 0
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
          precondition:
            - predicate: x.outcome == 0
          input:
            control: Radio
            labels: {1: 'Yes', 2: 'No'}

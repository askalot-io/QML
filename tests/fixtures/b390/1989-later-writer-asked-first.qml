# #1989: A condition reads a variable that an item later in the file writes.
# Runtime: the walk asks the file as written, so q is asked before t sets x; q copies
# codeInit's x = 0 into flag, and r's postcondition flag == 1 refuses every answer.
# Why: q's gate waits for t, which is written after it: a blocking file_order_conflict on q,
# whose proposed order asks t first. The model withholds its verdicts, so r stays CONSTRAINING.
qmlVersion: "2.6.2"
questionnaire:
  title: later writer asked first
  codeInit: |
    x = 0
    flag = 0
  blocks:
    - id: b1
      title: Main
      items:
        - id: q
          kind: Question
          title: Do you drive?
          precondition:
            - predicate: x >= 0
              hint: Asked once x is set
          codeBlock: |
            flag = x
          input:
            control: Radio
            labels:
              1: 'Yes'
              2: 'No'
        - id: t
          kind: Question
          title: Do you cycle?
          codeBlock: |
            x = t.outcome
          input:
            control: Radio
            labels:
              1: 'Yes'
              2: 'No'
        - id: r
          kind: Question
          title: Confirm
          postcondition:
            - predicate: flag == 1
              hint: Only once flag is set
          input:
            control: Radio
            labels:
              1: Confirm

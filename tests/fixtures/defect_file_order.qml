# Defect fixture — FILE-ORDER CONFLICT (`file_order_conflict`, ERROR).
#
# q_followup is written first, but its precondition reads q_owns_car, which
# the file asks after it. A questionnaire is asked in the order it is written,
# so q_followup would be asked before the answer its condition reads exists.
# The fix is to write q_owns_car first: the validation answer's
# proposed_order (q_owns_car, q_followup) says so.
#
# The claim this comment makes is ASSERTED in
# tests/integration/test_defect_fixture_corpus.py (EXPECTED_FINDING).
qmlVersion: "2.0"

questionnaire:
  title: "Defect: Asked Before What It Reads"
  blocks:
    - id: b_car
      title: "Car ownership"
      items:
        - id: q_followup
          kind: Question
          title: "How often do you drive your car?"
          precondition:
            - predicate: "q_owns_car.outcome == 1"
          input:
            control: Radio
            labels:
              1: "Daily"
              2: "Less often"
        - id: q_owns_car
          kind: Question
          title: "Do you own a car?"
          input:
            control: Radio
            labels:
              1: "Yes"
              2: "No"

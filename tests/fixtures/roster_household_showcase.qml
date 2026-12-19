qmlVersion: "2.10"
questionnaire:
  title: "Household"
  # The questionnaire of the QML guide's household example and of the story
  # "One question, a whole household: how roster blocks work", block for block,
  # so the diagram drawn from it is the one the story shows. What it covers:
  #
  #   * `iterateOver` turns the household size into the seats to fill
  #     (2 ** n - 1: a household of three fills the first three).
  #   * `subjectFrom` names each seat by the name typed in it, and
  #     `{{q_name.outcome}}` words the questions with it ("How old is Anna?");
  #     before the name is typed it reads the seat label ("Person 2").
  #   * A path per person: preconditions on the same person's age and
  #     activity (Anna, 41 and employed, gets five questions; Ben, 9, two;
  #     Cara, 70 and retired, three).
  #   * A postcondition checking one answer against another about the same
  #     person, whose refusal message names that person.
  blocks:
    - id: composition
      kind: Group
      items:
        - id: q_household_size
          kind: Question
          title: "How many people live in this household, including you?"
          input:
            control: Editbox
            min: 1
            max: 6

    - id: members
      kind: Roster
      title: "Household members"
      iterateOver: 2 ** q_household_size.outcome - 1
      subjectFrom: q_name
      labels:
        1: "Person 1"
        2: "Person 2"
        4: "Person 3"
        8: "Person 4"
        16: "Person 5"
        32: "Person 6"
      items:
        - id: q_name
          kind: Question
          title: "What is this person's first name?"
          input:
            control: Textarea
        - id: q_age
          kind: Question
          title: "How old is {{q_name.outcome}}?"
          input:
            control: Editbox
            min: 0
            max: 120
        - id: q_activity
          kind: Question
          title: "What was {{q_name.outcome}}'s main activity last week?"
          precondition:
            - predicate: "q_age.outcome >= 15"
          input:
            control: Radio
            labels:
              1: "Employed"
              2: "Looking for work"
              3: "Retired"
              4: "In education"
              5: "Other"
        - id: q_hours
          kind: Question
          title: "How many hours does {{q_name.outcome}} usually work per week?"
          precondition:
            - predicate: "q_age.outcome >= 15 and q_activity.outcome == 1"
          input:
            control: Editbox
            min: 1
            max: 80
        - id: q_job_years
          kind: Question
          title: "For how many years has {{q_name.outcome}} had this job?"
          precondition:
            - predicate: "q_age.outcome >= 15 and q_activity.outcome == 1"
          postcondition:
            - predicate: "q_job_years.outcome <= q_age.outcome - 15"
              hint: "{{q_name.outcome}} would have started before age 15. Please check."
          input:
            control: Editbox
            min: 0
            max: 80

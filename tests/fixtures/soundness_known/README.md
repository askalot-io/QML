# Known soundness violations

Each `<issue>.yaml` is one questionnaire on which a static verdict contradicts a runtime walk, pinned under the GitHub issue that tracks the defect. `tests/integration/test_soundness_known.py` asserts the violation is still reported. When a fix makes it disappear the test fails: delete the fixture in the PR that fixes the defect.

Keys: `issue`, `title`, `violation` (the text `soundness_fuzz.violations` reports), `answers` (what the oracle tries per item, `null` for a blank), `doc` (the questionnaire, in the fuzzer's flat shape; one with a Roster or a `count`-capped Group is read through the loader, which stamps such items).

`precision.json` holds, per fuzzer lane, how many items of seeds 0 to 59 had an exact reachability verdict (`tight`) out of how many were judged (`total`): the record `test_the_share_of_tight_verdicts_does_not_fall` holds. A change that lowers a lane's count must lower it here, which makes the loss a reviewed decision; a change that raises it fails until the gain is recorded here, so the next loss is seen.

`lane_digests.json` holds one digest per fuzzer lane over the CI seeds (`soundness_fuzz.lane_digest`). A new construct goes into a new lane; these digests show the existing lanes still draw the same questionnaires. A lane's draw also follows the product (a condition `z3/grammar.py` refuses is drawn again, and the walk's order decides which conditions stay), so a change to either moves a digest too: the failing test prints the new one, to record when the change means to move the lane.

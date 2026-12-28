"""Fixtures the loader refuses, each on purpose: the one list the corpus sweeps share."""

#: Hold author code that can produce a fraction (QML arithmetic is whole numbers, #1813).
FRACTIONAL = frozenset(
    {"b390/1767-true-division.qml", "b390/1771-fractional-outcome.qml", "b390/1811-per-name-fraction.qml"}
)

#: Not YAML at all. Not a gap and never to be fixed: the QML Explorer's dev harness
#: renders it to prove the diagram reports the failure itself when there is no graph,
#: no Z3 pass and no item to colour.
NOT_YAML = frozenset({"defect_syntax_error.qml"})

REFUSED_AT_LOAD = FRACTIONAL | NOT_YAML

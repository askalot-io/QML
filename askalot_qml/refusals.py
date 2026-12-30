"""A refusal of this package whose text is written for the questionnaire's author or respondent.

A host application shows such a text and withholds any other failure's, which can
quote a path or a database. It tells them apart by ``states_refusal``, read off
the class: an attribute, so neither side imports the other. A bare ``ValueError``
from this package is a check of the calling code, not of the document.
"""

from __future__ import annotations


class StatedValueError(ValueError):
    """A document or an answer refused, in a sentence its author can act on."""

    states_refusal = True
    #: The kind a warning and a host's logs record: the built-in this class stands for.
    stands_for = "ValueError"


def is_marked_refusal(error: BaseException) -> bool:
    """Whether ``error``'s class says its text is written for a reader."""
    return getattr(type(error), "states_refusal", False) is True


def error_class_name(error: BaseException) -> str:
    """The class name a warning or a log records: ``StatedValueError`` reads as the built-in it stands for."""
    kind = type(error)
    return vars(kind).get("stands_for", kind.__name__)


__all__ = ["StatedValueError", "error_class_name", "is_marked_refusal"]

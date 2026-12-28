"""The engine's own wording: sentences marked where they are written, never translated here.

The engine words refusals and warnings a person reads, and knows neither who
reads them nor in which language. So it returns a ``Sentence``: the English
text, with the msgid and values it was built from, and whoever shows it
translates that msgid. The engine has no locale and looks nothing up; a host that
shows English needs nothing more, since a ``Sentence`` is a ``str``.

The translations of these sentences are data beside the code, in
``TRANSLATIONS_DIR`` (gettext catalogs, ``<locale>/LC_MESSAGES/messages.po``), for a
host to load. A msgid is marked by ``N_("…")`` or by being the literal of a
``Sentence("…")`` call, which is what catalog extraction reads.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

#: The gettext catalogs of every sentence this package marks.
TRANSLATIONS_DIR = Path(__file__).resolve().parent / "translations"


def N_(msgid: str) -> str:  # noqa: N802 - gettext's own name for the marker
    """Mark ``msgid`` for the catalogs; it is returned as it is."""
    return msgid


class Sentence(str):
    """An English sentence that carries what translates it.

    ``Sentence(msgid, **variables)`` reads as ``msgid % variables``; placeholders
    are ``%(name)s``. A variable may itself be a ``Sentence``.
    """

    msgid: str
    variables: dict[str, Any]

    def __new__(cls, msgid: str, /, **variables: Any) -> Sentence:
        text = super().__new__(cls, msgid % variables)
        text.msgid = msgid
        text.variables = variables
        return text

    def __reduce__(self):
        # A str subclass pickles as its value unless told otherwise, and would
        # reach the reader without the msgid it translates by.
        return (_sentence, (self.msgid, self.variables))


def _sentence(msgid: str, variables: dict[str, Any]) -> Sentence:
    return Sentence(msgid, **variables)

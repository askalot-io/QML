"""What an author may be told about a questionnaire that did not load.

Three kinds of load fault are the author's to fix and have words for it: text
that is not YAML, a document the schema refuses, and the loader's own
``ValueError``, which is a sentence written for the author. Everything else (a
bug, a failed read under a content source, a library's own kind of ``ValueError``)
is nobody's sentence: it can quote a database or a path, so ``load_refusal``
answers ``None`` and the caller logs it.

PyYAML's own text is never used whole: under ``str(e)`` it prints a snippet of
the document. ``yaml_problem`` keeps the parser's ``problem`` and where it stands.
"""

from __future__ import annotations

import ast
import re

import yaml
from jsonschema import ValidationError

#: A quoted fragment of a PyYAML problem that is not a ``<token class>``: text
#: the parser copied out of the file (an alias name, a tag, a stray character).
_QUOTED_FILE_TEXT = re.compile(r"'(?!<)[^']*'|\"[^\"]*\"")


def _blank_file_text(match: re.Match[str]) -> str:
    """Blank one quoted fragment unless it is a single character.

    A lone character (``'\\t'``, ``'@'``) carries none of the file's content
    and is the whole diagnosis — "found character '\\t' that cannot start any
    token" is how an author learns the line is indented with a tab. Anything
    longer (an alias or tag name) is author text and is replaced.
    """
    fragment = match.group(0)
    try:
        value = ast.literal_eval(fragment)
    except ValueError, SyntaxError:
        return "'…'"
    return fragment if isinstance(value, str) and len(value) == 1 else "'…'"


#: What the parser was reading when a mark it opened was never closed.
_LEFT_OPEN = {
    "while scanning a quoted scalar": "quote",
    "while parsing a flow sequence": "bracket",
    "while parsing a flow mapping": "bracket",
}


def _opened_at(error: yaml.MarkedYAMLError) -> str:
    """Where the unclosed quote or bracket stands: the fault itself is often found at the text's end."""
    kind, mark = _LEFT_OPEN.get(error.context or ""), error.context_mark
    if kind is None or mark is None:
        return ""
    return f"; the {kind} it stands in opens at line {mark.line + 1}, column {mark.column + 1}"


def yaml_problem(error: yaml.MarkedYAMLError) -> tuple[str, int | None, int | None]:
    """``(problem, line, column)`` of a YAML fault, 1-based, quoting none of the document.

    The problem text mostly names a token class ("expected <block end>, but
    found '<scalar>'"), but some problems quote what they found (``found
    undefined alias 'x'``, a stray character), so every quoted fragment except a
    ``<token class>`` or a single character is blanked.
    """
    mark = error.problem_mark
    problem = _QUOTED_FILE_TEXT.sub(_blank_file_text, error.problem or "could not parse")
    return problem, mark.line + 1 if mark else None, mark.column + 1 if mark else None


def load_refusal(error: BaseException) -> str | None:
    """The author's sentence for a load fault, or ``None`` when the fault is not the document's."""
    if isinstance(error, yaml.MarkedYAMLError):
        problem, line, column = yaml_problem(error)
        where = f" (line {line}, column {column})" if line is not None else ""
        return f"the text is not YAML: {problem}{where}{_opened_at(error)}"
    if isinstance(error, ValidationError):
        path = " → ".join(str(part) for part in error.absolute_path) or "root"
        return f"the QML schema refuses it at '{path}': {error.message}"
    ours = type(error) is ValueError or type(error).__module__.startswith("askalot_")
    if isinstance(error, ValueError) and ours:
        # The argument, not ``str(error)``: a ``Sentence`` keeps what translates it.
        said = error.args[0] if error.args else None
        return said if isinstance(said, str) else str(error)
    return None

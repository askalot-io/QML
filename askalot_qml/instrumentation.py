"""The engine's timing seam: two context managers a host may implement.

The engine names the work worth timing (``profile_block`` around a hot block,
``create_span`` around a whole analysis) and records nothing itself, because
which profiler and tracer to use belongs to whoever runs it. With no
implementation installed both do nothing, which is a complete and correct run:
a library with no observer has nothing to report, so nothing is logged about it.

A host calls :func:`install` once, before the first engine operation. The
implementation is looked up at each use, so engine modules imported earlier use
it too. There is one per process: a second, different one is refused, because
half of a process's timings would otherwise go to an observer nobody reads.
"""

from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from typing import Any, NamedTuple

#: ``(name, tags or attributes) -> context manager``; an exception raised
#: inside the block must pass through it.
Timer = Callable[[str, dict[str, Any] | None], AbstractContextManager[Any]]


class _Implementation(NamedTuple):
    profile_block: Timer
    create_span: Timer


_installed: _Implementation | None = None


def install(*, profile_block: Timer, create_span: Timer) -> None:
    """Time the engine with these; the same pair again changes nothing.

    Raises:
        RuntimeError: another implementation is already installed.
    """
    global _installed
    wanted = _Implementation(profile_block, create_span)
    if _installed is not None and _installed != wanted:
        raise RuntimeError("the engine's instrumentation is already installed with another implementation")
    _installed = wanted


def profile_block(name: str, tags: dict[str, Any] | None = None) -> AbstractContextManager[Any]:
    """The profiler's region ``name`` around a block of engine work."""
    return nullcontext() if _installed is None else _installed.profile_block(name, tags)


def create_span(name: str, attributes: dict[str, Any] | None = None) -> AbstractContextManager[Any]:
    """The tracer's span ``name`` around one engine operation."""
    return nullcontext() if _installed is None else _installed.create_span(name, attributes)

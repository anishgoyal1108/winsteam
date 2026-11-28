"""The issue vocabulary, and its grouping, shared by validation and renderer
config.

Kept in its own dependency-free module so the renderer package can name a
severity, and build an issue, without importing the game_env validation hub,
which imports back into the renderer for its Renderer type. That mutual need
is what would otherwise make the two packages a cycle.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Literal, Protocol, TypeVar

CONFLICT: Literal["conflict"] = "conflict"
UNKNOWN: Literal["unknown"] = "unknown"
Severity = Literal["conflict", "unknown"]
VALID_SEVERITIES = frozenset({CONFLICT, UNKNOWN})


@dataclass(frozen=True)
class ConfigIssue:
    """One problem in a renderer config or a dxwrapper INI file."""
    severity: Severity
    category: str
    key: str
    reason: str


class Finding(Protocol):
    """Any finding that names its severity and its category."""

    @property
    def severity(self) -> Severity: ...

    @property
    def category(self) -> str: ...


F = TypeVar("F", bound=Finding)
T = TypeVar("T")


def conflicts_first(items: Iterable[T], severity_of: Callable[[T], str]) -> list[T]:
    """The items with every conflict before any unknown; the sort is stable,
    so each severity keeps the order its items came in."""
    return sorted(items, key=lambda item: severity_of(item) == UNKNOWN)


def group_by_severity(
    findings: Iterable[F],
) -> list[tuple[tuple[Severity, str], list[F]]]:
    """Findings grouped by (severity, category), each group where its first
    finding came, conflicts first."""
    groups: dict[tuple[Severity, str], list[F]] = {}
    for finding in findings:
        groups.setdefault((finding.severity, finding.category), []).append(finding)
    return conflicts_first(groups.items(), lambda group: group[0][0])

"""Issue vocabulary shared by validation and renderer config; dependency-free to avoid a cycle."""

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
    """The items with every conflict before any unknown, in a stable sort."""
    return sorted(items, key=lambda item: severity_of(item) == UNKNOWN)


def group_by_severity(
    findings: Iterable[F],
) -> list[tuple[tuple[Severity, str], list[F]]]:
    """Findings grouped by (severity, category), conflicts first, groups in first-seen order."""
    groups: dict[tuple[Severity, str], list[F]] = {}
    for finding in findings:
        groups.setdefault((finding.severity, finding.category), []).append(finding)
    return conflicts_first(groups.items(), lambda group: group[0][0])

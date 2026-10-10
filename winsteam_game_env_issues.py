"""Group environment findings for compact UI and dialog presentation."""

from collections import defaultdict
from dataclasses import dataclass
from typing import Sequence

from winsteam_game_env_validation import (
    UNKNOWN,
    EnvEntry,
    EnvIssue,
    Severity,
)


@dataclass(frozen=True)
class EnvIssueGroup:
    severity: Severity
    category: str
    entries: tuple[EnvEntry, ...]
    reasons: tuple[str, ...]


def group_environment_issues(
    issues: Sequence[EnvIssue],
) -> list[EnvIssueGroup]:
    """Group findings by conflict type without repeating shared explanations."""
    order: list[tuple[Severity, str]] = []
    entries: dict[tuple[Severity, str], list[EnvEntry]] = defaultdict(list)
    reasons: dict[tuple[Severity, str], list[str]] = defaultdict(list)
    for issue in issues:
        key = (issue.severity, issue.category)
        if key not in entries:
            order.append(key)
        if issue.entry not in entries[key]:
            entries[key].append(issue.entry)
        if issue.reason not in reasons[key]:
            reasons[key].append(issue.reason)
    order.sort(key=lambda key: key[0] == UNKNOWN)
    return [
        EnvIssueGroup(
            severity,
            category,
            tuple(entries[(severity, category)]),
            tuple(reasons[(severity, category)]),
        )
        for severity, category in order
    ]

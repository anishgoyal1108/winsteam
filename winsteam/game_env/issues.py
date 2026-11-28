"""Group environment findings for compact UI and dialog presentation."""

from dataclasses import dataclass
from typing import Sequence

from winsteam.game_env.validation import EnvEntry, EnvIssue
from winsteam.severity import Severity, group_by_severity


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
    return [
        EnvIssueGroup(
            severity,
            category,
            tuple(dict.fromkeys(issue.entry for issue in grouped)),
            tuple(dict.fromkeys(issue.reason for issue in grouped)),
        )
        for (severity, category), grouped in group_by_severity(issues)
    ]

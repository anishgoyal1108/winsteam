"""The issue vocabulary shared by validation and renderer config.

Kept in its own dependency-free module so the renderer package can name a
severity, and build an issue, without importing the game_env validation hub,
which imports back into the renderer for its Renderer type. That mutual need
is what would otherwise make the two packages a cycle.
"""

from dataclasses import dataclass
from typing import Literal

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

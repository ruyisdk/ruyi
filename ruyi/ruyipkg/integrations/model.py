"""Data model for package integrations."""

from dataclasses import dataclass


@dataclass(frozen=True)
class IntegrationHook:
    hook_id: str
    kind: str
    params: dict[str, object]

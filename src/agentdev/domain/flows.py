"""Pure domain contracts for declarative cross-project flows and 2D Virtual Office state."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class FlowStepKind(StrEnum):
    """Supported declarative flow node kinds."""

    CONTEXT = "CONTEXT"
    COUNCIL = "COUNCIL"
    HITL_GATE = "HITL_GATE"
    ENQUEUE_GOAL = "ENQUEUE_GOAL"
    RIPPLE_TEST = "RIPPLE_TEST"


class FlowRunStatus(StrEnum):
    """Lifecycle states for a checkpointed flow run."""

    RUNNING = "RUNNING"
    PAUSED_HITL = "PAUSED_HITL"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


@dataclass(frozen=True)
class FlowStepSpec:
    """Immutable definition of a single step inside a declarative flow."""

    step_id: str
    kind: FlowStepKind
    params: dict[str, Any]


@dataclass(frozen=True)
class FlowDefinition:
    """Validated declarative multi-step cross-project flow."""

    name: str
    description: str
    steps: tuple[FlowStepSpec, ...]


@dataclass(frozen=True)
class OfficeStation:
    """Workstation desk representing a registered repository in the 2D Virtual Office."""

    slug: str
    label: str
    active_tasks: int
    blocked_tasks: int
    status: str
    purpose: str = ""
    tech_stack: str = ""


@dataclass(frozen=True)
class OfficeAgentAvatar:
    """Live worker or council persona avatar placed inside a Virtual Office zone."""

    agent_id: str
    label: str
    role: str
    zone: str
    target_slug: str | None
    speech_bubble: str
    mood: str
    role_badge: str = ""
    cosmic_scale: str = ""
    tooltip_detail: str = ""


@dataclass(frozen=True)
class OfficeSnapshot:
    """Complete read-only snapshot rendered by the 2D Virtual Office SVG view."""

    stations: tuple[OfficeStation, ...]
    avatars: tuple[OfficeAgentAvatar, ...]
    recent_council_topic: str | None
    recent_messages: tuple[str, ...]
    blocked_total: int
    updated_at_label: str
    playbook_status_banner: str = ""


def validate_flow_definition(raw: Mapping[str, Any]) -> FlowDefinition:
    """Validate raw JSON/dict flow definition into a typed `FlowDefinition`."""
    name = str(raw.get("name") or "").strip()
    if not name:
        raise ValueError("Flow definition requires a non-empty 'name'.")
    description = str(raw.get("description") or "").strip()
    raw_steps = raw.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise ValueError("Flow definition requires a non-empty 'steps' list.")

    seen_ids: set[str] = set()
    parsed_steps: list[FlowStepSpec] = []
    valid_kinds = {k.value for k in FlowStepKind}

    for idx, entry in enumerate(raw_steps):
        if not isinstance(entry, dict):
            raise ValueError(f"Flow step #{idx + 1} must be an object.")
        step_id = str(entry.get("step_id") or "").strip()
        if not step_id:
            raise ValueError(f"Flow step #{idx + 1} requires a non-empty 'step_id'.")
        if step_id in seen_ids:
            raise ValueError(f"Duplicate flow step_id '{step_id}'.")
        seen_ids.add(step_id)

        raw_kind = str(entry.get("kind") or "").strip().upper()
        if raw_kind not in valid_kinds:
            raise ValueError(f"Unknown flow step kind '{raw_kind}' in step '{step_id}'.")

        params = entry.get("params", {})
        if not isinstance(params, dict):
            raise ValueError(f"Flow step '{step_id}' params must be an object.")

        parsed_steps.append(
            FlowStepSpec(
                step_id=step_id,
                kind=FlowStepKind(raw_kind),
                params=dict(params),
            )
        )

    return FlowDefinition(
        name=name,
        description=description,
        steps=tuple(parsed_steps),
    )


def flow_definition_to_dict(definition: FlowDefinition) -> dict[str, Any]:
    """Serialize a `FlowDefinition` to a JSON-compatible dictionary."""
    return {
        "name": definition.name,
        "description": definition.description,
        "steps": [
            {
                "step_id": step.step_id,
                "kind": step.kind.value,
                "params": dict(step.params),
            }
            for step in definition.steps
        ],
    }

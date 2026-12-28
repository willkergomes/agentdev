"""Pure domain contracts and helpers for runtime environment discovery and verification."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

_ROUTE_DECORATOR_RE = re.compile(
    r"@(?:app|router)\.(get|post|put|patch|delete|options|head)\s*\(\s*[\"']([^\"']+)[\"']",
    re.IGNORECASE,
)
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _s(data: Mapping[str, Any], key: str, default: str = "") -> str:
    return str(data.get(key) or "").strip() or default


@dataclass(frozen=True)
class AuthStepSpec:
    """Declarative authentication step referencing env var names (never raw secrets)."""
    kind: str
    url: str = ""
    username_env: str = ""
    password_env: str = ""
    pin_env: str = ""
    header_name: str = ""
    token_env: str = ""

    def to_dict(self) -> dict[str, str]:
        """Serialize into a JSON-compatible dictionary."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> AuthStepSpec:
        """Deserialize an authentication step specification."""
        return cls(
            kind=_s(data, "kind"), url=_s(data, "url"),
            username_env=_s(data, "username_env"), password_env=_s(data, "password_env"),
            pin_env=_s(data, "pin_env"), header_name=_s(data, "header_name"),
            token_env=_s(data, "token_env"),
        )


@dataclass(frozen=True)
class AuditScenarioSpec:
    """Declarative UI audit route/actor scenario loaded from `.agents/audit_manifest.json`."""
    name: str
    route: str
    actor: str = "public"
    wait_for_selector: str = ""
    expected_text: str = ""
    spec_ref: str = ""

    def to_dict(self) -> dict[str, str]:
        """Serialize into a JSON-compatible dictionary."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> AuditScenarioSpec:
        """Deserialize a scenario specification."""
        return cls(
            name=_s(data, "name"), route=_s(data, "route", "/"),
            actor=_s(data, "actor", "public"), wait_for_selector=_s(data, "wait_for_selector"),
            expected_text=_s(data, "expected_text"), spec_ref=_s(data, "spec_ref"),
        )


@dataclass(frozen=True)
class AuditManifest:
    """Project-level UI audit manifest describing actors, scenarios, and fingerprint."""
    app_name: str = ""
    expected_fingerprint: str = ""
    actors: tuple[AuthStepSpec, ...] = ()
    scenarios: tuple[AuditScenarioSpec, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Serialize into a JSON-compatible dictionary."""
        return {
            "app_name": self.app_name, "expected_fingerprint": self.expected_fingerprint,
            "actors": [a.to_dict() for a in self.actors],
            "scenarios": [s.to_dict() for s in self.scenarios],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> AuditManifest:
        """Deserialize an audit manifest mapping, ignoring invalid entries gracefully."""
        if not data:
            return cls()
        raw_actors = data.get("actors")
        actor_seq = (
            raw_actors if isinstance(raw_actors, list)
            else list(raw_actors.values()) if isinstance(raw_actors, Mapping) else []
        )
        raw_scenarios = data.get("scenarios")
        scenario_seq = raw_scenarios if isinstance(raw_scenarios, list) else []
        return cls(
            app_name=_s(data, "app_name"), expected_fingerprint=_s(data, "expected_fingerprint"),
            actors=tuple(AuthStepSpec.from_dict(e) for e in actor_seq if isinstance(e, Mapping)),
            scenarios=tuple(
                AuditScenarioSpec.from_dict(e) for e in scenario_seq if isinstance(e, Mapping)
            ),
        )


@dataclass(frozen=True)
class RuntimeEnvPlan:
    """Tier 0 operational discovery plan produced by `env-discover`."""
    framework: str
    start_command: str
    health_path: str
    migration_command: str
    seed_command: str
    expected_fingerprint: str
    routes: tuple[tuple[str, str], ...]
    env_example_keys: tuple[str, ...]
    playbook_paths: tuple[str, ...]
    manifest: AuditManifest | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize into a JSON-compatible dictionary for `handoff_payload_json`."""
        return {
            "framework": self.framework, "start_command": self.start_command,
            "health_path": self.health_path, "migration_command": self.migration_command,
            "seed_command": self.seed_command, "expected_fingerprint": self.expected_fingerprint,
            "routes": [[method, path] for method, path in self.routes],
            "env_example_keys": list(self.env_example_keys),
            "playbook_paths": list(self.playbook_paths),
            "manifest": self.manifest.to_dict() if self.manifest is not None else None,
        }


def extract_fastapi_routes_from_source(source: str) -> list[tuple[str, str]]:
    """Extract unique `(METHOD, path)` pairs from `@app.*` / `@router.*` decorators."""
    seen: set[tuple[str, str]] = set()
    routes: list[tuple[str, str]] = []
    for match in _ROUTE_DECORATOR_RE.finditer(source or ""):
        pair = (match.group(1).upper(), match.group(2).strip())
        if pair not in seen:
            seen.add(pair)
            routes.append(pair)
    return routes


def verify_server_fingerprint(body: str, headers: Mapping[str, str], expected: str) -> bool:
    """Return True when `expected` is empty or matches body/headers case-insensitively."""
    needle = (expected or "").strip().lower()
    if not needle:
        return True
    if needle in (body or "").lower():
        return True
    return needle in " ".join(f"{k}: {v}" for k, v in headers.items()).lower()


def detect_env_example_keys(text: str) -> list[str]:
    """Extract declared variable names (never values) from `.env.example` text."""
    seen: set[str] = set()
    keys: list[str] = []
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key = line.split("=", 1)[0].strip()
        if _ENV_KEY_RE.match(key) and key not in seen:
            seen.add(key)
            keys.append(key)
    return keys

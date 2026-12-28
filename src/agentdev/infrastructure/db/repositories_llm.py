"""Repository and lightweight versioned RAM cache for configurable `llm_profiles`."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from agentdev.domain.llm_stacks import (
    DEFAULT_LLM_PRESET,
    LlmProfileSpec,
    get_llm_preset,
)
from agentdev.domain.models import TierLevel
from agentdev.domain.runtime import LocalRuntimeSpec

from .models import LlmProfileORM


def _to_spec(row: LlmProfileORM) -> LlmProfileSpec:
    local_rt: LocalRuntimeSpec | None = None
    raw_cfg = getattr(row, "runtime_config_json", "{}") or "{}"
    try:
        parsed = json.loads(raw_cfg)
        if isinstance(parsed, dict) and parsed:
            local_rt = LocalRuntimeSpec.from_dict(parsed)
    except ValueError:
        local_rt = None
    return LlmProfileSpec(
        profile_id=row.profile_id,
        tier=TierLevel(row.tier),
        provider=row.provider,
        model=row.model,
        base_url=row.base_url or "",
        api_key_env=row.api_key_env or "",
        context_window=int(row.context_window),
        rpm_limit=int(row.rpm_limit),
        rpd_limit=int(row.rpd_limit),
        priority=int(row.priority),
        enabled=bool(row.enabled),
        requires_vision=bool(getattr(row, "requires_vision", False)),
        vram_estimate_mb=int(getattr(row, "vram_estimate_mb", 0) or 0),
        default_temperature=float(getattr(row, "default_temperature", 0.1) or 0.1),
        local_runtime=local_rt,
    )


class LlmProfileRepository:
    """Data access helpers for `llm_profiles` (stores env var names only, never secrets)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def list_all(self, *, enabled_only: bool = False) -> list[LlmProfileSpec]:
        """List profiles ordered by `(tier, priority, profile_id)`."""
        stmt = select(LlmProfileORM).order_by(
            LlmProfileORM.tier.asc(),
            LlmProfileORM.priority.asc(),
            LlmProfileORM.profile_id.asc(),
        )
        if enabled_only:
            stmt = stmt.where(LlmProfileORM.enabled.is_(True))
        return [_to_spec(row) for row in self._session.scalars(stmt).all()]

    def list_by_tier(
        self,
        tier: TierLevel,
        *,
        enabled_only: bool = True,
    ) -> list[LlmProfileSpec]:
        """List profiles configured for `tier` ordered by priority."""
        stmt = (
            select(LlmProfileORM)
            .where(LlmProfileORM.tier == int(tier))
            .order_by(LlmProfileORM.priority.asc(), LlmProfileORM.profile_id.asc())
        )
        if enabled_only:
            stmt = stmt.where(LlmProfileORM.enabled.is_(True))
        return [_to_spec(row) for row in self._session.scalars(stmt).all()]

    def upsert(self, spec: LlmProfileSpec) -> LlmProfileORM:
        """Insert or update a profile by `profile_id` and bump `updated_at`."""
        stmt = select(LlmProfileORM).where(LlmProfileORM.profile_id == spec.profile_id)
        row = self._session.scalar(stmt)
        now = datetime.now(UTC)
        runtime_json = (
            json.dumps(spec.local_runtime.to_dict()) if spec.local_runtime is not None else "{}"
        )
        if row is None:
            row = LlmProfileORM(
                profile_id=spec.profile_id,
                tier=int(spec.tier),
                provider=spec.provider,
                model=spec.model,
                base_url=spec.base_url,
                api_key_env=spec.api_key_env,
                context_window=spec.context_window,
                rpm_limit=spec.rpm_limit,
                rpd_limit=spec.rpd_limit,
                priority=spec.priority,
                enabled=spec.enabled,
                requires_vision=spec.requires_vision,
                vram_estimate_mb=spec.vram_estimate_mb,
                default_temperature=spec.default_temperature,
                runtime_config_json=runtime_json,
                updated_at=now,
            )
            self._session.add(row)
        else:
            row.tier = int(spec.tier)
            row.provider = spec.provider
            row.model = spec.model
            row.base_url = spec.base_url
            row.api_key_env = spec.api_key_env
            row.context_window = spec.context_window
            row.rpm_limit = spec.rpm_limit
            row.rpd_limit = spec.rpd_limit
            row.priority = spec.priority
            row.enabled = spec.enabled
            row.requires_vision = spec.requires_vision
            row.vram_estimate_mb = spec.vram_estimate_mb
            row.default_temperature = spec.default_temperature
            row.runtime_config_json = runtime_json
            row.updated_at = now
        self._session.flush()
        return row

    def delete(self, profile_id: str) -> bool:
        """Delete a profile by `profile_id`. Returns True if deleted, False if missing."""
        stmt = select(LlmProfileORM).where(LlmProfileORM.profile_id == profile_id)
        row = self._session.scalar(stmt)
        if row is None:
            return False
        self._session.delete(row)
        self._session.flush()
        return True

    def apply_preset(
        self,
        preset_name: str,
        *,
        replace_existing: bool = True,
    ) -> list[LlmProfileSpec]:
        """Apply a named built-in LLM stack preset into `llm_profiles`."""
        specs = get_llm_preset(preset_name)
        if replace_existing:
            self._session.execute(delete(LlmProfileORM))
            self._session.flush()
        for spec in specs:
            self.upsert(spec)
        return self.list_all()

    def seed_defaults_if_empty(self, preset_name: str = DEFAULT_LLM_PRESET) -> int:
        """Seed the default preset only when `llm_profiles` is empty."""
        count = int(self._session.scalar(select(func.count(LlmProfileORM.id))) or 0)
        if count > 0:
            return 0
        seeded = self.apply_preset(preset_name, replace_existing=False)
        return len(seeded)


class LlmProfileCache:
    """Thread-safe RAM cache invalidated automatically by `(COUNT(*), MAX(updated_at))`."""

    _lock = threading.Lock()
    _entries: dict[str, tuple[tuple[int, str | None], tuple[LlmProfileSpec, ...]]] = {}

    @classmethod
    def _db_key(cls, session: Session) -> str:
        bind = session.get_bind()
        return str(bind.url) if hasattr(bind, "url") else str(id(bind))

    @classmethod
    def get_profiles(cls, session: Session) -> tuple[LlmProfileSpec, ...]:
        """Return cached profiles when SQLite version token matches; otherwise reload."""
        row = session.execute(
            select(func.count(LlmProfileORM.id), func.max(LlmProfileORM.updated_at))
        ).one()
        token = (int(row[0] or 0), str(row[1]) if row[1] is not None else None)
        key = cls._db_key(session)
        with cls._lock:
            cached = cls._entries.get(key)
            if cached is not None and cached[0] == token:
                return cached[1]
        loaded = tuple(LlmProfileRepository(session).list_all())
        with cls._lock:
            cls._entries[key] = (token, loaded)
        return loaded

    @classmethod
    def invalidate(cls, db_key: str | None = None) -> None:
        """Clear one database cache entry, or all entries when `db_key` is None."""
        with cls._lock:
            if db_key is None:
                cls._entries.clear()
            else:
                cls._entries.pop(db_key, None)

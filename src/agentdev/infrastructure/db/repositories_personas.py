"""Repository and lightweight versioned RAM cache for `persona_profiles`."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from agentdev.domain.cosmic_names import CosmicScale
from agentdev.domain.personas import BUILTIN_PERSONA_PRESETS, PersonaProfile

from .models import PersonaProfileORM


def _parse_tuple(raw: str | None) -> tuple[str, ...]:
    try:
        data = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return ()
    if not isinstance(data, list):
        return ()
    return tuple(str(item).strip() for item in data if str(item).strip())


def _to_profile(row: PersonaProfileORM) -> PersonaProfile:
    return PersonaProfile(
        role_id=row.role_id,
        short_prefix=row.short_prefix,
        display_name=row.display_name,
        cosmic_scale=CosmicScale(row.cosmic_scale),
        mission=row.mission or "",
        allowed_actions=_parse_tuple(row.allowed_actions_json),
        allowed_task_types=_parse_tuple(row.allowed_task_types_json),
        suggested_skills=_parse_tuple(row.suggested_skills_json),
        default_llm_chain=_parse_tuple(row.llm_priority_chain_json),
        max_tier=int(row.max_tier),
        council_seat=row.council_seat or None,
        veto_rules=_parse_tuple(row.veto_rules_json),
    )


class PersonaProfileRepository:
    """Data access helpers for configurable worker roles and personas."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def list_all(self) -> list[PersonaProfile]:
        """List all persisted persona profiles ordered by `role_id`."""
        stmt = select(PersonaProfileORM).order_by(PersonaProfileORM.role_id.asc())
        return [_to_profile(row) for row in self._session.scalars(stmt).all()]

    def get_by_role_id(self, role_id: str) -> PersonaProfile | None:
        """Return a persisted profile by `role_id`, or None if missing."""
        key = role_id.strip().lower()
        row = self._session.scalar(
            select(PersonaProfileORM).where(PersonaProfileORM.role_id == key)
        )
        return _to_profile(row) if row is not None else None

    def upsert(self, profile: PersonaProfile) -> PersonaProfileORM:
        """Insert or update a persona profile and bump `updated_at`."""
        key = profile.role_id.strip().lower()
        row = self._session.scalar(
            select(PersonaProfileORM).where(PersonaProfileORM.role_id == key)
        )
        now = datetime.now(UTC)
        if row is None:
            row = PersonaProfileORM(
                role_id=key,
                short_prefix=profile.short_prefix,
                display_name=profile.display_name,
                cosmic_scale=profile.cosmic_scale.value,
                mission=profile.mission,
                allowed_actions_json=json.dumps(list(profile.allowed_actions)),
                allowed_task_types_json=json.dumps(list(profile.allowed_task_types)),
                suggested_skills_json=json.dumps(list(profile.suggested_skills)),
                llm_priority_chain_json=json.dumps(list(profile.default_llm_chain)),
                max_tier=int(profile.max_tier),
                council_seat=profile.council_seat,
                veto_rules_json=json.dumps(list(profile.veto_rules)),
                updated_at=now,
            )
            self._session.add(row)
        else:
            row.short_prefix = profile.short_prefix
            row.display_name = profile.display_name
            row.cosmic_scale = profile.cosmic_scale.value
            row.mission = profile.mission
            row.allowed_actions_json = json.dumps(list(profile.allowed_actions))
            row.allowed_task_types_json = json.dumps(list(profile.allowed_task_types))
            row.suggested_skills_json = json.dumps(list(profile.suggested_skills))
            row.llm_priority_chain_json = json.dumps(list(profile.default_llm_chain))
            row.max_tier = int(profile.max_tier)
            row.council_seat = profile.council_seat
            row.veto_rules_json = json.dumps(list(profile.veto_rules))
            row.updated_at = now
        self._session.flush()
        return row

    def delete(self, role_id: str) -> bool:
        """Delete a persona profile by `role_id`. Returns True if deleted."""
        key = role_id.strip().lower()
        row = self._session.scalar(
            select(PersonaProfileORM).where(PersonaProfileORM.role_id == key)
        )
        if row is None:
            return False
        self._session.delete(row)
        self._session.flush()
        return True

    def seed_builtin_presets(self, *, replace_existing: bool = False) -> list[PersonaProfile]:
        """Seed all built-in role presets into `persona_profiles`."""
        if replace_existing:
            self._session.execute(delete(PersonaProfileORM))
            self._session.flush()
        for profile in BUILTIN_PERSONA_PRESETS.values():
            self.upsert(profile)
        return self.list_all()


class PersonaProfileCache:
    """Thread-safe RAM cache invalidated automatically by `(COUNT(*), MAX(updated_at))`."""

    _lock = threading.Lock()
    _entries: dict[str, tuple[tuple[int, str | None], tuple[PersonaProfile, ...]]] = {}

    @classmethod
    def _db_key(cls, session: Session) -> str:
        bind = session.get_bind()
        return str(bind.url) if hasattr(bind, "url") else str(id(bind))

    @classmethod
    def get_profiles(cls, session: Session) -> tuple[PersonaProfile, ...]:
        """Return cached profiles when SQLite token matches; otherwise reload."""
        row = session.execute(
            select(func.count(PersonaProfileORM.id), func.max(PersonaProfileORM.updated_at))
        ).one()
        token = (int(row[0] or 0), str(row[1]) if row[1] is not None else None)
        key = cls._db_key(session)
        with cls._lock:
            cached = cls._entries.get(key)
            if cached is not None and cached[0] == token:
                return cached[1]
        loaded = tuple(PersonaProfileRepository(session).list_all())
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

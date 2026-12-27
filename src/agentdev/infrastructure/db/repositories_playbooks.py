"""Repository helpers for `playbook_runs`, `playbook_events`, and `playbook_scenarios`."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models_playbooks import PlaybookEventORM, PlaybookRunORM, PlaybookScenarioORM


class PlaybookRepository:
    """Data access helpers for autonomous Playbook simulation runs."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def create_run(
        self,
        *,
        name: str,
        mode: str,
        definition_json: str,
        llm_stack_label: str = "tier0-deterministic",
    ) -> PlaybookRunORM:
        row = PlaybookRunORM(
            name=name,
            mode=mode,
            definition_json=definition_json,
            llm_stack_label=llm_stack_label,
            status="RUNNING",
            started_at=datetime.now(UTC),
        )
        self._session.add(row)
        self._session.flush()
        return row

    def get_run(self, run_id: int) -> PlaybookRunORM | None:
        return self._session.get(PlaybookRunORM, run_id)

    def list_runs(self, *, limit: int = 50) -> list[PlaybookRunORM]:
        stmt = select(PlaybookRunORM).order_by(PlaybookRunORM.id.desc()).limit(limit)
        return list(self._session.scalars(stmt).all())

    def add_event(
        self,
        *,
        playbook_run_id: int,
        round_no: int,
        turn_no: int,
        cosmic_id: str,
        role_id: str,
        skill_id: str | None,
        position: str,
        summary: str,
        llm_profile_id: str | None = None,
        input_tokens: int = 0,
        cached_input_tokens: int = 0,
        output_tokens: int = 0,
        latency_ms: int = 0,
        cost_micro_usd: int = 0,
    ) -> PlaybookEventORM:
        row = PlaybookEventORM(
            playbook_run_id=playbook_run_id,
            round_no=round_no,
            turn_no=turn_no,
            cosmic_id=cosmic_id,
            role_id=role_id,
            skill_id=skill_id,
            position=position,
            summary=summary,
            llm_profile_id=llm_profile_id,
            input_tokens=input_tokens,
            cached_input_tokens=cached_input_tokens,
            output_tokens=output_tokens,
            latency_ms=latency_ms,
            cost_micro_usd=cost_micro_usd,
            created_at=datetime.now(UTC),
        )
        self._session.add(row)
        self._session.flush()
        return row

    def list_events(self, run_id: int) -> list[PlaybookEventORM]:
        stmt = (
            select(PlaybookEventORM)
            .where(PlaybookEventORM.playbook_run_id == run_id)
            .order_by(PlaybookEventORM.round_no.asc(), PlaybookEventORM.turn_no.asc())
        )
        return list(self._session.scalars(stmt).all())

    def add_scenario(
        self,
        *,
        playbook_run_id: int,
        scenario_key: str,
        title: str,
        given_when_then: str,
        target_path: str = "",
        priority: int = 100,
        source_role: str,
    ) -> PlaybookScenarioORM:
        row = PlaybookScenarioORM(
            playbook_run_id=playbook_run_id,
            scenario_key=scenario_key,
            title=title,
            given_when_then=given_when_then,
            target_path=target_path,
            priority=priority,
            source_role=source_role,
            created_at=datetime.now(UTC),
        )
        self._session.add(row)
        self._session.flush()
        return row

    def list_scenarios(self, run_id: int) -> list[PlaybookScenarioORM]:
        stmt = (
            select(PlaybookScenarioORM)
            .where(PlaybookScenarioORM.playbook_run_id == run_id)
            .order_by(PlaybookScenarioORM.priority.asc(), PlaybookScenarioORM.id.asc())
        )
        return list(self._session.scalars(stmt).all())

    def finish_run(
        self,
        run_id: int,
        *,
        status: str,
        stop_reason: str,
        rounds_completed: int,
        actual_cost_micro_usd: int,
        cloud_tokens_saved: int,
    ) -> PlaybookRunORM | None:
        row = self._session.get(PlaybookRunORM, run_id)
        if row is None:
            return None
        row.status = status
        row.stop_reason = stop_reason
        row.rounds_completed = rounds_completed
        row.actual_cost_micro_usd = int(actual_cost_micro_usd)
        row.cloud_tokens_saved = int(cloud_tokens_saved)
        row.finished_at = datetime.now(UTC)
        self._session.flush()
        return row

"""Repositories for cross-project links, Persona Councils, and declarative flow runs."""

from __future__ import annotations

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .models_council import CouncilMessageORM, CouncilSessionORM, FlowRunORM, ProjectLinkORM


class ProjectLinkRepository:
    """Data access helpers for directed `project_links` edges."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def add_link(
        self,
        source_project_id: int,
        target_project_id: int,
        relation: str,
        *,
        notes: str | None = None,
    ) -> ProjectLinkORM:
        """Persist a new directed relationship between two projects."""
        link = ProjectLinkORM(
            source_project_id=source_project_id,
            target_project_id=target_project_id,
            relation=relation,
            notes=notes,
        )
        self._session.add(link)
        self._session.flush()
        return link

    def list_links(self, *, project_id: int | None = None) -> list[ProjectLinkORM]:
        """List all project links, or those involving `project_id`."""
        stmt = select(ProjectLinkORM).order_by(ProjectLinkORM.id.asc())
        if project_id is not None:
            stmt = stmt.where(
                or_(
                    ProjectLinkORM.source_project_id == project_id,
                    ProjectLinkORM.target_project_id == project_id,
                )
            )
        return list(self._session.scalars(stmt).all())

    def delete_link(self, link_id: int) -> bool:
        """Delete a project link by ID. Returns `True` if deleted, `False` if missing."""
        link = self._session.get(ProjectLinkORM, link_id)
        if link is None:
            return False
        self._session.delete(link)
        self._session.flush()
        return True

    def find_consumers_of(self, target_project_id: int) -> list[ProjectLinkORM]:
        """Find projects that depend on, consume, or share specs with `target_project_id`."""
        stmt = (
            select(ProjectLinkORM)
            .where(ProjectLinkORM.target_project_id == target_project_id)
            .order_by(ProjectLinkORM.source_project_id.asc())
        )
        return list(self._session.scalars(stmt).all())


class CouncilRepository:
    """Data access helpers for `council_sessions` and `council_messages`."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def create_session(
        self,
        *,
        initiator_project_id: int,
        subject_project_id: int,
        topic: str,
        objective: str,
        delivery_mode: str,
        tier: int,
        model: str,
        max_turns: int,
    ) -> CouncilSessionORM:
        """Create and flush a new council session in `RUNNING` status."""
        row = CouncilSessionORM(
            initiator_project_id=initiator_project_id,
            subject_project_id=subject_project_id,
            topic=topic,
            objective=objective,
            status="RUNNING",
            delivery_mode=delivery_mode,
            tier=tier,
            model=model,
            max_turns=max_turns,
        )
        self._session.add(row)
        self._session.flush()
        return row

    def add_message(
        self,
        *,
        session_id: int,
        turn_no: int,
        speaker_project_id: int,
        persona_role: str,
        position: str,
        summary: str,
        structured_payload_json: str,
        tokens_in: int = 0,
        tokens_out: int = 0,
    ) -> CouncilMessageORM:
        """Persist a single structured persona turn."""
        msg = CouncilMessageORM(
            session_id=session_id,
            turn_no=turn_no,
            speaker_project_id=speaker_project_id,
            persona_role=persona_role,
            position=position,
            summary=summary,
            structured_payload_json=structured_payload_json,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
        )
        self._session.add(msg)
        self._session.flush()
        return msg

    def get_session(self, session_id: int) -> CouncilSessionORM | None:
        """Fetch a council session by primary key."""
        return self._session.get(CouncilSessionORM, session_id)

    def list_sessions(self, *, limit: int = 50) -> list[CouncilSessionORM]:
        """List recent council sessions ordered newest first."""
        stmt = (
            select(CouncilSessionORM)
            .order_by(CouncilSessionORM.id.desc())
            .limit(limit)
        )
        return list(self._session.scalars(stmt).all())

    def list_messages(self, session_id: int) -> list[CouncilMessageORM]:
        """List all structured turns for a council session in order."""
        stmt = (
            select(CouncilMessageORM)
            .where(CouncilMessageORM.session_id == session_id)
            .order_by(CouncilMessageORM.turn_no.asc(), CouncilMessageORM.id.asc())
        )
        return list(self._session.scalars(stmt).all())


class FlowRunRepository:
    """Data access helpers for checkpointed `flow_runs` rows."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def create_run(self, *, name: str, definition_json: str) -> FlowRunORM:
        """Create and flush a new flow run at step 0 in `RUNNING` status."""
        row = FlowRunORM(
            name=name,
            definition_json=definition_json,
            status="RUNNING",
            current_step_index=0,
            context_json="{}",
        )
        self._session.add(row)
        self._session.flush()
        return row

    def get_run(self, flow_run_id: int) -> FlowRunORM | None:
        """Fetch a flow run by primary key."""
        return self._session.get(FlowRunORM, flow_run_id)

    def list_runs(self, *, limit: int = 30) -> list[FlowRunORM]:
        """List recent flow runs ordered newest first."""
        stmt = select(FlowRunORM).order_by(FlowRunORM.id.desc()).limit(limit)
        return list(self._session.scalars(stmt).all())

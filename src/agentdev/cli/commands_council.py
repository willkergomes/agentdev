"""CLI handlers for `project link/links` and `council run/list/show/apply`."""

from __future__ import annotations

import argparse

from sqlalchemy.exc import IntegrityError

from agentdev.application.council import PersonaCouncilService
from agentdev.domain.council import CouncilDeliveryMode
from agentdev.infrastructure.config import resolve_agentdev_home
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import ProjectORM
from agentdev.infrastructure.db.repositories import ProjectRepository
from agentdev.infrastructure.db.repositories_council import (
    CouncilRepository,
    ProjectLinkRepository,
)
from agentdev.infrastructure.llm import LlamaServerClient


def cmd_project_link(args: argparse.Namespace) -> int:
    """Create a directed dependency/collaboration link between two registered projects."""
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return 1

    engine = init_database(paths.db_path)
    try:
        with create_session_factory(engine)() as session:
            p_repo = ProjectRepository(session)
            src = p_repo.get_by_slug(args.source_slug)
            tgt = p_repo.get_by_slug(args.target_slug)
            if src is None:
                print(f"Error: unknown source project '{args.source_slug}'.")
                return 1
            if tgt is None:
                print(f"Error: unknown target project '{args.target_slug}'.")
                return 1
            ProjectLinkRepository(session).add_link(
                src.id,
                tgt.id,
                args.relation,
                notes=args.notes,
            )
            session.commit()
            print(f"Linked {src.slug} --[{args.relation}]--> {tgt.slug}")
            return 0
    except IntegrityError:
        print("Error: this project link already exists.")
        return 1
    finally:
        engine.dispose()


def cmd_project_links(args: argparse.Namespace) -> int:
    """List cross-project links optionally filtered by project slug."""
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("(no project links)")
        return 0

    engine = init_database(paths.db_path)
    try:
        with create_session_factory(engine)() as session:
            project_id: int | None = None
            if args.project:
                proj = ProjectRepository(session).get_by_slug(args.project)
                if proj is None:
                    print(f"Error: unknown project slug '{args.project}'.")
                    return 1
                project_id = proj.id
            links = ProjectLinkRepository(session).list_links(project_id=project_id)
            if not links:
                print("(no project links)")
                return 0
            for lnk in links:
                src = session.get(ProjectORM, lnk.source_project_id)
                tgt = session.get(ProjectORM, lnk.target_project_id)
                s_slug = src.slug if src else str(lnk.source_project_id)
                t_slug = tgt.slug if tgt else str(lnk.target_project_id)
                note = f" | {lnk.notes}" if lnk.notes else ""
                print(f"#{lnk.id} | {s_slug} --[{lnk.relation}]--> {t_slug}{note}")
            return 0
    finally:
        engine.dispose()


def cmd_council_run(args: argparse.Namespace) -> int:
    """Run a structured cross-project Persona Council session."""
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return 1

    llm = (
        LlamaServerClient(base_url=args.base_url, model=args.model)
        if args.with_llm
        else None
    )
    tier = (2 if args.cloud else 1) if args.with_llm else 0
    engine = init_database(paths.db_path)
    try:
        svc = PersonaCouncilService(create_session_factory(engine), logs_dir=paths.logs_dir)
        sess = svc.run_council(
            initiator_slug=args.from_slug,
            subject_slug=args.about_slug,
            topic=args.topic,
            objective=args.objective or "",
            consult_slugs=tuple(args.consult or ()),
            delivery_mode=CouncilDeliveryMode(args.delivery),
            max_turns=int(args.max_turns),
            llm_client=llm,
            cloud_sanitize=bool(args.cloud),
            tier=tier,
            model=args.model if args.with_llm else "tier0-deterministic",
        )
        print(
            f"Council #{sess.id} | status={sess.status} | delivery={sess.delivery_mode} | "
            f"tokens={sess.total_tokens}"
        )
        if sess.synthesis_markdown:
            print(sess.synthesis_markdown)
        return 0
    except ValueError as exc:
        print(f"Error: {exc}")
        return 1
    finally:
        engine.dispose()


def cmd_council_list(args: argparse.Namespace) -> int:
    """List recent cross-project Persona Council sessions."""
    _ = args
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("(no council sessions)")
        return 0

    engine = init_database(paths.db_path)
    try:
        with create_session_factory(engine)() as session:
            sessions = CouncilRepository(session).list_sessions()
            if not sessions:
                print("(no council sessions)")
                return 0
            for s in sessions:
                init_p = session.get(ProjectORM, s.initiator_project_id)
                subj_p = session.get(ProjectORM, s.subject_project_id)
                i_slug = init_p.slug if init_p else str(s.initiator_project_id)
                t_slug = subj_p.slug if subj_p else str(s.subject_project_id)
                print(
                    f"#{s.id} | {i_slug} -> {t_slug} | status={s.status} | "
                    f"delivery={s.delivery_mode} | {s.topic}"
                )
            return 0
    finally:
        engine.dispose()


def cmd_council_show(args: argparse.Namespace) -> int:
    """Display full transcript and synthesis for a council session."""
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return 1

    engine = init_database(paths.db_path)
    try:
        with create_session_factory(engine)() as session:
            repo = CouncilRepository(session)
            sess = repo.get_session(args.session_id)
            if sess is None:
                print(f"Error: council session #{args.session_id} not found.")
                return 1
            msgs = repo.list_messages(sess.id)
            print(f"Council #{sess.id} | status={sess.status} | topic={sess.topic}")
            for m in msgs:
                sp = session.get(ProjectORM, m.speaker_project_id)
                sp_slug = sp.slug if sp else str(m.speaker_project_id)
                print(
                    f"  Turn {m.turn_no} [{m.persona_role} / {sp_slug}] ({m.position}): {m.summary}"
                )
            if sess.synthesis_markdown:
                print("\n" + sess.synthesis_markdown)
            return 0
    finally:
        engine.dispose()


def cmd_council_apply(args: argparse.Namespace) -> int:
    """Explicitly materialize a council session's proposed actions into queued goals."""
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return 1

    engine = init_database(paths.db_path)
    try:
        svc = PersonaCouncilService(create_session_factory(engine), logs_dir=paths.logs_dir)
        goal_ids = svc.apply_session(
            args.session_id,
            mode=CouncilDeliveryMode(args.mode),
        )
        print(
            f"Applied council #{args.session_id} ({args.mode}): "
            f"created {len(goal_ids)} goal(s) {goal_ids}"
        )
        return 0
    except ValueError as exc:
        print(f"Error: {exc}")
        return 1
    finally:
        engine.dispose()

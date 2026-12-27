"""CLI subcommands for `agentdev persona` (roles, `SKILL.md` catalog, and advisor)."""

from __future__ import annotations

import argparse
from pathlib import Path

from agentdev.application.persona_advisor import PersonaAdvisorService
from agentdev.domain.cosmic_names import CosmicScale
from agentdev.domain.personas import (
    VALID_ROLE_ACTIONS,
    PersonaProfile,
    get_persona_preset,
    list_persona_preset_ids,
)
from agentdev.infrastructure.config import resolve_agentdev_home
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.repositories import ProjectRepository
from agentdev.infrastructure.db.repositories_personas import (
    PersonaProfileCache,
    PersonaProfileRepository,
)
from agentdev.infrastructure.llm import DEFAULT_LLAMA_BASE_URL, LlamaServerClient
from agentdev.infrastructure.skills import SkillLoader


def _add_home_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--home",
        type=Path,
        default=None,
        help="Override AGENTDEV_HOME directory (default: ~/.agentdev).",
    )


def register_persona_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register `agentdev persona` subcommands on the root parser."""
    p = sub.add_parser("persona", help="Manage worker roles, SKILL.md catalog, and advisor.")
    psub = p.add_subparsers(dest="persona_command", required=True)

    psub.add_parser("presets", help="List built-in role/persona presets.")

    p_seed = psub.add_parser("seed", help="Seed built-in role presets into SQLite.")
    p_seed.add_argument("--replace", action="store_true", help="Replace existing role profiles.")
    _add_home_arg(p_seed)

    p_list = psub.add_parser("list", help="List configured persona profiles from SQLite.")
    _add_home_arg(p_list)

    p_show = psub.add_parser("show", help="Show details of a role profile or built-in preset.")
    p_show.add_argument("role_id")
    _add_home_arg(p_show)

    p_add = psub.add_parser("add", help="Add or update a custom persona/role profile.")
    p_add.add_argument("role_id")
    p_add.add_argument("--prefix", required=True, help="Short cosmic ID prefix (e.g., arch).")
    p_add.add_argument(
        "--scale",
        required=True,
        choices=tuple(s.value for s in CosmicScale),
        help="Cosmic naming scale.",
    )
    p_add.add_argument("--max-tier", type=int, required=True, choices=(0, 1, 2, 3))
    p_add.add_argument("--display-name", default=None)
    p_add.add_argument("--mission", default="")
    p_add.add_argument("--action", action="append", default=[], choices=VALID_ROLE_ACTIONS)
    p_add.add_argument("--task-type", action="append", default=[])
    p_add.add_argument("--skill", action="append", default=[])
    p_add.add_argument("--llm", action="append", default=[])
    p_add.add_argument("--council-seat", default=None)
    _add_home_arg(p_add)

    p_rm = psub.add_parser("remove", help="Delete a persona profile by role_id.")
    p_rm.add_argument("role_id")
    _add_home_arg(p_rm)

    p_sk = psub.add_parser("skills", help="List discovered SKILL.md entries with origin badges.")
    p_sk.add_argument("--project", default=None, help="Optional project slug for repo-scoped scan.")
    p_sk.add_argument("--all-origins", action="store_true", help="Include shadowed skills.")
    _add_home_arg(p_sk)

    p_rec = psub.add_parser("recommend", help="Recommend skills and LLM ladder for a role.")
    p_rec.add_argument("--role", required=True, help="Role ID or built-in preset name.")
    p_rec.add_argument("--project", default=None, help="Optional project slug.")
    p_rec.add_argument("--with-llm", action="store_true", help="Draft a SKILL.md with LLM.")
    p_rec.add_argument("--base-url", default=DEFAULT_LLAMA_BASE_URL)
    p_rec.add_argument("--model", default="local-model")
    p_rec.add_argument("--cloud", action="store_true", help="Sanitize prompt for cloud LLM.")
    _add_home_arg(p_rec)


def _require_db(home_override: Path | None) -> Path | None:
    paths = resolve_agentdev_home(home_override=home_override)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return None
    return paths.db_path


def _cmd_presets() -> int:
    for role_id in list_persona_preset_ids():
        p = get_persona_preset(role_id)
        chain = " -> ".join(p.default_llm_chain) or "none"
        print(
            f"{p.role_id} ({p.short_prefix}-<{p.cosmic_scale.value}>) | "
            f"T{p.max_tier} | chain={chain} | seat={p.council_seat or '-'}"
        )
    return 0


def _cmd_seed(args: argparse.Namespace) -> int:
    db_path = _require_db(args.home)
    if db_path is None:
        return 1
    engine = init_database(db_path)
    try:
        with create_session_factory(engine)() as session:
            rows = PersonaProfileRepository(session).seed_builtin_presets(
                replace_existing=bool(args.replace)
            )
            session.commit()
        PersonaProfileCache.invalidate()
        print(f"Seeded {len(rows)} persona profile(s).")
        return 0
    finally:
        engine.dispose()


def _cmd_list(args: argparse.Namespace) -> int:
    db_path = _require_db(args.home)
    if db_path is None:
        return 1
    engine = init_database(db_path)
    try:
        with create_session_factory(engine)() as session:
            profiles = PersonaProfileRepository(session).list_all()
        if not profiles:
            print("(no persona profiles configured — run `agentdev persona seed`)")
            return 0
        for p in profiles:
            chain = " -> ".join(p.default_llm_chain) or "-"
            print(
                f"{p.role_id} | prefix={p.short_prefix} | scale={p.cosmic_scale.value} | "
                f"T{p.max_tier} | seat={p.council_seat or '-'} | chain={chain}"
            )
        return 0
    finally:
        engine.dispose()


def _cmd_show(args: argparse.Namespace) -> int:
    db_path = _require_db(args.home)
    if db_path is None:
        return 1
    engine = init_database(db_path)
    try:
        with create_session_factory(engine)() as session:
            profile = PersonaProfileRepository(session).get_by_role_id(args.role_id)
        if profile is None:
            try:
                profile = get_persona_preset(args.role_id)
            except ValueError as exc:
                print(f"Error: {exc}")
                return 1
        print(f"Role: {profile.role_id} ({profile.display_name})")
        print(f"  cosmic:   {profile.short_prefix}-<{profile.cosmic_scale.value}>")
        print(f"  max_tier: T{profile.max_tier} | council_seat={profile.council_seat or '-'}")
        print(f"  mission:  {profile.mission}")
        print(f"  actions:  {', '.join(profile.allowed_actions) or '-'}")
        print(f"  skills:   {', '.join(profile.suggested_skills) or '-'}")
        print(f"  llm:      {' -> '.join(profile.default_llm_chain) or '-'}")
        print(f"  veto:     {', '.join(profile.veto_rules) or '-'}")
        return 0
    finally:
        engine.dispose()


def _cmd_add(args: argparse.Namespace) -> int:
    db_path = _require_db(args.home)
    if db_path is None:
        return 1
    actions = tuple(args.action) if args.action else ("read_repo", "council_vote")
    try:
        profile = PersonaProfile(
            role_id=args.role_id.strip().lower(),
            short_prefix=args.prefix.strip().lower(),
            display_name=(args.display_name or args.role_id.replace("_", " ").title()).strip(),
            cosmic_scale=CosmicScale(args.scale),
            mission=(args.mission or "").strip(),
            allowed_actions=actions,
            allowed_task_types=tuple(args.task_type or ()),
            suggested_skills=tuple(args.skill or ()),
            default_llm_chain=tuple(args.llm or ("local-llama",)),
            max_tier=int(args.max_tier),
            council_seat=args.council_seat,
        )
    except ValueError as exc:
        print(f"Error: {exc}")
        return 1
    engine = init_database(db_path)
    try:
        with create_session_factory(engine)() as session:
            PersonaProfileRepository(session).upsert(profile)
            session.commit()
        PersonaProfileCache.invalidate()
        print(f"Saved persona profile '{profile.role_id}'.")
        return 0
    finally:
        engine.dispose()


def _cmd_remove(args: argparse.Namespace) -> int:
    db_path = _require_db(args.home)
    if db_path is None:
        return 1
    engine = init_database(db_path)
    try:
        with create_session_factory(engine)() as session:
            deleted = PersonaProfileRepository(session).delete(args.role_id)
            if not deleted:
                print(f"Error: unknown persona profile '{args.role_id}'.")
                return 1
            session.commit()
        PersonaProfileCache.invalidate()
        print(f"Removed persona profile '{args.role_id}'.")
        return 0
    finally:
        engine.dispose()


def _cmd_skills(args: argparse.Namespace) -> int:
    paths = resolve_agentdev_home(home_override=args.home)
    project_root: Path | None = None
    if args.project:
        if not paths.db_path.is_file():
            print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
            return 1
        engine = init_database(paths.db_path)
        try:
            with create_session_factory(engine)() as session:
                proj = ProjectRepository(session).get_by_slug(args.project)
                if proj is None:
                    print(f"Error: unknown project slug '{args.project}'.")
                    return 1
                project_root = Path(proj.local_path)
        finally:
            engine.dispose()
    skills = SkillLoader(global_skills_dir=paths.home_dir / "skills").discover(
        project_root=project_root,
        include_shadowed=bool(args.all_origins),
    )
    for s in skills:
        chain = " -> ".join(s.override_llm_chain) if s.override_llm_chain else "-"
        print(f"[{s.source}] {s.skill_id} | max_tier=T{s.recommended_max_tier} | chain={chain}")
    return 0


def _cmd_recommend(args: argparse.Namespace) -> int:
    db_path = _require_db(args.home)
    if db_path is None:
        return 1
    paths = resolve_agentdev_home(home_override=args.home)
    llm = (
        LlamaServerClient(base_url=args.base_url, model=args.model)
        if args.with_llm
        else None
    )
    engine = init_database(db_path)
    try:
        with create_session_factory(engine)() as session:
            try:
                rec = PersonaAdvisorService().recommend(
                    session,
                    args.role,
                    project_slug=args.project,
                    global_skills_dir=paths.home_dir / "skills",
                    llm_client=llm,
                    cloud_sanitize=bool(args.cloud),
                )
            except ValueError as exc:
                print(f"Error: {exc}")
                return 1
        print(f"Role: {rec.role_id} | effective_max_tier=T{rec.effective_max_tier}")
        print(f"Chain: {' -> '.join(rec.recommended_llm_chain) or '(none within cap)'}")
        print(f"Rationale: {rec.rationale}")
        if rec.draft_skill_markdown:
            print("\n--- Draft SKILL.md ---\n" + rec.draft_skill_markdown)
        return 0
    finally:
        engine.dispose()


def cmd_persona(args: argparse.Namespace) -> int:
    """Dispatch `agentdev persona` subcommands."""
    if args.persona_command == "presets":
        return _cmd_presets()
    if args.persona_command == "seed":
        return _cmd_seed(args)
    if args.persona_command == "list":
        return _cmd_list(args)
    if args.persona_command == "show":
        return _cmd_show(args)
    if args.persona_command == "add":
        return _cmd_add(args)
    if args.persona_command == "remove":
        return _cmd_remove(args)
    if args.persona_command == "skills":
        return _cmd_skills(args)
    if args.persona_command == "recommend":
        return _cmd_recommend(args)
    return 1

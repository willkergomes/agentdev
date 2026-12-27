"""Streamlit tab for managing worker roles, portable `SKILL.md`, and advisor hints."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from agentdev.application.persona_advisor import PersonaAdvisorService
from agentdev.domain.cosmic_names import CosmicScale
from agentdev.domain.personas import (
    VALID_ROLE_ACTIONS,
    PersonaProfile,
    list_persona_preset_ids,
)
from agentdev.infrastructure.db.engine import run_with_sqlite_retry
from agentdev.infrastructure.db.repositories_personas import (
    PersonaProfileCache,
    PersonaProfileRepository,
)
from agentdev.infrastructure.skills import SkillLoader
from agentdev.ui.loading import button_disabled, ui_loading_guard
from agentdev.ui.queries import load_portfolio_snapshot


def render_personas_tab(
    st: Any,
    factory: sessionmaker[Session],
    global_skills_dir: Path,
) -> None:
    """Render the `Team & Personas` control panel (placed outside auto-refresh fragments)."""
    if fb := st.session_state.pop("personas_feedback", None):
        st.success(fb)

    st.caption(
        "Roles are stored in SQLite (`persona_profiles`). `SKILL.md` files are resolved read-only "
        "(`project > global > builtin`) with zero copying and explicit origin badges."
    )

    with st.container(border=True):
        st.markdown("**Built-In Role Presets**")
        s1, s2 = st.columns([2.5, 1.5])
        replace_existing = s1.checkbox("Replace existing roles", value=False, key="persona_replace")
        if s2.button(
            "Seed Role Presets",
            type="primary",
            disabled=button_disabled(st),
            use_container_width=True,
            key="persona_seed_btn",
        ):
            with ui_loading_guard(st, "Seeding built-in role presets..."):

                def _seed() -> int:
                    with factory() as session:
                        rows = PersonaProfileRepository(session).seed_builtin_presets(
                            replace_existing=bool(replace_existing)
                        )
                        session.commit()
                    PersonaProfileCache.invalidate()
                    return len(rows)

                count = run_with_sqlite_retry(_seed)
                st.session_state["personas_feedback"] = f"Seeded {count} persona profile(s)."
            st.rerun()

    with factory() as session:
        profiles = list(PersonaProfileCache.get_profiles(session))
        projects = load_portfolio_snapshot(session)

    if profiles:
        rows = [
            {
                "role_id": p.role_id,
                "prefix": p.short_prefix,
                "cosmic_scale": p.cosmic_scale.value,
                "max_tier": f"T{p.max_tier}",
                "council_seat": p.council_seat or "-",
                "llm_chain": " -> ".join(p.default_llm_chain) or "-",
                "skills": ", ".join(p.suggested_skills) or "-",
                "allowed_actions": ", ".join(p.allowed_actions),
            }
            for p in profiles
        ]
        st.dataframe(rows, use_container_width=True, hide_index=True)

        role_ids = [p.role_id for p in profiles]
        d1, d2 = st.columns([3, 1.5])
        sel_del = d1.selectbox(
            "Role to delete",
            role_ids,
            key="persona_delete_id",
            label_visibility="collapsed",
        )
        if d2.button(
            "Delete Role",
            disabled=button_disabled(st),
            use_container_width=True,
            key="persona_delete_btn",
        ):
            with ui_loading_guard(st, f"Deleting role '{sel_del}'..."):

                def _del() -> None:
                    with factory() as session:
                        PersonaProfileRepository(session).delete(sel_del)
                        session.commit()
                    PersonaProfileCache.invalidate()

                run_with_sqlite_retry(_del)
                st.session_state["personas_feedback"] = f"Deleted role `{sel_del}`."
            st.rerun()
    else:
        st.info("No persona profiles configured yet. Click **Seed Role Presets** above.")

    with st.container(border=True):
        st.markdown("**Advisor — Recommend Skills & LLM Ladder**")
        proj_slugs = ["(none)", *(p.slug for p in projects)]
        role_opts = [p.role_id for p in profiles] or list(list_persona_preset_ids())
        a1, a2, a3 = st.columns([2, 2, 1.5])
        adv_role = a1.selectbox("Role", role_opts, key="persona_adv_role")
        adv_proj = a2.selectbox("Project", proj_slugs, key="persona_adv_proj")
        if a3.button(
            "Recommend",
            disabled=button_disabled(st),
            use_container_width=True,
            key="persona_adv_btn",
        ):
            with ui_loading_guard(st, f"Analyzing role '{adv_role}'..."):
                with factory() as session:
                    rec = PersonaAdvisorService().recommend(
                        session,
                        adv_role,
                        project_slug=None if adv_proj == "(none)" else adv_proj,
                        global_skills_dir=global_skills_dir,
                    )
                st.session_state["personas_advisor_msg"] = rec.rationale
            st.rerun()
        if adv_msg := st.session_state.get("personas_advisor_msg"):
            st.info(adv_msg)

    with st.expander("Discovered SKILL.md Catalog (Read-Only Precedence)"):
        proj_by_slug = {p.slug: Path(p.local_path) for p in projects}
        sk_proj = st.selectbox(
            "Scope Project",
            ["(global + builtin only)", *proj_by_slug.keys()],
            key="persona_skill_proj",
        )
        proj_root = proj_by_slug.get(sk_proj)
        skills = SkillLoader(global_skills_dir=global_skills_dir).discover(project_root=proj_root)
        skill_rows = [
            {
                "skill_id": s.skill_id,
                "origin": f"[{s.source}]",
                "max_tier": f"T{s.recommended_max_tier}",
                "override_llm_chain": " -> ".join(s.override_llm_chain) or "-",
                "source_path": s.source_path,
            }
            for s in skills
        ]
        st.dataframe(skill_rows, use_container_width=True, hide_index=True)

    with st.expander("Add or Update Role / Persona"), st.form("persona_profile_form"):
        c1, c2, c3, c4 = st.columns(4)
        role_id = c1.text_input("Role ID", placeholder="security_lead")
        prefix = c2.text_input("Cosmic Prefix", placeholder="sec")
        scale = c3.selectbox("Cosmic Scale", [s.value for s in CosmicScale], index=2)
        max_tier = int(c4.selectbox("Max Tier", [0, 1, 2, 3], index=2))
        display_name = st.text_input("Display Name", placeholder="Security Lead")
        mission = st.text_input("Mission", placeholder="Audit secrets, safety gates, and PR risks.")
        skills_raw = st.text_input(
            "Suggested Skills (comma-separated)",
            placeholder="qa-gate-audit",
        )
        chain_raw = st.text_input(
            "LLM Priority Chain (comma-separated)",
            placeholder="local-llama, gemini-t2-lite",
        )
        actions_sel = st.multiselect(
            "Allowed Actions (Least-Privilege)",
            list(VALID_ROLE_ACTIONS),
            default=["read_repo", "council_vote"],
        )
        if st.form_submit_button("Save Role", type="primary", disabled=button_disabled(st)):
            try:
                profile = PersonaProfile(
                    role_id=role_id.strip().lower(),
                    short_prefix=prefix.strip().lower(),
                    display_name=(display_name or role_id).strip(),
                    cosmic_scale=CosmicScale(scale),
                    mission=mission.strip(),
                    allowed_actions=tuple(actions_sel),
                    allowed_task_types=("context",),
                    suggested_skills=tuple(s.strip() for s in skills_raw.split(",") if s.strip()),
                    default_llm_chain=tuple(c.strip() for c in chain_raw.split(",") if c.strip()),
                    max_tier=max_tier,
                )
            except ValueError as exc:
                st.error(str(exc))
            else:
                with ui_loading_guard(st, f"Saving role '{profile.role_id}'..."):

                    def _save() -> None:
                        with factory() as session:
                            PersonaProfileRepository(session).upsert(profile)
                            session.commit()
                        PersonaProfileCache.invalidate()

                    run_with_sqlite_retry(_save)
                    st.session_state["personas_feedback"] = f"Saved role `{profile.role_id}`."
                st.rerun()

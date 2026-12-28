"""Streamlit tab for managing per-tier LLM provider stacks (`llm_profiles`)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from agentdev.application.gpu_lease import GpuLeaseService
from agentdev.domain.llm_stacks import (
    VALID_LLM_PROVIDERS,
    LlmProfileSpec,
    list_llm_preset_names,
)
from agentdev.domain.models import TierLevel
from agentdev.domain.runtime import (
    DEFAULT_HARDWARE_PRESET,
    LocalRuntimeSpec,
    get_hardware_preset,
    list_hardware_preset_ids,
)
from agentdev.infrastructure.db.engine import run_with_sqlite_retry
from agentdev.infrastructure.db.repositories_llm import LlmProfileCache, LlmProfileRepository
from agentdev.infrastructure.llm.cloudflare_gateway import (
    CloudflareGatewayConfig,
    cf_gateway_mode_label,
    resolve_cloudflare_gateway_config,
    resolve_effective_base_url,
)
from agentdev.infrastructure.llm.hardware_probe import probe_host_hardware
from agentdev.infrastructure.llm.provider_factory import resolve_profile_key_status
from agentdev.ui.loading import button_disabled, ui_loading_guard


def _key_status(spec: LlmProfileSpec) -> str:
    if spec.provider == "llama_server" or not spec.api_key_env.strip():
        return "NO_KEY_NEEDED"
    has_key, _ = resolve_profile_key_status(spec)
    return "SET" if has_key else "MISSING_KEY"


def _routing_label(spec: LlmProfileSpec, cf_cfg: CloudflareGatewayConfig | None) -> str:
    if spec.provider == "llama_server":
        return "Local"
    try:
        _, via_cf = resolve_effective_base_url(spec, cf_cfg)
    except ValueError:
        return "Direct"
    return "CF Gateway" if via_cf else "Direct"


def render_llm_profiles_tab(st: Any, factory: sessionmaker[Session]) -> None:
    """Render the LLM Tiers & Providers control panel (placed outside auto-refresh fragments)."""
    if fb := st.session_state.pop("llm_profiles_feedback", None):
        st.success(fb)
    if err := st.session_state.pop("llm_profiles_error", None):
        st.error(err)

    cf_cfg: CloudflareGatewayConfig | None = None
    cf_err: str | None = None
    try:
        cf_cfg = resolve_cloudflare_gateway_config()
    except ValueError as exc:
        cf_err = str(exc)

    if cf_err:
        st.error(f"Cloudflare AI Gateway: {cf_err}")
    elif cf_cfg is not None:
        auth_label = "SET" if cf_cfg.token else "OFF"
        mode_label = cf_gateway_mode_label(cf_cfg)
        st.info(
            f"Cloudflare AI Gateway: **ACTIVE** "
            f"(`{cf_cfg.account_id}/{cf_cfg.gateway_name}` · Auth: `{auth_label}` · "
            f"`mode={mode_label}`)"
        )
    else:
        st.caption(
            "Cloudflare AI Gateway: **DIRECT** "
            "(set `CF_AI_GATEWAY_ACCOUNT_ID` and `CF_AI_GATEWAY_NAME` to enable)"
        )

    st.caption(
        "Profiles are stored in SQLite (`llm_profiles`) with an auto-invalidated RAM cache. "
        "Only environment variable names (`api_key_env`) are stored — never raw API keys."
    )

    presets = list(list_llm_preset_names())
    with st.container(border=True):
        st.markdown("**Quick Stack Preset**")
        p1, p2, p3 = st.columns([2.5, 1.5, 1.5])
        sel_preset = p1.selectbox(
            "Preset",
            presets,
            key="llm_preset_select",
            label_visibility="collapsed",
        )
        replace_existing = p2.checkbox("Replace existing", value=True, key="llm_preset_replace")
        if p3.button(
            "Apply Preset",
            type="primary",
            disabled=button_disabled(st),
            width="stretch",
            key="llm_apply_preset_btn",
        ):
            with ui_loading_guard(st, f"Applying LLM preset '{sel_preset}'..."):

                def _apply() -> int:
                    with factory() as session:
                        specs = LlmProfileRepository(session).apply_preset(
                            sel_preset,
                            replace_existing=bool(replace_existing),
                        )
                        session.commit()
                    LlmProfileCache.invalidate()
                    return len(specs)

                count = run_with_sqlite_retry(_apply)
                st.session_state["llm_profiles_feedback"] = (
                    f"Applied preset `{sel_preset}` ({count} profile(s) active in SQLite)."
                )
            st.rerun()

    with factory() as session:
        profiles = list(LlmProfileCache.get_profiles(session))

    if profiles:
        rows = [
            {
                "tier": f"T{int(s.tier)}",
                "priority": s.priority,
                "profile_id": s.profile_id,
                "provider": s.provider,
                "model": s.model,
                "context_window": s.context_window,
                "vram_mb": s.vram_estimate_mb,
                "vision": s.requires_vision,
                "api_key_env": s.api_key_env or "-",
                "key_status": _key_status(s),
                "routing": _routing_label(s, cf_cfg),
                "enabled": s.enabled,
            }
            for s in profiles
        ]
        st.dataframe(rows, width="stretch", hide_index=True)

        profile_ids = [s.profile_id for s in profiles]
        by_id = {s.profile_id: s for s in profiles}
        a1, a2, a3 = st.columns([2.5, 1.5, 1.5])
        sel_id = a1.selectbox(
            "Selected Profile",
            profile_ids,
            key="llm_action_profile_id",
            label_visibility="collapsed",
        )
        if a2.button(
            "Toggle Enabled",
            disabled=button_disabled(st),
            width="stretch",
            key="llm_toggle_btn",
        ):
            target = by_id[sel_id]
            updated = replace(target, enabled=not target.enabled)
            with ui_loading_guard(st, f"Updating '{sel_id}'..."):

                def _toggle() -> None:
                    with factory() as session:
                        LlmProfileRepository(session).upsert(updated)
                        session.commit()
                    LlmProfileCache.invalidate()

                run_with_sqlite_retry(_toggle)
                state = "enabled" if updated.enabled else "disabled"
                st.session_state["llm_profiles_feedback"] = f"Profile `{sel_id}` is now {state}."
            st.rerun()

        if a3.button(
            "Delete Profile",
            disabled=button_disabled(st),
            width="stretch",
            key="llm_delete_btn",
        ):
            with ui_loading_guard(st, f"Deleting '{sel_id}'..."):

                def _delete() -> None:
                    with factory() as session:
                        LlmProfileRepository(session).delete(sel_id)
                        session.commit()
                    LlmProfileCache.invalidate()

                run_with_sqlite_retry(_delete)
                st.session_state["llm_profiles_feedback"] = f"Deleted profile `{sel_id}`."
            st.rerun()
    else:
        st.info("No LLM profiles configured yet. Apply a preset above or add a custom profile.")

    lease_svc = GpuLeaseService(factory)
    active_leases = lease_svc.list_active()
    with st.container(border=True):
        st.markdown("**Active GPU leases**")
        if active_leases:
            st.dataframe(active_leases, width="stretch", hide_index=True)
            slot_opts = [str(item["slot"]) for item in active_leases]
            l1, l2, l3 = st.columns([2, 1.5, 1.5], vertical_alignment="bottom")
            sel_slot = l1.selectbox("Lease slot", slot_opts, key="llm_gpu_lease_slot")
            force_unlock = l2.checkbox("Force (ignore live PID)", value=False, key="llm_gpu_lease_force")  # noqa: E501
            if l3.button(
                "Unlock GPU lease",
                disabled=button_disabled(st),
                width="stretch",
                key="llm_gpu_lease_unlock_btn",
            ):
                with ui_loading_guard(st, f"Unlocking GPU slot '{sel_slot}'..."):
                    ok, msg = lease_svc.force_release(slot=sel_slot, force=bool(force_unlock))
                if ok:
                    st.session_state["llm_profiles_feedback"] = msg
                else:
                    st.session_state["llm_profiles_error"] = msg
                st.rerun()
        else:
            st.caption("No active GPU runtime leases.")

    with st.expander("Hardware Presets (`gpu-6gb` default)"):
        hw_rows = [
            {
                "preset_id": (
                    f"{p.preset_id} *"
                    if p.preset_id == DEFAULT_HARDWARE_PRESET
                    else p.preset_id
                ),
                "display_name": p.display_name,
                "usable_vram_mb": p.usable_vram_mb,
                "settle_s": p.vram_settle_seconds,
                "max_resident": p.max_resident_models,
                "parallel": p.parallel_slots,
                "kv_cache": p.kv_cache_type,
                "max_ctx": p.recommended_max_ctx,
            }
            for p in (get_hardware_preset(pid) for pid in list_hardware_preset_ids())
        ]
        st.dataframe(hw_rows, width="stretch", hide_index=True)
        if st.button(
            "Detect Host Hardware",
            disabled=button_disabled(st),
            key="llm_probe_hw_btn",
        ):
            st.session_state["llm_hw_probe_result"] = probe_host_hardware()
        if probe_rec := st.session_state.get("llm_hw_probe_result"):
            st.info(
                f"Detected: preset `{probe_rec.preset_id}` · "
                f"device `{probe_rec.recommended_device or 'CPU'}` · "
                f"VRAM `{probe_rec.total_vram_mb} MB` (`{probe_rec.usable_vram_mb} MB` usable) · "
                f"source `{probe_rec.source}`"
            )

    with st.expander("Add or Update LLM Profile"), st.form("llm_profile_form"):
        c1, c2, c3 = st.columns(3)
        profile_id = c1.text_input("Profile ID", placeholder="gemini-t2-lite")
        tier = int(c2.selectbox("Tier", [1, 2, 3], index=1))
        provider = c3.selectbox("Provider", list(VALID_LLM_PROVIDERS), index=1)

        d1, d2 = st.columns(2)
        model = d1.text_input("Model ID (free text)", placeholder="gemini-3.5-flash-lite")
        api_key_env = d2.text_input("API Key Env Var Name", placeholder="GEMINI_API_KEY")

        base_url = st.text_input(
            "Base URL (optional override)",
            placeholder="http://127.0.0.1:8080/v1 or https://openrouter.ai/api/v1",
        )
        e1, e2, e3, e4 = st.columns(4)
        ctx = int(e1.number_input("Context Window", min_value=512, value=1_000_000, step=1024))
        rpm = int(e2.number_input("RPM Limit (0=none)", min_value=0, value=0, step=1))
        rpd = int(e3.number_input("RPD Limit (0=none)", min_value=0, value=0, step=10))
        priority = int(e4.number_input("Priority", min_value=0, value=10, step=5))

        f1, f2, f3 = st.columns(3)
        vram_estimate_mb = int(
            f1.number_input("VRAM Estimate (MB)", min_value=0, value=0, step=128)
        )
        default_temperature = float(
            f2.number_input(
                "Default Temperature", min_value=0.0, max_value=2.0, value=0.1, step=0.05
            )
        )
        requires_vision = f3.checkbox("Requires Vision (VLM)", value=False)

        g1, g2, g3 = st.columns(3)
        model_path = g1.text_input(
            "Local GGUF Model Path (optional)", placeholder="models/qwen2.5-coder.gguf"
        )
        mmproj_path = g2.text_input(
            "Vision mmproj Path (optional)", placeholder="models/mmproj.gguf"
        )
        draft_model_path = g3.text_input(
            "Draft Model Path (optional)", placeholder="models/draft.gguf"
        )
        h1, h2, h3 = st.columns(3)
        device = h1.text_input("Device (`--device`, optional)", placeholder="Vulkan0 or CUDA0")
        hf_repo = h2.text_input(
            "HF Repo (`-hf`, optional)", placeholder="unsloth/Qwen3.5-4B-GGUF:UD-Q4_K_XL"
        )
        alias = h3.text_input("Alias (`--alias`, optional)", placeholder="qwen3.5-4b")
        enabled = st.checkbox("Enabled", value=True)

        if st.form_submit_button("Save Profile", type="primary", disabled=button_disabled(st)):
            try:
                has_rt = any(
                    val.strip()
                    for val in (model_path, mmproj_path, draft_model_path, device, hf_repo, alias)
                )
                rt_spec = (
                    LocalRuntimeSpec(
                        model_path=model_path.strip(),
                        mmproj_path=mmproj_path.strip(),
                        draft_model_path=draft_model_path.strip(),
                        device=device.strip(),
                        hf_repo=hf_repo.strip(),
                        alias=alias.strip(),
                    )
                    if has_rt
                    else None
                )
                spec = LlmProfileSpec(
                    profile_id=profile_id.strip(),
                    tier=TierLevel(tier),
                    provider=provider,
                    model=model.strip(),
                    base_url=base_url.strip(),
                    api_key_env=api_key_env.strip(),
                    context_window=ctx,
                    rpm_limit=rpm,
                    rpd_limit=rpd,
                    priority=priority,
                    enabled=enabled,
                    requires_vision=bool(requires_vision),
                    vram_estimate_mb=vram_estimate_mb,
                    default_temperature=default_temperature,
                    local_runtime=rt_spec,
                )
            except ValueError as exc:
                st.error(str(exc))
            else:
                with ui_loading_guard(st, f"Saving profile '{spec.profile_id}'..."):

                    def _save() -> None:
                        with factory() as session:
                            LlmProfileRepository(session).upsert(spec)
                            session.commit()
                        LlmProfileCache.invalidate()

                    run_with_sqlite_retry(_save)
                    st.session_state["llm_profiles_feedback"] = (
                        f"Saved profile `{spec.profile_id}` (`T{int(spec.tier)}` · `{spec.model}`)."
                    )
                st.rerun()

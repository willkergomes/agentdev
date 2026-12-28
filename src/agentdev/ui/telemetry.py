"""Zero-Streamlit live LLM/GPU/slots telemetry reader for the Control Plane sidebar."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentdev.domain.runtime import DEFAULT_HARDWARE_PRESET, resolve_runtime_settings
from agentdev.infrastructure.db.models import LlmCallORM, LlmProfileORM, WorkerORM
from agentdev.infrastructure.llm import DEFAULT_LLAMA_BASE_URL, LlamaServerClient


@dataclass(frozen=True)
class SidebarLlmTelemetry:
    """Combined live `llama-server` slot metrics and historical SQLite KV-cache stats."""

    online: bool
    base_url: str
    model: str
    n_ctx: int
    busy_slots: int
    total_slots: int
    live_kv_cache_tokens: int
    live_tps: float | None
    total_cached_tokens_db: int
    avg_tps_db: float | None
    runtime_state: str = "EXTERNAL"
    resident_profile_id: str | None = None
    hw_preset_id: str = DEFAULT_HARDWARE_PRESET
    vram_used_mb: int = 0
    vram_budget_mb: int = 5_600
    swaps_avoided: int = 0


def _count_swaps_avoided(session: Session) -> int:
    tier1_models = session.scalars(
        select(LlmCallORM.model).where(LlmCallORM.tier == 1).order_by(LlmCallORM.id.asc())
    ).all()
    swaps_avoided = 0
    prev_model: str | None = None
    for model_name in tier1_models:
        if prev_model is not None and model_name == prev_model:
            swaps_avoided += 1
        prev_model = model_name
    return swaps_avoided


def load_sidebar_llm_telemetry(
    session: Session,
    *,
    base_url: str = DEFAULT_LLAMA_BASE_URL,
    llm_client: LlamaServerClient | None = None,
    env: Mapping[str, str] | None = None,
) -> SidebarLlmTelemetry:
    """Aggregate DB KV-cache/runtime stats and query live `/props` + `/slots` safely."""
    total_cached = int(session.scalar(select(func.sum(LlmCallORM.cached_input_tokens))) or 0)
    raw_avg_tps = session.scalar(select(func.avg(LlmCallORM.tokens_per_sec)))
    avg_tps_db = round(float(raw_avg_tps), 2) if raw_avg_tps is not None else None

    latest_worker = session.scalar(
        select(WorkerORM).order_by(WorkerORM.last_heartbeat_at.desc()).limit(1)
    )
    runtime_state = (
        (latest_worker.runtime_state or "EXTERNAL")
        if latest_worker is not None
        else "EXTERNAL"
    )
    resident_profile_id = (
        latest_worker.active_model_profile_id if latest_worker is not None else None
    )
    vram_used_mb = 0
    if resident_profile_id:
        profile_row = session.scalar(
            select(LlmProfileORM)
            .where(LlmProfileORM.profile_id == resident_profile_id)
            .limit(1)
        )
        if profile_row is not None:
            vram_used_mb = int(profile_row.vram_estimate_mb or 0)

    rt_settings = resolve_runtime_settings(env=env)
    swaps_avoided = _count_swaps_avoided(session)

    client = llm_client or LlamaServerClient(base_url=base_url)
    live = client.get_live_telemetry(timeout_seconds=1.5)
    return SidebarLlmTelemetry(
        online=live.online,
        base_url=base_url,
        model=live.model or client.model,
        n_ctx=live.n_ctx,
        busy_slots=live.busy_slots,
        total_slots=live.total_slots,
        live_kv_cache_tokens=live.kv_cached_tokens,
        live_tps=live.tokens_per_sec,
        total_cached_tokens_db=total_cached,
        avg_tps_db=avg_tps_db,
        runtime_state=runtime_state,
        resident_profile_id=resident_profile_id,
        hw_preset_id=rt_settings.hw_preset_id,
        vram_used_mb=vram_used_mb,
        vram_budget_mb=rt_settings.usable_vram_mb,
        swaps_avoided=swaps_avoided,
    )

"""Zero-Streamlit live LLM/GPU/slots telemetry reader for the Control Plane sidebar."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentdev.infrastructure.db.models import LlmCallORM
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


def load_sidebar_llm_telemetry(
    session: Session,
    *,
    base_url: str = DEFAULT_LLAMA_BASE_URL,
    llm_client: LlamaServerClient | None = None,
) -> SidebarLlmTelemetry:
    """Aggregate DB KV-cache stats and query live `/props` + `/slots` telemetry safely."""
    total_cached = int(session.scalar(select(func.sum(LlmCallORM.cached_input_tokens))) or 0)
    raw_avg_tps = session.scalar(select(func.avg(LlmCallORM.tokens_per_sec)))
    avg_tps_db = round(float(raw_avg_tps), 2) if raw_avg_tps is not None else None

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
    )

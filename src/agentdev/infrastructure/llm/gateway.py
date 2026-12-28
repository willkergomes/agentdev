"""Thin domain adapter over `agentkit.budget.TieredBudgetRouter` with cloud safety gate."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from agentkit.budget import (
    AccountProfile,
    CallSpec,
    CircuitBreakerConfig,
    ErrorKind,
    LLMProvider,
    MediaItem,
    RouterConfig,
    RoutingAction,
    SanitizationDecision,
    SQLiteQuotaLedger,
    TieredBudgetRouter,
    TierLaneConfig,
)

from agentdev.domain.escalation import compute_baseline_cloud_cost_micro_usd
from agentdev.domain.models import FailureCategory, TierLevel

from .safety import sanitize_for_cloud

_CLOUD_TIERS = frozenset({TierLevel.CLOUD_FREE, TierLevel.FRONTIER})
_FAILOVER_ERROR_KINDS = (
    ErrorKind.PROVIDER_5XX,
    ErrorKind.TRANSIENT_RATE_LIMIT,
    ErrorKind.NETWORK,
    ErrorKind.FATAL_QUOTA_DAILY,
    ErrorKind.MODEL_NOT_FOUND,
)


@dataclass(frozen=True)
class TierProfileConfig:
    """Binds a single `agentkit` AccountProfile and LLMProvider to a `TierLevel`."""

    tier: TierLevel
    profile: AccountProfile
    provider: LLMProvider


@dataclass(frozen=True)
class GatewayCallResult:
    """Normalized invocation result with integer `micro_usd` FinOps telemetry."""

    ok: bool
    tier: TierLevel
    profile_id: str
    model: str
    text: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    actual_cost_micro_usd: int = 0
    baseline_cloud_cost_micro_usd: int = 0
    cloud_tokens_saved: int = 0
    redactions_count: int = 0
    latency_ms: int = 0
    failure_category: FailureCategory | None = None
    error: str | None = None


class _CloudPromptSanitizer:
    """Adapts `agentkit.safety.sanitize_for_cloud` to `TieredBudgetRouter`'s `PromptSanitizer`."""

    def sanitize(
        self,
        text: str,
        *,
        tier: str,
        external_untrusted: bool = False,
    ) -> SanitizationDecision:
        del tier
        res = sanitize_for_cloud(text, external_untrusted=external_untrusted)
        return SanitizationDecision(
            allowed=res.allowed,
            text=res.wrapped_text,
            redactions_count=res.redactions_count,
            rejection_reason=res.rejection_reason,
        )


def _map_error_kind(kind: ErrorKind) -> FailureCategory:
    if kind in (ErrorKind.NETWORK, ErrorKind.PROVIDER_5XX, ErrorKind.TRANSIENT_RATE_LIMIT):
        return FailureCategory.INFRA_TRANSIENT
    if kind in (
        ErrorKind.FATAL_QUOTA_DAILY,
        ErrorKind.FATAL_SPEND_CAP,
        ErrorKind.AUTH_ERROR,
        ErrorKind.MODEL_NOT_FOUND,
    ):
        return FailureCategory.INFRA_FATAL
    return FailureCategory.CAPACITY_REASONING


class TieredModelGateway:
    """Routes LLM calls strictly within a requested `TierLevel` via `TieredBudgetRouter`."""

    def __init__(
        self,
        ledger_path: Path,
        configs: Sequence[TierProfileConfig],
        *,
        baseline_input_per_1m_usd: float = 3.0,
        baseline_output_per_1m_usd: float = 15.0,
    ) -> None:
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        self._ledger = SQLiteQuotaLedger(str(ledger_path))
        self._baseline_in = baseline_input_per_1m_usd
        self._baseline_out = baseline_output_per_1m_usd
        lanes = [
            TierLaneConfig(
                tier=cfg.tier.name,
                profile=cfg.profile,
                provider=cfg.provider,
                require_sanitizer=cfg.tier in _CLOUD_TIERS,
                router_config=RouterConfig(
                    reservation_ttl_sec=300.0 if cfg.tier == TierLevel.LOCAL else 120.0
                ),
            )
            for cfg in configs
        ]
        self._tier_profile_counts: dict[str, int] = {}
        for cfg in configs:
            key = cfg.tier.name
            self._tier_profile_counts[key] = self._tier_profile_counts.get(key, 0) + 1
        self._router: TieredBudgetRouter | None = (
            TieredBudgetRouter(self._ledger, lanes, sanitizer=_CloudPromptSanitizer())
            if lanes
            else None
        )
        if self._router is not None:
            for tier_name, count in self._tier_profile_counts.items():
                if count > 1 and (tr := self._router.router_for(tier_name)) is not None:
                    tr.circuit_breaker.config = CircuitBreakerConfig(
                        failure_threshold=1, transient_failure_threshold=1
                    )

    def close(self) -> None:
        """Close the underlying SQLite quota ledger cleanly."""
        self._ledger.close()

    def invoke(
        self,
        *,
        tier: TierLevel,
        system_prompt: str,
        user_prompt: str,
        task_type: str = "code",
        max_tokens: int = 1536,
        external_untrusted: bool = False,
        media: Sequence[MediaItem] = (),
        requires_vision: bool = False,
    ) -> GatewayCallResult:
        """Invoke a model strictly inside `tier`, enforcing cloud redaction before routing."""
        if self._router is None or self._router.router_for(tier.name) is None:
            return GatewayCallResult(
                ok=False,
                tier=tier,
                profile_id="",
                model="",
                failure_category=FailureCategory.INFRA_FATAL,
                error=f"No profiles configured for tier {tier.name}.",
            )

        spec = CallSpec(
            task_type=task_type, system_text=system_prompt, prompt_text=user_prompt,
            media_items=tuple(media), requires_vision=requires_vision,
            expected_output_tokens=max_tokens, metadata={"max_tokens": max_tokens},
        )
        max_attempts = max(1, self._tier_profile_counts.get(tier.name, 1))
        attempted: set[str] = set()
        res = self._router.invoke(tier.name, spec, external_untrusted=external_untrusted)
        last_err_res = res if (not res.ok and res.error is not None) else None
        for _ in range(max_attempts - 1):
            if res.ok or res.error is None or res.profile_id in attempted:
                break
            if res.error.kind not in _FAILOVER_ERROR_KINDS:
                break
            attempted.add(res.profile_id)
            res = self._router.invoke(tier.name, spec, external_untrusted=external_untrusted)
            if not res.ok and res.error is not None:
                last_err_res = res
        if not res.ok and res.error is None and last_err_res is not None:
            res = last_err_res

        if not res.ok:
            if res.error is not None:
                failure = _map_error_kind(res.error.kind)
                err_msg = res.error.message
                prof_id = res.profile_id
            elif res.action == RoutingAction.WAIT:
                failure = FailureCategory.INFRA_TRANSIENT
                err_msg = res.rejection_reason or "wait"
                prof_id = res.profile_id
            elif res.decision is None:
                failure = FailureCategory.SAFETY_BLOCKED
                err_msg = f"Cloud safety gate rejected prompt: {res.rejection_reason}"
                prof_id = "safety-gate"
            else:
                reasons = " ".join(r for _, r in res.decision.rejected_profiles)
                is_ctx = "context_window_exceeded" in reasons
                failure = (
                    FailureCategory.CAPACITY_SCOPE if is_ctx else FailureCategory.INFRA_FATAL
                )
                err_msg = f"{res.rejection_reason} ({reasons})".strip()
                prof_id = res.profile_id
            return GatewayCallResult(
                ok=False, tier=tier, profile_id=prof_id, model=res.model,
                redactions_count=res.redactions_count, failure_category=failure, error=err_msg,
            )

        usage = res.usage
        assert usage is not None
        in_tok = usage.input_tokens + usage.cached_input_tokens
        out_tok = usage.output_tokens + usage.thinking_tokens
        actual_micro = round(usage.cost_usd * 1_000_000)
        baseline_micro = compute_baseline_cloud_cost_micro_usd(
            in_tok,
            out_tok,
            input_per_1m_usd=self._baseline_in,
            output_per_1m_usd=self._baseline_out,
        )
        saved = (in_tok + out_tok) if tier == TierLevel.LOCAL else 0

        return GatewayCallResult(
            ok=True, tier=tier, profile_id=res.profile_id, model=res.model, text=res.text,
            input_tokens=in_tok, output_tokens=out_tok, actual_cost_micro_usd=actual_micro,
            baseline_cloud_cost_micro_usd=baseline_micro, cloud_tokens_saved=saved,
            redactions_count=res.redactions_count, latency_ms=usage.latency_ms,
        )

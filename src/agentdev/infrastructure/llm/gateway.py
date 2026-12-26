"""Per-tier `agentkit.budget` gateway with strict tier isolation and cloud safety gate."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from agentdev._vendor.agentkit.budget import (
    AccountProfile,
    BudgetRouter,
    CallSpec,
    ErrorKind,
    LLMProvider,
    ProviderCallError,
    RouterConfig,
    RoutingAction,
    SQLiteQuotaLedger,
)
from agentdev.domain.escalation import compute_baseline_cloud_cost_micro_usd
from agentdev.domain.models import FailureCategory, TierLevel

from .safety import sanitize_for_cloud

_CLOUD_TIERS = frozenset({TierLevel.CLOUD_FREE, TierLevel.FRONTIER})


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
    """Routes LLM calls strictly within a requested `TierLevel` using `agentkit.budget`."""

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
        self._providers: dict[str, LLMProvider] = {}
        self._routers: dict[TierLevel, BudgetRouter] = {}

        profiles_by_tier: dict[TierLevel, list[AccountProfile]] = {}
        for cfg in configs:
            self._providers[cfg.profile.profile_id] = cfg.provider
            profiles_by_tier.setdefault(cfg.tier, []).append(cfg.profile)

        for tier, tier_profiles in profiles_by_tier.items():
            ttl = 300.0 if tier == TierLevel.LOCAL else 120.0
            self._routers[tier] = BudgetRouter(
                tier_profiles,
                self._ledger,
                config=RouterConfig(reservation_ttl_sec=ttl),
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
    ) -> GatewayCallResult:
        """Invoke a model strictly inside `tier`, enforcing cloud redaction before routing."""
        redactions_count = 0
        eff_user = user_prompt

        if tier in _CLOUD_TIERS:
            sanitized = sanitize_for_cloud(user_prompt, external_untrusted=external_untrusted)
            if not sanitized.allowed:
                return GatewayCallResult(
                    ok=False,
                    tier=tier,
                    profile_id="safety-gate",
                    model="",
                    failure_category=FailureCategory.SAFETY_BLOCKED,
                    error=f"Cloud safety gate rejected prompt: {sanitized.rejection_reason}",
                )
            eff_user = sanitized.wrapped_text
            redactions_count = sanitized.redactions_count

        router = self._routers.get(tier)
        if router is None:
            return GatewayCallResult(
                ok=False,
                tier=tier,
                profile_id="",
                model="",
                redactions_count=redactions_count,
                failure_category=FailureCategory.INFRA_FATAL,
                error=f"No profiles configured for tier {tier.name}.",
            )

        spec = CallSpec(
            task_type=task_type,
            system_text=system_prompt,
            prompt_text=eff_user,
            expected_output_tokens=max_tokens,
            metadata={"max_tokens": max_tokens},
        )
        decision = router.plan_call(spec)

        if decision.action == RoutingAction.WAIT:
            return GatewayCallResult(
                ok=False,
                tier=tier,
                profile_id=decision.profile.profile_id if decision.profile else "",
                model=decision.profile.model if decision.profile else "",
                redactions_count=redactions_count,
                failure_category=FailureCategory.INFRA_TRANSIENT,
                error=decision.reason,
            )

        if decision.action not in (
            RoutingAction.ALLOW,
            RoutingAction.FALLBACK,
            RoutingAction.DOWNGRADE,
        ):
            reasons = " ".join(r for _, r in decision.rejected_profiles)
            is_ctx = "context_window_exceeded" in reasons
            return GatewayCallResult(
                ok=False,
                tier=tier,
                profile_id="",
                model="",
                redactions_count=redactions_count,
                failure_category=(
                    FailureCategory.CAPACITY_SCOPE if is_ctx else FailureCategory.INFRA_FATAL
                ),
                error=f"{decision.reason} ({reasons})".strip(),
            )

        profile = decision.profile
        assert profile is not None
        estimate = decision.estimate
        assert estimate is not None
        provider = self._providers[profile.profile_id]

        try:
            resp = provider.invoke(profile, spec)
        except ProviderCallError as exc:
            router.record_error(
                profile.profile_id,
                exc.error,
                reservation_id=decision.reservation_id,
            )
            return GatewayCallResult(
                ok=False,
                tier=tier,
                profile_id=profile.profile_id,
                model=profile.model,
                redactions_count=redactions_count,
                failure_category=_map_error_kind(exc.error.kind),
                error=exc.error.message,
            )

        router.record_outcome(
            profile.profile_id,
            spec,
            estimate,
            resp.usage,
            rate_limits=resp.rate_limits,
            reservation_id=decision.reservation_id,
            effective_thinking_level=decision.effective_thinking_level,
        )

        in_tok = resp.usage.input_tokens + resp.usage.cached_input_tokens
        out_tok = resp.usage.output_tokens + resp.usage.thinking_tokens
        actual_micro = round(resp.usage.cost_usd * 1_000_000)
        baseline_micro = compute_baseline_cloud_cost_micro_usd(
            in_tok,
            out_tok,
            input_per_1m_usd=self._baseline_in,
            output_per_1m_usd=self._baseline_out,
        )
        saved = (in_tok + out_tok) if tier == TierLevel.LOCAL else 0

        return GatewayCallResult(
            ok=True,
            tier=tier,
            profile_id=profile.profile_id,
            model=profile.model,
            text=resp.text,
            input_tokens=in_tok,
            output_tokens=out_tok,
            actual_cost_micro_usd=actual_micro,
            baseline_cloud_cost_micro_usd=baseline_micro,
            cloud_tokens_saved=saved,
            redactions_count=redactions_count,
            latency_ms=resp.usage.latency_ms,
        )

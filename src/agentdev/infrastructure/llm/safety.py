"""Cloud safety gate wrapping vendored `agentkit.safety.InputGuard` for source code."""

from __future__ import annotations

import re
from dataclasses import dataclass

from agentdev._vendor.agentkit.safety import (
    GuardConfig,
    InputGuard,
    default_redactors,
)

_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    flags=re.DOTALL,
)
_DSN_SECRET_RE = re.compile(
    r"\b(?:postgres(?:ql)?|mysql|mariadb|redis|rediss|mongodb(?:\+srv)?)"
    r"://[^:\s/@]+:[^@\s]+@[^\s'\")\]>]+",
    flags=re.IGNORECASE,
)
_AWS_KEY_RE = re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")
_ENV_ASSIGN_RE = re.compile(
    r"(?im)^(\s*(?:export\s+)?[A-Z0-9_]*(?:SECRET|PASSWORD|TOKEN|API_KEY|PRIVATE_KEY)[A-Z0-9_]*"
    r"\s*=\s*)([^\r\n#]+)"
)
_WIN_USER_PATH_RE = re.compile(r"[A-Za-z]:\\Users\\[^\\\s'\"`]+(?:\\[^\s'\"`]+)*")
_POSIX_USER_PATH_RE = re.compile(r"/(?:home|Users)/[^/\s'\"`]+(?:/[^\s'\"`]+)*")


class CodeAndEnvRedactor:
    """Redacts DB DSNs, AWS keys, PEM private keys, `.env` secrets, and user home paths."""

    name: str = "code_and_env_secret"

    def redact(self, text: str) -> tuple[str, int]:
        """Return `(sanitized_text, redaction_count)` without storing raw secrets."""
        total = 0
        current = text

        for pattern, replacement in (
            (_PEM_BLOCK_RE, "[REDACTED_PEM_KEY]"),
            (_DSN_SECRET_RE, "[REDACTED_DSN]"),
            (_AWS_KEY_RE, "[REDACTED_AWS_KEY]"),
            (_WIN_USER_PATH_RE, "[REDACTED_LOCAL_PATH]"),
            (_POSIX_USER_PATH_RE, "[REDACTED_LOCAL_PATH]"),
        ):
            current, n = pattern.subn(replacement, current)
            total += n

        current, env_n = _ENV_ASSIGN_RE.subn(r"\1[REDACTED_SECRET]", current)
        total += env_n
        return current, total


@dataclass(frozen=True)
class CloudSanitizationResult:
    """Outcome of running a prompt through the cloud safety gate."""

    allowed: bool
    sanitized_text: str
    wrapped_text: str
    redactions_count: int
    rejection_reason: str | None = None


def build_code_input_guard(*, external_untrusted: bool = False) -> InputGuard:
    """Build a code-aware `InputGuard` (or strict injection-blocking guard for external text)."""
    cfg = GuardConfig(
        max_chars=32_000,
        max_lines=600,
        max_repeated_char_run=120,
        max_duplicate_line_ratio=0.90,
        min_lines_for_duplicate_check=4,
        block_prompt_injection=external_untrusted,
        redact_pii=True,
        wrap_untrusted_envelope=True,
        envelope_tag="untrusted_external" if external_untrusted else "repo_source",
    )
    redactors = (CodeAndEnvRedactor(), *default_redactors())
    return InputGuard(config=cfg, redactors=redactors)


def sanitize_for_cloud(
    text: str,
    *,
    external_untrusted: bool = False,
) -> CloudSanitizationResult:
    """Sanitize and envelope text before any Tier 2/3 cloud LLM invocation."""
    guard = build_code_input_guard(external_untrusted=external_untrusted)
    res = guard.inspect(text)
    if not res.allowed:
        return CloudSanitizationResult(
            allowed=False,
            sanitized_text="",
            wrapped_text="",
            redactions_count=0,
            rejection_reason=res.rejection_reason or "rejected",
        )
    return CloudSanitizationResult(
        allowed=True,
        sanitized_text=res.sanitized_text,
        wrapped_text=res.wrapped_text,
        redactions_count=res.redactions.total_redactions,
    )

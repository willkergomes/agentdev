"""Pure domain contracts and presets for the PR Review Council & Factory pipelines."""

from __future__ import annotations

from dataclasses import dataclass

FACTORY_PIPELINE_PRESETS: dict[str, tuple[str, ...]] = {
    "ui-to-pr": ("ui-audit", "qa-verify", "pr-council"),
    "code-to-pr": ("bugfix", "qa-verify", "pr-council"),
    "full-ui-to-pr": (
        "env-discover",
        "env-up",
        "ui-discovery",
        "ui-audit",
        "qa-verify",
        "pr-council",
        "env-down",
    ),
}

VALID_PR_VERDICT_STATUSES: tuple[str, ...] = ("APPROVE_PR", "REQUEST_CHANGES")


@dataclass(frozen=True)
class PrReviewVerdict:
    """Structured final verdict emitted by the PR Review Council."""

    approved: bool
    status: str
    blocking_roles: tuple[str, ...]
    summary: str

    def __post_init__(self) -> None:
        if self.status not in VALID_PR_VERDICT_STATUSES:
            valid = ", ".join(VALID_PR_VERDICT_STATUSES)
            raise ValueError(f"Invalid PR verdict status '{self.status}'. Expected: {valid}.")


def build_council_pr_comment_marker(delivery_id: int, cycle: int) -> str:
    """Build the idempotent HTML marker embedded in PR Review Council comments."""
    return f"<!-- agentdev-council:delivery={int(delivery_id)}:cycle={int(cycle)} -->"


def evaluate_pr_review_verdict(
    *,
    qa_passed: bool,
    arch_passed: bool,
    visual_passed: bool,
    devops_passed: bool = True,
) -> PrReviewVerdict:
    """Evaluate PR Review Council approval across visual, architecture, QA, and devops checks."""
    blocking: list[str] = []
    if not visual_passed:
        blocking.append("designer")
    if not arch_passed:
        blocking.append("architect")
    if not qa_passed:
        blocking.append("qa")
    if not devops_passed:
        blocking.append("devops")

    if not blocking:
        return PrReviewVerdict(
            approved=True,
            status="APPROVE_PR",
            blocking_roles=(),
            summary=(
                "All council gates (designer, architect, qa, devops) passed; "
                "PR is ready for explicit human merge."
            ),
        )
    return PrReviewVerdict(
        approved=False,
        status="REQUEST_CHANGES",
        blocking_roles=tuple(blocking),
        summary=f"Changes requested by blocking role(s): {', '.join(blocking)}.",
    )


def list_factory_pipeline_presets() -> tuple[str, ...]:
    """Return built-in Software Factory pipeline preset names in deterministic order."""
    return tuple(FACTORY_PIPELINE_PRESETS.keys())


def render_pr_review_markdown(
    *,
    marker: str,
    goal_id: int,
    goal_title: str,
    branch: str,
    base_branch: str,
    verdict: PrReviewVerdict,
    turns: list[tuple[str, str, str]],
) -> str:
    """Render the idempotent Markdown summary posted to GitHub Draft PRs."""
    badge = "APPROVE_PR (Ready for Human Merge)" if verdict.approved else "REQUEST_CHANGES"
    lines = [
        marker,
        f"## AgentDev PR Review Council — `{badge}`",
        "",
        f"- **Goal:** `#{goal_id}` — {goal_title}",
        f"- **Branch:** `{branch}` -> `{base_branch}`",
        f"- **Blocking Roles:** `{', '.join(verdict.blocking_roles) or 'none'}`",
        "",
        "| Role | Position | Summary |",
        "| :--- | :--- | :--- |",
    ]
    for role, pos, summary in turns:
        clean = summary.replace("\n", " ").replace("|", "/").strip()
        lines.append(f"| `{role}` | **{pos}** | {clean} |")
    lines.extend(["", f"**Verdict:** {verdict.summary}"])
    return "\n".join(lines) + "\n"


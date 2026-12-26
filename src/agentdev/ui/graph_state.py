"""Pure zero-Streamlit graph state, SVG renderer, and paginated council/link queries."""

from __future__ import annotations

import html
import json
import math
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentdev.infrastructure.db.models import GitDeliveryORM, ProjectORM
from agentdev.infrastructure.db.models_council import (
    CouncilMessageORM,
    CouncilSessionORM,
    ProjectLinkORM,
)
from agentdev.ui.pagination import PageMeta, compute_page_meta

_RELATION_COLORS = {
    "depends_on": "#38bdf8",
    "consumes_api": "#34d399",
    "shares_spec": "#a78bfa",
    "peer_consumer": "#fbbf24",
}


@dataclass(frozen=True)
class ProjectGraphNode:
    """Repository node displayed inside the directed dependency graph."""

    project_id: int
    slug: str
    name: str
    max_tier_allowed: int
    prompt_language: str
    toolchain: str = "python"
    tech_stack: str = ""
    purpose: str = ""


@dataclass(frozen=True)
class ProjectGraphEdge:
    """Directed edge representing a `project_links` relationship."""

    link_id: int
    source_slug: str
    target_slug: str
    relation: str
    notes: str | None


@dataclass(frozen=True)
class ProjectGraphSnapshot:
    """Complete directed graph snapshot rendered as SVG."""

    nodes: tuple[ProjectGraphNode, ...]
    edges: tuple[ProjectGraphEdge, ...]


@dataclass(frozen=True)
class CouncilMessageRow:
    """Single structured persona turn prepared for UI inspection."""

    turn_no: int
    speaker_slug: str
    persona_role: str
    position: str
    summary: str


@dataclass(frozen=True)
class CouncilSessionInspectRow:
    """Council session row enriched with its ordered persona turns."""

    session_id: int
    initiator_slug: str
    subject_slug: str
    topic: str
    status: str
    delivery_mode: str
    tier: int
    model: str
    total_tokens: int
    synthesis_markdown: str | None
    messages: tuple[CouncilMessageRow, ...]


def _short(text: str, limit: int = 22) -> str:
    clean = " ".join(text.split())
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


def build_project_graph_snapshot(session: Session) -> ProjectGraphSnapshot:
    """Load all registered projects and directed edges for SVG graph visualization."""
    projects = list(session.scalars(select(ProjectORM).order_by(ProjectORM.slug.asc())).all())
    slug_by_id = {p.id: p.slug for p in projects}
    def _stack_str(raw: str | None) -> str:
        try:
            items = json.loads(raw or "[]")
            return ", ".join(str(x) for x in items[:6]) if isinstance(items, list) else ""
        except ValueError:
            return ""

    nodes = tuple(
        ProjectGraphNode(
            project_id=p.id,
            slug=p.slug,
            name=p.name,
            max_tier_allowed=p.max_tier_allowed,
            prompt_language=p.prompt_language,
            toolchain=p.toolchain,
            tech_stack=_stack_str(p.tech_stack_json),
            purpose=(p.purpose or p.description or "")[:140],
        )
        for p in projects
    )
    links = list(session.scalars(select(ProjectLinkORM).order_by(ProjectLinkORM.id.asc())).all())
    edges = tuple(
        ProjectGraphEdge(
            link_id=lnk.id,
            source_slug=slug_by_id.get(lnk.source_project_id, f"#{lnk.source_project_id}"),
            target_slug=slug_by_id.get(lnk.target_project_id, f"#{lnk.target_project_id}"),
            relation=lnk.relation,
            notes=lnk.notes,
        )
        for lnk in links
    )
    return ProjectGraphSnapshot(nodes=nodes, edges=edges)


def load_project_links_page(
    session: Session,
    *,
    page: int = 1,
    page_size: int = 25,
) -> tuple[list[ProjectGraphEdge], PageMeta]:
    """Load a SQL-paginated slice of directed `project_links` edges."""
    total = int(session.scalar(select(func.count(ProjectLinkORM.id))) or 0)
    meta = compute_page_meta(total, page=page, page_size=page_size)
    slug_by_id = {p.id: p.slug for p in session.scalars(select(ProjectORM)).all()}
    stmt = (
        select(ProjectLinkORM)
        .order_by(ProjectLinkORM.id.asc())
        .offset(meta.offset)
        .limit(meta.page_size)
    )
    rows = [
        ProjectGraphEdge(
            link_id=lnk.id,
            source_slug=slug_by_id.get(lnk.source_project_id, f"#{lnk.source_project_id}"),
            target_slug=slug_by_id.get(lnk.target_project_id, f"#{lnk.target_project_id}"),
            relation=lnk.relation,
            notes=lnk.notes,
        )
        for lnk in session.scalars(stmt).all()
    ]
    return rows, meta


def load_council_sessions_page(
    session: Session,
    *,
    page: int = 1,
    page_size: int = 10,
) -> tuple[list[CouncilSessionInspectRow], PageMeta]:
    """Load a SQL-paginated slice of `council_sessions` enriched with persona turns."""
    total = int(session.scalar(select(func.count(CouncilSessionORM.id))) or 0)
    meta = compute_page_meta(total, page=page, page_size=page_size)
    slug_by_id = {p.id: p.slug for p in session.scalars(select(ProjectORM)).all()}
    stmt = (
        select(CouncilSessionORM)
        .order_by(CouncilSessionORM.id.desc())
        .offset(meta.offset)
        .limit(meta.page_size)
    )
    sessions = list(session.scalars(stmt).all())
    rows: list[CouncilSessionInspectRow] = []
    for sess in sessions:
        msg_stmt = (
            select(CouncilMessageORM)
            .where(CouncilMessageORM.session_id == sess.id)
            .order_by(CouncilMessageORM.turn_no.asc(), CouncilMessageORM.id.asc())
        )
        msgs = tuple(
            CouncilMessageRow(
                turn_no=m.turn_no,
                speaker_slug=slug_by_id.get(m.speaker_project_id, f"#{m.speaker_project_id}"),
                persona_role=m.persona_role,
                position=m.position,
                summary=m.summary,
            )
            for m in session.scalars(msg_stmt).all()
        )
        rows.append(
            CouncilSessionInspectRow(
                session_id=sess.id,
                initiator_slug=slug_by_id.get(
                    sess.initiator_project_id, f"#{sess.initiator_project_id}"
                ),
                subject_slug=slug_by_id.get(
                    sess.subject_project_id, f"#{sess.subject_project_id}"
                ),
                topic=sess.topic,
                status=sess.status,
                delivery_mode=sess.delivery_mode,
                tier=sess.tier,
                model=sess.model,
                total_tokens=sess.total_tokens,
                synthesis_markdown=sess.synthesis_markdown,
                messages=msgs,
            )
        )
    return rows, meta


def render_project_graph_svg(snapshot: ProjectGraphSnapshot) -> str:
    """Render a crisp, dark-mode, XML-valid directed dependency graph in pure SVG."""
    esc = html.escape
    parts: list[str] = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 400" '
        'width="100%" height="400" role="img" aria-label="Cross-Project Dependency Graph">',
        "<defs>",
    ]
    for rel, color in _RELATION_COLORS.items():
        parts.append(
            f'<marker id="arrow-{rel}" viewBox="0 0 10 10" refX="9" refY="5" '
            f'markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
            f'<path d="M 0 0 L 10 5 L 0 10 z" fill="{color}"/></marker>'
        )
    parts.extend(
        [
            "</defs>",
            "<style>text{font-family:ui-sans-serif,system-ui,sans-serif;fill:#e2e8f0}</style>",
            '<rect x="0" y="0" width="960" height="400" fill="#0f172a" rx="12"/>',
            '<text x="24" y="28" font-size="15" font-weight="700">'
            "Cross-Project Dependency Graph</text>",
        ]
    )

    if not snapshot.nodes:
        parts.append(
            '<text x="480" y="205" text-anchor="middle" font-size="14" fill="#64748b">'
            "No projects registered yet.</text>"
        )
        parts.append("</svg>")
        return "\n".join(parts)

    cx, cy = 480.0, 210.0
    n = len(snapshot.nodes)
    coords: dict[str, tuple[float, float]] = {}
    if n == 1:
        coords[snapshot.nodes[0].slug] = (cx, cy)
    elif n == 2:
        coords[snapshot.nodes[0].slug] = (280.0, cy)
        coords[snapshot.nodes[1].slug] = (680.0, cy)
    else:
        rx, ry = 320.0, 125.0
        for idx, node in enumerate(snapshot.nodes):
            angle = -math.pi / 2 + (2 * math.pi * idx / n)
            coords[node.slug] = (cx + rx * math.cos(angle), cy + ry * math.sin(angle))

    # Draw directed edges beneath nodes
    node_rx, node_ry = 76.0, 28.0
    for edge in snapshot.edges:
        src = coords.get(edge.source_slug)
        tgt = coords.get(edge.target_slug)
        if not src or not tgt or src == tgt:
            continue
        dx, dy = tgt[0] - src[0], tgt[1] - src[1]
        dist = math.hypot(dx, dy) or 1.0
        ux, uy = dx / dist, dy / dist
        x1 = src[0] + ux * node_rx
        y1 = src[1] + uy * node_ry
        x2 = tgt[0] - ux * (node_rx + 6)
        y2 = tgt[1] - uy * (node_ry + 6)
        color = _RELATION_COLORS.get(edge.relation, "#94a3b8")
        marker = (
            f"arrow-{edge.relation}"
            if edge.relation in _RELATION_COLORS
            else "arrow-depends_on"
        )
        parts.append(
            f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
            f'stroke="{color}" stroke-width="2.2" marker-end="url(#{marker})"/>'
        )
        mx, my = (x1 + x2) / 2, (y1 + y2) / 2
        label_w = max(76, len(edge.relation) * 7 + 12)
        parts.append(
            f'<rect x="{mx - label_w / 2:.1f}" y="{my - 10:.1f}" width="{label_w}" '
            f'height="20" rx="6" fill="#1e293b" stroke="{color}" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{mx:.1f}" y="{my + 4:.1f}" text-anchor="middle" '
            f'font-size="10" fill="{color}">{esc(edge.relation)}</text>'
        )

    # Draw project nodes
    for node in snapshot.nodes:
        nx, ny = coords[node.slug]
        node_tip = (
            f"{node.slug} | {node.toolchain} | "
            f"T{node.max_tier_allowed} · {node.prompt_language}"
        )
        if node.tech_stack:
            node_tip += f" | Stack: {node.tech_stack}"
        if node.purpose:
            node_tip += f" | Purpose: {node.purpose}"
        parts.append(
            f'<g style="cursor:help"><title>{esc(node_tip)}</title>'
            f'<rect x="{nx - node_rx:.1f}" y="{ny - node_ry:.1f}" '
            f'width="{node_rx * 2:.1f}" height="{node_ry * 2:.1f}" rx="12" '
            f'fill="#1e293b" stroke="#475569" stroke-width="2"/>'
            f'<text x="{nx:.1f}" y="{ny - 3:.1f}" text-anchor="middle" '
            f'font-size="13" font-weight="700">{esc(_short(node.slug, 18))}</text>'
            f'<text x="{nx:.1f}" y="{ny + 15:.1f}" text-anchor="middle" '
            f'font-size="10" fill="#94a3b8">'
            f"T{node.max_tier_allowed} · {esc(node.toolchain)}</text></g>"
        )

    # Compact legend
    lx = 24
    for rel, color in _RELATION_COLORS.items():
        parts.append(f'<circle cx="{lx}" cy="380" r="5" fill="{color}"/>')
        parts.append(
            f'<text x="{lx + 10}" y="384" font-size="10" fill="#cbd5e1">{esc(rel)}</text>'
        )
        lx += 135

    parts.append("</svg>")
    return "\n".join(parts)


@dataclass(frozen=True)
class DeliveryRow:
    """Compact git delivery / Draft PR row for the Deliveries & PRs UI tab."""

    delivery_id: int
    project_slug: str
    goal_id: int
    branch_name: str
    commits_count: int
    pushed: bool
    status: str
    pr_url: str | None


def load_deliveries_page(
    session: Session,
    *,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[DeliveryRow], PageMeta]:
    """Load a SQL-paginated slice of `git_deliveries` newest first."""
    total = int(session.scalar(select(func.count(GitDeliveryORM.id))) or 0)
    meta = compute_page_meta(total, page=page, page_size=page_size)
    slug_by_id = {p.id: p.slug for p in session.scalars(select(ProjectORM)).all()}
    stmt = (
        select(GitDeliveryORM)
        .order_by(GitDeliveryORM.id.desc())
        .offset(meta.offset)
        .limit(meta.page_size)
    )
    rows = [
        DeliveryRow(
            delivery_id=d.id,
            project_slug=slug_by_id.get(d.project_id, f"#{d.project_id}"),
            goal_id=d.goal_id,
            branch_name=d.branch_name,
            commits_count=d.commits_count,
            pushed=d.pushed,
            status=d.status,
            pr_url=d.pr_url,
        )
        for d in session.scalars(stmt).all()
    ]
    return rows, meta

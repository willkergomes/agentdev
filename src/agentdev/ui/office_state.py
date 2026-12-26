"""Pure zero-Streamlit state builder and SVG renderer for the 2D Virtual Office."""

from __future__ import annotations

import html
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentdev.domain.flows import OfficeAgentAvatar, OfficeSnapshot, OfficeStation
from agentdev.domain.models import TaskState
from agentdev.infrastructure.db.models import ProjectORM, TaskORM, WorkerORM
from agentdev.infrastructure.db.repositories_council import CouncilRepository

_ACTIVE_STATES = frozenset(
    {
        TaskState.READY.value,
        TaskState.CLAIMED.value,
        TaskState.TIER0_DETERMINISTIC.value,
        TaskState.EXECUTING_LLM.value,
        TaskState.VERIFYING.value,
        TaskState.REFLECTING.value,
    }
)


def _short(text: str, limit: int = 58) -> str:
    clean = " ".join(text.split())
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1] + "…"


def build_office_snapshot(session: Session) -> OfficeSnapshot:
    """Build a live `OfficeSnapshot` strictly from SQLite WAL records."""
    projects = list(session.scalars(select(ProjectORM).order_by(ProjectORM.slug.asc())).all())
    tasks = list(session.scalars(select(TaskORM)).all())
    workers = list(session.scalars(select(WorkerORM).order_by(WorkerORM.worker_id.asc())).all())

    active_by_proj: dict[int, int] = {}
    blocked_by_proj: dict[int, int] = {}
    task_by_id: dict[int, TaskORM] = {}
    proj_by_id: dict[int, ProjectORM] = {p.id: p for p in projects}

    for t in tasks:
        task_by_id[t.id] = t
        if t.state in _ACTIVE_STATES:
            active_by_proj[t.project_id] = active_by_proj.get(t.project_id, 0) + 1
        elif t.state == TaskState.BLOCKED_HUMAN.value:
            blocked_by_proj[t.project_id] = blocked_by_proj.get(t.project_id, 0) + 1

    stations: list[OfficeStation] = []
    for p in projects:
        act = active_by_proj.get(p.id, 0)
        blk = blocked_by_proj.get(p.id, 0)
        status = "BLOCKED" if blk > 0 else ("BUSY" if act > 0 else "IDLE")
        stations.append(
            OfficeStation(
                slug=p.slug,
                label=p.name or p.slug,
                active_tasks=act,
                blocked_tasks=blk,
                status=status,
            )
        )

    avatars: list[OfficeAgentAvatar] = []
    blocked_total = sum(blocked_by_proj.values())

    for w in workers:
        active_task = task_by_id.get(w.active_task_id) if w.active_task_id else None
        target_slug = (
            proj_by_id[active_task.project_id].slug
            if active_task and active_task.project_id in proj_by_id
            else None
        )
        if active_task and active_task.state == TaskState.VERIFYING.value:
            zone = "QA_BENCH"
            mood = "testing"
            bubble = f"Verifying #{active_task.id}"
        elif w.status == "BUSY":
            zone = "DESK"
            mood = "working"
            bubble = f"Working on {target_slug or 'task'}"
        else:
            zone = "COFFEE"
            mood = "paused" if w.status == "PAUSED" else "idle"
            bubble = "Paused" if w.status == "PAUSED" else "Coffee break"

        avatars.append(
            OfficeAgentAvatar(
                agent_id=w.worker_id,
                label=w.worker_id,
                role="WORKER",
                zone=zone,
                target_slug=target_slug,
                speech_bubble=bubble,
                mood=mood,
            )
        )

    if blocked_total > 0:
        avatars.append(
            OfficeAgentAvatar(
                agent_id="hitl-alert",
                label="HITL",
                role="ALERT",
                zone="HITL_DESK",
                target_slug=None,
                speech_bubble=f"{blocked_total} awaiting approval",
                mood="alert",
            )
        )

    c_repo = CouncilRepository(session)
    recent_sessions = c_repo.list_sessions(limit=1)
    council_topic: str | None = None
    recent_messages: list[str] = []
    if recent_sessions:
        latest = recent_sessions[0]
        council_topic = latest.topic
        msgs = c_repo.list_messages(latest.id)
        for m in msgs[-4:]:
            sp = proj_by_id.get(m.speaker_project_id)
            sp_slug = sp.slug if sp else f"proj-{m.speaker_project_id}"
            line = f"{m.persona_role} ({sp_slug}) [{m.position}]: {m.summary}"
            recent_messages.append(line)
            avatars.append(
                OfficeAgentAvatar(
                    agent_id=f"council-{m.id}",
                    label=f"{sp_slug}",
                    role=m.persona_role,
                    zone="MEETING",
                    target_slug=sp_slug,
                    speech_bubble=_short(m.summary, 42),
                    mood="talking" if m.position != "BLOCK" else "alert",
                )
            )

    return OfficeSnapshot(
        stations=tuple(stations),
        avatars=tuple(avatars),
        recent_council_topic=council_topic,
        recent_messages=tuple(recent_messages),
        blocked_total=blocked_total,
        updated_at_label=datetime.now().strftime("%H:%M:%S"),
    )


def render_office_svg(snapshot: OfficeSnapshot) -> str:
    """Render a crisp, dark-mode, XML-valid 2D Virtual Office floorplan in pure SVG."""
    esc = html.escape
    parts: list[str] = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 540" '
        'width="100%" height="540" role="img" aria-label="agentdev Virtual Office">',
        "<style>",
        "text{font-family:ui-sans-serif,system-ui,sans-serif;fill:#e2e8f0}",
        ".zone{fill:#1e293b;stroke:#334155;stroke-width:2;rx:12}",
        ".ztitle{font-size:13px;font-weight:700;fill:#94a3b8;letter-spacing:0.6px}",
        "@keyframes pulse{0%,100%{opacity:1}50%{opacity:0.45}}",
        ".pulse{animation:pulse 1.6s infinite}",
        "</style>",
        '<rect x="0" y="0" width="960" height="540" fill="#0f172a"/>',
        f'<text x="24" y="28" font-size="16" font-weight="700">'
        f"agentdev Virtual Office (2D) — Live {esc(snapshot.updated_at_label)}</text>",
        # Zones
        '<rect class="zone" x="20" y="48" width="560" height="250"/>',
        '<text class="ztitle" x="36" y="72">WORKSTATIONS (PROJECTS)</text>',
        '<rect class="zone" x="600" y="48" width="340" height="250"/>',
        '<text class="ztitle" x="616" y="72">MEETING ROOM (COUNCIL)</text>',
        '<rect class="zone" x="20" y="318" width="300" height="200"/>',
        '<text class="ztitle" x="36" y="342">QA BENCH (VERIFYING)</text>',
        '<rect class="zone" x="340" y="318" width="280" height="200"/>',
        '<text class="ztitle" x="356" y="342">HITL DESK (APPROVALS)</text>',
        '<rect class="zone" x="640" y="318" width="300" height="200"/>',
        '<text class="ztitle" x="656" y="342">COFFEE LOUNGE (IDLE)</text>',
    ]

    # Project workstation desks (up to 6 visible)
    color_map = {"BUSY": "#38bdf8", "BLOCKED": "#f59e0b", "IDLE": "#22c55e"}
    if not snapshot.stations:
        parts.append(
            '<text x="44" y="130" font-size="13" fill="#64748b">'
            "No projects registered yet.</text>"
        )
    for idx, stn in enumerate(snapshot.stations[:6]):
        col = idx % 3
        row = idx // 3
        dx = 38 + col * 176
        dy = 92 + row * 98
        badge_color = color_map.get(stn.status, "#64748b")
        parts.append(
            f'<rect x="{dx}" y="{dy}" width="160" height="80" rx="10" '
            f'fill="#0f172a" stroke="{badge_color}" stroke-width="2"/>'
        )
        parts.append(
            f'<text x="{dx + 12}" y="{dy + 26}" font-size="13" font-weight="700">'
            f"{esc(_short(stn.slug, 18))}</text>"
        )
        parts.append(
            f'<text x="{dx + 12}" y="{dy + 48}" font-size="11" fill="#94a3b8">'
            f"active: {stn.active_tasks} · blocked: {stn.blocked_tasks}</text>"
        )
        parts.append(
            f'<circle cx="{dx + 142}" cy="{dy + 22}" r="6" fill="{badge_color}"/>'
        )

    # Meeting room table & council topic
    parts.append('<rect x="650" y="136" width="240" height="72" rx="34" fill="#334155"/>')
    topic_label = _short(snapshot.recent_council_topic or "No active council", 30)
    parts.append(
        f'<text x="770" y="176" text-anchor="middle" font-size="11" fill="#cbd5e1">'
        f"{esc(topic_label)}</text>"
    )

    # Meeting room persona avatars + speech bubbles
    meeting = [a for a in snapshot.avatars if a.zone == "MEETING"][:4]
    meet_pos = [(660, 108), (850, 108), (660, 240), (850, 240)]
    role_colors = {
        "PROPOSER": "#38bdf8",
        "MAINTAINER": "#a78bfa",
        "CONSUMER": "#34d399",
        "ARBITER": "#fbbf24",
    }
    for (ax, ay), av in zip(meet_pos, meeting, strict=False):
        c = "#ef4444" if av.mood == "alert" else role_colors.get(av.role, "#60a5fa")
        parts.append(f'<circle cx="{ax}" cy="{ay}" r="14" fill="{c}"/>')
        parts.append(
            f'<text x="{ax}" y="{ay + 4}" text-anchor="middle" font-size="9" '
            f'font-weight="700" fill="#0f172a">{esc(av.role[:3])}</text>'
        )
        bx = ax - 54 if ax < 760 else ax - 116
        by = ay + 20 if ay > 180 else ay - 30
        parts.append(
            f'<rect x="{bx}" y="{by}" width="170" height="22" rx="6" '
            f'fill="#e2e8f0" opacity="0.95"/>'
        )
        parts.append(
            f'<text x="{bx + 6}" y="{by + 15}" font-size="9" fill="#0f172a" '
            f'style="fill:#0f172a">{esc(_short(av.speech_bubble, 28))}</text>'
        )

    # QA Bench, HITL Desk, Coffee Lounge avatars
    zone_coords = {
        "QA_BENCH": (60, 390, "#38bdf8"),
        "HITL_DESK": (385, 395, "#f59e0b"),
        "COFFEE": (685, 395, "#22c55e"),
    }
    zone_counts: dict[str, int] = {}
    for av in snapshot.avatars:
        if av.zone not in zone_coords:
            continue
        idx = zone_counts.get(av.zone, 0)
        zone_counts[av.zone] = idx + 1
        base_x, base_y, color = zone_coords[av.zone]
        cx = base_x + (idx % 3) * 86
        cy = base_y + (idx // 3) * 58
        cls = ' class="pulse"' if av.mood == "alert" else ""
        parts.append(f'<circle cx="{cx}" cy="{cy}" r="18" fill="{color}"{cls}/>')
        parts.append(
            f'<text x="{cx}" y="{cy + 32}" text-anchor="middle" font-size="11">'
            f"{esc(_short(av.label, 14))}</text>"
        )
        parts.append(
            f'<text x="{cx}" y="{cy + 46}" text-anchor="middle" font-size="9" fill="#94a3b8">'
            f"{esc(_short(av.speech_bubble, 18))}</text>"
        )

    parts.append("</svg>")
    return "\n".join(parts)

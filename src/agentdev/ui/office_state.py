"""Pure zero-Streamlit state builder and SVG renderer for the 2D Virtual Office."""

from __future__ import annotations

import html
import json
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentdev.domain.flows import OfficeAgentAvatar, OfficeSnapshot, OfficeStation
from agentdev.domain.models import TaskState
from agentdev.infrastructure.db.models import ProjectORM, TaskORM, WorkerORM
from agentdev.infrastructure.db.repositories_council import CouncilRepository
from agentdev.ui.playbook_state import build_playbook_status_banner, resolve_cosmic_badge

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
        try:
            parsed_stack = json.loads(p.tech_stack_json or "[]")
            stack_str = (
                ", ".join(str(x) for x in parsed_stack[:6])
                if isinstance(parsed_stack, list)
                else ""
            )
        except ValueError:
            stack_str = ""
        stations.append(
            OfficeStation(
                slug=p.slug,
                label=p.name or p.slug,
                active_tasks=act,
                blocked_tasks=blk,
                status=status,
                purpose=(p.purpose or p.description or "")[:140],
                tech_stack=stack_str,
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
            bubble = f"Verifying #{active_task.id} ({active_task.task_type})"
        elif w.status == "BUSY":
            zone = "DESK"
            mood = "working"
            bubble = (
                f"#{active_task.id} {active_task.task_type}"
                if active_task
                else f"Working on {target_slug or 'task'}"
            )
        else:
            zone = "COFFEE"
            mood = "paused" if w.status == "PAUSED" else "idle"
            bubble = "Paused" if w.status == "PAUSED" else "Coffee break"

        badge, scale, _color = resolve_cosmic_badge(w.role_id)
        avatars.append(
            OfficeAgentAvatar(
                agent_id=w.worker_id,
                label=w.worker_id,
                role="WORKER",
                zone=zone,
                target_slug=target_slug,
                speech_bubble=bubble,
                mood=mood,
                role_badge=badge,
                cosmic_scale=scale,
                tooltip_detail=f"role={w.role_id or 'default'} | scale={scale}",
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
                    label=sp_slug,
                    role=m.persona_role,
                    zone="MEETING",
                    target_slug=sp_slug,
                    speech_bubble=_short(m.summary, 240),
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
        playbook_status_banner=build_playbook_status_banner(session),
    )


def render_office_svg(snapshot: OfficeSnapshot) -> str:
    """Render a crisp, responsive, dark-mode 2D Virtual Office floorplan with tooltips & legend."""
    esc = html.escape
    parts: list[str] = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 600" '
        'preserveAspectRatio="xMidYMid meet" '
        'style="width:100%;height:100%;display:block;border-radius:12px" '
        'role="img" aria-label="agentdev Virtual Office">',
        "<style>",
        "text{font-family:ui-sans-serif,system-ui,sans-serif;fill:#e2e8f0}",
        ".zone{fill:#1e293b;stroke:#334155;stroke-width:1.5;rx:12}",
        ".ztitle{font-size:12px;font-weight:700;fill:#94a3b8;letter-spacing:0.6px}",
        ".empty{font-size:11px;fill:#64748b;font-style:italic}",
        ".tip{cursor:help}",
        "@keyframes pulse{0%,100%{opacity:1}50%{opacity:0.45}}",
        ".pulse{animation:pulse 1.6s infinite}",
        "</style>",
        '<rect x="0" y="0" width="960" height="600" fill="#0f172a" rx="12"/>',
        f'<text x="24" y="29" font-size="15" font-weight="700">'
        f"agentdev Virtual Office (2D) — Live {esc(snapshot.updated_at_label)}</text>",
        '<text x="936" y="29" text-anchor="end" font-size="11" fill="#64748b">'
        "Hover any zone, desk, or avatar for full details</text>",
    ]
    if snapshot.playbook_status_banner:
        parts.append(
            '<g class="tip"><title>Latest autonomous Playbook simulation status</title>'
            '<rect x="608" y="8" width="150" height="24" rx="12" fill="#312e81" '
            'stroke="#818cf8" stroke-width="1"/>'
            '<text x="683" y="24" text-anchor="middle" font-size="9" fill="#e0e7ff">'
            f"{esc(_short(snapshot.playbook_status_banner, 28))}</text></g>"
        )

    zones = (
        (
            20,
            48,
            560,
            252,
            "WORKSTATIONS (PROJECTS)",
            "One desk per registered repository showing queued/active and HITL-blocked tasks.",
        ),
        (
            600,
            48,
            340,
            252,
            "MEETING ROOM (COUNCIL)",
            "Latest cross-project Persona Council session with structured turn summaries.",
        ),
        (
            20,
            318,
            300,
            196,
            "QA BENCH (VERIFYING)",
            "Workers currently running deterministic gates (AST Safety Guard, ruff, pytest).",
        ),
        (
            340,
            318,
            280,
            196,
            "HITL DESK (APPROVALS)",
            "Tasks awaiting Human-in-the-Loop approval (Logs & FinOps workspace).",
        ),
        (
            640,
            318,
            300,
            196,
            "COFFEE LOUNGE (IDLE)",
            "Workers currently idle, paused, or waiting for cooldown / active window.",
        ),
    )
    for zx, zy, zw, zh, ztitle, ztip in zones:
        parts.append(
            f'<g class="tip"><title>{esc(ztip)}</title>'
            f'<rect class="zone" x="{zx}" y="{zy}" width="{zw}" height="{zh}"/>'
            f'<text class="ztitle" x="{zx + 16}" y="{zy + 24}">{esc(ztitle)}</text></g>'
        )

    # Project workstation desks (up to 6 visible)
    color_map = {"BUSY": "#38bdf8", "BLOCKED": "#f59e0b", "IDLE": "#22c55e"}
    desk_coords: dict[str, tuple[int, int]] = {}
    if not snapshot.stations:
        parts.append(
            '<text class="empty" x="300" y="180" text-anchor="middle">'
            "No projects registered yet.</text>"
        )
    for idx, stn in enumerate(snapshot.stations[:6]):
        col = idx % 3
        row = idx // 3
        dx = 38 + col * 176
        dy = 92 + row * 98
        desk_coords[stn.slug] = (dx, dy)
        badge_color = color_map.get(stn.status, "#64748b")
        desk_tip = (
            f"Project: {stn.slug} ({stn.label}) | Status: {stn.status} | "
            f"Active/ready tasks: {stn.active_tasks} | Blocked (HITL): {stn.blocked_tasks}"
        )
        if stn.tech_stack:
            desk_tip += f" | Stack: {stn.tech_stack}"
        if stn.purpose:
            desk_tip += f" | Purpose: {stn.purpose}"
        parts.append(
            f'<g class="tip"><title>{esc(desk_tip)}</title>'
            f'<rect x="{dx}" y="{dy}" width="160" height="80" rx="10" '
            f'fill="#0f172a" stroke="{badge_color}" stroke-width="2"/>'
            f'<text x="{dx + 12}" y="{dy + 26}" font-size="13" font-weight="700">'
            f"{esc(_short(stn.slug, 18))}</text>"
            f'<text x="{dx + 12}" y="{dy + 48}" font-size="11" fill="#94a3b8">'
            f"active: {stn.active_tasks} · blocked: {stn.blocked_tasks}</text>"
            f'<circle cx="{dx + 142}" cy="{dy + 22}" r="6" fill="{badge_color}"/></g>'
        )

    # Render BUSY workers seated directly at their active project's desk
    desk_worker_counts: dict[str, int] = {}
    for av in snapshot.avatars:
        if av.zone != "DESK" or av.target_slug not in desk_coords:
            continue
        dx, dy = desk_coords[av.target_slug]
        slot = desk_worker_counts.get(av.target_slug, 0)
        desk_worker_counts[av.target_slug] = slot + 1
        wx = dx + 140 - slot * 24
        wy = dy + 62
        w_tip = f"Active Worker: {av.label} | Task: {av.speech_bubble}"
        parts.append(
            f'<g class="tip"><title>{esc(w_tip)}</title>'
            f'<circle cx="{wx}" cy="{wy}" r="10" fill="#38bdf8" class="pulse"/>'
            f'<text x="{wx}" y="{wy + 3}" text-anchor="middle" font-size="8" '
            f'font-weight="700" fill="#0f172a">W</text></g>'
        )

    # Meeting room table & council topic
    topic_full = snapshot.recent_council_topic or "No active council session"
    topic_label = _short(topic_full, 30)
    parts.append(
        f'<g class="tip"><title>{esc(f"Latest Council Topic: {topic_full}")}</title>'
        '<rect x="650" y="138" width="240" height="72" rx="34" fill="#334155"/>'
        f'<text x="770" y="178" text-anchor="middle" font-size="11" fill="#cbd5e1">'
        f"{esc(topic_label)}</text></g>"
    )

    meeting = [a for a in snapshot.avatars if a.zone == "MEETING"][:4]
    meet_pos = [(660, 114), (850, 114), (660, 232), (850, 232)]
    role_colors = {
        "PROPOSER": "#38bdf8",
        "MAINTAINER": "#a78bfa",
        "CONSUMER": "#34d399",
        "ARBITER": "#fbbf24",
    }
    role_full_names = {
        "PROPOSER": "Proposer",
        "MAINTAINER": "Maintainer",
        "CONSUMER": "Consumer",
        "ARBITER": "Arbiter",
    }
    for (ax, ay), av in zip(meet_pos, meeting, strict=False):
        c = "#ef4444" if av.mood == "alert" else role_colors.get(av.role, "#60a5fa")
        bx = 612 if ax < 760 else 780
        by = ay + 18 if ay > 180 else ay - 38
        role_name = role_full_names.get(av.role, av.role)
        av_tip = f"{role_name} ({av.label}): {av.speech_bubble}"
        parts.append(
            f'<g class="tip"><title>{esc(av_tip)}</title>'
            f'<circle cx="{ax}" cy="{ay}" r="14" fill="{c}"/>'
            f'<text x="{ax}" y="{ay + 4}" text-anchor="middle" font-size="9" '
            f'font-weight="700" fill="#0f172a">{esc(av.role[:3])}</text>'
            f'<rect x="{bx}" y="{by}" width="150" height="22" rx="6" '
            f'fill="#e2e8f0" opacity="0.95"/>'
            f'<text x="{bx + 6}" y="{by + 15}" font-size="9" fill="#0f172a" '
            f'style="fill:#0f172a">{esc(_short(av.speech_bubble, 24))}</text></g>'
        )

    # QA Bench, HITL Desk, Coffee Lounge avatars + subtle empty states
    zone_coords = {
        "QA_BENCH": (68, 400, "#38bdf8", 170, "No workers verifying"),
        "HITL_DESK": (390, 400, "#f59e0b", 480, "All clear — 0 approvals"),
        "COFFEE": (692, 400, "#22c55e", 790, "No idle workers"),
    }
    zone_counts: dict[str, int] = {}
    for av in snapshot.avatars:
        if av.zone not in zone_coords:
            continue
        idx = zone_counts.get(av.zone, 0)
        zone_counts[av.zone] = idx + 1
        base_x, base_y, color, _mid_x, _empty = zone_coords[av.zone]
        cx = base_x + (idx % 3) * 86
        cy = base_y + (idx // 3) * 56
        cls = ' class="pulse"' if av.mood == "alert" else ""
        detail_suffix = f" | {av.tooltip_detail}" if av.tooltip_detail else ""
        av_tip = f"{av.label} ({av.role}) | Zone: {av.zone} | {av.speech_bubble}{detail_suffix}"
        badge_txt = (
            f'<text x="{cx}" y="{cy + 4}" text-anchor="middle" font-size="9" '
            f'font-weight="700" fill="#0f172a">{esc(av.role_badge[:4])}</text>'
            if av.role_badge
            else ""
        )
        parts.append(
            f'<g class="tip"><title>{esc(av_tip)}</title>'
            f'<circle cx="{cx}" cy="{cy}" r="18" fill="{color}"{cls}/>'
            f"{badge_txt}"
            f'<text x="{cx}" y="{cy + 32}" text-anchor="middle" font-size="11">'
            f"{esc(_short(av.label, 14))}</text>"
            f'<text x="{cx}" y="{cy + 46}" text-anchor="middle" font-size="9" fill="#94a3b8">'
            f"{esc(_short(av.speech_bubble, 18))}</text></g>"
        )

    for z_key, (_bx, _by, _col, mid_x, empty_label) in zone_coords.items():
        if zone_counts.get(z_key, 0) == 0:
            parts.append(
                f'<text class="empty" x="{mid_x}" y="424" text-anchor="middle">'
                f"{esc(empty_label)}</text>"
            )

    # Clean 2-row Bottom Legend (Status Colors separated from Persona Acronyms)
    parts.append(
        '<rect x="20" y="530" width="920" height="58" rx="10" '
        'fill="#1e293b" stroke="#334155" stroke-width="1"/>'
    )
    parts.append(
        '<text x="36" y="553" font-size="10" font-weight="700" fill="#94a3b8">Status:</text>'
    )
    status_legend = (
        (92, "#22c55e", "IDLE / Ready"),
        (206, "#38bdf8", "BUSY / Active"),
        (332, "#f59e0b", "BLOCKED / HITL"),
        (476, "#ef4444", "Council BLOCK"),
    )
    for lx, lcolor, ltext in status_legend:
        parts.append(f'<circle cx="{lx}" cy="549" r="5" fill="{lcolor}"/>')
        parts.append(
            f'<text x="{lx + 10}" y="553" font-size="10" fill="#cbd5e1">{esc(ltext)}</text>'
        )
    parts.append(
        '<text x="615" y="553" font-size="10" fill="#94a3b8">'
        "W badge on desk = active worker seated at project"
        "</text>"
    )
    parts.append(
        '<text x="36" y="576" font-size="10" fill="#94a3b8">'
        "Personas &amp; Acronyms: PRO = Proposer · MAI = Maintainer · CON = Consumer · "
        "ARB = Arbiter · QA = Verification Gates (AST / ruff / pytest) · "
        "HITL = Human-in-the-Loop"
        "</text>"
    )

    parts.append("</svg>")
    return "\n".join(parts)


def wrap_office_svg_html(svg: str) -> str:
    """Wrap the 2D SVG floorplan in a clip-free container with browser fullscreen toggle."""
    return (
        "<!doctype html><html><head><meta charset='utf-8'><style>"
        "html,body{margin:0;padding:0;width:100%;height:100%;background:#0f172a;overflow:hidden}"
        ".wrap{position:relative;width:100%;height:100vh;display:flex;align-items:center;"
        "justify-content:center;background:#0f172a;border-radius:12px}"
        ".fs-btn{position:absolute;top:10px;right:12px;z-index:10;border:1px solid #475569;"
        "background:rgba(15,23,42,0.85);color:#e2e8f0;border-radius:6px;padding:4px 9px;"
        "font-size:12px;cursor:pointer;font-family:ui-sans-serif,system-ui,sans-serif}"
        ".fs-btn:hover{background:#334155}"
        "</style></head><body><div class='wrap'>"
        "<button class='fs-btn' id='fsBtn' title='Toggle monitor fullscreen'>⛶</button>"
        f"{svg}"
        "</div><script>"
        "const b=document.getElementById('fsBtn');"
        "b.addEventListener('click',()=>{"
        "if(!document.fullscreenElement){document.documentElement.requestFullscreen?.();}"
        "else{document.exitFullscreen?.();}});"
        "document.addEventListener('fullscreenchange',()=>{"
        "b.textContent=document.fullscreenElement?'✕':'⛶';});"
        "</script></body></html>"
    )

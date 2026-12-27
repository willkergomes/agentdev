"""Read-only portable `SKILL.md` loader (`project > global > builtin`, zero copying)."""

from .loader import BUILTIN_SKILLS, SkillLoader, parse_skill_markdown

__all__ = ["BUILTIN_SKILLS", "SkillLoader", "parse_skill_markdown"]

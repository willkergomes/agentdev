"""Pure domain taxonomy for contextual cosmic auto-naming of workers and personas."""

from __future__ import annotations

from collections.abc import Collection
from enum import StrEnum


class CosmicScale(StrEnum):
    """Celestial scale semantically aligned to a role's scope and responsibility."""

    GALAXY = "galaxy"
    STAR = "star"
    BLACK_HOLE = "black_hole"
    PLANET = "planet"
    MOON = "moon"
    COMET = "comet"


COSMIC_POOLS: dict[CosmicScale, tuple[str, ...]] = {
    CosmicScale.GALAXY: (
        "andromeda",
        "sombrero",
        "whirlpool",
        "triangulum",
        "centaurus",
        "cartwheel",
        "pinwheel",
        "messier-87",
    ),
    CosmicScale.STAR: (
        "sirius",
        "vega",
        "rigel",
        "altair",
        "polaris",
        "arcturus",
        "betelgeuse",
        "antares",
    ),
    CosmicScale.BLACK_HOLE: (
        "sagittarius-a",
        "cygnus-x1",
        "carina",
        "orion-nebula",
        "eagle-nebula",
        "crab-nebula",
        "helix-nebula",
    ),
    CosmicScale.PLANET: (
        "kepler",
        "saturn",
        "jupiter",
        "neptune",
        "mars",
        "venus",
        "mercury",
        "uranus",
    ),
    CosmicScale.MOON: (
        "europa",
        "titan",
        "io",
        "ganymede",
        "callisto",
        "enceladus",
        "phobos",
        "triton",
    ),
    CosmicScale.COMET: (
        "halley",
        "voyager",
        "cassini",
        "juno",
        "rosetta",
        "ceres",
        "vesta",
        "pioneer",
    ),
}

ROLE_COSMIC_DEFAULTS: dict[str, tuple[str, CosmicScale]] = {
    "ceo": ("ceo", CosmicScale.GALAXY),
    "cto": ("cto", CosmicScale.GALAXY),
    "cfo": ("cfo", CosmicScale.GALAXY),
    "pmo": ("pmo", CosmicScale.PLANET),
    "product_manager": ("pm", CosmicScale.PLANET),
    "architect": ("arch", CosmicScale.STAR),
    "developer": ("dev", CosmicScale.MOON),
    "doc_specialist": ("doc", CosmicScale.MOON),
    "tester": ("tst", CosmicScale.COMET),
    "qa": ("qa", CosmicScale.BLACK_HOLE),
    "devops": ("ops", CosmicScale.PLANET),
    "project_user_persona": ("usr", CosmicScale.COMET),
}


def generate_cosmic_worker_id(
    role_id: str,
    *,
    existing_ids: Collection[str] = (),
    short_prefix: str | None = None,
    scale: CosmicScale | None = None,
) -> str:
    """Return an unused `<role-short>-<cosmic-name>` identifier aligned to the role scale."""
    normalized_role = (role_id or "developer").strip().lower()
    default_prefix, default_scale = ROLE_COSMIC_DEFAULTS.get(
        normalized_role,
        (normalized_role[:4].replace("_", "") or "wrk", CosmicScale.MOON),
    )
    prefix = (short_prefix or default_prefix).strip().lower().replace(" ", "-")
    target_scale = scale or default_scale
    pool = COSMIC_POOLS[target_scale]
    taken = {item.strip().lower() for item in existing_ids if item and item.strip()}

    for name in pool:
        candidate = f"{prefix}-{name}"
        if candidate not in taken:
            return candidate

    suffix = 2
    while True:
        for name in pool:
            candidate = f"{prefix}-{name}-{suffix}"
            if candidate not in taken:
                return candidate
        suffix += 1

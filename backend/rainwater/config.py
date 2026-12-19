"""Reference configuration loader for the Rainwater Harvesting calculation engine.

Pure Python (no web or database imports). Loads screening-level reference coefficients
and seasonal groupings from ``backend/rainwater/norms.json``.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

NORMS_PATH = Path(__file__).resolve().with_name("norms.json")
PROVENANCE_TAGS: tuple[str, ...] = ("measured", "reference", "estimated", "simulated")
MONTH_NAMES: tuple[str, ...] = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)


@lru_cache(maxsize=1)
def load_rainwater_norms() -> dict[str, Any]:
    """Load and cache reference runoff coefficients and default loss assumptions."""
    return json.loads(NORMS_PATH.read_text(encoding="utf-8"))


def normalize_roof_type(roof_type: str) -> str:
    """Resolve user-provided roof type string or alias to a canonical key."""
    norms = load_rainwater_norms()
    key = roof_type.strip().lower().replace("-", "_").replace(" ", "_")
    aliases: dict[str, str] = norms.get("roof_type_aliases", {})
    return aliases.get(key, key)


def supported_roof_types() -> dict[str, dict[str, Any]]:
    """Return canonical roof type definitions with reference coefficients and sources."""
    return dict(load_rainwater_norms()["runoff_coefficients"])

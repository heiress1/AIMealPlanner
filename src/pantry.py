"""
Pantry carryover between weeks.

After a week's plan is cooked, whatever is left of each pack good (eggs,
cheese, milk, rice...) is saved here. The next week's shop subtracts it
before pricing, so only the remaining amount is bought.

Stored as {pantry_key: {dimension: amount in base units}}, e.g.
{"egg": {"count": 10}, "cheddar": {"mass": 150, "volume": 360}}. The same
leftover is kept in every dimension the package size gave, so it can be
matched against next week's recipes whichever unit they use.
Meat and produce are not carried over: they are assumed not to keep a week.
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PANTRY_PATH = ROOT / "data" / "pantry.json"
EPS = 1e-6


def load(path: Path = PANTRY_PATH) -> dict[str, dict[str, float]]:
    """Read the saved pantry. A missing or broken file means an empty pantry;
    amounts that are ~0 are dropped."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    return {str(k): {str(d): float(a) for d, a in v.items() if float(a) > EPS}
            for k, v in data.items() if isinstance(v, dict)}


def save(pantry: dict[str, dict[str, float]], path: Path = PANTRY_PATH) -> None:
    """Write the pantry, rounding amounts and dropping used-up items."""
    clean = {k: {d: round(a, 3) for d, a in v.items() if a > EPS}
             for k, v in pantry.items()}
    path.write_text(json.dumps({k: v for k, v in clean.items() if v}, indent=2), encoding="utf-8")


def clear(path: Path = PANTRY_PATH) -> None:
    """Empty the pantry (e.g. the leftovers were thrown out)."""
    save({}, path)


# Suffix shown after each kind of amount ("12", "150 g", "500 ml", ...).
UNIT_LABEL = {"count": "", "mass": " g", "volume": " ml", "slice": " slices", "can": " cans"}


def describe(amounts: dict[str, float]) -> str:
    """Human-readable leftover amount, preferring count, then mass, then volume."""
    for dim in ("count", "mass", "volume", "slice", "can"):
        if dim in amounts:
            value = round(amounts[dim], 0 if amounts[dim] >= 10 else 1)
            return f"{value:g}{UNIT_LABEL[dim]}"
    return ""

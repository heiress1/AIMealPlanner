"""
Live Flipp data through the bundled flipp CLI, with on-disk caching.

What Flipp provides (verified 2026-12-08 with `flyers list` / `items`):
- Flyers carry no store address. `flyers list --zip <postal>` returns, for
  every chain near that postal code, the flyer of the store Flipp picks for
  it (is_store_select). The postal code is therefore the "closest store"
  lookup; we filter that list down to the chains the user chose.
- Regular (non-sale) prices exist only as online listings, looked up with
  `unit-price` (which also gives each listing's package size). Among
  grocery chains mostly Walmart has them; a store with no listing of its
  own is priced at Walmart's listing, labelled as an estimate.
- Flyer items carry no package size field; a size is read from the name
  only when it is unambiguous (see quantities.size_in_name).
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from src.flipp_scraper import deals_from_results
from src.ingredient_matcher import match_ingredient, tokens

ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = ROOT / "data" / "flyer_cache"      # every Flipp answer is saved here
LOCALE = "en-ca"
LIST_MAX_AGE = timedelta(days=1)               # re-fetch the list of flyers daily
REGULAR_PRICE_MAX_AGE = timedelta(days=7)      # re-fetch regular prices weekly
REGULAR_PRICE_STORE = "Walmart"                # stand-in for stores with no online prices


class FlippError(RuntimeError):
    """Any failure talking to Flipp (CLI missing, timeout, bad answer)."""


class FlippLaunchError(FlippError):
    """The CLI process could not be started (e.g. Windows "insufficient system
    resources" when many lookups run at once). Worth retrying after a pause."""


def _exe() -> Path:
    """Path to the flipp CLI program in the project folder."""
    for name in ("flipp.exe.exe", "flipp.exe", "flipp-pp-cli.exe", "flipp-pp-cli"):
        if (ROOT / name).exists():
            return ROOT / name
    raise FlippError("flipp CLI not found in the project folder.")


def _run(*args: str, timeout: int = 90) -> dict:
    """Run one flipp CLI command and return its JSON output as a dict.
    Raises FlippLaunchError if the process can't start, FlippError otherwise."""
    cmd = [str(_exe()), *args, "--json", "--no-input", "--no-color"]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise FlippError(f"Flipp timed out: {' '.join(args)}") from exc
    except OSError as exc:
        raise FlippLaunchError(f"Could not start Flipp: {exc}") from exc
    out = proc.stdout.decode("utf-8", errors="replace")
    if proc.returncode != 0 or not out.strip():
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise FlippError(f"Flipp failed ({' '.join(args)}): {err[:300]}")
    return json.loads(out)


def normalize_postal(postal: str) -> str:
    """Postal code without spaces, upper case ("k1n 5g5" -> "K1N5G5"),
    so one postal code always has one cache file."""
    return re.sub(r"\s+", "", str(postal)).upper()


def _now() -> datetime:
    """Current time in UTC (cache timestamps are stored in UTC)."""
    return datetime.now(timezone.utc)


def _parse_time(value: str) -> datetime:
    """An ISO timestamp string from the cache or Flipp as a datetime."""
    return datetime.fromisoformat(value)


def _read_json(path: Path):
    """A cache file's contents, or None if it is missing or unreadable."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None


def _write_json(path: Path, data) -> None:
    """Save data to a cache file, creating the folder if needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _slug(text: str) -> str:
    """A store name as a safe file-name part: "Longo's" -> "longo_s"."""
    return re.sub(r"[^a-z0-9]+", "_", text.casefold()).strip("_")


# ---------------------------------------------------------------- flyer list

def list_flyers(postal: str, refresh: bool = False) -> list[dict]:
    """All active flyers Flipp shows for a postal code (cached for a day)."""
    postal = normalize_postal(postal)
    path = CACHE_DIR / f"list_{postal}.json"
    cached = _read_json(path)
    # Use the saved list if it is less than a day old.
    if (not refresh and cached
            and _now() - _parse_time(cached["fetched_at"]) < LIST_MAX_AGE):
        return cached["flyers"]
    data = _run("flyers", "list", "--zip", postal, "--locale", LOCALE)
    flyers = data.get("results", {}).get("flyers", [])
    _write_json(path, {"fetched_at": _now().isoformat(), "flyers": flyers})
    return flyers


def _is_grocery(flyer: dict) -> bool:
    """True for grocery flyers (not electronics, pharmacy-only, etc.)."""
    return "Groceries" in (flyer.get("categories") or [])


def grocery_stores(postal: str) -> list[str]:
    """Names of chains near the postal code that have a grocery flyer."""
    names = {f["merchant"].strip() for f in list_flyers(postal) if _is_grocery(f)}
    return sorted(names, key=str.casefold)


def store_flyers(postal: str, store: str) -> list[dict]:
    """The grocery flyers of one chain, as Flipp selects them for the postal code."""
    key = store.strip().casefold()
    return [f for f in list_flyers(postal)
            if f["merchant"].strip().casefold() == key and _is_grocery(f)]


# ------------------------------------------------------------- flyer items

def get_store_deals(postal: str, store: str) -> tuple[pd.DataFrame, str | None]:
    """A chain's current flyer items as a deals DataFrame, plus the date the
    flyer expires. Uses the saved copy unless it has expired."""
    postal = normalize_postal(postal)
    path = CACHE_DIR / f"flyer_{postal}_{_slug(store)}.json"
    cached = _read_json(path)
    # The saved flyer is good until the flyer itself expires.
    if cached and _now() <= _parse_time(cached["valid_to"]):
        return deals_from_results(cached["results"], store), cached["valid_to"]

    flyers = store_flyers(postal, store)
    if cached:  # saved flyer expired: the list may also be stale
        flyers = [f for f in list_flyers(postal, refresh=True)
                  if f["merchant"].strip().casefold() == store.strip().casefold()
                  and _is_grocery(f)]
    if not flyers:
        return deals_from_results([], store), None

    results = []
    for flyer in flyers:  # some chains run several grocery flyers at once
        results.extend(_run("flyers", "items", str(flyer["id"])).get("results", []))
    valid_to = min(f["valid_to"] for f in flyers)  # refresh when the first one ends
    _write_json(path, {
        "store": store, "postal": postal, "valid_to": valid_to,
        "flyer_ids": [f["id"] for f in flyers], "fetched_at": _now().isoformat(),
        "results": results,
    })
    return deals_from_results(results, store), valid_to


# ---------------------------------------------------------- regular prices

def _search_query(ingredient: str) -> str:
    """The ingredient's key words, sorted: the Flipp search text and the
    cache key, so "large eggs" and "eggs, large" share one lookup."""
    return " ".join(sorted(tokens(ingredient)))


LISTINGS_PER_STORE = 8  # cheapest matching listings kept per store and ingredient


def _lookup_listings(postal: str, ingredient: str) -> dict[str, list[dict]]:
    """
    Regular-price listings for one ingredient, per store, from Flipp's
    `unit-price` command (Flipp's per-unit lookup). It returns flyer and
    online listings with the package size Flipp parsed from the name; only
    online listings (no flyer_id) are kept here, because they are the
    store's everyday price. Flyer sales come from the flyers themselves.
    """
    query = _search_query(ingredient)
    if not query:
        return {}
    data = _run("unit-price", query, "--zip", postal, "--locale", LOCALE, "--limit", "500")
    rows = []
    for x in data.get("results") or []:
        if x.get("flyer_id") or not x.get("price"):
            continue  # flyer sale or no price: not a regular price
        unit = x.get("unit_price") or {}
        rows.append({"item_name": x.get("name", ""), "price": float(x["price"]),
                     "merchant": (x.get("merchant") or "").strip(),
                     "unit": unit.get("unit"), "size": unit.get("size"),
                     "unit_value": unit.get("value")})
    if not rows:
        return {}
    # Keep only listings that really are this ingredient, cheapest first.
    matched = match_ingredient(ingredient, pd.DataFrame(rows), require_head=True)
    out: dict[str, list[dict]] = {}  # store -> its cheapest matching listings
    for _, r in matched.iterrows():
        bucket = out.setdefault(r["merchant"], [])
        if len(bucket) < LISTINGS_PER_STORE:
            bucket.append({"item": str(r["item_name"]), "price": float(r["price"]),
                           "unit": r["unit"] if isinstance(r["unit"], str) else None,
                           "size": float(r["size"]) if pd.notna(r["size"]) else None,
                           "unit_value": float(r["unit_value"]) if pd.notna(r["unit_value"]) else None})
    return out


LISTING_BATCH = 40  # lookups per batch; the cache is saved after each batch


def store_listings(postal: str, ingredients: list[str], progress=None) -> dict[str, dict[str, list[dict]]]:
    """
    {ingredient: {store: [listing, ...]}} of regular-price online listings,
    cached for a week. A store missing from an ingredient's dict has no
    listing of its own (only Walmart and a few others sell online through
    Flipp); callers fall back to REGULAR_PRICE_STORE as an estimate.

    progress(done, total): optional callback after each batch of lookups.
    """
    postal = normalize_postal(postal)
    path = CACHE_DIR / f"listings_{postal}.json"
    cache = _read_json(path) or {}
    # Drop saved lookups older than a week; look those up again.
    fresh = {k: v for k, v in cache.items()
             if _now() - _parse_time(v["fetched_at"]) < REGULAR_PRICE_MAX_AGE}

    todo = sorted({i for i in ingredients if _search_query(i) not in fresh})

    def fetch(ing):
        """Look up one ingredient. Returns (ingredient, listings, succeeded)."""
        # A launch failure (too many processes at once) is retried after a
        # pause; other failures (network, CLI errors) are retried next time.
        for attempt in range(3):
            try:
                return ing, _lookup_listings(postal, ing), True
            except FlippLaunchError:
                time.sleep(1.0 + attempt)
            except FlippError:
                break
        return ing, {}, False

    # Look up in batches, 4 at a time, saving after each batch so an
    # interrupted run keeps what it already found.
    for start in range(0, len(todo), LISTING_BATCH):
        batch = todo[start:start + LISTING_BATCH]
        with ThreadPoolExecutor(max_workers=4) as pool:
            for ing, found, ok in pool.map(fetch, batch):
                if ok:
                    fresh[_search_query(ing)] = {"fetched_at": _now().isoformat(), "stores": found}
        _write_json(path, fresh)
        if progress:
            progress(start + len(batch), len(todo))
    return {i: fresh.get(_search_query(i), {}).get("stores") or {} for i in ingredients}

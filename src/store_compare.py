"""
Price a meal plan at each selected store, ingredient by ingredient.

Two ways to shop are priced for every plan:
- One store: the full weekly shop at each store on its own
  ("cost if you shop only at <store>"). The cheapest store is the one with
  the lowest dollar total, even if it has no price for some items (those
  are left out of its total, not penalized).
- Several stores: the cheapest way to split the week's recipes across the
  stores, priced as one pooled shop. An ingredient a recipe's store does
  not sell is bought at another store that does. Weekly pack goods (eggs,
  cheese, milk...) are bought once, at whichever visited store sells them
  cheapest. The split total is capped at the cheapest store's total: if
  splitting would cost more, the split is just the cheapest store's bill.

Prices: the store's flyer sale price when the item is on its flyer;
otherwise the store's own regular listing (Flipp `unit-price`); otherwise
Walmart's listing as an estimate. Package sizes come from the listing when
it states one, else from the assumed sizes in src/quantities.py.

Saved pantry leftovers (src/pantry.py) are subtracted before pricing.
"""
from __future__ import annotations

import itertools
import logging
import math

import pandas as pd

from src.flipp_client import REGULAR_PRICE_STORE
from src.ingredient_matcher import generic_name, match_ingredient
from src.milp import is_pantry_staple
from src.quantities import (PACK, amount_needed, classify, fallback_packages,
                            listing_size, package_contents, pantry_key, portion_text)

# Labels for where a price came from, shown in the shopping list.
ON_SALE = "on sale"
REGULAR = "regular price"
REGULAR_EST = "regular price (est.)"  # Walmart's price standing in for the store
NO_PRICE = "no price found"
EPS = 1e-9  # tolerance for floating-point comparisons
log = logging.getLogger(__name__)


def priced_ingredients(ingredients: list[str]) -> list[str]:
    """Ingredients that cost money (pantry staples are assumed on hand)."""
    return [i for i in ingredients if not is_pantry_staple(i)]


# ------------------------------------------------------------------ cells

def _packages(ing: str, need: tuple[str, float] | None, cooks: int,
              contents: dict[str, float]) -> tuple[float, bool]:
    """(packages needed, weekly_floor). weekly_floor marks a pack good whose
    amount could not be read: one package is assumed to cover the week."""
    if need and contents.get(need[0]):
        return need[1] * cooks / contents[need[0]], False
    packages, per_cooking = fallback_packages(classify(ing))
    return (packages * cooks, False) if per_cooking else (0.0, True)


def _week_cost(ing: str, uses: list[tuple[tuple[str, float] | None, int]],
               price: float, contents: dict[str, float]) -> float:
    """Cost of buying enough whole packages of one product for every use of
    the ingredient this week (at least one package if it is used at all)."""
    pk, floor = 0.0, False
    for need, cooks in uses:
        p, f = _packages(ing, need, cooks, contents)
        pk += p
        floor |= f
    return price * max(math.ceil(pk - EPS), 1 if floor or pk > 0 else 0)


def _choose_listing(ing: str, listings: list[dict], uses) -> tuple[dict, dict, bool]:
    """The listing that makes the week's need cheapest (a 473 ml milk is
    not used to price 2 L of milk when a 2 L jug is listed)."""
    best = None
    for listing in listings:
        stated = listing_size(listing.get("unit"), listing.get("size"))
        contents, sized = package_contents(ing, listing["item"], stated)
        cost = _week_cost(ing, uses, listing["price"], contents)
        if best is None or cost < best[0] - EPS:
            best = (cost, listing, contents, sized)
    return best[1], best[2], best[3]


def _find(ing: str, search: str, store: str, deals: pd.DataFrame,
          store_listings: dict[str, list[dict]], uses, walmart: bool) -> dict | None:
    """One search name at one store: its flyer, then its own regular listing,
    then (if walmart) Walmart's listing as an estimate."""
    if not deals.empty:
        match = match_ingredient(search, deals)
        if not match.empty:
            item = str(match.iloc[0]["item_name"])
            contents, sized = package_contents(ing, item)
            return {"label": ON_SALE, "item": item, "unit_price": float(match.iloc[0]["price"]),
                    "contents": contents, "sized": sized}
    own = store_listings.get(store)
    est = store_listings.get(REGULAR_PRICE_STORE) if walmart else None
    listings = own or est
    if listings:
        listing, contents, sized = _choose_listing(ing, listings, uses)
        return {"label": REGULAR if own else REGULAR_EST, "item": listing["item"],
                "unit_price": listing["price"], "contents": contents, "sized": sized}
    return None


def _cell(ing: str, store: str, deals: pd.DataFrame, food_listings: dict[str, list[dict]],
          uses, generic_listings: dict[str, list[dict]] | None = None) -> dict:
    """
    Price one ingredient at one store, trying in order:
      0. the store itself (flyer sale, then its own regular listing);
      1. the same ingredient at Walmart (regular price, as an estimate);
      2. drop the variety ("day-old bread" -> "bread");
      3. the generic name at the store, then at Walmart.
    "no price found" only when every step fails; `reason` says which did.
    """
    found = _find(ing, ing, store, deals, food_listings, uses, walmart=True)
    if found:
        return {**found, "via": None}
    failed = [f"not at {store} or Walmart (step 1)"]
    generic, why_not = generic_name(ing)
    if generic is None:
        failed.append(f"no generic name to try: {why_not} (step 2)")
    else:
        found = _find(ing, generic, store, deals, generic_listings or {}, uses, walmart=True)
        if found:
            return {**found, "via": f'generic "{generic}"'}
        failed.append(f'generic "{generic}" not at {store} or Walmart (step 3)')
    return {"label": NO_PRICE, "item": None, "unit_price": None, "contents": {},
            "sized": False, "via": None, "reason": "; ".join(failed)}


def lookup_names(ingredients: list[str]) -> list[str]:
    """Names to look up regular prices for: each priced ingredient and,
    for the step-2 fallback, its generic name."""
    names = set()
    for ing in priced_ingredients(ingredients):
        names.add(ing)
        generic, _ = generic_name(ing)
        if generic:
            names.add(generic)
    return sorted(names)


# ---------------------------------------------------------------- pooling

def _price_pool(entries: list[dict], pantry: dict[str, dict[str, float]]) -> dict:
    """
    Price a set of purchase entries (one per recipe ingredient at the store
    it is bought from). Entries for the same product at the same store are
    pooled and rounded up to whole packages once (purchase timing rule),
    after subtracting saved pantry leftovers for pack goods.

    Returns {"total", "missing", "purchases": [...], "pantry_after": {...}}.
    """
    stock = {k: dict(v) for k, v in pantry.items()}
    groups: dict[tuple, dict] = {}
    missing = 0
    unpriced: dict[str, str] = {}
    for e in entries:
        cell = e["cell"]
        if cell["unit_price"] is None:
            missing += 1
            unpriced.setdefault(e["ingredient"], cell.get("reason", ""))
            continue
        label = cell["label"] + (f" ({cell['via']})" if cell.get("via") else "")
        g = groups.setdefault((e["store"], cell["item"]), {
            "store": e["store"], "item": cell["item"], "price": cell["unit_price"],
            "label": label, "contents": cell["contents"], "sized": cell["sized"],
            "kind": e["kind"], "pkey": e["pkey"], "need": 0.0, "floor": False,
            "ingredients": []})
        g["need"] += e["packages"]
        g["floor"] |= e["weekly_floor"]
        if e["ingredient"] not in g["ingredients"]:
            g["ingredients"].append(e["ingredient"])

    total, purchases, leftovers = 0.0, [], {}
    for g in groups.values():
        need, from_pantry = g["need"], 0.0
        known = not g["floor"]
        if g["kind"] == PACK and known and need > 0 and g["pkey"] in stock:
            have = stock[g["pkey"]]
            dim = next((d for d in have if g["contents"].get(d)), None)
            if dim:
                from_pantry = min(need, have[dim] / g["contents"][dim])
                for d in list(have):
                    if g["contents"].get(d):
                        have[d] -= from_pantry * g["contents"][d]
                    else:  # amount in this unit can no longer be tracked
                        have.pop(d)
        to_buy = need - from_pantry
        packs = max(math.ceil(to_buy - EPS), 1 if g["floor"] else 0)
        cost = g["price"] * packs
        total += cost
        if g["kind"] == PACK and known:
            spare = packs - to_buy
            if spare > EPS:
                left = leftovers.setdefault(g["pkey"], {})
                for d, size in g["contents"].items():
                    left[d] = left.get(d, 0.0) + spare * size
        purchases.append({
            "Store": g["store"], "Item": g["item"], "Packages": packs,
            "Price": g["price"], "Cost": cost, "Price type": g["label"],
            "Package size": "from listing" if g["sized"] else "assumed",
            "For": ", ".join(g["ingredients"]),
            "From pantry": round(from_pantry, 2),
        })

    pantry_after = {k: {d: a for d, a in v.items() if a > 1e-6} for k, v in stock.items()}
    for k, v in leftovers.items():
        slot = pantry_after.setdefault(k, {})
        for d, a in v.items():
            slot[d] = slot.get(d, 0.0) + a
    pantry_after = {k: v for k, v in pantry_after.items() if v}
    purchases.sort(key=lambda p: (p["Store"], p["Item"]))
    return {"total": total, "missing": missing, "purchases": purchases,
            "pantry_after": pantry_after,
            "unpriced": [{"Ingredient": i, "Why no price": r} for i, r in unpriced.items()]}


# --------------------------------------------------------------- the plan

def compare_plan(recipes: list[dict], store_deals: dict[str, pd.DataFrame],
                 listings: dict[str, dict[str, list[dict]]],
                 pantry: dict[str, dict[str, float]] | None = None) -> dict:
    """
    recipes:  [{"id", "ingredients", "lines", "cooks"}] for one plan.
    listings: flipp_client.store_listings() output ({} without a postal code).
    pantry:   saved leftovers to use up first.

    Returns {
      "recipes": {rid: {"rows", "totals", "cheapest"}},  # each recipe on its own
      "totals":  {store: {"total", "missing", "purchases", "pantry_after"}},
      "cheapest": store | None,                          # cheapest overall store
      "multi":   {"total", "missing", "assignment", "by_store", "purchases", "pantry_after"},
    }
    """
    stores = list(store_deals)
    pantry = pantry or {}

    # The week's uses of each food (lines naming the same food, like "eggs"
    # and "large eggs", share one product per store), for choosing sizes.
    lines_of = []
    uses: dict[str, list] = {}
    names_of: dict[str, list[str]] = {}
    for rec in recipes:
        cooks = max(1, int(rec["cooks"]))
        lines = rec.get("lines") or [None] * len(rec["ingredients"])
        for ing, line in zip(rec["ingredients"], lines):
            if is_pantry_staple(ing):
                continue
            need = amount_needed(line)
            key = pantry_key(ing)
            lines_of.append((rec["id"], ing, line, need, cooks))
            uses.setdefault(key, []).append((need, cooks))
            if ing not in names_of.setdefault(key, []):
                names_of[key].append(ing)

    def merged_listings(key):
        """Regular-price listings for every recipe name of one food, by store."""
        merged: dict[str, list[dict]] = {}
        for ing in names_of[key]:
            for store, items in (listings.get(ing) or {}).items():
                merged.setdefault(store, []).extend(items)
        return merged

    # Price each food once per store ("cell"): which product, at what price.
    cells = {}
    for key in uses:
        food_listings = merged_listings(key)
        generic, _ = generic_name(names_of[key][0])
        generic_listings = listings.get(generic) or {} if generic else {}
        for s in stores:
            cells[(key, s)] = _cell(names_of[key][0], s, store_deals[s], food_listings,
                                    uses[key], generic_listings)

    # One purchase entry per ingredient line and store: the cell plus how
    # many packages this line needs. _price_pool adds entries up.
    entries: dict[tuple, dict] = {}  # (line index, store) -> entry
    for idx, (rid, ing, line, need, cooks) in enumerate(lines_of):
        for s in stores:
            cell = cells[(pantry_key(ing), s)]
            packages, floor = _packages(ing, need, cooks, cell["contents"])
            entries[(idx, s)] = {"rid": rid, "ingredient": ing, "amount": line, "store": s,
                                 "cell": cell, "kind": classify(ing), "pkey": pantry_key(ing),
                                 "packages": packages, "weekly_floor": floor}

    # Each recipe on its own, at each store (no pantry, no pooling with
    # other recipes): shown per recipe in the app, and a starting point for
    # the split search when there are too many splits to try them all.
    out = {}
    for rec in recipes:
        idxs = [i for i, l in enumerate(lines_of) if l[0] == rec["id"]]
        rows, totals = [], {}
        for s in stores:
            priced = _price_pool([entries[(i, s)] for i in idxs], {})
            totals[s] = {"total": priced["total"], "missing": priced["missing"]}
        for i in idxs:
            row = {"ingredient": lines_of[i][1], "amount": lines_of[i][2],
                   "kind": classify(lines_of[i][1]), "stores": {}}
            for s in stores:
                e = entries[(i, s)]
                cell = dict(e["cell"])
                cell["packages"] = max(1, math.ceil(e["packages"] - EPS))
                cell["cost"] = (cell["unit_price"] * cell["packages"]
                                if cell["unit_price"] is not None else None)
                row["stores"][s] = cell
            rows.append(row)
        out[rec["id"]] = {"rows": rows, "totals": totals, "cheapest": cheapest_store(totals)}

    # One store for everything.
    plan_totals = {s: _price_pool([entries[(i, s)] for i in range(len(lines_of))], pantry)
                   for s in stores}
    cheapest = cheapest_store(plan_totals)

    try:
        multi = _multi_shop(recipes, lines_of, entries, out, stores, pantry)
    except Exception:  # hard case: fall back to the cheapest store's bill
        log.exception("Split-store total could not be computed; using %s", cheapest)
        multi = None
    # Cap: the split total is never more than the cheapest single store. When
    # the split comes out higher (or failed), shopping only at the cheapest
    # store IS the best split, so its bill is used as the split.
    if cheapest and (multi is None or multi["total"] > plan_totals[cheapest]["total"] + EPS):
        multi = {**plan_totals[cheapest],
                 "assignment": {rec["id"]: cheapest for rec in recipes},
                 "by_store": {cheapest: plan_totals[cheapest]["total"]},
                 "capped": True}
    _check_totals(plan_totals, cheapest, multi)
    return {"recipes": out, "totals": plan_totals, "cheapest": cheapest, "multi": multi}


def _check_totals(totals, cheapest, multi) -> None:
    """Log an error if the labels would not match the dollar amounts."""
    if not totals:
        return
    lowest = min(t["total"] for t in totals.values())
    if cheapest is None or totals[cheapest]["total"] > lowest + EPS:
        log.error("Cheapest-store label %r ($%s) is not the lowest total ($%.2f).",
                  cheapest, totals.get(cheapest, {}).get("total"), lowest)
    if multi is None or multi["total"] > lowest + EPS:
        log.error("Split-store total $%s is above the lowest store total $%.2f.",
                  None if multi is None else round(multi["total"], 2), lowest)


# Up to this many recipe-to-store splits are all tried (3 stores x 7 recipes
# = 2187). Beyond that, a local search starts from every single-store split.
MAX_SPLITS = 2500


def _multi_shop(recipes, lines_of, entries, per_recipe, stores, pantry) -> dict:
    """
    The cheapest way to split the plan's recipes across the stores.

    Each split (recipe -> store) is priced as one pooled shop, the same way
    a single store is priced, so packages shared by recipes at the same
    store are counted once. Splits are compared by dollar total. An
    ingredient a recipe's store does not sell is bought at another store,
    which can make a split dearer than a single store that simply leaves
    that item out; compare_plan then caps the split at the cheapest store.
    """
    rids = [rec["id"] for rec in recipes]
    pack_lines: dict[str, list[int]] = {}
    other_lines: list[tuple[int, str]] = []
    # Pack goods are bought once for the week, so they are placed per food,
    # not per recipe; everything else follows its recipe's store.
    for idx, (rid, ing, *_rest) in enumerate(lines_of):
        if classify(ing) == PACK:
            pack_lines.setdefault(pantry_key(ing), []).append(idx)
        else:
            other_lines.append((idx, rid))

    def line_cost(idx, s):
        """Cost of one ingredient line bought on its own at store s, or None
        if s has no price for it."""
        e = entries[(idx, s)]
        price = e["cell"]["unit_price"]
        return None if price is None else price * max(1, math.ceil(e["packages"] - EPS))

    def shop(assignment):
        """Price one split {recipe id: store} as a pooled shop.
        Returns (score for ranking splits, the priced shop)."""
        visiting = set(assignment.values())
        chosen = []
        for idx, rid in other_lines:
            store = assignment[rid]
            if line_cost(idx, store) is None:
                # Not sold at the recipe's store: buy it where it is cheapest,
                # preferring a store that is being visited anyway.
                sold = [s for s in stores if line_cost(idx, s) is not None]
                if sold:
                    near = [s for s in sold if s in visiting] or sold
                    store = min(near, key=lambda s: line_cost(idx, s))
                    visiting.add(store)
            chosen.append(entries[(idx, store)])
        for key, idxs in pack_lines.items():
            best = None
            # Weekly pack goods: the cheapest visited store; another store
            # only if no visited store has a price for them.
            for pool in ([s for s in stores if s in visiting], stores):
                for s in pool:
                    group = [entries[(i, s)] for i in idxs]
                    priced = _price_pool(group, {key: pantry[key]} if key in pantry else {})
                    score = (priced["missing"], priced["total"])
                    if best is None or score < best[0]:
                        best = (score, group)
                if best and best[0][0] == 0:
                    break
            chosen.extend(best[1])
        priced = _price_pool(chosen, pantry)
        n_stores = len({p["Store"] for p in priced["purchases"]})
        # Splits are ranked by dollar total only (fewer stores breaks a tie).
        return (round(priced["total"], 2), n_stores), priced

    if not rids:
        priced = _price_pool([], pantry)
        return {**priced, "assignment": {}, "by_store": {}}

    best = None
    if len(stores) ** len(rids) <= MAX_SPLITS:
        for combo in itertools.product(stores, repeat=len(rids)):
            assignment = dict(zip(rids, combo))
            score, priced = shop(assignment)
            if best is None or score < best[0]:
                best = (score, priced, assignment)
    else:
        # Too many splits: improve one recipe at a time, starting from each
        # single store and from each recipe's own cheapest store.
        starts = [{rid: s for rid in rids} for s in stores]
        starts.append({rid: per_recipe[rid]["cheapest"] or stores[0] for rid in rids})
        for assignment in starts:
            score, priced = shop(assignment)
            improved = True
            while improved:
                improved = False
                for rid in rids:
                    for s in stores:
                        if s == assignment[rid]:
                            continue
                        trial = {**assignment, rid: s}
                        t_score, t_priced = shop(trial)
                        if t_score < score:
                            assignment, score, priced, improved = trial, t_score, t_priced, True
            if best is None or score < best[0]:
                best = (score, priced, assignment)

    _, priced, assignment = best
    # How much is spent at each store, for the breakdown shown in the app.
    by_store: dict[str, float] = {}
    for p in priced["purchases"]:
        by_store[p["Store"]] = by_store.get(p["Store"], 0.0) + p["Cost"]
    return {**priced, "assignment": assignment, "by_store": by_store}


def cheapest_store(totals: dict[str, dict]) -> str | None:
    """The store with the lowest displayed dollar total. Unpriced items are
    not penalized: a store's total is the plain sum of the items it has."""
    if not totals:
        return None
    return min(totals, key=lambda s: totals[s]["total"])


def comparison_table(result: dict) -> pd.DataFrame:
    """One recipe: ingredients as rows, one price column per store, plus a total row."""
    stores = list(result["totals"])
    records = []
    for row in result["rows"]:
        rec = {"Ingredient": portion_text(row.get("amount"), row["ingredient"]),
               "Bought": "weekly (shared)" if row.get("kind") == PACK else "per recipe"}
        for s in stores:
            c = row["stores"][s]
            size_note = "" if c.get("sized") else ", size assumed"
            via = f", {c['via']}" if c.get("via") else ""
            rec[s] = (f"${c['cost']:.2f} · {c['packages']} × {c['label']} ({c['item']}{via}{size_note})"
                      if c["cost"] is not None else f"{NO_PRICE}: {c.get('reason', '')}")
        records.append(rec)
    total = {"Ingredient": "TOTAL", "Bought": ""}
    for s in stores:
        t = result["totals"][s]
        total[s] = f"${t['total']:.2f}" + (f" (+{t['missing']} unpriced)" if t["missing"] else "")
    records.append(total)
    return pd.DataFrame(records)

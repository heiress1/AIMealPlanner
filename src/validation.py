"""
Validation: does the planner do better than planning without it?

Baseline shopper (no planner): picks `recipes_per_week` recipes at random
from the whole recipe database, without looking at the sale flyers, eats
them in rotation (meal 1 = recipe A, meal 2 = recipe B, ...) and buys all
the groceries at one store. Two variants:
  * "random store":   one of the chosen stores, picked at random
  * "cheapest store": the chosen store with the lowest total for those
                      recipes (they compare stores, but not recipes)

Both the baseline weeks and the planner's plans are measured the same way:
  1. Nutrition: every day's totals against the same daily goal ranges the
     planner uses (app_common.goal_ranges), and how far outside them.
  2. Budget: the full shop (flyer price where the item is on sale at that
     store, regular price otherwise; same pricing code as the planner)
     against the plan budget (weekly budget ÷ 7 × days).
"""
import math
import random
from collections import Counter

NUTRIENTS = ["calories", "protein_g", "fiber_g", "fat_g", "carbs_g"]
# Scenario names (also the labels shown on the Validation page).
RANDOM_STORE = "Random recipes, random store"
CHEAPEST_STORE = "Random recipes, cheapest store"
PLANNER = "Meal planner"
SCENARIOS = [RANDOM_STORE, CHEAPEST_STORE, PLANNER]


def rotation_schedule(recipe_ids, days, meals_per_day):
    """Meals in rotation: A, B, C, A, B, C, ... across every slot."""
    flat = [recipe_ids[i % len(recipe_ids)] for i in range(days * meals_per_day)]
    return [flat[d * meals_per_day:(d + 1) * meals_per_day] for d in range(days)]


def nutrition_by_day(schedule, recipes_df):
    """Daily totals: each meal is one serving (per-serving values)."""
    by_id = recipes_df.set_index("id")
    per_serving = {rid: {n: float(by_id.loc[rid, n]) for n in NUTRIENTS}
                   for rid in {r for day in schedule for r in day}}
    return [{n: sum(per_serving[r][n] for r in day) for n in NUTRIENTS} for day in schedule]


def random_week(recipes_df, rng, n_recipes, days, meals_per_day):
    """A week planned without the planner: random recipes (distinct titles),
    cooked as often as the rotation needs."""
    # One id per distinct title, so a week never has the same dish twice.
    titles = recipes_df.assign(_t=recipes_df["name"].astype(str).str.casefold().str.strip())
    pool = titles.drop_duplicates("_t")["id"].tolist()
    ids = rng.sample(pool, min(n_recipes, len(pool)))
    schedule = rotation_schedule(ids, days, meals_per_day)
    eaten = Counter(r for day in schedule for r in day)  # servings eaten per recipe
    servings = recipes_df.set_index("id")["servings"]
    # Cook each recipe enough times to cover the servings eaten.
    cooks = {rid: math.ceil(eaten[rid] / max(1, int(servings.loc[rid]))) for rid in ids}
    return {"selected_recipes": ids, "cooks": cooks, "servings_eaten": dict(eaten),
            "schedule": schedule, "nutrition_by_day": nutrition_by_day(schedule, recipes_df)}


def nutrition_check(days_nutrition, goals):
    """How a schedule does against the daily goals.
    goals: [(nutrient, label, low, high, unit)] with None = no bound.
    Returns met (every goal on every day), days_met, and per goal the share
    of days met and the average daily distance outside the range (0 when
    inside), plus the average daily value."""
    per_goal = {}
    day_ok = [True] * len(days_nutrition)
    for key, label, low, high, unit in goals:
        gaps = []
        for i, day in enumerate(days_nutrition):
            v = day[key]
            # How far outside the range: below the floor or above the ceiling.
            gap = (low - v) if (low is not None and v < low - 1e-6) else \
                  (v - high) if (high is not None and v > high + 1e-6) else 0.0
            gaps.append(gap)
            if gap > 0:
                day_ok[i] = False
        n = len(gaps) or 1
        per_goal[key] = {"label": label, "unit": unit,
                         "days_met": sum(g == 0 for g in gaps) / n,
                         "avg_gap": sum(gaps) / n,
                         "avg_value": sum(d[key] for d in days_nutrition) / n,
                         "low": low, "high": high}
    return {"met": all(day_ok) and bool(days_nutrition), "days_met": sum(day_ok),
            "days": len(days_nutrition), "goals": per_goal}


def evaluate(scenario, plan, cost, missing, store, budget, goals, recipe_names):
    """One row of results: a week under one scenario."""
    check = nutrition_check(plan["nutrition_by_day"], goals)
    row = {
        "scenario": scenario,
        "recipes": ", ".join(recipe_names.get(r, str(r)) for r in plan["selected_recipes"]),
        "store": store,
        "cost": cost,
        "unpriced": missing,
        "under_budget": cost is not None and cost <= budget + 1e-9,
        "over_by": max(0.0, cost - budget) if cost is not None else None,
        "nutrition_met": check["met"],
        "days_met": check["days_met"],
        "days": check["days"],
    }
    for key, g in check["goals"].items():
        row[f"{key}_avg"] = g["avg_value"]
        row[f"{key}_gap"] = g["avg_gap"]
    # Both = this week met nutrition AND budget (not an average of the two).
    row["both"] = row["nutrition_met"] and row["under_budget"]
    return row


def baseline_weeks(recipes_df, n_weeks, seed, n_recipes, days, meals_per_day):
    """n_weeks random weeks. The same seed always gives the same weeks."""
    rng = random.Random(seed)
    return [random_week(recipes_df, rng, n_recipes, days, meals_per_day) for _ in range(n_weeks)]


def summarize(rows, goals):
    """Per scenario: share of weeks meeting nutrition / budget / both, cost,
    and how far from the goals the weeks that missed them were."""
    out = {}
    for scenario in SCENARIOS:
        rs = [r for r in rows if r["scenario"] == scenario]
        if not rs:
            continue
        n = len(rs)
        costs = [r["cost"] for r in rs if r["cost"] is not None]
        over = [r["over_by"] for r in rs if r["over_by"]]
        s = {"weeks": n,
             "nutrition_met": sum(r["nutrition_met"] for r in rs) / n,
             "under_budget": sum(r["under_budget"] for r in rs) / n,
             "both": sum(r["both"] for r in rs) / n,
             "avg_cost": sum(costs) / len(costs) if costs else None,
             "avg_over_by": sum(over) / len(over) if over else 0.0,
             "with_unpriced": sum(bool(r["unpriced"]) for r in rs),
             "avg_days_met": sum(r["days_met"] / max(1, r["days"]) for r in rs) / n,
             "gaps": {}}
        # Per goal: how often it was missed, and by how much on average.
        for key, label, low, high, unit in goals:
            missed = [r[f"{key}_gap"] for r in rs if r[f"{key}_gap"] > 0]
            s["gaps"][key] = {"label": label, "unit": unit,
                              "weeks_missed": len(missed) / n,
                              "avg_gap_when_missed": sum(missed) / len(missed) if missed else 0.0}
        out[scenario] = s
    return out

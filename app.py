import json
import math
from pathlib import Path
from datetime import date
from PIL import Image

import pandas as pd
import streamlit as st

from src import flipp_client, pantry
from src.flipp_scraper import load_flipp_deals
from src.quantities import portion_text
from src.store_compare import comparison_table, compare_plan, lookup_names
from src.milp import solve_basket
from src.rating_model import RatingStore
from src.recipe_loader import load_recipes
from src.vision.leftover_detector import LeftoverDetector


ROOT = Path(__file__).resolve().parent
WASTE_PENALTIES_PATH = ROOT / "data" / "waste_penalties.json"
COOKED_PLAN_PATH = ROOT / "data" / "cooked_plan.json"

ONE_STORE = "One store: the cheapest overall"
MULTI_STORE = "Several stores: the cheapest store for each recipe"
SETTING_DEFAULTS = {"budget": 50.0, "calories": 1600, "protein": 40}
MAX_CANDIDATES = 20  # candidate plans priced against the budget per build
# Candidates priced per relaxed goal when looking for which goals to loosen.
LOOSEN_CANDIDATES = 8


def load_cooked_plan() -> dict | None:
    try:
        return json.loads(COOKED_PLAN_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None


def load_waste_penalties() -> dict[str, float]:
    try:
        return {str(k): float(v) for k, v in json.loads(WASTE_PENALTIES_PATH.read_text()).items()}
    except (FileNotFoundError, ValueError):
        return {}


def save_waste_penalties(penalties: dict[str, float]) -> None:
    WASTE_PENALTIES_PATH.write_text(json.dumps(penalties, indent=2))

st.set_page_config(page_title="AI Meal Planner", page_icon="🥗", layout="wide")
st.title("🥗 AI Meal Planner")
st.caption("Build a weekly meal plan from recipes and your local grocery flyers.")

month_key = date.today().strftime("%Y-%m")
if st.session_state.get("history_month") != month_key:
    st.session_state["history_month"] = month_key
    st.session_state["used_recipe_ids"] = []
    st.session_state["used_recipe_names"] = []

# Waste penalties persist across months and browser sessions so a recipe that
# was left over is still disfavoured once it becomes eligible again.
if "waste_penalties" not in st.session_state:
    st.session_state["waste_penalties"] = load_waste_penalties()


@st.cache_data
def load_data(loader_version: float = 0.0):
    # loader_version is the loader files' modification time: passing it makes
    # Streamlit reload the data whenever the parsing code changes, instead of
    # serving a cached table built by older code.
    recipes = load_recipes(ROOT / "data" / "recipes.csv")
    # Saved flyer, used when no postal code / stores are chosen.
    flyer = load_flipp_deals(ROOT / "data" / "foodbasics_flyer.json", "Food Basics")
    return recipes, flyer


@st.cache_data(ttl=3600, show_spinner=False)
def stores_near(postal: str) -> list[str]:
    return flipp_client.grocery_stores(postal)


@st.cache_resource
def get_leftover_detector():
    return LeftoverDetector()


try:
    loader_version = max((ROOT / "src" / f).stat().st_mtime
                         for f in ("recipe_loader.py", "flipp_scraper.py"))
    recipes, flyer = load_data(loader_version)
except Exception as exc:
    st.error(f"Could not load recipes or flyer data: {exc}")
    st.stop()

with st.sidebar:
    st.header("Your stores")
    postal = st.text_input("Postal code", placeholder="e.g. M5V 2T6",
                           help="Flipp picks each chain's store nearest this postal code.")
    postal = flipp_client.normalize_postal(postal)
    chosen_stores = []
    if postal:
        try:
            options = stores_near(postal)
            chosen_stores = st.multiselect(
                "Stores (up to 3)", options, max_selections=3,
                placeholder="Type a store name, e.g. Metro, No Frills, Walmart",
                help="Only chains with a grocery flyer near your postal code are listed.")
        except flipp_client.FlippError as exc:
            st.error(f"Could not reach Flipp: {exc}")
    if not chosen_stores:
        st.caption("No stores chosen: using the saved Food Basics flyer.")
    if len(chosen_stores) > 1:
        shopping_mode = st.radio(
            "How do you want to shop?", [ONE_STORE, MULTI_STORE], key="shopping_mode",
            help="One store: everything at whichever store is cheapest for the whole plan. "
                 "Several stores: each recipe at the store that is cheapest for it, to "
                 "maximize savings. The weekly budget is checked against this way of shopping.")
    else:
        shopping_mode = ONE_STORE

    st.header("Plan settings")
    # Defaults go into session state (not value=) so the "raise budget" and
    # "loosen goal" buttons can change these settings and rebuild.
    for _key, _default in SETTING_DEFAULTS.items():
        st.session_state.setdefault(_key, _default)
    budget = st.number_input("Weekly budget ($)", min_value=1.0, step=5.0, key="budget",
                             help="A plan is only offered if its full weekly shop fits this budget "
                                  "at at least one store (or across stores, if you chose several).")
    days = st.number_input("Days", min_value=1, max_value=14, value=7)
    meals_per_day = st.number_input("Meals per day", min_value=1, max_value=6, value=3)
    recipes_per_week = st.number_input("Recipes to rotate", min_value=1, max_value=10, value=3)
    meat_meals = st.selectbox(
        "Meat-focused meals",
        options=list(range(0, int(recipes_per_week) + 1)),
        format_func=lambda n: "No preference" if n == 0 else f"At least {n}",
        help="How many of the rotated recipes must be built around meat or fish from the flyer.",
    )
    st.subheader("Daily nutrition goals")
    calories = st.number_input("Calories (daily target)", min_value=0, step=100, key="calories",
                               help="Plans stay within 100 kcal over and 400 kcal under this per day (1,200 kcal floor at the 1,600 default).")
    protein = st.number_input("Protein (g, minimum)", min_value=0, step=5, key="protein")

    st.subheader("Optional limits")
    st.caption("Tick a nutrient to add your own daily limits. Leave a box at 0 for no limit on that side.")
    nutrient_limits = {}
    for key, label, default_min, default_max, step in [
        ("fiber_g", "Fiber", 25, 0, 5),
        ("fat_g", "Fat", 0, 70, 5),
        ("carbs_g", "Carbohydrates", 0, 200, 10),
    ]:
        if st.checkbox(f"Limit {label.lower()}", key=f"use_{key}"):
            lo_col, hi_col = st.columns(2)
            st.session_state.setdefault(f"{key}_min", default_min)
            st.session_state.setdefault(f"{key}_max", default_max)
            low = lo_col.number_input(f"{label} min (g)", min_value=0, step=step, key=f"{key}_min")
            high = hi_col.number_input(f"{label} max (g)", min_value=0, step=step, key=f"{key}_max")
            if high and low and high < low:
                st.warning(f"{label}: max is below min, so no plan can meet it.")
            if low or high:
                nutrient_limits[key] = (low or None, high or None)

    st.header("Pantry")
    saved_pantry = pantry.load()
    if saved_pantry:
        st.caption("Left over from earlier weeks. Next week's shop uses these up first.")
        st.dataframe(pd.DataFrame([{"Item": k, "Left": pantry.describe(v)}
                                   for k, v in sorted(saved_pantry.items())]),
                     hide_index=True, width="stretch")
        if st.button("Clear pantry", help="Use this if you threw leftovers out or used them elsewhere."):
            pantry.clear()
            st.rerun()
    else:
        st.caption("Empty. After you cook a plan, leftover pack goods (eggs, cheese, milk…) are saved here.")

def recipe_inputs(plan):
    """The plan's recipes as store_compare expects them."""
    out = []
    for rid in plan["selected_recipes"]:
        rows = recipes[recipes["id"] == rid]
        if rows.empty:
            continue
        row = rows.iloc[0]
        out.append({"id": rid, "ingredients": list(row["ingredients"]),
                    "lines": list(row.get("ingredient_lines") or [None] * len(row["ingredients"])),
                    "cooks": plan["cooks"].get(rid, 1)})
    return out


def price_plan(plan, ctx):
    """Full weekly shop for a plan at each store (and across stores)."""
    plan_recipes = recipe_inputs(plan)
    if not plan_recipes:
        return None
    listings = {}
    if ctx["postal"]:
        names = lookup_names([i for r in plan_recipes for i in r["ingredients"]])
        try:
            listings = flipp_client.store_listings(ctx["postal"], names)
        except flipp_client.FlippError as exc:
            st.warning(f"Regular prices unavailable: {exc}")
    return compare_plan(plan_recipes, ctx["store_deals"], listings, ctx["pantry"])


def plan_cost(comparison, mode):
    """(total, unpriced items) for a plan under the chosen way of shopping."""
    if not comparison:
        return None, 0
    if mode == MULTI_STORE:
        return comparison["multi"]["total"], comparison["multi"]["missing"]
    best = comparison["totals"].get(comparison["cheapest"])
    return (best["total"], best["missing"]) if best else (None, 0)


def run_search(ctx, targets, limits, enforce_budget=True, max_candidates=MAX_CANDIDATES,
               n_plans=3):
    """
    Candidate plans from the solver (cheapest sale items first), each priced
    as a full weekly shop. With enforce_budget a plan is accepted only if
    that total fits the budget; without it nothing is accepted and the
    priced candidates come back in "rejected_plans".
    """
    def accept(plan):
        plan["comparison"] = price_plan(plan, ctx)
        plan["full_cost"], plan["unpriced_count"] = plan_cost(plan["comparison"], ctx["mode"])
        return (enforce_budget and plan["full_cost"] is not None
                and plan["full_cost"] <= ctx["budget"] + 1e-9)

    ratings = RatingStore()
    ratings.waste_penalties = dict(ctx["waste_penalties"])
    return solve_basket(
        ctx["recipes"], ctx["flyer"], targets, ratings,
        budget=ctx["budget"] if enforce_budget else None,
        days=ctx["days"], meals_per_day=ctx["meals_per_day"],
        recipes_per_week=ctx["recipes_per_week"], recently_used=ctx["recently_used"],
        n_plans=n_plans, meat_meals=ctx["meat_meals"], nutrient_limits=limits,
        accept=accept, max_candidates=max_candidates,
    )


def cheapest_priced(plans):
    priced = [p for p in plans if p.get("full_cost") is not None]
    return min(priced, key=lambda p: p["full_cost"]) if priced else None


def request_rebuild(updates):
    """Button callback: change settings, then build again on this rerun."""
    for key, value in updates.items():
        st.session_state[key] = value
    st.session_state["auto_build"] = True


build_clicked = st.button("Build my meal plan", type="primary", width="stretch")
if build_clicked or st.session_state.pop("auto_build", False):
    targets = {"calories": float(calories), "protein_g": float(protein)}
    store_deals = {}
    if chosen_stores:
        with st.spinner("Fetching flyers…"):
            for store in chosen_stores:
                try:
                    deals, valid_to = flipp_client.get_store_deals(postal, store)
                except flipp_client.FlippError as exc:
                    st.warning(f"{store}: could not fetch the flyer ({exc}).")
                    continue
                if deals.empty:
                    st.warning(f"{store}: no current grocery flyer near {postal}.")
                    continue
                store_deals[store] = deals
                st.caption(f"{store}: {len(deals)} flyer items, valid until {valid_to[:10]}.")
    if not store_deals:
        store_deals = {"Food Basics": flyer}
    previously_used_names = set(st.session_state["used_recipe_names"])
    ctx = {
        "store_deals": store_deals,
        "flyer": pd.concat(store_deals.values(), ignore_index=True),
        "postal": postal if chosen_stores else "",
        # Pantry as it was when this week's plans were built: pricing
        # subtracts it, and cooking a plan replaces it with what is left.
        "pantry": pantry.load(),
        "mode": shopping_mode if len(store_deals) > 1 else ONE_STORE,
        "budget": float(budget),
        "targets": targets,
        "limits": dict(nutrient_limits),
        "days": int(days), "meals_per_day": int(meals_per_day),
        "recipes_per_week": int(recipes_per_week), "meat_meals": int(meat_meals),
        "recipes": recipes[~recipes["name"].astype(str).str.casefold().isin(previously_used_names)],
        "recently_used": list(st.session_state["used_recipe_ids"]),
        "waste_penalties": dict(st.session_state.get("waste_penalties", {})),
    }
    st.session_state["search_ctx"] = ctx
    st.session_state["store_deals"] = store_deals
    st.session_state["plan_postal"] = ctx["postal"]
    with st.spinner(f"Building plans and pricing each full weekly shop against your "
                    f"${budget:.2f} budget…"):
        result = run_search(ctx, targets, nutrient_limits)
        if result["status"] != "Optimal":
            # No plan fits both the goals and the budget. Find the cheapest
            # plan that meets the nutrition goals, to show the shortfall.
            candidates = result.get("rejected_plans", [])
            if not candidates:
                loose = run_search(ctx, targets, nutrient_limits, enforce_budget=False,
                                   max_candidates=6, n_plans=1)
                candidates = loose.get("rejected_plans", [])
                result["nutrition_feasible"] = bool(candidates)
            else:
                result["nutrition_feasible"] = True
            result["cheapest_over_budget"] = cheapest_priced(candidates)
    result["mode"] = ctx["mode"]
    st.session_state["basket_result"] = result
    st.session_state.pop("chosen_plan_rank", None)
    st.session_state.pop("loosen_options", None)


def mark_plan_used(plan, mode):
    """Record a plan's recipes as used this month so later plans rotate,
    save what is left of this week's pack goods to the pantry, and remember
    the plan's recipes for the leftovers report."""
    comparison = plan_comparisons(plan)
    if comparison:
        if mode == MULTI_STORE:
            pantry.save(comparison["multi"]["pantry_after"])
        elif comparison["cheapest"]:
            pantry.save(comparison["totals"][comparison["cheapest"]]["pantry_after"])
    COOKED_PLAN_PATH.write_text(json.dumps({
        "cooked_on": date.today().isoformat(),
        "recipes": [{"id": rid, "name": plan["selected_recipe_diagnostics"].get(rid, {}).get(
            "recipe_name", str(rid))} for rid in plan["selected_recipes"]],
    }, indent=2), encoding="utf-8")
    st.session_state["used_recipe_ids"] = list(
        set(st.session_state["used_recipe_ids"]) | set(plan["selected_recipes"]))
    names = set(st.session_state["used_recipe_names"])
    names.update(
        str(recipes.loc[recipes["id"] == rid, "name"].iloc[0]).casefold()
        for rid in plan["selected_recipes"]
        if not recipes.loc[recipes["id"] == rid].empty
    )
    st.session_state["used_recipe_names"] = list(names)
    st.session_state["chosen_plan_rank"] = plan["rank"]


def plan_comparisons(plan):
    """Store price comparison for a plan, priced when the plan was checked
    against the budget."""
    if plan.get("comparison") is None and st.session_state.get("search_ctx"):
        plan["comparison"] = price_plan(plan, st.session_state["search_ctx"])
    return plan.get("comparison")


def store_total_columns(totals, cheapest, label="{store}"):
    cols = st.columns(len(totals))
    for col, (store, t) in zip(cols, totals.items()):
        value = f"${t['total']:.2f}"
        note = "Cheapest" if store == cheapest else None
        if t["missing"]:
            note = f"{t['missing']} item(s) unpriced"
        col.metric(label.format(store=store), value, delta=note,
                   delta_color="normal" if store == cheapest else "off")


def render_costs(plan, comparison, mode):
    """Cost if you shop only at each store, and the multi-store estimate."""
    totals, cheapest, multi = comparison["totals"], comparison["cheapest"], comparison["multi"]
    st.markdown("**Full weekly shop: every ingredient in the plan** (flyer sale prices where on sale, "
                "the store's regular price otherwise; pack goods like eggs and cheese bought once for "
                "the week; pantry leftovers used first; pantry staples like salt not counted)")
    store_total_columns(totals, cheapest, label="Cost if you shop only at {store}")

    if len(totals) > 1:
        details = plan.get("selected_recipe_diagnostics", {})
        visits = {}
        for rid, store in multi["assignment"].items():
            visits.setdefault(store, []).append(details.get(rid, {}).get("recipe_name", f"Recipe {rid}"))
        breakdown = " · ".join(
            f"**{store}** ${multi['by_store'].get(store, 0.0):.2f} ({', '.join(names)})"
            for store, names in visits.items())
        st.metric("Cost if you shop at the cheapest store per recipe", f"${multi['total']:.2f}",
                  delta=f"{multi['missing']} item(s) unpriced" if multi["missing"] else None,
                  delta_color="off")
        st.caption(f"Each recipe bought at its cheapest store: {breakdown}. Weekly pack goods "
                   "(eggs, cheese, milk…) are bought once, at whichever of those stores is cheapest.")
        if cheapest and multi["total"] >= totals[cheapest]["total"] - 0.005:
            st.info(f"Shopping only at **{cheapest}** costs the same or less for this plan, "
                    "so there is nothing to save by going to several stores.")
        else:
            saving = totals[cheapest]["total"] - multi["total"] if cheapest else 0.0
            st.caption(f"Going to several stores saves ${saving:.2f} compared with only {cheapest}.")

    if not st.session_state.get("plan_postal"):
        st.caption("Enter a postal code and stores to see regular prices for items not on sale.")

    if mode == MULTI_STORE and len(totals) > 1:
        st.markdown("**Shopping list: several stores**")
        bill = multi
    else:
        st.markdown(f"**Shopping list: {cheapest}**")
        bill = totals.get(cheapest) or {}
    purchases = bill.get("purchases", [])
    if bill.get("unpriced"):
        st.warning("Some ingredients have no price at your stores, at Walmart, or under a "
                   "simpler name, so they are not in the total:")
        st.dataframe(pd.DataFrame(bill["unpriced"]), hide_index=True, width="stretch")
    if purchases:
        table = pd.DataFrame(purchases)
        table["Price"] = table["Price"].map(lambda v: f"${v:.2f}")
        table["Cost"] = table["Cost"].map(lambda v: f"${v:.2f}")
        st.dataframe(table, hide_index=True, width="stretch")
        st.caption("\"Package size: assumed\" means the store listing gave no size, so a standard "
                   "package was assumed (see src/quantities.py). \"From pantry\" is how many packages' "
                   "worth comes from last week's leftovers.")
    else:
        st.info("Nothing to buy: every priced ingredient is a pantry staple or already in your pantry.")


def render_plan(plan, mode, valid=True):
    per_day = plan.get("nutrition_per_day", {})
    if per_day:
        st.caption("Per day: " + " · ".join([
            f"{per_day.get('calories', 0):.0f} kcal",
            f"{per_day.get('protein_g', 0):.0f} g protein",
            f"{per_day.get('fiber_g', 0):.0f} g fiber",
            f"{per_day.get('fat_g', 0):.0f} g fat",
            f"{per_day.get('carbs_g', 0):.0f} g carbs",
        ]) + f" · {sum(plan.get('servings_cooked', {}).values())} servings cooked")

    comparison = plan_comparisons(plan)
    comparisons = comparison["recipes"] if comparison else {}
    if comparison:
        render_costs(plan, comparison, mode)

    chosen = st.session_state.get("chosen_plan_rank")
    if not valid:
        pass  # over budget: shown for reference only, not offered for cooking
    elif chosen == plan["rank"]:
        st.success("You're cooking this plan. Its recipes are excluded from new plans this month, "
                   "and leftover pack goods were saved to your pantry for next week.")
    elif st.button("Cook this plan", key=f"cook_plan_{plan['rank']}", disabled=chosen is not None,
                   help="Saves this week's leftover pack goods to the pantry, based on the "
                        "shopping list for the way you chose to shop."):
        mark_plan_used(plan, mode)
        st.rerun()

    st.subheader("Recipes and ingredient matches")
    details = plan.get("selected_recipe_diagnostics", {})
    for recipe_id in plan["selected_recipes"]:
        info = details.get(recipe_id, {})
        name = info.get("recipe_name", f"Recipe {recipe_id}")
        recipe_rows = recipes[recipes["id"] == recipe_id]
        recipe = recipe_rows.iloc[0] if not recipe_rows.empty else None
        nutrients = (
            f"{recipe['calories']:.0f} kcal · {recipe['protein_g']:.0f} g protein · "
            f"{recipe['fiber_g']:.0f} g fiber · {recipe['fat_g']:.0f} g fat · "
            f"{recipe['carbs_g']:.0f} g carbs per serving"
            if recipe is not None else "nutrition unavailable"
        )
        with st.expander(f"{name} — {nutrients} · {info.get('match_ratio', 0):.0%} flyer match",
                         expanded=plan["rank"] == 1):
            st.caption(
                f"Recipe ID: {recipe_id} · Cook {info.get('cooks', '—')}× · "
                f"{info.get('servings_cooked', '—')} servings made, "
                f"{info.get('servings_eaten', '—')} eaten this week")
            for error in info.get("validation_errors", []):
                st.warning(error)
            cmp = comparisons.get(recipe_id)
            if cmp:
                st.markdown(f"**Price by store for this recipe on its own** ({info.get('cooks', 1)} cookings)")
                store_total_columns(cmp["totals"], cmp["cheapest"])
                if cmp["cheapest"]:
                    st.success(f"Cheapest for this recipe: **{cmp['cheapest']}** "
                               f"(${cmp['totals'][cmp['cheapest']]['total']:.2f})")
                st.dataframe(comparison_table(cmp), hide_index=True, width="stretch")
            st.markdown("**Ingredients**")
            matched_by_ingredient = {
                item["ingredient"]: item for item in info.get("matched_ingredients", [])
            }
            ingredients = recipe["ingredients"] if recipe is not None else []
            lines = (list(recipe.get("ingredient_lines") or []) if recipe is not None else [])
            lines += [None] * (len(ingredients) - len(lines))
            for ingredient, line in zip(ingredients, lines):
                portion = portion_text(line, ingredient)
                match = matched_by_ingredient.get(ingredient)
                if match:
                    st.markdown(f"- {portion} — **Flyer:** {match['flyer_item']} (${match['price']:.2f})")
                elif ingredient in info.get("pantry_ingredients", []):
                    st.markdown(f"- {portion} — pantry staple")
                else:
                    st.markdown(f"- {portion} — not on a flyer (see store prices above)")
            st.markdown("**Preparation steps**")
            directions = str(recipe.get("directions", "")).strip() if recipe is not None else ""
            st.write(directions if directions and directions.casefold() != "nan" else "Preparation steps are not available in the recipe data.")
            c1, c2 = st.columns(2)
            with c1:
                st.markdown("**Matched to flyer**")
                matched = info.get("matched_ingredients", [])
                if matched:
                    st.dataframe(pd.DataFrame(matched), hide_index=True, width="stretch")
                else:
                    st.write("No flyer matches recorded.")
            with c2:
                st.markdown("**Unmatched ingredients**")
                unmatched = info.get("unmatched_ingredients", [])
                st.write(", ".join(unmatched) if unmatched else "None")
                staples = info.get("pantry_ingredients", [])
                st.markdown("**Assumed pantry staples**")
                st.write(", ".join(staples) if staples else "None")



GOAL_LABELS = {"calories": "Calories", "protein_g": "Protein", "fiber_g": "Fiber",
               "fat_g": "Fat", "carbs_g": "Carbohydrates"}
CALORIE_LEEWAY, CALORIE_SHORTFALL, PROTEIN_OVERSHOOT = 100, 400, 0.5  # solver defaults


def active_goals(ctx):
    return [g for g in ("calories", "protein_g") if ctx["targets"].get(g, 0) > 0] + list(ctx["limits"])


def without_goals(ctx, goals):
    targets = {k: (0.0 if k in goals else v) for k, v in ctx["targets"].items()}
    limits = {k: v for k, v in ctx["limits"].items() if k not in goals}
    return targets, limits


def goal_change(goal, plan, ctx):
    """How a goal must change for `plan` to meet it: (text, settings) or None."""
    value = plan["nutrition_per_day"][goal]
    if goal == "calories":
        target = ctx["targets"]["calories"]
        if value < target - CALORIE_SHORTFALL:
            new = int(math.floor((value + CALORIE_SHORTFALL) / 10) * 10)
            return (f"Calories: lower the daily target from {target:.0f} to {new} kcal "
                    f"(−{target - new:.0f} kcal; this plan gives {value:.0f} kcal a day)", {"calories": new})
        if value > target + CALORIE_LEEWAY:
            new = int(math.ceil((value - CALORIE_LEEWAY) / 10) * 10)
            return (f"Calories: raise the daily target from {target:.0f} to {new} kcal "
                    f"(+{new - target:.0f} kcal; this plan gives {value:.0f} kcal a day)", {"calories": new})
        return None
    if goal == "protein_g":
        need = ctx["targets"]["protein_g"]
        if value < need:
            new = int(math.floor(value))
            return (f"Protein: lower the daily minimum from {need:.0f} g to {new} g "
                    f"(−{need - new:.0f} g)", {"protein": new})
        if value > need * (1 + PROTEIN_OVERSHOOT):
            new = int(math.ceil(value / (1 + PROTEIN_OVERSHOOT)))
            return (f"Protein: raise the daily minimum from {need:.0f} g to {new} g (plans may go at "
                    f"most 50% over it; this plan has {value:.0f} g)", {"protein": new})
        return None
    low, high = ctx["limits"][goal]
    label = GOAL_LABELS[goal]
    if low and value < low:
        new = int(math.floor(value))
        return f"{label}: lower the daily minimum from {low} g to {new} g (−{low - new} g)", {f"{goal}_min": new}
    if high and value > high:
        new = int(math.ceil(value))
        return f"{label}: raise the daily maximum from {high} g to {new} g (+{new - high} g)", {f"{goal}_max": new}
    return None


def find_loosening(ctx):
    """For each nutrition goal, drop it, look for a plan within budget, and
    report how far that goal would have to move for the plan to meet it.
    If no single goal is enough, drop them all together."""
    options = []
    goals = active_goals(ctx)
    tries = [[g] for g in goals] + ([goals] if len(goals) > 1 else [])
    for group in tries:
        if options and len(group) > 1:
            break  # a single goal already works
        targets, limits = without_goals(ctx, group)
        found = run_search(ctx, targets, limits, max_candidates=LOOSEN_CANDIDATES, n_plans=1)
        if not found["plans"]:
            continue
        plan = found["plans"][0]
        changes = [c for c in (goal_change(g, plan, ctx) for g in group) if c]
        if changes:
            options.append({"changes": changes, "cost": plan["full_cost"]})
    return options


def render_loosening(ctx):
    st.markdown("**Option 2: loosen one or more nutrition goals**")
    options = st.session_state.get("loosen_options")
    if options is None:
        if st.button("Find which goals to loosen, and by how much",
                     help=f"Drops each goal in turn and prices up to {LOOSEN_CANDIDATES} plans "
                          "against your budget. Takes a little while."):
            with st.spinner("Trying each nutrition goal…"):
                st.session_state["loosen_options"] = find_loosening(ctx)
            st.rerun()
        return
    if not options:
        st.write("Loosening the nutrition goals does not bring any plan we checked within budget. "
                 "Raise the budget, or try fewer meat-focused meals or more recipes to rotate.")
        return
    for i, option in enumerate(options):
        cost = option["cost"]
        st.markdown("\n".join(f"- {text}" for text, _ in option["changes"])
                    + f"\n\n  A plan meeting this costs **${cost:.2f}**.")
        updates = {k: v for _, u in option["changes"] for k, v in u.items()}
        st.button("Apply and rebuild", key=f"loosen_{i}", on_click=request_rebuild, args=(updates,))


def render_conflict(result, mode):
    """No plan meets both the nutrition goals and the budget: say so and
    offer the ways out. Nothing here is presented as a valid plan."""
    ctx = st.session_state.get("search_ctx")
    budget_value = result["budget"]
    lowest = result.get("cheapest_over_budget")
    if lowest is None:
        st.error("No plan meets your nutrition goals with the recipes and flyers available, "
                 "whatever the budget.")
        if ctx:
            render_loosening(ctx)
        return

    st.error(f"No plan meets both your nutrition goals and your ${budget_value:.2f} weekly budget.")
    checked = result.get("candidates_checked", 0)
    if result["status"] == "Rejected":
        scope = ("every plan that meets your goals" if result.get("exhausted")
                 else f"the {checked} plans with the cheapest sale items")
        st.caption(f"Checked {scope}: each one's full weekly shop costs more than "
                   f"${budget_value:.2f} at every store.")
    else:
        st.caption("Even the flyer sale items alone of every plan that meets your goals cost more "
                   "than the budget.")
    shortfall = lowest["full_cost"] - budget_value
    new_budget = float(math.ceil(lowest["full_cost"]))

    st.markdown("**Option 1: increase the weekly budget**")
    st.button(f"Raise the budget to ${new_budget:.0f} and rebuild", on_click=request_rebuild,
              args=({"budget": new_budget},))
    if ctx:
        render_loosening(ctx)
    st.markdown("**Option 3: see the lowest-cost plan that meets your nutrition goals**")
    st.write(f"It costs **${lowest['full_cost']:.2f}**, which is **${shortfall:.2f} over** your budget"
             + (f" (and {lowest['unpriced_count']} item(s) could not be priced)"
                if lowest.get("unpriced_count") else "") + ".")
    if st.toggle("Show this plan (over budget, so it is not offered for cooking)",
                 key="show_over_budget_plan"):
        with st.container(border=True):
            render_plan(lowest, mode, valid=False)


result = st.session_state.get("basket_result")
if result:
    mode = shopping_mode
    if result.get("mode") and result["mode"] != mode and len(st.session_state.get("store_deals") or {}) > 1:
        st.caption(f"You changed how you shop after building. The budget was checked for "
                   f"\"{result['mode']}\"; build again to re-check it.")
    if result["status"] == "Optimal":
        plans = result.get("plans", [])
        costs = {p["rank"]: plan_cost(plan_comparisons(p), mode) for p in plans}
        st.success(f"Found {len(plans)} plan(s) whose full weekly shop fits your "
                   f"${result['budget']:.2f} budget. Pick one with **Cook this plan**.")
        if result.get("rejected_plans"):
            st.caption(f"{len(result['rejected_plans'])} other candidate plan(s) were left out "
                       "because their full weekly shop was over budget at every store.")

        def tab_label(i, p):
            total, missing = costs[p["rank"]]
            if total is None:
                return f"Plan {i}"
            return f"Plan {i} · ${total:.2f}" + (f" (+{missing} unpriced)" if missing else "")

        tabs = st.tabs([tab_label(i, p) for i, p in enumerate(plans, start=1)])
        for tab, plan in zip(tabs, plans):
            with tab:
                render_plan(plan, mode)
    else:
        render_conflict(result, mode)
        if result.get("cheapest_over_budget") is None:
            st.subheader("Recipe matching diagnostics")
            st.caption("Why each recipe was or was not eligible for a plan.")
            for recipe_id, info in result.get("recipe_diagnostics", {}).items():
                with st.expander(f"{info.get('recipe_name', recipe_id)} · {info.get('match_ratio', 0):.0%} flyer match"):
                    for reason in info.get("rejection_reasons", []):
                        st.write("Rejected:", reason)
                    st.write("Matched:", ", ".join(x["ingredient"] + " → " + x["flyer_item"] for x in info.get("matched_ingredients", [])) or "None")
                    st.write("Unmatched:", ", ".join(info.get("unmatched_ingredients", [])) or "None")
                    st.write("Pantry staples:", ", ".join(info.get("pantry_ingredients", [])) or "None")

st.header("Report leftovers")
st.caption("Upload a photo of the leftovers and choose the recipe they came from. The vision model identifies food labels; choose the leftover amount yourself because it does not measure portion size.")
upload = st.file_uploader("Upload a dish photo", type=["jpg", "jpeg", "png", "webp"])

# The recipe list is limited to one plan's recipes, never the whole database.
plan_recipe_sets = {}  # label -> [(recipe id, name)]
_plans = result.get("plans", []) if result and result.get("status") == "Optimal" else []
_chosen_rank = st.session_state.get("chosen_plan_rank")
for _i, _p in enumerate(_plans, start=1):
    _label = f"Plan {_i}" + (" (cooking this week)" if _p["rank"] == _chosen_rank else "")
    plan_recipe_sets[_label] = [
        (rid, _p["selected_recipe_diagnostics"].get(rid, {}).get("recipe_name", str(rid)))
        for rid in _p["selected_recipes"]]
_cooked = load_cooked_plan()
if _cooked and _cooked.get("recipes"):
    _cooked_ids = [r["id"] for r in _cooked["recipes"]]
    if not any([rid for rid, _ in v] == _cooked_ids for v in plan_recipe_sets.values()):
        plan_recipe_sets[f"Plan cooked on {_cooked.get('cooked_on', '?')}"] = [
            (r["id"], r["name"]) for r in _cooked["recipes"]]

chosen_id = None
if not plan_recipe_sets:
    st.info("Build a meal plan first (or cook one): the recipe list comes from your plan.")
else:
    _labels = list(plan_recipe_sets)
    _default = next((i for i, l in enumerate(_labels) if "cooking" in l or "cooked" in l), 0)
    plan_label = (st.selectbox("Which plan?", _labels, index=_default)
                  if len(_labels) > 1 else _labels[0])
    _names = dict(plan_recipe_sets[plan_label])
    chosen_id = st.selectbox(f"Which recipe was this? ({plan_label})", list(_names),
                             format_func=lambda rid: _names[rid], key=f"leftover_recipe_{plan_label}")
leftover_amount = st.select_slider("How much was left?", options=["A little", "Some", "A lot"], value="Some")
if st.button("Analyze leftovers", disabled=upload is None or chosen_id is None):
    try:
        photo = Image.open(upload).convert("RGB")
        with st.spinner("Analyzing the photo…"):
            detected = get_leftover_detector().analyze_plate(photo, confidence_threshold=0.20)
        st.session_state["last_leftover_report"] = {
            "recipe_id": chosen_id, "detected": detected, "amount": leftover_amount,
        }
        if detected:
            penalty = {"A little": 0.5, "Some": 1.0, "A lot": 2.0}[leftover_amount]
            existing = st.session_state["waste_penalties"].get(chosen_id, 0.0)
            st.session_state["waste_penalties"][chosen_id] = existing + penalty
            save_waste_penalties(st.session_state["waste_penalties"])
            st.success(f"Detected: {', '.join(detected)}. Added a {leftover_amount.lower()}-leftover penalty to this recipe. Generate a new plan to apply it.")
        else:
            st.info("No food labels passed the confidence threshold; no penalty was added.")
    except Exception as exc:
        st.error(f"Could not analyze the image: {exc}")

last_report = st.session_state.get("last_leftover_report")
if last_report:
    st.caption(f"Latest report: {last_report['amount']} leftovers for recipe {last_report['recipe_id']}; detected labels: {', '.join(last_report['detected']) or 'none'}.")

if st.session_state.get("used_recipe_ids"):
    st.caption(f"Recipes already used this month in this browser session: {len(st.session_state['used_recipe_ids'])}")

with st.expander("Flyer products available to the planner"):
    st.dataframe(flyer[["item_name", "store", "price"]], hide_index=True, width="stretch")

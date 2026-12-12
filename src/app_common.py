"""
Shared by the app's pages (app_pages/planner.py, app_pages/validation.py):
data loading, saved per-user state, the settings sidebar (rendered once by
app.py so its values carry over when switching pages), and pricing and
searching for plans.
"""
import json
from datetime import date
from pathlib import Path

import pandas as pd
import streamlit as st

from src import flipp_client, pantry
from src.flipp_scraper import load_flipp_deals
from src.milp import solve_basket
from src.rating_model import RatingStore
from src.recipe_loader import load_recipes
from src.store_compare import compare_plan, lookup_names

ROOT = Path(__file__).resolve().parent.parent
# Files that keep the user's state between sessions.
WASTE_PENALTIES_PATH = ROOT / "data" / "waste_penalties.json"
COOKED_PLAN_PATH = ROOT / "data" / "cooked_plan.json"
RATINGS_PATH = ROOT / "data" / "ratings.json"

# The two ways to shop (also the labels of the sidebar radio buttons).
ONE_STORE = "One store: the cheapest overall"
MULTI_STORE = "Several stores: the cheapest split across stores"
# Sidebar values on first visit (stored in session state under these keys).
SETTING_DEFAULTS = {"budget": 50.0, "calories": 1600, "protein": 40, "days": 7,
                    "meals_per_day": 3, "recipes_per_week": 3,
                    "rule_no_repeat": False, "rule_meat_per_day": 0}
RULE_LABELS = {"no_repeat": "No repeating a recipe within a day",
               "meat_per_day": "Meat meals each day"}
MAX_CANDIDATES = 20  # candidate plans priced against the budget per build

GOAL_LABELS = {"calories": "Calories", "protein_g": "Protein", "fiber_g": "Fiber",
               "fat_g": "Fat", "carbs_g": "Carbohydrates"}
CALORIE_LEEWAY, CALORIE_SHORTFALL, PROTEIN_OVERSHOOT = 100, 400, 0.5  # solver defaults
NUTRIENTS = ["calories", "protein_g", "fiber_g", "fat_g", "carbs_g"]


# --- Saved per-user state -------------------------------------------------

def load_cooked_plan() -> dict | None:
    """The last plan the user cooked (for rating its recipes), or None."""
    try:
        return json.loads(COOKED_PLAN_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None


def load_waste_penalties() -> dict[str, float]:
    """Saved leftover penalties {recipe id: points}; empty if none saved."""
    try:
        return {str(k): float(v) for k, v in json.loads(WASTE_PENALTIES_PATH.read_text()).items()}
    except (FileNotFoundError, ValueError):
        return {}


def save_waste_penalties(penalties: dict[str, float]) -> None:
    """Save leftover penalties to data/waste_penalties.json."""
    WASTE_PENALTIES_PATH.write_text(json.dumps(penalties, indent=2))


def load_ratings() -> dict[str, list[int]]:
    """Saved star ratings {recipe id: [stars, ...]}; empty if none saved."""
    try:
        return {str(k): [int(r) for r in v]
                for k, v in json.loads(RATINGS_PATH.read_text()).items()}
    except (FileNotFoundError, ValueError):
        return {}


def save_ratings(ratings: dict[str, list[int]]) -> None:
    """Save star ratings to data/ratings.json."""
    RATINGS_PATH.write_text(json.dumps(ratings, indent=2))


def init_state() -> None:
    """Session state used across pages, initialized once per session."""
    # Recipes cooked this month are not offered again; the list resets monthly.
    month_key = date.today().strftime("%Y-%m")
    if st.session_state.get("history_month") != month_key:
        st.session_state["history_month"] = month_key
        st.session_state["used_recipe_ids"] = []
        st.session_state["used_recipe_names"] = []
    # Waste penalties persist across months and browser sessions so a recipe
    # that was left over is still disfavoured once it becomes eligible again.
    if "waste_penalties" not in st.session_state:
        st.session_state["waste_penalties"] = load_waste_penalties()
    if "ratings" not in st.session_state:
        st.session_state["ratings"] = load_ratings()
    # Defaults go into session state (not value=) so the "raise budget" and
    # "apply change" buttons can change these settings and rebuild.
    for key, default in SETTING_DEFAULTS.items():
        st.session_state.setdefault(key, default)


# --- Data -------------------------------------------------------------------

@st.cache_data
def _load_data(loader_version: float = 0.0):
    """(recipes, saved Food Basics flyer), loaded once and cached by Streamlit."""
    # loader_version is the loader files' modification time: passing it makes
    # Streamlit reload the data whenever the parsing code changes, instead of
    # serving a cached table built by older code.
    recipes = load_recipes(ROOT / "data" / "recipes.csv")
    # Saved flyer, used when no postal code / stores are chosen.
    flyer = load_flipp_deals(ROOT / "data" / "foodbasics_flyer.json", "Food Basics")
    return recipes, flyer


def get_data():
    """(recipes, saved Food Basics flyer)."""
    loader_version = max((ROOT / "src" / f).stat().st_mtime
                         for f in ("recipe_loader.py", "flipp_scraper.py"))
    return _load_data(loader_version)


@st.cache_data(ttl=3600, show_spinner=False)
def stores_near(postal: str) -> list[str]:
    """Grocery chains near a postal code (cached for an hour)."""
    return flipp_client.grocery_stores(postal)


def fetch_store_deals(postal, chosen_stores, fallback_flyer, report=True):
    """{store: flyer deals} for the chosen stores, or the saved Food Basics
    flyer if none could be fetched."""
    store_deals = {}
    for store in chosen_stores:
        try:
            deals, valid_to = flipp_client.get_store_deals(postal, store)
        except flipp_client.FlippError as exc:
            if report:
                st.warning(f"{store}: could not fetch the flyer ({exc}).")
            continue
        if deals.empty:
            if report:
                st.warning(f"{store}: no current grocery flyer near {postal}.")
            continue
        store_deals[store] = deals
        if report:
            st.caption(f"{store}: {len(deals)} flyer items, valid until {valid_to[:10]}.")
    return store_deals or {"Food Basics": fallback_flyer}


# --- Settings sidebar ---------------------------------------------------------

def render_sidebar() -> dict:
    """The settings shared by every page. Returns them as a dict."""
    s = {}
    with st.sidebar:
        st.header("Your stores")
        postal = st.text_input("Postal code", placeholder="e.g. M5V 2T6", key="postal_input",
                               help="Flipp picks each chain's store nearest this postal code.")
        s["postal"] = postal = flipp_client.normalize_postal(postal)
        chosen_stores = []
        if postal:
            try:
                options = stores_near(postal)
                chosen_stores = st.multiselect(
                    "Stores (up to 3)", options, max_selections=3, key="chosen_stores",
                    placeholder="Type a store name, e.g. Metro, No Frills, Walmart",
                    help="Only chains with a grocery flyer near your postal code are listed.")
            except flipp_client.FlippError as exc:
                st.error(f"Could not reach Flipp: {exc}")
        s["chosen_stores"] = list(chosen_stores)
        if not chosen_stores:
            st.caption("No stores chosen: using the saved Food Basics flyer.")
        if len(chosen_stores) > 1:
            s["shopping_mode"] = st.radio(
                "How do you want to shop?", [ONE_STORE, MULTI_STORE], key="shopping_mode",
                help="One store: everything at whichever store is cheapest for the whole plan. "
                     "Several stores: the cheapest way to split the recipes across your stores "
                     "(never more than the cheapest single store). The weekly budget is checked "
                     "against this way of shopping.")
        else:
            s["shopping_mode"] = ONE_STORE

        st.header("Plan settings")
        s["budget"] = budget = st.number_input(
            "Weekly budget ($)", min_value=1.0, step=5.0, key="budget",
            help="The plan's budget is this ÷ 7 × the number of days. A plan is only offered if "
                 "its full shop fits that at at least one store (or across stores, if you chose several).")
        s["days"] = days = st.number_input("Days", min_value=1, max_value=14, key="days")
        s["meals_per_day"] = meals_per_day = st.number_input(
            "Meals per day", min_value=1, max_value=6, key="meals_per_day")
        s["plan_budget"] = budget / 7 * days  # weekly budget scaled to the plan length
        if days != 7:
            st.caption(f"Budget for {days} day(s): ${budget:.2f} ÷ 7 × {days} = **${s['plan_budget']:.2f}**")
        s["recipes_per_week"] = st.number_input("Recipes to rotate", min_value=1, max_value=10,
                                                key="recipes_per_week")

        st.subheader("Optional rules")
        s["no_repeat"] = st.checkbox("No repeating a recipe within a day", key="rule_no_repeat",
                                     help="Each day's meals are all different recipes.")
        # 0 = off; at most 3, and never more than the meals in a day.
        meat_options = [0] + list(range(1, min(3, int(meals_per_day)) + 1))
        if st.session_state.get("rule_meat_per_day", 0) not in meat_options:
            st.session_state["rule_meat_per_day"] = meat_options[-1]
        s["meat_per_day"] = st.selectbox(
            "Meat meals each day", meat_options, key="rule_meat_per_day",
            format_func=lambda n: "Off" if n == 0 else f"At least {n} a day",
            help="Meals built around meat or fish bought from the flyer.")

        st.subheader("Daily nutrition goals")
        s["calories"] = st.number_input(
            "Calories (daily target)", min_value=0, step=100, key="calories",
            help="Plans stay within 100 kcal over and 400 kcal under this per day "
                 "(1,200 kcal floor at the 1,600 default).")
        s["protein"] = st.number_input("Protein (g, minimum)", min_value=0, step=5, key="protein")

        st.subheader("Optional limits")
        st.caption("Tick a nutrient to add your own daily limits. Leave a box at 0 for no limit on that side.")
        limits = {}  # nutrient -> (min or None, max or None)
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
                    limits[key] = (low or None, high or None)
        s["nutrient_limits"] = limits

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
    return s


# --- Pricing and searching plans --------------------------------------------

def recipe_inputs(plan, recipes_df):
    """The plan's recipes as store_compare expects them."""
    out = []
    for rid in plan["selected_recipes"]:
        rows = recipes_df[recipes_df["id"] == rid]
        if rows.empty:
            continue
        row = rows.iloc[0]
        out.append({"id": rid, "ingredients": list(row["ingredients"]),
                    "lines": list(row.get("ingredient_lines") or [None] * len(row["ingredients"])),
                    "cooks": plan["cooks"].get(rid, 1)})
    return out


def price_plan(plan, ctx):
    """Full shop for a plan at each store (and across stores)."""
    plan_recipes = recipe_inputs(plan, ctx["recipes"])
    if not plan_recipes:
        return None
    listings = {}
    # Regular (non-sale) prices need a postal code; without one only flyer prices are used.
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
    # One store: the cheapest store's bill.
    best = comparison["totals"].get(comparison["cheapest"])
    return (best["total"], best["missing"]) if best else (None, 0)


def active_goals(ctx):
    """The nutrition goals that are switched on (a target of 0 means off)."""
    return [g for g in ("calories", "protein_g") if ctx["targets"].get(g, 0) > 0] + list(ctx["limits"])


def without_goals(ctx, goals):
    """(targets, limits) with the given goals switched off, used to test
    whether a goal is what makes a plan impossible."""
    targets = {k: (0.0 if k in goals else v) for k, v in ctx["targets"].items()}
    limits = {k: v for k, v in ctx["limits"].items() if k not in goals}
    return targets, limits


def goal_ranges(ctx):
    """Daily goals as (nutrient, label, low, high, unit); None = no bound.
    These are the same bounds the solver enforces on every day."""
    out = []
    cal = ctx["targets"].get("calories", 0)
    if cal > 0:
        out.append(("calories", "Calories", max(0, cal - CALORIE_SHORTFALL), cal + CALORIE_LEEWAY, "kcal"))
    pro = ctx["targets"].get("protein_g", 0)
    if pro > 0:
        out.append(("protein_g", "Protein", pro, pro * (1 + PROTEIN_OVERSHOOT), "g"))
    for key, (low, high) in ctx["limits"].items():
        out.append((key, GOAL_LABELS[key], low, high, "g"))
    return out


def range_text(low, high, unit):
    """A goal range as text: "1200–1700 kcal", "≥ 40 g" or "≤ 200 g"."""
    if low is not None and high is not None:
        return f"{low:.0f}–{high:.0f} {unit}"
    return f"≥ {low:.0f} {unit}" if low is not None else f"≤ {high:.0f} {unit}"


def run_search(ctx, targets, limits, enforce_budget=True, max_candidates=MAX_CANDIDATES,
               n_plans=3, price=True):
    """
    Candidate schedules from the solver (cheapest sale items first), each
    priced as a full shop for the plan's days. With enforce_budget a plan is
    accepted only if that total fits the plan budget (weekly budget ÷ 7 ×
    days); without it nothing is accepted and the priced candidates come
    back in "rejected_plans". With price=False candidates are not priced
    (a quick check of whether any schedule meets the goals and rules).
    """
    def accept(plan):
        """Price the plan's full shop; True if it fits the plan budget."""
        plan["comparison"] = price_plan(plan, ctx)
        plan["full_cost"], plan["unpriced_count"] = plan_cost(plan["comparison"], ctx["mode"])
        return (enforce_budget and plan["full_cost"] is not None
                and plan["full_cost"] <= ctx["budget"] + 1e-9)

    # The user's ratings and leftover penalties, for the solver's preference term.
    ratings = RatingStore()
    ratings.waste_penalties = dict(ctx["waste_penalties"])
    ratings.ratings = {rid: list(rs) for rid, rs in ctx.get("ratings", {}).items()}
    rules = ctx["rules"]
    return solve_basket(
        ctx["recipes"], ctx["flyer"], targets, ratings,
        budget=ctx["budget"] if enforce_budget else None,
        days=ctx["days"], meals_per_day=ctx["meals_per_day"],
        recipes_per_week=ctx["recipes_per_week"], recently_used=ctx["recently_used"],
        n_plans=n_plans, nutrient_limits=limits,
        no_repeat_per_day=rules["no_repeat"], meat_meals_per_day=rules["meat_per_day"],
        accept=accept if price else None, max_candidates=max_candidates,
    )

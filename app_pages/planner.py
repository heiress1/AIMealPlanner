"""Meal planner page: builds day-by-day meal plans from the settings in the
sidebar (rendered by app.py), prices them at the chosen stores, and takes
recipe ratings."""
import json
import math
from datetime import date

import pandas as pd
import streamlit as st

from src import flipp_client, pantry
from src.app_common import (
    COOKED_PLAN_PATH, CALORIE_LEEWAY, CALORIE_SHORTFALL, GOAL_LABELS, MULTI_STORE, ONE_STORE,
    PROTEIN_OVERSHOOT, RULE_LABELS, active_goals, get_data, goal_ranges, load_cooked_plan,
    plan_cost, price_plan, range_text, run_search, save_ratings,
    without_goals,
)
from src.quantities import portion_text
from src.store_compare import comparison_table

# Candidates priced per change tried when looking for the smallest change.
LOOSEN_CANDIDATES = 8

st.title("🥗 AI Meal Planner")
st.caption("Build a weekly meal plan from recipes and your local grocery flyers.")


try:
    recipes, flyer = get_data()
except Exception as exc:
    st.error(f"Could not load recipes or flyer data: {exc}")
    st.stop()

# Settings from the sidebar (src/app_common.py render_sidebar).
_settings = st.session_state["settings"]
postal = _settings["postal"]
chosen_stores = _settings["chosen_stores"]
shopping_mode = _settings["shopping_mode"]
budget = _settings["budget"]
days = _settings["days"]
meals_per_day = _settings["meals_per_day"]
plan_budget = _settings["plan_budget"]
recipes_per_week = _settings["recipes_per_week"]
no_repeat = _settings["no_repeat"]
meat_per_day = _settings["meat_per_day"]
calories = _settings["calories"]
protein = _settings["protein"]
nutrient_limits = _settings["nutrient_limits"]


def with_settings(ctx, **changes):
    """A copy of the search settings with some changed; the plan budget
    follows the number of days."""
    new = dict(ctx, **changes)
    new["rules"] = dict(changes.get("rules", ctx["rules"]))
    new["budget"] = new["weekly_budget"] / 7 * new["days"]
    return new


def schedule_exists(ctx, targets, limits):
    """Is there any complete schedule meeting the goals and rules, ignoring cost?"""
    found = run_search(ctx, targets, limits, enforce_budget=False, max_candidates=1,
                       n_plans=1, price=False)
    return bool(found["plans"])


def enabled_rules(ctx):
    """Names of the optional rules that are switched on."""
    rules = ctx["rules"]
    return [k for k in ("no_repeat", "meat_per_day") if rules.get(k)]


def rules_without(ctx, key):
    """The rules with one of them switched off."""
    return {**ctx["rules"], key: 0 if key == "meat_per_day" else False}


def diagnose(ctx):
    """Which hard constraint makes a schedule impossible: "coverage" (the
    meal slots cannot all be filled), "rule" (an enabled optional rule),
    "nutrition", or "budget". Each check is a quick unpriced solve."""
    no_goals = without_goals(ctx, active_goals(ctx))
    # 1. Without any nutrition goals, can every meal slot be filled?
    if not schedule_exists(ctx, *no_goals):
        for key in enabled_rules(ctx):
            if schedule_exists(with_settings(ctx, rules=rules_without(ctx, key)), *no_goals):
                return {"failed": "rule", "rule": key, "with": "coverage"}
        return {"failed": "coverage"}
    # 2. With the goals, ignoring cost?
    if not schedule_exists(ctx, ctx["targets"], ctx["limits"]):
        for key in enabled_rules(ctx):
            if schedule_exists(with_settings(ctx, rules=rules_without(ctx, key)),
                               ctx["targets"], ctx["limits"]):
                return {"failed": "rule", "rule": key, "with": "nutrition"}
        return {"failed": "nutrition"}
    # 3. Schedules exist, so only the budget can be stopping them.
    return {"failed": "budget"}


def cheapest_priced(plans):
    """The priced plan with the lowest full-shop cost, or None."""
    priced = [p for p in plans if p.get("full_cost") is not None]
    return min(priced, key=lambda p: p["full_cost"]) if priced else None


def settings_key():
    """The sidebar settings a plan was built with (shopping mode is checked
    separately), to spot plans that no longer match the sidebar."""
    return (postal, tuple(chosen_stores), float(budget), int(days), int(meals_per_day),
            int(recipes_per_week), bool(no_repeat), int(meat_per_day), float(calories),
            float(protein), tuple(sorted(nutrient_limits.items())))


def request_rebuild(updates):
    """Button callback: change settings, then build again on this rerun."""
    for key, value in updates.items():
        st.session_state[key] = value
    st.session_state["auto_build"] = True


# --- Build: fetch flyers, search for plans, store the result ------------------
build_clicked = st.button("Build my meal plan", type="primary", width="stretch")
if build_clicked or st.session_state.pop("auto_build", False):
    targets = {"calories": float(calories), "protein_g": float(protein)}
    store_deals = {}  # store -> its flyer deals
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
        store_deals = {"Food Basics": flyer}  # no stores chosen/fetched: saved flyer
    previously_used_names = set(st.session_state["used_recipe_names"])
    # Everything the search needs; kept in session state so later reruns
    # (pricing, the smallest-change search) use the same settings.
    ctx = {
        "store_deals": store_deals,
        "flyer": pd.concat(store_deals.values(), ignore_index=True),
        "postal": postal if chosen_stores else "",
        # Pantry as it was when this week's plans were built: pricing
        # subtracts it, and cooking a plan replaces it with what is left.
        "pantry": pantry.load(),
        "mode": shopping_mode if len(store_deals) > 1 else ONE_STORE,
        "weekly_budget": float(budget),
        "budget": float(plan_budget),  # weekly budget ÷ 7 × days
        "targets": targets,
        "limits": dict(nutrient_limits),
        "days": int(days), "meals_per_day": int(meals_per_day),
        "recipes_per_week": int(recipes_per_week),
        "rules": {"no_repeat": bool(no_repeat), "meat_per_day": int(meat_per_day)},
        "recipes": recipes[~recipes["name"].astype(str).str.casefold().isin(previously_used_names)],
        "recently_used": list(st.session_state["used_recipe_ids"]),
        "waste_penalties": dict(st.session_state.get("waste_penalties", {})),
        "ratings": {rid: list(rs) for rid, rs in st.session_state.get("ratings", {}).items()},
    }
    st.session_state["search_ctx"] = ctx
    st.session_state["store_deals"] = store_deals
    st.session_state["plan_postal"] = ctx["postal"]
    with st.spinner(f"Building {int(days)}-day schedules and pricing each full shop against "
                    f"your ${plan_budget:.2f} plan budget…"):
        result = run_search(ctx, targets, nutrient_limits)
        if result["status"] != "Optimal":
            # No valid schedule. Find which constraint fails and, if the
            # goals and rules can be met, the cheapest schedule that meets
            # them, to show how far over budget it is.
            result["diagnosis"] = diagnose(ctx)
            candidates = result.get("rejected_plans", [])
            if not candidates and result["diagnosis"]["failed"] == "budget":
                loose = run_search(ctx, targets, nutrient_limits, enforce_budget=False,
                                   max_candidates=6, n_plans=1)
                candidates = loose.get("rejected_plans", [])
            result["cheapest_over_budget"] = cheapest_priced(candidates)
    result["mode"] = ctx["mode"]
    result["settings_key"] = settings_key()
    st.session_state["basket_result"] = result
    # Forget the choices made on the previous build's plans.
    st.session_state.pop("chosen_plan_rank", None)
    st.session_state.pop("change_options", None)


def mark_plan_used(plan, mode):
    """Record a plan's recipes as used this month so later plans rotate,
    save what is left of this week's pack goods to the pantry, and remember
    the plan's recipes for rating."""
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
    """One metric per store: its total, tagged "Cheapest" and/or with its
    number of unpriced items."""
    cols = st.columns(len(totals))
    for col, (store, t) in zip(cols, totals.items()):
        value = f"${t['total']:.2f}"
        notes = (["Cheapest"] if store == cheapest else []) + (
            [f"{t['missing']} item(s) unpriced"] if t["missing"] else [])
        note = " · ".join(notes) or None
        col.metric(label.format(store=store), value, delta=note,
                   delta_color="normal" if store == cheapest else "off")


def render_costs(plan, comparison, mode):
    """Cost if you shop only at each store, and the multi-store estimate."""
    totals, cheapest, multi = comparison["totals"], comparison["cheapest"], comparison["multi"]
    st.markdown("**Full shop: every ingredient in the plan** (flyer sale prices where on sale, "
                "the store's regular price otherwise; pack goods like eggs and cheese bought once for "
                "the week; pantry leftovers used first; pantry staples like salt not counted)")
    store_total_columns(totals, cheapest, label="Cost if you shop only at {store}")

    # Several stores chosen: also show the split-shop total and where each recipe is bought.
    if len(totals) > 1:
        details = plan.get("selected_recipe_diagnostics", {})
        visits = {}  # store -> names of the recipes bought there
        for rid, store in multi["assignment"].items():
            visits.setdefault(store, []).append(details.get(rid, {}).get("recipe_name", f"Recipe {rid}"))
        # Stores visited only for items the recipe's own store does not sell,
        # or for weekly pack goods.
        for store in multi["by_store"]:
            visits.setdefault(store, [])
        breakdown = " · ".join(
            f"**{store}** ${multi['by_store'].get(store, 0.0):.2f} "
            f"({', '.join(names) if names else 'only items the other stores lack'})"
            for store, names in visits.items() if multi["by_store"].get(store, 0.0) > 0 or names)
        st.metric("Cost if you split the shop across stores", f"${multi['total']:.2f}",
                  delta=f"{multi['missing']} item(s) unpriced" if multi["missing"] else None,
                  delta_color="off")
        if multi.get("capped"):
            st.caption(f"Splitting the shop would cost more than shopping only at **{cheapest}**, "
                       f"so the split is just {cheapest}'s bill: {breakdown}.")
        else:
            st.caption(f"The cheapest way to split the recipes across your stores: {breakdown}. "
                       "Any ingredient a recipe's store doesn't sell is bought at another store, "
                       "and weekly pack goods (eggs, cheese, milk…) are bought once, at the "
                       "cheapest store you visit.")
        if cheapest and multi["total"] >= totals[cheapest]["total"] - 0.005:
            st.info(f"Shopping only at **{cheapest}** costs the same or less for this plan, "
                    "so there is nothing to save by going to several stores.")
        else:
            saving = totals[cheapest]["total"] - multi["total"] if cheapest else 0.0
            st.caption(f"Going to several stores saves ${saving:.2f} compared with only {cheapest}.")

    if not st.session_state.get("plan_postal"):
        st.caption("Enter a postal code and stores to see regular prices for items not on sale.")

    # The shopping list for the way the user chose to shop.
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


# Column names for the schedule table, by meals per day.
MEAL_NAMES = {1: ["Meal"], 2: ["Lunch", "Dinner"], 3: ["Breakfast", "Lunch", "Dinner"],
              4: ["Breakfast", "Lunch", "Snack", "Dinner"]}


def meal_names(n):
    """Names of a day's n meal slots ("Breakfast", ... or "Meal 1", ...)."""
    return MEAL_NAMES.get(n, [f"Meal {i}" for i in range(1, n + 1)])


def rule_checks(plan, rules):
    """(rule label, met?, detail) for each enabled rule, checked on the schedule."""
    out = []
    schedule = plan.get("schedule", [])
    if rules.get("no_repeat"):
        ok = all(len(set(day)) == len(day) for day in schedule)
        out.append((RULE_LABELS["no_repeat"], ok,
                    "every day's meals are different recipes" if ok else "a recipe repeats within a day"))
    need = rules.get("meat_per_day", 0)
    if need:
        meat = set(plan.get("meat_recipes", []))
        counts = [sum(rid in meat for rid in day) for day in schedule]
        ok = bool(counts) and min(counts) >= need
        out.append((f"{RULE_LABELS['meat_per_day']}: at least {need}", ok,
                    f"meat meals per day: {', '.join(str(c) for c in counts)}"))
    return out


def render_schedule(plan, ctx, mode, valid):
    """Day-by-day schedule, daily nutrition against the goals, cost against
    the plan budget, and the enabled rules."""
    names = {rid: plan.get("selected_recipe_diagnostics", {}).get(rid, {}).get("recipe_name", f"Recipe {rid}")
             for rid in plan["selected_recipes"]}
    schedule = plan.get("schedule", [])
    slots = meal_names(plan.get("meals_per_day", len(schedule[0]) if schedule else 0))
    st.markdown(f"**{len(schedule)}-day schedule** ({len(schedule) * len(slots)} meals, all filled)"
                if plan.get("schedule_complete") else "**Schedule (incomplete: not a valid plan)**")
    st.dataframe(pd.DataFrame([{"Day": f"Day {d}", **{slot: names.get(rid, rid) for slot, rid in zip(slots, day)}}
                               for d, day in enumerate(schedule, start=1)]),
                 hide_index=True, width="stretch")

    # One row per day: each goal's value with ✓/✗, plus other nutrients for reference.
    goals = goal_ranges(ctx) if ctx else []
    rows, all_ok = [], True
    for d, nut in enumerate(plan.get("nutrition_by_day", []), start=1):
        row = {"Day": f"Day {d}"}
        for key, label, low, high, unit in goals:
            v = nut[key]
            ok = (low is None or v >= low - 1e-6) and (high is None or v <= high + 1e-6)
            all_ok &= ok
            row[f"{label} ({range_text(low, high, unit)})"] = f"{v:.0f} {'✓' if ok else '✗'}"
        for key in ("calories", "protein_g", "fiber_g", "fat_g", "carbs_g"):
            if key not in {g[0] for g in goals}:
                row[f"{GOAL_LABELS[key]} (no goal)"] = f"{nut[key]:.0f}"
        rows.append(row)
    st.markdown("**Daily nutrition against your goals**"
                + (" (every day meets every goal)" if goals and all_ok else ""))
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")

    if ctx:
        total, missing = plan_cost(plan_comparisons(plan), mode)
        if total is not None:
            within = total <= ctx["budget"] + 1e-9
            st.metric(f"Total cost vs plan budget (${ctx['weekly_budget']:.2f}/week ÷ 7 × {ctx['days']} days)",
                      f"${total:.2f} of ${ctx['budget']:.2f}",
                      delta=(f"${ctx['budget'] - total:.2f} under" if within
                             else f"${total - ctx['budget']:.2f} over")
                            + (f" · {missing} item(s) unpriced" if missing else ""),
                      delta_color="normal" if within else "inverse")
        checks = rule_checks(plan, ctx["rules"])
        if checks:
            st.markdown("**Optional rules**")
            for label, ok, detail in checks:
                st.markdown(f"- {'✅' if ok else '❌'} {label}: {detail}")
        else:
            st.caption("No optional rules are turned on.")


def render_plan(plan, mode, valid=True):
    """Everything about one plan: schedule, costs, the "Cook this plan"
    button (only if valid), and each recipe's ingredient matches."""
    ctx = st.session_state.get("search_ctx")
    render_schedule(plan, ctx, mode, valid)
    st.caption(f"{sum(plan.get('servings_cooked', {}).values())} servings cooked in total.")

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

    # One expander per recipe: store prices, ingredients, steps, and matches.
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
            lines += [None] * (len(ingredients) - len(lines))  # pad if a line is missing
            # Each ingredient with its amount and where it comes from.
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



# --- Smallest change: what to relax when no plan is possible -----------------

def goal_change(goal, plan, ctx):
    """How a goal must change for `plan` to meet it on every day:
    (text, settings, relative size) or None."""
    values = [n[goal] for n in plan.get("nutrition_by_day", [])] or [plan["nutrition_per_day"][goal]]
    lo, hi = min(values), max(values)  # the plan's lowest and highest day
    if goal == "calories":
        target = ctx["targets"]["calories"]
        if lo < target - CALORIE_SHORTFALL:
            new = int(math.floor((lo + CALORIE_SHORTFALL) / 10) * 10)
            return (f"Calories: lower the daily target from {target:.0f} to {new} kcal "
                    f"(−{target - new:.0f} kcal; this plan's lightest day is {lo:.0f} kcal)",
                    {"calories": new}, (target - new) / target)
        if hi > target + CALORIE_LEEWAY:
            new = int(math.ceil((hi - CALORIE_LEEWAY) / 10) * 10)
            return (f"Calories: raise the daily target from {target:.0f} to {new} kcal "
                    f"(+{new - target:.0f} kcal; this plan's heaviest day is {hi:.0f} kcal)",
                    {"calories": new}, (new - target) / target)
        return None
    if goal == "protein_g":
        need = ctx["targets"]["protein_g"]
        if lo < need:
            new = int(math.floor(lo))
            return (f"Protein: lower the daily minimum from {need:.0f} g to {new} g "
                    f"(−{need - new:.0f} g)", {"protein": new}, (need - new) / need)
        if hi > need * (1 + PROTEIN_OVERSHOOT):
            new = int(math.ceil(hi / (1 + PROTEIN_OVERSHOOT)))
            return (f"Protein: raise the daily minimum from {need:.0f} g to {new} g (a day may go at "
                    f"most 50% over it; this plan's highest day has {hi:.0f} g)",
                    {"protein": new}, (new - need) / need)
        return None
    # An optional limit (fiber, fat, carbs): move whichever side is broken.
    low, high = ctx["limits"][goal]
    label = GOAL_LABELS[goal]
    if low and lo < low:
        new = int(math.floor(lo))
        return (f"{label}: lower the daily minimum from {low} g to {new} g (−{low - new} g)",
                {f"{goal}_min": new}, (low - new) / low)
    if high and hi > high:
        new = int(math.ceil(hi))
        return (f"{label}: raise the daily maximum from {high} g to {new} g (+{new - high} g)",
                {f"{goal}_max": new}, (new - high) / high)
    return None


def priced_plan(ctx, targets=None, limits=None):
    """The first schedule within budget under these settings, or None."""
    found = run_search(ctx, ctx["targets"] if targets is None else targets,
                       ctx["limits"] if limits is None else limits,
                       max_candidates=LOOSEN_CANDIDATES, n_plans=1)
    return found["plans"][0] if found["plans"] else None


def with_goal(ctx, setting, value):
    """Search settings with one nutrition setting (a sidebar key) changed."""
    targets, limits = dict(ctx["targets"]), dict(ctx["limits"])
    if setting == "calories":
        targets["calories"] = float(value)
    elif setting == "protein":
        targets["protein_g"] = float(value)
    else:
        goal, side = setting.rsplit("_", 1)
        low, high = limits[goal]
        limits[goal] = (value, high) if side == "min" else (low, value)
    return targets, limits


def current_goal(ctx, setting):
    """The current value of one nutrition setting (a sidebar key)."""
    if setting == "calories":
        return ctx["targets"]["calories"]
    if setting == "protein":
        return ctx["targets"]["protein_g"]
    goal, side = setting.rsplit("_", 1)
    return ctx["limits"][goal][0 if side == "min" else 1]


# (label, what the setting is, unit) for wording suggested changes.
GOAL_TEXT = {"calories": ("Calories", "daily target", "kcal"), "protein": ("Protein", "daily minimum", "g")}


def goal_text(setting, old, new):
    """A suggested change as a sentence: "Protein: lower the daily minimum
    from 85 to 71 g (-14 g)"."""
    if setting in GOAL_TEXT:
        label, what, unit = GOAL_TEXT[setting]
    else:
        goal, side = setting.rsplit("_", 1)
        label, what, unit = GOAL_LABELS[goal], f"daily {'minimum' if side == 'min' else 'maximum'}", "g"
    verb = "lower" if new < old else "raise"
    return f"{label}: {verb} the {what} from {old:.0f} to {new:.0f} {unit} ({new - old:+.0f} {unit})"


def closest_goal(ctx, setting, works, plan, progress):
    """Binary search between a goal value known to work (`works`, from a
    schedule found with the goal dropped) and the current value, for the
    value closest to the current one that still gives a schedule within
    budget. Returns (value, plan)."""
    step = 10 if setting == "calories" else 1  # precision: 10 kcal or 1 g
    fails = current_goal(ctx, setting)
    # Halve the gap each round until works and fails are one step apart.
    while abs(fails - works) > step:
        mid = int(round((works + fails) / 2 / step) * step)
        if mid in (works, fails):
            break
        progress(f"Narrowing down: {goal_text(setting, current_goal(ctx, setting), mid)}…")
        found = priced_plan(ctx, *with_goal(ctx, setting, mid))
        if found:
            works, plan = mid, found
        else:
            fails = mid
    return works, plan


def find_changes(ctx, result, progress):
    """Try each single change that could make a valid schedule possible
    (goals, budget, rules and coverage all met) and return the ones that
    work, smallest first. size = how big the change is relative to the
    current setting; turning off an optional rule counts as 0."""
    options = []

    def add(text, updates, size, plan):
        """Record one change that works, with the plan it gives."""
        options.append({"text": text, "updates": updates, "size": size,
                        "cost": plan["full_cost"] if plan else None,
                        "budget": (ctx["weekly_budget"] / 7
                                   * updates.get("days", ctx["days"]))})

    # A higher weekly budget: known from the cheapest schedule that meets
    # the goals, without another search.
    lowest = result.get("cheapest_over_budget")
    if lowest is not None and lowest.get("full_cost") is not None:
        weekly = float(math.ceil(lowest["full_cost"] * 7 / ctx["days"]))
        options.append({"text": f"Raise the weekly budget from ${ctx['weekly_budget']:.2f} to "
                                f"${weekly:.0f} (+{(weekly - ctx['weekly_budget']) / ctx['weekly_budget']:.0%}; "
                                f"plan budget ${weekly / 7 * ctx['days']:.2f})",
                        "updates": {"budget": weekly},
                        "size": (weekly - ctx["weekly_budget"]) / ctx["weekly_budget"],
                        "cost": lowest["full_cost"], "budget": weekly / 7 * ctx["days"]})

    for key in enabled_rules(ctx):
        progress(f"Trying without the rule \"{RULE_LABELS[key]}\"…")
        plan = priced_plan(with_settings(ctx, rules=rules_without(ctx, key)))
        if plan:
            add(f"Turn off the optional rule \"{RULE_LABELS[key]}\"",
                {f"rule_{key}": rules_without(ctx, key)[key]}, 0.0, plan)

    # Changes to the plan's shape: fewer meals, more days, more recipes.
    m = ctx["meals_per_day"]
    if m > 1:
        progress(f"Trying {m - 1} meals per day…")
        rules = dict(ctx["rules"], meat_per_day=min(ctx["rules"]["meat_per_day"], m - 1))
        plan = priced_plan(with_settings(ctx, meals_per_day=m - 1, rules=rules))
        if plan:
            add(f"Fewer meals per day: {m} → {m - 1}",
                {"meals_per_day": m - 1, "rule_meat_per_day": rules["meat_per_day"]}, 1 / m, plan)

    d = ctx["days"]
    if d < 14:
        progress(f"Trying a {d + 1}-day plan…")
        plan = priced_plan(with_settings(ctx, days=d + 1))
        if plan:
            add(f"A longer plan: {d} → {d + 1} days (plan budget grows to "
                f"${ctx['weekly_budget'] / 7 * (d + 1):.2f})", {"days": d + 1}, 1 / d, plan)

    r = ctx["recipes_per_week"]
    if r < 10:
        progress(f"Trying {r + 1} recipes to rotate…")
        plan = priced_plan(with_settings(ctx, recipes_per_week=r + 1))
        if plan:
            add(f"Rotate more recipes: {r} → {r + 1}", {"recipes_per_week": r + 1}, 1 / r, plan)

    # Relax nutrition goals: drop each goal, find a schedule within budget,
    # and say how far the goal must move for that schedule to meet it on
    # every day. If no single goal is enough, try relaxing all of them.
    goals = active_goals(ctx)
    tries = [[g] for g in goals] + ([goals] if len(goals) > 1 else [])
    relaxed_one = False
    for group in tries:
        if relaxed_one and len(group) > 1:
            break
        progress("Trying a looser " + " and ".join(GOAL_LABELS[g].lower() for g in group) + " goal…")
        plan = priced_plan(ctx, *without_goals(ctx, group))
        if not plan:
            continue
        changes = [c for c in (goal_change(g, plan, ctx) for g in group) if c]
        if len(group) == 1 and len(changes) == 1:
            # One goal: move it only as far as needed, not all the way to
            # what the first schedule found without it happens to give.
            (setting, value), = changes[0][1].items()
            old = current_goal(ctx, setting)
            value, plan = closest_goal(ctx, setting, value, plan, progress)
            changes = [(goal_text(setting, old, value), {setting: value}, abs(value - old) / old)]
        if changes:
            relaxed_one = relaxed_one or len(group) == 1
            add("; ".join(text for text, _, _ in changes),
                {k: v for _, u, _ in changes for k, v in u.items()},
                sum(size for _, _, size in changes), plan)
    return sorted(options, key=lambda o: o["size"])


# What to tell the user for each failed constraint (see diagnose()).
FAILURE_TEXT = {
    "coverage": "Not every meal slot can be filled: no combination of eligible recipes covers "
                "{slots} meals ({days} days × {meals} a day) with {recipes} recipe(s) to rotate.",
    "nutrition": "Nutrition: no complete schedule meets your nutrition goals on every day.",
    "budget": "Budget: schedules meeting your goals exist, but none fits your ${budget:.2f} plan "
              "budget (${weekly:.2f}/week ÷ 7 × {days} days).",
}


def render_conflict(result, mode):
    """No valid schedule: say which constraint failed and offer the changes
    that would make one possible. Nothing here is presented as a valid plan."""
    ctx = st.session_state.get("search_ctx")
    if not ctx:
        st.error("No valid schedule was found.")
        return
    diagnosis = result.get("diagnosis") or {"failed": "budget"}
    failed = diagnosis["failed"]
    fill = {"slots": ctx["days"] * ctx["meals_per_day"], "days": ctx["days"],
            "meals": ctx["meals_per_day"], "recipes": ctx["recipes_per_week"],
            "budget": ctx["budget"], "weekly": ctx["weekly_budget"]}
    st.error("No valid schedule. Failed constraint: " + (
        f"the optional rule \"{RULE_LABELS[diagnosis['rule']]}\", which cannot be met together "
        f"with your {'nutrition goals' if diagnosis.get('with') == 'nutrition' else 'meal slots'}."
        if failed == "rule" else FAILURE_TEXT[failed].format(**fill)))

    lowest = result.get("cheapest_over_budget")
    if failed == "budget":
        checked = result.get("candidates_checked", 0)
        where = "even when split across stores" if result.get("mode") == MULTI_STORE else "at every store"
        if checked:
            st.caption(f"Checked {checked} schedule(s) that meet your goals and rules: each one's full "
                       f"shop costs more than ${ctx['budget']:.2f} {where}.")

    st.markdown("**Smallest change that would make a schedule possible**")
    # None = not searched yet; [] = searched, nothing worked.
    options = st.session_state.get("change_options")
    if options is None:
        if st.button("Find the smallest change",
                     help="Tries each single change (an optional rule off, fewer meals per day, a "
                          "longer plan, more recipes, a looser nutrition goal) and prices the "
                          f"result against the budget, up to {LOOSEN_CANDIDATES} schedules each. "
                          "Can take a minute or two."):
            with st.status("Trying changes…") as status:
                st.session_state["change_options"] = find_changes(
                    ctx, result, lambda text: status.update(label=text))
            st.rerun()
        elif lowest is not None:
            weekly = float(math.ceil(lowest["full_cost"] * 7 / ctx["days"]))
            st.button(f"Or raise the weekly budget to ${weekly:.0f} and rebuild",
                      on_click=request_rebuild, args=({"budget": weekly},))
    elif not options:
        st.write("No single change we tried makes a valid schedule possible. Try combining changes, "
                 "e.g. a higher budget with a looser nutrition goal.")
    else:
        for i, option in enumerate(options):
            tag = "**Smallest change:** " if i == 0 else ""
            cost = (f" A schedule with this change costs **${option['cost']:.2f}** "
                    f"(plan budget ${option['budget']:.2f})." if option["cost"] is not None else "")
            st.markdown(f"{i + 1}. {tag}{option['text']}.{cost}")
            st.button("Apply and rebuild", key=f"change_{i}", on_click=request_rebuild,
                      args=(option["updates"],))

    if lowest is not None:
        shortfall = lowest["full_cost"] - ctx["budget"]
        st.markdown("**The lowest-cost schedule that meets your goals and rules**")
        st.write(f"It costs **${lowest['full_cost']:.2f}**, which is **${shortfall:.2f} over** your "
                 f"${ctx['budget']:.2f} plan budget"
                 + (f" (and {lowest['unpriced_count']} item(s) could not be priced)"
                    if lowest.get("unpriced_count") else "") + ".")
        if st.toggle("Show this schedule (over budget, so it is not offered for cooking)",
                     key="show_over_budget_plan"):
            with st.container(border=True):
                render_plan(lowest, mode, valid=False)


# --- Show the last build: plans in tabs, or why none was possible -------------
result = st.session_state.get("basket_result")
if result:
    if result.get("settings_key") != settings_key():
        st.warning("The sidebar settings changed since these plans were built, so they may not "
                   "match them (recipes, budget, rules or goals). Click **Build my meal plan** "
                   "to build plans for the new settings.", icon=":material/sync_problem:")
    mode = shopping_mode
    if result.get("mode") and result["mode"] != mode and len(st.session_state.get("store_deals") or {}) > 1:
        st.caption(f"You changed how you shop after building. The budget was checked for "
                   f"\"{result['mode']}\"; build again to re-check it.")
    if result["status"] == "Optimal":
        plans = result.get("plans", [])
        costs = {p["rank"]: plan_cost(plan_comparisons(p), mode) for p in plans}
        _ctx = st.session_state.get("search_ctx") or {}
        st.success(f"Found {len(plans)} complete {_ctx.get('days', '')}-day schedule(s) that meet your "
                   f"nutrition goals every day and fit your ${result['budget']:.2f} plan budget. "
                   "Pick one with **Cook this plan**.")
        if result.get("rejected_plans"):
            st.caption(f"{len(result['rejected_plans'])} other candidate schedule(s) were left out "
                       "because their full shop was over the plan budget at every store.")

        def tab_label(i, p):
            """Tab title: "Plan 1 · $42.10 (+1 unpriced)"."""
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
        # When recipes are the problem, show why each one was (not) eligible.
        if (result.get("diagnosis") or {}).get("failed") in ("coverage", "nutrition"):
            st.subheader("Recipe matching diagnostics")
            st.caption("Why each recipe was or was not eligible for a plan.")
            for recipe_id, info in result.get("recipe_diagnostics", {}).items():
                with st.expander(f"{info.get('recipe_name', recipe_id)} · {info.get('match_ratio', 0):.0%} flyer match"):
                    for reason in info.get("rejection_reasons", []):
                        st.write("Rejected:", reason)
                    st.write("Matched:", ", ".join(x["ingredient"] + " → " + x["flyer_item"] for x in info.get("matched_ingredients", [])) or "None")
                    st.write("Unmatched:", ", ".join(info.get("unmatched_ingredients", [])) or "None")
                    st.write("Pantry staples:", ", ".join(info.get("pantry_ingredients", [])) or "None")

# --- Rating: stars feed the solver's preference term on the next build --------
st.header("Rate a recipe")

# The recipe list is limited to one plan's recipes, never the whole database.
plan_recipe_sets = {}  # label -> [(recipe id, name)]
_plans = result.get("plans", []) if result and result.get("status") == "Optimal" else []
_chosen_rank = st.session_state.get("chosen_plan_rank")
for _i, _p in enumerate(_plans, start=1):
    _label = f"Plan {_i}" + (" (cooking this week)" if _p["rank"] == _chosen_rank else "")
    plan_recipe_sets[_label] = [
        (rid, _p["selected_recipe_diagnostics"].get(rid, {}).get("recipe_name", str(rid)))
        for rid in _p["selected_recipes"]]
# Also offer the last cooked plan, unless it is already one of the plans above.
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

# How each star rating affects future plans (see src/rating_model.py).
STAR_EFFECT = {5: "reward", 4: "reward", 3: "neutral", 2: "penalty", 1: "penalty"}
if chosen_id is not None:
    st.subheader("Rate it")
    st.caption("4–5 stars: future plans favour this recipe. 3 stars: no effect. "
               "1–2 stars: future plans avoid it. Rating a recipe again updates its average.")
    _past = st.session_state["ratings"].get(chosen_id, [])
    if _past:
        st.caption(f"Your ratings so far: {', '.join(f'{r}★' for r in _past)}")
    _stars = st.feedback("stars", key=f"stars_{chosen_id}")  # 0-4, or None
    if st.button("Save rating", disabled=_stars is None):
        stars = int(_stars) + 1  # the widget counts from 0
        st.session_state["ratings"].setdefault(chosen_id, []).append(stars)
        save_ratings(st.session_state["ratings"])
        effect = {"reward": "Future plans will favour this recipe.",
                  "neutral": "This leaves the recipe neutral.",
                  "penalty": "Future plans will avoid this recipe."}[STAR_EFFECT[stars]]
        st.success(f"Saved {stars}★ for {_names[chosen_id]}. {effect} "
                   "Build a new plan to apply it.")

if st.session_state.get("used_recipe_ids"):
    st.caption(f"Recipes already used this month in this browser session: {len(st.session_state['used_recipe_ids'])}")

with st.expander("Flyer products available to the planner"):
    st.dataframe(flyer[["item_name", "store", "price"]], hide_index=True, width="stretch")

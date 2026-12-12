"""Validation page: compares the planner with planning meals without it
(random recipes, no flyer, one store). Logic lives in src/validation.py;
settings come from the shared sidebar (app.py)."""
import random

import altair as alt
import pandas as pd
import streamlit as st

from src import flipp_client
from src.app_common import (
    MULTI_STORE, ONE_STORE, fetch_store_deals, get_data, goal_ranges, plan_cost, price_plan,
    range_text, run_search,
)
from src.store_compare import lookup_names
from src.validation import (
    CHEAPEST_STORE, PLANNER, RANDOM_STORE, SCENARIOS, baseline_weeks, evaluate, summarize,
)

# First three categorical slots of the validated reference palette (all
# pairs pass the colorblind checks in both modes; see the dataviz skill).
PALETTE = {"light": ["#257de0", "#f47230", "#00b894"], "dark": ["#338ced", "#e76624", "#00a888"]}
SCENARIO_ORDER = [PLANNER, RANDOM_STORE, CHEAPEST_STORE]  # fixed color/shape order
SHAPES = ["circle", "square", "diamond"]
DESCRIPTIONS = {
    PLANNER: "This app: recipes chosen from the flyers to meet your goals and budget.",
    RANDOM_STORE: "Picks recipes at random without looking at the flyer, and buys "
                  "everything at one of your stores, chosen at random.",
    CHEAPEST_STORE: "Picks recipes at random without looking at the flyer, but buys "
                    "everything at whichever of your stores is cheapest for them.",
}

st.title("Validation")
st.caption("Is the planner useful? It is compared with planning the week without it, "
           "measured on the two things the planner is built for: **meeting the daily "
           "nutrition goals** and **staying under budget**.")

try:
    recipes, flyer = get_data()
except Exception as exc:
    st.error(f"Could not load recipes or flyer data: {exc}")
    st.stop()

# The shared sidebar settings, in the forms the pricing and solver code expect.
s = st.session_state["settings"]
targets = {"calories": float(s["calories"]), "protein_g": float(s["protein"])}
goal_ctx = {"targets": targets, "limits": dict(s["nutrient_limits"])}
goals = goal_ranges(goal_ctx)
budget = float(s["plan_budget"])
stores_text = ", ".join(s["chosen_stores"]) or "Food Basics (saved flyer)"
mode = s["shopping_mode"] if len(s["chosen_stores"]) > 1 else ONE_STORE

with st.container(border=True):
    st.markdown("**Settings used** (change them in the sidebar)")
    st.markdown(
        f"- Stores: {stores_text}\n"
        f"- Plan: {s['days']} days × {s['meals_per_day']} meals, {s['recipes_per_week']} recipes\n"
        f"- Budget: **${budget:.2f}** (${s['budget']:.2f}/week ÷ 7 × {s['days']} days)\n"
        "- Daily goals: " + (", ".join(f"{label} {range_text(lo, hi, unit)}"
                                       for _, label, lo, hi, unit in goals) or "none"))
    if not s["postal"]:
        st.caption("No postal code: items not on the saved flyer have no regular price, so totals "
                   "are low. Enter a postal code and stores in the sidebar for a fair comparison.")

with st.form("validation_form", border=False):
    c1, c2 = st.columns(2)
    n_weeks = c1.number_input("Random weeks to simulate", min_value=10, max_value=500, value=100,
                              step=10, help="Each one is a week planned without the planner.")
    seed = c2.number_input("Random seed", min_value=0, value=42, step=1,
                           help="The same seed gives the same random weeks, so runs are repeatable.")
    run = st.form_submit_button("Run validation", type="primary", icon=":material/play_arrow:")


def settings_key():
    """The settings a run used, to warn when the sidebar has changed since."""
    return (s["postal"], tuple(s["chosen_stores"]), mode, budget, s["days"], s["meals_per_day"],
            s["recipes_per_week"], s["no_repeat"], s["meat_per_day"], tuple(sorted(targets.items())),
            tuple(sorted(s["nutrient_limits"].items())))


def run_validation():
    """Price the random weeks at the chosen stores, run the planner with the
    same settings, and return every result row plus a summary per scenario."""
    progress = st.progress(0.0, text="Fetching flyers…")
    store_deals = fetch_store_deals(s["postal"], s["chosen_stores"], flyer, report=False)
    names = dict(zip(recipes["id"], recipes["name"].astype(str)))
    pricing_ctx = {"recipes": recipes, "postal": s["postal"], "store_deals": store_deals,
                   "pantry": {}}  # empty pantry for everyone: a fair, fresh week

    # Baseline: random weeks, priced at every store.
    weeks = baseline_weeks(recipes, int(n_weeks), int(seed), int(s["recipes_per_week"]),
                           int(s["days"]), int(s["meals_per_day"]))
    if s["postal"]:
        progress.progress(0.05, text="Looking up regular prices (first run only; cached for a week)…")
        ids = {r for w in weeks for r in w["selected_recipes"]}
        ingredients = [i for ings in recipes[recipes["id"].isin(ids)]["ingredients"] for i in ings]
        def lookup_progress(done, total):
            """Move the progress bar as regular-price lookups finish."""
            progress.progress(0.05 + 0.05 * done / max(1, total),
                              text=f"Looking up regular prices: {done} of {total} new items "
                                   "(first run only; cached for a week)…")
        try:
            flipp_client.store_listings(s["postal"], lookup_names(ingredients), lookup_progress)
        except flipp_client.FlippError as exc:
            st.warning(f"Regular prices unavailable: {exc}")
    store_rng = random.Random(int(seed) + 1)  # repeatable "random store" picks
    rows = []
    for i, week in enumerate(weeks):
        progress.progress(0.1 + 0.6 * i / len(weeks), text=f"Pricing random week {i + 1} of {len(weeks)}…")
        comparison = price_plan(week, pricing_ctx)
        totals = comparison["totals"]
        store = store_rng.choice(sorted(totals))
        rows.append(evaluate(RANDOM_STORE, week, totals[store]["total"], totals[store]["missing"],
                             store, budget, goals, names))
        best = comparison["cheapest"] or store
        rows.append(evaluate(CHEAPEST_STORE, week, totals[best]["total"], totals[best]["missing"],
                             best, budget, goals, names))

    # The planner, with the same settings (no ratings or history, empty pantry).
    progress.progress(0.75, text="Running the meal planner with the same settings…")
    ctx = {"store_deals": store_deals, "flyer": pd.concat(store_deals.values(), ignore_index=True),
           "postal": s["postal"], "pantry": {}, "mode": mode, "weekly_budget": float(s["budget"]),
           "budget": budget, "targets": targets, "limits": dict(s["nutrient_limits"]),
           "days": int(s["days"]), "meals_per_day": int(s["meals_per_day"]),
           "recipes_per_week": int(s["recipes_per_week"]),
           "rules": {"no_repeat": bool(s["no_repeat"]), "meat_per_day": int(s["meat_per_day"])},
           "recipes": recipes, "recently_used": [], "waste_penalties": {}, "ratings": {}}
    result = run_search(ctx, targets, dict(s["nutrient_limits"]))
    for plan in result.get("plans", []):
        cost, missing = plan_cost(plan.get("comparison"), mode)
        store = ("several stores" if mode == MULTI_STORE
                 else (plan.get("comparison") or {}).get("cheapest") or "")
        rows.append(evaluate(PLANNER, plan, cost, missing, store, budget, goals, names))
    progress.empty()
    return {"rows": rows, "summary": summarize(rows, goals), "goals": goals, "budget": budget,
            "weeks": int(n_weeks), "seed": int(seed), "planner_plans": len(result.get("plans", [])),
            "planner_status": result["status"], "key": settings_key(), "mode": mode}


# Results are kept in session state so they survive page switches.
if run:
    st.session_state["validation"] = run_validation()

res = st.session_state.get("validation")
if not res:
    st.info("Choose how many random weeks to simulate and press **Run validation**. "
            "It uses the settings in the sidebar, the same ones the planner uses.")
    st.stop()

if res["key"] != settings_key():
    st.warning("The sidebar settings changed since this run. Run the validation again to compare "
               "with the new settings.", icon=":material/sync_problem:")

summary, rows = res["summary"], res["rows"]
df = pd.DataFrame(rows)
# Chart colours follow the app's light/dark theme; each scenario keeps its colour and shape.
theme = "dark" if st.context.theme.type == "dark" else "light"
colors = alt.Scale(domain=SCENARIO_ORDER, range=PALETTE[theme])
shapes = alt.Scale(domain=SCENARIO_ORDER, range=SHAPES)


def pct(x):
    """0.25 -> "25%"."""
    return f"{x:.0%}"


# --- Headline -----------------------------------------------------------------
base = summary.get(RANDOM_STORE)
planner = summary.get(PLANNER)
if base:
    line = (f"Without the planner, **{pct(base['nutrition_met'])}** of {res['weeks']} random weeks met "
            f"the daily nutrition goals, **{pct(base['under_budget'])}** stayed under the "
            f"${res['budget']:.2f} budget, and only **{pct(base['both'])}** did both.")
    if planner:
        line += (f" The planner's {res['planner_plans']} plan(s): **{pct(planner['both'])}** "
                 "met both.")
    else:
        line += (" The planner found **no valid plan** with these settings "
                 f"(status: {res['planner_status']}); see the Meal planner page for the "
                 "smallest change that would make one possible.")
        if res["planner_status"] == "Rejected":
            line += (" Its schedules met every goal and rule but went over budget. Here the "
                     "planner runs with an empty pantry (and no ratings) so the comparison is "
                     "fair, so a plan that fits on the Meal planner page thanks to your pantry "
                     "leftovers can be over budget here.")
    st.markdown(line)

# One card per scenario with its headline numbers.
cols = st.columns(len(SCENARIO_ORDER))
for col, scenario in zip(cols, SCENARIO_ORDER):
    with col.container(border=True):
        st.markdown(f"**{scenario}**")
        st.caption(DESCRIPTIONS[scenario])
        sm = summary.get(scenario)
        if not sm:
            st.write("No valid plan with these settings.")
            continue
        unit = "plan(s)" if scenario == PLANNER else "weeks"
        st.caption(f"{sm['weeks']} {unit}")
        m1, m2 = st.columns(2)
        m1.metric("Nutrition goals met", pct(sm["nutrition_met"]),
                  help="Share of weeks where every day meets every daily goal.")
        m2.metric("Under budget", pct(sm["under_budget"]),
                  help=f"Share of weeks whose full shop costs at most ${res['budget']:.2f}.")
        m3, m4 = st.columns(2)
        m3.metric("Both", pct(sm["both"]))
        m4.metric("Average cost", f"${sm['avg_cost']:.2f}" if sm["avg_cost"] is not None else "—")

# --- Chart: share of weeks meeting each measure -----------------------------------
st.subheader("How often each way of planning succeeds")
bars = pd.DataFrame([
    {"Scenario": sc, "Measure": label, "Share": summary[sc][key]}
    for sc in SCENARIO_ORDER if sc in summary
    for key, label in [("nutrition_met", "Nutrition goals met"), ("under_budget", "Under budget"),
                       ("both", "Both")]
])
bar_base = alt.Chart(bars).encode(
    x=alt.X("Measure:N", sort=["Nutrition goals met", "Under budget", "Both"], title=None,
            axis=alt.Axis(labelAngle=0)),
    xOffset=alt.XOffset("Scenario:N", sort=SCENARIO_ORDER, scale=alt.Scale(paddingInner=0.08)),
    y=alt.Y("Share:Q", title="Share of weeks", axis=alt.Axis(format="%"),
            scale=alt.Scale(domain=[0, 1.08])),
    tooltip=[alt.Tooltip("Scenario:N"), alt.Tooltip("Measure:N"),
             alt.Tooltip("Share:Q", format=".0%")],
)
bar_chart = (
    bar_base.mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4).encode(
        color=alt.Color("Scenario:N", scale=colors, legend=alt.Legend(orient="top", title=None)))
    # Value on every bar, so a 0% bar still reads as 0% rather than missing.
    + bar_base.mark_text(baseline="bottom", dy=-3, fontSize=12).encode(
        text=alt.Text("Share:Q", format=".0%"))
).properties(height=320)
st.altair_chart(bar_chart, width="stretch",
                alt="Bar chart: share of weeks meeting the nutrition goals, the budget, and both, "
                    "for the planner and the two ways of planning without it.")

# --- Charts: every week, cost against each goal -----------------------------------
st.subheader("Every week: cost against the daily goals")
st.caption("Each point is one week. The dashed line is the budget; the shaded band is the goal "
           "range. A point meets both only if it is left of the line and inside the band "
           "(the band shows the average day; a week can still miss on individual days).")
budget_df = pd.DataFrame({"x": [res["budget"]], "label": [f"Budget ${res['budget']:.0f}"]})
budget_rule = (
    alt.Chart(budget_df).mark_rule(strokeDash=[4, 4], strokeWidth=2, color="#999999").encode(x="x:Q")
    + alt.Chart(budget_df).mark_text(align="left", baseline="top", dx=5, fontSize=12,
                                     color="#888888").encode(x="x:Q", y=alt.value(4), text="label:N")
)
goal_charts = []  # one scatter chart per main goal
for key, label, low, high, unit in res["goals"]:
    if key not in ("calories", "protein_g"):
        continue  # optional limits are covered by the table below
    # Label at the right end of the band, where points are sparse.
    band_df = pd.DataFrame({"lo": [low or 0], "hi": [high if high is not None else low * 2],
                            "x": [df["cost"].max()], "label": [f"Goal {range_text(low, high, unit)}"]})
    band = (
        alt.Chart(band_df).mark_rect(opacity=0.12, color="#888888").encode(y="lo:Q", y2="hi:Q")
        + alt.Chart(band_df).mark_text(align="right", baseline="bottom", dy=-3, fontSize=12,
                                       color="#888888").encode(x="x:Q", y="hi:Q", text="label:N")
    )
    points = alt.Chart(df.dropna(subset=["cost"])).mark_point(filled=True, opacity=0.8).encode(
        x=alt.X("cost:Q", title="Full shop ($)"),
        y=alt.Y(f"{key}_avg:Q", title=f"Average daily {label.lower()} ({unit})"),
        color=alt.Color("scenario:N", scale=colors, legend=alt.Legend(orient="top", title=None)),
        shape=alt.Shape("scenario:N", scale=shapes, legend=None),
        # Planner points drawn larger so they stand out among the random weeks.
        size=alt.condition(alt.datum.scenario == PLANNER, alt.value(160), alt.value(60)),
        tooltip=[alt.Tooltip("scenario:N", title="Scenario"), alt.Tooltip("recipes:N", title="Recipes"),
                 alt.Tooltip("store:N", title="Store"), alt.Tooltip("cost:Q", title="Cost", format="$.2f"),
                 alt.Tooltip(f"{key}_avg:Q", title=f"{label}/day", format=".0f"),
                 alt.Tooltip("days_met:Q", title="Days meeting all goals")],
    )
    goal_charts.append((label, (band + budget_rule + points).properties(height=340)))
if goal_charts:
    for col, (label, chart) in zip(st.columns(len(goal_charts)), goal_charts):
        col.altair_chart(chart, width="stretch",
                         alt=f"Scatter plot of each week's full shop cost against its average "
                             f"daily {label.lower()}, with the budget line and goal range.")

# --- Table: how far from the goals ---------------------------------------------------
st.subheader("How far from the goals")
st.caption("For the weeks that missed a goal: how far outside it they were on average per day. "
           "For weeks over budget: by how much.")
gap_rows = []
for sc in SCENARIO_ORDER:
    sm = summary.get(sc)
    if not sm:
        continue
    row = {"Scenario": sc, "Days meeting all goals": pct(sm["avg_days_met"])}
    for key, g in sm["gaps"].items():
        row[f"{g['label']}: weeks missed"] = pct(g["weeks_missed"])
        row[f"{g['label']}: avg miss/day"] = (f"{g['avg_gap_when_missed']:.0f} {g['unit']}"
                                              if g["weeks_missed"] else "—")
    row["Weeks over budget"] = pct(1 - sm["under_budget"])
    row["Avg overspend"] = f"${sm['avg_over_by']:.2f}" if sm["avg_over_by"] else "—"
    gap_rows.append(row)
st.dataframe(pd.DataFrame(gap_rows), hide_index=True, width="stretch",
             alt="Table of how far each scenario's weeks were from the nutrition goals and budget.")

# Scenario -> number of weeks with at least one unpriced ingredient.
unpriced = {sc: summary[sc]["with_unpriced"] for sc in summary if summary[sc]["with_unpriced"]}
if unpriced:
    st.caption("Some ingredients had no price anywhere, so those weeks' costs are slightly "
               "understated: " + ", ".join(f"{sc}: {n} week(s)" for sc, n in unpriced.items()) + ".")

with st.expander("Every simulated week"):
    table = df[["scenario", "recipes", "store", "cost", "unpriced", "under_budget",
                "nutrition_met", "days_met", "days"]
               + [f"{g[0]}_avg" for g in res["goals"]]].rename(columns={
        "scenario": "Scenario", "recipes": "Recipes", "store": "Store", "cost": "Cost ($)",
        "unpriced": "Unpriced items", "under_budget": "Under budget", "nutrition_met": "Goals met",
        "days_met": "Days meeting goals", "days": "Days",
        **{f"{g[0]}_avg": f"{g[1]}/day ({g[4]})" for g in res["goals"]}})
    st.dataframe(table, hide_index=True, width="stretch",
                 column_config={"Cost ($)": st.column_config.NumberColumn(format="$%.2f")},
                 alt="Every simulated week with its cost and nutrition.")

st.caption(f"Seed {res['seed']}. Random weeks: recipes drawn from all {len(recipes)} recipes "
           "(distinct titles), eaten in rotation (one serving per meal), cooked as often as "
           "needed. All weeks are priced with the planner's own pricing (flyer price if on sale "
           "at that store, regular price otherwise) and an empty pantry. The planner runs with "
           "no ratings or recipe history so it gets no head start."
           + (" The planner is costed for several stores, as chosen in the sidebar."
              if res["mode"] == MULTI_STORE else ""))

from pathlib import Path
from datetime import date
from PIL import Image

import pandas as pd
import streamlit as st

from src.flipp_scraper import load_flipp_deals
from src.milp import solve_basket
from src.rating_model import RatingStore
from src.recipe_loader import load_recipes
from src.vision.leftover_detector import LeftoverDetector


ROOT = Path(__file__).resolve().parent

st.set_page_config(page_title="AI Meal Planner", page_icon="🥗", layout="wide")
st.title("🥗 AI Meal Planner")
st.caption("Build a weekly meal plan from recipes and Food Basics flyer deals.")

month_key = date.today().strftime("%Y-%m")
if st.session_state.get("history_month") != month_key:
    st.session_state["history_month"] = month_key
    st.session_state["used_recipe_ids"] = []
    st.session_state["used_recipe_names"] = []
    st.session_state["waste_penalties"] = {}


@st.cache_data
def load_data():
    recipes = load_recipes(ROOT / "data" / "recipes.csv")
    flyer = load_flipp_deals(ROOT / "data" / "foodbasics_flyer.json", "Food Basics")
    return recipes, flyer


@st.cache_resource
def get_leftover_detector():
    return LeftoverDetector()


try:
    recipes, flyer = load_data()
except Exception as exc:
    st.error(f"Could not load recipes or flyer data: {exc}")
    st.stop()

with st.sidebar:
    st.header("Plan settings")
    budget = st.number_input("Weekly budget ($)", min_value=1.0, value=50.0, step=5.0)
    days = st.number_input("Days", min_value=1, max_value=14, value=7)
    meals_per_day = st.number_input("Meals per day", min_value=1, max_value=6, value=3)
    recipes_per_week = st.number_input("Recipes to rotate", min_value=1, max_value=10, value=3)
    st.subheader("Daily nutrition goals")
    calories = st.number_input("Calories", min_value=0, value=1200, step=100)
    protein = st.number_input("Protein (g)", min_value=0, value=60, step=5)
    fiber = st.number_input("Fiber (g)", min_value=0, value=25, step=5)
    fat = st.number_input("Fat (g)", min_value=0, value=50, step=5)
    carbs = st.number_input("Carbohydrates (g)", min_value=0, value=150, step=10)

if st.button("Build my meal plan", type="primary", use_container_width=True):
    targets = {
        "calories": float(calories), "protein_g": float(protein),
        "fiber_g": float(fiber), "fat_g": float(fat), "carbs_g": float(carbs),
    }
    with st.spinner("Matching ingredients and building the basket…"):
        previously_used_names = set(st.session_state["used_recipe_names"])
        eligible_recipes = recipes[
            ~recipes["name"].astype(str).str.casefold().isin(previously_used_names)
        ]
        ratings = RatingStore()
        ratings.waste_penalties = dict(st.session_state.get("waste_penalties", {}))
        result = solve_basket(
            eligible_recipes, flyer, targets,
            ratings, budget=float(budget),
            days=int(days), meals_per_day=int(meals_per_day),
            recipes_per_week=int(recipes_per_week),
            recently_used=st.session_state["used_recipe_ids"],
        )
    st.session_state["basket_result"] = result
    if result["status"] == "Optimal":
        already_used = set(st.session_state["used_recipe_ids"])
        already_used.update(result["selected_recipes"])
        st.session_state["used_recipe_ids"] = list(already_used)
        used_names = set(st.session_state["used_recipe_names"])
        used_names.update(
            str(recipes.loc[recipes["id"] == rid, "name"].iloc[0]).casefold()
            for rid in result["selected_recipes"]
            if not recipes.loc[recipes["id"] == rid].empty
        )
        st.session_state["used_recipe_names"] = list(used_names)

result = st.session_state.get("basket_result")
if result:
    if result["status"] == "Optimal":
        spent = result["cost"] or 0
        remaining = result.get("budget_remaining")
        m1, m2, m3 = st.columns(3)
        m1.metric("Estimated flyer spend", f"${spent:.2f}")
        m2.metric("Budget", f"${result['budget']:.2f}")
        m3.metric("Budget remaining", f"${remaining:.2f}" if remaining is not None else "—")
        st.success(f"Plan found with {len(result['selected_recipes'])} recipes.")

        st.header("Recipes and ingredient matches")
        details = result.get("selected_recipe_diagnostics", {})
        for recipe_id in result["selected_recipes"]:
            info = details.get(recipe_id, {})
            name = info.get("recipe_name", f"Recipe {recipe_id}")
            recipe_rows = recipes[recipes["id"] == recipe_id]
            recipe = recipe_rows.iloc[0] if not recipe_rows.empty else None
            with st.expander(f"{name} · {info.get('match_ratio', 0):.0%} flyer match", expanded=True):
                st.caption(f"Recipe ID: {recipe_id} · Cooks: {info.get('cooks', '—')}")
                st.markdown("**Ingredients**")
                matched_by_ingredient = {
                    item["ingredient"]: item for item in info.get("matched_ingredients", [])
                }
                ingredients = recipe["ingredients"] if recipe is not None else []
                if ingredients:
                    for ingredient in ingredients:
                        match = matched_by_ingredient.get(ingredient)
                        if match:
                            st.markdown(f"- {ingredient} — **Flyer:** {match['flyer_item']} (${match['price']:.2f})")
                        elif ingredient in info.get("pantry_ingredients", []):
                            st.markdown(f"- {ingredient} — pantry staple")
                        else:
                            st.markdown(f"- {ingredient} — **No flyer match**")
                st.markdown("**Preparation steps**")
                directions = str(recipe.get("directions", "")).strip() if recipe is not None else ""
                st.write(directions if directions and directions.casefold() != "nan" else "Preparation steps are not available in the recipe data.")
                c1, c2 = st.columns(2)
                with c1:
                    st.markdown("**Matched to flyer**")
                    matched = info.get("matched_ingredients", [])
                    if matched:
                        st.dataframe(pd.DataFrame(matched), hide_index=True, use_container_width=True)
                    else:
                        st.write("No flyer matches recorded.")
                with c2:
                    st.markdown("**Unmatched ingredients**")
                    unmatched = info.get("unmatched_ingredients", [])
                    st.write(", ".join(unmatched) if unmatched else "None")
                    pantry = info.get("pantry_ingredients", [])
                    st.markdown("**Assumed pantry staples**")
                    st.write(", ".join(pantry) if pantry else "None")

        st.header("Shopping cart")
        purchases = result.get("purchases", [])
        if purchases:
            st.dataframe(pd.DataFrame(purchases), hide_index=True, use_container_width=True)
        else:
            st.info("The solver returned a plan without any flyer purchases.")
    else:
        st.error(f"No valid plan found. Solver status: {result['status']}.")
        st.write("Recipe matching diagnostics are still available below. Try adjusting the budget, nutrition goals, or number of recipes.")
        for recipe_id, info in result.get("recipe_diagnostics", {}).items():
            with st.expander(f"{info.get('recipe_name', recipe_id)} · {info.get('match_ratio', 0):.0%} flyer match"):
                st.write("Matched:", ", ".join(x["ingredient"] + " → " + x["flyer_item"] for x in info.get("matched_ingredients", [])) or "None")
                st.write("Unmatched:", ", ".join(info.get("unmatched_ingredients", [])) or "None")
                st.write("Pantry staples:", ", ".join(info.get("pantry_ingredients", [])) or "None")

st.header("Report leftovers")
st.caption("Upload a photo of the leftovers and choose the recipe they came from. The vision model identifies food labels; choose the leftover amount yourself because it does not measure portion size.")
upload = st.file_uploader("Upload a dish photo", type=["jpg", "jpeg", "png", "webp"])
recipe_options = recipes[["id", "name"]].drop_duplicates("id")
planned_ids = result.get("selected_recipes", []) if result else []
default_index = next((i for i, rid in enumerate(recipe_options["id"].tolist()) if rid in planned_ids), 0)
chosen_id = st.selectbox(
    "Which recipe was this?",
    recipe_options["id"].tolist(),
    index=default_index,
    format_func=lambda rid: recipe_options.loc[recipe_options["id"] == rid, "name"].iloc[0],
)
leftover_amount = st.select_slider("How much was left?", options=["A little", "Some", "A lot"], value="Some")
if st.button("Analyze leftovers", disabled=upload is None):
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
    st.dataframe(flyer[["item_name", "store", "price"]], hide_index=True, use_container_width=True)

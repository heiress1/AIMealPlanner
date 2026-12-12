# AI Meal Planner

Builds a weekly meal plan from a recipe database and this week's grocery
flyers. It picks the recipes, a day-by-day meal schedule and the shopping
list that cost the least while meeting your nutrition goals every day and
staying under your budget.

## Run it

### Requirements

- **Python 3.10 or newer** (developed on 3.10).
- **Windows** is needed for live grocery flyers, because the bundled Flipp
  tool (`flipp.exe.exe`) is a Windows program. On macOS or Linux the app
  still runs on the saved Food Basics flyer (see below).
- An internet connection, for installing packages and for live flyers.

### Setup

```powershell
git clone https://github.com/heiress1/AIMealPlanner.git
cd AIMealPlanner

python -m venv .venv
.\.venv\Scripts\Activate.ps1      # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

If PowerShell refuses to run the activate script, run
`Set-ExecutionPolicy -Scope Process Bypass` once and try again.

### Start the app

```powershell
streamlit run app.py
```

Open the address it prints (usually http://localhost:8501). Then:

1. In the sidebar, enter your **postal code** and pick one or more **stores**.
   Leave them empty to use the saved Food Basics flyer instead.
2. Set your **budget**, number of days, meals per day and nutrition goals.
3. Click **Build my meal plan**. You get the recipes, a day-by-day schedule,
   the shopping list and what it costs at each store.
4. Open the **Validation** page (sidebar menu) to see how the planner
   compares with planning without it.

### Things to know

- **Live flyers** are fetched through `flipp.exe.exe` in the project folder
  and saved in `data/flyer_cache/` so repeat runs are fast. Without a postal
  code and stores, or without the Flipp tool, the app uses
  `data/foodbasics_flyer.json`, which is included.
- **Your own data** (`data/pantry.json`, `data/ratings.json`,
  `data/cooked_plan.json`) is not in the repository. The app creates it when
  you cook a plan or rate a recipe, so a fresh clone starts with an empty
  pantry and no ratings.
- **No plan found?** The app tells you which rule failed (budget, nutrition,
  meal slots) and can suggest the smallest change that would work. A tight
  budget with many meals a day is the usual cause.

## How it works

1. **Load recipes** (`src/recipe_loader.py`). The recipe CSV is filtered to
   real meals (no desserts, drinks or sides). Each ingredients cell is split
   into clean ingredient names ("2 apples, diced" -> "apples"), and the
   per-serving nutrition is read.
2. **Get flyers** (`src/flipp_client.py`, `src/flipp_scraper.py`). For your
   postal code and chosen stores, each store's current flyer is fetched from
   Flipp and saved in `data/flyer_cache/`. Non-food items are dropped.
3. **Match ingredients to flyer items** (`src/ingredient_matcher.py`). Both
   sides are reduced to key words, so "boneless chicken breast" matches
   "chicken breast". Extra rules prevent false matches, such as raw pork
   matching "pork & beans". Pantry staples (salt, oil, rice...) are assumed
   to be on hand.
4. **Optimize** (`src/milp.py`). A mixed integer linear program, built with
   PuLP and solved by CBC, chooses which recipes to cook, how many servings
   to eat each day and how many packages to buy. It minimizes cost, adjusted
   by your star ratings, subject to:
   - every meal slot on every day filled;
   - calories and protein (plus optional fiber, fat and carb limits) met on
     **each** day;
   - the budget;
   - optional rules: no repeated recipe within a day, and a minimum number
     of meat meals per day.
5. **Price the full shop** (`src/store_compare.py`, `src/quantities.py`).
   Each candidate plan is priced as a real shop at every store: flyer price
   if on sale, otherwise the store's regular price (or Walmart's, as an
   estimate). Package sizes, pooling across recipes, and leftovers in your
   pantry are taken into account. Plans over budget are rejected and the
   solver tries the next cheapest, up to 20 candidates.
6. **Explain failures** (`app_pages/planner.py`). If no plan works, the app
   says which constraint failed (meal slots, a rule, nutrition or budget)
   and can search for the smallest change that would make a plan possible.
7. **Learn from feedback** (`src/rating_model.py`). 4–5 star ratings make a
   recipe more likely next time, 1–2 stars less likely, 3 stars has no
   effect. Leftover pack goods (eggs, cheese, milk...) from a cooked plan are
   saved to the pantry (`src/pantry.py`) and used up first the next week.

The **Validation** page (`app_pages/validation.py`, `src/validation.py`)
tests whether the planner helps. It compares the planner with weeks planned
without it (random recipes, no flyer, one store), on how often each meets
the nutrition goals, the budget, and both.

## Project structure

| File | What it does |
|---|---|
| `app.py` | Website entry point: the shared settings sidebar and the page navigation. |
| `app_pages/planner.py` | Meal planner page: build, show, cook and rate plans; diagnose failures. |
| `app_pages/validation.py` | Validation page: planner vs random weeks, with charts. |
| `requirements.txt` | Python packages to install (`streamlit`, `pulp`). |
| `flipp.exe.exe` | The Flipp command-line tool (Windows) used to fetch live flyers. |
| `src/app_common.py` | Shared app code: settings sidebar, data loading, saved state, pricing and plan search. |
| `src/recipe_loader.py` | Reads and cleans the recipe CSV. |
| `src/flipp_client.py` | Talks to Flipp: nearby stores, flyers, regular prices; caches everything. |
| `src/flipp_scraper.py` | Turns raw flyer records into a table of food items and prices. |
| `src/ingredient_matcher.py` | Matches ingredient names to product names. |
| `src/milp.py` | The optimizer (`solve_basket`), pantry staples and core-ingredient rules. |
| `src/quantities.py` | Amounts and package sizes: how many packages a recipe needs. |
| `src/store_compare.py` | Prices a plan at each store and finds the cheapest split across stores. |
| `src/pantry.py` | Leftovers carried over between weeks. |
| `src/rating_model.py` | Star ratings and leftover penalties, as preferences for the solver. |
| `src/validation.py` | Random baseline weeks and the measures used on the Validation page. |

## Data files

| File | Contents |
|---|---|
| `data/recipes.csv` | The recipe database. |
| `data/foodbasics_flyer.json` | A saved flyer, used when no stores are chosen. |
| `data/flyer_cache/` | Saved Flipp answers: flyers (until they expire), store lists (1 day), regular prices (1 week). |
| `data/pantry.json` | Leftovers from cooked plans. |
| `data/ratings.json` | Your star ratings. |
| `data/cooked_plan.json` | The last plan you cooked. |
| `data/waste_penalties.json` | Penalties for recipes reported as left over. |

## Adjusting assumptions

- **Package sizes** (a dozen eggs, a 400 g cheese block, 1 lb of meat...):
  `PACK_SIZES` and the constants below it in `src/quantities.py`.
- **Pantry staples**: `PANTRY_STAPLES` in `src/milp.py`.
- **Calorie and protein leeway**: `calorie_leeway`, `calorie_shortfall` and
  `nutrient_overshoot` in `solve_basket`, mirrored in `src/app_common.py`.
- **How much ratings matter**: `preference_weight` in `solve_basket`
  ($5 per point; 5 stars = 2 points).

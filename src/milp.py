from src.ingredient_matcher import match_ingredient
from src.ingredient_matcher import tokens
from src.quantities import fallback_packages, packages_per_cooking
import pulp

# Pantry staples are assumed to be on hand: never searched on the flyer and
# never counted in cost. Each staple lists the modifiers allowed alongside it,
# so "packed light brown sugar" and "kosher salt" normalize to sugar / salt,
# while "sugar snap peas", "red bell pepper" and "flour tortillas" do not.
_SALT_MODS = {"kosher", "sea", "table", "coarse", "fine", "flaky", "iodized", "seasoned"}
_SUGAR_MODS = {"white", "brown", "packed", "powdered", "confectioner", "confectioners",
               "granulated", "caster", "superfine", "vanilla", "cane", "raw",
               "turbinado", "icing", "demerara"}
_VINEGAR_MODS = {"white", "red", "wine", "cider", "apple", "balsamic", "rice",
                 "distilled", "sherry", "malt", "champagne", "seasoned"}
_STOCK_MODS = {"chicken", "beef", "vegetable", "low", "sodium", "reduced", "fat",
               "free", "cube", "granule", "base"}
PANTRY_STAPLES = {
    # staple phrase -> extra words allowed with it
    "salt": _SALT_MODS,
    "sugar": _SUGAR_MODS,
    "vinegar": _VINEGAR_MODS,
    "soy sauce": {"low", "sodium", "reduced"},
    "sherry": {"dry", "cooking", "cream"},
    "cooking wine": {"rice", "white", "red", "chinese", "shaoxing"},
    "pepper": {"black", "white", "cracked", "freshly", "coarsely", "peppercorn"},
    "peppercorn": {"black", "white", "whole"},
    "broth": _STOCK_MODS, "stock": _STOCK_MODS, "bouillon": _STOCK_MODS,
    "water": {"cold", "warm", "hot", "boiling", "ice"},
    "oil": {"olive", "vegetable", "canola", "sesame", "peanut", "sunflower",
            "cooking", "avocado", "coconut", "frying"},
    "cooking spray": {"nonstick", "non", "stick"},
    "butter": {"margarine"}, "margarine": set(),
    "flour": {"all", "purpose", "white", "wheat", "bread", "self", "rising"},
    "baking powder": set(), "baking soda": set(), "cornstarch": set(),
    "vanilla": {"extract", "pure"}, "honey": set(),
    "cinnamon": set(), "paprika": {"smoked", "sweet"}, "cumin": set(),
    "chili powder": set(), "garlic powder": set(), "onion powder": set(),
    "oregano": set(), "thyme": set(), "rosemary": set(), "nutmeg": set(),
    "bay leaf": set(), "basil": set(), "parsley": {"flake"},
    "italian seasoning": set(), "red pepper flake": set(), "cayenne pepper": set(),
    "mustard": {"dijon", "yellow", "dry", "prepared"}, "ketchup": set(),
    "worcestershire sauce": set(), "hot sauce": set(),
    # Condiments that contain a core word but are not the core food itself.
    "fish sauce": set(), "tomato paste": set(), "soup mix": {"onion", "dry"},
    # Treated as always on hand by user decision (2026-12-08).
    "garlic": {"clove", "head", "crushed", "pressed", "peeled"},
    "juice": {"lemon", "lime", "orange", "grapefruit", "squeezed", "freshly", "bottled"},
    # Plain rice of any variety. "Rice noodles", "rice paper", "cauliflower
    # rice" etc. are not staples: their other words are not allowed here.
    "rice": {"white", "brown", "long", "short", "medium", "grain", "jasmine", "basmati",
             "arborio", "sushi", "glutinous", "sticky", "sweet", "parboiled", "instant",
             "minute", "enriched", "converted", "uncooked", "cooked", "dry", "leftover",
             "cold", "day", "old", "steamed", "hot", "wild"},
}
# Words that may accompany any staple without changing what it is.
_GENERIC_MODIFIERS = {"taste", "to", "needed", "as", "more", "plus", "pinch",
                      "dash", "freshly", "for", "garnish", "serving", "pure"}

MEAT_TERMS = {"beef", "pork", "chicken", "turkey", "lamb", "veal", "duck", "fish",
              "salmon", "tuna", "ham", "bacon", "sausage", "shrimp", "prawn", "cod",
              "tilapia", "trout", "halibut", "crab", "scallop", "chorizo",
              "bass", "haddock", "pollock", "mackerel", "sardine", "snapper",
              "mahi", "swordfish", "catfish", "sole", "perch", "pickerel",
              "whitefish", "lobster", "mussel", "clam", "squid", "anchovy",
              "prosciutto", "venison", "steak", "hen"}  # hen: Cornish game hens
PRODUCE_TERMS = {"apple", "apricot", "avocado", "banana", "berry", "blueberry",
                 "blackberry", "cranberry", "cabbage", "carrot", "celery", "cherry",
                 "corn", "cucumber", "eggplant", "grape", "lemon", "lime", "mango",
                 "melon", "watermelon", "cantaloupe", "mushroom", "onion", "shallot",
                 "leek", "orange", "peach", "nectarine", "pear", "pepper", "jalapeno",
                 "pineapple", "plum", "pomegranate", "potato", "raspberry", "spinach",
                 "kale", "arugula", "strawberry", "tomato", "zucchini", "squash",
                 "pumpkin", "broccoli", "cauliflower", "lettuce", "garlic", "asparagus",
                 "beet", "parsnip", "turnip", "radish", "kiwi", "fig", "persimmon",
                 "artichoke", "okra", "sprout", "pea"}
GRAIN_TERMS = {"oat", "bran", "wheat", "barley", "rye", "rice", "quinoa", "millet",
               "buckwheat", "farro", "bulgur", "couscous", "cornmeal", "polenta"}
CORE_TERMS = MEAT_TERMS | PRODUCE_TERMS | GRAIN_TERMS
# Foods that are only required from the flyer when the recipe is named after
# them: "Avocado Toast with Egg" needs eggs, but a meatloaf's single egg does
# not make eggs a core ingredient.
TITLE_ONLY_TERMS = {"egg", "bean", "chickpea", "lentil", "tofu", "cheese", "feta",
                    "mozzarella", "parmesan", "cheddar", "yogurt"}


def is_pantry_staple(ingredient):
    """True when every word of the ingredient is explained by pantry staples
    (and their allowed modifiers), e.g. "salt and pepper", "kosher salt"."""
    remaining = set(tokens(ingredient)) - _GENERIC_MODIFIERS
    if not remaining:
        return False
    found = False
    # Longer phrases first so "garlic powder" wins over a bare "garlic".
    for phrase in sorted(PANTRY_STAPLES, key=lambda p: -len(p.split())):
        phrase_tokens = tokens(phrase)
        if phrase_tokens <= remaining:
            remaining -= phrase_tokens
            remaining -= {tok for m in PANTRY_STAPLES[phrase] for tok in tokens(m)}
            found = True
    return found and not remaining


def is_flyer_ingredient(ingredient, title_terms=frozenset()):
    """Core ingredients (meat, named produce, core grains, plus any food the
    recipe is named after) must be bought from the flyer."""
    return bool(tokens(ingredient) & (CORE_TERMS | set(title_terms)))


def defining_name_terms(recipe_name):
    """Foods named in the recipe title, e.g. {"apricot", "pork"} for
    "Apricot Pork Tenderloin", {"egg", "avocado"} for "Avocado Toast with Egg"."""
    return tokens(recipe_name) & (CORE_TERMS | TITLE_ONLY_TERMS)

def solve_basket(recipes_df, flyer_df, nutrition_targets, rating_store,
                 days=7, meals_per_day=3, budget=50.0,
                 travel_penalty=4.0, supplement_offsets=None,
                 recently_used=None, recipes_per_week=3,
                 calories_per_meal=400.0, preference_weight=5.0, n_plans=1,
                 min_new_recipes=None, meat_meals=0,
                 extra_servings=4, calorie_leeway=100.0, nutrient_overshoot=0.5,
                 nutrient_limits=None, calorie_shortfall=400.0,
                 accept=None, max_candidates=20):
    """nutrition_targets: required daily goals (calories is a ceiling, the
    rest are floors). nutrient_limits: optional user-chosen daily ranges,
    e.g. {"fiber_g": (20, None), "carbs_g": (None, 200)}; None = no bound.

    budget: caps the flyer sale items (a lower bound on the full shop, so
    it never removes a plan the full-shop check would keep). None = no cap.

    accept(plan) -> bool: optional final check on each candidate plan, e.g.
    pricing the full weekly shop against the budget. Candidates are tried in
    order of sale-item cost; a rejected one is excluded and the next tried,
    until n_plans are accepted, no candidate is left (result "exhausted"),
    or max_candidates have been checked. Rejected candidates are returned in
    "rejected_plans" (they meet every other goal)."""
    import math
    recently_used_set = set(recently_used or [])
    recipes_df = recipes_df[~recipes_df["id"].isin(recently_used_set)].copy()
    # One cooking of a recipe yields the servings listed in the recipe CSV.
    # Nutrition values are per serving, so each serving counts as one meal.
    # (calories_per_meal is no longer used; kept so existing callers work.)
    recipes_df["servings_per_cook"] = recipes_df["servings"].clip(lower=1).astype(int)

    offsets = dict(supplement_offsets or {})
    targets = {n: max(0.0, v * days - offsets.get(n, 0.0))
               for n, v in nutrition_targets.items()}

    flyer_df = flyer_df.groupby(["item_name","store"], as_index=False)["price"].min().reset_index(drop=True)
    recipe_ids = recipes_df["id"].tolist()
    flyer_idx = list(flyer_df.index)
    by_id = recipes_df.set_index("id")

    all_nutrients = ["calories", "protein_g", "fiber_g", "fat_g", "carbs_g"]
    nutrition = {rid: {n: float(by_id.loc[rid, n]) for n in all_nutrients}
                 for rid in recipe_ids}
    servings_per_cook = {rid: int(by_id.loc[rid, "servings_per_cook"])
                         for rid in recipe_ids}

    ingredient_to_flyer = {}
    recipe_match_ratio = {}
    ingredient_diagnostics = {}
    
    for rid in recipe_ids:
        ingredients = by_id.loc[rid, "ingredients"]
        matched_count = 0
        non_pantry_count = 0
        core_count = 0
        core_unmatched_count = 0
        matched = []
        unmatched = []
        pantry = []
        recipe_name = str(by_id.loc[rid, "name"])
        title_terms = defining_name_terms(recipe_name)

        for ing in ingredients:
            if is_pantry_staple(ing):
                pantry.append(ing)
                continue
            non_pantry_count += 1
            if not is_flyer_ingredient(ing, title_terms):
                unmatched.append(ing)
                continue
            core_count += 1
            m = match_ingredient(ing, flyer_df)
            if not m.empty:
                fi = m.index[0]
                ingredient_to_flyer[(rid, ing)] = fi
                matched.append({"ingredient": ing,
                                "flyer_item": str(flyer_df.loc[fi, "item_name"]),
                                "store": str(flyer_df.loc[fi, "store"]),
                                "price": float(flyer_df.loc[fi, "price"])})
                matched_count += 1
            else:
                unmatched.append(ing)
                core_unmatched_count += 1
                
        # Match % = matched non-pantry ingredients / all non-pantry ingredients.
        # Pantry staples are excluded from both numerator and denominator.
        recipe_match_ratio[rid] = matched_count / non_pantry_count if non_pantry_count else 0.0

        # Rejection rules, applied before the solver chooses anything.
        rejection_reasons = []
        if core_count == 0:
            rejection_reasons.append("No core ingredient (meat, produce or grain) to buy from the flyer.")
        unmatched_core = [i for i in unmatched if is_flyer_ingredient(i, title_terms)]
        unmatched_meat = [i for i in unmatched_core if tokens(i) & MEAT_TERMS]
        if unmatched_meat:
            rejection_reasons.append(f"Main meat not on the flyer: {', '.join(unmatched_meat)}.")
        other_core = [i for i in unmatched_core if i not in unmatched_meat]
        if other_core:
            rejection_reasons.append(f"Core ingredient not on the flyer: {', '.join(other_core)}.")
        # A title food is covered by a flyer match or by a pantry staple
        # (e.g. "Garlic Chicken" with garlic on hand).
        covered_terms = set().union(set(), *(tokens(m["ingredient"]) for m in matched),
                                    *(tokens(p) for p in pantry))
        missing_name_terms = sorted(title_terms - covered_terms)
        if missing_name_terms:
            rejection_reasons.append(
                f"Ingredient named in the title has no flyer match: {', '.join(missing_name_terms)}.")

        ingredient_diagnostics[rid] = {
            "recipe_name": recipe_name,
            "match_ratio": recipe_match_ratio[rid],
            "matched_ingredients": matched,
            "unmatched_ingredients": unmatched,
            "pantry_ingredients": pantry,
            "core_ingredients_count": core_count,
            "core_unmatched_count": core_unmatched_count,
            "non_pantry_ingredients_count": non_pantry_count,
            "rejection_reasons": rejection_reasons,
            "meat_focused": any(tokens(m["ingredient"]) & MEAT_TERMS for m in matched),
        }

    prob = pulp.LpProblem("basket", pulp.LpMinimize)
    cook = {rid: pulp.LpVariable(f"cook_{rid}", cat="Binary") for rid in recipe_ids}
    n_cooks = {rid: pulp.LpVariable(f"ncooks_{rid}", lowBound=0, cat="Integer") for rid in recipe_ids}
    buy = {fi: pulp.LpVariable(f"buy_{fi}", lowBound=0, cat="Integer") for fi in flyer_idx}

    for rid in recipe_ids:
        if ingredient_diagnostics[rid]["rejection_reasons"]:
            prob += cook[rid] == 0

    # Do not allow two entries with the same recipe title in one plan.
    title_groups = {}
    for rid in recipe_ids:
        title_key = " ".join(str(by_id.loc[rid, "name"]).casefold().split())
        title_groups.setdefault(title_key, []).append(rid)
    for duplicate_ids in title_groups.values():
        if len(duplicate_ids) > 1:
            prob += pulp.lpSum(cook[rid] for rid in duplicate_ids) <= 1

    # 1. Set up the real grocery cost variable
    # 1. Set up the real grocery cost variable
    grocery_cost = pulp.lpSum(flyer_df.loc[fi, "price"] * buy[fi] for fi in flyer_idx)

    # 2. Preferences: star ratings (4-5 reward, 3 neutral, 1-2 penalize)
    # and reported leftovers, at preference_weight dollars per point. A
    # reward lowers a recipe's cost to the solver, a penalty raises it. The
    # budget is unaffected: it limits the real grocery cost.
    preference_penalty = pulp.lpSum(
        -preference_weight * rating_store.preference(rid) * cook[rid]
        for rid in recipe_ids
    )

    # 3. Objective: Minimize (Grocery Cost + Preference Penalty)
    prob += grocery_cost + preference_penalty

    # Exactly N recipes
    prob += pulp.lpSum(cook.values()) == recipes_per_week

    # At least `meat_meals` recipes must be meat-focused: a meat or fish
    # ingredient bought from the flyer.
    if meat_meals:
        meat_recipes = [rid for rid in recipe_ids if ingredient_diagnostics[rid]["meat_focused"]]
        prob += pulp.lpSum(cook[rid] for rid in meat_recipes) >= min(int(meat_meals), recipes_per_week)

    # Meals: each selected recipe covers an equal share of the week's meals.
    # It is cooked only as often as that share needs (no extra cookings),
    # and total servings cooked may exceed the meals by at most
    # `extra_servings`, because some recipes simply make more than needed.
    total_meals = days * meals_per_day
    share = total_meals / recipes_per_week
    min_eaten = math.floor(share)
    needed = math.ceil(share)
    eat = {rid: pulp.LpVariable(f"eat_{rid}", lowBound=0, cat="Integer") for rid in recipe_ids}
    produced = {rid: n_cooks[rid] * servings_per_cook[rid] for rid in recipe_ids}
    for rid in recipe_ids:
        s = servings_per_cook[rid]
        prob += eat[rid] <= produced[rid]
        prob += eat[rid] >= cook[rid] * min_eaten
        prob += eat[rid] <= cook[rid] * needed
        prob += n_cooks[rid] <= cook[rid] * math.ceil(needed / s)
    prob += pulp.lpSum(eat.values()) == total_meals
    prob += pulp.lpSum(produced.values()) <= total_meals + extra_servings

    # Purchase timing rule (see src/quantities.py): packages bought of each
    # flyer item cover the week's total need across all selected recipes, so
    # pack goods are bought once and leftovers of meat/produce packages
    # carry over to later recipes. Unknown amounts fall back to one pack per
    # week (pack goods) or one package per cooking (meat, fish, produce).
    need_per_cook = {}   # fi -> {rid: packages per cooking}
    weekly_users = {}    # fi -> recipes using it as an unsized weekly pack
    has_lines = "ingredient_lines" in by_id.columns
    for rid in recipe_ids:
        names = by_id.loc[rid, "ingredients"]
        lines = by_id.loc[rid, "ingredient_lines"] if has_lines else [None] * len(names)
        for ing, line in zip(names, lines):
            fi = ingredient_to_flyer.get((rid, ing))
            if fi is None:
                continue
            kind, packages = packages_per_cooking(ing, line, str(flyer_df.loc[fi, "item_name"]))
            if packages is None:
                packages, per_cooking = fallback_packages(kind)
                if not per_cooking:
                    weekly_users.setdefault(fi, set()).add(rid)
                    continue
            need_per_cook.setdefault(fi, {}).setdefault(rid, 0.0)
            need_per_cook[fi][rid] += packages
    for fi in set(need_per_cook) | set(weekly_users):
        rids = need_per_cook.get(fi, {})
        prob += buy[fi] >= pulp.lpSum(p * n_cooks[rid] for rid, p in rids.items())
        for rid in set(rids) | weekly_users.get(fi, set()):
            prob += buy[fi] >= cook[rid]  # at least one package if the recipe is chosen

    # Nutrition, counted on the servings actually eaten this week.
    # Calories are a ceiling (daily target + calorie_leeway); the other
    # nutrients are floors that may overshoot by at most nutrient_overshoot.
    # A target of 0 means "no requirement" for that nutrient.
    for nutrient, target in targets.items():
        if target <= 0:
            continue
        total = pulp.lpSum(nutrition[rid][nutrient] * eat[rid] for rid in recipe_ids)
        if nutrient == "calories":
            prob += total <= target + calorie_leeway * days
            # Never fall more than calorie_shortfall below the daily target.
            # `target` is already the weekly total, so the daily shortfall is
            # multiplied by days, not the target.
            prob += total >= max(0.0, target - calorie_shortfall * days)
        else:
            prob += total >= target
            prob += total <= target * (1 + nutrient_overshoot)

    # Optional user-chosen daily ranges (e.g. fiber, fat, carbs).
    for nutrient, (low, high) in (nutrient_limits or {}).items():
        total = pulp.lpSum(nutrition[rid][nutrient] * eat[rid] for rid in recipe_ids)
        if low is not None:
            prob += total >= float(low) * days
        if high is not None:
            prob += total <= float(high) * days

    # Budget (flyer sale items; the full shop is checked by `accept`)
    if budget is not None:
        prob += grocery_cost <= budget

    # Solve for the cheapest plan, then re-solve for the next cheapest plan
    # that differs from every earlier one, up to n_plans plans. By default an
    # alternate shares no recipes with earlier plans.
    if min_new_recipes is None:
        min_new_recipes = recipes_per_week
    min_new_recipes = max(1, min(int(min_new_recipes), recipes_per_week))
    plans = []
    rejected_plans = []
    status = "Not Solved"
    exhausted = False
    checked = 0
    while len(plans) < max(1, n_plans) and checked < max(1, max_candidates):
        prob.solve(pulp.PULP_CBC_CMD(msg=False))
        solve_status = pulp.LpStatus[prob.status]
        if solve_status != "Optimal":
            exhausted = True
            if not plans and not rejected_plans:
                status = solve_status
            break
        checked += 1
        selected = [rid for rid in recipe_ids if cook[rid].value() and cook[rid].value() > 0.5]
        spent = float(pulp.value(grocery_cost))
        cooks = {rid: int(round(n_cooks[rid].value() or 0)) for rid in selected}
        eaten = {rid: int(round(eat[rid].value() or 0)) for rid in selected}
        plan = {
            "cost": spent,
            "budget_remaining": float(budget - spent) if budget is not None else None,
            "selected_recipes": selected,
            "cooks": cooks,
            "servings_eaten": eaten,
            "servings_cooked": {rid: cooks[rid] * servings_per_cook[rid] for rid in selected},
            "nutrition_per_day": {
                n: sum(nutrition[rid][n] * eaten[rid] for rid in selected) / days
                for n in all_nutrients
            },
            "selected_recipe_diagnostics": {
                rid: {**ingredient_diagnostics[rid], "selected": True, "cooks": cooks[rid],
                      "servings_cooked": cooks[rid] * servings_per_cook[rid],
                      "servings_eaten": eaten[rid]}
                for rid in selected
            },
            "purchases": [
                {"item": flyer_df.loc[fi, "item_name"],
                 "store": flyer_df.loc[fi, "store"],
                 "price": float(flyer_df.loc[fi, "price"]),
                 "qty": int(round(buy[fi].value())),
                 "subtotal": float(flyer_df.loc[fi, "price"] * round(buy[fi].value()))}
                for fi in flyer_idx if buy[fi].value() and buy[fi].value() > 0.5
            ],
        }
        if accept is None or accept(plan):
            status = "Optimal"
            plans.append(plan)
            # Each later plan must swap in at least min_new_recipes new
            # recipes (recipes_per_week = completely different recipes).
            prob += pulp.lpSum(cook[rid] for rid in selected) <= len(selected) - min_new_recipes
        else:
            rejected_plans.append(plan)
            # Rule out only this exact combination; the next candidate may
            # share recipes with it.
            prob += pulp.lpSum(cook[rid] for rid in selected) <= len(selected) - 1
    if not plans and rejected_plans:
        status = "Rejected"  # candidates met the goals but failed `accept`
    for rank, plan in enumerate(plans, start=1):
        plan["rank"] = rank
    for rank, plan in enumerate(rejected_plans, start=1):
        plan["rank"] = 100 + rank

    best = plans[0] if plans else None
    for rid in recipe_ids:
        ingredient_diagnostics[rid]["selected"] = bool(best and rid in best["selected_recipes"])
        d = ingredient_diagnostics[rid]
        errors = []
        if d["match_ratio"] >= 1.0 and d["unmatched_ingredients"]:
            errors.append("Match percentage is 100% but one or more non-pantry ingredients are unmatched.")
        if len(d["matched_ingredients"]) + len(d["unmatched_ingredients"]) != d["non_pantry_ingredients_count"]:
            errors.append("Matched + unmatched ingredients do not add up to the non-pantry total.")
        d["validation_errors"] = errors
    # Top-level keys describe the cheapest plan (kept for existing callers);
    # "plans" lists every plan found, cheapest first.
    return {
        "status": status,
        "exhausted": exhausted,
        "candidates_checked": checked,
        "rejected_plans": rejected_plans,
        "cost": best["cost"] if best else None,
        "budget": float(budget) if budget is not None else None,
        "budget_remaining": best["budget_remaining"] if best else None,
        "selected_recipes": best["selected_recipes"] if best else [],
        "recipe_diagnostics": ingredient_diagnostics,
        "selected_recipe_diagnostics": best["selected_recipe_diagnostics"] if best else {},
        "n_cooks": best["cooks"] if best else {},
        "purchases": best["purchases"] if best else [],
        "plans": plans,
    }

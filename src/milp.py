from src.ingredient_matcher import match_ingredient
import pulp

def solve_basket(recipes_df, flyer_df, nutrition_targets, rating_store,
                 days=7, meals_per_day=3, budget=50.0,
                 travel_penalty=4.0, supplement_offsets=None,
                 recently_used=None, recipes_per_week=3,
                 calories_per_meal=400.0 ):
    import math
    recently_used_set = set(recently_used or [])
    recipes_df = recipes_df[~recipes_df["id"].isin(recently_used_set)].copy()
    recipes_df["servings_per_cook"] = (
        recipes_df["calories"] / calories_per_meal
    ).apply(math.ceil).clip(lower=1).astype(int)

    offsets = dict(supplement_offsets or {})
    targets = {n: max(0.0, v * days - offsets.get(n, 0.0))
               for n, v in nutrition_targets.items()}

    flyer_df = flyer_df.groupby(["item_name","store"], as_index=False)["price"].min().reset_index(drop=True)
    recipe_ids = recipes_df["id"].tolist()
    flyer_idx = list(flyer_df.index)
    by_id = recipes_df.set_index("id")

    nutrition = {rid: {n: float(by_id.loc[rid, n]) for n in targets}
                 for rid in recipe_ids}
    servings_per_cook = {rid: int(by_id.loc[rid, "servings_per_cook"])
                         for rid in recipe_ids}

    ingredient_to_flyer = {}
    for rid in recipe_ids:
        for ing in by_id.loc[rid, "ingredients"]:
            m = match_ingredient(ing, flyer_df)
            if not m.empty:
                ingredient_to_flyer[(rid, ing)] = m.index[0]

    prob = pulp.LpProblem("basket", pulp.LpMinimize)
    cook = {rid: pulp.LpVariable(f"cook_{rid}", cat="Binary") for rid in recipe_ids}
    n_cooks = {rid: pulp.LpVariable(f"ncooks_{rid}", lowBound=0, cat="Integer") for rid in recipe_ids}
    buy = {fi: pulp.LpVariable(f"buy_{fi}", lowBound=0, cat="Integer") for fi in flyer_idx}

     # 1. Set up the real grocery cost variable
     # 1. Set up the real grocery cost variable
    grocery_cost = pulp.lpSum(flyer_df.loc[fi, "price"] * buy[fi] for fi in flyer_idx)

    # 2. Calculate preference penalty
    preference_penalty = 0
    for rid in recipe_ids:
        score = rating_store.get_score(rid)
        if score < 3.0: 
            preference_penalty += 5.0 * cook[rid] 

    # 3. Objective: Minimize (Grocery Cost + Preference Penalty)
    prob += grocery_cost + preference_penalty

    # Exactly N recipes
    prob += pulp.lpSum(cook.values()) == recipes_per_week

    # Each selected recipe cooked enough times to cover its share of meals
    meals_per_recipe = (days * meals_per_day) / recipes_per_week
    for rid in recipe_ids:
        prob += n_cooks[rid] <= cook[rid] * days * meals_per_day
        prob += n_cooks[rid] * servings_per_cook[rid] >= cook[rid] * meals_per_recipe

    # Buy 1 package per cooking per ingredient
    for rid in recipe_ids:
        for ing in by_id.loc[rid, "ingredients"]:
            fi = ingredient_to_flyer.get((rid, ing))
            if fi is not None:
                prob += buy[fi] >= n_cooks[rid]

    # Nutrition (scaled by total servings produced)
    for nutrient, target in targets.items():
        prob += pulp.lpSum(
            nutrition[rid][nutrient] * n_cooks[rid] * servings_per_cook[rid]
            for rid in recipe_ids
        ) >= target

    # Budget
    prob += pulp.lpSum(flyer_df.loc[fi, "price"] * buy[fi]
                       for fi in flyer_idx) <= budget

    prob.solve(pulp.PULP_CBC_CMD(msg=False))

    status = pulp.LpStatus[prob.status]
    selected = [rid for rid in recipe_ids if cook[rid].value() and cook[rid].value() > 0.5]
    return {
        "status": status,
        "cost": pulp.value(grocery_cost) if status == "Optimal" else None, # <-- Reports real cost!
        "selected_recipes": selected,
        "n_cooks": {rid: int(n_cooks[rid].value() or 0) for rid in recipe_ids},
        "purchases": [
            {"item": flyer_df.loc[fi, "item_name"],
             "store": flyer_df.loc[fi, "store"],
             "price": float(flyer_df.loc[fi, "price"]),
             "qty": int(buy[fi].value() or 0)}
            for fi in flyer_idx if buy[fi].value() and buy[fi].value() > 0
        ],
    }
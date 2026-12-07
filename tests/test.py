

recipes_real = load_recipes("/content/recipes.csv")
flyer_real = load_flipp_deals("/content/flyer.json", "Food Basics")
print("recipes:", len(recipes_real), "| flyer:", len(flyer_real))

# Match-rate audit — do this BEFORE calling solve_basket
all_ings = {ing for lst in recipes_real["ingredients"] for ing in lst}
unmatched = [ing for ing in all_ings if match_ingredient(ing, flyer_real).empty]
print(f"unmatched: {len(unmatched)}/{len(all_ings)}")
print("sample unmatched:", unmatched[:15])

# Keep only recipes where >=80% ingredients match
def match_ratio(ings):
    if not ings:
        return 0.0
    return sum(1 for i in ings if not match_ingredient(i, flyer_real).empty) / len(ings)

recipes_real["match_ratio"] = recipes_real["ingredients"].apply(match_ratio)
buyable = recipes_real[recipes_real["match_ratio"] >= 0.8].reset_index(drop=True)
print(f"buyable: {len(buyable)}/{len(recipes_real)}")

# Real targets: per-day values for a week of 3 meals/day
targets_real = {"calories": 2000, "protein_g": 100, "fiber_g": 30,
                "fat_g": 70, "carbs_g": 250}

result_real = solve_basket(buyable, flyer_real, targets_real,
                           days=1, meals_per_day=3, budget=50.0)
print(result_real["status"], "cost=$", result_real["cost"])
print("recipes:", result_real["selected_recipes"])
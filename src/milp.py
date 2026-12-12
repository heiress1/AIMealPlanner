"""
The meal-plan optimizer (MILP).

solve_basket() picks the recipes, a day-by-day meal schedule and the flyer
items to buy, at the lowest cost that meets the nutrition goals every day.
It describes the problem with PuLP and solves it with the CBC solver.

Also decides which ingredients count as pantry staples (assumed on hand)
and which are core ingredients that must be found on the flyer.
"""
from src.ingredient_matcher import match_ingredient
from src.ingredient_matcher import tokens
from src.quantities import fallback_packages, packages_per_cooking
import pulp

# Pantry staples are assumed to be on hand: never searched on the flyer and
# never counted in cost. Each staple lists the modifiers allowed alongside it,
# so "packed light brown sugar" and "kosher salt" normalize to sugar / salt,
# while "sugar snap peas", "red bell pepper" and "flour tortillas" do not.

#diff versions of salt and sugar and vingegar, and stock
_SALT_MODS = {"kosher", "sea", "table", "coarse", "fine", "flaky", "iodized", "seasoned"}
_SUGAR_MODS = {"white", "brown", "packed", "powdered", "confectioner", "confectioners",
               "granulated", "caster", "superfine", "vanilla", "cane", "raw",
               "turbinado", "icing", "demerara"}
_VINEGAR_MODS = {"white", "red", "wine", "cider", "apple", "balsamic", "rice",
                 "distilled", "sherry", "malt", "champagne", "seasoned"}
_STOCK_MODS = {"chicken", "beef", "vegetable", "low", "sodium", "reduced", "fat",
               "free", "cube", "granule", "base"}
PANTRY_STAPLES = {
    # staple phrase and extra words allowed with it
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

#these are terms that should be serached for on flyer
MEAT_TERMS = {"beef", "pork", "chicken", "turkey", "lamb", "veal", "duck", "fish",
              "salmon", "tuna", "ham", "bacon", "sausage", "shrimp", "prawn", "cod",
              "tilapia", "trout", "halibut", "crab", "scallop", "chorizo",
              "bass", "haddock", "pollock", "mackerel", "sardine", "snapper",
              "mahi", "swordfish", "catfish", "sole", "perch", "pickerel",
              "whitefish", "lobster", "mussel", "clam", "squid", "anchovy",
              "prosciutto", "venison", "steak", "hen"}  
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
# Any ingredient containing one of these words must be bought from the flyer.
CORE_TERMS = MEAT_TERMS | PRODUCE_TERMS | GRAIN_TERMS
# Foods that are only required from the flyer when the recipe is named after
# them: "Avocado Toast with Egg" needs eggs, but a meatloaf's single egg does
# not make eggs a core ingredient.
TITLE_ONLY_TERMS = {"egg", "bean", "chickpea", "lentil", "tofu", "cheese", "feta",
                    "mozzarella", "parmesan", "cheddar", "yogurt"}


#this is a dictionary where it caches the recipes ingredient that already found its flyer match from previous runs
#this way you don't have to rerun the algorithm each time for ingredients that have already found the flyer match
#instead of seraching through the entireflyer, it can just use a 0(1) check using the dictionary
#where it will return the row in the flyer that matches the ingredient
#if None then no match
#this is a dict of dict where the outer dict represents the combo of all stores and all deals the user chose
#the user can select in total 4 different store combinations
#the inner dict represents deals at those combo stores
# ex: {metro+foodbasics: {chicken breast: boneless chicken brest}, lawblaws + freshco : {tomatos: italian }}   
_MATCH_CACHE = {}
#only keeps the 4 most recent flyers and drops oldests
_MATCH_CACHE_SIZE = 4


def _flyer_matches(flyer_df):
    """Return the match cache for this flyer: {ingredient: flyer row index, or
    None if nothing matches}. The dict is shared so new calls can continue to fill in dictionary

    the key is a hash of the item name, store and price 
    this way it differentiate the same items in different stores. Only the
    _MATCH_CACHE_SIZE most recent flyers are kept (oldest dropped first), and
    the cache is in memory only, so it resets when the app restarts.
    """
    # the key is a hash of the item name, store and price 

    key = hash(tuple(zip(flyer_df["item_name"].astype(str), flyer_df["store"].astype(str),
                         flyer_df["price"].astype(float))))
    if key not in _MATCH_CACHE:
        while len(_MATCH_CACHE) >= _MATCH_CACHE_SIZE:
            _MATCH_CACHE.pop(next(iter(_MATCH_CACHE)))
        _MATCH_CACHE[key] = {}
    return _MATCH_CACHE[key]


def is_pantry_staple(ingredient):
    """True when every word of the ingredient is explained by pantry staples
    and their allowed modifiers, e.g. "salt and pepper", "kosher salt"."""
    remaining = set(tokens(ingredient)) - _GENERIC_MODIFIERS
    if not remaining:
        return False  # nothing left to identify (e.g. "to taste")
    found = False
    # Longer phrases first so "garlic powder" wins over a bare "garlic".
    for phrase in sorted(PANTRY_STAPLES, key=lambda p: -len(p.split())):
        phrase_tokens = tokens(phrase)
        if phrase_tokens <= remaining:
            remaining -= phrase_tokens  # the staple itself
            remaining -= {tok for m in PANTRY_STAPLES[phrase] for tok in tokens(m)}  # its allowed modifiers
            found = True
    # A staple was found and no other food word is left over.
    return found and not remaining


def is_flyer_ingredient(ingredient, title_terms=frozenset()):
    """Core ingredients like meat, named produce, core grains, plus any food the
    recipe is named after must be bought from the flyer.
    core meat and produce and grains is store in array on top of file"""
    return bool(tokens(ingredient) & (CORE_TERMS | set(title_terms)))


def defining_name_terms(recipe_name):
    """Foods named in the recipe title, e.g. {"apricot", "pork"} for
    "Apricot Pork Tenderloin", {"egg", "avocado"} for "Avocado Toast with Egg"
    if ingredients in recipe name not availible in flyer: it won't pick that recipe."""
    return tokens(recipe_name) & (CORE_TERMS | TITLE_ONLY_TERMS)

def solve_basket(recipes_df, flyer_df, nutrition_targets, rating_store,
                 days=7, meals_per_day=3, budget=50.0,
                 travel_penalty=4.0, supplement_offsets=None,
                 recently_used=None, recipes_per_week=3,
                 calories_per_meal=400.0, preference_weight=5.0, n_plans=1,
                 min_new_recipes=None, meat_meals=0,
                 extra_servings=4, calorie_leeway=100.0, nutrient_overshoot=0.5,
                 nutrient_limits=None, calorie_shortfall=400.0,
                 accept=None, max_candidates=20,
                 no_repeat_per_day=False, meat_meals_per_day=0):
    """nutrition_targets: required daily goals (calories is a ceiling, the
    rest are floors). nutrient_limits: optional user-chosen daily ranges,
    e.g. {"fiber_g": (20, None), "carbs_g": (None, 200)}; None = no bound.
    Every goal and limit must hold on EACH day of the schedule, not just on
    average.

    The plan is a schedule: every one of the `days` days gets exactly
    `meals_per_day` meals, each one serving of a selected recipe. Optional
    rules: no_repeat_per_day (a recipe at most once a day) and
    meat_meals_per_day (at least that many meat-focused meals each day).

    budget: caps the flyer sale items (a lower bound on the full shop, so
    it never removes a plan the full-shop check would keep). None = no cap.

    accept(plan) -> bool: optional final check on each candidate plan, e.g.
    pricing the full weekly shop against the budget. Candidates are tried in
    order of sale-item cost; a rejected one is excluded and the next tried,
    until n_plans are accepted, no candidate is left (result "exhausted"),
    or max_candidates have been checked. Rejected candidates are returned in
    "rejected_plans" (they meet every other goal)."""
    # HOW THIS FUNCTION WORKS, in one picture
    #
    #   1. Plain Python/pandas prepares the numbers (recipes, flyer prices,
    #      which ingredient matches which flyer item). No solver yet.
    #   2. PuLP (a modelling library) is used to DESCRIBE the problem: the
    #      unknowns (variables), the rules (constraints) and the goal
    #      (objective). PuLP does not solve anything itself. It just stores
    #      the description as Python objects.
    #   3. prob.solve(...) hands that description to CBC, a separate program
    #      (cbc.exe) that does the actual searching, and reads CBC's answer
    #      back into the variables.
    #   4. Plain Python turns the variable values into a plan (recipes,
    #      schedule, shopping list) and decides whether to accept it.
    import math
    # ===================== STEP 1: PREPARE THE DATA (plain pandas) =====================
    # Recipes cooked recently are dropped, so the plan never repeats them.
    # .copy() because we add a column below and must not change the caller's table.
    recently_used_set = set(recently_used or [])
    recipes_df = recipes_df[~recipes_df["id"].isin(recently_used_set)].copy()
    # One cooking of a recipe yields the servings listed in the recipe CSV.
    # Nutrition values are per serving, so each serving counts as one meal.
    # (calories_per_meal is no longer used; kept so existing callers work.)
    recipes_df["servings_per_cook"] = recipes_df["servings"].clip(lower=1).astype(int)

    # supplement_offsets: weekly amounts of a nutrient already covered by
    # something else (normally empty). Dividing by `days` turns the weekly
    # amount into a daily one, and it is subtracted from the goal. max(0, ...)
    # stops a goal going negative.
    offsets = dict(supplement_offsets or {})
    # Daily targets (supplement offsets are weekly totals, spread per day).
    daily_targets = {n: max(0.0, v - offsets.get(n, 0.0) / days)
                     for n, v in nutrition_targets.items()}

    # Build the two lists the model is made from, and a quick recipe lookup:
    #Flyer: if the same item appears more than once at the same store,keep only its cheapest price. 
    flyer_df = flyer_df.groupby(["item_name","store"], as_index=False)["price"].min().reset_index(drop=True)
    #every recipe still available, in order. The model gets one `cook` variable per id.
    recipe_ids = recipes_df["id"].tolist()
    #the flyer row numbers, in order (the `buy` variables)
    flyer_idx = list(flyer_df.index)
    #the recipe table indexed by id, so a recipe's fields can be read directly,
    by_id = recipes_df.set_index("id")

    # nutrition[rid][n] = nutrient n in ONE serving of recipe rid. The solver
    # multiplies these by servings eaten per day to check the daily goals.
    # float() turns pandas numbers into plain Python numbers for PuLP.
    all_nutrients = ["calories", "protein_g", "fiber_g", "fat_g", "carbs_g"]
    nutrition = {rid: {n: float(by_id.loc[rid, n]) for n in all_nutrients}
                 for rid in recipe_ids}
    servings_per_cook = {rid: int(by_id.loc[rid, "servings_per_cook"])
                         for rid in recipe_ids}

    # Results of ingredient matching, filled in by the loop below:
    ingredient_to_flyer = {}     # (recipe id, ingredient) -> flyer row to buy it from
    recipe_match_ratio = {}      # recipe id -> share of its ingredients found on the flyer
    ingredient_diagnostics = {}  # recipe id -> everything we learned (shown in the app)
    # Remembers earlier ingredient -> flyer row lookups for this flyer, because
    # match_ingredient is slow. It is shared, so filling it here speeds up later solves.
    match_cache = _flyer_matches(flyer_df)

    # ---- Match every ingredient of every recipe to the flyer ----

    for rid in recipe_ids:
        ingredients = by_id.loc[rid, "ingredients"]
        # Counters and lists for this one recipe:
        #   matched / unmatched / pantry  the three outcomes for an ingredient
        #   non_pantry_count              ingredients we would have to buy
        #   core_count                    those that must be on the flyer (meat, produce, grain, title foods)
        #   core_unmatched_count          core ingredients the flyer does not have
        matched_count = 0
        non_pantry_count = 0
        core_count = 0
        core_unmatched_count = 0
        matched = []
        unmatched = []
        pantry = []
        recipe_name = str(by_id.loc[rid, "name"])
        # Foods named in the title ("Apricot Pork Tenderloin" -> apricot, pork)
        # count as core even if they are not meat/produce/grain.
        title_terms = defining_name_terms(recipe_name)

        for ing in ingredients:
            # 1) Pantry staple (salt, oil, rice...): assumed on hand, costs
            #    nothing, never needs a flyer match.
            if is_pantry_staple(ing):
                pantry.append(ing)
                continue
            non_pantry_count += 1
            # 2) Minor ingredient (a sauce, a garnish): not worth requiring
            #    on the flyer, so it is skipped without counting against the recipe.
            if not is_flyer_ingredient(ing, title_terms):
                unmatched.append(ing)
                continue
            # 3) Core ingredient: find it on the flyer. match_ingredient returns
            #    matching rows cheapest first, so [0] is the cheapest match.
            #    The cache stores that row number, or None for "nothing matches".
            core_count += 1
            if ing not in match_cache:
                m = match_ingredient(ing, flyer_df)
                match_cache[ing] = None if m.empty else m.index[0]
            fi = match_cache[ing]
            if fi is not None:
                # This link is what later ties "cook this recipe" to "buy
                # this flyer item" in the cost constraints.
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

        # Rejection rules, applied before the solver chooses anything. A recipe
        # with any reason here is later forced to cook[rid] == 0, so CBC
        # never sees it as an option. Every reason is kept as text so the app
        # can tell the user why a recipe was ruled out.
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

        # Everything learned about this recipe, kept for the app's "why was
        # this recipe (not) chosen" views and for the model code below
        # ("rejection_reasons", "meat_focused").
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

    # ===================== STEP 2: DESCRIBE THE PROBLEM TO PuLP =====================
    # A MILP (mixed integer linear programming) has three parts:
    #   - variables:   the unknowns the solver is to choose like which recipe to choose 
    #   - constraints: rules every answer must obey like calories must be under 1800g
    #   - objective:   the one number to max or min like min money spent on groceries

    # PuLP lets us write these in ordinary Python. LpMinimize = "find the
    # cheapest answer". Nothing is solved on this line: it only creates an
    # empty model object, and every `prob += ...` below adds to it.
    prob = pulp.LpProblem("basket", pulp.LpMinimize)

    # VARIABLES. Each LpVariable is a named unknown. CBC will fill in its value.
    #   cook[rid]    Binary (0 or 1): do we cook this recipe or no?
    #   n_cooks[rid] Integer >= 0: how many times it is cooked
    #   buy[fi]      Integer >= 0: how many packages of flyer item fi to buy
    # "Integer"/"Binary" is the "I" in MILP. Without it the solver could say
    # "buy 2.3 packages". With it, CBC has to search for whole-number answers
    cook = {rid: pulp.LpVariable(f"cook_{rid}", cat="Binary") for rid in recipe_ids}
    n_cooks = {rid: pulp.LpVariable(f"ncooks_{rid}", lowBound=0, cat="Integer") for rid in recipe_ids}
    buy = {fi: pulp.LpVariable(f"buy_{fi}", lowBound=0, cat="Integer") for fi in flyer_idx}

    # CONSTRAINTS. Every `prob += <comparison>` below adds one rule, and they
    # are spread through the rest of this function, each next to the
    # variables it uses (recipe count, servings, schedule, buying,
    # nutrition per day, budget). CBC reads them all together, so their
    # order does not matter. PuLP turns `cook[rid] == 0` into a stored
    # equation, not a True/False.
    # The first rule: a recipe that failed the rejection rules above is
    # forced to 0, so CBC can never pick it.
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

    # 1. The real grocery cost: sum of price * packages bought. This is a
    # LINEAR expression (prices are fixed numbers, `buy` is the unknown), which
    # is why the problem can be solved as a linear program. lpSum is PuLP's
    # version of sum() that builds such an expression.
    grocery_cost = pulp.lpSum(flyer_df.loc[fi, "price"] * buy[fi] for fi in flyer_idx)

    # 2. Preferences: star ratings (4-5 reward, 3 neutral, 1-2 penalize)
    # and reported leftovers, at preference_weight dollars per point. A
    # reward lowers a recipe's cost to the solver, a penalty raises it. The
    # budget is unaffected: it limits the real grocery cost.
    preference_penalty = pulp.lpSum(
        -preference_weight * rating_store.preference(rid) * cook[rid]
        for rid in recipe_ids
    )

    # 3. Objective: Minimize (Grocery Cost + Preference Penalty).
    # This is what CBC tries to make as small as possible; every constraint
    # below only limits which answers are allowed.
    prob += grocery_cost + preference_penalty

    # Exactly N recipes: the sum of the 0/1 `cook` variables must equal N.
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
    # These link the variables together so one choice forces the others:
    # you cannot eat more servings than you cooked, and a recipe that is not
    # chosen (cook = 0) has its upper bounds multiplied by 0, so it is
    # eaten 0 times. This "x <= cook * big" pattern is how a yes/no decision
    # switches other quantities on and off in a MILP.
    for rid in recipe_ids:
        s = servings_per_cook[rid]
        prob += eat[rid] <= produced[rid]
        prob += eat[rid] >= cook[rid] * min_eaten
        prob += eat[rid] <= cook[rid] * needed
        prob += n_cooks[rid] <= cook[rid] * math.ceil(needed / s)
    prob += pulp.lpSum(eat.values()) == total_meals
    prob += pulp.lpSum(produced.values()) <= total_meals + extra_servings

    # The schedule: on[rid, d] = servings of recipe rid eaten on day d. Only
    # recipes that passed the rejection rules can appear. Every day has
    # exactly meals_per_day meals, so no slot is ever left empty.
    eligible = [rid for rid in recipe_ids if not ingredient_diagnostics[rid]["rejection_reasons"]]
    day_range = range(days)
    per_day_cap = 1 if no_repeat_per_day else meals_per_day
    on = {(rid, d): pulp.LpVariable(f"on_{rid}_{d}", lowBound=0, upBound=per_day_cap,
                                    cat="Integer")
          for rid in eligible for d in day_range}
    # The servings of a recipe spread over the days must add up to what is
    # eaten, a recipe can only appear on a day if it is chosen, and each
    # day's meals add up to exactly meals_per_day (so no slot stays empty).
    for rid in eligible:
        prob += eat[rid] == pulp.lpSum(on[rid, d] for d in day_range)
        for d in day_range:
            prob += on[rid, d] <= cook[rid] * per_day_cap
    for d in day_range:
        prob += pulp.lpSum(on[rid, d] for rid in eligible) == meals_per_day

    # Optional rule: at least `meat_meals_per_day` meat-focused meals a day.
    meat_ids = [rid for rid in eligible if ingredient_diagnostics[rid]["meat_focused"]]
    if meat_meals_per_day:
        need_meat = min(int(meat_meals_per_day), meals_per_day)
        for d in day_range:
            prob += pulp.lpSum(on[rid, d] for rid in meat_ids) >= need_meat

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
    # Link cooking to shopping: packages bought must cover what every
    # cooking needs. This is the constraint that connects the recipe
    # decisions (n_cooks) to the money (buy -> grocery_cost).
    for fi in set(need_per_cook) | set(weekly_users):
        rids = need_per_cook.get(fi, {})
        prob += buy[fi] >= pulp.lpSum(p * n_cooks[rid] for rid, p in rids.items())
        for rid in set(rids) | weekly_users.get(fi, set()):
            prob += buy[fi] >= cook[rid]  # at least one package if the recipe is chosen

    # Nutrition, checked on EACH day's meals. Calories must stay within
    # calorie_leeway over and calorie_shortfall under the daily target; the
    # other nutrients are floors that may overshoot by at most
    # nutrient_overshoot. A target of 0 means "no requirement".
    def day_total(nutrient, d):
        """Linear expression: total of `nutrient` eaten on day d."""
        return pulp.lpSum(nutrition[rid][nutrient] * on[rid, d] for rid in eligible)

    for nutrient, target in daily_targets.items():
        if target <= 0:
            continue
        for d in day_range:
            total = day_total(nutrient, d)
            if nutrient == "calories":
                prob += total <= target + calorie_leeway
                prob += total >= max(0.0, target - calorie_shortfall)
            else:
                prob += total >= target
                prob += total <= target * (1 + nutrient_overshoot)

    # Optional user-chosen daily ranges (e.g. fiber, fat, carbs), every day.
    for nutrient, (low, high) in (nutrient_limits or {}).items():
        for d in day_range:
            total = day_total(nutrient, d)
            if low is not None:
                prob += total >= float(low)
            if high is not None:
                prob += total <= float(high)

    # Budget (flyer sale items; the full shop is checked by `accept`).
    # The objective already pushes cost down, but this is a hard cap: any
    # answer above the budget is simply not allowed.
    if budget is not None:
        prob += grocery_cost <= budget

    # The model is now fully described: variables + constraints + objective,
    # all held in memory by PuLP. Nothing has been solved yet.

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
    # ===================== STEP 3: PuLP HANDS THE MODEL TO CBC =====================
    # The loop is the "try the cheapest plan, check it, ban it, try again"
    # cycle described in the docstring. Each pass is one full CBC run.
    while len(plans) < max(1, n_plans) and checked < max(1, max_candidates):
        # What prob.solve(PULP_CBC_CMD) does, step by step:
    
        # What CBC does inside step 3 (branch and bound):
        #  a. LP RELAXATION. It first pretends every Integer/Binary variable
        #     may be a fraction ("cook 0.4 of a recipe") and solves that
        #     easier problem with the simplex method, which walks along the
        #     corners of the feasible region to the cheapest one. The result
        #     is a lower bound: no whole-number answer can be cheaper.
        #  b. If every integer variable happens to come out whole, done.
        #     Usually some do not, e.g. cook_12 = 0.4.
        #  c. BRANCH. It picks a fractional variable and splits the problem
        #     in two: one copy with cook_12 = 0, one with cook_12 = 1. Each
        #     copy is solved the same way, which can split again. This builds
        #     a search tree.
        #  d. BOUND. Any branch whose relaxed cost is already worse than the
        #     best whole-number plan found so far is thrown away without
        #     searching further. This pruning is what makes it fast enough.
        #  e. CBC also adds cutting planes (extra constraints that trim off
        #     fractional answers without removing any whole-number one) and
        #     runs heuristics (quick guesses at a good whole-number plan) so
        #     it gets a good plan to prune against early.
        #  f. It stops when no branch is left that could beat the best plan,
        #     which proves that plan is the cheapest ("Optimal"), or when
        #     there is no whole-number answer at all ("Infeasible").
        #
        # Each call solves from scratch, using the model as it is NOW, which
        # includes any "ban this combination" constraints added at the end
        # of earlier passes.
        prob.solve(pulp.PULP_CBC_CMD(msg=False))
        # Translate PuLP's numeric status into text such as "Optimal" or "Infeasible".
        solve_status = pulp.LpStatus[prob.status]
        if solve_status != "Optimal":
            exhausted = True
            if not plans and not rejected_plans:
                status = solve_status
            break
        checked += 1
        # ============ STEP 4: READ CBC'S ANSWER BACK OUT OF THE VARIABLES ============
        # .value() is the number CBC chose. Binary variables can come back as
        # 0.9999999 (floating point), so compare with 0.5 and round integers.
        selected = [rid for rid in recipe_ids if cook[rid].value() and cook[rid].value() > 0.5]
        spent = float(pulp.value(grocery_cost))
        cooks = {rid: int(round(n_cooks[rid].value() or 0)) for rid in selected}
        eaten = {rid: int(round(eat[rid].value() or 0)) for rid in selected}
        # Day-by-day schedule; within a day, lighter meals come first.
        schedule = []
        for d in day_range:
            meals = []
            for rid in selected:
                v = on.get((rid, d))
                meals += [rid] * (int(round(v.value() or 0)) if v is not None else 0)
            meals.sort(key=lambda rid: nutrition[rid]["calories"])
            schedule.append(meals)
        nutrition_by_day = [{n: sum(nutrition[rid][n] for rid in meals) for n in all_nutrients}
                            for meals in schedule]
        plan = {
            "schedule": schedule,
            "nutrition_by_day": nutrition_by_day,
            # Never a partial schedule: every day has every meal filled.
            "schedule_complete": (len(schedule) == days
                                  and all(len(m) == meals_per_day for m in schedule)),
            "days": days,
            "meals_per_day": meals_per_day,
            "meat_recipes": [rid for rid in selected if rid in meat_ids],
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
        if plan["schedule_complete"] and (accept is None or accept(plan)):
            status = "Optimal"
            plans.append(plan)
            # Each later plan must swap in at least min_new_recipes new
            # recipes (recipes_per_week = completely different recipes).
            # This adds a NEW constraint to the same model object, so the
            # next prob.solve() sends CBC the original model plus this extra
            # rule. "At most len - k of the chosen recipes may be chosen
            # again" forces the next answer to differ.
            prob += pulp.lpSum(cook[rid] for rid in selected) <= len(selected) - min_new_recipes
        else:
            rejected_plans.append(plan)
            # Rule out only this exact combination; the next candidate may
            # share recipes with it. (Choosing all of `selected` again would
            # make the sum equal len(selected), which is now forbidden.)
            prob += pulp.lpSum(cook[rid] for rid in selected) <= len(selected) - 1
    # ===================== STEP 5: PACKAGE THE RESULT =====================
    # "Rejected" = the solver found schedules that met every goal, but none
    # passed `accept` (typically the full-shop price was over budget).
    if not plans and rejected_plans:
        status = "Rejected"  # candidates met the goals but failed `accept`
    # Rank 1 = cheapest accepted plan. Rejected plans are numbered 101, 102...
    # so they can never be mistaken for accepted ones.
    for rank, plan in enumerate(plans, start=1):
        plan["rank"] = rank
    for rank, plan in enumerate(rejected_plans, start=1):
        plan["rank"] = 100 + rank

    # Sanity checks on the matching, reported as "validation_errors" so a bug
    # in the matcher shows up in the app instead of silently skewing a plan.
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

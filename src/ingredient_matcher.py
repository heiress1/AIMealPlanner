"""
Match recipe ingredients to grocery items by their key words.

Both sides are reduced to a set of key words ("2 boneless chicken breasts,
diced" -> {chicken, breast}) and compared. Extra rules stop false matches:
raw meat never matches a processed product (pork vs "pork & beans"), some
foods have a list of words that make a product something else (egg vs
"egg nog"), and the product's head noun must be the ingredient
("Yoshi Egg playset" is a playset, not eggs).
"""
import re
import pandas as pd

# Words dropped before matching: preparation, size, quality, packaging and
# filler words that don't say which food it is.
_STOPWORDS = {
    "fresh", "large", "small", "medium", "chopped", "diced", "minced",
    "sliced", "peeled", "quartered", "halved", "grated", "shredded",
    "ripe", "unripe", "boneless", "skinless", "organic", "frozen",
    "canned", "dried", "raw", "cooked", "whole", "pieces", "halves",
    "sprigs", "leaves", "ground", "crushed", "unsalted", "salted",
    "extra", "virgin", "light", "dark", "optional", "divided",
    "about", "approximately", "cold", "warm", "hot", "room",
    "temperature", "unsweetened", "sweetened", "seeded", "pitted",
    "trimmed", "washed", "drained", "rinsed", "toasted",
    "and", "or", "with", "without", "of", "the", "a", "an",
    "into", "for", "in", "on", "at", "by",
    "jar", "can", "package", "pkg", "bag", "box", "bottle",
    "container", "loaf", "loaves",
}

# Different names for the same food, mapped to the name used for matching.
_ALIASES = {
    "scallion": "onion", "scallions": "onion",
    "aubergine": "eggplant", "courgette": "zucchini",
    "red onion": "onion", "red onions": "onion",
    "green onion": "onion", "green onions": "onion",
    "white onion": "onion", "yellow onion": "onion",
    "walnut pieces": "walnut",
}

# A product with any of these words is a prepared food, never raw meat.
_PROCESSED_MEAT_TERMS = {
    "bean", "beans", "sausage", "sausages", "roll", "rolls", "canned",
    "can", "meal", "dinner", "bacon", "ham", "salami", "pepperoni",
    "jerky", "nugget", "nuggets", "patty", "patties", "hotdog", "hotdogs",
    "wiener", "wieners", "cooked", "breaded", "battered", "bites",
    "soup", "noodle", "noodles", "broth", "pie", "pies", "strips",
}
# Meat names and cuts (not used by the matcher itself; kept for reference).
_RAW_MEAT_CUT_TERMS = {
    "shoulder", "loin", "chop", "chops", "roast", "tenderloin",
    "tenderloins", "rib", "ribs", "belly", "butt", "steak", "steaks",
    "ground", "mince", "minced", "chicken", "breast", "thigh", "thighs",
    "wing", "wings", "drumstick", "drumsticks", "beef", "pork", "lamb",
}
# Words that describe a food but are not required to match
# ("boneless chicken breast" still matches "chicken breast").
_MATCH_MODIFIERS = {"bone", "in", "boneless", "skinless", "fresh", "whole", "ground", "minced", "diced", "chopped", "sliced", "large", "small", "organic"}


# Meats that get the strict raw-meat matching rules.
_RAW_MEATS = {"pork", "beef", "chicken", "turkey", "lamb", "veal"}
# food token -> product words that mean the product is something else
_NOT_THE_FOOD = {
    "egg": {"nog", "noodle", "noodles", "bake", "bakes", "bites", "boiled",
            "white", "whites", "chocolate", "creme", "mini", "roll", "rolls",
            "surprise", "toy", "gecko", "burrito"},
    "milk": {"shake", "shakes", "nesquik", "coconut", "almond", "oat", "soy",
             "chocolate", "condensed", "evaporated", "rolo", "cashew"},
    "bean": {"coffee", "pork", "jelly", "espresso", "vanilla"},
    "cheese": {"sticks", "poppers", "cake", "cheesecake", "crackers", "macaroni", "mac",
               "dinner", "pasta", "sauce", "spread", "frosting", "perogie", "perogies"},
}
# Ground meat prefers a ground product when there is a choice.
_GROUND_TERMS = {"ground", "mince", "minced"}
# A raw-meat product names a cut (or is sold "fresh"); this keeps out soups,
# pies and other products that merely contain the meat.
_CUT_WORDS = {"breast", "breasts", "thigh", "thighs", "wing", "wings", "drumstick",
              "drumsticks", "leg", "legs", "whole", "loin", "chop", "chops", "roast",
              "tenderloin", "tenderloins", "rib", "ribs", "steak", "steaks", "shoulder",
              "belly", "butt", "ground", "mince", "minced", "fresh", "stewing", "cubes"}


def _is_raw_meat_ingredient(ingredient: str) -> bool:
    """True if the ingredient is raw meat ("chicken thighs"), so it must
    match a raw cut, not a processed product. False for sausages, bacon,
    broth and other prepared meat items."""
    words = set(re.findall(r"[a-z]+", str(ingredient).casefold()))
    # "chicken sausage" or "beef bacon" is itself a processed product, so it
    # should be allowed to match processed flyer items.
    if words & _PROCESSED_MEAT_TERMS:
        return False
    # Broth, stock and bouillon mention a meat but are not raw meat.
    if words & {"broth", "stock", "bouillon", "base", "soup"}:
        return False
    return bool(words & _RAW_MEATS)


def _singular(word: str) -> str:
    """Crude singularizer: tomatoes -> tomato, cherries -> cherry, apples -> apple."""
    if len(word) <= 3 or not word.endswith("s") or word.endswith("ss"):
        return word
    if word.endswith("ies"):
        return word[:-3] + "y"
    if word.endswith("oes"):
        return word[:-2]
    return word[:-1]


def tokens(name: str) -> set[str]:
    """Lowercase, strip punctuation/stopwords, singularize. Return a token set."""
    s = str(name).lower()
    s = re.sub(r"\([^)]*\)", " ", s)  # drop "(about 2 cups)" notes
    s = re.sub(r"[-/]", " ", s)       # "bone-in" -> "bone in"
    s = re.sub(r"[^a-z\s]", " ", s)   # drop digits and punctuation
    toks = [t for t in s.split() if t and t not in _STOPWORDS and not t.isdigit()]
    toks = [_singular(t) for t in toks]
    joined = " ".join(toks)  # whole phrase, so multi-word aliases can apply
    aliased = _ALIASES.get(joined, joined)
    return set(aliased.split())


# Units and pack words in product names, skipped when finding the head noun.
_SIZE_WORDS = {"g", "kg", "mg", "ml", "l", "lb", "lbs", "oz", "pk", "pack", "pkg",
               "ea", "each", "count", "ct", "x", "s", "per", "size", "value", "family"}


def _ordered_tokens(text: str) -> list[str]:
    """Like tokens(), but keeps word order (needed to find the head noun)."""
    s = re.sub(r"\([^)]*\)", " ", str(text).lower())
    s = re.sub(r"[-/]", " ", s)
    s = re.sub(r"[^a-z\s]", " ", s)
    return [_singular(t) for t in s.split()
            if t and t not in _STOPWORDS and t not in _SIZE_WORDS]


# Trailing words that describe the packaging or cut rather than the food,
# skipped when finding a flyer item's head noun ("salmon fillets" -> salmon).
_GENERIC_TAIL = {"fillet", "portion", "piece", "slice", "block", "bag", "tray",
                 "clamshell", "bunch", "head", "product", "grade", "variety",
                 "assorted", "selected", "box", "jar", "tub", "bottle", "carton"}


def _head(text: str, skip_generic: bool = False) -> str | None:
    """The head noun: the last key word, which usually says what the thing
    is ("cheddar cheese" -> cheese). skip_generic also skips packaging words
    at the end ("salmon fillets" -> salmon). None if no key word is left."""
    toks = [t for t in _ordered_tokens(text) if t not in _MATCH_MODIFIERS]
    if skip_generic:
        toks = [t for t in toks if t not in _GENERIC_TAIL] or toks
    return toks[-1] if toks else None


# Heads that name a different product once their variety is dropped
# ("balsamic glaze" is not "glaze", "fish sauce" is not "sauce").
_NOT_GENERIC = {"sauce", "glaze", "mix", "seasoning", "powder", "paste", "extract",
                "juice", "spread", "dressing", "syrup", "oil", "soup", "stock", "broth",
                "cream", "filling", "topping", "liqueur", "wine", "leaf", "leave"}


def generic_name(ingredient: str) -> tuple[str | None, str | None]:
    """
    The ingredient without its variety, for a price search when the exact
    ingredient is not sold: "day-old bread" -> "bread", "thick slices of
    French bread" -> "bread", "ball burrata cheese" -> "cheese".
    Returns (generic, None) or (None, reason it has no generic name).
    """
    head = _head(ingredient, skip_generic=True)
    head = _ALIASES.get(head, head)
    if not head:
        return None, "no food word to search"
    meat = sorted(tokens(ingredient) & _RAW_MEATS)
    if meat and head not in _RAW_MEATS:
        head = meat[0]  # "chicken breast halves" -> "chicken", not "breast"
    if not (tokens(ingredient) - _MATCH_MODIFIERS) - {head}:
        return None, "it is already the plain name"
    if head in _NOT_GENERIC:
        return None, f'"{head}" on its own is a different product'
    return head, None


def _flyer_heads(name: str) -> set[str]:
    """Head nouns of a flyer item. Flyer names list alternatives, so each
    alternative has its own head: "BALDERSON CHEDDAR OR GOUDA CHEESE" ->
    {cheddar, cheese}; "Yoshi Egg playset" -> {playset}."""
    text = re.split(r"\bproduct of\b", str(name), flags=re.IGNORECASE)[0]  # drop "product of Mexico"
    pieces = re.split(r",|\bor\b|&|/|\band\b", text, flags=re.IGNORECASE)  # one piece per alternative
    heads = set()
    for piece in pieces:
        # "pasta with sauce": the product is the pasta
        main = re.split(r"\bwith\b", piece, maxsplit=1, flags=re.IGNORECASE)[0]
        h = _head(main, skip_generic=True)
        if h:
            heads.add(h)
    return heads


def _listing_head(name: str) -> str | None:
    """Head noun of an online listing: the last word of the part before the
    first comma / "with". "Great Value Blueberry Waffles, 280g" -> waffle,
    "Purina Fancy Feast Delights With Cheddar ..." -> delight."""
    main = re.split(r",| with | in | - ", str(name), maxsplit=1, flags=re.IGNORECASE)[0]
    return _head(main)


def match_ingredient(ingredient: str, flyer_df: pd.DataFrame,
                     min_overlap: int = 1, require_head: bool = False,
                     flyer_head: bool = True) -> pd.DataFrame:
    """
    Return flyer rows whose tokens overlap with the ingredient's tokens.

    "peeled and quartered kiwi" -> tokens {kiwi}
    "KIWIS"                      -> tokens {kiwi}
    overlap = 1 -> match.

    Among rows with the *same best overlap count*, return the cheapest.
    If there's no overlap, return an empty DataFrame.
    """
    ing_tokens = tokens(ingredient)
    if not ing_tokens:
        return flyer_df.iloc[0:0]  # nothing to match on: empty result

    # Facts about the ingredient, worked out once before scanning the flyer.
    raw_meat = _is_raw_meat_ingredient(ingredient)
    ing_words = set(re.findall(r"[a-z]+", str(ingredient).casefold()))
    meat_words = ing_words & _RAW_MEATS
    ing_is_ground = bool(ing_words & _GROUND_TERMS)
    ing_head = _head(ingredient, skip_generic=True)
    ing_head = _ALIASES.get(ing_head, ing_head)  # scallion -> onion

    scored = []  # (score, flyer row index, row) for every product that passes
    for idx, row in flyer_df.iterrows():
        product_name = str(row["item_name"])
        product_words = set(re.findall(r"[a-z]+", product_name.casefold()))
        flyer_tokens = tokens(row["item_name"])
        if raw_meat:
            # Raw meat: never a prepared product (wieners, pork & beans,
            # breaded bites). Any raw cut of the same meat is acceptable
            # (breast, wings, thighs and ground are interchangeable within the
            # same meat, e.g. ground chicken <-> chicken breast).
            if product_words & _PROCESSED_MEAT_TERMS:
                continue
            if not meat_words <= product_words:
                continue
            if not product_words & _CUT_WORDS:
                continue
            # Closest match first: an exact cut (breast -> breast) outranks a
            # substitute cut (thigh -> wings), and ground prefers ground;
            # remaining ties go to the cheapest.
            shared = len((ing_tokens - _MATCH_MODIFIERS) & flyer_tokens)
            same_form = int(ing_is_ground == bool(product_words & _GROUND_TERMS))
            scored.append(((shared, same_form), idx, row))
            continue
        # Products that contain the food's word but are a different food
        # (egg nog, egg noodles, coffee beans, pork & beans).
        if any(food in ing_tokens and (product_words - ing_words) & bad
               for food, bad in _NOT_THE_FOOD.items()):
            continue
        # Online listings: the ingredient must be the product itself, not a
        # flavour or component of it (cheddar cat food, blueberry waffles).
        if require_head and ing_head and _listing_head(product_name) != ing_head:
            continue
        # Flyer items: the ingredient must be one of the products listed
        # (not "Yoshi Egg playset" for eggs, not cheddar-flavoured crackers).
        if flyer_head and not require_head and ing_head and ing_head not in _flyer_heads(product_name):
            continue
        # Require all substantive ingredient words to appear in the product
        # name. A shared generic word (such as sugar or pork) is insufficient.
        required_tokens = ing_tokens - _MATCH_MODIFIERS
        if required_tokens and required_tokens.issubset(flyer_tokens):
            scored.append(((len(required_tokens), 0), idx, row))

    if not scored:
        return flyer_df.iloc[0:0]

    # Keep only the best-scoring products, cheapest first.
    best = max(s[0] for s in scored)
    # Keep the flyer DataFrame's original index: the MILP uses it to connect
    # each ingredient to the corresponding buy variable. Resetting here made
    # every match point at index 0, regardless of the actual product.
    best_rows = [(idx, row) for overlap, idx, row in scored if overlap == best]
    best_rows.sort(key=lambda pair: pair[1]["price"])
    return pd.DataFrame([row for _, row in best_rows],
                        index=[idx for idx, _ in best_rows])

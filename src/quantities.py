"""
Ingredient amounts and package sizes, for the purchase timing rule.

Purchase timing rule
- Pack goods (eggs, bread, cheese, dairy, grains, canned goods): bought once
  per week, sized to the week's total need across all recipes.
- Per-recipe goods (meat, fish, vegetables, fruit): bought for the recipes
  that need them; leftovers of a package cover later recipes that week.

Both reduce to: packages bought >= total amount needed this week / package
size. What differs is the fallback when an amount cannot be read:
- pack good: one package covers the week;
- per-recipe good: one package per cooking (the original package rule).

Flyers almost never state a package size, so standard sizes are assumed
below (PACK_SIZES / MEAT_PACKAGE_LB). Edit them to change the assumptions.
"""
from __future__ import annotations

import re

from src.ingredient_matcher import tokens

# The two kinds of goods (see the purchase timing rule above).
PACK = "weekly pack"
PER_RECIPE = "per recipe"

# Unicode fractions used in the recipe CSV, as numbers.
FRACTION_VALUES = {"½": 0.5, "¼": 0.25, "¾": 0.75, "⅓": 1 / 3, "⅔": 2 / 3,
                   "⅛": 0.125, "⅜": 0.375, "⅝": 0.625, "⅞": 0.875}

# unit word -> (dimension, factor to base unit). Bases: g, ml, count.
UNITS = {
    "lb": ("mass", 453.6), "lbs": ("mass", 453.6), "pound": ("mass", 453.6), "pounds": ("mass", 453.6),
    "oz": ("mass", 28.35), "ounce": ("mass", 28.35), "ounces": ("mass", 28.35),
    "g": ("mass", 1.0), "gram": ("mass", 1.0), "grams": ("mass", 1.0),
    "kg": ("mass", 1000.0), "kilogram": ("mass", 1000.0), "kilograms": ("mass", 1000.0),
    "cup": ("volume", 240.0), "cups": ("volume", 240.0),
    "tablespoon": ("volume", 15.0), "tablespoons": ("volume", 15.0), "tbsp": ("volume", 15.0),
    "teaspoon": ("volume", 5.0), "teaspoons": ("volume", 5.0), "tsp": ("volume", 5.0),
    "ml": ("volume", 1.0), "milliliter": ("volume", 1.0), "milliliters": ("volume", 1.0),
    "l": ("volume", 1000.0), "liter": ("volume", 1000.0), "liters": ("volume", 1000.0),
    "pint": ("volume", 473.0), "quart": ("volume", 946.0),
    "slice": ("slice", 1.0), "slices": ("slice", 1.0),
    "can": ("can", 1.0), "cans": ("can", 1.0),
}

# Pack goods: food word -> package contents in one or more dimensions.
# A recipe amount in any listed dimension is converted to packages.
PACK_SIZES = {
    "egg":       {"count": 12},                                   # a dozen
    "bread":     {"slice": 20, "count": 20, "volume": 2400},      # loaf ~ 10 cups cubed
    "bun":       {"count": 8}, "roll": {"count": 8}, "bagel": {"count": 6},
    "tortilla":  {"count": 10}, "pita": {"count": 6}, "muffin": {"count": 6},
    "cheese":    {"mass": 400, "volume": 960, "slice": 16},       # 400 g block ~ 4 cups shredded
    "cheddar":   {"mass": 400, "volume": 960, "slice": 16},
    "mozzarella": {"mass": 400, "volume": 960, "slice": 16},
    "parmesan":  {"mass": 250, "volume": 600},
    "feta":      {"mass": 200, "volume": 360},
    "milk":      {"volume": 2000},
    "cream":     {"volume": 473},                                 # incl. heavy / sour cream
    "yogurt":    {"volume": 650, "mass": 650},
    "rice":      {"mass": 900, "volume": 1200},                   # 900 g bag ~ 5 cups dry
    "pasta":     {"mass": 900, "volume": 2000}, "noodle": {"mass": 450, "volume": 1000},
    "spaghetti": {"mass": 900}, "macaroni": {"mass": 900, "volume": 2000},
    "oat":       {"mass": 1000, "volume": 2600},
    "quinoa":    {"mass": 900, "volume": 1200}, "couscous": {"mass": 900, "volume": 1200},
    "flour":     {"mass": 2500, "volume": 4800},
    "bean":      {"can": 1, "volume": 400, "mass": 400},          # 540 ml can ~ 2 cups drained
    "chickpea":  {"can": 1, "volume": 400, "mass": 400},
    "lentil":    {"can": 1, "volume": 400, "mass": 400},
    "tomato sauce": {"can": 1, "volume": 680}, "broth": {"volume": 900},
    "mayonnaise": {"volume": 890}, "butter": {"mass": 454, "volume": 480},
}

# Per-recipe goods.
MEAT_PACKAGE_LB = 1.0  # one package of meat or fish = 1 lb (user assumption)
MEAT_PIECE_LB = {      # weight of one counted piece, when a recipe counts pieces
    "breast": 0.4, "thigh": 0.25, "drumstick": 0.25, "leg": 0.5, "wing": 0.15,
    "chop": 0.4, "steak": 0.5, "fillet": 0.35, "sausage": 0.2, "tenderloin": 1.0,
}
PRODUCE_PACKAGE_G = 454.0  # one produce package = 1 lb when the recipe gives a weight

# Produce counted in pieces ("½ avocado", "2 lemons"): how many pieces one
# flyer package holds when the product name does not say. Avocados come in
# bags of about 5 (user). Anything not listed is assumed sold per piece.
PRODUCE_PACK_COUNT = {"avocado": 5}
# Approximate weight of one piece, for bags sold by weight ("ONIONS 3 LB").
PRODUCE_PIECE_G = {"onion": 200, "potato": 200, "apple": 180, "orange": 200,
                   "lemon": 100, "lime": 70, "carrot": 70, "pear": 180,
                   "peach": 150, "tomato": 120, "pepper": 150, "avocado": 170,
                   "persimmon": 200, "kiwi": 75, "mango": 300, "banana": 120,
                   "plum": 70, "cucumber": 300, "zucchini": 200, "grapefruit": 300,
                   "nectarine": 150, "clementine": 75, "mandarin": 75}

# Pack counts written in product names: "PKG OF 5", "12's", "18 pieces", "dozen".
_COUNT_IN_NAME = re.compile(
    r"(?:pkg|pack|bag|box|case)\s+of\s+(\d+)|(\d+)(?:'s|’s|s)\b|"
    r"(\d+)\s*(?:pack|pk|ct|count|pieces|pcs|piece|(?:(?:extra\s+)?large\s+|medium\s+|jumbo\s+)?eggs)\b|"
    r"\b(dozen)\b", re.IGNORECASE)
# Weights written in product names: "3 LB", "1.5 kg", "454 g".
_WEIGHT_IN_NAME = re.compile(r"(\d+(?:\.\d+)?)\s*(lb|lbs|kg|g)\b", re.IGNORECASE)


def count_in_name(product_name: str | None) -> int | None:
    """Pieces per package stated in a product name: "AVOCADOS, PKG OF 5" -> 5,
    "LARGE BROWN EGGS, 12's" -> 12, "Chicken Egg, 18 Pieces" -> 18."""
    if not product_name:
        return None
    m = _COUNT_IN_NAME.search(str(product_name))
    if not m:
        return None
    if m.group(4):
        return 12  # "dozen"
    n = int(next(g for g in m.groups()[:3] if g))
    return n if 1 < n <= 60 else None  # ignore implausible counts


def weight_in_name_g(product_name: str | None) -> float | None:
    """Package weight stated in a product name, in grams: "ONIONS 3 LB" -> 1360.8."""
    if not product_name:
        return None
    m = _WEIGHT_IN_NAME.search(str(product_name))
    if not m:
        return None
    unit = m.group(2).lower()
    factor = {"lb": 453.6, "lbs": 453.6, "kg": 1000.0, "g": 1.0}[unit]
    return float(m.group(1)) * factor

# One number in an ingredient line: "2", "1.5", "1/2" or "½".
_NUMBER = r"(\d+(?:\.\d+)?(?:\s*/\s*\d+)?|[½¼¾⅓⅔⅛⅜⅝⅞])"


def _to_float(text: str) -> float:
    """A number matched by _NUMBER as a float: "½" -> 0.5, "3/4" -> 0.75."""
    text = text.strip()
    if text in FRACTION_VALUES:
        return FRACTION_VALUES[text]
    if "/" in text:
        num, den = text.split("/")
        return float(num) / float(den)
    return float(text)


def parse_amount(line: str) -> tuple[float | None, str | None, float | None]:
    """
    Read the leading amount of a raw ingredient line.
    Returns (quantity, dimension, amount_in_base_units):
      "4 large eggs"                     -> (4, "count", 4)
      "1 ½ cups shredded cheddar"         -> (1.5, "volume", 360)
      "2 (6 ounce) chicken breast halves" -> (2, "mass", 340.2)
      "salt to taste"                     -> (None, None, None)
    """
    s = str(line).strip().lower()
    m = re.match(rf"^\s*{_NUMBER}(?:\s+{_NUMBER})?", s)
    if not m:
        return None, None, None  # no leading amount
    # "1 ½" = 1 + 0.5
    qty = _to_float(m.group(1)) + (_to_float(m.group(2)) if m.group(2) else 0.0)
    rest = s[m.end():].strip()
    rest = re.sub(r"^(?:to|-)\s*" + _NUMBER, "", rest).strip()  # "2 to 3 cups" -> 2

    # "2 (6 ounce) packages" / "1 (3 pound) whole chicken": size in brackets
    paren = re.match(rf"^\(\s*{_NUMBER}(?:\s+{_NUMBER})?\s*([a-z]+)\s*\)", rest)
    if paren and paren.group(3) in UNITS:
        dim, factor = UNITS[paren.group(3)]
        size = _to_float(paren.group(1)) + (_to_float(paren.group(2)) if paren.group(2) else 0.0)
        return qty, dim, qty * size * factor

    # "2 cups ...": a unit word right after the number
    word = re.match(r"^([a-z]+)\b", rest)
    if word and word.group(1) in UNITS:
        dim, factor = UNITS[word.group(1)]
        return qty, dim, qty * factor
    return qty, "count", qty  # no unit: a count of pieces ("4 eggs")


def _pack_key(name: str) -> str | None:
    """The PACK_SIZES entry for an ingredient ("shredded cheddar" -> "cheddar"),
    or None. Longer keys are tried first ("tomato sauce" before "tomato")."""
    toks = tokens(name)
    for key in sorted(PACK_SIZES, key=lambda k: -len(k)):
        if set(key.split()) <= toks:
            return key
    return None


def classify(name: str) -> str:
    """Pack good (bought weekly) or per-recipe good (meat, fish, produce)."""
    from src.milp import MEAT_TERMS, PRODUCE_TERMS  # avoid import cycle
    toks = tokens(name)
    if toks & MEAT_TERMS or toks & PRODUCE_TERMS:
        return PER_RECIPE
    return PACK


# Preparation/size words left out of pantry keys, so "large eggs" and
# "beaten eggs" share one key.
_KEY_DESCRIPTORS = {"bone", "in", "boneless", "skinless", "fresh", "whole", "minced",
                    "diced", "chopped", "sliced", "large", "small", "medium", "organic",
                    "ripe", "shredded", "grated", "softened", "cubed", "melted", "cold",
                    "beaten", "divided", "room", "temperature", "halved", "peeled"}


def pantry_key(name: str) -> str:
    """Stable key for one food, shared by the recipe lines that name it
    ("eggs", "large eggs" -> "egg"; "shredded cheddar cheese" -> "cheddar
    cheese") but not across different foods ("cream cheese" vs "swiss cheese")."""
    from src.ingredient_matcher import _ordered_tokens
    toks = tokens(name)
    keep = toks - _KEY_DESCRIPTORS or toks
    ordered = list(dict.fromkeys(t for t in _ordered_tokens(name) if t in keep))
    # Words the matcher aliased ("green onion" -> "onion") are not in the
    # ordered list; fall back to a sorted key so it is still stable.
    return " ".join(ordered) if set(ordered) == keep else " ".join(sorted(keep))


# Flipp unit-price units -> (dimension, factor to base unit).
LISTING_UNITS = {"kg": ("mass", 1000.0), "g": ("mass", 1.0), "lb": ("mass", 453.6),
                 "oz": ("mass", 28.35), "l": ("volume", 1000.0), "ml": ("volume", 1.0),
                 "each": ("count", 1.0), "ct": ("count", 1.0), "count": ("count", 1.0)}

# A size in a product name ("2 L", "500 g"); _RANGE_OR_MULTI spots names
# with several products or a size range, where no single size can be trusted.
_SIZE_IN_NAME = re.compile(
    r"(?<![\d.])(\d+(?:\.\d+)?)\s*(kg|g|lb|lbs|ml|l)\b(?!\s*-)", re.IGNORECASE)
_RANGE_OR_MULTI = re.compile(r"\d\s*-\s*\d|\bOR\b|,\s*\d+\s*X\b|\d\s*x\s*\d", re.IGNORECASE)


def listing_size(unit: str | None, size: float | None) -> tuple[str, float] | None:
    """A Flipp unit-price size ({"unit": "l", "size": 2}) as (dimension, base amount)."""
    if not unit or not size:
        return None
    dim_factor = LISTING_UNITS.get(str(unit).lower())
    if not dim_factor:
        return None
    return dim_factor[0], float(size) * dim_factor[1]


def size_in_name(product_name: str | None) -> tuple[str, float] | None:
    """Package size stated in a product name, only when it is unambiguous:
    "Natrel 2% Milk 2 L" -> ("volume", 2000); "VANILLA PERSIMMONS, 1.5 KG AVG
    CASE" -> ("mass", 1500). Names listing several products or size ranges
    ("MILK 2 L OR JUICE 1.36 - 1.54 L") give None."""
    if not product_name:
        return None
    name = str(product_name)
    if _RANGE_OR_MULTI.search(name):
        return None
    sizes = {(u.lower().rstrip("s"), float(n)) for n, u in _SIZE_IN_NAME.findall(name)}
    if len(sizes) != 1:
        return None
    unit, n = sizes.pop()
    dim, factor = LISTING_UNITS[unit]
    return dim, n * factor


def _density(name: str) -> float | None:
    """ml per g for a pack good, from the two sizes listed in PACK_SIZES."""
    sizes = PACK_SIZES.get(_pack_key(name) or "", {})
    if sizes.get("mass") and sizes.get("volume"):
        return sizes["volume"] / sizes["mass"]
    return None


def package_contents(name: str, product_name: str | None = None,
                     stated: tuple[str, float] | None = None) -> tuple[dict[str, float], bool]:
    """
    What one package of `product_name` holds, in every dimension we can work
    out: {"count": 12} for eggs, {"mass": 400, "volume": 960, ...} for cheese.
    Returns (contents, from_listing) where from_listing is True when the size
    came from the store listing (Flipp's unit price or the product name)
    rather than the assumed tables above.
    """
    from src.milp import MEAT_TERMS
    kind = classify(name)
    toks = tokens(name)
    stated = stated or size_in_name(product_name)
    contents: dict[str, float] = {}
    # Start from the assumed size for this kind of food.
    if kind == PACK:
        key = _pack_key(name)
        if key:
            contents.update(PACK_SIZES[key])
    else:
        is_meat = bool(toks & MEAT_TERMS)
        contents["mass"] = MEAT_PACKAGE_LB * 453.6 if is_meat else PRODUCE_PACKAGE_G
    stated_count = count_in_name(product_name)
    from_listing = bool(stated or stated_count)

    if stated:
        dim, amount = stated
        # A stated size replaces the assumption; derived dimensions follow it.
        scale = amount / contents[dim] if contents.get(dim) else None
        if scale and kind == PACK:
            contents = {d: v * scale for d, v in contents.items()}
        else:
            # Keep assumed dimensions we cannot derive (slices of a loaf).
            contents = {**(contents if kind == PACK else {}), dim: amount}
            density = _density(name)
            if density and dim == "mass":
                contents["volume"] = amount * density
            elif density and dim == "volume":
                contents["mass"] = amount / density
    if stated_count:
        contents["count"] = float(stated_count)

    # Meat and produce: also work out how many pieces a package holds, so
    # recipes that count pieces ("2 chicken breasts") can be converted.
    if kind != PACK and "count" not in contents:
        mass = contents.get("mass")
        if toks & MEAT_TERMS:
            piece = next((lb for cut, lb in MEAT_PIECE_LB.items() if cut in toks), None)
            if piece and mass:
                contents["count"] = mass / (piece * 453.6)
        else:
            food = next((f for f in PRODUCE_PIECE_G if f in toks), None)
            # Bag weight from the listing's stated mass, else from its name
            # (a stated volume or count gives no weight).
            bag_g = (stated[1] if stated and stated[0] == "mass"
                     else weight_in_name_g(product_name)) if food and mass else None
            if bag_g:
                contents["count"] = max(1.0, bag_g / PRODUCE_PIECE_G[food])
            else:
                food = next((f for f in PRODUCE_PACK_COUNT if f in toks), None)
                contents["count"] = float(PRODUCE_PACK_COUNT[food]) if food else 1.0
    return contents, from_listing


def portion_text(raw_line: str | None, name: str) -> str:
    """
    The recipe's own amount and unit followed by the ingredient:
      "1 cup fresh blueberries"             -> "1 cup fresh blueberries"
      "2  large eggs,   salt and ... taste"  -> "2 large eggs"
      "1 (4 ounce) ball burrata cheese"      -> "1 (4 ounce) ball burrata cheese"
      "½  ripe avocado, sliced"              -> "½ ripe avocado"
    Preparation notes after the name are dropped; the amount never is.
    """
    if not raw_line:
        return f"{name} (amount not given in the recipe)"
    line = re.sub(r"\s+", " ", str(raw_line)).strip()
    first = re.escape(name.split()[0]) if name.split() else None
    m = re.search(rf"(?i)\b{first}" if first else r"$^", line)
    if m:
        amount = line[:m.start()].strip(" ,")
        shown = line[m.start():m.start() + len(name)]
        # Name text in the line can differ slightly from the parsed name
        # (hyphens, case); keep the line's own words up to the first comma.
        if shown.casefold() != name.casefold():
            shown = re.split(r",|;", line[m.start():])[0].strip()
        if amount:
            return f"{amount} {shown}"
    qty, _, _ = parse_amount(line)
    if qty is None:
        return f"{name} (amount not given in the recipe)"
    return re.split(r",|;", line)[0].strip()


def amount_needed(raw_line: str | None) -> tuple[str, float] | None:
    """(dimension, amount in base units) for one cooking, or None if unreadable."""
    qty, dim, base = parse_amount(raw_line) if raw_line else (None, None, None)
    return (dim, base) if qty is not None else None


def packages_per_cooking(name: str, raw_line: str | None,
                         product_name: str | None = None) -> tuple[str, float | None]:
    """
    (kind, packages needed for one cooking of the recipe). None means the
    amount could not be converted; callers then use the kind's fallback.
    `product_name` is the flyer/store product the ingredient is bought as;
    a pack count in it ("12's", "PKG OF 5") overrides the standard size.
    """
    from src.milp import MEAT_TERMS
    kind = classify(name)
    qty, dim, base = parse_amount(raw_line) if raw_line else (None, None, None)
    if qty is None:
        return kind, None

    toks = tokens(name)
    stated_count = count_in_name(product_name)
    if dim == "count" and stated_count:
        return kind, qty / stated_count  # e.g. 4 eggs from a 12's carton

    # pack goods: amount / assumed package size in the same unit
    if kind == PACK:
        key = _pack_key(name)
        size = PACK_SIZES.get(key, {}).get(dim) if key else None
        return kind, (base / size) if size else None

    # per-recipe goods
    if dim == "mass":
        package_g = MEAT_PACKAGE_LB * 453.6 if toks & MEAT_TERMS else PRODUCE_PACKAGE_G
        return kind, base / package_g
    if dim == "count" and toks & MEAT_TERMS:
        piece = next((lb for cut, lb in MEAT_PIECE_LB.items() if cut in toks), None)
        return kind, (qty * piece / MEAT_PACKAGE_LB) if piece else None
    if dim == "count":
        # Produce counted in pieces: bag weight / piece weight, else the
        # usual bag size, else one piece per package.
        food = next((f for f in PRODUCE_PIECE_G if f in toks), None)
        bag_g = weight_in_name_g(product_name)
        if food and bag_g:
            return kind, qty / max(1.0, bag_g / PRODUCE_PIECE_G[food])
        food = next((f for f in PRODUCE_PACK_COUNT if f in toks), None)
        return kind, qty / (PRODUCE_PACK_COUNT[food] if food else 1)
    return kind, None  # cups of vegetables etc.: no package size known


def fallback_packages(kind: str) -> tuple[float, bool]:
    """(packages, per_cooking) used when the amount is unknown."""
    return (1.0, False) if kind == PACK else (1.0, True)

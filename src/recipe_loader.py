# src/data/recipe_loader.py
"""
Load a recipe CSV into a clean DataFrame for the MILP.

 CSV columns:
    id, recipe_name, prep_time, cook_time, total_time, servings, yield,
    ingredients, directions, rating, url, cuisine_path, nutrition,
    timing, img_src
"""
from __future__ import annotations
import re
from pathlib import Path

import pandas as pd

#parsing all time formats to minutes for algorithm to understand
def parse_time_to_minutes(value) -> float:
    """'20 mins', '1 hr 30 mins'' -> minutes (float).
    we do this so that the time is easier to read for a computer 
    """
    #safety measures in case a cell is empty
    #when pandas reads a csv file and encounters a blank cell, 
    #it gives it a NaN representation which is a float and pd.isna
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return 0.0

    #if cooking time is already a number, 
    #no more manipulations are needed and we just return the time
    if isinstance(value, (int, float)):
        return float(value)

    #get time and convert to string
    time = str(value).strip().lower()

    #determine if its type NaN
    if not time or time == "nan":
        return 0.0
    #determine if all the characters in string is numbers
    #this is so that when the time is "1 hour 20 minutes, 
    #it will know that this string contains words too so
    #we need to convert them into just a equivalent numerical
    #representation of the time which would be 80 for this case"
    if time.replace(".", "", 1).isdigit():
        return float(time)
    total = 0.0 #total time
    #uses regex to find if there is the word "hour" 
    #in which case, it will times by 60
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*h(?:ou)?rs?", time):
        total += float(m.group(1)) * 60
    #looks for minutes and adds to total
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*m(?:in)?s?", time):
        total += float(m.group(1))
    if total > 0:
        return total
    #if there is no units to the time,
    #then it will return as float as is
    m = re.search(r"(\d+)", time)
    return float(m.group(1)) if m else 0.0

#split ingredients into lists, and clean up ingredient string from csv
#the different kinda of fractions and unit words the recipe cvs uses
FRACTIONS = "½¼¾⅓⅔⅛⅜⅝⅞"

UNIT_WORDS = (
    r"cups?|tbsps?|tablespoons?|tsps?|teaspoons?|"
    r"g|grams?|kg|kilograms?|mg|milligrams?|"
    r"ml|millilit(?:re|er)s?|l|lit(?:re|er)s?|"
    r"oz|ounces?|lb|lbs|pounds?|pound|"
    r"cloves?|cans?|packages?|pkg|bunch(?:es)?|"
    r"slices?|pieces?|sprigs?|stalks?|heads?|sheets?|"
    r"pinch(?:es)?|dash(?:es)?|count|each|units?"
)


def normalize_text(text: str) -> str:
    """Fix mojibake from scraped CSV"""
    return (text.replace("Â½", "½").replace("Â¼", "¼").replace("Â¾", "¾")
             .replace("Â", ""))


def split_ingredients(ingredients: str) -> list[str]:
    """
    Split the ingredients cell into list

    The ingredients are not perfectly split by commas as 
    some ingredients use commas to give further details on how a ingredient is used
    so it splits on ', ' only when the next item begins a new ingredient measurement
    (digit, fraction, or 'Optional'). 

    """
    #If no string, no ingredients
    if not isinstance(ingredients, str):
        return []
    ingredients = normalize_text(ingredients)    #remove special characters
    #split ingredients by special rules of commas
    parts = re.split(
        rf",\s+(?=(?:\d|[{FRACTIONS}]|Optional\b))",
        ingredients,
    )
    #returns a list of ingredients in list
    return [p.strip() for p in parts if p.strip()]


def strip_qty_unit(line: str) -> str:
    """takes a full ingredient string and strips it to just the
    pure ingredient by itself.
    so like "2 red apples peeled" -> red apples
    """
    ingredient = line.strip().lower()
    if not ingredient:
        return ""
    #regex to remove quantities, units, other descriptors
    ingredient = re.sub(r"\([^)]*\)", "", ingredient)                          # drop (notes)
    ingredient = re.sub(rf"^[\d\s.,/\-{FRACTIONS}]+", "", ingredient)         # drop leading qty
    ingredient = re.sub(rf"^(?:{UNIT_WORDS})\b\s*", "", ingredient)           # drop unit
    ingredient = re.sub(r"^of\s+", "", ingredient)
    ingredient = re.sub(r"^optional:?\s*", "", ingredient)
    ingredient = re.split(r",\s*", ingredient)[0]                              # first clause only
    ingredient = re.sub(r"\s+", " ", ingredient).strip(" ,.;")
    return ingredient


def parse_ingredients(cell) -> list[str]:
    """ingredient string -> list of ingredient names"""
    #first calls the split_ingredients function to split into a list
    #then calls strip_qty_unit to get just the ingredient on its own
    return [n for n in (strip_qty_unit(p) for p in split_ingredients(cell)) if n]

def parse_nutrition(cell) -> dict[str, float]:
    """Get nutrient data from csv
       recipe csv doesn't provide calorie data, 
       so its calculated istead """
    #these are some nutrients that people usually have a target for 
    out = {"calories": 0.0, "protein_g": 0.0, "fiber_g": 0.0,
           "fat_g": 0.0, "carbs_g": 0.0}
    #empty cell
    if not isinstance(cell, str) or not cell.strip():
        return out
    #helper function to find nutrient in nutrient cell
    def grab(pattern: str, field: str) -> None:
        m = re.search(pattern + r"[^,]*?(\d+(?:\.\d+)?)\s*g", cell, re.I)
        if m:
            out[field] = float(m.group(1))

    #calles helper function with regex pattern along with nutrient dict key
    grab(r"Total\s+Fat","fat_g")
    grab(r"Total\s+Carbohydrate","carbs_g")
    grab(r"Dietary\s+Fiber","fiber_g")
    grab(r"\bProtein","protein_g")

    #calculates calories
    out["calories"] = round(4 * out["protein_g"] + 4 * out["carbs_g"] + 9 * out["fat_g"], 1)
    return out

MEAL_KEYWORDS = {"main", "meat", "seafood", "poultry", "chicken","turkey",
                  "beef", "pork", "fish", "pasta", "soup", "stew",
                  "salad", "breakfast", "egg", "curry", "stir-fry", 
                  "brunch", "stews", 
                 "everyday", "bbq", "grilling", "lunch", "dinner"}

def is_meal(cuisine_path) -> bool:
    """checks to see if the recipe is an actual meal
    and not a snack, dessert, etc
    checked using the meal_keywords set
    """
    #checks if empty
    if not isinstance(cuisine_path, str):
        return False
    
    path_lower = cuisine_path.lower()
    #only keeps recipes that are actual meals
    return any(keyword in path_lower for keyword in MEAL_KEYWORDS)

def load_recipes(path: Path) -> pd.DataFrame:
    """
    Load recipe CSV. Output columns:
        id, name, servings, cook_time_min, total_time_min, cuisine,
        ingredients (list[str]), calories, protein_g, fiber_g, fat_g, carbs_g
    """

    #clean up recipes to only use real meals and not desserts
    df = pd.read_csv(path, encoding="utf-8", encoding_errors="replace")
    df = df[df["cuisine_path"].apply(is_meal)]   # <-- the filter
    df = df.loc[:, ~df.columns.str.startswith("Unnamed")]

    #turn all the cleaned up data into a dataframe for pandas manipulation
    # df = pd.read_csv(path, encoding="utf-8", encoding_errors="replace")
    # df = df.loc[:, ~df.columns.str.startswith("Unnamed")]

    required = {"id", "recipe_name", "ingredients", "nutrition", "servings"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"Missing columns: {missing}. Found: {list(df.columns)}")

    #will call respective functions to get the values in the right shape
    out = pd.DataFrame({
        "id":             df["id"].astype(str),
        "name":           df["recipe_name"].astype(str),
        "servings":       pd.to_numeric(df["servings"], errors="coerce").fillna(1.0),
        "cook_time_min":  df.get("cook_time", pd.Series([None] * len(df)))
                            .apply(parse_time_to_minutes),
        "total_time_min": df.get("total_time", pd.Series([None] * len(df)))
                            .apply(parse_time_to_minutes),
        "cuisine":        df.get("cuisine_path", "").astype(str),
        "ingredients":    df["ingredients"].apply(parse_ingredients),
    })

    nut = df["nutrition"].apply(parse_nutrition)
    out["calories"]  = nut.apply(lambda d: d["calories"])
    out["protein_g"] = nut.apply(lambda d: d["protein_g"])
    out["fiber_g"]   = nut.apply(lambda d: d["fiber_g"])
    out["fat_g"]     = nut.apply(lambda d: d["fat_g"])
    out["carbs_g"]   = nut.apply(lambda d: d["carbs_g"])

    out = out[out["ingredients"].map(len) > 0]
    out = out[out["calories"] > 0]
    return out.reset_index(drop=True)
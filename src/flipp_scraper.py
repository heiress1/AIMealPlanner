"""
Turn raw Flipp flyer records into a clean pandas table of priced food items.

Used for both the live flyers fetched by src/flipp_client.py and the saved
Food Basics flyer (data/foodbasics_flyer.json) used when no stores are chosen.
Output columns: item_name, price, store, brand, image_url, display_type,
valid_from, valid_to.
"""
import json
import re
from pathlib import Path
import pandas as pd

# Whole words only: plain substring checks dropped "eggplant" (plant),
# "rosemary" (rose) and "chrysanthemum tea" (mum) from the flyer.
_NON_FOOD = re.compile(
    r"\b(?:tulips?|stems?|shampoos?|soaps?|toothpaste|poinsettias?|wreaths?|"
    r"bouquets?|arrangements?|mums?|roses?|flowers?|plants?|detergents?|"
    r"softeners?|gift cards?|zift|batter(?:y|ies)|paper towels?|toilet)\b",
    re.IGNORECASE,
)


def deals_from_results(raw: list[dict], store_name: str) -> pd.DataFrame:
    """Turn Flipp flyer item records (the "results" list of
    `flyers items <id> --json`) into a flat DataFrame of priced food items."""
    rows = []
    for r in raw:
        price = r.get("price")
        # if no real price, skip to the next item
        if price in (None, ""):
            continue
        # non-product design pieces on the flyer
        if r.get("display_type") == 5:
            continue
        name = (r.get("name") or "").strip()
        # if no real name then skip to next item
        if not name:
            continue
        # flowers, soap, batteries and other non-food items
        if _NON_FOOD.search(name):
            continue
        # prices like "2/$5" or "see store" are not usable numbers
        try:
            price = float(price)
        except (TypeError, ValueError):
            continue

        rows.append({
            "item_name": name,
            "price": price,
            "store": store_name,
            "brand": r.get("brand"),
            "image_url": r.get("cutout_image_url"),
            "display_type": r.get("display_type"),
            "valid_from": r.get("valid_from"),
            "valid_to": r.get("valid_to"),
        })
    return pd.DataFrame(rows, columns=["item_name", "price", "store", "brand", "image_url",
                                       "display_type", "valid_from", "valid_to"])


def load_flipp_deals(path: Path, store_name: str) -> pd.DataFrame:
    """
    Load a Flipp flyer JSON dump into a flat DataFrame.

    Args:
        path: JSON file from the Flipp scraper.
        store_name: e.g. "Food Basics". Must be supplied by caller because
                    the JSON does not encode store identity.
    """
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f).get("results", [])
    return deals_from_results(raw, store_name)

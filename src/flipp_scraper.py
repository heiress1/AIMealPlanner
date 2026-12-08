# src/data/flipp_scraper.py
import json
from pathlib import Path
import pandas as pd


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

    #rows is going to be a list of dictionaries
    rows = []
    for r in raw:
        price = r.get("price")
        #if no real price, skip this block and go to the next
        if price in (None, ""):
            continue
        # there are elements in the json file
        # that aren't actual produce but just design peices on the flyer
        if r.get("display_type") == 5:
            continue
        name = (r.get("name") or "").strip()
        #if no real name then skip to next item in json
        if not name:
            continue

        rows.append({
            "item_name": name,
            "price": float(price),
            "store": store_name,
            "valid_from": r.get("valid_from"),
            "valid_to": r.get("valid_to"),
        })
    return pd.DataFrame(rows)

# load_flipp_deals("/content/flyer.json", "Food Basics")
  
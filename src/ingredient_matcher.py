# src/nlp/ingredient_matcher.py
import re
import pandas as pd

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

_ALIASES = {
    "scallion": "onion", "scallions": "onion",
    "aubergine": "eggplant", "courgette": "zucchini",
    "chicken breast": "chicken", "chicken breasts": "chicken",
    "chicken thigh": "chicken",   "chicken thighs": "chicken",
    "red onion": "onion", "red onions": "onion",
    "green onion": "onion", "green onions": "onion",
    "white onion": "onion", "yellow onion": "onion",
    "walnut pieces": "walnut",
}


def _tokens(name: str) -> set[str]:
    """Lowercase, strip punctuation/stopwords, singularize. Return a token set."""
    s = str(name).lower()
    s = re.sub(r"\([^)]*\)", " ", s)
    s = re.sub(r"[-/]", " ", s)
    s = re.sub(r"[^a-z\s]", " ", s)
    toks = [t for t in s.split() if t and t not in _STOPWORDS]
    toks = [t[:-1] if len(t) > 3 and t.endswith("s") else t for t in toks]
    joined = " ".join(toks)
    aliased = _ALIASES.get(joined, joined)
    return set(aliased.split())


def match_ingredient(ingredient: str, flyer_df: pd.DataFrame,
                     min_overlap: int = 1) -> pd.DataFrame:
    """
    Return flyer rows whose tokens overlap with the ingredient's tokens.

    "peeled and quartered kiwi" -> tokens {kiwi}
    "KIWIS"                      -> tokens {kiwi}
    overlap = 1 -> match.

    Among rows with the *same best overlap count*, return the cheapest.
    If there's no overlap, return an empty DataFrame.
    """
    ing_tokens = _tokens(ingredient)
    if not ing_tokens:
        return flyer_df.iloc[0:0]

    scored = []
    for idx, row in flyer_df.iterrows():
        flyer_tokens = _tokens(row["item_name"])
        overlap = len(ing_tokens & flyer_tokens)
        if overlap >= min_overlap:
            scored.append((overlap, idx, row))

    if not scored:
        return flyer_df.iloc[0:0]

    best = max(s[0] for s in scored)
    best_rows = [r for o, _, r in scored if o == best]
    return (pd.DataFrame(best_rows)
              .sort_values("price")
              .reset_index(drop=True))
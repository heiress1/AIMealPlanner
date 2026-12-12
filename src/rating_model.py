"""
Recipe preferences: star ratings and leftover (waste) penalties.

The solver (src/milp.py) asks RatingStore.preference(recipe_id) for a score
and turns it into dollars: a liked recipe looks cheaper to the solver, a
disliked one looks dearer. The real budget is not affected.
"""

# Star rating -> preference points. 4-5 stars reward a recipe, 3 is
# neutral, 1-2 penalize it. The solver turns points into dollars with its
# preference_weight (default $5 per point).
STAR_POINTS = {5: 2.0, 4: 1.0, 3: 0.0, 2: -1.0, 1: -2.0}


class RatingStore:
    """Ratings and waste penalties for every recipe, keyed by recipe id.

    The app fills `ratings` from data/ratings.json and `waste_penalties`
    from data/waste_penalties.json before each solve.
    """

    def __init__(self, prior_mean: float = 3.5, prior_weight: float = 5.0):
        """prior_mean / prior_weight are only used by the older get_score()."""
        self.prior_mean = prior_mean
        self.prior_weight = prior_weight
        self.ratings = {}          # recipe id -> list of star ratings (1-5)
        self.waste_penalties = {}  # recipe id -> total penalty points

    def add_rating(self, recipe_id: str, rating: float):
        """Record one star rating (1-5) for a recipe."""
        self.ratings.setdefault(recipe_id, []).append(rating)

    def add_waste_signal(self, recipe_id: str, penalty: float = 0.5):
        """Penalize a recipe whose food was left over. Penalties add up."""
        self.waste_penalties[recipe_id] = self.waste_penalties.get(recipe_id, 0.0) + penalty

    def get_score(self, recipe_id: str) -> float:
        """Older score (kept for main.py): the average rating pulled toward
        prior_mean when there are few ratings, minus waste penalties."""
        rs = self.ratings.get(recipe_id, [])
        # Bayesian average: prior_weight "imaginary" ratings of prior_mean
        base_score = (sum(rs) + (self.prior_mean * self.prior_weight)) / (len(rs) + self.prior_weight)
        return base_score - self.waste_penalties.get(recipe_id, 0.0)

    def preference(self, recipe_id: str) -> float:
        """Points for the solver: positive = reward, negative = penalty.
        The average of the recipe's star points (so rating it again updates
        the verdict instead of stacking), minus any leftover penalties."""
        rs = self.ratings.get(recipe_id, [])
        stars = sum(STAR_POINTS[int(round(r))] for r in rs) / len(rs) if rs else 0.0
        return stars - self.waste_penalties.get(recipe_id, 0.0)

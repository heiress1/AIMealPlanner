class RatingStore:
    def __init__(self, prior_mean: float = 3.5, prior_weight: float = 5.0):
        self.prior_mean = prior_mean
        self.prior_weight = prior_weight
        self.ratings = {}
        self.waste_penalties = {}

    def add_rating(self, recipe_id: str, rating: float):
        self.ratings.setdefault(recipe_id, []).append(rating)

    def add_waste_signal(self, recipe_id: str, penalty: float = 0.5):
        # If they leave it multiple times, penalty stacks up!
        self.waste_penalties[recipe_id] = self.waste_penalties.get(recipe_id, 0.0) + penalty

    def get_score(self, recipe_id: str) -> float:
        # Calculate average rating
        rs = self.ratings.get(recipe_id, [])
        base_score = (sum(rs) + (self.prior_mean * self.prior_weight)) / (len(rs) + self.prior_weight)
        # Subtract the waste penalty
        return base_score - self.waste_penalties.get(recipe_id, 0.0)
import math
from collections.abc import Collection
from dataclasses import dataclass, field

from dining_bot.data_manager import Config
from dining_bot.models import DailyMenu, DiningHall, Group, Meal, Offering, User


# One user's view of a single meal: which offerings they love, are fine with, hate, or could try
@dataclass
class UserRanking:
    user: User
    favs: list[Offering] = field(default_factory=list)
    mehs: list[Offering] = field(default_factory=list)
    hates: list[Offering] = field(default_factory=list)
    new: list[Offering] = field(default_factory=list)  # not in any list, passes restrictions + preferences
    config: Config = field(default_factory=Config)  # scoring points and caps

    # Sorts every offering at the meal into this user's lists; ignored foods (condiments etc.) never count as new
    def sort_meal(self, meal: Meal, ignored: Collection[str] = ()) -> None:
        seen: set[str] = set()
        for station in meal.stations:
            for offering in station.offerings:
                # Count each item once, even if it appears at multiple stations
                if offering.id in seen:
                    continue
                seen.add(offering.id)

                # Restricted items are ignored entirely (the user's own lists are left alone, may implement warning system later)
                if any(offering.has_tag(tag) for tag in self.user.restrictions):
                    continue

                if offering.id in self.user.favorites:
                    self.favs.append(offering)
                elif offering.id in self.user.mehs:
                    self.mehs.append(offering)
                elif offering.id in self.user.hates:
                    self.hates.append(offering)
                # New items must not be ignored and must have every preference tag
                elif offering.id not in ignored and all(offering.has_tag(tag) for tag in self.user.preferences):
                    self.new.append(offering)

    # True if this user has nothing at least "meh" to eat
    def likes_nothing(self) -> bool:
        return not self.favs and not self.mehs

    # IDs of every offering this user likes (favs + mehs)
    def liked_ids(self) -> set[str]:
        return {offering.id for offering in self.favs + self.mehs}

    # This user's score for the meal
    def score(self) -> float:
        # Caps limit how many items of each kind count (extra items still appear in the lists)
        config = self.config
        new_points = 0.0 if self.user.picky else config.new_points
        favs = min(len(self.favs), config.fav_cap)
        mehs = min(len(self.mehs), config.meh_cap)
        new = min(len(self.new), config.new_cap)
        return config.fav_points * favs + config.meh_points * mehs + new_points * new


# A whole group's view of one meal at one dining hall
class Ranking:
    # Builds a UserRanking for every user in the group
    def __init__(self, group: Group, hall: DiningHall, meal_name: str,
                 ignored: Collection[str] = (), config: Config | None = None):
        self.group = group
        self.hall = hall
        self.meal = hall.get_meal(meal_name)  # None if the hall doesn't serve this meal
        self.user_rankings: dict[str, UserRanking] = {}
        for user in group.users:
            user_ranking = UserRanking(user, config=config or Config())
            if self.meal:
                user_ranking.sort_meal(self.meal, ignored)
            self.user_rankings[user.username] = user_ranking

    # The group's total score
    def score(self) -> float:
        return sum(user_ranking.score() for user_ranking in self.user_rankings.values())

    # True if every user has at least one fav or meh
    def everyone_can_eat(self) -> bool:
        return not any(user_ranking.likes_nothing() for user_ranking in self.user_rankings.values())

    # Groups users by foods they all like, using as few lists as possible.
    # Returns {username: list of offerings}; users in the same group share the same list object.
    # Users who like nothing are left out.
    def popular_items(self) -> dict[str, list[Offering]]:
        result: dict[str, list[Offering]] = {}
        liked = {name: ur.liked_ids() for name, ur in self.user_rankings.items() if not ur.likes_nothing()}
        remaining = set(liked)

        while remaining:
            # Find the item liked by the most remaining users (first one wins ties)
            best_group: set[str] = set()
            for offering in self._offerings():
                group = {name for name in remaining if offering.id in liked[name]}
                if len(group) > len(best_group):
                    best_group = group

            # The shared list: every offering liked by everyone in that group, in menu order
            shared_ids = set.intersection(*(liked[name] for name in best_group))
            shared = [offering for offering in self._offerings() if offering.id in shared_ids]

            for name in best_group:
                result[name] = shared
            remaining -= best_group

        return result

    # Items liked (fav or meh) by at least min_users people, most-liked first.
    # Default threshold: at least 2 people and at least half the group.
    # Returns [(offering, number of users who like it)].
    def widely_liked(self, min_users: int | None = None) -> list[tuple[Offering, int]]:
        if min_users is None:
            min_users = max(2, math.ceil(len(self.user_rankings) / 2))
        liked = [ur.liked_ids() for ur in self.user_rankings.values()]
        counts = [(offering, sum(offering.id in ids for ids in liked)) for offering in self._offerings()]
        popular = [(offering, count) for offering, count in counts if count >= min_users]
        return sorted(popular, key=lambda pair: pair[1], reverse=True)  # stable: ties keep menu order

    # Every unique offering at this meal, in menu order
    def _offerings(self) -> list[Offering]:
        if not self.meal:
            return []
        unique: dict[str, Offering] = {}
        for station in self.meal.stations:
            for offering in station.offerings:
                unique.setdefault(offering.id, offering)
        return list(unique.values())


# Ranks every dining hall for one meal; only halls where everyone has a fav or meh, best score first.
# ignored = item IDs that never count as "something new" (e.g. DataManager.load_ignored())
def rank_meal(menu: DailyMenu, group: Group, meal_name: str,
              ignored: Collection[str] = (), config: Config | None = None) -> list[Ranking]:
    rankings = [Ranking(group, hall, meal_name, ignored, config) for hall in menu.halls.values()]
    rankings = [ranking for ranking in rankings if ranking.everyone_can_eat()]
    return sorted(rankings, key=lambda ranking: ranking.score(), reverse=True)

import os
from datetime import date

from dining_bot.dining_client import DiningClient
from dining_bot.models import Group, User
from dining_bot.notifier import Notifier
from dining_bot.ranker import rank_meal

# Settings fo rtest
TEST_DAY = date(2026, 11, 30)  # Monday
MEAL = "Lunch"

client = DiningClient()
menu = client.get_menu(TEST_DAY)

# Look up item IDs by name (client.item_names is filled in by get_menu)
ids_by_name = {name: item_id for item_id, name in client.item_names.items()}


# Converts a list of food names to item IDs, skipping any not on today's menu
def ids(*names: str) -> list[str]:
    return [ids_by_name[name] for name in names if name in ids_by_name]


# Hardcoded test group
group = Group([
    User(
        "john",
        favorites=ids("Margherita Pizza", "Fried Rice"),
        mehs=ids("Salad Bar", "Kettle Potato Chips"),
        hates=ids("Kiwi"),
    ),
    User(
        "gavin",
        favorites=ids("Chinese Spicy Pork with Rice Noodles"),
        mehs=ids("Margherita Pizza", "Mini Spring Rolls"),
        restrictions=["Peanuts", "Tree Nuts"],
        picky=True,
    ),
    User(
        "grace",
        favorites=ids("Vegetarian Burger", "Garlic Hummus"),
        mehs=ids("Salad Bar", "Fried Rice"),
        preferences=["Vegetarian"],
    ),
])

# Runs ranker and prints results all fancily and stuff
rankings = rank_meal(menu, group, MEAL)
print(f"{MEAL} rankings for {TEST_DAY} ({len(rankings)} of {len(menu.halls)} halls work for everyone)")

for place, ranking in enumerate(rankings, start=1):
    print(f"\n#{place} {ranking.hall.name}: {ranking.score():.1f} points")

    for username, user_ranking in ranking.user_rankings.items():
        print(
            f"  {username:<6} {user_ranking.score():5.1f} pts | "
            f"favs: {[o.name for o in user_ranking.favs]} | "
            f"mehs: {[o.name for o in user_ranking.mehs]} | "
            f"hates: {[o.name for o in user_ranking.hates]} | "
            f"new: {len(user_ranking.new)}"
        )

    # Users sharing a list are printed together
    print("  popular items:")
    printed: set[int] = set()
    popular = ranking.popular_items()
    for items in popular.values():
        if id(items) in printed:
            continue
        printed.add(id(items))
        users = [name for name, other in popular.items() if other is items]
        print(f"    {', '.join(users)}: {[o.name for o in items]}")

# Sends the best option to ntfy; the topic comes from the NTFY_TOPIC environment variable to keep it out of git
ntfy_topic = os.environ.get("NTFY_TOPIC")
if ntfy_topic:
    Notifier(topic=ntfy_topic, email="", password="").notify(TEST_DAY, MEAL, rankings)
    print(f"\nPosted to ntfy topic '{ntfy_topic}'")
else:
    print("\nNTFY_TOPIC not set, skipping ntfy post")

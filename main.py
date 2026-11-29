import argparse
from datetime import date

from dining_bot.data_manager import DataManager
from dining_bot.dining_client import DiningClient
from dining_bot.notifier import Notifier
from dining_bot.ranker import rank_meal

# Command-line arguments; with no date, uses today
parser = argparse.ArgumentParser(description="Rank dining halls for each group and send notifications")
parser.add_argument("day", nargs="?", type=date.fromisoformat, default=date.today(),
                    help="menu date as YYYY-MM-DD (default: today)")
args = parser.parse_args()
DAY: date = args.day

data = DataManager()
config = data.load_config()  # data/secret/config.json (filled with defaults if blank)
client = DiningClient(config)
client.item_names.update(data.load_foods())  # start with every food seen on previous runs

menu = client.get_menu(DAY)
data.save_foods(client.item_names)  # save any new foods from this menu
ignored = data.load_ignored()

# Loads every saved group from data/secret/groups/
groups = data.load_groups()
if not groups:
    print(f"No groups found in {data.groups_dir}")

notifier = Notifier(config)

for group in groups:
    for meal_name in group.meals:
        # Runs ranker and prints results all fancily and stuff
        rankings = rank_meal(menu, group, meal_name, ignored, config)
        print(f"\n===== {group.name}: {meal_name} on {DAY} "
              f"({len(rankings)} of {len(menu.halls)} halls work for everyone) =====")

        for place, ranking in enumerate(rankings, start=1):
            print(f"\n#{place} {ranking.hall.name}: {ranking.score():.1f} points")

            width = max(len(ur.user.display_name) for ur in ranking.user_rankings.values())
            for user_ranking in ranking.user_rankings.values():
                print(
                    f"  {user_ranking.user.display_name:<{width}} {user_ranking.score():5.1f} pts | "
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
                users = [ranking.user_rankings[username].user.display_name
                         for username, other in popular.items() if other is items]
                print(f"    {', '.join(users)}: {[o.name for o in items]}")

        # Sends the best option via ntfy (the group's topic) and email (Gmail login from config, or env vars as a fallback)
        results = notifier.notify(DAY, meal_name, group, rankings)  # also logged to logs/notifications.log
        print(f"\nntfy: {results['ntfy']} | email: {results['email']}")

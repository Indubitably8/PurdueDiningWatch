import argparse
from datetime import date, datetime

from dining_bot.data_manager import DataManager
from dining_bot.dining_client import DiningClient
from dining_bot.models import Group
from dining_bot.notifier import Notifier
from dining_bot.ranker import Ranking, rank_meal


# Prints one meal's rankings for a group (every hall that works, best first) to the console
def print_rankings(group: Group, meal_name: str, day: date, rankings: list[Ranking], hall_count: int) -> None:
    print(f"\n===== {group.name}: {meal_name} on {day} "
          f"({len(rankings)} of {hall_count} halls work for everyone) =====")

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


# Groups whose report is due: their report time has passed today and today's report hasn't been sent yet
# (so a missed cron run sends late, but never twice in one day)
def due_groups(groups: list[Group], now: datetime, sent: dict[str, date]) -> list[Group]:
    current_time = now.strftime("%H:%M")  # "HH:MM" strings compare correctly as text
    return [group for group in groups
            if group.report_time <= current_time and sent.get(group.ntfy_code) != now.date()]


def main(argv: list[str] | None = None, data: DataManager | None = None, notifier: Notifier | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Send each group its daily dining report. Run every 15 minutes by cron: a group's report is sent "
                    "on the first run at or after its report time, once per day.")
    parser.add_argument("day", nargs="?", type=date.fromisoformat,
                        help="send every group's report for this date (YYYY-MM-DD) now, ignoring report times")
    parser.add_argument("--force", action="store_true",
                        help="send every group's report for today now, ignoring report times")
    args = parser.parse_args(argv)

    data = data or DataManager()
    config = data.load_config()  # data/secret/config.json (missing settings are filled with defaults)
    now = datetime.now()  # the computer's local time (assumed to be West Lafayette time)
    manual = args.day is not None or args.force
    day: date = args.day or now.date()

    # Loads every saved group (data/secret/groups/ + users/) and picks the ones to report to;
    # groups without any meals or users have nothing to report
    groups = [group for group in data.load_groups() if group.meals and group.users]
    if not groups:
        print(f"No groups with meals and users found in {data.groups_dir}")
        return
    if not manual:
        groups = due_groups(groups, now, data.load_reports_sent())
        if not groups:
            print(f"{now:%Y-%m-%d %H:%M}: no reports due.")
            return

    # Fetches the day's menus once for every group
    client = DiningClient(config)
    client.item_names.update(data.load_foods())  # start with every food seen on previous runs
    menu = client.get_menu(day)
    data.save_foods(client.item_names)  # save any new foods from this menu
    data.save_food_tags(client.item_tags)  # and their tags (configure.py uses them)
    ignored = data.load_ignored()

    notifier = notifier or Notifier(config)
    for group in groups:
        # Ranks each of the group's meals and prints the results
        rankings_by_meal: dict[str, list[Ranking]] = {}
        for meal_name in group.meals:
            rankings = rank_meal(menu, group, meal_name, ignored, config)
            rankings_by_meal[meal_name] = rankings
            print_rankings(group, meal_name, day, rankings, len(menu.halls))

        # Sends one report via ntfy (the group's topic) and email; also logged to logs/notifications.log
        results = notifier.notify_report(day, group, rankings_by_meal)
        print(f"\n{group.name}: ntfy: {results['ntfy']} | email: {results['email']}")

        # Scheduled reports are marked as sent unless every channel that was tried failed (then the next run retries)
        attempted = [result for result in results.values() if result != "skipped"]
        all_failed = bool(attempted) and all(result.startswith("failed") for result in attempted)
        if not manual and not all_failed:
            data.mark_report_sent(group, day)


if __name__ == "__main__":
    main()

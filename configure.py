from dining_bot.data_manager import DataManager
from dining_bot.models import Group, User

# Food prompt keys -> which of the user's lists they go into (e and w are handled separately)
_LIST_KEYS = {"1": "favorites", "2": "mehs", "3": "hates"}
_FOOD_PROMPT = "  1) Favorite  2) Meh  3) Hate  |  e) Ignore for everyone  w) Skip  q) Back  exit) Save and exit\n  > "


# Raised when the user types "exit" at any prompt
class _ExitRequested(Exception):
    pass


# Asks for input; typing "exit" (any case) stops the script (saving what's been done)
def _ask(prompt: str) -> str:
    text = input(prompt).strip()
    if text.lower() == "exit":
        raise _ExitRequested
    return text


# Asks for a name from the list (case-insensitive), or offers to create a new one.
# Returns (the existing name or the new name, True if it's new)
def _pick_by_name(kind: str, names: list[str]) -> tuple[str, bool]:
    print(f"\nExisting {kind}s: {', '.join(names) if names else '(none)'}")
    while True:
        typed = _ask(f"Which {kind}? (type a name, or a new one to create it) ")
        if not typed:
            continue
        match = next((name for name in names if name.lower() == typed.lower()), None)
        if match:
            return match, False
        if _ask(f'No {kind} named "{typed}". Create it? (y/n) ').lower() == "y":
            return typed, True


# Picks a group by name, or creates a new one; returns (group, True if new)
def pick_group(groups: list[Group]) -> tuple[Group, bool]:
    name, is_new = _pick_by_name("group", [group.name for group in groups])
    if is_new:
        print("New group created. Add the meals it cares about (e.g. [\"Lunch\", \"Dinner\"]) to its file afterward.")
        return Group(name), True
    return next(group for group in groups if group.name == name), False


# Picks a user in the group by name, or creates (and adds) a new one; returns (user, True if new)
def pick_user(group: Group) -> tuple[User, bool]:
    name, is_new = _pick_by_name("user", [user.username for user in group.users])
    if is_new:
        user = User(name)
        group.users.append(user)
        return user, True
    return next(user for user in group.users if user.username == name), False


# Walks through every food, sorting it into the user's lists (in memory).
# foods = [(name, every item ID with that name)]; each answer applies to all of a name's IDs.
# newly_ignored and history are filled in as it goes, so they're still correct if the user exits partway.
# history holds (food index, key) for every answer still in effect, so "q" can undo them in order.
def sort_foods(user: User, foods: list[tuple[str, list[str]]], newly_ignored: dict[str, str],
               history: list[tuple[int, str]]) -> None:
    index = 0
    while index < len(foods):
        name, item_ids = foods[index]
        id_text = f"{len(item_ids)} item IDs" if len(item_ids) > 1 else f"id {item_ids[0][:8]}"
        key = _ask(f"\n[{index + 1}/{len(foods)}] {name}  ({id_text})\n{_FOOD_PROMPT}").lower()

        if key in _LIST_KEYS:
            getattr(user, _LIST_KEYS[key]).extend(item_ids)
        elif key == "e":
            newly_ignored.update({item_id: name for item_id in item_ids})
        elif key == "w":
            pass
        elif key == "q":
            if not history:
                print("  Nothing to go back to.")
                continue
            # Undo the previous answer and ask that item again
            index, previous = history.pop()
            previous_ids = foods[index][1]
            for item_id in previous_ids:
                if previous in _LIST_KEYS:
                    getattr(user, _LIST_KEYS[previous]).remove(item_id)
                elif previous == "e":
                    newly_ignored.pop(item_id, None)
            continue
        else:
            print("  Please type 1, 2, 3, e, w, q, or exit.")
            continue

        history.append((index, key))
        index += 1


# Asks which group and user to configure, then sorts the foods they haven't rated yet
def main(data: DataManager | None = None) -> None:
    data = data or DataManager()
    print("Changes are only saved when you type \"exit\" or finish the list. Ctrl+C quits WITHOUT saving.")

    group: Group | None = None
    created = False  # True if a new group or user was made
    newly_ignored: dict[str, str] = {}
    history: list[tuple[int, str]] = []

    try:
        group, new_group = pick_group(data.load_groups())
        user, new_user = pick_user(group)
        created = new_group or new_user

        # Every saved food that isn't ignored or already in one of the user's lists, grouped by name and sorted
        ignored = data.load_ignored()
        rated = set(user.favorites) | set(user.mehs) | set(user.hates)
        by_name: dict[str, list[str]] = {}
        for item_id, name in data.load_foods().items():
            if item_id not in ignored and item_id not in rated:
                by_name.setdefault(name, []).append(item_id)
        foods = sorted(by_name.items(), key=lambda food: food[0].lower())
        if not foods:
            print(f"\n{user.username} has already sorted every food.")
        else:
            print(f"\n{len(foods)} foods to sort for {user.username}.")
            sort_foods(user, foods, newly_ignored, history)
            print("\nThat's every food!")
    except _ExitRequested:
        pass
    except (KeyboardInterrupt, EOFError):
        print(f"\nExited without saving ({len(history)} answers discarded).")
        return

    # Save only if something changed
    answers = [key for _, key in history]
    if group is None or not (created or any(key != "w" for key in answers)):
        print("\nNothing to save.")
        return

    path = data.save_group(group)
    if newly_ignored:
        data.save_ignored(newly_ignored)
        data.save_foods({})  # drops the newly ignored foods from foods.json
    print(f"\nSaved {path}: {answers.count('1')} favorites, {answers.count('2')} mehs, {answers.count('3')} hates, "
          f"{answers.count('e')} ignored, {answers.count('w')} skipped.")


if __name__ == "__main__":
    main()

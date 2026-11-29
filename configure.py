from getpass import getpass

from dining_bot.auth import hash_password, verify_password
from dining_bot.data_manager import Config, DataManager
from dining_bot.models import Group, User

# Food prompt keys -> which of the user's lists they go into (e and w are handled separately)
_LIST_KEYS = {"1": "favorites", "2": "mehs", "3": "hates"}
_FOOD_PROMPT = "  1) Favorite  2) Meh  3) Hate  |  e) Ignore for everyone  w) Skip  q) Back  exit) Save and exit\n  > "

# Settings from config.json (password rules and Argon2 strength); loaded in main()
_config = Config()


# Raised when the user types "exit" at any prompt
class _ExitRequested(Exception):
    pass


# Raised after too many wrong passwords; the script stops without saving anything
class _AccessDenied(Exception):
    pass


# Asks for input; typing "exit" (any case) stops the script (saving what's been done)
def _ask(prompt: str) -> str:
    text = input(prompt).strip()
    if text.lower() == "exit":
        raise _ExitRequested
    return text


# Asks for a password without showing it as it's typed; "exit" still exits
def _ask_password(prompt: str) -> str:
    text = getpass(prompt)
    if text.strip().lower() == "exit":
        raise _ExitRequested
    return text


# Asks for a new password (twice, to catch typos) and returns its Argon2 hash
def _new_password(what: str) -> str:
    while True:
        min_length = _config.min_password_length
        password = _ask_password(f"New password for {what} (hidden, at least {min_length} characters): ")
        if len(password) < min_length:
            print(f"  Too short; use at least {min_length} characters.")
        elif _ask_password("Type it again: ") != password:
            print("  Those didn't match; try again.")
        else:
            return hash_password(password, _config)


# Makes the person prove they know a group's/user's password (or set one, if it has none yet).
# Returns True if the stored hash changed (so it needs saving); raises _AccessDenied after too many wrong tries.
def _require_password(owner: Group | User, what: str) -> bool:
    if not owner.password_hash:
        print(f"{what[0].upper() + what[1:]} has no password yet; set one now.")
        owner.password_hash = _new_password(what)
        return True
    for _ in range(max(1, _config.password_tries)):
        matches, new_hash = verify_password(owner.password_hash, _ask_password(f"Password for {what}: "), _config)
        if matches:
            if new_hash:
                owner.password_hash = new_hash  # upgraded to newer Argon2 settings
            return new_hash is not None
        print("  Wrong password.")
    raise _AccessDenied


# Asks for a name from the list (case-insensitive), or offers to create a new one.
# taken = {lowercase name: reason} for names that can't be used for a new one.
# Returns (the existing name or the new name, True if it's new)
def _pick_by_name(kind: str, names: list[str], taken: dict[str, str] | None = None) -> tuple[str, bool]:
    print(f"\nExisting {kind}s: {', '.join(names) if names else '(none)'}")
    while True:
        typed = _ask(f"Which {kind}? (type a name, or a new one to create it) ")
        if not typed:
            continue
        match = next((name for name in names if name.lower() == typed.lower()), None)
        if match:
            return match, False
        if taken and typed.lower() in taken:
            print(f"  {taken[typed.lower()]}")
            continue
        if _ask(f'No {kind} named "{typed}". Create it? (y/n) ').lower() == "y":
            return typed, True


# Picks a group by name, or creates a new one (which needs a password); returns (group, True if new).
# An existing group's password is checked later, only if a new user joins it.
def pick_group(groups: list[Group]) -> tuple[Group, bool]:
    name, is_new = _pick_by_name("group", [group.name for group in groups])
    if is_new:
        group = Group(name)
        group.password_hash = _new_password(f'group "{name}"')
        print("New group created. Add the meals it cares about (e.g. [\"Lunch\", \"Dinner\"]) to its file afterward.")
        return group, True
    return next(group for group in groups if group.name == name), False


# Picks a user in the group by name, or creates (and adds) a new one; returns (user, True if anything needs saving).
# Editing an existing user needs that user's password; joining as a new user needs the group's password
# (unless the group was just created) and sets the new user's password.
# Each user can only be in one group, so new usernames can't match a user in any other group.
def pick_user(group: Group, groups: list[Group], group_is_new: bool = False) -> tuple[User, bool]:
    taken = {user.username.lower(): f'"{user.username}" is already in group "{other.name}" (users can only be in one group).'
             for other in groups if other is not group for user in other.users}
    name, is_new = _pick_by_name("user", [user.username for user in group.users], taken)
    if not is_new:
        user = next(user for user in group.users if user.username == name)
        return user, _require_password(user, f'user "{name}"')

    if not group_is_new:
        _require_password(group, f'group "{group.name}"')  # joining an existing group
    display_name = _ask(f'Display name for "{name}" (shown in notifications; blank = "{name}"): ')
    user = User(name, display_name, password_hash=_new_password(f'user "{name}"'))
    group.users.append(user)
    return user, True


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
    global _config
    data = data or DataManager()
    _config = data.load_config()
    print("Changes are only saved when you type \"exit\" or finish the list. Ctrl+C quits WITHOUT saving.")

    group: Group | None = None
    created = False  # True if a new group or user was made, or a password was set/changed
    newly_ignored: dict[str, str] = {}
    history: list[tuple[int, str]] = []

    try:
        groups = data.load_groups()
        group, new_group = pick_group(groups)
        user, user_changed = pick_user(group, groups, new_group)
        created = new_group or user_changed

        # Every saved food that isn't ignored or already in one of the user's lists, grouped by name and sorted
        ignored = data.load_ignored()
        rated = set(user.favorites) | set(user.mehs) | set(user.hates)
        by_name: dict[str, list[str]] = {}
        for item_id, name in data.load_foods().items():
            if item_id not in ignored and item_id not in rated:
                by_name.setdefault(name, []).append(item_id)
        foods = sorted(by_name.items(), key=lambda food: food[0].lower())
        if not foods:
            print(f"\n{user.display_name} has already sorted every food.")
        else:
            print(f"\nFoods to sort for {user.display_name}: {len(foods)}")
            sort_foods(user, foods, newly_ignored, history)
            print("\nThat's every food!")
    except _ExitRequested:
        pass
    except (KeyboardInterrupt, EOFError):
        print(f"\nExited without saving ({len(history)} answers discarded).")
        return
    except _AccessDenied:
        print("Too many wrong passwords. Nothing was saved.")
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

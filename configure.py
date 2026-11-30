from collections import Counter
from getpass import getpass

from dining_bot.auth import hash_password, verify_password
from dining_bot.data_manager import Config, DataManager
from dining_bot.models import Group, User, parse_report_time

# Food prompt keys -> which of the user's lists they go into (e, w, q and m are handled separately)
_LIST_KEYS = {"1": "favorites", "2": "mehs", "3": "hates"}
_FOOD_PROMPT = ("  1) Favorite  2) Meh  3) Hate  |  e) Ignore for everyone  w) Skip  q) Back  "
                "m) Menu  exit) Save and exit\n  > ")
_MEAL_SUGGESTIONS = "Breakfast, Brunch, Lunch, Late Lunch, Dinner"

# Settings from config.json (password rules and Argon2 strength); loaded in main()
_config = Config()


# Raised when the user types "exit" at any prompt
class _ExitRequested(Exception):
    pass


# Raised after too many wrong passwords; the script stops without saving anything
class _AccessDenied(Exception):
    pass


# Everything changed during one run of the script; saved all at once on exit
class _Session:
    def __init__(self, groups: list[Group]):
        self.groups = groups
        self.group: Group | None = None
        self.old_group_name: str | None = None  # set if the group was renamed (its old file gets removed)
        self.group_unlocked = False  # True once the group's password was entered (or the group was just created)
        self.dirty = False  # True once anything needs saving
        self.newly_ignored: dict[str, str] = {}  # foods marked "e" (ignored for everyone)
        self.food_answers: Counter[str] = Counter()  # how many foods got each answer key, for the final summary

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


# Asks a yes/no question; returns True for yes
def _ask_yes_no(prompt: str) -> bool:
    while True:
        answer = _ask(f"{prompt} (y/n) ").lower()
        if answer in ("y", "n"):
            return answer == "y"


# Asks for a comma-separated list. Enter keeps the current list; "-" clears it.
def _ask_list(label: str, current: list[str], hint: str = "") -> list[str]:
    print(f"  Current {label}: {', '.join(current) if current else '(none)'}")
    if hint:
        print(f"  {hint}")
    typed = _ask(f"  New {label}, comma-separated (Enter = keep, - = none): ")
    if not typed:
        return current
    if typed == "-":
        return []
    items: list[str] = []
    for item in (part.strip() for part in typed.split(",")):
        if item and item.lower() not in (existing.lower() for existing in items):
            items.append(item)
    return items


# Shows a numbered menu and returns the chosen key
def _menu(title: str, options: dict[str, str]) -> str:
    print(f"\n{title}")
    for key, label in options.items():
        print(f"  {key}) {label}")
    print("  exit) Save and exit")
    while True:
        choice = _ask("  > ").lower()
        if choice in options:
            return choice
        print(f"  Please type one of: {', '.join(options)}, or exit.")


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


# Unlocks the session's group (asks for its password once per run)
def _unlock_group(session: _Session) -> None:
    group = session.group
    if group and not session.group_unlocked:
        session.dirty |= _require_password(group, f'group "{group.name}"')
        session.group_unlocked = True


# Asks for a name (case-insensitive). Existing names aren't listed, so you have to know the one you want.
# taken = lowercase names that can't be used for a new one. Returns (the existing or new name, True if it's new)
def _pick_by_name(kind: str, names: list[str], taken: set[str] | None = None) -> tuple[str, bool]:
    while True:
        typed = _ask(f"\nWhich {kind}? (type its name, or a new name to create one) ")
        if not typed:
            continue
        match = next((name for name in names if name.lower() == typed.lower()), None)
        if match:
            return match, False
        if taken and typed.lower() in taken:
            print("  That name is taken.")
            continue
        if _ask_yes_no(f'No {kind} named "{typed}". Create it?'):
            return typed, True


# Picks the session's group by name, or creates one (setting its password, meals and report time)
def pick_group(session: _Session) -> None:
    name, is_new = _pick_by_name("group", [group.name for group in session.groups])
    if not is_new:
        session.group = next(group for group in session.groups if group.name == name)
        return

    group = Group(name)
    group.password_hash = _new_password(f'group "{name}"')
    session.group, session.group_unlocked, session.dirty = group, True, True
    group.meals = _ask_list("meals", ["Lunch", "Dinner"], f"Meal names: {_MEAL_SUGGESTIONS}")
    _edit_report_time(group)
    print(f'Created group "{name}".')


# Picks a user in the session's group by name, or creates (and adds) a new one.
# Editing an existing user needs that user's password; joining as a new user needs the group's password
# (unless it was already entered this run) and sets the new user's password.
# Each user can only be in one group, so new usernames can't match a user in any other group.
def pick_user(session: _Session) -> User:
    group = session.group
    assert group is not None
    taken = {user.username.lower() for other in session.groups if other is not group for user in other.users}
    name, is_new = _pick_by_name("user", [user.username for user in group.users], taken)
    if not is_new:
        user = next(user for user in group.users if user.username == name)
        session.dirty |= _require_password(user, f'user "{name}"')
        return user

    _unlock_group(session)  # joining the group
    display_name = _ask(f'Display name for "{name}" (shown in notifications; Enter = "{name}"): ')
    user = User(name, display_name, password_hash=_new_password(f'user "{name}"'))
    group.users.append(user)
    session.dirty = True
    return user


# Asks for a new report time until a valid one (15-minute steps) is typed; Enter keeps the current one
def _edit_report_time(group: Group) -> None:
    while True:
        typed = _ask(f"  Daily report time, e.g. 8:00, 7:45am, 18:30 (15-minute steps; Enter = {group.report_time}): ")
        if not typed:
            return
        report_time = parse_report_time(typed)
        if report_time:
            group.report_time = report_time
            return
        print("  That isn't a time on a 15-minute step (:00, :15, :30 or :45).")


# Menu for the group's own settings (needs the group's password)
def group_settings(session: _Session) -> None:
    _unlock_group(session)
    group = session.group
    assert group is not None
    while True:
        choice = _menu(f'Group "{group.name}" settings', {
            "1": f"Name ({group.name})",
            "2": f"Meals ({', '.join(group.meals) or 'none'})",
            "3": f"Report time ({group.report_time})",
            "4": "Change password",
            "b": "Back",
        })
        if choice == "b":
            return
        if choice == "1":
            typed = _ask("  New name (Enter = keep): ")
            others = {other.name.lower() for other in session.groups if other is not group}
            if typed and typed.lower() in others:
                print("  That name is taken.")
            elif typed and typed != group.name:
                session.old_group_name = session.old_group_name or group.name
                group.name = typed
        elif choice == "2":
            group.meals = _ask_list("meals", group.meals, f"Meal names: {_MEAL_SUGGESTIONS}")
        elif choice == "3":
            _edit_report_time(group)
        elif choice == "4":
            group.password_hash = _new_password(f'group "{group.name}"')
        session.dirty = True


# Menu for one user's settings and food lists
def user_settings(session: _Session, data: DataManager, user: User) -> None:
    while True:
        choice = _menu(f'User "{user.display_name}" ({user.username})', {
            "1": "Sort foods",
            "2": f"Display name ({user.display_name})",
            "3": f"Email ({user.email or 'none'})",
            "4": f"Preferences ({', '.join(user.preferences) or 'none'})",
            "5": f"Restrictions ({', '.join(user.restrictions) or 'none'})",
            "6": f"Picky ({'yes' if user.picky else 'no'})",
            "7": "Change password",
            "b": "Back",
        })
        if choice == "b":
            return
        if choice == "1":
            _sort_user_foods(session, data, user)
            continue  # sorting marks the session dirty itself
        if choice == "2":
            user.display_name = _ask("  New display name (Enter = keep): ") or user.display_name
        elif choice == "3":
            typed = _ask("  New email (Enter = keep, - = none): ")
            if typed == "-":
                user.email = None
            elif typed and "@" not in typed:
                print("  That doesn't look like an email address.")
            elif typed:
                user.email = typed
        elif choice == "4":
            user.preferences = _ask_list("preferences", user.preferences,
                                         "New foods must have ALL of these tags, e.g. Vegetarian, Vegan")
        elif choice == "5":
            user.restrictions = _ask_list("restrictions", user.restrictions,
                                          "Foods with ANY of these tags are skipped, e.g. Peanuts, Shellfish, Gluten")
        elif choice == "6":
            user.picky = _ask_yes_no("  Picky (no points for trying new foods)?")
        elif choice == "7":
            user.password_hash = _new_password(f'user "{user.username}"')
        session.dirty = True


# Finds the foods a user hasn't sorted yet, then walks through them.
# Foods that go against the user's preferences/restrictions are hated automatically instead of asked about
# (foods whose tags are unknown are always asked about).
def _sort_user_foods(session: _Session, data: DataManager, user: User) -> None:
    # Every saved food that isn't ignored or already in one of the user's lists, grouped by name and sorted
    ignored = data.load_ignored() | session.newly_ignored
    rated = set(user.favorites) | set(user.mehs) | set(user.hates)
    tags = data.load_food_tags()
    by_name: dict[str, list[str]] = {}
    auto_hated: set[str] = set()  # names
    for item_id, name in data.load_foods().items():
        if item_id in ignored or item_id in rated:
            continue
        if item_id in tags and user.rejects(tags[item_id]):
            user.hates.append(item_id)
            auto_hated.add(name)
        else:
            by_name.setdefault(name, []).append(item_id)
    if auto_hated:
        session.food_answers["auto"] += len(auto_hated)
        session.dirty = True
        print(f"\nAutomatically hated {len(auto_hated)} foods that don't fit {user.display_name}'s "
              f"preferences/restrictions.")
    foods = sorted(by_name.items(), key=lambda food: food[0].lower())
    if not foods:
        print(f"\n{user.display_name} has already sorted every food.")
        return

    print(f"\nFoods to sort for {user.display_name}: {len(foods)}")
    history: list[tuple[int, str]] = []
    try:
        if sort_foods(user, foods, session.newly_ignored, history):
            print("\nThat's every food!")
    finally:
        # Counted even if "exit" was typed partway (the answers so far are kept and saved)
        answers = Counter(key for _, key in history)
        session.food_answers += answers
        session.dirty |= any(key != "w" for key in answers)


# Walks through every food, sorting it into the user's lists (in memory).
# foods = [(name, every item ID with that name)]; each answer applies to all of a name's IDs.
# newly_ignored and history are filled in as it goes, so they're still correct if the user exits partway.
# history holds (food index, key) for every answer still in effect, so "q" can undo them in order.
# Returns True if every food was sorted, False if "m" went back to the menu first.
def sort_foods(user: User, foods: list[tuple[str, list[str]]], newly_ignored: dict[str, str],
               history: list[tuple[int, str]]) -> bool:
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
        elif key == "m":
            return False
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
            print("  Please type 1, 2, 3, e, w, q, m, or exit.")
            continue

        history.append((index, key))
        index += 1
    return True

# MAIN

# Picks a group, then edits its settings and its users until "exit"; saves everything at the end
def main(data: DataManager | None = None) -> None:
    global _config
    data = data or DataManager()
    _config = data.load_config()
    print("Changes are only saved when you type \"exit\". Ctrl+C quits WITHOUT saving.")

    session = _Session(data.load_groups())
    try:
        pick_group(session)
        while True:
            assert session.group is not None
            choice = _menu(f'Group "{session.group.name}"', {"1": "Group settings", "2": "Pick a user"})
            if choice == "1":
                group_settings(session)
            else:
                user_settings(session, data, pick_user(session))
    except _ExitRequested:
        pass
    except (KeyboardInterrupt, EOFError):
        print("\nExited without saving.")
        return
    except _AccessDenied:
        print("Too many wrong passwords. Nothing was saved.")
        return

    group = session.group
    if group is None or not session.dirty:
        print("\nNothing to save.")
        return

    path = data.save_group(group, session.old_group_name)
    if session.newly_ignored:
        data.save_ignored(session.newly_ignored)
        data.save_foods({})  # drops the newly ignored foods from foods.json
    answers = session.food_answers
    print(f"\nSaved {path}.")
    if answers:
        print(f"Foods: {answers['1']} favorites, {answers['2']} mehs, {answers['3']} hates "
              f"(+{answers['auto']} automatic), {answers['e']} ignored, {answers['w']} skipped.")


if __name__ == "__main__":
    main()

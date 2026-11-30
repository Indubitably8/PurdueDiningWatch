import json
import os
import re
from dataclasses import asdict, dataclass, field, fields
from datetime import date
from pathlib import Path

from dining_bot.models import Group, User

# The project's data/ folder, found relative to this file so it works from any working directory (e.g. cron)
DATA_DIR = Path(__file__).resolve().parent.parent / "data"
# The project's logs/ folder, found the same way
LOGS_DIR = Path(__file__).resolve().parent.parent / "logs"

# Secret settings that fall back to an environment variable when left blank in the config file
_ENV_FALLBACKS = {
    "gmail_address": "GMAIL_ADDRESS",
    "gmail_app_password": "GMAIL_APP_PASSWORD",
}


# All tunable settings for the bot; every field has a default, so a missing/partial config file still works
@dataclass
class Config:
    # Dining API
    api_url: str = "https://api.hfs.purdue.edu/menus/v3/GraphQL"
    dining_courts: list[str] = field(default_factory=lambda: ["Earhart", "Ford", "Hillenbrand", "Wiley", "Windsor"])
    request_timeout: float = 10.0  # seconds, for API, ntfy, and email requests

    # Scoring: points per item, and how many items of each kind count toward a user's score
    fav_points: float = 3.0
    meh_points: float = 1.0
    new_points: float = 0.5  # 0 for picky users
    fav_cap: int = 5
    meh_cap: int = 10
    new_cap: int = 10

    # Notifications
    ntfy_server: str = "https://ntfy.sh"
    smtp_server: str = "smtp.gmail.com"
    smtp_port: int = 465
    max_items_shown: int = 5  # most popular items listed
    summary_items_shown: int = 3  # most items per category in each person's summary

    # Passwords (configure.py). Argon2 settings: raising them makes hashes slower to crack (and to check);
    # existing passwords are upgraded to new settings the next time they're entered
    min_password_length: int = 6
    password_tries: int = 3  # wrong tries allowed before configure.py exits
    argon2_time_cost: int = 3  # passes over memory
    argon2_memory_cost: int = 65536  # KiB of memory per hash (65536 = 64 MiB)
    argon2_parallelism: int = 4  # threads

    # Secrets (blank = email is off); fall back to environment variables. ntfy topics are per group.
    gmail_address: str = ""
    gmail_app_password: str = ""

    # Builds a Config from its JSON form; missing keys use defaults and unknown keys are ignored
    @classmethod
    def from_json(cls, data: dict) -> "Config":
        known = {f.name for f in fields(cls)}
        config = cls(**{key: value for key, value in data.items() if key in known})
        for name, env_var in _ENV_FALLBACKS.items():
            if not getattr(config, name):
                setattr(config, name, os.environ.get(env_var, ""))
        return config

    # Converts this Config to a JSON-ready dict
    def to_json(self) -> dict:
        return asdict(self)


# DataManager class; loads and saves the bot's data as JSON files in data/
class DataManager:
    # Constructor; accepts the data folder (defaults to the project's data/ folder)
    def __init__(self, data_dir: Path = DATA_DIR):
        self.data_dir = data_dir
        self.foods_path = data_dir / "foods.json"
        self.ignored_path = data_dir / "ignored_foods.json"
        self.food_tags_path = data_dir / "food_tags.json"  # item ID -> tags, e.g. ["Vegetarian", "Soy"]
        self.config_path = data_dir / "secret" / "config.json"
        self.groups_dir = data_dir / "secret" / "groups"  # one JSON file per group (name, ntfy code, meals)
        self.users_dir = data_dir / "secret" / "users"  # one JSON file per user, with the name of their one group
        self.reports_sent_path = data_dir / "secret" / "reports_sent.json"  # {group ntfy_code: last report date}

    # Loads every group, with the users it lists (by username) loaded from the users folder.
    # Skipped with a warning: group files without a "name", listed users without a file, users listed by a second
    # group (a user can only be in one group), and user files whose "group" doesn't match the group listing them.
    def load_groups(self) -> list[Group]:
        # Every user file, keyed by lowercase username
        user_files: dict[str, tuple[Path, dict]] = {}
        for path in sorted(self.users_dir.glob("*.json")):
            data = _read_json(path)
            if data.get("username"):
                user_files[data["username"].lower()] = (path, data)

        groups: list[Group] = []
        claimed: dict[str, str] = {}  # lowercase username -> name of the group it was loaded into
        for path in sorted(self.groups_dir.glob("*.json")):
            data = _read_json(path)
            if not data.get("name"):
                print(f"Warning: skipping {path} (no group \"name\")")
                continue
            usernames = data.get("users") or []

            # Older group files kept whole users inside; move them to the users folder
            if any(isinstance(entry, dict) for entry in usernames):
                group = Group.from_json(data)
                self.save_group(group)
                print(f"Moved {len(group.users)} users of group \"{group.name}\" to {self.users_dir}")
                claimed.update({user.username.lower(): group.name for user in group.users})
                groups.append(group)
                continue

            group = Group.from_json({**data, "users": []})
            for username in usernames:
                key = str(username).lower()
                if key in claimed:
                    print(f"Warning: \"{username}\" is already in group \"{claimed[key]}\"; not adding to \"{group.name}\"")
                    continue
                if key not in user_files:
                    print(f"Warning: group \"{group.name}\" lists \"{username}\", but there's no file for them in {self.users_dir}")
                    continue
                user_path, user_data = user_files[key]
                if str(user_data.get("group") or "").lower() != group.name.lower():
                    print(f"Warning: {user_path} says its group is \"{user_data.get('group')}\", "
                          f"but group \"{group.name}\" lists them; skipping")
                    continue
                group.users.append(User.from_json(user_data))
                claimed[key] = group.name

            # A group without a code just got a random one; save it so the topic stays the same next time
            if not data.get("ntfy_code"):
                _write_json(path, _group_file_json(group), sort_keys=False)
                print(f"Gave group \"{group.name}\" ntfy topic {group.ntfy_topic}")
            groups.append(group)

        # User files that no group lists
        for key, (path, _) in user_files.items():
            if key not in claimed:
                print(f"Warning: {path} isn't listed in any group's \"users\"")

        return groups

    # Saves a group to groups/<name>.json (e.g. "Lunch Crew" -> lunch-crew.json, listing its usernames) and each of
    # its users to users/<username>.json (tagged with the group's name); returns the group's file path
    # old_name = the group's name before a rename; its old file is removed if the file name changed
    def save_group(self, group: Group, old_name: str | None = None) -> Path:
        path = self.groups_dir / f"{_slug(group.name)}.json"
        _write_json(path, _group_file_json(group), sort_keys=False)
        if old_name:
            old_path = self.groups_dir / f"{_slug(old_name)}.json"
            if old_path != path and old_path.exists():
                old_path.unlink()
        for user in group.users:
            _write_json(self.users_dir / f"{_slug(user.username)}.json",
                        {"group": group.name, **user.to_json()}, sort_keys=False)
        return path

    # The date each group's daily report was last sent, as {group ntfy_code: date}
    def load_reports_sent(self) -> dict[str, date]:
        return {code: date.fromisoformat(day) for code, day in _read_json(self.reports_sent_path).items()}

    # Records that a group's report for the given day was sent (keyed by ntfy code, so renaming a group is fine)
    def mark_report_sent(self, group: Group, day: date) -> None:
        sent = _read_json(self.reports_sent_path)
        sent[group.ntfy_code] = day.isoformat()
        _write_json(self.reports_sent_path, sent)

    # Loads the bot's settings; if the config file is missing or blank, fills it with the defaults first
    # Settings added in newer versions are written into an existing file with their defaults (other values are kept)
    def load_config(self) -> Config:
        data = _read_json(self.config_path)
        defaults = Config().to_json()
        if any(key not in data for key in defaults):
            _write_json(self.config_path, {**defaults, **data}, sort_keys=False)
        return Config.from_json(data)

    # Loads the item ID -> food name map
    def load_foods(self) -> dict[str, str]:
        return _read_json(self.foods_path)

    # Saves the item ID -> food name map, merged with what's already saved so old items are never lost.
    # Ignored foods are left out (and removed if they were saved before).
    def save_foods(self, foods: dict[str, str]) -> None:
        ignored = self.load_ignored()
        merged = _read_json(self.foods_path)
        merged.update(foods)
        _write_json(self.foods_path, {item_id: name for item_id, name in merged.items() if item_id not in ignored})

    # Loads the item ID -> tags map (foods whose tags were never seen aren't in it)
    def load_food_tags(self) -> dict[str, list[str]]:
        return _read_json(self.food_tags_path)

    # Saves the item ID -> tags map, merged with what's already saved
    def save_food_tags(self, tags: dict[str, list[str]]) -> None:
        merged = _read_json(self.food_tags_path)
        merged.update(tags)
        _write_json(self.food_tags_path, merged)

    # Loads the ignored foods as an item ID -> food name map
    def load_ignored(self) -> dict[str, str]:
        return _read_json(self.ignored_path)

    # Adds foods to the ignored list (merged with what's already saved)
    def save_ignored(self, foods: dict[str, str]) -> None:
        merged = _read_json(self.ignored_path)
        merged.update(foods)
        _write_json(self.ignored_path, merged)


# Helper method to read a JSON file; a missing or blank file counts as empty
def _read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8")
    return json.loads(text) if text.strip() else {}

# Helper method to write a JSON file safely: writes a temp file first then swaps it in
# so a crash mid-write can't leave a half-written file behind
def _write_json(path: Path, data: dict, sort_keys: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(".tmp")
    text = json.dumps(data, indent=2, sort_keys=sort_keys, ensure_ascii=False) + "\n"
    temp_path.write_text(text, encoding="utf-8")
    os.replace(temp_path, path)

# A group's file contents: its users are listed by username (each user has their own file)
def _group_file_json(group: Group) -> dict:
    return {**group.to_json(), "users": [user.username for user in group.users]}

# Turns a group or user name into a safe file name, e.g. "Lunch Crew!" -> "lunch-crew"
def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "unnamed"

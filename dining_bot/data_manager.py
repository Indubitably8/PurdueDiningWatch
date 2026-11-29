import json
import os
import re
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from dining_bot.models import Group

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
        self.config_path = data_dir / "secret" / "config.json"
        self.groups_dir = data_dir / "secret" / "groups"  # one JSON file per group

    # Loads every group from the groups folder; blank files or files without a "name" are skipped with a warning
    def load_groups(self) -> list[Group]:
        groups = []
        for path in sorted(self.groups_dir.glob("*.json")):
            data = _read_json(path)
            if not data.get("name"):
                print(f"Warning: skipping {path} (no group \"name\")")
                continue
            group = Group.from_json(data)
            # A group without a code just got a random one; save it so the topic stays the same next time
            if not data.get("ntfy_code"):
                _write_json(path, group.to_json(), sort_keys=False)
                print(f"Gave group \"{group.name}\" ntfy topic {group.ntfy_topic}")
            groups.append(group)
        return groups

    # Saves a group to groups/<name>.json (e.g. "Lunch Crew" -> lunch-crew.json) and returns the file path
    def save_group(self, group: Group) -> Path:
        path = self.groups_dir / f"{_slug(group.name)}.json"
        _write_json(path, group.to_json(), sort_keys=False)
        return path

    # Loads the bot's settings; if the config file is missing or blank, fills it with the defaults first
    def load_config(self) -> Config:
        data = _read_json(self.config_path)
        if not data:
            _write_json(self.config_path, Config().to_json(), sort_keys=False)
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

# Turns a group name into a safe file name, e.g. "Lunch Crew!" -> "lunch-crew"
def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "group"

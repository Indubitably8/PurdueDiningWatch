import re
import secrets
import string
from dataclasses import asdict, dataclass, field
from datetime import date, datetime

# Shared start of every group's ntfy topic; each group adds its own code, e.g. "PurdueDiningWatch-k3x9q7m2pa"
NTFY_TOPIC_ROOT = "PurdueDiningWatch"
# Report time used when a group doesn't have a valid one
DEFAULT_REPORT_TIME = "08:00"


# One nutrition fact for an offering, e.g. Protein: value=11.082, label="11g", daily_value="11%"
@dataclass(frozen=True)
class NutritionFact:
    name: str
    value: float | None  # exact amount
    label: str | None
    daily_value: str | None  # percent of daily value

    # Builds a NutritionFact from one entry of an item's "nutritionFacts" list
    @classmethod
    def from_json(cls, data: dict) -> "NutritionFact":
        return cls(
            name=data["name"],
            value=data.get("value"),
            label=data.get("label") or None,
            daily_value=data.get("dailyValueLabel") or None,
        )


# One food offering at a station, with its tags (allergens/preferences) and nutrition facts
@dataclass(frozen=True)
class Offering:
    id: str
    name: str
    tags: list[str] = field(default_factory=list) # List of all dieatary restricitons and preferences which apply
    nutrition: dict[str, NutritionFact] = field(default_factory=dict)  # keyed by fact name

    # Builds an Offering from one entry of a station's "items" list
    @classmethod
    def from_json(cls, data: dict) -> "Offering":
        item = data["item"]
        facts = (NutritionFact.from_json(fact) for fact in item.get("nutritionFacts") or [])
        return cls(
            id=item["itemId"],
            name=data.get("displayName") or item["name"],
            tags=[trait["name"] for trait in item.get("traits") or []],
            nutrition={fact.name: fact for fact in facts},
        )

    # Returns True if this offering has the given tag (not case-sensitive)
    def has_tag(self, tag: str) -> bool:
        return tag.lower() in (t.lower() for t in self.tags)


# One station within a meal and the offerings it serves
@dataclass(frozen=True)
class Station:
    name: str
    notes: str | None = None
    offerings: list[Offering] = field(default_factory=list)

    # Builds a Station from one entry of a meal's "stations" list
    @classmethod
    def from_json(cls, data: dict) -> "Station":
        return cls(
            name=data["name"],
            notes=data.get("notes"),
            offerings=[Offering.from_json(item) for item in data.get("items") or []],
        )


# One meal at a dining hall, with its hours, status, and stations
@dataclass(frozen=True)
class Meal:
    name: str
    type: str
    status: str
    start: datetime | None = None
    end: datetime | None = None
    notes: str | None = None
    stations: list[Station] = field(default_factory=list)

    # Builds a Meal from one entry of a daily menu's "meals" list
    @classmethod
    def from_json(cls, data: dict) -> "Meal":
        return cls(
            name=data["name"],
            type=data.get("type") or "",
            status=data.get("status") or "",
            start=_parse_time(data.get("startTime")),
            end=_parse_time(data.get("endTime")),
            notes=data.get("notes"),
            stations=[Station.from_json(station) for station in data.get("stations") or []],
        )

    # True if the meal is being served
    @property
    def is_open(self) -> bool:
        return self.status == "OPEN"


# One dining hall's menu for a single day
@dataclass(frozen=True)
class DiningHall:
    name: str
    notes: str | None = None
    meals: list[Meal] = field(default_factory=list)

    # Builds a DiningHall from one hall's raw JSON (its "dailyMenu" may be null if there's no menu)
    @classmethod
    def from_json(cls, data: dict) -> "DiningHall":
        menu = data.get("dailyMenu") or {}
        return cls(
            name=data["name"],
            notes=menu.get("notes"),
            meals=[Meal.from_json(meal) for meal in menu.get("meals") or []],
        )

    # Returns the meal with the given name (case-insensitive), or None if there isn't one
    def get_meal(self, name: str) -> Meal | None:
        return next((meal for meal in self.meals if meal.name.lower() == name.lower()), None)


# The menus of every dining hall for one day
@dataclass(frozen=True)
class DailyMenu:
    date: date
    halls: dict[str, DiningHall] = field(default_factory=dict)  # keyed by hall name

    # Builds a DailyMenu from DiningClient.get_raw_menu's output ({hall name: raw hall JSON})
    @classmethod
    def from_json(cls, day: date, raw: dict[str, dict]) -> "DailyMenu":
        return cls(date=day, halls={name: DiningHall.from_json(data) for name, data in raw.items()})


# One person's food opinions and dietary tags (not frozen so it can be edited, e.g. from the web UI)
@dataclass
class User:
    username: str  # unique ID, used for file names and group lists
    display_name: str = ""  # shown in all output; blank = same as username
    favorites: list[str] = field(default_factory=list)  # item IDs they love
    mehs: list[str] = field(default_factory=list)  # item IDs they're indifferent to
    hates: list[str] = field(default_factory=list)  # item IDs they dislike
    preferences: list[str] = field(default_factory=list)  # tags they like, e.g. "Vegan" (any tag allowed)
    restrictions: list[str] = field(default_factory=list)  # tags they must avoid, e.g. "Peanuts" (any tag allowed)
    picky: bool = False  # picky users get no points for trying something new
    email: str | None = None  # where to email recommendations (None = no email)
    password_hash: str | None = None  # Argon2 hash of the password for editing this user (see dining_bot/auth.py)

    # True if a food with these tags goes against this user's settings: it has a restricted tag,
    # or is missing one of their preference tags (not case-sensitive)
    def rejects(self, tags: list[str]) -> bool:
        lowered = {tag.lower() for tag in tags}
        return (any(tag.lower() in lowered for tag in self.restrictions)
                or not all(tag.lower() in lowered for tag in self.preferences))

    # Fills in a blank display name with the username
    def __post_init__(self):
        if not self.display_name:
            self.display_name = self.username

    # Builds a User from its JSON form; missing lists default to empty
    @classmethod
    def from_json(cls, data: dict) -> "User":
        return cls(
            username=data["username"],
            display_name=data.get("display_name") or "",
            favorites=list(data.get("favorites") or []),
            mehs=list(data.get("mehs") or []),
            hates=list(data.get("hates") or []),
            preferences=list(data.get("preferences") or []),
            restrictions=list(data.get("restrictions") or []),
            picky=bool(data.get("picky", False)),
            email=data.get("email") or None,
            password_hash=data.get("password_hash") or None,
        )

    # Converts this User to a JSON-ready dict (keys match the field names)
    def to_json(self) -> dict:
        return asdict(self)


# A group of users who eat together, and the meals they want recommendations for
@dataclass
class Group:
    name: str
    ntfy_code: str = field(default_factory=lambda: new_ntfy_code())  # unique part of the group's ntfy topic
    meals: list[str] = field(default_factory=list)  # e.g. ["Lunch", "Dinner"] (not case-sensitive)
    users: list[User] = field(default_factory=list)
    password_hash: str | None = None  # Argon2 hash of the password for joining/editing this group (see dining_bot/auth.py)
    report_time: str = DEFAULT_REPORT_TIME  # when the daily report is sent, "HH:MM" (24-hour, 15-minute steps)

    # The group's full ntfy topic, e.g. "PurdueDiningWatch-k3x9q7m2pa"
    @property
    def ntfy_topic(self) -> str:
        return f"{NTFY_TOPIC_ROOT}-{self.ntfy_code}"

    # Builds a Group from its JSON form: {"name": ..., "ntfy_code": ..., "meals": [...], "users": [user JSON, ...]}
    # A missing ntfy_code gets a new random one; a missing or invalid report_time gets the default
    @classmethod
    def from_json(cls, data: dict) -> "Group":
        report_time = parse_report_time(str(data.get("report_time") or ""))
        if data.get("report_time") and not report_time:
            print(f"Warning: group \"{data['name']}\" has an invalid report_time "
                  f"\"{data['report_time']}\"; using {DEFAULT_REPORT_TIME}")
        return cls(
            name=data["name"],
            ntfy_code=data.get("ntfy_code") or new_ntfy_code(),
            meals=list(data.get("meals") or []),
            users=[User.from_json(user) for user in data.get("users") or []],
            password_hash=data.get("password_hash") or None,
            report_time=report_time or DEFAULT_REPORT_TIME,
        )

    # Converts this Group to a JSON-ready dict
    def to_json(self) -> dict:
        return {
            "name": self.name,
            "ntfy_code": self.ntfy_code,
            "meals": list(self.meals),
            "report_time": self.report_time,
            "users": [user.to_json() for user in self.users],
            "password_hash": self.password_hash,
        }


# Makes a new random code for a group's ntfy topic, e.g. "k3x9q7m2pa"
def new_ntfy_code() -> str:
    alphabet = string.ascii_lowercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(10))


# Reads a report time like "8", "8:15", "08:15", "8:15pm" or "12am" into "HH:MM" (24-hour).
# Returns None if it isn't a real time or isn't on a 15-minute step (:00, :15, :30, :45).
def parse_report_time(text: str) -> str | None:
    match = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*([ap]\.?m\.?)?", text.strip().lower())
    if not match:
        return None
    hour, minute = int(match[1]), int(match[2] or 0)
    if match[3]:  # 12-hour time
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if match[3].startswith("p") else 0)
    if hour > 23 or minute % 15 != 0 or minute > 45:
        return None
    return f"{hour:02d}:{minute:02d}"


# Converts an ISO timestamp like "2026-11-30T07:00:00-05:00" to a datetime (None stays None)
def _parse_time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None
import json
from datetime import date, timedelta

import requests

from dining_bot.data_manager import Config
from dining_bot.models import DailyMenu

# GraphQL fragment used to fetch needed data
_MENU_FRAGMENT = """
fragment MenuFields on DiningCourt {
  name
  dailyMenu(date: $date) {
    notes
    meals {
      name
      type
      status
      startTime
      endTime
      notes
      stations {
        name
        notes
        items {
          displayName
          item {
            itemId
            name
            traits { name type }
            nutritionFacts { name value label dailyValueLabel }
          }
        }
      }
    }
  }
}
"""

# Builds the query string used in each request; joins a request for each dining hall into one daily request.
# Each hall gets an alias court0, court1, ... (hall names can contain spaces, which aliases can't)
def _build_menu_query(courts: list[str]) -> str:
    lines = [
        # json.dumps quotes the name safely, e.g. "Wiley"
        f"  court{index}: diningCourtByName(name: {json.dumps(court)}) {{ ...MenuFields }}"
        for index, court in enumerate(courts)
    ]
    return "query DailyMenus($date: Date!) {\n" + "\n".join(lines) + "\n}\n" + _MENU_FRAGMENT

# DiningClient class; creates an object which can fetch and convert data from the API into useable model
class DiningClient:
    # Constructor; accepts the bot's Config (defaults if none) and a Session object (creates one if none provided)
    def __init__(self, config: Config | None = None, session: requests.Session | None = None):
        self.config = config or Config()
        self.session = session or requests.Session()
        self._menu_query = _build_menu_query(self.config.dining_courts)
        # Every item ID seen so far -> its name / its tags (e.g. ["Vegetarian", "Soy"]); filled in by get_menu
        self.item_names: dict[str, str] = {}
        self.item_tags: dict[str, list[str]] = {}

    # Helper method to POST query
    def _post_query(self, query: str, variables: dict) -> dict:
        # Build and POST HTTP request
        response = self.session.post(
            self.config.api_url,
            json={"query": query, "variables": variables},
            timeout=self.config.request_timeout,
        )

        # Checks HTTP status code and, if 2xx, proceeds
        response.raise_for_status()
        body = response.json()

        # Check for errors
        if body.get("errors"):
            messages = "; ".join(error.get("message", "unknown error") for error in body["errors"])
            raise RuntimeError(f"Purdue Dining API error: {messages}")

        return body["data"]

    # Gets the unparsed JSON data for the menus of one given day
    def get_raw_menu(self, day: date) -> dict[str, dict]:
        data = self._post_query(self._menu_query, {"date": day.isoformat()})
        return {court: data[f"court{index}"] for index, court in enumerate(self.config.dining_courts)}

    # Gets the parsed data of one day's menus
    def get_menu(self, day: date) -> DailyMenu:
        menu = _to_model(day, self.get_raw_menu(day))
        _record_items(menu, self.item_names, self.item_tags)
        return menu

    # Gets the parsed data of a range of dates' menus
    def get_menus(self, start: date, end: date) -> dict[date, DailyMenu]:
        # Basic check to make sure range is proper
        if end < start:
            raise ValueError(f"end ({end}) is before start ({start})")

        # Builds and returns menu list
        days = (start + timedelta(days=offset) for offset in range((end - start).days + 1))
        return {day: self.get_menu(day) for day in days}

# Converts the JSON data of one day of menus into useable model
def _to_model(day: date, raw: dict[str, dict]) -> DailyMenu:
    return DailyMenu.from_json(day, raw)

# Adds every offering in a day's menu to the item ID -> name and item ID -> tags maps
def _record_items(menu: DailyMenu, names: dict[str, str], tags: dict[str, list[str]]) -> None:
    for hall in menu.halls.values():
        for meal in hall.meals:
            for station in meal.stations:
                for offering in station.offerings:
                    names[offering.id] = offering.name
                    tags[offering.id] = list(offering.tags)
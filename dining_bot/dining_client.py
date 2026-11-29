from datetime import date, timedelta

import requests

from dining_bot.models import DailyMenu

# URL to v3 of Purdue Dining API used in this project
GRAPHQL_URL = "https://api.hfs.purdue.edu/menus/v3/GraphQL"

# List of dining halls to fetch from; ignores "dining courts" like 1bowl since those aren't targeted by this app
DINING_COURTS = ("Earhart", "Ford", "Hillenbrand", "Wiley", "Windsor")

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

# query string used in each request; joins request for each dining hall for one cumulative daily request
_MENU_QUERY = (
    "query DailyMenus($date: Date!) {\n"
    # joins values from DINING_COURTS variable to make editing easier and ensure in proper format
    + "\n".join(
        f'  {court.lower()}: diningCourtByName(name: "{court}") {{ ...MenuFields }}'
        for court in DINING_COURTS
    )
    + "\n}\n"
    + _MENU_FRAGMENT
)

# DiningClient class; creates an object which can fetch and convert data from the API into useable model
class DiningClient:
    # Constructor; accepts timeout (in seconds) of each request and Session object (creates one if none provided)
    def __init__(self, timeout: float = 10.0, session: requests.Session | None = None):
        self.timeout = timeout
        self.session = session or requests.Session()
        # Every item ID seen so far -> its name; filled in by get_menu (to be saved as JSON later)
        self.item_names: dict[str, str] = {}

    # Helper method to POST query
    def _post_query(self, query: str, variables: dict) -> dict:
        # Build and POST HTTP request
        response = self.session.post(
            GRAPHQL_URL,
            json={"query": query, "variables": variables},
            timeout=self.timeout,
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
        data = self._post_query(_MENU_QUERY, {"date": day.isoformat()})
        return {court: data[court.lower()] for court in DINING_COURTS}

    # Gets the parsed data of one day's menus
    def get_menu(self, day: date) -> DailyMenu:
        menu = _to_model(day, self.get_raw_menu(day))
        _record_item_names(menu, self.item_names)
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

# Adds every offering in a day's menu to the item ID -> name map
def _record_item_names(menu: DailyMenu, names: dict[str, str]) -> None:
    for hall in menu.halls.values():
        for meal in hall.meals:
            for station in meal.stations:
                for offering in station.offerings:
                    names[offering.id] = offering.name
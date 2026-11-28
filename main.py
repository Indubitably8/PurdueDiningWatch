import json
from datetime import date

from dining_bot.dining_client import DiningClient

client = DiningClient()

print(json.dumps(client.get_raw_menu(date.today()), indent=2))
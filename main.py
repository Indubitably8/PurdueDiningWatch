from datetime import date

from dining_bot.dining_client import DiningClient

client = DiningClient()
menu = client.get_menu(date.today())

print(f"Menus for {menu.date}")
for hall in menu.halls.values():
    print(f"\n=== {hall.name} ===")
    for meal in hall.meals:
        hours = f"{meal.start:%I:%M %p} - {meal.end:%I:%M %p}" if meal.start and meal.end else "no hours"
        print(f"  {meal.name} ({meal.status}, {hours})")
        for station in meal.stations:
            print(f"    [{station.name}]")
            for offering in station.offerings:
                calories = offering.nutrition.get("Calories")
                cal_text = f"{calories.label} cal" if calories and calories.label else "? cal"
                tags = ", ".join(offering.tags) or "no tags"
                print(f"      - {offering.name} ({cal_text}; {tags})")

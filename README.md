# Purdue Dining Watch

A bot that reads each day's Purdue dining menus, finds the dining hall where everyone in your group has something they like, and notifies the group through ntfy and email.

## The Problem

Picking a dining hall as a group is harder than it should be. Every person has foods they love, foods they'll tolerate, foods they hate, and sometimes allergies or dietary restrictions. Menus change every day across five dining courts, so finding a hall where *everyone* has something good to eat means someone has to check every menu, every meal, against every person. Purdue Dining Watch automates that: it checks each menu against each person's tastes and restrictions, scores every dining hall, and sends the group one message saying where to go and what's worth getting.

## How It Works

![System diagram](SystemDiagram.png)

1. **`main.py`** is run every 15 minutes by cron. Each group has a **report time** (in 15-minute steps, West Lafayette time). On the first run at or after that time, the group gets that day's report, once per day; a missed run just sends it late. When no report is due, the script stops before contacting the API.
2. **`DiningClient`** sends a single GraphQL request to the Purdue Dining API (v3) for the menus of all five main dining courts on that day, and parses the response into model objects: `DailyMenu` → `DiningHall` → `Meal` → `Station` → `Offering`.
3. **`DataManager`** loads the saved data from JSON files:
   - the bot's settings (`config.json`)
   - every group (`groups/*.json`, listing its usernames) and every user (`users/*.json`, each naming the one group they belong to)
   - every food seen so far (`foods.json`) and its dietary tags (`food_tags.json`)
   - a list of "ignored" foods, such as condiments and minor sides, that shouldn't count as something new to try (`ignored_foods.json`)
4. **The ranker** (`ranker.py`) scores each dining hall for each of the group's meals:
   - Each user's offerings are sorted into **favorites** (3 points), **mehs** (1 point), **hates** (0 points) and **new** items (0.5 points; 0 for picky users). Each category has a cap so a huge menu can't win on volume alone.
   - Items with one of a user's **restriction** tags (for example "Peanuts") are skipped. New items must have every one of the user's **preference** tags (for example "Vegan").
   - A hall is only recommended if **every** member has at least one favorite or meh there. Halls are sorted by the group's total score.
5. **`Notifier`** builds one daily report per group: for each of the group's meals, the best hall with its hours, popular picks and a one-line summary per person. It posts the report to the group's own ntfy topic and emails it through Gmail SMTP (members are in Bcc). Whether each notification was sent is logged to `logs/notifications.log`, and the date of each group's last report is kept in `data/secret/reports_sent.json`.

## Tech Stack

| | |
|---|---|
| **Language** | Python 3 (developed on 3.14) |
| **Libraries** | `requests` (HTTP for the API and ntfy), `argon2-cffi` (password hashing). Standard library: `getpass` (hidden password entry), `smtplib`/`email` (Gmail), `dataclasses` (models), `json`, `logging`, `argparse`, `secrets` |
| **External services** | Purdue Dining API v3 (GraphQL, no key needed), ntfy.sh (push notifications), Gmail SMTP (email) |
| **Data storage** | JSON files in `data/` (foods, ignored foods) and `data/secret/` (config and groups, which are gitignored), plus a plain-text log in `logs/` |
| **Tools** | PyCharm, Git/GitHub. cron is planned for daily runs on a Linux PC |

## Setup

**Requirements:** Python 3.10 or newer, and Git.

1. **Clone the repo and enter it**
   ```bash
   git clone https://github.com/Indubitably8/PurdueDiningWatch.git
   cd PurdueDiningWatch
   ```

2. **Create a virtual environment and install dependencies**
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate        # Windows: .venv\Scripts\activate
   pip install -r requirements.txt
   ```

3. **Create a group.** Group files are private and not in the repo, so make one with the setup script:
   ```bash
   python configure.py
   ```
   Type the name of the group you want (case-insensitive). Existing groups and users are never listed, so you need to know the name; a name that doesn't exist yet can be created after a y/n check. A new group asks for a password, its meals (for example `Lunch, Dinner`) and its daily report time (for example `7:45am` or `18:30`). Then use the menus:
   ```
   Group "Lunch Crew"
     1) Group settings      → name, meals, report time, change password
     2) Pick a user         → sort foods, display name, email, preferences, restrictions, picky, change password
     exit) Save and exit
   ```
   Passwords are typed hidden and stored only as Argon2 hashes:
   - **Group settings, or a new user joining the group:** the group's password (asked once per run).
   - **Editing an existing user:** that user's password.
   - Three wrong tries ends the script without saving. A group or user with no password yet is asked to set one.

   **Sort foods** goes through every known food that user hasn't sorted yet:
   ```
   [1/352] Fried Rice  (id 923de590)
     1) Favorite  2) Meh  3) Hate  |  e) Ignore for everyone  w) Skip  q) Back  m) Menu  exit) Save and exit
   ```
   Foods that go against the user's preferences or restrictions (for example, anything not tagged Vegetarian for a user who prefers Vegetarian) are hated automatically and never asked about. `e` marks something that isn't a real entree or side (like a condiment) so it never counts as "new" for anyone. `q` undoes the previous answer and `m` returns to the user's menu. Changes are **only saved when you type `exit`**; Ctrl+C quits without saving.

   You can also write the files by hand. Each group has a file in `data/secret/groups/` that lists its usernames, and each user has their own file in `data/secret/users/` that names their group. Both sides have to match, and a user can only be in one group. Favorites, mehs and hates are **item IDs**; look up IDs by food name in `data/foods.json`.

   `data/secret/groups/my-group.json`:
   ```json
   {
     "name": "My Group",
     "meals": ["Lunch", "Dinner"],
     "report_time": "08:00",
     "users": ["ada"]
   }
   ```
   `data/secret/users/ada.json`:
   ```json
   {
     "group": "My Group",
     "username": "ada",
     "display_name": "Ada",
     "favorites": ["76759e78-e23e-4e43-b077-e7e03dfafb0f", "923de590-b346-44f9-962d-dbec39f26ab5"],
     "mehs": ["fe840b88-8888-4e79-ab2e-814dd9e7a45f"],
     "hates": [],
     "preferences": [],
     "restrictions": ["Peanuts"],
     "picky": false,
     "email": null
   }
   ```
   (Those IDs are Margherita Pizza, Fried Rice and Salad Bar.) Leave out `ntfy_code`. On the first run the bot gives the group a random code and saves it to the group's file. Also leave out `password_hash`; `configure.py` asks for a password the first time the group or user is used.

4. **(Optional) Turn on email.** The first run creates `data/secret/config.json` with default settings. Put a Gmail address and a Gmail app password in `gmail_address` and `gmail_app_password`, or set the `GMAIL_ADDRESS` and `GMAIL_APP_PASSWORD` environment variables instead. If these are blank, email is skipped and ntfy still works.

5. **Run it**
   ```bash
   python main.py               # sends reports that are due now (what cron runs)
   python main.py --force       # sends every group's report for today right now
   python main.py 2026-11-30    # sends every group's report for that date right now
   python main.py --help
   ```
   `--force` and a date ignore report times and don't count as the day's scheduled report.

6. **Get the notification.** Subscribe to the group's topic, `PurdueDiningWatch-<ntfy_code>` (the code is in the group's file), in the ntfy app, or open `https://ntfy.sh/PurdueDiningWatch-<ntfy_code>` in a browser.

7. **Schedule it (Linux PC).** Run `crontab -e` and add this line to run the bot every 15 minutes:
   ```
   */15 * * * * cd /path/to/PurdueDiningWatch && .venv/bin/python main.py >> logs/cron.log 2>&1
   ```
   Report times are read as the PC's local time, so set the PC to West Lafayette's (Eastern) time.

### Example

**Input:** the group "Test Group" (3 users, meal: Lunch) and the date `2026-11-30`. The user John has these lists:
- **favorites:** Margherita Pizza, Fried Rice
- **mehs:** Salad Bar, Kettle Potato Chips
- **hates:** Kiwi

```bash
python main.py 2026-11-30
```

**Console output:**
```
===== Test Group: Lunch on 2026-11-30 (2 of 5 halls work for everyone) =====

#1 Earhart: 27.0 points
  John    12.0 pts | favs: ['Fried Rice', 'Margherita Pizza'] | mehs: ['Salad Bar'] | hates: ['Kiwi'] | new: 25
  Gavin    5.0 pts | favs: ['Chinese Spicy Pork with Rice Noodles'] | mehs: ['Mini Spring Rolls', 'Margherita Pizza'] | hates: [] | new: 25
  Grace   10.0 pts | favs: ['Vegetarian Burger'] | mehs: ['Fried Rice', 'Salad Bar'] | hates: [] | new: 18

#2 Ford: 18.0 points
  John     6.0 pts | favs: [] | mehs: ['Kettle Potato Chips'] | hates: [] | new: 37
  Gavin    4.0 pts | favs: ['Chinese Spicy Pork with Rice Noodles'] | mehs: ['Mini Spring Rolls'] | hates: [] | new: 36
  Grace    8.0 pts | favs: ['Vegetarian Burger'] | mehs: [] | hates: [] | new: 28

Test Group: ntfy: sent | email: sent (3 recipients)
```

**Notification sent to ntfy and email:**
```
Dining report — Mon, Nov 30

LUNCH · Earhart · 11:00 AM – 2:00 PM · 27.0 pts

Popular picks:
• Fried Rice (2/3)
• Margherita Pizza (2/3)
• Salad Bar (2/3)

For each person:
• John: loves Fried Rice, Margherita Pizza; fine with Salad Bar; 25 new to try
• Gavin: loves Chinese Spicy Pork with Rice Noodles; fine with Mini Spring Rolls, Margherita Pizza
• Grace: loves Vegetarian Burger; fine with Fried Rice, Salad Bar; 18 new to try

Note: A dining court supervisor can provide allergen information for menu offerings not posted in the app.
```

**Log line (`logs/notifications.log`):**
```
2026-11-30 10:00:03 INFO day=2026-11-30 group="Test Group" Lunch=Earhart | ntfy: sent | email: sent (3 recipients)
```

## Roadmap

- [x] Set up the project structure and PyCharm environment
- [x] Build `DiningClient` to fetch menus from the Purdue Dining API (moved from v2 to the GraphQL v3 API)
- [x] Parse menus into models (`DailyMenu`, `DiningHall`, `Meal`, `Station`, `Offering`, `NutritionFact`)
- [x] `User` model with favorites, mehs, hates, preferences, restrictions and a picky flag
- [x] Ranking system: per-user scoring with caps, group scoring, popular items, and only recommending halls everyone can eat at
- [x] ntfy notifications with formatted messages
- [x] Email notifications through Gmail SMTP
- [x] Save food names, ignored foods, config and groups as JSON (`DataManager`)
- [x] Settings moved into a config file with defaults and environment-variable fallbacks
- [x] Multiple groups, each with its own meals and ntfy topic
- [x] Command-line date argument (defaults to today)
- [x] Notification logging
- [x] `configure.py` setup script for creating groups/users and sorting foods
- [x] Group and user passwords (Argon2 hashes) in `configure.py`
- [x] Edit every group and user setting from `configure.py` menus
- [x] Per-group daily report time, with one combined report per day
- [ ] Retry failed network requests
- [ ] Web UI for entering preferences
- [ ] Login system for the web UI
- [ ] Deploy to the Linux PC with a cron job every 15 minutes
- [ ] Testing and polish

## Demo

[Video walkthrough](https://www.youtube.com/watch?v=udcrTHV37TA)
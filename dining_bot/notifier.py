import smtplib
from datetime import date, datetime
from email.message import EmailMessage

import requests

from dining_bot.data_manager import Config
from dining_bot.models import Group, Offering
from dining_bot.ranker import Ranking, UserRanking


# Notifier class; sends dining recommendations to the group via ntfy and email
class Notifier:
    # Constructor; ntfy topic, Gmail address + app password, servers, and display limits all come from config.
    # A blank ntfy topic skips ntfy; a blank Gmail address/password skips email.
    def __init__(self, config: Config, session: requests.Session | None = None):
        self.config = config
        self.session = session or requests.Session()

    # Sends the best dining hall for a meal on a given day (rankings = rank_meal output, best first) to the ntfy topic and to every user in the group with an email
    def notify(self, day: date, meal_name: str, group: Group, rankings: list[Ranking]) -> None:
        day_text = f"{day:%a}, {day:%b} {day.day}"

        if rankings:
            best = rankings[0]
            title = f"{meal_name} on {day_text} — {best.hall.name}"
            message = _format_ranking(best, self.config)
            tags = ["fork_and_knife"]
        else:
            # Warning message in case nobody can agree
            title = f"{meal_name} on {day_text}"
            message = "No dining hall has something everyone likes for this meal."
            tags = ["warning"]

        if group.ntfy_topic:
            self._post_ntfy(group.ntfy_topic, title, message, tags)
        # Collect every user's email, skipping users without one
        recipients: list[str] = []
        for user in group.users:
            email = user.email
            if email:
                recipients.append(email)
        self._send_email(recipients, title, message)

    # Helper method to POST one message to an ntfy topic
    def _post_ntfy(self, topic: str, title: str, message: str, tags: list[str] | None = None) -> None:
        # JSON body (instead of headers) so non-ASCII text like "—" and food names work
        response = self.session.post(
            self.config.ntfy_server,
            json={"topic": topic, "title": title, "message": message, "tags": tags or []},
            timeout=self.config.request_timeout,
        )
        response.raise_for_status()

    # Helper method to email one message through Gmail (does nothing without recipients or credentials)
    def _send_email(self, to: list[str], subject: str, body: str) -> None:
        address, password = self.config.gmail_address, self.config.gmail_app_password
        if not to or not address or not password:
            return

        msg = EmailMessage()
        msg["From"] = address
        msg["To"] = address  # sent to the bot's own address...
        msg["Bcc"] = ", ".join(to)  # ...with the group in Bcc so they don't see each other's addresses
        msg["Subject"] = subject
        msg.set_content(body)

        config = self.config
        with smtplib.SMTP_SSL(config.smtp_server, config.smtp_port, timeout=config.request_timeout) as server:
            server.login(address, password)
            server.send_message(msg)

# One short line about a user, e.g. "loves Fried Rice; fine with Salad Bar; 12 new to try"
def _summarize_user(user_ranking: UserRanking, limit: int) -> str:
    parts = []
    if user_ranking.favs:
        parts.append(f"loves {_format_items(user_ranking.favs, limit)}")
    if user_ranking.mehs:
        parts.append(f"fine with {_format_items(user_ranking.mehs, limit)}")
    if user_ranking.new and not user_ranking.user.picky:
        parts.append(f"{len(user_ranking.new)} new to try")
    return "; ".join(parts) or "nothing they like"


# Joins food names, trimming long lists to "A, B, C and N more"
def _format_items(items: list[Offering], limit: int) -> str:
    text = ", ".join(offering.name for offering in items[:limit])
    if len(items) > limit:
        text += f" and {len(items) - limit} more"
    return text


# Formats a time like "11:00 AM" (no leading zero)
def _format_time(value: datetime) -> str:
    return value.strftime("%I:%M %p").lstrip("0")

# Converts a Ranking into the notification's message body
def _format_ranking(ranking: Ranking, config: Config) -> str:
    # Header line: hall, hours (if known), score
    header = [ranking.hall.name]
    meal = ranking.meal
    if meal and meal.start and meal.end:
        header.append(f"{_format_time(meal.start)} – {_format_time(meal.end)}")
    header.append(f"{ranking.score():.1f} pts")
    lines = [" · ".join(header)]

    # Items a lot of the group likes, with how many people like each
    group_size = len(ranking.user_rankings)
    popular = ranking.widely_liked()[:config.max_items_shown]
    if popular:
        lines += ["", "Popular picks:"]
        lines += [f"• {offering.name} ({count}/{group_size})" for offering, count in popular]

    # A short summary line for each person
    lines += ["", "For each person:"]
    for username, user_ranking in ranking.user_rankings.items():
        lines.append(f"• {username}: {_summarize_user(user_ranking, config.summary_items_shown)}")

    # Dining hall's note at the bottom, if it has one
    if ranking.hall.notes:
        lines += ["", f"Note: {ranking.hall.notes}"]

    return "\n".join(lines)

import logging
import smtplib
from datetime import date, datetime
from email.message import EmailMessage
from pathlib import Path

import requests

from dining_bot.data_manager import LOGS_DIR, Config
from dining_bot.models import Group, Offering
from dining_bot.ranker import Ranking, UserRanking


# Notifier class; sends dining recommendations to the group via ntfy and email
class Notifier:
    # Constructor; ntfy topic, Gmail address + app password, servers, and display limits all come from config.
    # A blank ntfy topic skips ntfy; a blank Gmail address/password skips email.
    # Every notify() result is logged to logs_dir/notifications.log
    def __init__(self, config: Config, session: requests.Session | None = None, logs_dir: Path = LOGS_DIR):
        self.config = config
        self.session = session or requests.Session()
        self.log_path = logs_dir / "notifications.log"
        self._log = _file_logger("dining_bot.notifications", self.log_path)

    # Sends a group's daily report: the best dining hall for each of its meals on the given day, as one message to
    # the group's ntfy topic and to every user in the group with an email.
    # rankings_by_meal = {meal name: rank_meal output (best first)}.
    # Returns each channel's result, e.g. {"ntfy": "sent", "email": "failed: <error>"}; one channel failing doesn't
    # stop the other. The results are also logged (as ERROR if anything failed).
    def notify_report(self, day: date, group: Group, rankings_by_meal: dict[str, list[Ranking]]) -> dict[str, str]:
        title = f"Dining report — {day:%a}, {day:%b} {day.day}"
        message = _format_report(rankings_by_meal, self.config)
        any_hall = any(rankings_by_meal.values())
        tags = ["fork_and_knife"] if any_hall else ["warning"]

        results = {"ntfy": "skipped", "email": "skipped"}

        if group.ntfy_topic:
            try:
                self._post_ntfy(group.ntfy_topic, title, message, tags)
                results["ntfy"] = "sent"
            except Exception as error:
                results["ntfy"] = f"failed: {error}"

        # Collect every user's email, skipping users without one
        recipients: list[str] = []
        for user in group.users:
            email = user.email
            if email:
                recipients.append(email)
        try:
            if self._send_email(recipients, title, message):
                results["email"] = f"sent ({len(recipients)} recipients)"
        except Exception as error:
            results["email"] = f"failed: {error}"

        halls = " ".join(f"{meal.replace(' ', '_')}={rankings[0].hall.name if rankings else 'none'}"
                         for meal, rankings in rankings_by_meal.items())
        line = " ".join(part for part in (f"day={day}", f"group=\"{group.name}\"", halls) if part)
        line += f" | ntfy: {results['ntfy']} | email: {results['email']}"
        failed = any(result.startswith("failed") for result in results.values())
        self._log.log(logging.ERROR if failed else logging.INFO, line)
        return results

    # Helper method to POST one message to an ntfy topic
    def _post_ntfy(self, topic: str, title: str, message: str, tags: list[str] | None = None) -> None:
        # JSON body (instead of headers) so non-ASCII text like "—" and food names work
        response = self.session.post(
            self.config.ntfy_server,
            json={"topic": topic, "title": title, "message": message, "tags": tags or []},
            timeout=self.config.request_timeout,
        )
        response.raise_for_status()

    # Helper method to email one message through Gmail; returns False (and sends nothing) without recipients or credentials
    def _send_email(self, to: list[str], subject: str, body: str) -> bool:
        address, password = self.config.gmail_address, self.config.gmail_app_password
        if not to or not address or not password:
            return False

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
        return True

# Helper method to get a logger that appends to the given file (handler only added once, even with multiple Notifiers)
def _file_logger(name: str, path: Path) -> logging.Logger:
    logger = logging.getLogger(name)
    if not logger.handlers:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(path, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    return logger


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
    for user_ranking in ranking.user_rankings.values():
        lines.append(f"• {user_ranking.user.display_name}: {_summarize_user(user_ranking, config.summary_items_shown)}")

    return "\n".join(lines)


# Converts a whole day's rankings ({meal name: rankings, best first}) into the daily report's message body:
# one section per meal, then each different dining hall note once at the bottom
def _format_report(rankings_by_meal: dict[str, list[Ranking]], config: Config) -> str:
    sections: list[str] = []
    notes: list[str] = []
    for meal_name, rankings in rankings_by_meal.items():
        if rankings:
            best = rankings[0]
            sections.append(f"{meal_name.upper()} · {_format_ranking(best, config)}")
            if best.hall.notes and best.hall.notes not in notes:
                notes.append(best.hall.notes)
        else:
            sections.append(f"{meal_name.upper()} · No dining hall has something everyone likes.")
    if not sections:
        sections.append("This group has no meals set up yet.")
    body = "\n\n".join(sections)
    if notes:
        body += "\n\n" + "\n".join(f"Note: {note}" for note in notes)
    return body

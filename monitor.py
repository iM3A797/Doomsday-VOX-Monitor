#!/usr/bin/env python3
"""VOX Cinemas ticket monitor: Avengers: Doomsday (Infinity Vision),
City Centre Alexandria, 2 Jan 2027. Alerts your phone when tickets drop, repeating
on every check until stopped. Also alerts once when VOX adds earlier days, and sends a
daily update of the days on sale so far.

Same detection as the old Spider-Man script: the cinema+movie+date filtered
showtimes page lists /booking/0032-NNNNNN links only once that date is on sale.
VOX rejects non-browser TLS, so pages are fetched with curl_cffi impersonating Chrome.

Usage:
    python monitor.py                  # loop forever (every CHECK_INTERVAL_SECONDS)
    python monitor.py --once           # single check (GitHub Actions)
    python monitor.py --test-notify    # send the alarm once, marked TEST
    python monitor.py --stop-alarm     # silence the tickets-live alarm
    python monitor.py --rearm-alarm    # undo --stop-alarm
    python monitor.py --digest-now     # send the daily update right away
    python monitor.py --digest-preview # print the daily update without sending it
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import smtplib
import sys
import time
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


load_dotenv(ROOT / ".env")


def env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


BASE = "https://egy.voxcinemas.com"
CINEMA_SLUG = env("CINEMA_SLUG", "city-centre-alexandria")
CINEMA_CODE = env("CINEMA_CODE", "0032")
CINEMA_NAME = env("CINEMA_NAME", "City Centre Alexandria")
# Infinity Vision is listed by VOX as its own "movie" with its own slug.
MOVIE_SLUG = env("MOVIE_SLUG", "avengers-doomsday-infinity-vision")
MOVIE_NAME = env("MOVIE_NAME", "Avengers: Doomsday (Infinity Vision)")
# The regular version, watched as an early warning that the date is opening up.
EARLY_SLUG = env("EARLY_WARNING_SLUG", "avengers-doomsday")
TARGET_DATE = datetime.strptime(env("TARGET_DATE", "2027-01-02"), "%Y-%m-%d").date()
INTERVAL = int(env("CHECK_INTERVAL_SECONDS", "60"))
TZ = ZoneInfo("Africa/Cairo")
DIGEST_HOUR = int(env("DIGEST_HOUR", "22"))  # Cairo time
STATE_FILE = Path(env("STATE_FILE", str(ROOT / "state.json")))

DAY = f"{TARGET_DATE:%a %d %b %Y}"
LABEL = f"{MOVIE_NAME} @ {CINEMA_NAME} on {DAY}"


def showtimes_url(slug: str, day: date) -> str:
    return f"{BASE}/showtimes?c={CINEMA_SLUG}&m={slug}&d={day:%Y%m%d}"


POLL_URL = showtimes_url(MOVIE_SLUG, TARGET_DATE)
EARLY_URL = showtimes_url(EARLY_SLUG, TARGET_DATE)
BOOKING_RE = re.compile(rf"/booking/{CINEMA_CODE}-\d+")


def log(msg: str) -> None:
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def fetch(url: str) -> str:
    from curl_cffi import requests as cffi  # Chrome TLS fingerprint gets past VOX's bot check

    r = cffi.get(url, impersonate="chrome", timeout=45)
    r.raise_for_status()
    return r.text


def bookings(page: str) -> list[str]:
    return sorted(set(BOOKING_RE.findall(page)))


def on_sale(url: str) -> list[str]:
    """Booking links on a showtimes page. Raises if VOX sent some other page."""
    page = fetch(url)
    found = bookings(page)
    # An error or block page must not pass for "no showtimes": the real page always
    # has the movie filter.
    if not found and 'name="m"' not in page:
        raise RuntimeError(f"not a showtimes page: {url}")
    return found


# ---------------------------------------------------------------- notify ---

def notify(title: str, body: str, url: str, urgent: bool = True,
           priority: int | None = None) -> list[str]:
    """Send on every configured channel. Returns the channels that worked.
    `priority` overrides the ntfy priority (1-5; 5 if urgent, else 3)."""
    import requests

    sent: list[str] = []

    def attempt(name: str, fn) -> None:
        try:
            fn()
            sent.append(name)
        except Exception as e:  # one broken channel must not block the others
            log(f"notify {name} failed: {e}")

    if env("NTFY_TOPIC"):
        def ntfy():
            headers = {"Title": title, "Priority": str(priority or (5 if urgent else 3)),
                       "Tags": "rotating_light,movie_camera" if urgent else "calendar",
                       "Click": url,
                       "Actions": f"view, {'Book now' if urgent else 'Open VOX'}, {url}"}
            if env("NTFY_EMAIL"):
                headers["Email"] = env("NTFY_EMAIL")
            requests.post(f"{env('NTFY_SERVER', 'https://ntfy.sh')}/{env('NTFY_TOPIC')}",
                          data=body.encode(), headers=headers, timeout=15).raise_for_status()
        attempt("ntfy", ntfy)

    if env("TELEGRAM_BOT_TOKEN") and env("TELEGRAM_CHAT_ID"):
        attempt("telegram", lambda: requests.post(
            f"https://api.telegram.org/bot{env('TELEGRAM_BOT_TOKEN')}/sendMessage",
            json={"chat_id": env("TELEGRAM_CHAT_ID"), "text": f"{title}\n\n{body}\n{url}"},
            timeout=15).raise_for_status())

    if env("PUSHOVER_TOKEN") and env("PUSHOVER_USER"):
        def pushover():
            data = {"token": env("PUSHOVER_TOKEN"), "user": env("PUSHOVER_USER"),
                    "title": title, "message": body, "url": url, "url_title": "Book now",
                    "priority": 2 if urgent else 0, "sound": "siren"}
            if urgent:  # emergency priority: repeats every 60s until acknowledged
                data.update(retry=60, expire=3600)
            requests.post("https://api.pushover.net/1/messages.json", data=data,
                          timeout=15).raise_for_status()
        attempt("pushover", pushover)

    if env("DISCORD_WEBHOOK_URL"):
        attempt("discord", lambda: requests.post(
            env("DISCORD_WEBHOOK_URL"), json={"content": f"@everyone **{title}**\n{body}\n{url}"},
            timeout=15).raise_for_status())

    if env("CALLMEBOT_PHONE") and env("CALLMEBOT_APIKEY"):  # free WhatsApp messages
        attempt("whatsapp", lambda: requests.get(
            "https://api.callmebot.com/whatsapp.php",
            params={"phone": env("CALLMEBOT_PHONE"), "apikey": env("CALLMEBOT_APIKEY"),
                    "text": f"{title}\n{body}\n{url}"}, timeout=30).raise_for_status())

    sid, tok, frm, to = (env(k) for k in ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN",
                                          "TWILIO_FROM", "TWILIO_TO"))
    if sid and tok and frm and to:
        api = f"https://api.twilio.com/2010-04-01/Accounts/{sid}"
        attempt("sms", lambda: requests.post(
            f"{api}/Messages.json", auth=(sid, tok), timeout=15,
            data={"From": frm, "To": to, "Body": f"{title}: {url}"}).raise_for_status())
        if urgent and env("TWILIO_CALL", "1") == "1":
            say = "Avengers Doomsday Infinity Vision tickets are on sale. " * 3
            attempt("call", lambda: requests.post(
                f"{api}/Calls.json", auth=(sid, tok), timeout=15,
                data={"From": frm, "To": to,
                      "Twiml": f"<Response><Say>{say}</Say></Response>"}).raise_for_status())

    if env("SMTP_HOST") and env("EMAIL_TO"):
        def email():
            msg = EmailMessage()
            msg["Subject"], msg["To"] = title, env("EMAIL_TO")
            msg["From"] = env("SMTP_USER") or env("EMAIL_TO")
            msg.set_content(f"{body}\n\n{url}")
            with smtplib.SMTP(env("SMTP_HOST"), int(env("SMTP_PORT", "587")), timeout=30) as s:
                s.starttls()
                if env("SMTP_USER"):
                    s.login(env("SMTP_USER"), env("SMTP_PASSWORD"))
                s.send_message(msg)
        attempt("email", email)

    log(f"notified via: {', '.join(sent)}" if sent
        else "WARNING: no notification channel succeeded (none configured?)")
    return sent


# ---------------------------------------------------------------- main -----

def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2))


# Alert texts are kept short enough for an iPhone lock screen: about 28 characters
# of title and 4 lines of LINE characters.
LINE = 44


def shows(found: list[str]) -> str:
    return f"{len(found)} show{'s' if len(found) != 1 else ''}"


def short(d: date) -> str:
    return f"{d:%a} {d.day} {d:%b}"


def alarm(found: list[str], test: bool = False) -> list[str]:
    title = f"{TARGET_DATE.day} {TARGET_DATE:%b} TICKETS LIVE!".upper()
    last = "TEST ONLY: these are not real tickets" if test else "Repeats until you stop it"
    return notify(f"TEST: {title}" if test else title,
                  f"Doomsday Infinity Vision: {shows(found)}\n{CINEMA_NAME}, {short(TARGET_DATE)}\n"
                  f"Tap to book NOW\n{last}", POLL_URL, urgent=True)


def check(state: dict) -> None:
    """One check of the target date; mutates state. Alerts every time until stopped."""
    if state.get("stopped"):
        log("alarm was stopped; not checking the target date")
        return
    try:
        found = on_sale(POLL_URL)
        early = [] if found or state.get("early_alerted") else on_sale(EARLY_URL)
    except Exception as e:
        state["errors"] = state.get("errors", 0) + 1
        log(f"fetch error #{state['errors']}: {e!r}")
        if state.get("alarm"):  # VOX not answering must not silence a running alarm
            alarm(state["alarm"])
        if state["errors"] == 10:
            notify("VOX monitor: checks failing",
                   f"10 failed checks in a row. Last error: {e!r}", POLL_URL, urgent=False)
        return
    state["errors"] = 0

    if found:
        state["alarm"] = found
        log(f"*** AVAILABLE! {len(found)} showtime(s): {found}")
        alarm(found)
        return
    if state.pop("alarm", None):
        log("showtimes are no longer listed; alarm paused until they return")

    if early:
        state["early_alerted"] = True
        log(f"early warning: {len(early)} regular showtime(s) for {DAY}")
        notify(f"{TARGET_DATE.day} {TARGET_DATE:%b}: regular only so far",
               f"Regular Doomsday: {shows(early)}\n{CINEMA_NAME}, {short(TARGET_DATE)}\n"
               "Infinity Vision: not on sale yet", EARLY_URL, urgent=True)

    log(f"not yet: {LABEL}")


# ---------------------------------------------------------- daily update ---

VERSIONS = {"Infinity": MOVIE_SLUG, "Regular": EARLY_SLUG}


def listed_days(slug: str) -> list[str]:
    """ISO days in the movie's date menu, up to the target date. One page load."""
    url = f"{BASE}/showtimes?c={CINEMA_SLUG}&m={slug}"
    page = html.unescape(fetch(url))
    if 'name="m"' not in page:
        raise RuntimeError(f"not a showtimes page: {url}")
    menu = re.search(r'<nav\s+class="date-filter".*?</nav>', page, re.S)
    days = set(re.findall(r"[?&]d=(\d{8})", menu.group())) if menu else set()
    # The day being shown is plain text in the menu, without a link.
    shown = re.search(r'name="d"\s+value="(\d{8})"', page)
    if shown and bookings(page):
        days.add(shown.group(1))
    iso = sorted(datetime.strptime(d, "%Y%m%d").date().isoformat() for d in days)
    return [d for d in iso if d <= TARGET_DATE.isoformat()]


def collect(today: date) -> dict[str, dict[str, list[str]]]:
    """{version: {ISO day: booking links}} for the days on sale from today to the
    target date. Raises on the first page VOX doesn't answer."""
    days = [today + timedelta(n) for n in range((TARGET_DATE - today).days + 1)]
    return {name: {d.isoformat(): found for d in days if (found := on_sale(showtimes_url(slug, d)))}
            for name, slug in VERSIONS.items()}


def ranges(days: list[str], weekdays: bool = False) -> str:
    """Sorted ISO days, compactly: '23-26, 28 Dec, 1-2 Jan'."""
    def label(d: date) -> str:
        return f"{d:%a} {d.day}" if weekdays else str(d.day)

    runs: list[list[date]] = []
    for d in map(date.fromisoformat, days):
        if runs and d - runs[-1][-1] == timedelta(1) and d.month == runs[-1][-1].month:
            runs[-1].append(d)
        else:
            runs.append([d])
    out = ""
    for i, run in enumerate(runs):
        out += label(run[0]) + (f"-{label(run[-1])}" if len(run) > 1 else "")
        last = i == len(runs) - 1
        if last or runs[i + 1][0].month != run[0].month:
            out += f" {run[0]:%b}"
        out += "" if last else ", "
    return out


def day_line(name: str, days: list[str]) -> str:
    line = f"{name}: {ranges(days, weekdays=True)}"
    return line if len(line) <= LINE else f"{name}: {ranges(days)}"


def clock(t: datetime) -> str:
    return f"{t.hour % 12 or 12}:{t:%M %p}"


def track_days(state: dict, now: datetime) -> None:
    """Record when each day first shows up on VOX, and alert once about new ones."""
    try:
        listed = {name: listed_days(slug) for name, slug in VERSIONS.items()}
    except Exception as e:
        log(f"date menu not read, retrying on the next run: {e!r}")
        return
    known = state.get("added") or {
        name: dict.fromkeys(days, "") for name, days in state.get("digest_days", {}).items()}
    new = {name: [d for d in days if d not in known.get(name, {})] for name, days in listed.items()}
    # The target date has its own alerts.
    news = {name: rest for name, days in new.items()
            if (rest := [d for d in days if d != TARGET_DATE.isoformat()])}
    if known and news:
        log(f"new days: {news}")
        status = "ON SALE" if TARGET_DATE.isoformat() in listed["Infinity"] else "not on sale yet"
        first = next(iter(news))
        body = [day_line(name, days) for name, days in news.items()]
        body += [f"Added around {clock(now)}", f"{short(TARGET_DATE)} Infinity: {status}"]
        if not notify("New Doomsday days added", "\n".join(body),
                      showtimes_url(VERSIONS[first], date.fromisoformat(news[first][0])),
                      urgent=False, priority=4):
            return
    when = now.isoformat(timespec="minutes") if known else ""
    state["added"] = {name: {**known.get(name, {}), **dict.fromkeys(days, when)}
                      for name, days in new.items()}


def digest_body(data: dict, previous: dict | None, added: dict | None = None,
                today: date | None = None) -> str:
    """At most 4 lines of LINE characters, so nothing is cut off on the lock screen."""
    lines = []
    for name, days in data.items():
        line = f"{name}: " + ", ".join(
            f"{short(date.fromisoformat(d))} ({shows(found)})"
            for d, found in days.items())
        if len(line) > LINE:
            line = day_line(name, list(days))
        lines.append(line if days else f"{name}: no days yet")
    target = TARGET_DATE.isoformat()
    status = "ON SALE" if target in data["Infinity"] else "not on sale yet"
    lines.append(f"{short(TARGET_DATE)} Infinity: {status}")
    if previous is not None:
        new = {name: [d for d in days if d not in previous.get(name, [])]
               for name, days in data.items()}
        new = {name: days for name, days in new.items() if days}
        if not new:
            line = "New: nothing since last update"
        elif len(new) == len(data) and len({tuple(days) for days in new.values()}) == 1:
            line = f"New: {ranges(next(iter(new.values())))}"
        else:
            line = "New: " + "; ".join(f"{name} {ranges(days)}" for name, days in new.items())
            if len(line) > LINE:
                line = "New: " + ", ".join(f"{len(days)} {name}" for name, days in new.items()) + " days"
        # If they all came at one known time, say when, as far as it fits.
        times = {(added or {}).get(name, {}).get(d, "") for name, days in new.items() for d in days}
        if len(times) == 1 and (when := times.pop()):
            t = datetime.fromisoformat(when)
            timed = line.replace("New:", f"New {'' if t.date() == today else f'{t:%a} '}{clock(t)}:", 1)
            line = timed if len(timed) <= LINE else line
        lines.append(line)
    return "\n".join(lines)


def send_digest(data: dict, previous: dict | None, added: dict | None = None,
                today: date | None = None) -> bool:
    return bool(notify("Doomsday daily update", digest_body(data, previous, added, today),
                       f"{BASE}/showtimes?c={CINEMA_SLUG}&m={MOVIE_SLUG}", urgent=False, priority=4))


def digest(state: dict, now: datetime) -> None:
    """Send the daily update once per day from DIGEST_HOUR. Until every page has
    answered and the message is out, it stays due and each run starts over."""
    today = now.date()
    if now.hour >= DIGEST_HOUR and state.get("digest_sent") != today.isoformat():
        state["digest_due"] = today.isoformat()
    if not state.get("digest_due"):
        return
    try:
        data = collect(today)
    except Exception as e:
        log(f"daily update postponed to the next run: {e!r}")
        return
    if send_digest(data, state.get("digest_days"), state.get("added"), today):
        state["digest_sent"] = state.pop("digest_due")
        state["digest_days"] = {name: list(days) for name, days in data.items()}


def main() -> int:
    ap = argparse.ArgumentParser(description="VOX ticket monitor")
    ap.add_argument("--once", action="store_true", help="run a single check and exit")
    ap.add_argument("--test-notify", action="store_true", help="send the alarm once, marked TEST")
    ap.add_argument("--stop-alarm", action="store_true", help="silence the tickets-live alarm")
    ap.add_argument("--rearm-alarm", action="store_true", help="undo --stop-alarm")
    ap.add_argument("--digest-now", action="store_true", help="send the daily update and exit")
    ap.add_argument("--digest-preview", action="store_true", help="print the daily update and exit")
    args = ap.parse_args()

    if args.test_notify:
        return 0 if alarm(["example"] * 3, test=True) else 1

    if args.stop_alarm or args.rearm_alarm:
        state = load_state()
        state["stopped"] = args.stop_alarm
        save_state(state)
        log("alarm stopped" if args.stop_alarm else "alarm armed")
        return 0

    if args.digest_now or args.digest_preview:
        data = collect(datetime.now(TZ).date())
        for name, days in data.items():
            for day, found in days.items():
                log(f"{name} {day}: {found}")
        if args.digest_preview:
            for name, slug in VERSIONS.items():
                log(f"{name} date menu: {listed_days(slug)}")
        print(digest_body(data, None))
        return 0 if args.digest_preview or send_digest(data, None) else 1

    log(f"watching {POLL_URL}")
    while True:
        now = datetime.now(TZ)
        if now.date() > TARGET_DATE:
            log(f"{DAY} has passed; nothing left to watch")
            return 0
        state = load_state()
        check(state)
        save_state(state)
        track_days(state, now)
        save_state(state)
        digest(state, now)
        save_state(state)
        if args.once:
            return 0
        time.sleep(INTERVAL)


if __name__ == "__main__":
    sys.exit(main())

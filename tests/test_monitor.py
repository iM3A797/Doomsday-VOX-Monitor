import sys
from datetime import date, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import monitor  # noqa: E402

REAL_NOTIFY = monitor.notify
REAL_LISTED = monitor.listed_days

LIVE = '<a href="/booking/0032-170001">19:30</a> <a href="/booking/0032-170002">22:45</a>'
OTHER_CINEMA = '<a href="/booking/0028-568458">19:30</a>'
EMPTY = '<input type="checkbox" name="m" value="x" /><p>No showtimes</p>'
BLOCK_PAGE = "<h1>Access denied</h1>"


def run(pages, state, n=1):
    sent = []
    monitor.fetch = lambda url: pages[url]
    monitor.notify = lambda title, body, url, urgent=True: sent.append((title, urgent)) or ["ntfy"]
    for _ in range(n):
        monitor.check(state)
    return sent


def test_urls():
    assert monitor.POLL_URL.endswith(
        "/showtimes?c=city-centre-alexandria&m=avengers-doomsday-infinity-vision&d=20270102")


def test_bookings_only_count_this_cinema():
    assert monitor.bookings(LIVE + OTHER_CINEMA) == ["/booking/0032-170001", "/booking/0032-170002"]
    assert monitor.bookings(OTHER_CINEMA) == []


def test_quiet():
    state = {}
    assert run({monitor.POLL_URL: EMPTY, monitor.EARLY_URL: EMPTY}, state, 3) == []


def test_alarm_repeats_until_stopped():
    state = {}
    pages = {monitor.POLL_URL: LIVE, monitor.EARLY_URL: LIVE}
    assert run(pages, state, 20) == [("2 JAN TICKETS LIVE!", True)] * 20
    state["stopped"] = True
    assert run(pages, state, 5) == []


def test_alarm_survives_vox_not_answering_and_pauses_if_delisted():
    state = {}
    pages = {monitor.POLL_URL: LIVE, monitor.EARLY_URL: EMPTY}
    run(pages, state)
    pages[monitor.POLL_URL] = BLOCK_PAGE
    assert len(run(pages, state, 2)) == 2
    pages[monitor.POLL_URL] = EMPTY
    assert run(pages, state, 2) == []
    pages[monitor.POLL_URL] = LIVE
    assert len(run(pages, state, 2)) == 2


def test_stop_alarm_flag_saves_state(tmp_path, monkeypatch):
    monkeypatch.setattr(monitor, "STATE_FILE", tmp_path / "state.json")
    monitor.save_state({"alarm": ["x"], "digest_sent": "2026-12-23"})
    monkeypatch.setattr(sys, "argv", ["monitor.py", "--stop-alarm"])
    assert monitor.main() == 0
    assert monitor.load_state() == {"alarm": ["x"], "digest_sent": "2026-12-23", "stopped": True}
    monkeypatch.setattr(sys, "argv", ["monitor.py", "--rearm-alarm"])
    assert monitor.main() == 0
    assert not monitor.load_state()["stopped"]


def cairo(day, hour, minute=0, month=12, year=2026):
    return datetime(year, month, day, hour, minute, tzinfo=monitor.TZ)


def digests(monkeypatch, live, broken=()):
    """Fake VOX: `live` holds (slug, ISO day) on sale. Returns (sent, fetched)."""
    sent, fetched = [], []

    def fetch(url):
        fetched.append(url)
        for slug, day in broken:
            if url == monitor.showtimes_url(slug, date.fromisoformat(day)):
                raise TimeoutError("hang")
        return LIVE if any(url == monitor.showtimes_url(s, date.fromisoformat(d)) for s, d in live) else EMPTY

    monkeypatch.setattr(monitor, "fetch", fetch)
    monkeypatch.setattr(monitor, "notify",
                        lambda title, body, url, urgent=True, priority=None:
                        sent.append((title, body, urgent, priority)) or ["ntfy"])
    return sent, fetched


IV, REG = monitor.MOVIE_SLUG, monitor.EARLY_SLUG


def test_digest_once_a_day_at_22_cairo(monkeypatch):
    live = [(IV, "2026-12-24"), (REG, "2026-12-23"), (REG, "2026-12-24")]
    sent, fetched = digests(monkeypatch, live)
    state = {}
    monitor.digest(state, cairo(23, 21, 59))
    assert sent == [] and fetched == []
    for minute in (0, 2, 58):
        monitor.digest(state, cairo(23, 22, minute))
    monitor.digest(state, cairo(24, 9))
    assert len(sent) == 1
    assert len(fetched) == 2 * 11  # 23 Dec to 2 Jan inclusive, both versions
    title, body, urgent, priority = sent[0]
    assert title != "2 JAN TICKETS LIVE!" and not urgent and priority == 4
    assert body.startswith("Infinity: Thu 24 Dec (2 shows)\n")
    assert "Regular: Wed 23-Thu 24 Dec\n" in body
    assert "Sat 2 Jan Infinity: not on sale yet" in body

    live.append((IV, "2027-01-02"))
    monitor.digest(state, cairo(24, 22))
    assert len(sent) == 2
    assert "New: Infinity 2 Jan" in sent[1][1]
    assert "Sat 2 Jan Infinity: ON SALE" in sent[1][1]


def test_digest_waits_for_every_page_even_past_midnight(monkeypatch):
    broken = [(REG, "2026-12-30")]
    sent, _ = digests(monkeypatch, [], broken)
    state = {}
    monitor.digest(state, cairo(23, 22))
    monitor.digest(state, cairo(23, 23, 58))
    assert sent == []
    broken.clear()
    monitor.digest(state, cairo(24, 0, 2))
    assert len(sent) == 1
    monitor.digest(state, cairo(24, 12))
    assert len(sent) == 1
    monitor.digest(state, cairo(24, 22))
    assert len(sent) == 2


def test_digest_retried_if_no_channel_worked(monkeypatch):
    digests(monkeypatch, [])
    monkeypatch.setattr(monitor, "notify", lambda *a, **k: [])
    state = {}
    monitor.digest(state, cairo(23, 22))
    assert "digest_sent" not in state and state["digest_due"]


def test_digest_always_fits_the_iphone_notification():
    days = [f"2026-12-{d}" for d in range(23, 32)] + ["2027-01-01", "2027-01-02"]
    subsets = [[d for i, d in enumerate(days) if n >> i & 1] for n in range(2 ** len(days))]
    for i, a in enumerate(subsets):
        for b in (a, subsets[-1 - i], subsets[i * 7 % len(subsets)]):
            data = {"Infinity": {d: ["x"] * 12 for d in a}, "Regular": {d: ["x"] for d in b}}
            added = {name: dict.fromkeys(days, "2026-12-23T22:42+02:00") for name in monitor.VERSIONS}
            for previous in (None, {}, {"Infinity": b, "Regular": a}):
                lines = monitor.digest_body(data, previous, added).split("\n")
                assert len(lines) <= 4 and max(map(len, lines)) <= 44, lines


def test_alerts_fit_the_iphone_notification(monkeypatch):
    sent = []
    monkeypatch.setattr(monitor, "notify", lambda title, body, url, urgent=True: sent.append((title, body, url)))
    pages = {monitor.POLL_URL: EMPTY, monitor.EARLY_URL: LIVE}
    monkeypatch.setattr(monitor, "fetch", lambda url: pages[url])
    monitor.check({})
    monitor.alarm(["x"] * 12)
    monitor.alarm(["x"] * 12, test=True)
    assert sent[2][0].startswith("TEST") and "TEST" not in "".join(sent[1])
    assert sent[1][2] == monitor.POLL_URL
    for title, body, _ in sent:
        assert len(title) <= 28
        assert len(body.split("\n")) <= 4 and max(map(len, body.split("\n"))) <= 44, body


def test_listed_days_reads_the_date_menu(monkeypatch):
    link = '<li> <a href="/showtimes?c&#x3D;city-centre-alexandria&amp;d&#x3D;%s">x</a> </li>'
    page = ('<input type="hidden" class="" name="m" value="avengers-doomsday" />'
            '<input type="hidden" class="" name="d" value="20261223" />'
            '<nav\n  class="date-filter"\n ><ol><li> <span>Today</span> </li>' + link % "20261224"
            + link % "20270102" + link % "20270103" + "</ol></nav>" + link % "20261231")
    monkeypatch.setattr(monitor, "fetch", lambda url: page + LIVE)
    assert monitor.listed_days("x") == ["2026-12-23", "2026-12-24", "2027-01-02"]
    monkeypatch.setattr(monitor, "fetch", lambda url: page)
    assert monitor.listed_days("x") == ["2026-12-24", "2027-01-02"]
    monkeypatch.setattr(monitor, "fetch", lambda url: BLOCK_PAGE)
    with pytest.raises(RuntimeError):
        monitor.listed_days("x")


def tracker(monkeypatch, listed, works=True):
    sent = []
    monkeypatch.setattr(monitor, "listed_days", lambda slug: list(listed[slug]))
    monkeypatch.setattr(monitor, "notify", lambda title, body, url, urgent=True, priority=None:
                        (sent.append((title, body, url, urgent, priority)) or ["ntfy"]) if works else [])
    return sent


def test_new_days_alert_once_with_the_time(monkeypatch):
    listed = {IV: ["2026-12-23"], REG: ["2026-12-23"]}
    sent = tracker(monkeypatch, listed)
    state = {"digest_days": {"Infinity": ["2026-12-23"], "Regular": ["2026-12-23"]}}
    monitor.track_days(state, cairo(23, 19, 40))
    assert sent == []
    for slug in (IV, REG):
        listed[slug] += ["2026-12-24", "2026-12-25"]
    monitor.track_days(state, cairo(23, 19, 42))
    monitor.track_days(state, cairo(23, 19, 44))
    listed[IV].remove("2026-12-24")  # sold out, then back: not new
    monitor.track_days(state, cairo(23, 19, 46))
    listed[IV].append("2026-12-24")
    monitor.track_days(state, cairo(23, 19, 48))
    assert len(sent) == 1
    title, body, url, urgent, priority = sent[0]
    assert title == "New Doomsday days added" and not urgent and priority == 4
    assert body == ("Infinity: Thu 24-Fri 25 Dec\nRegular: Thu 24-Fri 25 Dec\n"
                    "Added around 7:42 PM\nSat 2 Jan Infinity: not on sale yet")
    assert url.endswith("m=avengers-doomsday-infinity-vision&d=20261224")

    data = {name: {d: ["x"] for d in ("2026-12-24", "2026-12-25")} for name in monitor.VERSIONS}
    old = {"Infinity": [], "Regular": []}
    assert "New 7:42 PM: 24-25 Dec" in monitor.digest_body(data, old, state["added"], date(2026, 12, 23))
    assert "New Wed 7:42 PM: 24-25 Dec" in monitor.digest_body(data, old, state["added"], date(2026, 12, 24))


def test_first_run_and_target_date_make_no_new_days_alert(monkeypatch):
    listed = {IV: ["2026-12-24"], REG: ["2026-12-24"]}
    sent = tracker(monkeypatch, listed)
    state = {}
    monitor.track_days(state, cairo(23, 12))
    listed[IV].append("2027-01-02")
    monitor.track_days(state, cairo(24, 12))
    assert sent == [] and state["added"]["Infinity"]["2027-01-02"].startswith("2026-12-24T12:00")


def test_new_days_alert_retried_if_it_was_not_sent_or_vox_failed(monkeypatch):
    listed = {IV: ["2026-12-24", "2026-12-25"], REG: []}
    before = {"added": {"Infinity": {"2026-12-24": ""}, "Regular": {}}}
    state = {"added": dict(before["added"])}
    tracker(monkeypatch, listed, works=False)
    monitor.track_days(state, cairo(24, 12))
    assert state == before
    sent = tracker(monkeypatch, listed)
    monkeypatch.setattr(monitor, "fetch", lambda url: BLOCK_PAGE)
    monkeypatch.setattr(monitor, "listed_days", REAL_LISTED)
    monitor.track_days(state, cairo(24, 12, 2))
    assert state == before and sent == []


def test_ranges():
    assert monitor.ranges(["2026-12-23", "2026-12-24", "2026-12-26", "2026-12-31",
                           "2027-01-01", "2027-01-02"]) == "23-24, 26, 31 Dec, 1-2 Jan"


def test_ntfy_priorities(monkeypatch):
    import requests
    seen = []

    class Ok:
        def raise_for_status(self):
            pass

    monkeypatch.setenv("NTFY_TOPIC", "t")
    monkeypatch.setattr(requests, "post", lambda url, headers, **k: seen.append(headers["Priority"]) or Ok())
    REAL_NOTIFY("a", "b", "u")
    REAL_NOTIFY("a", "b", "u", urgent=False)
    REAL_NOTIFY("a", "b", "u", urgent=False, priority=4)
    assert seen == ["5", "3", "4"]


def test_digest_on_target_day(monkeypatch):
    sent, fetched = digests(monkeypatch, [(IV, "2027-01-02")])
    monitor.digest({}, cairo(2, 22, month=1, year=2027))
    assert len(sent) == 1 and len(fetched) == 2


def test_early_warning_once():
    state = {}
    sent = run({monitor.POLL_URL: EMPTY, monitor.EARLY_URL: LIVE}, state, 3)
    assert len(sent) == 1 and sent[0][0] == "2 Jan: regular only so far"


def test_errors_warn_once_at_10():
    state = {}
    def boom(url):
        raise TimeoutError("hang")
    sent = []
    monitor.fetch = boom
    monitor.notify = lambda title, body, url, urgent=True: sent.append(title) or []
    for _ in range(15):
        monitor.check(state)
    assert sent == ["VOX monitor: checks failing"]

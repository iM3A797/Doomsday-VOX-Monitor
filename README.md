# Doomsday VOX Monitor

Watches VOX Cinemas Egypt for **Avengers: Doomsday (Infinity Vision)** at
**City Centre Alexandria** on **2 Jan 2027**, and alerts your phone when tickets drop.
It runs in the cloud on GitHub Actions, so your laptop can be off.

## How it works

Every 5 minutes GitHub runs `monitor.py`, which fetches:

```
https://egy.voxcinemas.com/showtimes?c=city-centre-alexandria&m=avengers-doomsday-infinity-vision&d=20270102
```

VOX lists Infinity Vision as its own movie (`avengers-doomsday-infinity-vision`).
That page has `/booking/0032-…` links (0032 = City Centre Alexandria) only once
that date is on sale. VOX hangs on non-browser requests, so pages are fetched with
`curl_cffi` impersonating Chrome, the same trick as the old Spider-Man script.

| Signal | Alert |
|---|---|
| Infinity Vision booking links for 2 Jan appear | **URGENT**, repeated on every run (about every 2 minutes) until stopped |
| Regular Doomsday becomes bookable for 2 Jan | **URGENT**, once (early warning) |
| 10 checks fail in a row | normal priority, once |
| VOX adds earlier days (within about 2 minutes) | high priority, once: the new days and the time |
| Every day at 10 PM Cairo time | high priority: the days on sale from today to 2 Jan, for both versions |

The daily update goes out only when VOX has answered for every day. If a page fails,
the next run starts over, and the update is sent as soon as all of them answer.
Everything stops by itself after 2 Jan.

**To stop the urgent alarm:** Actions → VOX ticket monitor → Run workflow → *stop-alarm*.
Daily updates continue. If GitHub shows that run as cancelled (another check replaced it in
the queue), run it again.

## Setup

See the step-by-step guide in the conversation, or in short:

1. Make the repo **public** (Settings → General → Danger Zone). Private repos get only
   2,000 free Actions minutes a month, which runs out in about a week at this pace.
   Secrets stay private either way.
2. Install the **ntfy** app and subscribe to a long random topic name.
3. In the repo, go to **Settings → Secrets and variables → Actions → New repository secret**
   and add `NTFY_TOPIC` (plus any other channels, listed in `.env.example`).
4. Go to **Actions → VOX ticket monitor → Run workflow**, choose *test-notify*,
   and run it. Your phone should buzz.
5. Done. It runs every 5 minutes by itself.

To watch a different date, add a repository **variable** (not a secret) `TARGET_DATE`, e.g. `2027-01-03`.
To re-arm after stopping the alarm, run the *rearm-alarm* action.

## Backup trigger (cron-job.org)

GitHub's own schedule can start late or skip runs, so a free external timer also
starts the workflow every 2 minutes through the GitHub API:

- **Token:** a fine-grained personal access token limited to this repo, with
  *Actions: Read and write* permission.
- **cron-job.org job:** `POST https://api.github.com/repos/BooSayLeen/Doomsday-VOX-Monitor/actions/workflows/monitor.yml/dispatches`
  with headers `Authorization: Bearer <token>`, `Accept: application/vnd.github+json`,
  and body `{"ref":"claude/fervent-darwin-5pv8zh"}`. GitHub answers `204` on success.

If both triggers fire together, the workflow's concurrency group runs them one after the other.

## Run locally

```bash
pip install -r requirements.txt
cp .env.example .env    # fill in at least one channel
python monitor.py --test-notify
python monitor.py
```

## Tests

```bash
pip install pytest && python -m pytest -q
```

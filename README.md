# monitor-bot

Sends a **daily Telegram report at 11:00 AM IST** for search criteria you keep in a **Google Sheet**.
Runs free on GitHub Actions: no server, no paid API.

## What it checks

Each row of the sheet is one check:

| column | required | meaning |
|---|---|---|
| `name` | yes | Label shown in the Telegram report |
| `type` | no | `website` (scan a page for keywords) or `news` (Google News search, last 24 h). Defaults to `website` if a URL is given, otherwise `news` |
| `url` | website rows | Page to scan |
| `keywords` | news rows | Separate with `,` or `;`. A website row with no keywords alerts whenever the page changes |
| `active` | no | `no` pauses the row; blank = active |

Start from [`examples/criteria-sheet-template.csv`](examples/criteria-sheet-template.csv)
(Google Sheets: File → Import → Upload).

The bot remembers what it already reported, so each day's message shows **only new** matches.
Rows that fail (site down, bad row) are listed in the report instead of stopping it.

## One-time setup

1. **Sheet**: Share → General access → *Anyone with the link* → *Viewer*. Copy the link.
2. **Telegram bot**: message `@BotFather` → `/newbot` → copy the token. Send any message to your new bot
   (or add it to your group), then open `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy `chat.id`.
3. **GitHub secrets** (repo → Settings → Secrets and variables → Actions → New repository secret):
   - `CRITERIA_SHEET_URL` – the sheet link from step 1
   - `TELEGRAM_BOT_TOKEN` – token from step 2
   - `TELEGRAM_CHAT_ID` – chat id from step 2
4. **Actions tab**: enable workflows (forks start with them off), open *Daily Monitor (Telegram)* → *Run workflow* to get a test report now.

After that it runs every day at 05:30 UTC (11:00 AM IST). GitHub can start scheduled runs a few minutes late.
Edit the sheet any time; the next run picks up the changes.

## Run locally

```bash
pip install -r requirements-daily.txt
python -m pytest
CRITERIA_SHEET_URL=... TELEGRAM_BOT_TOKEN=... TELEGRAM_CHAT_ID=... python daily_monitor.py
```

## Legacy

The original 2020 COVID-19 jobs (`website_checker.py`, `twitter_notifications.py`, `start.py`) are kept
but no longer run automatically: their target sites are offline and Twitter search is now a paid API.

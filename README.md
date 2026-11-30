# monitor-bot

Every day at **11:00 AM IST** it sends one Telegram message with:

1. **Best interest rates**: for each category (FD general, FD senior citizen, ...) every bank ranked
   from best to worst, with the tenure that earns it and any change since yesterday.
2. Optional **keyword alerts** from web pages and Google News.

It runs free on GitHub Actions: no server, no paid API.

## Banks covered (criteria.csv)

| Bank | Source page | Status (probed 30 Nov 2026) |
|---|---|---|
| SBI, HDFC, ICICI, PNB, Canara, Union, IDFC First | official rate page (HTML table) | read OK |
| Axis | official rate PDF linked from its rate page | read OK |
| Federal Bank | official rate page | read OK, but its bot protection blocks some runs: the report then says so |
| South Indian Bank, Bank of Baroda, Kotak | not added: bot protection / JavaScript-only page / no rate table | — |

**Charges watch:** a `website` row tracks federal.bank.in/rates-and-charges and lists any new "w.e.f. / with effect from" charge document in the daily message (first run lists the current ones once). Then check the Charges Assistant data in Banking-Private-Projects.

Rates come from public **card rates for retail deposits below ₹3 crore**. Always confirm a rate on the bank's
page before quoting it to a customer.

## Changing what it checks

Edit `criteria.csv`, or put the same columns in a Google Sheet and add its link as the
`CRITERIA_SHEET_URL` secret (sheet shared *Anyone with the link: Viewer*). An empty sheet falls back to `criteria.csv`.

| column | used for | meaning |
|---|---|---|
| `name` | all | Bank or label |
| `type` | all | `rate`, `website` or `news` |
| `url` | rate, website | Page to read |
| `category` | rate | e.g. `FD - General`, `FD - Senior Citizen`, `Home loan` |
| `table` | rate | Words found in the right table (`;` separated, `-word` excludes) |
| `column` | rate | Words in the rate column header (`#2` = second matching column) |
| `better` | rate | `high` (deposits) or `low` (loans: lowest ranked first) |
| `follow` | rate | Words in a link to open instead (e.g. a PDF of rates) |
| `keywords` | website, news | `,` or `;` separated |
| `active` | all | `no` pauses the row |

## One-time setup

1. Send any message to your Telegram bot (the bot uses that chat).
2. Repo → Settings → Secrets and variables → Actions → New repository secret: `TELEGRAM_BOT_TOKEN`.
3. Actions → *Daily Monitor (Telegram)* → *Run workflow* for a report now. After that it runs daily at
   05:30 UTC (11:00 AM IST); GitHub may start it a few minutes late.

## Run locally

```bash
pip install -r requirements-daily.txt
python -m pytest
CRITERIA_SHEET_URL=... TELEGRAM_BOT_TOKEN=... TELEGRAM_CHAT_ID=... python daily_monitor.py
```

## Legacy

The original 2020 COVID-19 jobs (`website_checker.py`, `twitter_notifications.py`, `start.py`) are kept
but no longer run automatically: their target sites are offline and Twitter search is now a paid API.

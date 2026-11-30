"""Daily Monitor Bot.

Every morning: compares interest rates across banks (best rate per category),
checks web pages / Google News for keywords, and sends one Telegram report.

Criteria come from a Google Sheet (link-shared, read as CSV). If the sheet is
empty or not configured, the built-in criteria.csv in this repo is used.

Columns (header row, case-insensitive; only `name` is mandatory):
    name      bank or label shown in the report
    type      rate | website | news
    url       page to read (rate and website rows)
    category  rate rows: e.g. "FD - General", "FD - Senior Citizen", "Home loan"
    table     rate rows: words that identify the table on the page ("; " separated,
              prefix a word with - to exclude tables containing it)
    column    rate rows: words in the rate column's header (same syntax; "#2" = 2nd match)
    better    rate rows: high (deposits, default) or low (loans)
    follow    rate rows: words in a link (e.g. a PDF) to open instead of the page itself
    keywords  website/news rows, comma or semicolon separated
    active    "no" pauses the row

Environment:
    TELEGRAM_BOT_TOKEN   required
    CRITERIA_SHEET_URL   optional Google Sheet link (blank = criteria.csv)
    TELEGRAM_CHAT_ID     optional (blank = the chat that last messaged the bot, remembered)
    STATE_FILE           optional, default state/seen.json
"""

from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import parse_qs, quote_plus, urlparse

IST = timezone(timedelta(hours=5, minutes=30))
MAX_SNIPPET = 200
MAX_SEEN = 500
MAX_ITEMS_PER_ROW = 8
TELEGRAM_LIMIT = 4000
USER_AGENT = "Mozilla/5.0 (compatible; MonitorBot/2.0)"
INACTIVE = {"no", "n", "false", "0", "off", "pause", "paused"}


# ---------------------------------------------------------------- data types

@dataclass
class Criterion:
    name: str
    type: str
    url: str
    keywords: list[str]
    category: str = ""
    table: str = ""
    column: str = ""
    better: str = "high"
    follow: str = ""


@dataclass
class RateResult:
    bank: str
    category: str
    url: str
    rate: float | None = None
    label: str = ""
    previous: float | None = None
    error: str = ""
    better: str = "high"


@dataclass
class BestRate:
    rate: float
    label: str


class RateError(Exception):
    pass


@dataclass
class Item:
    text: str
    link: str = ""


@dataclass
class Result:
    name: str
    type: str
    url: str
    new_items: list[Item] = field(default_factory=list)
    seen_count: int = 0
    note: str = ""
    error: str = ""

    @property
    def has_news(self) -> bool:
        return bool(self.new_items) or self.note == "Page content changed"


# ---------------------------------------------------------------- sheet

_SHEET_RE = re.compile(r"docs\.google\.com/spreadsheets/d/([A-Za-z0-9_-]+)")


def sheet_csv_url(link: str) -> str:
    """Turn a Google Sheet share link / ID into a CSV export URL."""
    link = (link or "").strip()
    if not link:
        raise ValueError("CRITERIA_SHEET_URL is empty")
    if "/pub" in link and "output=csv" in link:
        return link  # File > Share > Publish to web (CSV)
    m = _SHEET_RE.search(link)
    if m and m.group(1) != "e":
        parsed = urlparse(link)
        gid = parse_qs(parsed.query).get("gid", [None])[0]
        if gid is None:
            fm = re.search(r"gid=(\d+)", parsed.fragment)
            gid = fm.group(1) if fm else None
        url = f"https://docs.google.com/spreadsheets/d/{m.group(1)}/export?format=csv"
        return url + (f"&gid={gid}" if gid else "")
    if re.fullmatch(r"[A-Za-z0-9_-]{20,}", link):
        return f"https://docs.google.com/spreadsheets/d/{link}/export?format=csv"
    return link


def _split_keywords(raw: str) -> list[str]:
    return [k.strip() for k in re.split(r"[;,\n]", raw or "") if k.strip()]


def parse_criteria(csv_text: str) -> tuple[list[Criterion], list[str]]:
    reader = csv.DictReader(io.StringIO(csv_text.lstrip("﻿")))
    if not reader.fieldnames or "name" not in [h.strip().lower() for h in reader.fieldnames if h]:
        raise ValueError("Sheet must have a header row with at least a 'name' column")
    criteria, problems = [], []
    for row_no, raw in enumerate(reader, start=2):
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items() if k}
        name = row.get("name", "")
        if not any(row.values()):
            continue
        if not name:
            problems.append(f"Row {row_no}: missing name, skipped")
            continue
        if row.get("active", "").lower() in INACTIVE:
            continue
        url = row.get("url", "")
        kind = row.get("type", "").lower() or ("website" if url else "news")
        keywords = _split_keywords(row.get("keywords", ""))
        if kind not in ("website", "news", "rate"):
            problems.append(f"Row {row_no} ({name}): unknown type '{kind}', use website, news or rate")
            continue
        if kind == "rate":
            if not url:
                problems.append(f"Row {row_no} ({name}): rate row needs a URL")
                continue
            criteria.append(Criterion(
                name=name, type="rate", url=url, keywords=keywords,
                category=row.get("category", "") or "Rate",
                table=row.get("table", ""), column=row.get("column", ""),
                better="low" if row.get("better", "").lower().startswith(("low", "min")) else "high",
                follow=row.get("follow", "")))
            continue
        if kind == "website" and not url:
            problems.append(f"Row {row_no} ({name}): website row needs a URL")
            continue
        if kind == "news" and not keywords:
            problems.append(f"Row {row_no} ({name}): news row needs keywords")
            continue
        criteria.append(Criterion(name=name, type=kind, url=url, keywords=keywords))
    return criteria, problems


# ---------------------------------------------------------------- state

def load_state(path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(path, state: dict) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")


def remember(state: dict, key: str, fingerprint: str) -> None:
    seen = state.setdefault(key, [])
    if fingerprint not in seen:
        seen.append(fingerprint)
    del seen[:-MAX_SEEN]


def _fp(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def _key(c: Criterion) -> str:
    return f"{c.type}|{c.name}|{c.url}"


# ---------------------------------------------------------------- fetching

def http_get(url: str) -> str:
    import requests

    r = requests.get(url, timeout=30, headers={"User-Agent": USER_AGENT})
    if r.status_code >= 400:
        raise RuntimeError(f"HTTP {r.status_code}")
    r.encoding = r.encoding or r.apparent_encoding
    if "docs.google.com" in url and "text/html" in r.headers.get("Content-Type", ""):
        raise RuntimeError("Google returned a sign-in page. Set the sheet to 'Anyone with the link: Viewer'")
    return r.text


def short_error(e: Exception) -> str:
    """One readable line for the Telegram report."""
    try:
        import requests

        if isinstance(e, requests.exceptions.Timeout):
            return "timed out"
        if isinstance(e, requests.exceptions.ConnectionError):
            return "could not connect to site"
    except ImportError:  # pragma: no cover
        pass
    msg = str(e) or e.__class__.__name__
    return msg if len(msg) <= 160 else msg[:157] + "..."


# ---------------------------------------------------------------- website

def _visible_lines(page_html: str) -> list[str]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(page_html, "html.parser")
    for tag in soup(["script", "style", "noscript", "template"]):
        tag.decompose()
    lines = (re.sub(r"\s+", " ", ln).strip() for ln in soup.get_text("\n").splitlines())
    return [ln for ln in lines if ln]


def _snippet(line: str, keyword: str) -> str:
    if len(line) <= MAX_SNIPPET:
        return line
    pos = line.lower().find(keyword.lower())
    start = max(0, pos - MAX_SNIPPET // 3)
    end = start + MAX_SNIPPET
    return ("…" if start else "") + line[start:end].strip() + ("…" if end < len(line) else "")


def find_keyword_lines(page_html: str, keywords: list[str]) -> list[tuple[str, str]]:
    hits, done = [], set()
    for line in _visible_lines(page_html):
        low = line.lower()
        for kw in keywords:
            if kw.lower() in low and line not in done:
                done.add(line)
                hits.append((kw, _snippet(line, kw)))
                break
    return hits


def check_website(c: Criterion, state: dict, fetch=http_get) -> Result:
    res = Result(name=c.name, type=c.type, url=c.url)
    try:
        page = fetch(c.url)
    except Exception as e:  # noqa: BLE001 - one bad site must not stop the report
        res.error = short_error(e)
        return res
    key = _key(c)
    if not c.keywords:
        digest = _fp("\n".join(_visible_lines(page)))
        previous = state.get(key)
        res.note = ("First check, now tracking changes" if not previous
                    else "No change" if previous[-1] == digest else "Page content changed")
        state[key] = [digest]
        return res
    seen = set(state.get(key, []))
    for kw, line in find_keyword_lines(page, c.keywords):
        fp = _fp(line)
        if fp in seen:
            res.seen_count += 1
        else:
            res.new_items.append(Item(text=line))
            remember(state, key, fp)
    return res


# ---------------------------------------------------------------- news

def news_search_url(keywords: list[str]) -> str:
    terms = [f'"{k}"' if " " in k else k for k in keywords]
    q = " OR ".join(terms) + " when:1d"
    return f"https://news.google.com/rss/search?q={quote_plus(q)}&hl=en-IN&gl=IN&ceid=IN:en"


def _clean(text: str) -> str:
    text = re.sub(r"<[^>]+>", "", html.unescape(text or ""))
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def check_news(c: Criterion, state: dict, fetch=http_get, now: datetime | None = None) -> Result:
    now = now or datetime.now(timezone.utc)
    res = Result(name=c.name, type=c.type, url="")
    try:
        root = ET.fromstring(fetch(news_search_url(c.keywords)))
    except Exception as e:  # noqa: BLE001
        res.error = short_error(e)
        return res
    key = _key(c)
    seen = set(state.get(key, []))
    for node in root.iter("item"):
        link = (node.findtext("link") or "").strip()
        title_node = node.find("title")
        title = _clean("".join(title_node.itertext()) if title_node is not None else "")
        source = _clean(node.findtext("source") or "")
        try:
            published = parsedate_to_datetime(node.findtext("pubDate") or "")
            if published.tzinfo is None:
                published = published.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            published = now
        if now - published > timedelta(hours=26) or not (link or title):
            continue
        fp = _fp(link or title)
        if fp in seen:
            res.seen_count += 1
            continue
        if source and not title.endswith(source):
            title = f"{title} — {source}"
        res.new_items.append(Item(text=title, link=link))
        remember(state, key, fp)
        seen.add(fp)
    return res


# ---------------------------------------------------------------- interest rates

_RATE_RE = re.compile(r"(\d{1,2}\.\d{1,3})\s*%?|(\d{1,2})\s*%")
BOT_MARKERS = ("captcha", "you are a bot", "enable javascript and cookies", "just a moment...",
               "access denied", "request unsuccessful. incapsula")


def parse_rate(text: str) -> float | None:
    """A cell that is exactly a plausible interest rate, e.g. '6.25%' or '7.1'."""
    m = _RATE_RE.fullmatch((text or "").strip())
    if not m:
        return None
    value = float(m.group(1) or m.group(2))
    return value if 0.5 <= value <= 20 else None


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("–", "-").replace("—", "-")).strip().lower()


def _terms(spec: str) -> tuple[list[str], list[str]]:
    pos, neg = [], []
    for t in re.split(r"[;\n]", spec or ""):
        t = _norm(t)
        if t.startswith("-") and len(t) > 1:
            neg.append(t[1:].strip())
        elif t:
            pos.append(t)
    return pos, neg


def _matches(text: str, spec: str) -> bool:
    pos, neg = _terms(spec)
    text = _norm(text)
    return all(p in text for p in pos) and not any(n in text for n in neg)


def html_tables(page_html: str) -> list[list[list[str]]]:
    """Every <table> as a rectangular grid, with rowspan/colspan cells repeated."""
    from bs4 import BeautifulSoup

    grids = []
    for table in BeautifulSoup(page_html, "html.parser").find_all("table"):
        grid, carry = [], {}  # carry: col -> [rows_left, text]
        for tr in table.find_all("tr"):
            row, col = [], 0
            cells = tr.find_all(["td", "th"], recursive=False) or tr.find_all(["td", "th"])
            queue = list(cells)
            while queue or any(c >= col for c in carry):
                if col in carry:
                    left, text = carry[col]
                    row.append(text)
                    carry[col][0] -= 1
                    if carry[col][0] <= 0:
                        del carry[col]
                    col += 1
                    continue
                if not queue:
                    if any(c > col for c in carry):
                        row.append("")
                        col += 1
                        continue
                    break
                cell = queue.pop(0)
                text = re.sub(r"\s+", " ", cell.get_text(" ", strip=True))
                span = max(1, int(cell.get("colspan", 1) or 1)) if str(cell.get("colspan", "1")).isdigit() else 1
                rspan = int(cell.get("rowspan", 1)) if str(cell.get("rowspan", "1")).isdigit() else 1
                for _ in range(span):
                    if rspan > 1:
                        carry[col] = [rspan - 1, text]
                    row.append(text)
                    col += 1
            if row:
                grid.append(row)
        if grid:
            width = max(len(r) for r in grid)
            grids.append([r + [""] * (width - len(r)) for r in grid])
    return grids


def _clean_label(text: str) -> str:
    return re.sub(r"[\s#*$@^]+$", "", text).strip()


def best_rate(tables: list[list[list[str]]], c: Criterion) -> BestRate:
    candidates = [g for g in tables if _matches(" ".join(" ".join(r) for r in g), c.table)]
    if not candidates:
        raise RateError(f"No table matching '{c.table}' on the page")
    for grid in candidates:
        data_rows = [i for i, r in enumerate(grid) if any(parse_rate(x) is not None for x in r)]
        if not data_rows:
            continue
        # Full-width banner rows (same text in every cell) describe the table, not a column.
        head = [r for r in grid[:data_rows[0]] if len(set(r)) > 1]
        width = len(grid[0])
        if c.column.strip():
            ordinal = re.search(r"#(\d+)", c.column)
            spec = re.sub(r"(^|;)\s*#\d+\s*(?=;|$)", r"\1", c.column)
            nth = int(ordinal.group(1)) - 1 if ordinal else 0
            has_rates = [j for j in range(width) if any(parse_rate(grid[i][j]) is not None for i in data_rows)]
            cols = [j for j in has_rates if _matches(" ".join(r[j] for r in head), spec)][nth:nth + 1]
            if not cols:
                continue
        else:
            cols = list(range(width))
        found = []
        for i in data_rows:
            row = grid[i]
            label = next((_clean_label(x) for x in row if x and parse_rate(x) is None
                          and "%" not in x and not re.fullmatch(r"\d+\.?", x.strip())), "")
            for j in cols:
                v = parse_rate(row[j])
                if v is not None:
                    found.append((v, label))
        if not found:
            continue
        pick = (min if c.better == "low" else max)(v for v, _ in found)
        labels = list(dict.fromkeys(lbl for v, lbl in found if v == pick and lbl))
        return BestRate(rate=pick, label=", ".join(labels[:3]))
    raise RateError(f"No column matching '{c.column}' with rates in tables matching '{c.table}'")


def http_get_bytes(url: str) -> bytes:
    import requests

    r = requests.get(url, timeout=60, headers={"User-Agent": USER_AGENT})
    if r.status_code >= 400:
        raise RuntimeError(f"HTTP {r.status_code}")
    return r.content


def pdf_tables(url: str) -> list[list[list[str]]]:
    import pdfplumber

    grids = []
    with pdfplumber.open(io.BytesIO(http_get_bytes(url))) as pdf:
        for page in pdf.pages:
            for table in page.extract_tables():
                grid = []
                for raw in table:
                    row, last = [], ""
                    for cell in raw:
                        last = re.sub(r"\s+", " ", cell).strip() if cell is not None else last
                        row.append(last)
                    grid.append(row)
                if grid:
                    width = max(len(r) for r in grid)
                    grids.append([r + [""] * (width - len(r)) for r in grid])
    return grids


def _find_link(page_html: str, base: str, spec: str) -> str:
    from urllib.parse import urljoin

    from bs4 import BeautifulSoup

    for a in BeautifulSoup(page_html, "html.parser").find_all("a", href=True):
        if _matches(a["href"] + " " + a.get_text(" ", strip=True), spec):
            return urljoin(base, a["href"])
    raise RateError(f"No link matching '{spec}' on the page")


def check_rate(c: Criterion, state: dict, fetch=http_get, fetch_pdf_tables=pdf_tables) -> RateResult:
    res = RateResult(bank=c.name, category=c.category, url=c.url, better=c.better)
    try:
        page = fetch(c.url)
        if c.follow:
            link = _find_link(page, c.url, c.follow)
            res.url = link
            tables = fetch_pdf_tables(link) if ".pdf" in link.lower() else html_tables(fetch(link))
        else:
            tables = html_tables(page)
        if not tables and any(m in page.lower() for m in BOT_MARKERS):
            raise RateError("site blocks automated access")
        best = best_rate(tables, c)
    except RateError as e:
        res.error = str(e)
        return res
    except Exception as e:  # noqa: BLE001
        res.error = short_error(e)
        return res
    key = f"rate|{c.name}|{c.category}|{c.url}"
    if state.get(key):
        try:
            res.previous = float(state[key][-1])
        except ValueError:
            pass
    state[key] = [f"{best.rate:g}"]
    res.rate, res.label = best.rate, best.label
    return res


def build_rate_section(rates: list[RateResult]) -> str:
    e = html.escape
    out = ["<b>🏦 Best interest rates</b>"]
    categories = list(dict.fromkeys(r.category for r in rates))
    for cat in categories:
        rows = [r for r in rates if r.category == cat and r.rate is not None]
        if not rows:
            continue
        low = rows[0].better == "low"
        rows.sort(key=lambda r: r.rate, reverse=not low)
        out.append("")
        out.append(f"<b>{e(cat)}</b>" + (" (lowest first)" if low else ""))
        for n, r in enumerate(rows, 1):
            rank = "🥇" if n == 1 else f"{n}."
            line = f"{rank} {e(r.bank)} {r.rate:.2f}%"
            if r.label:
                line += f" ({e(r.label)})"
            if r.previous is not None and abs(r.previous - r.rate) > 1e-9:
                arrow = "▲" if r.rate > r.previous else "▼"
                line += f" {arrow} {r.previous:.2f} → {r.rate:.2f}"
            out.append(line)
    errors = [r for r in rates if r.error]
    if errors:
        out.append("")
        out.append("⚠️ <b>Could not read</b>")
        for bank, err in dict.fromkeys((r.bank, r.error) for r in errors):
            out.append(f"• {e(bank)}: {e(err)}")
    return "\n".join(out)


# ---------------------------------------------------------------- report

def build_report(results: list[Result], problems: list[str], when: datetime | None = None,
                 rates: list[RateResult] | None = None) -> str:
    when = when or datetime.now(IST)
    e = html.escape
    hits = sum(1 for r in results if r.has_news)
    out = [f"<b>📊 Monitor Bot · {when:%d %b %Y, %I:%M %p} IST</b>", ""]
    if rates:
        out += [build_rate_section(rates), ""]
    if results:
        out += [f"{len(results)} checks · {hits} with new results", ""]
    for r in results:
        icon = "📰" if r.type == "news" else "🌐"
        head = f"{icon} <b>{e(r.name)}</b>"
        if r.url:
            head += f"\n{e(r.url)}"
        out.append(head)
        if r.error:
            out.append(f"⚠️ Could not check: {e(r.error)}")
        elif r.new_items:
            for it in r.new_items[:MAX_ITEMS_PER_ROW]:
                line = f"• {e(it.text)}"
                if it.link:
                    line += f'\n  <a href="{e(it.link, quote=True)}">Open</a>'
                out.append(line)
            extra = len(r.new_items) - MAX_ITEMS_PER_ROW
            if extra > 0:
                out.append(f"… and {extra} more")
        elif r.note:
            out.append(e(r.note))
        else:
            out.append(f"No new results ({r.seen_count} seen earlier)" if r.seen_count else "No results")
        out.append("")
    if problems:
        out.append("<b>⚠️ Sheet issues</b>")
        out.extend(f"• {e(p)}" for p in problems)
    return "\n".join(out).strip()


def split_message(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]:
    parts, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:  # pathological single line
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(line[:limit])
            line = line[limit:]
        candidate = f"{cur}\n{line}" if cur else line
        if len(candidate) > limit:
            parts.append(cur)
            cur = line
        else:
            cur = candidate
    if cur or not parts:
        parts.append(cur)
    return parts


def send_telegram(token: str, chat_id: str, text: str, post=None) -> None:
    if post is None:
        import requests
        post = requests.post
    for chunk in split_message(text):
        r = post(f"https://api.telegram.org/bot{token}/sendMessage",
                 data={"chat_id": chat_id, "text": chunk, "parse_mode": "HTML",
                       "disable_web_page_preview": "true"},
                 timeout=30)
        if not r.ok:
            raise RuntimeError(f"Telegram API error {r.status_code}: {r.text[:300]}")


# ---------------------------------------------------------------- main

DEFAULT_CRITERIA = Path(__file__).with_name("criteria.csv")


def telegram_updates(token: str) -> dict:
    import requests

    r = requests.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=30)
    if not r.ok:
        raise RuntimeError(f"Telegram API error {r.status_code}")
    return r.json()


def resolve_chat_id(chat_id: str, token: str, state: dict, get_updates=telegram_updates) -> str:
    """Use the configured chat id, else the one remembered, else the latest chat that messaged the bot."""
    if chat_id:
        return chat_id
    if state.get("telegram_chat_id"):
        return state["telegram_chat_id"][-1]
    chats = [u.get(k, {}).get("chat", {}).get("id")
             for u in get_updates(token).get("result", [])
             for k in ("message", "channel_post", "my_chat_member")]
    chats = [c for c in chats if c is not None]
    if not chats:
        raise SystemExit("No Telegram chat found: send any message to your bot, then run again "
                         "(or set the TELEGRAM_CHAT_ID secret).")
    state["telegram_chat_id"] = [str(chats[-1])]
    return str(chats[-1])


def run(sheet_link, token, chat_id, state_file, fetch=http_get, send=send_telegram, now=None,
        default_criteria=DEFAULT_CRITERIA, get_updates=telegram_updates):
    now = now or datetime.now(timezone.utc)
    cache, raw_fetch = {}, fetch

    def fetch(url):  # several rows often read the same page: fetch it once per run
        if url not in cache:
            cache[url] = raw_fetch(url)
        return cache[url]

    state = load_state(state_file)
    chat_id = resolve_chat_id(chat_id, token, state, get_updates=get_updates)
    save_state(state_file, state)
    source = "sheet"
    try:
        csv_text = fetch(sheet_csv_url(sheet_link)) if (sheet_link or "").strip() else ""
        if not csv_text.strip():
            source = "built-in list (sheet empty or not set)"
            csv_text = Path(default_criteria).read_text(encoding="utf-8")
        criteria, problems = parse_criteria(csv_text)
    except Exception as e:  # noqa: BLE001
        send(token, chat_id, f"⚠️ Monitor Bot could not read the criteria sheet: {html.escape(short_error(e))}")
        raise SystemExit(f"Could not read criteria sheet: {e}")
    print(f"Criteria source: {source}, {len(criteria)} rows")
    results, rates = [], []
    for c in criteria:
        if c.type == "rate":
            rr = check_rate(c, state, fetch=fetch)
            print(f"[rate] {c.name} / {c.category}: {rr.rate} {rr.label} {rr.error}".rstrip())
            rates.append(rr)
            continue
        r = check_news(c, state, fetch=fetch, now=now) if c.type == "news" else check_website(c, state, fetch=fetch)
        print(f"[{c.type}] {c.name}: {len(r.new_items)} new, {r.seen_count} seen {r.note} {r.error}".rstrip())
        results.append(r)
    report = build_report(results, problems, when=now.astimezone(IST), rates=rates)
    send(token, chat_id, report)
    save_state(state_file, state)
    return report


def main() -> None:
    if not os.environ.get("TELEGRAM_BOT_TOKEN"):
        sys.exit("Missing TELEGRAM_BOT_TOKEN secret")
    run(os.environ.get("CRITERIA_SHEET_URL", ""), os.environ["TELEGRAM_BOT_TOKEN"],
        os.environ.get("TELEGRAM_CHAT_ID", ""), os.environ.get("STATE_FILE", "state/seen.json"))


if __name__ == "__main__":
    main()

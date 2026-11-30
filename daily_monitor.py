"""Daily Monitor Bot.

Reads search criteria from a Google Sheet (or any CSV link), checks each one,
and sends a single daily report to Telegram.

Sheet columns (header row, case-insensitive; only `name` is mandatory):
    name      - label shown in the report
    type      - "website" (scan a page) or "news" (Google News search).
                Optional: defaults to website when a URL is given, else news.
    url       - page to scan (website rows only)
    keywords  - comma or semicolon separated. Website rows with no keywords
                report whenever the page content changes.
    active    - "no"/"n"/"false"/"0" pauses the row. Blank means active.

Environment:
    CRITERIA_SHEET_URL   Google Sheet share link, sheet ID, or CSV URL
    TELEGRAM_BOT_TOKEN   bot token from @BotFather
    TELEGRAM_CHAT_ID     chat / group / channel id to post to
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
        if kind not in ("website", "news"):
            problems.append(f"Row {row_no} ({name}): unknown type '{kind}', use website or news")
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


# ---------------------------------------------------------------- report

def build_report(results: list[Result], problems: list[str], when: datetime | None = None) -> str:
    when = when or datetime.now(IST)
    e = html.escape
    hits = sum(1 for r in results if r.has_news)
    out = [f"<b>📊 Monitor Bot · {when:%d %b %Y, %I:%M %p} IST</b>",
           f"{len(results)} checks · {hits} with new results", ""]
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

def run(sheet_link, token, chat_id, state_file, fetch=http_get, send=send_telegram, now=None):
    now = now or datetime.now(timezone.utc)
    try:
        criteria, problems = parse_criteria(fetch(sheet_csv_url(sheet_link)))
    except Exception as e:  # noqa: BLE001
        send(token, chat_id, f"⚠️ Monitor Bot could not read the criteria sheet: {html.escape(short_error(e))}")
        raise SystemExit(f"Could not read criteria sheet: {e}")
    state = load_state(state_file)
    results = []
    for c in criteria:
        r = check_news(c, state, fetch=fetch, now=now) if c.type == "news" else check_website(c, state, fetch=fetch)
        print(f"[{c.type}] {c.name}: {len(r.new_items)} new, {r.seen_count} seen {r.note} {r.error}".rstrip())
        results.append(r)
    report = build_report(results, problems, when=now.astimezone(IST))
    send(token, chat_id, report)
    save_state(state_file, state)
    return report


def main() -> None:
    missing = [v for v in ("CRITERIA_SHEET_URL", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID") if not os.environ.get(v)]
    if missing:
        sys.exit("Missing environment variables: " + ", ".join(missing))
    run(os.environ["CRITERIA_SHEET_URL"], os.environ["TELEGRAM_BOT_TOKEN"],
        os.environ["TELEGRAM_CHAT_ID"], os.environ.get("STATE_FILE", "state/seen.json"))


if __name__ == "__main__":
    main()

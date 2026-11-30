import json
from datetime import datetime, timedelta, timezone

import pytest

import daily_monitor as dm


# ---------- sheet link -> CSV export URL ----------

@pytest.mark.parametrize(
    "link,expected",
    [
        (
            "https://docs.google.com/spreadsheets/d/ABC123_-x/edit#gid=0",
            "https://docs.google.com/spreadsheets/d/ABC123_-x/export?format=csv&gid=0",
        ),
        (
            "https://docs.google.com/spreadsheets/d/ABC123/edit?usp=sharing",
            "https://docs.google.com/spreadsheets/d/ABC123/export?format=csv",
        ),
        (
            "https://docs.google.com/spreadsheets/d/ABC123/edit?gid=987#gid=987",
            "https://docs.google.com/spreadsheets/d/ABC123/export?format=csv&gid=987",
        ),
        (
            "https://docs.google.com/spreadsheets/d/e/2PACX-1vXYZ/pub?output=csv",
            "https://docs.google.com/spreadsheets/d/e/2PACX-1vXYZ/pub?output=csv",
        ),
        ("https://example.com/criteria.csv", "https://example.com/criteria.csv"),
        ("  ABC123def456ghi789jkl  ", "https://docs.google.com/spreadsheets/d/ABC123def456ghi789jkl/export?format=csv"),
    ],
)
def test_sheet_csv_url(link, expected):
    assert dm.sheet_csv_url(link) == expected


def test_sheet_csv_url_rejects_empty():
    with pytest.raises(ValueError):
        dm.sheet_csv_url("   ")


# ---------- parsing criteria ----------

CSV = """Name,Type,URL,Keywords,Active
RBI press,website,https://rbi.org.in/press,"repo rate; gold loan",yes
Gold news,news,,"gold loan, RBI",
Paused,news,,anything,no
Bad row,website,,foo,yes
,,,,
Site change,website,https://example.com,,Y
"""


def test_parse_criteria_reads_rows_and_skips_inactive_and_blank():
    crit, problems = dm.parse_criteria(CSV)
    names = [c.name for c in crit]
    assert names == ["RBI press", "Gold news", "Site change"]
    assert crit[0].type == "website"
    assert crit[0].keywords == ["repo rate", "gold loan"]
    assert crit[1].type == "news"
    assert crit[1].keywords == ["gold loan", "RBI"]
    assert crit[2].keywords == []
    # website row without URL is reported, not silently dropped
    assert any("Bad row" in p for p in problems)


def test_parse_criteria_defaults_type_from_url_and_header_case():
    csv_text = "name , KEYWORDS,url\nA,x,https://a.com\nB,y,\n"
    crit, problems = dm.parse_criteria(csv_text)
    assert [(c.name, c.type) for c in crit] == [("A", "website"), ("B", "news")]
    assert problems == []


def test_parse_criteria_requires_name_column():
    with pytest.raises(ValueError):
        dm.parse_criteria("foo,bar\n1,2\n")


def test_parse_criteria_news_needs_keywords():
    crit, problems = dm.parse_criteria("name,type,keywords\nEmpty,news,\n")
    assert crit == []
    assert any("Empty" in p for p in problems)


# ---------- website checks ----------

HTML = """
<html><head><script>var repo_rate = 1;</script><style>.gold{}</style></head>
<body><h1>Press Releases</h1>
<p>RBI keeps Repo Rate unchanged at 6.5%</p>
<div>Circular on Gold Loan LTV norms</div>
<p>Unrelated item</p></body></html>
"""


def test_find_keyword_lines_is_case_insensitive_and_ignores_scripts():
    hits = dm.find_keyword_lines(HTML, ["repo rate", "gold loan", "missing"])
    assert hits == [
        ("repo rate", "RBI keeps Repo Rate unchanged at 6.5%"),
        ("gold loan", "Circular on Gold Loan LTV norms"),
    ]


def test_find_keyword_lines_truncates_long_lines_around_match():
    long_html = "<p>" + "a" * 500 + " target word " + "b" * 500 + "</p>"
    [(kw, line)] = dm.find_keyword_lines(long_html, ["target"])
    assert "target" in line
    assert len(line) <= dm.MAX_SNIPPET + 2  # plus ellipses


def test_check_website_reports_only_new_matches():
    c = dm.Criterion(name="RBI", type="website", url="https://x", keywords=["repo rate", "gold loan"])
    state = {}
    r1 = dm.check_website(c, state, fetch=lambda url: HTML)
    assert len(r1.new_items) == 2 and r1.seen_count == 0
    r2 = dm.check_website(c, state, fetch=lambda url: HTML)
    assert r2.new_items == [] and r2.seen_count == 2
    changed = HTML.replace("6.5%", "6.25%")
    r3 = dm.check_website(c, state, fetch=lambda url: changed)
    assert [i.text for i in r3.new_items] == ["RBI keeps Repo Rate unchanged at 6.25%"]


def test_check_website_without_keywords_detects_page_change():
    c = dm.Criterion(name="Site", type="website", url="https://x", keywords=[])
    state = {}
    first = dm.check_website(c, state, fetch=lambda url: HTML)
    assert first.note == "First check, now tracking changes"
    same = dm.check_website(c, state, fetch=lambda url: HTML)
    assert same.note == "No change"
    diff = dm.check_website(c, state, fetch=lambda url: HTML + "<p>new</p>")
    assert diff.note == "Page content changed"
    assert diff.has_news


def test_check_website_fetch_error_is_captured():
    def boom(url):
        raise RuntimeError("timeout")

    c = dm.Criterion(name="Down", type="website", url="https://x", keywords=["a"])
    r = dm.check_website(c, {}, fetch=boom)
    assert r.error and "timeout" in r.error


# ---------- news search ----------

def _rss(items):
    body = "".join(
        f"<item><title>{t}</title><link>{l}</link><pubDate>{d}</pubDate>"
        f"<source url='https://s'>{s}</source></item>"
        for t, l, d, s in items
    )
    return f"<?xml version='1.0'?><rss><channel>{body}</channel></rss>"


def _rfc822(dt):
    return dt.strftime("%a, %d %b %Y %H:%M:%S GMT")


def test_news_url_encodes_keywords_as_or_query():
    url = dm.news_search_url(["gold loan", "RBI"])
    assert url.startswith("https://news.google.com/rss/search?q=")
    assert "%22gold+loan%22+OR+RBI" in url
    assert "when%3A1d" in url
    assert "gl=IN" in url


def test_check_news_keeps_recent_unseen_items():
    now = datetime(2026, 11, 30, 5, 30, tzinfo=timezone.utc)
    rss = _rss([
        ("Fresh <b>&amp; hot</b>", "https://n/1", _rfc822(now - timedelta(hours=2)), "ET"),
        ("Old", "https://n/2", _rfc822(now - timedelta(days=3)), "Mint"),
    ])
    c = dm.Criterion(name="Gold", type="news", url="", keywords=["gold loan"])
    state = {}
    r = dm.check_news(c, state, fetch=lambda url: rss, now=now)
    assert [(i.text, i.link) for i in r.new_items] == [("Fresh & hot — ET", "https://n/1")]
    r2 = dm.check_news(c, state, fetch=lambda url: rss, now=now)
    assert r2.new_items == [] and r2.seen_count == 1


# ---------- state ----------

def test_state_roundtrip_and_missing_file(tmp_path):
    p = tmp_path / "s" / "state.json"
    assert dm.load_state(p) == {}
    dm.save_state(p, {"a": ["1"]})
    assert json.loads(p.read_text()) == {"a": ["1"]}
    p.write_text("not json")
    assert dm.load_state(p) == {}


def test_seen_list_is_capped():
    state = {}
    for i in range(dm.MAX_SEEN + 50):
        dm.remember(state, "k", str(i))
    assert len(state["k"]) == dm.MAX_SEEN
    assert state["k"][-1] == str(dm.MAX_SEEN + 49)


# ---------- report + telegram ----------

def test_build_report_lists_hits_errors_and_escapes_html():
    results = [
        dm.Result(name="A <b>", type="website", url="https://a",
                  new_items=[dm.Item(text="x < y", link="")], seen_count=1),
        dm.Result(name="B", type="news", url="", new_items=[], seen_count=3),
        dm.Result(name="C", type="website", url="https://c", error="HTTP 500"),
    ]
    text = dm.build_report(results, ["Row 5: missing URL"], when=datetime(2026, 11, 30, 11, 0))
    assert "30 Nov 2026" in text
    assert "A &lt;b&gt;" in text and "x &lt; y" in text
    assert "1 with new results" in text
    assert "No new results (3 seen earlier)" in text
    assert "HTTP 500" in text
    assert "Row 5: missing URL" in text


def test_build_report_when_nothing_new():
    text = dm.build_report([dm.Result(name="B", type="news", url="")], [], when=datetime(2026, 11, 30, 11, 0))
    assert "0 with new results" in text


def test_split_message_respects_telegram_limit():
    text = "\n".join(f"line {i} " + "x" * 90 for i in range(200))
    parts = dm.split_message(text, limit=4000)
    assert len(parts) > 1
    assert all(len(p) <= 4000 for p in parts)
    assert "\n".join(parts) == text


def test_send_telegram_posts_each_chunk():
    calls = []

    class Resp:
        ok = True
        status_code = 200
        text = "{}"

    def post(url, data, timeout):
        calls.append((url, data))
        return Resp()

    dm.send_telegram("TOKEN", "123", "hello", post=post)
    assert calls == [(
        "https://api.telegram.org/botTOKEN/sendMessage",
        {"chat_id": "123", "text": "hello", "parse_mode": "HTML", "disable_web_page_preview": "true"},
    )]


def test_send_telegram_raises_on_api_error_without_leaking_token():
    class Resp:
        ok = False
        status_code = 401
        text = '{"description":"Unauthorized"}'

    with pytest.raises(RuntimeError) as e:
        dm.send_telegram("SECRET", "1", "hi", post=lambda *a, **k: Resp())
    assert "401" in str(e.value) and "SECRET" not in str(e.value)


# ---------- end to end ----------

def test_run_end_to_end(tmp_path):
    csv_text = "name,type,url,keywords\nRBI,website,https://rbi,repo rate\nGold,news,,gold loan\n"
    now = datetime(2026, 11, 30, 5, 30, tzinfo=timezone.utc)
    rss = _rss([("Gold loan rules", "https://n/1", _rfc822(now - timedelta(hours=1)), "BS")])

    def fetch(url):
        if url == "https://sheet":
            return csv_text
        if url == "https://rbi":
            return HTML
        return rss

    sent = []
    state_file = tmp_path / "state.json"
    dm.run("https://sheet", "T", "C", state_file, fetch=fetch,
           send=lambda tok, chat, text: sent.append(text), now=now)
    assert len(sent) == 1
    assert "RBI keeps Repo Rate" in sent[0] and "Gold loan rules" in sent[0]
    assert "2 with new results" in sent[0]
    assert state_file.exists()


def test_run_alerts_on_telegram_when_sheet_unreadable(tmp_path):
    sent = []

    def fetch(url):
        raise RuntimeError("HTTP 404")

    with pytest.raises(SystemExit):
        dm.run("https://sheet", "T", "C", tmp_path / "s.json", fetch=fetch,
               send=lambda tok, chat, text: sent.append(text))
    assert sent and "could not read" in sent[0].lower()


def test_errors_are_short_and_readable():
    import requests

    assert dm.short_error(requests.exceptions.ConnectTimeout("x" * 400)) == "timed out"
    assert dm.short_error(requests.exceptions.ConnectionError("x" * 400)) == "could not connect to site"
    assert dm.short_error(RuntimeError("HTTP 503")) == "HTTP 503"
    assert len(dm.short_error(RuntimeError("y" * 1000))) <= 160
    c = dm.Criterion(name="Down", type="website", url="https://x", keywords=["a"])

    def boom(url):
        raise requests.exceptions.ConnectionError("Max retries exceeded " * 20)

    assert dm.check_website(c, {}, fetch=boom).error == "could not connect to site"

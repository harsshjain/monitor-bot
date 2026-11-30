from datetime import datetime

import pytest

import daily_monitor as dm

# Shapes copied from the real bank pages probed on 2026-11-30.
SBI = """<table>
<tr><th>Tenors</th><th>Existing Rates for Public w.e.f. 15/07/2026</th><th>Revised Rates for Public w.e.f.15/12/2026</th>
<th>Existing Rates for Senior Citizen</th><th>Revised Rates for Senior Citizen w.e.f.</th></tr>
<tr><td>7 days to 45 days</td><td>3.05</td><td>3.05</td><td>3.55</td><td>3.55</td></tr>
<tr><td>1 year to less than 2 years</td><td>6.25</td><td>6.10</td><td>6.75</td><td>6.60</td></tr>
<tr><td>2 years to less than 3 years</td><td>6.45</td><td>6.40</td><td>6.95</td><td>6.90</td></tr>
</table>
<table><tr><th>NON-CALLABLE</th><th>Particulars</th><th>General Public</th><th>Senior Citizen</th></tr>
<tr><td>1 Year</td><td>0.15% above Card Rate</td><td>9.40%</td><td>9.90%</td></tr></table>"""

ICICI = """<table>
<tr><th colspan="2">With premature withdrawal facility</th><th>Tenure</th><th colspan="2">Without premature withdrawal facility</th></tr>
<tr><th>General citizen</th><th>Senior citizen</th><th></th><th>General citizen</th><th>Senior citizen</th></tr>
<tr><td>3.5%</td><td>3.5%</td><td>7 to 29 Days</td><td>3.5%</td><td>3.5%</td></tr>
<tr><td>6.6%</td><td>7.1%</td><td>15 months to 2 years</td><td>6.7%</td><td>7.2%</td></tr>
<tr><td>6.5%</td><td>7.0%</td><td>2 years 1 day to 3 years</td><td>6.6%</td><td>7.1%</td></tr>
</table>"""

PNB = """<table><tr><td colspan="5">Domestic TD Rs.3 Cr. To 10 Cr.</td></tr>
<tr><td>Sl. No</td><td>Period</td><td>Revised Rates For Public</td><td>Revised Rates for Senior Citizens</td><td>x</td></tr>
<tr><td>1</td><td>7 days</td><td>8.00</td><td>8.50</td><td>1</td></tr></table>
<table><tr><td colspan="5">Domestic/NRO $ Fixed Deposit Scheme</td></tr>
<tr><td>Sl. No</td><td>Period</td><td>Revised Rates For Public w.e.f. 05.11.2026</td>
<td>*Revised Rates for Senior Citizens w.e.f</td><td>#Revised Rates for Super Senior Citizens</td></tr>
<tr><td>1</td><td>7 to 14 Days</td><td>3.00</td><td>3.50</td><td>3.75</td></tr>
<tr><td>2</td><td>390 days</td><td>6.60</td><td>7.10</td><td>7.40</td></tr>
<tr><td>3</td><td>3 years</td><td>NA</td><td>-</td><td>7.45</td></tr></table>"""

CANARA = """<table>
<tr><td rowspan="3">Sl</td><td rowspan="3">Period</td><td colspan="4">2. TERM DEPOSITS Rate of Interest (%) p.a.</td></tr>
<tr><td colspan="2">Callable</td><td colspan="2">Non Callable (Above Rs.1 Crore)</td></tr>
<tr><td>General Public</td><td>Senior Citizen</td><td>General Public</td><td>Senior Citizen</td></tr>
<tr><td>1</td><td>444 Days</td><td>6.50</td><td>7.00</td><td>6.60</td><td>7.10</td></tr>
<tr><td>2</td><td>1 Year</td><td>6.25</td><td>6.75</td><td>6.85</td><td>7.35</td></tr>
</table>"""


def crit(**kw):
    base = dict(name="Bank", type="rate", url="https://b", keywords=[], category="FD - General",
                table="", column="", better="high", follow="")
    base.update(kw)
    return dm.Criterion(**base)


def test_parse_rate_cell():
    assert dm.parse_rate("6.25%") == 6.25
    assert dm.parse_rate(" 7.1 ") == 7.1
    assert dm.parse_rate("6.50 %") == 6.5
    for junk in ["NA", "-", "", "1", "2026", "0.15% above Card Rate", "Rs. 3 Cr", "07/2026", "45.00"]:
        assert dm.parse_rate(junk) is None, junk


def test_table_grid_expands_colspan_and_rowspan():
    [grid] = dm.html_tables(CANARA)
    assert grid[2][0] == "Sl" and grid[2][1] == "Period"  # rowspan carried down
    assert grid[1][2] == grid[1][3] == "Callable"        # colspan carried across
    assert grid[3][:3] == ["1", "444 Days", "6.50"]


def test_best_rate_sbi_picks_revised_public_column():
    c = crit(table="Revised Rates for Public", column="Revised; Public")
    best = dm.best_rate(dm.html_tables(SBI), c)
    assert (best.rate, best.label) == (6.40, "2 years to less than 3 years")


def test_best_rate_sbi_senior():
    c = crit(table="Revised Rates for Public", column="Revised; Senior")
    assert dm.best_rate(dm.html_tables(SBI), c).rate == 6.90


def test_best_rate_icici_rate_columns_before_tenure_and_negation():
    general = crit(table="premature withdrawal", column="With premature; General")
    senior = crit(table="premature withdrawal", column="With premature; Senior")
    tables = dm.html_tables(ICICI)
    g = dm.best_rate(tables, general)
    assert (g.rate, g.label) == (6.6, "15 months to 2 years")
    assert dm.best_rate(tables, senior).rate == 7.1


def test_best_rate_pnb_skips_bulk_table_serial_numbers_and_super_senior():
    c = crit(table="Domestic/NRO $ Fixed Deposit", column="Rates for Senior Citizens")
    best = dm.best_rate(dm.html_tables(PNB), c)
    assert (best.rate, best.label) == (7.10, "390 days")


def test_best_rate_canara_excludes_non_callable_with_minus():
    c = crit(table="TERM DEPOSITS", column="Callable; General Public; -Non Callable")
    assert dm.best_rate(dm.html_tables(CANARA), c).rate == 6.50


def test_best_rate_low_for_loans_and_ties_listed():
    html = "<table><tr><th>Loan</th><th>Rate</th></tr><tr><td>A</td><td>8.50%</td></tr>" \
           "<tr><td>B</td><td>8.10%</td></tr><tr><td>C</td><td>8.10%</td></tr></table>"
    best = dm.best_rate(dm.html_tables(html), crit(better="low"))
    assert best.rate == 8.10 and best.label == "B, C"


def test_best_rate_errors_are_specific():
    with pytest.raises(dm.RateError, match="No table"):
        dm.best_rate(dm.html_tables(SBI), crit(table="Gold Loan"))
    with pytest.raises(dm.RateError, match="No column"):
        dm.best_rate(dm.html_tables(SBI), crit(table="Tenors", column="Super Senior"))


def test_check_rate_flags_bot_protection_pages():
    c = crit()
    r = dm.check_rate(c, {}, fetch=lambda u: "<html>Radware Captcha Page ... you are a bot</html>")
    assert r.error == "site blocks automated access"


def test_check_rate_tracks_change_since_last_run():
    c = crit(table="Revised Rates for Public", column="Revised; Public")
    state = {}
    first = dm.check_rate(c, state, fetch=lambda u: SBI)
    assert first.rate == 6.40 and first.previous is None
    second = dm.check_rate(c, state, fetch=lambda u: SBI.replace("6.40", "6.55"))
    assert second.rate == 6.55 and second.previous == 6.40


def test_check_rate_follows_pdf_link():
    page = '<a href="/docs/fd-rates-less-than-3-crores-30-nov.pdf">FD rates</a>'
    seen = []

    def fetch(url):
        seen.append(url)
        return page

    def fetch_pdf_tables(url):
        seen.append(url)
        return [[["Period", "General", "Senior"], ["1 year", "6.70%", "7.20%"]]]

    c = crit(url="https://axis.example/rates", follow="less-than-3-crores", column="General")
    r = dm.check_rate(c, {}, fetch=fetch, fetch_pdf_tables=fetch_pdf_tables)
    assert seen == ["https://axis.example/rates", "https://axis.example/docs/fd-rates-less-than-3-crores-30-nov.pdf"]
    assert r.rate == 6.70


def test_parse_criteria_reads_rate_rows():
    csv_text = ("name,type,url,category,table,column,better,follow\n"
                "SBI,rate,https://sbi,FD - General,Revised Rates,Revised; Public,,\n"
                "X,rate,,FD - General,,,,\n")
    crit_list, problems = dm.parse_criteria(csv_text)
    assert crit_list[0].category == "FD - General" and crit_list[0].better == "high"
    assert crit_list[0].column == "Revised; Public"
    assert any("X" in p for p in problems)


def test_rate_report_ranks_banks_per_category_and_shows_changes():
    rs = [
        dm.RateResult(bank="SBI", category="FD - General", url="u", rate=6.40, label="2 years", previous=6.50),
        dm.RateResult(bank="IDFC", category="FD - General", url="u", rate=7.25, label="550 days"),
        dm.RateResult(bank="SBI", category="FD - Senior", url="u", rate=6.90, label="2 years"),
        dm.RateResult(bank="Federal", category="FD - General", url="u", error="site blocks automated access"),
        dm.RateResult(bank="HDFC", category="Home loan", url="u", rate=8.10, label="floating", better="low"),
        dm.RateResult(bank="SBI", category="Home loan", url="u", rate=7.90, label="floating", better="low"),
    ]
    text = dm.build_rate_section(rs)
    g = text.index("FD - General")
    assert text.index("IDFC", g) < text.index("SBI", g)          # highest first
    assert "🥇 IDFC 7.25%" in text
    assert "6.50 → 6.40" in text                                   # change since yesterday
    assert "Federal: site blocks automated access" in text
    h = text.index("Home loan")
    assert text.index("SBI", h) < text.index("HDFC", h)           # lowest first for loans


def test_run_puts_rate_section_first(tmp_path):
    csv_text = ("name,type,url,keywords,category,table,column\n"
                "SBI,rate,https://sbi,,FD - General,Revised Rates for Public,Revised; Public\n")

    def fetch(url):
        return csv_text if url == "https://sheet" else SBI

    sent = []
    dm.run("https://sheet", "T", "C", tmp_path / "s.json", fetch=fetch,
           send=lambda t, c, x: sent.append(x), now=datetime(2026, 11, 30, 5, 30, tzinfo=dm.timezone.utc))
    assert "🥇 SBI 6.40%" in sent[0]
    assert "Best interest rates" in sent[0]


IDFC = """<table>
<tr><td colspan="3">Interest Rates for Domestic / NRO / NRE Note: Senior Citizen rates are not applicable for NRE; General rules apply</td></tr>
<tr><td rowspan="2">Tenure</td><td colspan="2">Rate of Interest (per annum)</td></tr>
<tr><td>General</td><td>Senior Citizen</td></tr>
<tr><td>7 days - 29 days</td><td>3.25%</td><td>3.50%</td></tr>
<tr><td>1 year 1 day - 550 days</td><td>7.25%</td><td>7.75%</td></tr>
</table>"""


def test_full_width_banner_rows_do_not_drive_column_match():
    tables = dm.html_tables(IDFC)
    g = dm.best_rate(tables, crit(table="Domestic / NRO / NRE", column="General"))
    s = dm.best_rate(tables, crit(table="Domestic / NRO / NRE", column="Senior Citizen"))
    assert (g.rate, g.label) == (7.25, "1 year 1 day - 550 days")
    assert s.rate == 7.75


def test_labels_drop_footnote_marks_and_rate_text():
    html = ("<table><tr><th>Period</th><th>Note</th><th>General</th></tr>"
            "<tr><td>6.5% HIGHEST</td><td>555 Days ##</td><td>6.75</td></tr></table>")
    best = dm.best_rate(dm.html_tables(html), crit(column="General"))
    assert best.label == "555 Days"


def test_empty_sheet_falls_back_to_repo_criteria(tmp_path):
    default = tmp_path / "criteria.csv"
    default.write_text("name,type,url,category,table,column\nSBI,rate,https://sbi,FD - General,Revised Rates for Public,Revised; Public\n")
    sent = []
    dm.run("https://sheet", "T", "C", tmp_path / "s.json",
           fetch=lambda u: "" if u.startswith("https://docs") or u == "https://sheet" else SBI,
           send=lambda t, c, x: sent.append(x), default_criteria=default)
    assert "🥇 SBI 6.40%" in sent[0]


def test_no_sheet_configured_uses_repo_criteria(tmp_path):
    default = tmp_path / "criteria.csv"
    default.write_text("name,type,url,category,table,column\nSBI,rate,https://sbi,FD - General,Revised Rates for Public,Revised; Public\n")
    sent = []
    dm.run("", "T", "C", tmp_path / "s.json", fetch=lambda u: SBI,
           send=lambda t, c, x: sent.append(x), default_criteria=default)
    assert "SBI" in sent[0]


def test_chat_id_discovered_from_bot_updates_and_remembered(tmp_path):
    state_file = tmp_path / "s.json"
    updates = {"ok": True, "result": [
        {"message": {"chat": {"id": 111, "type": "private"}}},
        {"message": {"chat": {"id": 222, "type": "private"}}},
    ]}
    calls = []

    def get_updates(token):
        calls.append(token)
        return updates

    assert dm.resolve_chat_id("", "TOK", {}, get_updates=get_updates) == "222"
    state = {}
    dm.resolve_chat_id("", "TOK", state, get_updates=get_updates)
    assert state["telegram_chat_id"] == ["222"]
    # remembered: no second lookup needed
    assert dm.resolve_chat_id("", "TOK", state, get_updates=lambda t: {"ok": True, "result": []}) == "222"
    # explicit secret wins
    assert dm.resolve_chat_id("999", "TOK", state, get_updates=get_updates) == "999"


def test_chat_id_missing_gives_clear_instruction():
    with pytest.raises(SystemExit, match="send any message to your bot"):
        dm.resolve_chat_id("", "TOK", {}, get_updates=lambda t: {"ok": True, "result": []})


def test_column_ordinal_picks_nth_matching_column():
    html = ("<table><tr><th>Period</th><th>Single Deposit Less than 300 Lakhs</th><th>Single Deposit Less than 300 Lakhs</th></tr>"
            "<tr><td>1 year</td><td>6.60%</td><td>7.20%</td></tr></table>")
    t = dm.html_tables(html)
    assert dm.best_rate(t, crit(column="Single Deposit")).rate == 6.60
    assert dm.best_rate(t, crit(column="Single Deposit; #2")).rate == 7.20

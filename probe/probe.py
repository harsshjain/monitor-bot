import daily_monitor as dm
crit, problems = dm.parse_criteria(open("criteria.csv").read())
cache = {}
def fetch(u):
    if u not in cache:
        cache[u] = dm.http_get(u)
    return cache[u]
def esc(s): return s.replace("%", "%25").replace("\n", "%0A")
for c in [x for x in crit if x.name.startswith("Federal")]:
    r = dm.check_rate(c, {}, fetch=fetch)
    msg = f"{r.rate} | {r.label} | err={r.error} | {r.url}"
    if r.error and "automated" not in r.error:
        try:
            tables = dm.pdf_tables(r.url) if r.url.endswith(".pdf") or ".pdf?" in r.url else dm.html_tables(fetch(c.url))
            for g in tables[:4]:
                msg += "\n-- " + str(len(g)) + " rows\n" + "\n".join(" | ".join(x[:30] for x in row) for row in g[:6])
        except Exception as e:
            msg += f"\nprobe err {e}"
    print(f"=== {c.name} / {c.category}\n{msg}\n")
print("::notice title=problems::" + esc(str(problems)))
try:
    for g in dm.html_tables(fetch("https://www.federal.bank.in/deposit-rate"))[:4]:
        print("-- FEDERAL table rows", len(g))
        for row in g:
            print("   " + " | ".join(x[:35] for x in row))
except Exception as e:
    print("federal err", e)

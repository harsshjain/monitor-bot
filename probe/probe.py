import sys, re, io, requests
from bs4 import BeautifulSoup
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"}
PCT = re.compile(r"(?<![\d.])(\d{1,2}\.\d{1,2})\s*%?")
def esc(s): return s.replace("%", "%25").replace("\r", "").replace("\n", "%0A")
start, end = int(sys.argv[1]), int(sys.argv[2])
for line in open("probe/urls.txt").read().split("\n")[start:end]:
    if not line.strip(): continue
    name, url = line.split("|", 1)
    out = []
    try:
        r = requests.get(url, headers=UA, timeout=30)
        ct = r.headers.get("Content-Type", "")
        out.append(f"{r.status_code} {ct} {len(r.content)}B final={r.url}")
        if "pdf" in ct:
            import pdfplumber
            with pdfplumber.open(io.BytesIO(r.content)) as pdf:
                txt = "\n".join((p.extract_text() or "") for p in pdf.pages[:3])
            out.append("PDF text: " + txt[:1200])
        else:
            soup = BeautifulSoup(r.text, "html.parser")
            tables = soup.find_all("table")
            out.append(f"tables={len(tables)} pdf_links={[a['href'] for a in soup.find_all('a', href=True) if '.pdf' in a['href'].lower()][:6]}")
            tables = sorted(tables, key=lambda t: len(t.find_all('tr')), reverse=True)[:3]
            for t in tables:
                rows = t.find_all("tr")
                out.append(f"-- table rows={len(rows)}")
                for tr in rows[:5]:
                    out.append(" | ".join(c.get_text(" ", strip=True)[:40] for c in tr.find_all(["td", "th"]))[:300])
            if not tables:
                for s in soup(["script", "style"]): s.decompose()
                txt = re.sub(r"\s+", " ", soup.get_text(" "))
                i = txt.lower().find("senior")
                out.append("text: " + txt[max(0, i-300):i+500] if i >= 0 else "text: " + txt[:600])
    except Exception as e:
        out.append(f"ERR {type(e).__name__}: {str(e)[:200]}")
    print(f"::notice title={name}::" + esc("\n".join(out))[:6000])

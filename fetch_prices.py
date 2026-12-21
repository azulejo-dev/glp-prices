#!/usr/bin/env python3
"""Daily GLP-1 self-pay price builder for the Zalud price page.

Writes prices.json from two places:
  - NovoCare (Novo Nordisk's own site): Wegovy pill and pen prices, checked automatically every day.
  - manual_prices.json: Lilly medicines (Zepbound pen, Foundayo). Lilly's sites block automatic
    checks, so update that file by hand whenever Lilly changes its prices.

Each NovoCare price is read on its own. If one can't be read (for example, NovoCare rewrites a
sentence), only that price keeps its last good value and the source is marked "stale".
The page never shows a blank or a silently wrong number.

Stdlib only (Python 3.8+). Usage: python fetch_prices.py prices.json manual_prices.json
"""
import html, json, re, sys, urllib.request
from datetime import datetime, timezone
from pathlib import Path

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "prices.json")
MANUAL = Path(sys.argv[2] if len(sys.argv) > 2 else "manual_prices.json")
UA = {"User-Agent": "Mozilla/5.0 (compatible; PriceCheck/1.0)"}

NOVOCARE = "https://www.novocare.com/obesity/products/wegovy/savings-offer.html"
WEGOVY_SAVINGS = "https://www.wegovy.com/coverage-and-savings/wegovy-coverage-options.html"

# Each price has its own pattern, so one change on NovoCare's page doesn't freeze the others.
NOVO_FIELDS = {
    "pill_1_5mg":   (r"\$(\d[\d,]*) for each month of 1\.5 mg", int),
    "pill_4mg":     (r"\$(\d[\d,]*) per month for 4 mg", int),
    "pill_higher":  (r"per month for 4 mg and \$(\d[\d,]*)", int),
    "pen_standard": (r"then \$(\d[\d,]*) per month for Wegovy(?! HD)", int),
    "pen_hd":       (r"\$(\d[\d,]*) per month for Wegovy HD", int),
    "intro_price":  (r"pay \$(\d[\d,]*) for each month of 0\.25 mg & 0\.5 mg", int),
    "intro_fills":  (r"Offer for (\d+) monthly fil\s*ls", int),
    "intro_ends":   (r"monthly fil\s*ls through ([A-Za-z]+ \d{1,2}, \d{4})", str),
}
INTRO_FIELDS = ("intro_price", "intro_fills", "intro_ends")


def page_text(url):
    req = urllib.request.Request(url, headers=UA)
    raw = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "ignore")
    raw = re.sub(r"<script.*?</script>|<style.*?</style>", " ", raw, flags=re.S)
    t = html.unescape(re.sub(r"<[^>]+>", " ", raw))
    return re.sub(r"\s+", " ", t.replace("\u00ae", "")).strip()


def read_novocare(old_raw):
    """Returns (values, problems). Missing values fall back to the last good ones."""
    values, problems = {}, []
    try:
        t = page_text(NOVOCARE)
    except Exception as e:
        return dict(old_raw), [f"could not load page: {str(e)[:150]}"]
    for key, (pattern, kind) in NOVO_FIELDS.items():
        m = re.search(pattern, t)
        if m:
            v = m.group(1)
            values[key] = int(v.replace(",", "")) if kind is int else v
        elif key in INTRO_FIELDS:
            # Intro offers come and go. If it's gone from the page, drop it rather than keep an old one.
            continue
        elif key in old_raw:
            values[key] = old_raw[key]
            problems.append(f"{key}: not found, kept last value")
        else:
            problems.append(f"{key}: not found")
    return values, problems


def wegovy_entries(v, status, checked):
    meds = []
    doses = [d for d in (
        {"dose": "1.5 mg", "usd": v.get("pill_1_5mg")},
        {"dose": "4 mg", "usd": v.get("pill_4mg")},
        {"dose": "higher", "usd": v.get("pill_higher")},
    ) if d["usd"]]
    if doses:
        meds.append({"id": "wegovy_pill", "doses": doses,
                     "from_usd": min(d["usd"] for d in doses),
                     "source": NOVOCARE, "savings": WEGOVY_SAVINGS,
                     "manual": False, "status": status, "checked": checked})
    if v.get("pen_standard"):
        pen = {"id": "wegovy_pen", "price_usd": v["pen_standard"],
               "source": NOVOCARE, "savings": WEGOVY_SAVINGS,
               "manual": False, "status": status, "checked": checked}
        if v.get("pen_hd"):
            pen["hd_usd"] = v["pen_hd"]
        if all(v.get(k) for k in INTRO_FIELDS):
            pen["intro"] = {"usd": v["intro_price"], "fills": v["intro_fills"], "ends": v["intro_ends"]}
        meds.append(pen)
    return meds


def manual_entries():
    data = json.loads(MANUAL.read_text())
    checked = data.get("checked")
    meds = []
    for med in data.get("medications", []):
        doses = [d for d in med.get("doses", []) if isinstance(d.get("usd"), (int, float))]
        if not doses:
            continue
        med = dict(med, doses=doses, from_usd=min(d["usd"] for d in doses),
                   manual=True, status="manual", checked=checked)
        meds.append(med)
    return meds, checked


def main():
    old = json.loads(OUT.read_text()) if OUT.exists() else {}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    prev = old.get("sources", {}).get("novocare", {})

    raw, problems = read_novocare(old.get("novocare_raw", {}))
    status = "stale" if problems else "ok"
    novo = {"status": status, "checked_utc": now,
            "last_ok_utc": now if status == "ok" else prev.get("last_ok_utc")}
    if problems:
        novo["problems"] = problems
        print("WARN novocare: " + "; ".join(problems), file=sys.stderr)

    try:
        lilly, manual_checked = manual_entries()
        manual_status = {"status": "ok", "checked": manual_checked}
    except Exception as e:
        lilly = [m for m in old.get("medications", []) if m.get("manual")]
        manual_status = {"status": "stale", "error": str(e)[:200]}
        print(f"WARN manual_prices.json: {e}", file=sys.stderr)

    out = {
        "last_updated_utc": now,
        "sources": {"novocare": novo, "manual": manual_status},
        "medications": wegovy_entries(raw, status, now) + lilly,
        "novocare_raw": raw,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2))
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()

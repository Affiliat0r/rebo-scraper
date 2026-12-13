#!/usr/bin/env python3
"""Rebo huurwoningen-scraper (gemeente Utrecht).

Bron: het CMS van Rebo (cms.rebogroep.nl), dezelfde JSON-API waaruit de website
zelf het huuraanbod laadt. Die draait niet achter Vercel en heeft geen cache
(Cache-Control: no-cache), dus de data is live en er is geen Decodo nodig.

Elke minuut 1 klein verzoek (alleen de nodige velden). Een nieuwe woning in de
gekozen plaatsen wordt gemaild en in seen.json opgeslagen.
Alleen standaardbibliotheek: geen pip install, dus de job start in seconden.
"""
import json
import os
import smtplib
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage

CMS_URL = "https://cms.rebogroep.nl/api/collections/private_objects_rent_sale/entries"
SITE = "https://www.rebogroep.nl"
FIELDS = "id,title,url,city,rental_price,rental_price_type,surface_living,number_of_bedrooms,source_status,status_mapped"
SEEN_FILE = "seen.json"
CITY_NAMES = [c.strip() for c in os.environ.get("CITIES", "Utrecht").split(",") if c.strip()]  # zoals in het CMS
CITIES = [c.lower() for c in CITY_NAMES]
GONE_AFTER = 2 * 3600  # zo lang weg uit het aanbod = van de site gehaald
ABSENT = {}  # url -> eerste moment dat hij ontbrak (alleen in geheugen)
STATUS_NL = {"available": "Te huur", "rentedwithreservation": "Onder optie", "underoption": "Onder optie",
             "rented": "Verhuurd", "sold": "Verkocht"}


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def get_json(params, tries=3):
    url = CMS_URL + "?" + urllib.parse.urlencode(params)
    for attempt in range(1, tries + 1):
        req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "rebo-alert/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except Exception as e:  # netwerk, timeout, HTTP-fout, kapotte JSON
            err = f"{type(e).__name__}: {e}"
        log(f"poging {attempt} mislukt: {err}")
        time.sleep(3 * attempt)
    raise RuntimeError("CMS niet bereikbaar")


def fetch_rentals():
    """Huurwoningen in CITY_NAMES (het CMS filtert zelf), alleen de nodige velden: ~11 KB."""
    items, page = [], 1
    while True:
        d = get_json({"filter[site:is]": "nl", "filter[type:is]": "rent", "filter[city:in]": "|".join(CITY_NAMES),
                      "fields": FIELDS, "limit": 500, "page": page})
        items += d.get("data", [])
        meta = d.get("meta", {})
        if page >= int(meta.get("last_page", 1) or 1):
            return items
        page += 1


def describe(e):
    status = e.get("status_mapped")
    status = (status.get("label") or status.get("value")) if isinstance(status, dict) else ""
    status = status or STATUS_NL.get((e.get("source_status") or "").lower(), e.get("source_status") or "")
    price = e.get("rental_price")
    price = f"€ {price:,.2f} {e.get('rental_price_type') or 'per maand'}".replace(",", "X").replace(".", ",").replace("X", ".") if price else ""
    details = ", ".join(x for x in (
        e.get("surface_living") and f"{e['surface_living']} m² woonoppervlak",
        e.get("number_of_bedrooms") and f"{e['number_of_bedrooms']} slaapkamer(s)") if x)
    return {"title": e.get("title") or e.get("url", ""), "url": SITE + (e.get("url") or ""),
            "price": price, "status": status, "details": details}


def load_seen():
    try:
        with open(SEEN_FILE) as f:
            seen = json.load(f)
    except FileNotFoundError:
        return None
    # oud formaat {url: titel} -> {url: {"title": .., "gone": false}}
    return {u: v if isinstance(v, dict) else {"title": v, "gone": False} for u, v in seen.items()}


def git(*args, check=True):
    return subprocess.run(["git", *args], check=check, capture_output=True, text=True)


def commit_and_push(message):
    git("config", "user.name", "rebo-bot")
    git("config", "user.email", "rebo-bot@users.noreply.github.com")
    git("add", SEEN_FILE)
    if git("diff", "--cached", "--quiet", check=False).returncode == 0:
        git("commit", "--allow-empty", "-qm", message)
    else:
        git("commit", "-qm", message)
    for _ in range(3):
        if git("push", "-q", check=False).returncode == 0:
            return
        git("pull", "-q", "--rebase", check=False)
    log("WARN: push mislukt")


def save_seen(seen):
    with open(SEEN_FILE, "w") as f:
        json.dump(seen, f, indent=1, sort_keys=True)
        f.write("\n")
    if os.environ.get("GITHUB_ACTIONS"):
        commit_and_push("Update seen.json")


def send_mail(items):
    user, pw = os.environ["SMTP_USER"], os.environ["SMTP_PASS"]
    to = [a.strip() for a in os.environ["MAIL_TO"].split(",") if a.strip()]
    n = len(items)
    msg = EmailMessage()
    msg["Subject"] = f"Rebo: {n} nieuwe huurwoning{'en' if n > 1 else ''} in Utrecht" + (
        f" – {items[0]['title']}" if n == 1 else ""
    )
    msg["From"] = user
    msg["To"] = ", ".join(to)
    body = []
    for it in items:
        body.append("\n".join(x for x in (it["title"], it["price"], it["status"], it["details"], it["url"]) if x))
    msg.set_content("Nieuw bij REBO:\n\n" + "\n\n".join(body) + "\n")
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
        s.login(user, pw)
        s.send_message(msg)
    log(f"mail verstuurd naar {len(to)} ontvangers: {n} woning(en)")


def check(seen):
    """Geeft (seen, gewijzigd) terug."""
    rentals = fetch_rentals()
    if not rentals:  # leeg antwoord (storing?): niets concluderen, niets als verdwenen markeren
        raise RuntimeError("CMS gaf 0 huurwoningen")
    city = {SITE + e["url"]: e for e in rentals if e.get("url") and (e.get("city") or "").strip().lower() in CITIES}
    log(f"{len(city)} huurwoningen in {'/'.join(CITY_NAMES)}")
    if seen is None:  # eerste run: huidige stand vastleggen, niet mailen
        return {u: {"title": e.get("title", ""), "gone": False} for u, e in city.items()}, True
    seen = dict(seen)
    changed = False
    now = time.time()
    # Woningen die lang uit het aanbod weg zijn, markeren als "gone": komen ze
    # later terug (opnieuw aangeboden), dan wordt er opnieuw gemaild.
    for u, v in seen.items():
        if u in city:
            ABSENT.pop(u, None)
        elif not v["gone"] and now - ABSENT.setdefault(u, now) > GONE_AFTER:
            seen[u] = {**v, "gone": True}
            changed = True
            log(f"verdwenen: {v['title'] or u}")
    found = []
    for u, e in city.items():
        if u in seen and not seen[u]["gone"]:
            continue
        d = describe(e)
        if u in seen:
            d["status"] = (d["status"] + " (opnieuw aangeboden)").strip()
        log(f"nieuw: {d['title']} | {d['price']} | {d['status']}")
        seen[u] = {"title": d["title"], "gone": False}
        found.append(d)
    if found:
        send_mail(found)  # faalt dit, dan blijft alles onverwerkt en volgt over 1 min een nieuwe poging
        changed = True
    return seen, changed


def dispatch_next():
    """Start de volgende run zelf: GitHub's cron is te onbetrouwbaar (gaten van uren).
    De nieuwe run wacht in de concurrency-rij en start zodra deze klaar is."""
    repo, ref, token = (os.environ.get(k) for k in ("GITHUB_REPOSITORY", "GITHUB_REF_NAME", "GITHUB_TOKEN"))
    if not (repo and ref and token):
        return
    for attempt in range(1, 4):  # een GitHub-hapering mag de keten niet breken
        req = urllib.request.Request(
            f"https://api.github.com/repos/{repo}/actions/workflows/scrape.yml/dispatches",
            data=json.dumps({"ref": ref}).encode(),
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        )
        try:
            urllib.request.urlopen(req, timeout=30).close()
            log("volgende run gestart (wacht tot deze klaar is)")
            return
        except Exception as e:
            log(f"WARN: volgende run starten mislukt (poging {attempt}): {e}")
            time.sleep(10 * attempt)


def keepalive():
    """GitHub schakelt cron uit na 60 dagen zonder commits: commit 1x per 30 dagen."""
    if not os.environ.get("GITHUB_ACTIONS"):
        return
    last = int(git("log", "-1", "--format=%ct").stdout.strip() or 0)
    if time.time() - last > 30 * 86400:
        commit_and_push("keepalive")


def main():
    missing = [k for k in ("SMTP_USER", "SMTP_PASS", "MAIL_TO") if not os.environ.get(k)]
    if missing:
        # exit 0: geen faal-mails van GitHub zolang secrets ontbreken
        print("::warning::Ontbrekende secrets: " + ", ".join(missing) + " - scraper doet niets", flush=True)
        return 0
    if os.environ.get("TEST_MAIL"):
        city = [e for e in fetch_rentals() if (e.get("city") or "").strip().lower() in CITIES]
        send_mail([{"title": "TEST - de scraper werkt", "price": "", "status": "",
                    "details": f"Nu {len(city)} huurwoningen van REBO in {'/'.join(CITIES)}.",
                    "url": SITE + city[0]["url"] if city else SITE}])
        return 0
    run_for = int(os.environ.get("RUN_SECONDS", "0"))
    interval = int(os.environ.get("INTERVAL_SECONDS", "60"))
    end = time.time() + run_for
    keepalive()
    seen = load_seen()
    dispatched = False
    while True:
        start = time.time()
        try:
            seen, changed = check(seen)
            if changed:
                save_seen(seen)
        except Exception as e:  # één fout mag de loop niet stoppen
            log(f"ERROR: {type(e).__name__}: {e}")
        next_at = start + interval
        if not dispatched and next_at + 2 * interval > end:
            dispatch_next()  # opvolger klaarzetten voordat deze run stopt
            dispatched = True
        if next_at > end:
            break
        time.sleep(max(0, next_at - time.time()))
    return 0


if __name__ == "__main__":
    sys.exit(main())

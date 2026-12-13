#!/usr/bin/env python3
"""Rebo huurwoningen-scraper (Utrecht) via de Decodo Web Data API.

Aanpak (zo goedkoop en snel mogelijk):
  * elke minuut 1 verzoek: de sitemap van rebogroep.nl. Elke woning staat daar
    als /aanbod/<uuid>-<straat>-<nr>-<postcode>-<plaats>, dus de plaats staat
    in de URL en er is geen JavaScript-rendering nodig.
  * alleen voor een NIEUWE URL in Utrecht wordt de woningpagina opgehaald
    (huur of koop, prijs, status) en daarna gemaild.

Alleen standaardbibliotheek: geen pip install, dus de job start in seconden.
"""
import json
import os
import re
import smtplib
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from email.message import EmailMessage
from html import unescape

SITEMAP_URL = "https://www.rebogroep.nl/nl-NL-sitemap.xml"
DECODO_URL = "https://data.decodo.com/v1/scrape"
SEEN_FILE = "seen.json"
CITIES = [c.strip().lower() for c in os.environ.get("CITIES", "utrecht").split(",") if c.strip()]
GONE_AFTER = 2 * 3600  # zo lang weg uit de sitemap = van de site gehaald
ABSENT = {}  # url -> eerste moment dat hij ontbrak (alleen in geheugen)
# Rebo zet woningen online via een synchronisatie om :00, :15, :30 en :45 (alle
# lastmod-tijden in de sitemap vallen daarop, klaar binnen ~1,5 min). Daartussen
# kan er niets nieuws verschijnen, dus kijken we 1x per kwartier, net erna.
CHECK_MINUTES = [int(m) for m in os.environ.get("CHECK_MINUTES", "2,17,32,47").split(",")]
# 's nachts (01:00-07:00) gebeurt er bijna niets: dan alleen op het eerste moment per uur
NIGHT_HOURS = range(int(os.environ.get("NIGHT_FROM", "1")), int(os.environ.get("NIGHT_TO", "7")))
TZ = ZoneInfo("Europe/Amsterdam")
CACHE = {"age": None, "at": 0.0}  # Age-header van het laatste opgehaalde bestand (log)
LATEST = {"gen": ""}  # generatietijd van de nieuwste verwerkte sitemap
LISTING_RE = re.compile(r"<loc>(https://www\.rebogroep\.nl/aanbod/[^<]+)</loc>")


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def fetch(url, tries=3, track=False):
    """Haalt een pagina op via Decodo (zonder JS-rendering)."""
    body = json.dumps({"url": url}).encode()
    for attempt in range(1, tries + 1):
        req = urllib.request.Request(
            DECODO_URL,
            data=body,
            headers={
                "Authorization": "Bearer " + os.environ["DECODO_API_KEY"],
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                res = json.load(r)["results"][0]
            if res.get("status_code") == 200 and res.get("content"):
                if track:
                    CACHE["age"] = _int((res.get("headers") or {}).get("Age"))
                    CACHE["at"] = time.time()
                return res["content"]
            err = f"doel gaf status {res.get('status_code')}"
        except urllib.error.HTTPError as e:
            err = f"Decodo HTTP {e.code}: {e.read()[:200]!r}"
            if e.code in (401, 402, 403):
                raise RuntimeError(err)  # sleutel/tegoed: opnieuw proberen heeft geen zin
        except Exception as e:  # netwerk, timeout, kapotte JSON
            err = f"{type(e).__name__}: {e}"
        log(f"poging {attempt} voor {url} mislukt: {err}")
        time.sleep(3 * attempt)
    raise RuntimeError(f"ophalen mislukt: {url}")


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def next_slot(after):
    """Eerstvolgende controlemoment (epoch) na 'after', volgens CHECK_MINUTES en NIGHT_HOURS."""
    t = datetime.fromtimestamp(after, TZ).replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(24 * 60 + 1):
        minutes = CHECK_MINUTES[:1] if t.hour in NIGHT_HOURS else CHECK_MINUTES
        if t.minute in minutes:
            return t.timestamp()
        t += timedelta(minutes=1)
    raise RuntimeError("geen controlemoment gevonden")


def in_city(url):
    return any(url.endswith("-" + c.replace(" ", "-")) for c in CITIES)


def listing_details(url):
    """Leest type, adres, status en prijs van de woningpagina (server-side HTML)."""
    html = fetch(url)
    text = re.sub(r"<(script|style|svg)[^>]*>.*?</\1>", "", html, flags=re.S)
    text = unescape(re.sub(r"<[^>]+>", "|", text))
    parts = [p.strip() for p in text.split("|") if p.strip()]
    title = re.search(r"<title>([^<|]+)", html)
    title = unescape(title.group(1)).strip() if title else url.rsplit("/", 1)[-1]
    price = next((p for p in parts if p.startswith("€")), "")
    status = next((p for p in parts if p in ("Te huur", "Onder optie", "Verhuurd", "Te koop", "Verkocht")), "")
    is_sale = "Koop" in parts[:80] or status in ("Te koop", "Verkocht") or re.search(r"k\.k\.|v\.o\.n\.", price)
    m2 = next((parts[i + 1] for i, p in enumerate(parts[:-1]) if p == "Oppervlakte"), "")
    rooms = next((parts[i + 1] for i, p in enumerate(parts[:-1]) if p == "Slaapkamers"), "")
    return {
        "title": title,
        "url": url,
        "price": price,
        "status": status,
        "details": ", ".join(x for x in (m2 and f"{m2} woonoppervlak", rooms and f"{rooms} slaapkamer(s)") if x),
        "rent": not is_sale,
    }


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
    """Geeft (seen, gewijzigd, nieuwe_sitemapversie) terug."""
    sitemap = fetch(SITEMAP_URL, track=True)
    m = re.search(r"generated by .*? at (\S+)", sitemap)
    gen = m.group(1) if m else ""
    if gen and gen <= LATEST["gen"]:
        # zelfde of oudere kopie (andere Vercel-server): niets nieuws te zien
        log(f"sitemap {gen} niet nieuwer dan {LATEST['gen']}, overgeslagen (cache-age {CACHE['age']})")
        return seen, False, False
    urls = LISTING_RE.findall(sitemap)
    if len(urls) < 20:  # onverwachte inhoud: niets concluderen
        raise RuntimeError(f"sitemap bevat maar {len(urls)} woningen")
    city = [u for u in urls if in_city(u)]
    log(f"{len(urls)} woningen, {len(city)} in {'/'.join(CITIES)} (sitemap {gen or '?'}, cache-age {CACHE['age']})")
    if seen is None:  # eerste run: huidige stand vastleggen, niet mailen
        LATEST["gen"] = gen
        return {u: {"title": "", "gone": False} for u in city}, True, bool(gen)
    seen = dict(seen)
    changed = False
    now = time.time()
    present = set(city)
    # Woningen die lang uit de sitemap weg zijn, markeren als "gone": komen ze
    # later terug (opnieuw aangeboden), dan wordt er opnieuw gemaild.
    for u, v in seen.items():
        if u in present:
            ABSENT.pop(u, None)
        elif not v["gone"] and now - ABSENT.setdefault(u, now) > GONE_AFTER:
            seen[u] = {**v, "gone": True}
            changed = True
            log(f"verdwenen: {v['title'] or u}")
    new = [u for u in city if u not in seen or seen[u]["gone"]]
    found = []
    for u in new:
        try:
            d = listing_details(u)
        except Exception as e:
            log(f"WARN: woningpagina niet op te halen ({e}), mail met gegevens uit de URL")
            slug = re.sub(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}-", "", u.rsplit("/", 1)[1])
            slug = slug.replace("-", " ").title()
            d = {"title": slug, "url": u, "price": "", "status": "", "details": "", "rent": True}
        if u in seen:
            d["status"] = (d["status"] + " (opnieuw aangeboden)").strip()
        log(f"nieuw: {d['title']} | {d['price']} | {d['status']} | huur={d['rent']}")
        seen[u] = {"title": d["title"], "gone": False}
        changed = True
        if d["rent"]:
            found.append(d)
    if found:
        send_mail(found)  # faalt dit, dan blijft alles onverwerkt en volgt over 1 min een nieuwe poging
    LATEST["gen"] = gen
    return seen, changed, bool(gen)


def dispatch_next():
    """Start de volgende run zelf: GitHub's cron is te onbetrouwbaar (gaten van uren).
    De nieuwe run wacht in de concurrency-rij en start zodra deze klaar is."""
    repo, ref, token = (os.environ.get(k) for k in ("GITHUB_REPOSITORY", "GITHUB_REF_NAME", "GITHUB_TOKEN"))
    if not (repo and ref and token):
        return
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/actions/workflows/scrape.yml/dispatches",
        data=json.dumps({"ref": ref}).encode(),
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
    )
    try:
        urllib.request.urlopen(req, timeout=30).close()
        log("volgende run gestart (wacht tot deze klaar is)")
    except Exception as e:
        log(f"WARN: volgende run starten mislukt: {e}")


def keepalive():
    """GitHub schakelt cron uit na 60 dagen zonder commits: commit 1x per 30 dagen."""
    if not os.environ.get("GITHUB_ACTIONS"):
        return
    last = int(git("log", "-1", "--format=%ct").stdout.strip() or 0)
    if time.time() - last > 30 * 86400:
        commit_and_push("keepalive")


def main():
    missing = [k for k in ("DECODO_API_KEY", "SMTP_USER", "SMTP_PASS", "MAIL_TO") if not os.environ.get(k)]
    if missing:
        # exit 0: geen faal-mails van GitHub elke 5 minuten zolang secrets ontbreken
        print("::warning::Ontbrekende secrets: " + ", ".join(missing) + " - scraper doet niets", flush=True)
        return 0
    if os.environ.get("TEST_MAIL"):
        urls = [u for u in LISTING_RE.findall(fetch(SITEMAP_URL)) if in_city(u)]
        send_mail([{"title": "TEST - de scraper werkt", "price": "", "status": "",
                    "details": f"Nu {len(urls)} woningen van REBO in {'/'.join(CITIES)} bekend.",
                    "url": urls[0] if urls else ""}])
        return 0
    run_for = int(os.environ.get("RUN_SECONDS", "0"))
    end = time.time() + run_for
    keepalive()
    seen = load_seen()
    dispatched = False
    while True:
        next_at = next_slot(time.time())
        if not dispatched and next_at > end - 120:
            dispatch_next()  # opvolger klaarzetten voordat deze run stopt
            dispatched = True
        if next_at > end:
            break
        time.sleep(max(0, next_at - time.time()))
        CACHE["age"] = None
        try:
            seen, changed, _ = check(seen)
            if changed:
                save_seen(seen)
        except Exception as e:  # één fout mag de loop niet stoppen
            log(f"ERROR: {type(e).__name__}: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

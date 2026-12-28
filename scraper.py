#!/usr/bin/env python3
"""Huurwoningen-scraper (gemeente Utrecht): Rebo en ikwilhuren.nu.

Rebo: het CMS van Rebo (cms.rebogroep.nl), dezelfde JSON-API waaruit de website
zelf het huuraanbod laadt. Die draait niet achter Vercel, dus er is geen Decodo
nodig. Het CMS cachet wel per exacte URL; zie get_json.

ikwilhuren.nu (MVGM): zie ikwilhuren.py.

Elke minuut per bron 1 klein verzoek. Een nieuwe woning in de gekozen plaatsen
wordt gemaild en opgeslagen (Rebo: seen.json, ikwilhuren: seen_ikwilhuren.json).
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
from email.utils import parsedate_to_datetime

import ikwilhuren

CMS_URL = "https://cms.rebogroep.nl/api/collections/private_objects_rent_sale/entries"
SITE = "https://www.rebogroep.nl"
FIELDS = "id,title,url,city,rental_price,rental_price_type,surface_living,number_of_bedrooms,source_status,status_mapped"
SEEN_FILE = "seen.json"
IKW_FILE = "seen_ikwilhuren.json"
CITY_NAMES = [c.strip() for c in os.environ.get("CITIES", "Utrecht").split(",") if c.strip()]  # zoals in het CMS
CITIES = [c.lower() for c in CITY_NAMES]
MAX_AGE = 300  # ouder antwoord van het CMS (seconden) = verouderde cache, telt als fout
ALERT_AFTER = 3600  # zo lang onafgebroken fouten bij een bron = waarschuwingsmail
HEALTH = {}  # bron -> {"since": eerste fout, "warned": bool} (alleen in geheugen)
GONE_AFTER = 2 * 3600  # zo lang weg uit het aanbod = van de site gehaald
ABSENT = {}  # url -> eerste moment dat hij ontbrak (alleen in geheugen)
STATUS_NL = {"available": "Te huur", "rentedwithreservation": "Onder optie", "underoption": "Onder optie",
             "rented": "Verhuurd", "sold": "Verkocht"}


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def get_json(params, tries=3):
    """Het CMS bewaart antwoorden per exacte URL, soms urenlang (ondanks no-cache). Daarom
    krijgt elk verzoek een unieke parameter, en wordt de Date-header gecontroleerd."""
    for attempt in range(1, tries + 1):
        url = CMS_URL + "?" + urllib.parse.urlencode({**params, "_": time.time_ns()})
        req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "rebo-alert/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                date = r.headers.get("Date")
                age = time.time() - parsedate_to_datetime(date).timestamp() if date else 0
                if age > MAX_AGE:
                    raise RuntimeError(f"verouderd antwoord uit cache ({age / 60:.0f} minuten oud)")
                return json.load(r)
        except Exception as e:  # netwerk, timeout, HTTP-fout, kapotte JSON
            err = f"{type(e).__name__}: {e}"
        log(f"poging {attempt} mislukt: {err}")
        time.sleep(3 * attempt)
    raise RuntimeError(f"CMS gaf geen bruikbaar antwoord ({err})")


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


def status_key(e):
    """Vaste statuscode: for_rent, on_option, reserved, rented (labels kunnen wijzigen, codes niet)."""
    sm = e.get("status_mapped")
    key = sm.get("value") if isinstance(sm, dict) else ""
    raw = (e.get("source_status") or "").strip().lower()
    return key or {"available": "for_rent", "te huur": "for_rent"}.get(raw, raw)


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


def load_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def load_seen():
    seen = load_json(SEEN_FILE)
    if seen is None:
        return None
    # oud formaat {url: titel} -> {url: {"title": .., "gone": false}}; "status" komt er vanzelf bij
    return {u: v if isinstance(v, dict) else {"title": v, "gone": False} for u, v in seen.items()}


def git(*args, check=True):
    return subprocess.run(["git", *args], check=check, capture_output=True, text=True)


def commit_and_push(message, path=SEEN_FILE):
    git("config", "user.name", "rebo-bot")
    git("config", "user.email", "rebo-bot@users.noreply.github.com")
    git("add", path)
    if git("diff", "--cached", "--quiet", check=False).returncode == 0:
        git("commit", "--allow-empty", "-qm", message)
    else:
        git("commit", "-qm", message)
    for _ in range(3):
        if git("push", "-q", check=False).returncode == 0:
            return
        git("pull", "-q", "--rebase", check=False)
    log("WARN: push mislukt")


def save_seen(seen, path=SEEN_FILE):
    with open(path, "w") as f:
        json.dump(seen, f, indent=1, sort_keys=True, ensure_ascii=False)
        f.write("\n")
    if os.environ.get("GITHUB_ACTIONS"):
        commit_and_push(f"Update {path}", path)


def _send(subject, text):
    user, pw = os.environ["SMTP_USER"], os.environ["SMTP_PASS"]
    to = [a.strip() for a in os.environ["MAIL_TO"].split(",") if a.strip()]
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = user
    msg["To"] = ", ".join(to)
    msg.set_content(text)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
        s.login(user, pw)
        s.send_message(msg)
    return len(to)


def send_mail(items, source="Rebo", intro="Nieuw bij REBO:"):
    n = len(items)
    subject = f"{source}: {n} nieuwe huurwoning{'en' if n > 1 else ''} in Utrecht" + (
        f" – {items[0]['title']}" if n == 1 else ""
    )
    body = ["\n".join(x for x in (it["title"], it["price"], it["status"], it["details"], it["url"]) if x)
            for it in items]
    sent = _send(subject, intro + "\n\n" + "\n\n".join(body) + "\n")
    log(f"{source}: mail verstuurd naar {sent} ontvangers: {n} woning(en)")


def health(source, error=None, now=None):
    """Bijhouden of een bron werkt. Na ALERT_AFTER onafgebroken fouten: 1 waarschuwingsmail;
    werkt hij daarna weer: 1 herstelmail. Een mislukte waarschuwing wordt volgende minuut herhaald."""
    now = now or time.time()
    h = HEALTH.setdefault(source, {"since": None, "warned": False})
    if error is None:
        if h["warned"]:
            try:
                _send(f"Scraper: {source} werkt weer",
                      f"{source} wordt weer normaal elke minuut gecontroleerd "
                      f"(storing duurde {round((now - h['since']) / 60)} minuten).\n")
                log(f"{source}: herstelmail verstuurd")
            except Exception as e:
                log(f"WARN: herstelmail mislukt: {e}")
        h.update(since=None, warned=False)
        return
    h["since"] = h["since"] or now
    if not h["warned"] and now - h["since"] >= ALERT_AFTER:
        try:
            _send(f"Scraper: {source} werkt al {round((now - h['since']) / 60)} minuten niet",
                  f"De controle van {source} mislukt sinds {time.strftime('%H:%M UTC', time.gmtime(h['since']))}.\n"
                  f"Laatste fout: {error}\n\n"
                  "Zolang dit duurt, worden nieuwe woningen van deze bron niet of niet allemaal gemeld. "
                  "De andere bron werkt gewoon door. Je krijgt een mail zodra het weer werkt.\n")
            h["warned"] = True
            log(f"{source}: waarschuwingsmail verstuurd")
        except Exception as e:
            log(f"WARN: waarschuwingsmail mislukt: {e}")


def check(seen):
    """Geeft (seen, gewijzigd) terug."""
    rentals = fetch_rentals()
    if not rentals:  # leeg antwoord (storing?): niets concluderen, niets als verdwenen markeren
        raise RuntimeError("CMS gaf 0 huurwoningen")
    city = {SITE + e["url"]: e for e in rentals if e.get("url") and (e.get("city") or "").strip().lower() in CITIES}
    log(f"{len(city)} huurwoningen in {'/'.join(CITY_NAMES)}")
    if seen is None:  # eerste run: huidige stand vastleggen, niet mailen
        return {u: {"title": e.get("title", ""), "gone": False, "status": status_key(e)} for u, e in city.items()}, True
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
        cur = status_key(e)
        if u in seen and not seen[u]["gone"]:
            prev = seen[u].get("status")
            if prev == cur:
                continue
            # status gewijzigd: alleen mailen als hij weer te huur is (bv. na "onder optie")
            if prev and cur == "for_rent":
                d = describe(e)
                d["status"] = (d["status"] + " (weer beschikbaar)").strip()
                log(f"weer beschikbaar: {d['title']} | {d['price']} | was {prev}")
                found.append(d)
            else:
                log(f"status {seen[u]['title'] or u}: {prev or '?'} -> {cur}")
            seen[u] = {**seen[u], "status": cur, "title": seen[u]["title"] or e.get("title", "")}
            changed = True
            continue
        d = describe(e)
        if u in seen:
            d["status"] = (d["status"] + " (opnieuw aangeboden)").strip()
        log(f"nieuw: {d['title']} | {d['price']} | {d['status']}")
        seen[u] = {"title": d["title"], "gone": False, "status": cur}
        found.append(d)
    if found:
        send_mail(found)  # faalt dit, dan blijft alles onverwerkt en volgt over 1 min een nieuwe poging
        changed = True
    return seen, changed


def load_ikw():
    seen = load_json(IKW_FILE)
    # oud formaat {url: titel}; free = te huur (None: nog onbekend)
    return seen and {u: v if isinstance(v, dict) else {"title": v, "free": None} for u, v in seen.items()}


def check_ikw(seen):
    """ikwilhuren.nu: aanbod lezen, zelf filteren op plaats. Geeft (seen, gewijzigd) terug."""
    cards = ikwilhuren.fetch_newest()
    city = {c["url"]: c for c in cards if c["city"].lower() in CITIES}
    log(f"ikwilhuren: {len(cards)} bekeken (pagina {','.join(str(p) for p in sorted({c.get('page', 0) for c in cards}))}), "
        f"{len(city)} in {'/'.join(CITY_NAMES)}")
    new, found, silent = dict(seen or {}), [], seen is None  # geen state: vastleggen, niet mailen
    for u, c in city.items():
        free = not c["status"].startswith(("Gereserveerd", "Verhuurd"))
        prev = new.get(u)
        if prev and prev["free"] == free:
            continue
        new[u] = {"title": c["title"], "free": free}
        if not free or silent or (prev and prev["free"] is None):
            continue
        back = " (weer beschikbaar)" if prev else ""
        log(f"ikwilhuren nieuw{back}: {c['title']} | {c['place']} | {c['price']} | {c['status']} | {'pagina ' + str(c['page']) if c.get('page') else 'homepage'}")
        found.append({**c, "status": c["status"] + back})
    if found:
        send_mail(found, "ikwilhuren", "Nieuw bij ikwilhuren.nu (MVGM):")  # faalt dit: volgende minuut opnieuw
    return new, silent or new != seen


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
            return True
        except Exception as e:
            log(f"WARN: volgende run starten mislukt (poging {attempt}): {e}")
            time.sleep(10 * attempt)
    return False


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
        # testmail in het echte ikwilhuren-formaat, met de nieuwste woning in de gekozen plaatsen
        city = [c for c in ikwilhuren.fetch_newest() if c["city"].lower() in CITIES][:1]
        if not city:
            city = [{"title": "(geen woning in de nieuwste 30)", "price": "", "status": "", "details": "",
                     "url": ikwilhuren.LIST_URL}]
        city[0] = {**city[0], "title": "TEST - " + city[0]["title"]}
        send_mail(city, "ikwilhuren", "TEST: zo ziet een melding van ikwilhuren.nu (MVGM) eruit:")
        return 0
    run_for = int(os.environ.get("RUN_SECONDS", "0"))
    interval = int(os.environ.get("INTERVAL_SECONDS", "60"))
    end = time.time() + run_for
    keepalive()
    seen = load_seen()
    seen_ikw = load_ikw()
    dispatched, handover = False, None
    while True:
        start = time.time()
        try:
            seen, changed = check(seen)
            if changed:
                save_seen(seen)
            health("Rebo")
        except Exception as e:  # één fout mag de loop niet stoppen
            log(f"ERROR Rebo: {type(e).__name__}: {e}")
            health("Rebo", f"{type(e).__name__}: {e}")
        try:
            seen_ikw, changed = check_ikw(seen_ikw)
            if changed:
                save_seen(seen_ikw, IKW_FILE)
            health("ikwilhuren.nu", ikwilhuren.STATE["error"])
        except Exception as e:  # los van Rebo: storing bij de ene bron raakt de andere niet
            log(f"ERROR ikwilhuren: {type(e).__name__}: {e}")
            health("ikwilhuren.nu", f"{type(e).__name__}: {e}")
        next_at = start + interval
        if not dispatched and next_at + 2 * interval > end:
            handover = dispatch_next()  # opvolger klaarzetten voordat deze run stopt
            dispatched = True
        if next_at > end:
            break
        time.sleep(max(0, next_at - time.time()))
    return 1 if handover is False else 0  # 1: de job "herstel" start dan de volgende run


if __name__ == "__main__":
    sys.exit(main())

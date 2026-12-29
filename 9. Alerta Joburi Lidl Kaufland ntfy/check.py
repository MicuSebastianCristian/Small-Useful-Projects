"""Alerta: joburi noi la Lidl si Kaufland in Brasov si imprejurimi (implicit 25 km).

Ambele site-uri au acelasi API. Filtrul de locatie de la Lidl intoarce 0 rezultate in jurul Brasovului chiar
si cu raza de 200 km, desi exista joburi in zona. De aceea scriptul ia toate
joburile din tara si calculeaza singur distanta.
"""

import json
import math
import os
import sys
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

FIRME = {
    "lidl": {"nume": "Lidl", "baza": "https://cariere.lidl.ro"},
    "kaufland": {"nume": "Kaufland", "baza": "https://cariere.kaufland.ro"},
}
LAT, LON = 45.6426802, 25.5887252
RAZA_KM = float(os.environ.get("RAZA_KM") or "25")
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")
NTFY_SERVER = os.environ.get("NTFY_SERVER", "https://ntfy.sh")
STATE_FILE = Path(os.environ.get("STATE_FILE", "state.json"))
DRY_RUN = os.environ.get("DRY_RUN") == "1"
PAGE_SIZE = 100
ERORI_PANA_LA_ALERTA = 3


def log(*a):
    print(*a, flush=True)


def fetch_page(baza, page):
    params = {"general": json.dumps({"page": page, "resultsPerPage": PAGE_SIZE,
                                     "sortField": "", "sortOrder": "asc"})}
    for attempt in range(3):
        try:
            r = requests.get(f"{baza}/api/v1/search", params=params, timeout=30,
                             headers={"Accept": "application/json"})
            r.raise_for_status()
            return r.json()
        except (requests.RequestException, ValueError) as e:
            log(f"[{baza}] incercarea {attempt + 1}: {e}")
            if attempt == 2:
                raise
            time.sleep(5 * (attempt + 1))


def fetch_jobs(baza):
    jobs = {}
    for page in range(1, 21):
        data = fetch_page(baza, page)
        batch = data["jobs"]
        for j in batch:
            jobs[job_id(j)] = j
        if not batch or len(jobs) >= data["meta"]["totalCount"]:
            break
    if not jobs:  # exista mereu joburi in tara; 0 inseamna ca s-a schimbat API-ul
        raise RuntimeError("API-ul a intors 0 joburi pentru toata tara")
    return jobs


def job_id(j):
    return str(j.get("requisitionId") or j.get("postingId") or j["jobDetailUrl"])


def norm(s):
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


def distance_km(j):
    loc = j.get("location") or {}
    try:
        lat, lon = float(loc["latitude"]), float(loc["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    p1, p2 = math.radians(LAT), math.radians(lat)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon - LON) / 2) ** 2)
    return 12742 * math.asin(math.sqrt(a))


def matches(j):
    d = distance_km(j)
    if d is not None and d <= RAZA_KM:
        return True
    # plasa de siguranta, daca lipsesc sau sunt gresite coordonatele
    return "brasov" in norm(f"{j.get('title')} {(j.get('location') or {}).get('city')}")


def ntfy(title, body, url, priority=3, tags="shopping_cart"):
    if DRY_RUN or not NTFY_TOPIC:
        log(f"[ntfy dry] {title} | {body} | {url}")
        return
    r = requests.post(f"{NTFY_SERVER}/{NTFY_TOPIC}", data=body.encode("utf-8"), timeout=20,
                      headers={"Title": title.encode("utf-8"), "Priority": str(priority),
                               "Tags": tags, "Click": url,
                               "Actions": f"view, Deschide, {url}"})
    log(f"[ntfy] {r.status_code}")
    r.raise_for_status()
    time.sleep(1)


def notify_job(firma, j):
    loc = j.get("location") or {}
    place = ", ".join(x for x in (loc.get("city"), loc.get("address")) if x)
    info = " · ".join(x for x in (j.get("contractType"), j.get("salaryValue")) if x)
    body = "\n".join(x for x in (place, info) if x) or "Vezi detalii pe site"
    ntfy(f"Job {firma['nume']}: {j.get('title')}", body,
         url=j.get("jobDetailUrl") or firma["baza"], priority=4)


def save(state):
    STATE_FILE.write_text(json.dumps(state, indent=1, ensure_ascii=False) + "\n")


def check(cheie, firma, state):
    """Verifica o firma si actualizeaza state[cheie]."""
    nume, baza = firma["nume"], firma["baza"]
    first_run = cheie not in state
    st = state.get(cheie, {"seen": []})
    seen = set(st["seen"])

    try:
        jobs = fetch_jobs(baza)
    except Exception as e:
        log(f"[{cheie}] eroare: {e}")
        st["erori"] = st.get("erori", 0) + 1
        if st["erori"] == ERORI_PANA_LA_ALERTA:
            ntfy(f"Alerta {nume} nu mai merge", "Site-ul nu raspunde sau s-a schimbat. "
                 "Daca isi revine, te anunt in continuare cand apare un job.",
                 url=baza, tags="warning")
        if not first_run:
            state[cheie] = st
        return

    local = {i: j for i, j in jobs.items() if matches(j)}
    new = {i: j for i, j in local.items() if i not in seen}
    log(f"[{cheie}] in tara: {len(jobs)}, in zona: {len(local)}, noi: {len(new)}")

    if first_run and not local:
        ntfy(f"Alerta joburi {nume} pornita", f"Acum nu e niciun job la {nume} in Brasov "
             f"(raza {RAZA_KM:g} km). Te anunt cand apare unul.", url=baza)

    try:
        for i, j in new.items():
            notify_job(firma, j)
            seen.add(i)  # doar dupa ce notificarea a plecat
    finally:
        state[cheie] = {"seen": sorted(seen)}


def main():
    hour = datetime.now(ZoneInfo("Europe/Bucharest")).hour
    if os.environ.get("SCHEDULE") and not 7 <= hour <= 22:
        log(f"Sar peste: e ora {hour} in Romania")
        return 0

    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    cod = 0
    for cheie, firma in FIRME.items():
        try:
            check(cheie, firma, state)
        except Exception as e:  # o firma cu probleme nu o opreste pe cealalta
            log(f"[{cheie}] eroare la notificare: {e}")
            cod = 1
    # luna se schimba o data pe luna: un commit care tine programarea activa in GitHub
    state["luna"] = datetime.now(timezone.utc).strftime("%Y-%m")
    save(state)
    return cod


if __name__ == "__main__":
    sys.exit(main())

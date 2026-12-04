"""Alerta: rezultatele analizelor de la Spitalul Sf. Constantin Brasov (TEO Health).

Ruleaza din 4 in 4 ore din GitHub Actions. Cere direct pagina portalului ATLASmed
(aceeasi pe care o deschide butonul "Verifica rezultatele" de pe site):

    VizualizareBA.aspx?nrCA=<cod cerere>&codAcces=<cod acces web>

Cat timp analizele nu sunt gata, portalul raspunde
"Cererea de analize nu este finalizata! Te rugam sa revii mai tarziu!".
Cand mesajul dispare si apare buletinul, trimite notificare ntfy.

Confidentialitate (repo-ul este public, la fel si log-urile Actions):
  * codul de acces vine dintr-un secret GitHub si e mascat in orice mesaj de eroare;
  * textul rezultatelor nu se scrie niciodata in log, in notificare sau in repo;
  * state.json pastreaza doar statusul si un hash al mesajului portalului.
"""

import hashlib
import html
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests

PORTAL = os.environ.get(
    "PORTAL", "https://portalspitalulsfconstantin.atlasmed.ro:8181/ATLASmedPortal/VizualizareBA.aspx")
SITE_URL = "https://spitalulsfconstantin.ro/rezultate-analize/"
COD_CERERE = os.environ.get("COD_CERERE", "").strip()
COD_ACCES = os.environ.get("COD_ACCES", "").strip()
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")
NTFY_SERVER = os.environ.get("NTFY_SERVER", "https://ntfy.sh")
STATE_FILE = Path(os.environ.get("STATE_FILE", "state.json"))
DRY_RUN = os.environ.get("DRY_RUN") == "1"
RUN_URL = os.environ.get("RUN_URL", "")

READY, PENDING, BAD_CODE, UNKNOWN, FAIL = "gata", "in_lucru", "cod_gresit", "necunoscut", "eroare"


def log(*a):
    print(*a, flush=True)


def mask(s):
    for secret in (COD_ACCES, COD_CERERE):
        if secret:
            s = s.replace(secret, "***")
    return s


def plain(s):
    """Text mic, fara diacritice, spatii normalizate (pentru cautari)."""
    tr = str.maketrans("ăâîșşțţĂÂÎȘŞȚŢ", "aaissttaaisstt")
    return re.sub(r"\s+", " ", s.translate(tr).lower()).strip()


def page_text(raw):
    raw = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", raw)
    raw = re.sub(r'(?is)<input[^>]*type="hidden"[^>]*>', " ", raw)  # __VIEWSTATE etc.
    return html.unescape(re.sub(r"<[^>]+>", " ", raw))


# ---------------------------------------------------------------- ntfy
def notify(title, message, priority=3, tags=None, click=None):
    payload = {"topic": NTFY_TOPIC, "title": title, "message": message,
               "priority": priority, "tags": tags or [], "click": click or SITE_URL}
    if DRY_RUN or not NTFY_TOPIC:
        log(f"[ntfy, nu trimit] {title}")
        return
    r = requests.post(NTFY_SERVER, data=json.dumps(payload).encode(), timeout=20)
    log(f"[ntfy] {title} -> {r.status_code}")


# ---------------------------------------------------------------- portal
PAT_PENDING = r"nu este finalizat|nefinalizat|revii mai tarziu|reveniti mai tarziu|in lucru|in curs"
PAT_BAD = (r"incorect|invalid|gresit|eronat|nu exista|nu a fost gasit|nu au fost gasit|"
           r"nu corespund|cod(ul)? de acces")
PAT_READY = r"\.pdf|<iframe|<embed|<object|application/pdf|descarc|tipar|rezultat|valori de referinta"


def check():
    r = requests.get(PORTAL, params={"nrCA": COD_CERERE, "codAcces": COD_ACCES}, timeout=60,
                     headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
                              "Accept-Language": "ro-RO,ro;q=0.9"})
    ctype = r.headers.get("content-type", "")
    if "charset" not in ctype.lower():
        r.encoding = "utf-8"
    log(f"Portal -> HTTP {r.status_code}, {ctype.split(';')[0]}, {len(r.content)} bytes")
    if r.status_code >= 500:
        return FAIL, "", f"portalul a raspuns HTTP {r.status_code}"
    if "pdf" in ctype.lower():
        return READY, hashlib.sha256(r.content).hexdigest(), ""

    text = plain(page_text(r.text))
    # mesajul portalului (caseta de alerta), fara restul paginii
    alert = re.search(r'(?is)class="[^"]*alert[^"]*"[^>]*>(.*?)</div>', r.text)
    msg = plain(page_text(alert.group(1))) if alert else ""
    digest = hashlib.sha256((msg or text).encode()).hexdigest()

    if re.search(PAT_PENDING, msg or text):
        status = PENDING
    elif re.search(PAT_BAD, msg) or (not msg and re.search(PAT_BAD, text) and len(text) < 800):
        status = BAD_CODE
    elif re.search(PAT_READY, r.text, re.I):
        status = READY
    else:
        status = UNKNOWN
    # in log apare doar mesajul de stare al portalului, si doar cand nu e buletinul
    if status in (PENDING, BAD_CODE, UNKNOWN) and msg and len(msg) < 200:
        log(f"Mesaj portal: {mask(msg)}")
    return status, digest, ""


# ---------------------------------------------------------------- main
def main():
    if not COD_CERERE or not COD_ACCES:
        log("::warning::Lipseste COD_ACCES (secretul COD_ACCES_ANALIZE) sau COD_CERERE. Nu verific nimic.")
        return

    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    prev_status, prev_hash = state.get("status"), state.get("hash")
    if prev_status not in (READY, PENDING, BAD_CODE):
        prev_status = None  # stari vechi (necunoscut) de la versiunea cu browser

    try:
        status, digest, err = check()
    except Exception as e:  # noqa: BLE001
        status, digest, err = FAIL, "", mask(f"{type(e).__name__}: {str(e)[:200]}")
    log(f"Rezultat: {status} {('(' + err + ')') if err else ''}")

    run_link = RUN_URL or SITE_URL
    if status == FAIL:
        # eroare tehnica: anunt o singura data, pastrez ultimul status bun
        if not state.get("fail"):
            notify("Analize: verificarea automata a esuat",
                   f"{err}. Detalii in log-ul GitHub Actions.", priority=2, tags=["warning"], click=run_link)
        if not DRY_RUN:
            STATE_FILE.write_text(json.dumps({**state, "fail": True}, indent=2) + "\n")
        return

    if status == UNKNOWN:
        changed = digest != prev_hash  # anunt o singura data pentru acelasi raspuns ciudat
    else:
        changed = status != prev_status or bool(digest and digest != prev_hash and status != READY)

    if status == READY and prev_status != READY:
        notify("Analizele sunt gata",
               "Buletinul de analize de la Spitalul Sf. Constantin este disponibil pe portal.",
               priority=4, tags=["white_check_mark"])
    elif status == PENDING and prev_status is None:
        notify("Monitorizare analize pornita",
               "Cererea de analize nu este inca finalizata. Verific din 4 in 4 ore si te anunt cand e gata.",
               priority=2, tags=["hourglass"])
    elif status == BAD_CODE and prev_status != BAD_CODE:
        notify("Analize: cod respins de portal",
               "Portalul nu accepta codul cererii sau codul de acces. Verifica secretul COD_ACCES_ANALIZE.",
               priority=3, tags=["warning"], click=run_link)
    elif status == UNKNOWN and changed:
        notify("Analize: raspuns neasteptat de la portal",
               "Portalul nu mai afiseaza mesajul obisnuit. Verifica manual, poate sunt gata.",
               priority=3, tags=["question"])

    if status == UNKNOWN:
        status = prev_status or UNKNOWN  # nu pierd starea buna din cauza unui raspuns ciudat
    new_state = {"status": status, "hash": digest or prev_hash, "fail": False,
                 "updated": datetime.now(timezone.utc).isoformat(timespec="minutes")}
    if not DRY_RUN and (changed or state.get("fail") or state.get("status") != status):
        STATE_FILE.write_text(json.dumps(new_state, indent=2) + "\n")


if __name__ == "__main__":
    sys.exit(main())

"""
Alerta Pagina Web: verifica o pagina la fiecare minut si trimite notificare
ntfy cand se schimba continutul relevant (ora ultimei modificari a articolului,
linkurile video/iframe si titlul). Reclamele si scripturile sunt ignorate,
ca sa nu apara alarme false.

Variabile de mediu:
  URL           pagina urmarita
  NTFY_TOPIC    topic-ul ntfy
  NTFY_SERVER   implicit https://ntfy.sh
  INTERVAL      secunde intre verificari (implicit 60)
  DURATA_MIN    cat timp ruleaza, in minute (implicit 350)
"""
import os
import re
import time
from datetime import datetime, timezone, timedelta

import requests

try:
    from curl_cffi import requests as cffi
except ImportError:
    cffi = None

URL = os.environ.get("URL", "").strip()
NTFY_SERVER = os.environ.get("NTFY_SERVER", "https://ntfy.sh")
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")
INTERVAL = int(os.environ.get("INTERVAL", "60"))
DURATA_MIN = int(os.environ.get("DURATA_MIN", "350"))

RO = timezone(timedelta(hours=2))


def log(msg):
    print(f"{datetime.now(RO):%H:%M:%S} {msg}", flush=True)


def ntfy(title, body, priority=4, tags="tv"):
    if not NTFY_TOPIC:
        log(f"[ntfy dry] {title} | {body}")
        return
    try:
        r = requests.post(
            f"{NTFY_SERVER}/{NTFY_TOPIC}",
            data=body.encode("utf-8"),
            headers={"Title": title.encode("utf-8"), "Click": URL,
                     "Priority": str(priority), "Tags": tags},
            timeout=20,
        )
        log(f"[ntfy] {r.status_code} {title}")
    except Exception as e:
        log(f"[ntfy] eroare: {e}")


def fetch(url):
    if cffi:
        r = cffi.get(url, impersonate="chrome", timeout=30)
    else:
        r = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    return r.text


def stare(html):
    mod = re.search(r'article:modified_time"\s+content="([^"]+)"', html)
    titlu = re.search(r"<title>(.*?)</title>", html, re.S | re.I)
    linkuri = sorted(set(re.findall(
        r'(?:src|href|data-src)="([^"]*(?:vk\.com|vkvideo|ok\.ru|youtube|youtu\.be|'
        r'dailymotion|player|embed|\.m3u8|\.mp4)[^"]*)"', html, re.I)))
    linkuri = [l for l in linkuri if "about:blank" not in l]
    return {
        "modificat": mod.group(1) if mod else "",
        "titlu": titlu.group(1).strip() if titlu else "",
        "video": linkuri,
    }


def descriere_schimbare(vechi, nou):
    parti = []
    if vechi["modificat"] != nou["modificat"]:
        parti.append(f"Ora modificarii: {nou['modificat'] or '?'}")
    if vechi["titlu"] != nou["titlu"]:
        parti.append(f"Titlu nou: {nou['titlu']}")
    adaugate = set(nou["video"]) - set(vechi["video"])
    scoase = set(vechi["video"]) - set(nou["video"])
    if adaugate:
        parti.append(f"Linkuri video noi: {len(adaugate)}")
    if scoase:
        parti.append(f"Linkuri video eliminate: {len(scoase)}")
    return "\n".join(parti)


def main():
    if not URL:
        raise SystemExit("Lipseste URL")
    sfarsit = time.time() + DURATA_MIN * 60
    ultima = None
    erori = 0
    alerta_eroare_trimisa = False

    while ultima is None and time.time() < sfarsit:
        try:
            ultima = stare(fetch(URL))
        except Exception as e:
            log(f"eroare la prima citire: {e}")
            time.sleep(15)
    if ultima is None:
        ntfy("Alerta pagina: site-ul nu raspunde", "Nu am putut citi pagina deloc.", tags="warning")
        return

    log(f"pornit: {ultima['modificat']} | {len(ultima['video'])} linkuri video")
    ntfy("Monitorizare pornita",
         f"Verific pagina la fiecare minut, timp de {DURATA_MIN // 60} ore.\n"
         f"Ultima modificare acum: {ultima['modificat'] or '?'}\n"
         f"Linkuri video: {len(ultima['video'])}",
         priority=3, tags="eyes")

    while time.time() < sfarsit:
        time.sleep(INTERVAL)
        try:
            noua = stare(fetch(URL))
            erori = 0
            alerta_eroare_trimisa = False
        except Exception as e:
            erori += 1
            log(f"eroare ({erori}): {e}")
            if erori >= 5 and not alerta_eroare_trimisa:
                ntfy("Alerta pagina: site-ul nu raspunde",
                     "5 verificari la rand au esuat. Continui sa incerc.", priority=3, tags="warning")
                alerta_eroare_trimisa = True
            continue

        if noua != ultima:
            detalii = descriere_schimbare(ultima, noua) or "Continutul s-a schimbat."
            log(f"MODIFICARE: {detalii}")
            ntfy("Pagina s-a modificat!", detalii + "\nApasa ca sa o deschizi.", priority=5, tags="rotating_light")
            ultima = noua
        else:
            log("fara schimbari")

    log("timpul s-a terminat")
    ntfy("Monitorizare oprita", "S-a terminat intervalul. Reporneste din GitHub Actions daca mai ai nevoie.",
         priority=2, tags="stop_sign")


if __name__ == "__main__":
    main()

"""Alerta: rezultatele analizelor de la Spitalul Sf. Constantin Brasov (TEO Health).

Ruleaza din 4 in 4 ore din GitHub Actions. Deschide pagina de rezultate intr-un
Chromium headless, completeaza codul cererii (CA) si codul de acces web, apasa
"Verifica rezultatele" si interpreteaza raspunsul portalului.

Confidentialitate (repo-ul este public, la fel si log-urile Actions):
  * codul de acces vine dintr-un secret GitHub, nu apare in cod;
  * textul rezultatelor nu se scrie niciodata in log, in notificare sau in repo;
  * state.json pastreaza doar statusul si un hash SHA-256 al raspunsului.
"""

import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from playwright.sync_api import sync_playwright

PORTAL_URL = os.environ.get("PORTAL_URL", "https://spitalulsfconstantin.ro/rezultate-analize/")
COD_CERERE = os.environ.get("COD_CERERE", "").strip()
COD_ACCES = os.environ.get("COD_ACCES", "").strip()
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")
NTFY_SERVER = os.environ.get("NTFY_SERVER", "https://ntfy.sh")
STATE_FILE = Path(os.environ.get("STATE_FILE", "state.json"))
DRY_RUN = os.environ.get("DRY_RUN") == "1"
VERBOSE = os.environ.get("VERBOSE") == "1"  # doar structura formularului, fara rezultate
DIAG = os.environ.get("DIAG") == "1"  # cod public al site-ului + cereri de retea (coduri mascate)
RUN_URL = os.environ.get("RUN_URL", "")

READY, PENDING, BAD_CODE, UNKNOWN, FAIL = "gata", "in_lucru", "cod_gresit", "necunoscut", "eroare"


def log(*a):
    print(*a, flush=True)


def plain(s):
    """Text mic, fara diacritice, spatii normalizate (pentru cautari)."""
    tr = str.maketrans("ăâîșşțţĂÂÎȘŞȚŢ", "aaissttaaisstt")
    return re.sub(r"\s+", " ", s.translate(tr).lower()).strip()


# ---------------------------------------------------------------- ntfy
def notify(title, message, priority=3, tags=None, click=None):
    payload = {"topic": NTFY_TOPIC, "title": title, "message": message,
               "priority": priority, "tags": tags or [], "click": click or PORTAL_URL}
    if DRY_RUN or not NTFY_TOPIC:
        log(f"[ntfy, nu trimit] {title}")
        return
    r = requests.post(NTFY_SERVER, data=json.dumps(payload).encode(), timeout=20)
    log(f"[ntfy] {title} -> {r.status_code}")


# ---------------------------------------------------------------- portal
PAT_BAD = r"incorect|invalid|gresit|eronat|nu exista|nu a fost gasit|nu au fost gasit|nu corespund|verificati (datele|codul)"
PAT_PENDING = (r"in lucru|in curs|in procesare|in asteptare|in prelucrare|nefinalizat|nevalidat|"
               r"nu (sunt|este) (inca )?(disponibil|gata|finalizat|validat)|partial|neeliberat")
PAT_READY = r"descarc|download|buletin|validat|finalizat|eliberat|rezultat(e|ele)? (disponibil|gata)|\.pdf"
CAPTCHA = "iframe[src*='recaptcha'], .g-recaptcha, iframe[src*='hcaptcha'], .h-captcha, .cf-turnstile, iframe[src*='turnstile']"


def page_snapshot(context):
    """Tot textul vizibil si toate link-urile din toate paginile si iframe-urile deschise."""
    lines, links = set(), set()
    for pg in context.pages:
        for fr in pg.frames:
            try:
                txt = fr.inner_text("body", timeout=5000)
                lines.update(l.strip() for l in txt.splitlines() if l.strip())
                for h in fr.eval_on_selector_all("a[href]", "els => els.map(e => e.href)"):
                    links.add(h)
            except Exception:
                pass
        links.add(pg.url)
    return lines, links


def first_visible(locators):
    for loc in locators:
        try:
            n = loc.count()
        except Exception:
            continue
        for i in range(n):
            el = loc.nth(i)
            try:
                if el.is_visible():
                    return el
            except Exception:
                pass
    return None


def find_form(page):
    """Gaseste cele doua campuri si butonul, dupa eticheta, placeholder sau pozitie."""
    button = first_visible([
        page.locator("#cmw-an-btn"),  # id-urile reale de pe site (dec. 2026)
        page.get_by_role("button", name=re.compile(r"verific", re.I)),
        page.locator("input[type=submit][value*='erific' i]"),
        page.locator("a:has-text('Verific')"),
    ])
    cerere = first_visible([
        page.locator("#cmw-nrCA"),
        page.get_by_label(re.compile(r"cod\s*cerere|cerere\s*analize|\bCA\b", re.I)),
        page.get_by_placeholder(re.compile(r"CA|cerere", re.I)),
    ])
    acces = first_visible([
        page.locator("#cmw-codAcces"),
        page.get_by_label(re.compile(r"cod\s*(de\s*)?acces|acces\s*web", re.I)),
        page.get_by_placeholder(re.compile(r"acces|parola|cod web", re.I)),
    ])
    if cerere is None or acces is None:
        # rezerva: primele doua campuri text vizibile din formularul cu butonul de verificare
        scope = page.locator("form:has-text('erific')")
        if not scope.count():
            scope = page.locator("body")
        fields = scope.first.locator(
            "input:not([type=hidden]):not([type=submit]):not([type=button])"
            ":not([type=checkbox]):not([type=radio]):not([type=search])")
        vis = [fields.nth(i) for i in range(fields.count()) if fields.nth(i).is_visible()]
        if len(vis) >= 2:
            cerere, acces = cerere or vis[0], acces or vis[1]
    return cerere, acces, button


def describe_form(page):
    """Pentru debug: structura formularului (fara date personale)."""
    for el in page.locator("input, button, select, textarea, form, iframe").all():
        try:
            info = el.evaluate("""e => [e.tagName, e.type||'', e.name||'', e.id||'',
                e.placeholder||'', (e.innerText||e.value||'').slice(0,40),
                e.action||e.src||'', e.method||''].join(' | ')""")
            log("  ", info)
        except Exception:
            pass


def try_once(browser, cod_cerere):
    context = browser.new_context(locale="ro-RO", user_agent=(
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"))
    page = context.new_page()
    page.goto(PORTAL_URL, wait_until="domcontentloaded", timeout=60000)
    try:
        page.wait_for_load_state("networkidle", timeout=20000)
    except Exception:
        pass
    for txt in ("Accept", "Accepta", "Accept toate", "Sunt de acord", "OK"):  # banner cookie
        b = page.get_by_role("button", name=re.compile(rf"^{txt}", re.I))
        if b.count() and b.first.is_visible():
            try:
                b.first.click(timeout=3000)
            except Exception:
                pass
            break

    if VERBOSE:
        log("Structura paginii:")
        describe_form(page)
    if page.locator(CAPTCHA).count():
        context.close()
        return FAIL, "", "portalul cere captcha"

    cerere, acces, button = find_form(page)
    if not (cerere and acces and button):
        context.close()
        return FAIL, "", f"nu gasesc formularul (cerere={bool(cerere)}, acces={bool(acces)}, buton={bool(button)})"

    before_lines, before_links = page_snapshot(context)
    net = []

    def mask(u):
        for secret in (COD_ACCES, cod_cerere, cod_cerere.upper().removeprefix("CA")):
            if secret:
                u = u.replace(secret, "***")
        return u[:200]

    context.on("response", lambda r: net.append(
        f"{r.request.method} {r.status} {r.request.resource_type} {mask(r.url)}"))
    cerere.fill(cod_cerere)
    acces.fill(COD_ACCES)
    for cb in page.locator("form:has-text('erific') input[type=checkbox]").all():
        try:
            if cb.is_visible() and not cb.is_checked():
                cb.check(timeout=3000)
        except Exception:
            pass
    button.click()

    # raspunsul poate veni in aceeasi pagina, intr-o pagina noua sau intr-un tab nou (ATLASmed)
    time.sleep(4)
    for pg in context.pages:
        try:
            pg.wait_for_load_state("networkidle", timeout=25000)
        except Exception:
            pass
    time.sleep(3)
    after_lines, after_links = page_snapshot(context)
    diag_js = ""
    if DIAG:
        try:
            diag_js = page.evaluate("""() => [...document.scripts].map(s => s.src ? 'SRC ' + s.src :
                (/cmw-an|codAcces|nrCA/.test(s.textContent) ? s.textContent : '')).filter(Boolean).join('\\n----\\n')""")
        except Exception as e:
            diag_js = f"(nu pot citi scripturile: {e})"
    context.close()
    if DIAG:
        log(f"[diag {'CA+' if cod_cerere.upper().startswith('CA') else ''}nr] cereri dupa click:")
        for n in net:
            if not re.search(r"google|facebook|gstatic|doubleclick|\\.(png|jpe?g|svg|webp|woff2?|css)(\\?|$)", n):
                log("   ", n)
        log("[diag] scripturi site:")
        log(diag_js[:15000])

    new_lines = sorted(after_lines - before_lines)
    new_links = sorted(after_links - before_links)
    body = "\n".join(new_lines + new_links)
    if not body.strip():
        log(f"Cod cerere varianta '{'CA+' if cod_cerere.upper().startswith('CA') else ''}nr': pagina nu s-a schimbat")
        return UNKNOWN, "", "pagina nu s-a schimbat dupa trimitere"

    t = plain(body)
    if re.search(PAT_BAD, t):
        status = BAD_CODE
    elif re.search(PAT_PENDING, t):
        status = PENDING
    elif re.search(PAT_READY, t) or any(".pdf" in l.lower() for l in new_links):
        status = READY
    else:
        status = UNKNOWN
    # hash doar pe text: link-urile/URL-urile pot contine token-uri care se schimba la fiecare rulare
    digest = hashlib.sha256("\n".join(new_lines).encode()).hexdigest()
    log(f"Cod cerere varianta '{'CA+' if cod_cerere.upper().startswith('CA') else ''}nr': "
        f"status={status}, {len(new_lines)} linii noi, {len(new_links)} link-uri noi, hash {digest[:10]}")
    return status, digest, ""


def check():
    variants = [COD_CERERE]
    if not COD_CERERE.upper().startswith("CA"):
        variants.append("CA" + COD_CERERE)  # pagina da exemplul "CA123456"
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("BROWSER_PATH") or None)
        try:
            result = None
            for v in variants:
                result = try_once(browser, v)
                if result[0] not in (BAD_CODE, UNKNOWN):
                    break
            return result
        finally:
            browser.close()


# ---------------------------------------------------------------- main
def main():
    if not COD_ACCES:
        # fara cod (secret nesetat): doar verific ca gasesc formularul pe site
        log("::warning::Lipseste secretul COD_ACCES_ANALIZE. Verific doar formularul.")
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.environ.get("BROWSER_PATH") or None)
            page = browser.new_page(locale="ro-RO")
            page.goto(PORTAL_URL, wait_until="domcontentloaded", timeout=60000)
            try:
                page.wait_for_load_state("networkidle", timeout=20000)
            except Exception:
                pass
            describe_form(page)
            c, a, b = find_form(page)
            log(f"Formular: cerere={bool(c)}, acces={bool(a)}, buton={bool(b)}, "
                f"captcha={bool(page.locator(CAPTCHA).count())}")
            browser.close()
        return
    if not COD_CERERE or not COD_ACCES:
        log("::warning::Lipseste COD_ACCES (secretul COD_ACCES_ANALIZE) sau COD_CERERE. Nu verific nimic.")
        return

    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    prev_status, prev_hash = state.get("status"), state.get("hash")

    try:
        status, digest, err = check()
    except Exception as e:  # noqa: BLE001
        status, digest, err = FAIL, "", f"{type(e).__name__}: {str(e)[:200]}"
    log(f"Rezultat: {status} {('(' + err + ')') if err else ''}")

    changed = status != prev_status or bool(digest and digest != prev_hash)
    run_link = RUN_URL or PORTAL_URL

    if status == FAIL:
        # eroare tehnica: anunt o singura data, pastrez ultimul status bun
        if not state.get("fail"):
            notify("Analize: verificarea automata a esuat",
                   f"{err}. Detalii in log-ul GitHub Actions.", priority=2, tags=["warning"], click=run_link)
        if not DRY_RUN:
            STATE_FILE.write_text(json.dumps({**state, "fail": True}, indent=2) + "\n")
        return

    if status == READY and changed:
        notify("Analizele sunt gata",
               "Rezultatele de la Spitalul Sf. Constantin par disponibile. "
               "Intra pe portal cu codul cererii (CA) si codul de acces de pe bon.",
               priority=4, tags=["white_check_mark"])
    elif status == PENDING and prev_status is None:
        notify("Monitorizare analize pornita",
               "Rezultatele nu sunt inca gata. Verific din 4 in 4 ore si te anunt cand apar.",
               priority=2, tags=["hourglass"])
    elif status == PENDING and changed:
        notify("Analize: s-a schimbat ceva pe portal",
               "Raspunsul portalului s-a modificat (posibil rezultate partiale). Merita o privire.",
               priority=3, tags=["eyes"])
    elif status == BAD_CODE and prev_status != BAD_CODE:
        notify("Analize: cod respins de portal",
               "Portalul spune ca datele de acces nu sunt corecte. Verifica secretul COD_ACCES_ANALIZE.",
               priority=3, tags=["warning"], click=run_link)
    elif status == UNKNOWN and changed:
        notify("Analize: raspuns neclar de la portal",
               "Nu pot interpreta raspunsul portalului. Verifica manual pe site.",
               priority=3, tags=["question"])

    new_state = {"status": status, "hash": digest or prev_hash, "fail": False,
                 "updated": datetime.now(timezone.utc).isoformat(timespec="minutes")}
    if not DRY_RUN and (changed or state.get("fail")):
        STATE_FILE.write_text(json.dumps(new_state, indent=2) + "\n")


if __name__ == "__main__":
    sys.exit(main())

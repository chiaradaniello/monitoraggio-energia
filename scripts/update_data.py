#!/usr/bin/env python3
"""
Script automatico di aggiornamento completo per data.json (GitHub Actions):
1. PUN giornaliero + domani + anno precedente dai PDF ufficiali GME
2. Sintesi mensile GME (Baseload mensile + prezzi zonali) e Prezzo medio per fasce
3. Report settimanale MGP/MTE GME (mercato a termine forward + settimane_gme)
4. Temperature regionali (previsioni 1-7 gg, 8-14 gg, storico mese corrente e anno precedente) + Milano live via Open-Meteo sulle coordinate delle stazioni aeroportuali ICAO
5. Ultime notizie energia dai feed RSS ANSA / QualEnergia
"""

from __future__ import annotations

import calendar
import io
import json
import re
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from html import unescape
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None  # type: ignore[assignment]

try:
    import pdfplumber
except ImportError:
    pdfplumber = None  # type: ignore[assignment]

DATA_PATH = Path("data.json")
UA = "Mozilla/5.0 (compatible; MonitoraggioEnergiaBot/2.1; +https://github.com)"

MESI_IT = [
    "Gennaio", "Febbraio", "Marzo", "Aprile", "Maggio", "Giugno",
    "Luglio", "Agosto", "Settembre", "Ottobre", "Novembre", "Dicembre",
]
MESI_SHORT = ["gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic"]

REQUIRED_KEYS = {
    "aggiornato", "oggi", "mensile", "giornaliero", "domani", "forward",
    "fasce_mese", "zone_mese", "meteo_am", "news", "fonti", "temp",
    "sensibilita", "temp_mese", "ipotesi", "avvisi", "controlli",
}

STATIONS: dict[str, tuple[float, float]] = {
    "aosta-valley": (45.7385, 7.3687),
    "piedmont": (45.2008, 7.6496),
    "liguria": (44.4133, 8.8375),
    "lombardy": (45.4451, 9.2767),
    "trentino-south-tyrol": (46.4602, 11.3264),
    "veneto": (45.5053, 12.3519),
    "friuli-venezia-giulia": (45.6495, 13.7768),
    "emilia-romagna": (44.5354, 11.2887),
    "tuscany": (43.8100, 11.2051),
    "marche": (43.6163, 13.3623),
    "umbria": (43.0959, 12.5132),
    "lazio": (41.7994, 12.5949),
    "abruzzo": (42.3498, 13.3995),
    "molise": (41.5603, 14.6627),
    "campania": (40.8860, 14.2908),
    "apulia": (41.1389, 16.7606),
    "basilicata": (40.6404, 15.8056),
    "calabria": (38.9054, 16.2423),
    "sicily": (38.1759, 13.0910),
    "sardinia": (39.2515, 9.0543),
}


def http_get(url: str, timeout: int = 20) -> bytes | None:
    req = Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    try:
        with urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            return resp.read()
    except (HTTPError, URLError, TimeoutError, OSError):
        return None


def pdf_text(data: bytes) -> str:
    if not PdfReader or not data or not data.startswith(b"%PDF"):
        return ""
    try:
        reader = PdfReader(io.BytesIO(data))
        return "\n".join((p.extract_text() or "") for p in reader.pages)
    except Exception:
        return ""


def parse_it_num(s: str) -> float | None:
    s = s.strip().replace(" ", "")
    if not s:
        return None
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return round(float(s), 2)
    except ValueError:
        return None


def add_months(ym: str, delta: int) -> str:
    y, m = map(int, ym.split("-"))
    total = (y * 12 + (m - 1)) + delta
    ny, nm = divmod(total, 12)
    return f"{ny:04d}-{nm + 1:02d}"


def days_in_month(ym: str) -> int:
    y, m = map(int, ym.split("-"))
    return calendar.monthrange(y, m)[1]


# ---------------- 1. GME GIORNALIERO ----------------
def gme_daily_urls(d: date) -> list[str]:
    ds = d.strftime("%Y%m%d")
    return [
        f"https://www.mercatoelettrico.org/Home/Esiti/Elettricita/MGP/Statistiche/Rapporti/moduleId/9436/controller/StatRapportiME/action/Download?report={ds}MgpReportGiornaliero.pdf",
        f"https://gme.mercatoelettrico.org/Portals/0/Documents/it-IT/{ds}MgpReportGiornaliero.pdf",
        f"https://www.mercatoelettrico.org/Portals/0/Documents/it-IT/{ds}MgpReportGiornaliero.pdf",
    ]


def parse_gme_daily_pdf(text: str) -> dict[str, float] | None:
    if not text or "PUN" not in text.upper():
        return None
    num_re = r"(\d{1,4}[.,]\d{2})"
    m_base = re.search(r"Baseload[^\d\n]{0,40}" + num_re, text, re.IGNORECASE)
    if not m_base:
        return None
    base = parse_it_num(m_base.group(1))
    if base is None or not (5.0 <= base <= 2000.0):
        return None
    out: dict[str, float] = {"v": base}
    m_peak = re.search(r"Peak\s*(?:load)?[^\d\n]{0,40}" + num_re, text, re.IGNORECASE)
    m_off = re.search(r"Off[-\s]*Peak(?:\s*load)?[^\d\n]{0,40}" + num_re, text, re.IGNORECASE)
    if m_peak:
        pv = parse_it_num(m_peak.group(1))
        if pv is not None:
            out["peak"] = pv
    if m_off:
        ov = parse_it_num(m_off.group(1))
        if ov is not None:
            out["offpeak"] = ov
    return out


def fetch_gme_daily_for_date(d: date) -> dict[str, float] | None:
    for u in gme_daily_urls(d):
        raw = http_get(u, timeout=18)
        if raw and raw.startswith(b"%PDF"):
            parsed = parse_gme_daily_pdf(pdf_text(raw))
            if parsed:
                return parsed
    return None


def update_gme_daily(raw: dict, today: date) -> tuple[bool, str]:
    if not PdfReader:
        return False, "pypdf non installato; PUN giornaliero non aggiornato."

    g_list: list[dict] = raw.get("giornaliero") or []
    by_d: dict[str, dict] = {x["d"]: x for x in g_list if isinstance(x, dict) and "d" in x}

    last_str = max(by_d.keys()) if by_d else (today - timedelta(days=15)).isoformat()
    start_d = max(date.fromisoformat(last_str) + timedelta(days=1), today - timedelta(days=40))

    added_days: list[str] = []
    cur = start_d
    while cur <= today:
        ds = cur.isoformat()
        if ds not in by_d:
            res = fetch_gme_daily_for_date(cur)
            if res:
                by_d[ds] = {"d": ds, "v": res["v"], "s": "gme"}
                added_days.append(f"{ds}={res['v']}")
        cur += timedelta(days=1)

    sorted_g = [by_d[k] for k in sorted(by_d.keys())][-65:]
    if sorted_g:
        raw["giornaliero"] = sorted_g
        latest_d = sorted_g[-1]["d"].replace("-", "")
        raw.setdefault("fonti", {}).setdefault("gme_giornaliero", {})["url"] = (
            f"https://www.mercatoelettrico.org/Home/Esiti/Elettricita/MGP/Statistiche/Rapporti/"
            f"moduleId/9436/controller/StatRapportiME/action/Download?report={latest_d}MgpReportGiornaliero.pdf"
        )

    tomorrow = today + timedelta(days=1)
    tom_res = fetch_gme_daily_for_date(tomorrow)
    if tom_res:
        raw["domani"] = {
            "d": tomorrow.isoformat(),
            "v": tom_res["v"],
            "peak": tom_res.get("peak", tom_res["v"]),
            "offpeak": tom_res.get("offpeak", tom_res["v"]),
        }
        tom_note = f", domani {tomorrow.isoformat()}={tom_res['v']}"
    else:
        old_tom = raw.get("domani")
        if isinstance(old_tom, dict) and old_tom.get("d") == today.isoformat() and today.isoformat() not in by_d:
            by_d[today.isoformat()] = {"d": today.isoformat(), "v": old_tom["v"], "s": "gme"}
            raw["giornaliero"] = [by_d[k] for k in sorted(by_d.keys())][-65:]
        tom_note = f" (report di domani {tomorrow.isoformat()} non ancora pubblicato)"

    ly_list: list[dict] = raw.get("giornaliero_ly") or []
    ly_by_d: dict[str, dict] = {x["d"]: x for x in ly_list if isinstance(x, dict) and "d" in x}
    check_dates = [date.fromisoformat(x["d"]) for x in raw["giornaliero"][-32:]] + [tomorrow]
    for cd in check_dates:
        ly_d = cd - timedelta(days=364)
        lds = ly_d.isoformat()
        if lds not in ly_by_d:
            lres = fetch_gme_daily_for_date(ly_d)
            if lres:
                ly_by_d[lds] = {"d": lds, "v": lres["v"], "s": "gme"}
    if ly_by_d:
        raw["giornaliero_ly"] = [ly_by_d[k] for k in sorted(ly_by_d.keys())][-90:]

    has_today = today.isoformat() in by_d
    nota = (
        f"Giorni aggiunti: {len(added_days)} ({ ', '.join(added_days[-5:]) if added_days else 'nessuno nuovo' })"
        f"{tom_note}."
    )
    return has_today or bool(added_days), nota


# ---------------- 2. GME MENSILE & FASCE ----------------
def update_gme_monthly(raw: dict, today: date) -> tuple[bool, str, list[str]]:
    avvisi: list[str] = []
    if not PdfReader:
        return False, "pypdf non installato.", avvisi

    cur_ym = today.strftime("%Y-%m")
    prev_ym = add_months(cur_ym, -1)
    mensile: list[dict] = raw.get("mensile") or []
    m_by_k: dict[str, float] = {x["m"]: x["v"] for x in mensile if isinstance(x, dict) and "m" in x}

    notes: list[str] = []
    ok_monthly = True

    for target_ym in [add_months(cur_ym, -2), prev_ym]:
        if target_ym in m_by_k and raw.get("zone_mese", {}).get("m", "") >= target_ym:
            continue
        ym_compact = target_ym.replace("-", "")
        urls = [
            f"https://gme.mercatoelettrico.org/Portals/0/Documents/it-IT/{ym_compact}_Dati_di_sintesi_mensile.pdf",
            f"https://www.mercatoelettrico.org/Portals/0/Documents/it-IT/{ym_compact}_Dati_di_sintesi_mensile.pdf",
        ]
        pdf_bytes = None
        used_url = urls[0]
        for u in urls:
            b = http_get(u, timeout=20)
            if b and b.startswith(b"%PDF"):
                pdf_bytes = b
                used_url = u
                break

        if pdf_bytes:
            txt = pdf_text(pdf_bytes)
            m_bl = re.search(r"Baseload[^\d\n]{0,40}(\d{1,4}[.,]\d{2})", txt, re.IGNORECASE)
            if m_bl:
                val = parse_it_num(m_bl.group(1))
                if val and 10.0 <= val <= 2000.0:
                    m_by_k[target_ym] = val
                    y_s, m_s = target_ym.split("-")
                    m_name = MESI_IT[int(m_s) - 1].lower()
                    raw.setdefault("fonti", {})["gme_mensile"] = {
                        "nome": f"GME · Dati di sintesi mensile, {m_name} {y_s}",
                        "url": used_url,
                        "tipo": "ufficiale",
                    }
                    notes.append(f"Sintesi {target_ym}={val}")

            zone_names = ["Nord", "Centro Nord", "Centro Sud", "Sud", "Calabria", "Sicilia", "Sardegna"]
            z_sec = re.search(r"Prezzo\s+zonale(.{0,2500})", txt, re.IGNORECASE | re.DOTALL)
            if z_sec:
                z_bl = re.search(r"Baseload((?:\s+\d{1,4}[.,]\d{2}){7})", z_sec.group(1), re.IGNORECASE)
                if z_bl:
                    nums = [parse_it_num(x) for x in re.findall(r"\d{1,4}[.,]\d{2}", z_bl.group(1))]
                    if len(nums) == 7 and all(n is not None for n in nums):
                        raw["zone_mese"] = {
                            "m": target_ym,
                            "zone": [{"z": zn, "v": nv} for zn, nv in zip(zone_names, nums)],
                        }
                        notes.append(f"Zone {target_ym} aggiornate")
        else:
            if target_ym == prev_ym and target_ym not in m_by_k:
                y_s, m_s = target_ym.split("-")
                m_name = MESI_IT[int(m_s) - 1].lower()
                avvisi.append(
                    f"GME: la sintesi mensile di {m_name} {y_s} non risulta ancora pubblicata; "
                    f"il grafico mensile usa la media provvisoria dei report giornalieri."
                )
                if today.day > 12:
                    ok_monthly = False
                notes.append(f"Sintesi {target_ym} non ancora pubblicata sul sito GME")

    raw["mensile"] = [{"m": k, "v": m_by_k[k]} for k in sorted(m_by_k.keys())]

    if raw.get("fasce_mese", {}).get("m") != prev_ym:
        y_s, m_s = prev_ym.split("-")
        m_cap = MESI_IT[int(m_s) - 1]
        cy, cm = cur_ym.split("-")
        candidates = [
            f"https://gme.mercatoelettrico.org/Portals/0/Documents/it-IT/{cy}{cm}{day:02d}Prezzomedioperfasce{m_cap}{y_s}.pdf"
            for day in range(1, 10)
        ] + [
            f"https://www.mercatoelettrico.org/Portals/0/Documents/it-IT/{cy}{cm}{day:02d}Prezzomedioperfasce{m_cap}{y_s}.pdf"
            for day in range(1, 10)
        ]
        for cu in candidates:
            b = http_get(cu, timeout=12)
            if b and b.startswith(b"%PDF"):
                ftxt = pdf_text(b)
                f1 = re.search(r"\bF1\b[^\d\n]{0,30}(\d{1,4}[.,]\d{2})", ftxt)
                f2 = re.search(r"\bF2\b[^\d\n]{0,30}(\d{1,4}[.,]\d{2})", ftxt)
                f3 = re.search(r"\bF3\b[^\d\n]{0,30}(\d{1,4}[.,]\d{2})", ftxt)
                if f1 and f2 and f3:
                    v1, v2, v3 = parse_it_num(f1.group(1)), parse_it_num(f2.group(1)), parse_it_num(f3.group(1))
                    if v1 and v2 and v3:
                        raw["fasce_mese"] = {
                            "m": prev_ym,
                            "F1": {"v": v1, "ore": raw.get("fasce_mese", {}).get("F1", {}).get("ore", 200)},
                            "F2": {"v": v2, "ore": raw.get("fasce_mese", {}).get("F2", {}).get("ore", 160)},
                            "F3": {"v": v3, "ore": raw.get("fasce_mese", {}).get("F3", {}).get("ore", 360)},
                        }
                        raw.setdefault("fonti", {})["gme_fasce"] = {
                            "nome": f"GME · Prezzo medio per fasce, {m_cap.lower()} {y_s}",
                            "url": cu,
                            "tipo": "ufficiale",
                        }
                        notes.append(f"Fasce {prev_ym} aggiornate")
                break

    if not notes:
        notes.append(f"Dati mensili già allineati fino a {max(m_by_k.keys())}.")
    return ok_monthly, "; ".join(notes), avvisi


# ---------------- 3. GME SETTIMANALE (FORWARD MTE) ----------------

def _extract_mte_prices_pdfplumber(pdf_bytes: bytes) -> dict[str, float]:
    """Estrae i Prezzi di controllo (€/MWh) dalla tabella MTE usando pdfplumber se disponibile."""
    if not pdfplumber or not pdf_bytes:
        return {}
    prices: dict[str, float] = {}
    code_re = re.compile(r"\b(BL-(?:M-\d{4}-\d{2}|Q-\d{4}-\d{2}|Y-\d{4}))\b", re.IGNORECASE)
    try:
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            for page in pdf.pages:
                tables = page.extract_tables() or []
                for tbl in tables:
                    for row in tbl:
                        if not row:
                            continue
                        cells = [re.sub(r"\s+", " ", (c or "")).strip() for c in row]
                        row_txt = " ".join(cells)
                        m = code_re.search(row_txt)
                        if not m:
                            continue
                        code = m.group(1).upper()
                        if code in prices:
                            continue
                        for c in cells:
                            if "%" in c:
                                continue
                            if re.fullmatch(r"\d{1,3}(?:,\d{2})", c) or re.fullmatch(r"\d{1,3}(?:\.\d{2})", c):
                                val = parse_it_num(c)
                                if val is not None and 30.0 <= val <= 500.0:
                                    prices[code] = val
                                    break
    except Exception:
        return {}
    return prices


REPORTS_INDEX_URLS = [
    "https://www.mercatoelettrico.org/it-it/Home/Esiti/Elettricita/MGP/Statistiche/Rapporti",
    "https://www.mercatoelettrico.org/Home/Esiti/Elettricita/MGP/Statistiche/Rapporti",
]


def _discover_weekly_pdf_urls() -> list[tuple[date, int, str]]:
    """Estrae eventuali URL PDF settimanali (es. 20261221MGPreportsettimanale51.pdf) dalla pagina indice GME."""
    discovered: list[tuple[date, int, str]] = []
    seen: set[str] = set()
    for idx_url in REPORTS_INDEX_URLS:
        html_bytes = http_get(idx_url, timeout=15)
        if not html_bytes:
            continue
        html = unescape(html_bytes.decode("utf-8", errors="ignore"))
        for m in re.finditer(
            r"""(?:href=["'])?([^"'\s<>]*?(\d{8})MGPreportsettimanale0?(\d{1,2})\.pdf[^"'\s<>]*)""",
            html,
            re.IGNORECASE,
        ):
            raw_u, ds, w_s = m.group(1), m.group(2), m.group(3)
            if raw_u.startswith("/"):
                full_u = "https://www.mercatoelettrico.org" + raw_u
            elif raw_u.startswith("http"):
                full_u = raw_u
            else:
                full_u = "https://www.mercatoelettrico.org/Portals/0/Documents/it-IT/" + raw_u
            if full_u in seen:
                continue
            seen.add(full_u)
            try:
                pub_d = date(int(ds[:4]), int(ds[4:6]), int(ds[6:8]))
                discovered.append((pub_d, int(w_s), full_u))
            except ValueError:
                continue
    discovered.sort(key=lambda x: (x[1], x[0]))
    return discovered


def _weekly_candidate_urls(pub_d: date, w: int) -> list[str]:
    ds = pub_d.strftime("%Y%m%d")
    yy = pub_d.strftime("%y")
    names = [
        f"{ds}MGPreportsettimanale{w:02d}.pdf",
        f"{ds}MGPreportsettimanale{w}.pdf",
        f"{ds}MGPreportsettimanale{w:02d}_{pub_d.year}.pdf",
        f"{ds}MGPreportsettimanale{w:02d}_{yy}.pdf",
    ]
    urls: list[str] = []
    for host in ("https://www.mercatoelettrico.org", "https://gme.mercatoelettrico.org"):
        for nm in names:
            urls.append(f"{host}/Portals/0/Documents/it-IT/{nm}")
    return urls


def update_gme_weekly(raw: dict, today: date) -> tuple[bool, str]:
    if not PdfReader:
        return False, "pypdf non installato."

    fw = raw.get("forward") or {}
    cur_week = int(fw.get("settimana") or 0)
    old_pub = str(fw.get("pubblicato") or "")
    old_url = raw.get("fonti", {}).get("gme_settimanale", {}).get("url", "")
    old_nome = raw.get("fonti", {}).get("gme_settimanale", {}).get("nome", "")

    prev_prices: dict[str, float] = {}
    for p in (fw.get("prodotti") or []):
        if isinstance(p, dict) and isinstance(p.get("v"), (int, float)):
            code = p.get("code") or (f"BL-M-{p['m']}" if p.get("m") else "")
            if code:
                prev_prices[code] = float(p["v"])

    _, iso_w, _ = today.isocalendar()
    candidates_queue: list[tuple[date, int, str]] = []
    seen_urls: set[str] = set()

    def add_candidate(pub_d: date, w: int, u: str) -> None:
        if u in seen_urls:
            return
        has_bad_prices = any(
            isinstance(p, dict)
            and isinstance(p.get("v"), (int, float))
            and not (30.0 <= float(p["v"]) <= 500.0)
            for p in (fw.get("prodotti") or [])
        )
        has_bad_wk = any(
            isinstance(x, dict)
            and x.get("w") == w
            and isinstance(x.get("v"), (int, float))
            and not (30.0 <= float(x["v"]) <= 500.0)
            for x in (raw.get("settimane_gme") or [])
        )
        repair_cur = (w == cur_week and (has_bad_prices or has_bad_wk))
        if w < cur_week:
            return
        if w == cur_week and old_pub and pub_d.isoformat() <= old_pub and not repair_cur:
            return
        seen_urls.add(u)
        candidates_queue.append((pub_d, w, u))

    # 1) Link scoperti dall'indice GME
    for pub_d, w, u in _discover_weekly_pdf_urls():
        add_candidate(pub_d, w, u)

    # 2) Priorità assoluta: lunedì delle ultime 4 settimane per le settimane successive a cur_week
    target_weeks = sorted(
        {w for w in (iso_w, max(1, iso_w - 1), cur_week + 1, cur_week + 2, cur_week + 3) if w > cur_week},
        reverse=True,
    )
    for back in range(0, 28):
        cand_d = today - timedelta(days=back)
        if cand_d.weekday() != 0:
            continue
        for w in target_weeks:
            for u in _weekly_candidate_urls(cand_d, w):
                add_candidate(cand_d, w, u)

    # 3) Fallback compatto su altri giorni solo per le 2 settimane più recenti
    for back in range(0, 10):
        cand_d = today - timedelta(days=back)
        if cand_d.weekday() == 0:
            continue
        for w in target_weeks[:2]:
            for u in _weekly_candidate_urls(cand_d, w):
                add_candidate(cand_d, w, u)

    candidates_queue.sort(key=lambda item: (item[1], item[0], 0 if "www.mercatoelettrico.org" in item[2] else 1))

    cur_ym = today.strftime("%Y-%m")
    m_targets = [add_months(cur_ym, 1), add_months(cur_ym, 2), add_months(cur_ym, 3)]
    q_start = add_months(cur_ym, 4)
    qy, qm = map(int, q_start.split("-"))
    q_num = (qm - 1) // 3 + 1
    q_months = [f"{qy:04d}-{(q_num - 1) * 3 + i:02d}" for i in (1, 2, 3)]
    q_code = f"BL-Q-{qy:04d}-{q_num:02d}"
    mc_code = f"BL-M-{cur_ym}"

    found_new = False
    notes: list[str] = []
    tried_count = 0
    processed_weeks: set[tuple[int, str]] = set()

    def parse_mte_row_prices(txt: str) -> dict[str, float]:
        """Estrae il Prezzo di controllo (€/MWh) riga per riga dalla tabella MTE Baseload."""
        prices: dict[str, float] = {}
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in txt.splitlines() if ln.strip()]
        code_re = re.compile(r"\b(BL-(?:M-\d{4}-\d{2}|Q-\d{4}-\d{2}|Y-\d{4}))\b", re.IGNORECASE)
        num_re = re.compile(r"(?<!\d)(\d{1,3}(?:[.,]\d{2}))(?!\d)")

        for i, ln in enumerate(lines):
            m = code_re.search(ln)
            if not m:
                continue
            code = m.group(1).upper()
            if code in prices:
                continue
            combined = ln[m.end():]
            if i + 1 < len(lines) and not code_re.search(lines[i + 1]):
                combined += " " + lines[i + 1]
            combined_no_pct = re.sub(r"\d+[.,]\d+\s*%", " ", combined)
            candidates_v: list[float] = []
            for tok in re.findall(r"(?<!\d)\d{1,4}(?:[.,]\d{1,3})?(?!\d)", combined_no_pct):
                if re.fullmatch(r"\d{1,3}\.\d{3}", tok):
                    continue
                if not re.fullmatch(r"\d{1,3},\d{2}", tok) and not re.fullmatch(r"\d{1,3}\.\d{2}", tok):
                    continue
                val = parse_it_num(tok)
                if val is not None and 30.0 <= val <= 500.0:
                    candidates_v.append(val)
            if candidates_v:
                prices[code] = candidates_v[0]

        # Fallback per tabelle MTE in cui pypdf separa i codici BL-* dai prezzi di controllo
        target_codes = [f"BL-M-{m_ym}" for m_ym in m_targets] + [q_code, mc_code]
        missing_codes = [c for c in target_codes if c not in prices]
        if missing_codes:
            flat_txt = re.sub(r"\s+", " ", txt)
            mte_anchor = re.search(r"\bMTE\b|Prezzo\s+di\s+controllo|BL-M-\d{4}-\d{2}", flat_txt, re.IGNORECASE)
            if mte_anchor:
                win = flat_txt[max(0, mte_anchor.start() - 150): mte_anchor.end() + 4500]
                win_no_pct = re.sub(r"\d+[.,]\d+\s*%", " ", win)
                nums_win: list[float] = []
                for tok in re.findall(r"(?<!\d)\d{1,4}(?:[.,]\d{1,3})?(?!\d)", win_no_pct):
                    if re.fullmatch(r"\d{1,3}\.\d{3}", tok):
                        continue
                    if not re.fullmatch(r"\d{1,3},\d{2}", tok) and not re.fullmatch(r"\d{1,3}\.\d{2}", tok):
                        continue
                    val = parse_it_num(tok)
                    if val is not None and 30.0 <= val <= 500.0:
                        nums_win.append(val)
                present_in_win = [c for c in target_codes if re.search(re.escape(c), win, re.IGNORECASE)]
                if present_in_win and len(nums_win) >= len(present_in_win):
                    # Allinea i codici mancanti usando una sequenza contigua plausibile
                    for idx_c, c in enumerate(present_in_win):
                        if c not in prices and idx_c < len(nums_win):
                            prices[c] = nums_win[idx_c]
        return prices

    for pub_date, w, used_url in candidates_queue:
        has_bad_prices = any(
            isinstance(p, dict)
            and isinstance(p.get("v"), (int, float))
            and not (30.0 <= float(p["v"]) <= 500.0)
            for p in (fw.get("prodotti") or [])
        )
        has_bad_wk = any(
            isinstance(x, dict)
            and x.get("w") == w
            and isinstance(x.get("v"), (int, float))
            and not (30.0 <= float(x["v"]) <= 500.0)
            for x in (raw.get("settimane_gme") or [])
        )
        repair_cur = (w == cur_week and (has_bad_prices or has_bad_wk))
        if w < cur_week:
            continue
        if w == cur_week and old_pub and pub_date.isoformat() <= old_pub and not repair_cur:
            continue
        wk_key = (w, pub_date.isoformat())
        if wk_key in processed_weeks:
            continue

        tried_count += 1
        pdf_bytes = http_get(used_url, timeout=10)
        if not (pdf_bytes and pdf_bytes.startswith(b"%PDF")):
            continue

        txt = pdf_text(pdf_bytes)
        if not txt:
            continue

        extracted = _extract_mte_prices_pdfplumber(pdf_bytes)
        if not extracted:
            extracted = parse_mte_row_prices(txt)
        new_prodotti = []

        for m_ym in m_targets:
            code = f"BL-M-{m_ym}"
            if code in extracted:
                val = extracted[code]
                yy, mm = map(int, m_ym.split("-"))
                new_prodotti.append({
                    "p": f"{MESI_IT[mm - 1]} {yy}",
                    "k": "M",
                    "m": m_ym,
                    "code": code,
                    "v": val,
                    "prev": prev_prices.get(code, val),
                })

        if q_code in extracted:
            val = extracted[q_code]
            new_prodotti.append({
                "p": f"Q{q_num} {qy}",
                "k": "Q",
                "mesi": q_months,
                "code": q_code,
                "v": val,
                "prev": prev_prices.get(q_code, val),
            })

        mc_val = extracted.get(mc_code)

        if not new_prodotti:
            sample_lines = [
                ln for ln in (re.sub(r"[ \t]+", " ", x).strip() for x in txt.splitlines())
                if ln and ("BL-" in ln or "2027-" in ln or "Prezzo di controllo" in ln)
            ][:8]
            print(f"[weekly-skip] w={w} len={len(txt)} url={used_url} extracted_keys={list(extracted.keys())}")
            print(f"[weekly-sample] {' || '.join(sample_lines)[:450]!r}")
            continue

        processed_weeks.add(wk_key)

        if old_url and old_url != used_url:
            raw.setdefault("fonti", {})["gme_settimanale_prev"] = {
                "nome": old_nome,
                "url": old_url,
                "tipo": "ufficiale",
            }
        fw["settimana"] = w
        fw["pubblicato"] = pub_date.isoformat()
        fw["prodotti"] = new_prodotti
        if mc_val is not None:
            fw["mese_corrente"] = {
                "m": cur_ym,
                "v": mc_val,
                "code": mc_code,
                "settimana": w,
            }
        raw["forward"] = fw

        wk_list = raw.setdefault("settimane_gme", [])
        if isinstance(wk_list, list):
            mon_end_s = (pub_date - timedelta(days=pub_date.weekday() + 1)).isoformat()
            mon_start_s = (pub_date - timedelta(days=pub_date.weekday() + 7)).isoformat()
            bl_cur = mc_val if mc_val is not None else new_prodotti[0]["v"]
            if 30.0 <= bl_cur <= 500.0:
                entry = {"w": w, "dal": mon_start_s, "al": mon_end_s, "v": bl_cur}
                wk_list = [x for x in wk_list if not (isinstance(x, dict) and x.get("w") == w)]
                wk_list.append(entry)
                wk_list.sort(key=lambda x: x.get("w", 0))
                raw["settimane_gme"] = wk_list

        mon_end = pub_date - timedelta(days=pub_date.weekday() + 1)
        mon_start = mon_end - timedelta(days=6)
        span = f"{mon_start.day} {MESI_SHORT[mon_start.month - 1]}–{mon_end.day} {MESI_SHORT[mon_end.month - 1]}"
        raw.setdefault("fonti", {})["gme_settimanale"] = {
            "nome": f"GME · Report settimanale MGP/MTE n. {w}/{pub_date.year} ({span})",
            "url": used_url,
            "tipo": "ufficiale",
        }
        old_url = used_url
        old_nome = raw["fonti"]["gme_settimanale"]["nome"]
        prev_prices = {p["code"]: p["v"] for p in new_prodotti}
        cur_week = w
        old_pub = pub_date.isoformat()
        found_new = True
        notes.append(f"Aggiornato report settimanale n. {w} ({pub_date.isoformat()}, {len(new_prodotti)} prodotti)")

    if not found_new:
        msg = (
            f"Nessun nuovo PDF settimanale trovato (mantenuto n. {cur_week}, "
            f"pubblicato {old_pub or 'n.d.'}; URL tentati: {tried_count})."
        )
        print(f"[weekly] {msg}")
        return False, msg

    bad_after = [
        p.get("code")
        for p in (raw.get("forward", {}).get("prodotti") or [])
        if isinstance(p, dict)
        and isinstance(p.get("v"), (int, float))
        and not (30.0 <= float(p["v"]) <= 500.0)
    ]
    summary = "; ".join(notes)
    if bad_after:
        msg = f"{summary} (ATTENZIONE: valori fuori scala su {', '.join(str(x) for x in bad_after)})"
        print(f"[weekly] {msg}")
        return False, msg
    print(f"[weekly] {summary}")
    return True, summary


# ---------------- 4. METEO REGIONALE + MILANO LIVE (OPEN-METEO) ----------------
def fetch_open_meteo_batch(coords: list[tuple[float, float]], params: dict) -> list[dict] | None:
    lats = ",".join(f"{lat:.4f}" for lat, _ in coords)
    lons = ",".join(f"{lon:.4f}" for _, lon in coords)
    q = {"latitude": lats, "longitude": lons, "timezone": "Europe/Rome"}
    q.update(params)
    url = "https://api.open-meteo.com/v1/forecast?" + urlencode(q)
    b = http_get(url, timeout=25)
    if not b:
        return None
    try:
        data = json.loads(b.decode("utf-8"))
        return data if isinstance(data, list) else [data]
    except json.JSONDecodeError:
        return None


def fetch_open_meteo_archive_batch(coords: list[tuple[float, float]], start_d: date, end_d: date) -> list[dict] | None:
    lats = ",".join(f"{lat:.4f}" for lat, _ in coords)
    lons = ",".join(f"{lon:.4f}" for _, lon in coords)
    q = {
        "latitude": lats,
        "longitude": lons,
        "start_date": start_d.isoformat(),
        "end_date": end_d.isoformat(),
        "daily": "temperature_2m_min,temperature_2m_max",
        "timezone": "Europe/Rome",
    }
    url = "https://archive-api.open-meteo.com/v1/archive?" + urlencode(q)
    b = http_get(url, timeout=25)
    if not b:
        return None
    try:
        data = json.loads(b.decode("utf-8"))
        return data if isinstance(data, list) else [data]
    except json.JSONDecodeError:
        return None


def update_temperatures(raw: dict, today: date, now_iso: str) -> tuple[bool, str]:
    reg_block = raw.get("temp", {}).get("regioni") or {}
    reg_ids = [rid for rid in STATIONS.keys() if rid in reg_block]
    coords = [STATIONS[rid] for rid in reg_ids]

    fc_list = fetch_open_meteo_batch(
        coords,
        {
            "current": "temperature_2m",
            "daily": "temperature_2m_min,temperature_2m_max",
            "past_days": 31,
            "forecast_days": 14,
        },
    )
    if not fc_list or len(fc_list) != len(reg_ids):
        return False, "Open-Meteo forecast non raggiungibile; mantenute ultime temperature valide."

    try:
        ly_today = today.replace(year=today.year - 1)
    except ValueError:
        ly_today = today - timedelta(days=365)

    ly_start = date(ly_today.year, ly_today.month, 1)
    next_m_ym = add_months(today.strftime("%Y-%m"), 1)
    nmy, nmm = map(int, next_m_ym.split("-"))
    ly_next_end = date(nmy - 1, nmm, calendar.monthrange(nmy - 1, nmm)[1])

    arc_list = fetch_open_meteo_archive_batch(coords, ly_start, ly_next_end)

    temp_obj = raw.setdefault("temp", {})
    temp_obj["dal"] = today.isoformat()
    temp_obj["dal_ly"] = ly_today.isoformat()

    cur_ym = today.strftime("%Y-%m")
    tm_obj = raw.setdefault("temp_mese", {})
    month_changed = tm_obj.get("mese") != cur_ym
    tm_obj["mese"] = cur_ym
    yesterday = today - timedelta(days=1)
    tm_obj["fino_al"] = yesterday.isoformat() if today.day > 1 else cur_ym + "-01"

    tp_stazioni: dict[str, list[list[float]]] = {}
    prox_y25: dict[str, list[list[float]]] = raw.get("temp_prox", {}).get("y25", {}) if not month_changed else {}

    milano_live: float | None = None

    for idx, rid in enumerate(reg_ids):
        item = fc_list[idx]
        daily = item.get("daily") or {}
        times = daily.get("time") or []
        tmins = daily.get("temperature_2m_min") or []
        tmaxs = daily.get("temperature_2m_max") or []
        by_date = {
            t: [round(float(mn), 1), round(float(mx), 1)]
            for t, mn, mx in zip(times, tmins, tmaxs)
            if mn is not None and mx is not None
        }

        if rid == "lombardy":
            cur_t = (item.get("current") or {}).get("temperature_2m")
            if isinstance(cur_t, (int, float)):
                milano_live = round(float(cur_t), 1)
                temp_obj["attuale_c"] = milano_live
                td_pair = by_date.get(today.isoformat())
                if td_pair:
                    temp_obj["min_oggi_c"] = round(td_pair[0])
                    temp_obj["max_oggi_c"] = round(td_pair[1])
                temp_obj["fonte_meteo"] = "Open-Meteo"
                temp_obj["aggiornato_meteo"] = now_iso

        fc7: list[list[int]] = []
        for k in range(7):
            ds = (today + timedelta(days=k)).isoformat()
            pair = by_date.get(ds)
            if pair:
                fc7.append([round(pair[0]), round(pair[1])])
        if len(fc7) == 7:
            reg_block[rid]["fc"] = fc7

        if rid in (raw.get("temp_prev", {}).get("stazioni") or {}) or reg_block[rid].get("ok"):
            fc8_14: list[list[int]] = []
            for k in range(7, 14):
                ds = (today + timedelta(days=k)).isoformat()
                pair = by_date.get(ds)
                if pair:
                    fc8_14.append([round(pair[0]), round(pair[1])])
            if len(fc8_14) == 7:
                tp_stazioni[rid] = fc8_14

        tm_regs = tm_obj.setdefault("regioni", {})
        if rid in tm_regs:
            y26_days: list[list[float]] = []
            for day_num in range(1, today.day):
                ds = f"{cur_ym}-{day_num:02d}"
                pair = by_date.get(ds)
                if pair:
                    y26_days.append([round(pair[0]), round(pair[1])])
            tm_regs[rid]["y26"] = y26_days

        if arc_list and idx < len(arc_list):
            adaily = arc_list[idx].get("daily") or {}
            atimes = adaily.get("time") or []
            amins = adaily.get("temperature_2m_min") or []
            amaxs = adaily.get("temperature_2m_max") or []
            aby_date = {
                t: [round(float(mn)), round(float(mx))]
                for t, mn, mx in zip(atimes, amins, amaxs)
                if mn is not None and mx is not None
            }
            if reg_block[rid].get("ok"):
                ly7 = []
                for k in range(7):
                    lds = (ly_today + timedelta(days=k)).isoformat()
                    if lds in aby_date:
                        ly7.append(aby_date[lds])
                if len(ly7) == 7:
                    reg_block[rid]["ly"] = ly7

            if rid in tm_regs and (month_changed or not tm_regs[rid].get("y25")):
                ly_cur_ym = f"{today.year - 1:04d}-{today.month:02d}"
                nd_ly = days_in_month(ly_cur_ym)
                y25_month = [
                    aby_date[f"{ly_cur_ym}-{d_i:02d}"]
                    for d_i in range(1, nd_ly + 1)
                    if f"{ly_cur_ym}-{d_i:02d}" in aby_date
                ]
                if len(y25_month) == nd_ly:
                    tm_regs[rid]["y25"] = y25_month

            if rid in tm_regs:
                ly_next_ym = f"{nmy - 1:04d}-{nmm:02d}"
                nd_nly = days_in_month(ly_next_ym)
                y25_next = [
                    aby_date[f"{ly_next_ym}-{d_i:02d}"]
                    for d_i in range(1, nd_nly + 1)
                    if f"{ly_next_ym}-{d_i:02d}" in aby_date
                ]
                if len(y25_next) == nd_nly:
                    prox_y25[rid] = y25_next

    if tp_stazioni:
        raw["temp_prev"] = {
            "letto": today.isoformat(),
            "dal": (today + timedelta(days=7)).isoformat(),
            "fonte": f"Open-Meteo, previsione 8-14 giorni sulle stazioni regionali, aggiornamento del {today.isoformat()}",
            "stazioni": tp_stazioni,
        }

    if prox_y25:
        raw["temp_prox"] = {"mese": next_m_ym, "y25": prox_y25}

    nota = (
        f"Aggiornate 20 regioni (previsioni 1-14 gg e osservati {cur_ym} fino al giorno {max(1, today.day - 1)})"
        + (f"; Milano attuale {milano_live} °C." if milano_live is not None else ".")
    )
    return True, nota


# ---------------- 5. NOTIZIE ENERGIA ----------------
def clean_html(s: str) -> str:
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", unescape(s)).strip()


STRONG_ENERGY_KW = re.compile(
    r"\b(gas|ttf|gnl|pun|megawattora|mwh|elettricit\w*|bollett\w*|rinnovabil\w*|"
    r"fotovoltaic\w*|idroelettric\w*|nucleare|terna|arera|gme|fer\s*x|brent|wti|petrolio)\b",
    re.IGNORECASE,
)


def norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()


def update_news(raw: dict, today: date) -> tuple[bool, str]:
    feeds = [
        ("ANSA", "https://www.ansa.it/sito/notizie/economia/economia_rss.xml"),
        ("ANSA", "https://www.ansa.it/sito/notizie/topnews/topnews_rss.xml"),
        ("QualEnergia", "https://www.qualenergia.it/feed/"),
    ]
    collected: list[dict] = []
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()

    for fonte, furl in feeds:
        xml_bytes = http_get(furl, timeout=15)
        if not xml_bytes:
            continue
        try:
            root = ET.fromstring(xml_bytes)
        except ET.ParseError:
            continue

        for item in root.findall(".//item"):
            title = clean_html(item.findtext("title") or "")
            desc = clean_html(item.findtext("description") or "")
            link = (item.findtext("link") or "").strip()
            pub = (item.findtext("pubDate") or "").strip()
            if not title or not link or link in seen_urls:
                continue
            nt = norm_title(title)
            if not nt or nt in seen_titles:
                continue
            if not STRONG_ENERGY_KW.search(f"{title} {desc}"):
                continue

            item_date = today.isoformat()
            m_dt = re.search(r"(\d{1,2})\s+([A-Za-z]{3})\s+(\d{4})", pub)
            if m_dt:
                mon_map = {
                    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
                    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
                }
                mm = mon_map.get(m_dt.group(2).lower())
                if mm:
                    try:
                        d_parsed = date(int(m_dt.group(3)), mm, int(m_dt.group(1)))
                        if (today - d_parsed).days > 14:
                            continue
                        item_date = d_parsed.isoformat()
                    except ValueError:
                        pass

            if len(desc) > 280:
                desc = desc[:277].rsplit(" ", 1)[0] + "..."
            seen_urls.add(link)
            seen_titles.add(nt)
            collected.append({
                "data": item_date,
                "fonte": fonte,
                "titolo": title,
                "testo": desc or title,
                "url": link,
            })

    if collected:
        collected.sort(key=lambda x: x["data"], reverse=True)
        old_news = [n for n in (raw.get("news") or []) if isinstance(n, dict) and n.get("url") not in seen_urls]
        merged = (collected + old_news)[:4]
        raw["news"] = merged
        return True, f"Aggiornati {len(collected)} articoli recenti su energia/gas."

    return True, "Nessuna nuova notizia rilevante nei feed RSS; mantenute le ultime disponibili."


# ---------------- 6. OUTLOOK STALENESS CHECK & METEO AM ----------------
def check_outlook_staleness(raw: dict, today: date, avvisi: list[str]) -> tuple[bool, str]:
    outlook = raw.get("outlook") or {}
    msgs: list[str] = []
    stale = False

    c3s = outlook.get("c3s") or {}
    emesso = str(c3s.get("emesso") or "")
    if emesso:
        try:
            d_em = date.fromisoformat(emesso[:10])
            age = (today - d_em).days
            if age > 35:
                stale = True
                msgs.append(f"Copernicus C3S fermo al {emesso[:10]} ({age} gg fa)")
        except ValueError:
            pass

    ilm = outlook.get("ilmeteo") or {}
    letto = str(ilm.get("letto") or "")
    if letto:
        try:
            d_lt = date.fromisoformat(letto[:10])
            age_lt = (today - d_lt).days
            if age_lt > 35:
                stale = True
                msgs.append(f"ECMWF/ilMeteo stagionale letto il {letto[:10]} ({age_lt} gg fa)")
        except ValueError:
            pass

    if stale:
        msg = "Outlook stagionale datato: " + "; ".join(msgs) + ". Verifica manuale consigliata."
        avvisi.append(msg)
        return False, msg
    return True, "Outlook stagionale entro la soglia dei 35 giorni."


def update_meteo_am(raw: dict, today: date, avvisi: list[str]) -> tuple[bool, str]:
    meteo_am = raw.get("meteo_am") or {}
    weeks = meteo_am.get("settimane") or []
    if not isinstance(weeks, list) or not weeks:
        return False, "meteo_am assente o vuoto; mantenuto dato esistente."

    valid_future = False
    latest_al = ""
    for w in weeks:
        if not isinstance(w, dict):
            continue
        al_s = str(w.get("al") or "")
        if al_s:
            latest_al = max(latest_al, al_s)
            try:
                if date.fromisoformat(al_s[:10]) >= today - timedelta(days=2):
                    valid_future = True
            except ValueError:
                pass

    html_bytes = http_get("https://www.meteoam.it/it/previsioni-mensili", timeout=12)
    fetched_ok = False
    if html_bytes:
        txt = re.sub(r"<[^>]+>", " ", html_bytes.decode("utf-8", errors="ignore"))
        txt = re.sub(r"\s+", " ", unescape(txt))
        if "settiman" in txt.lower() or "anomalia" in txt.lower():
            fetched_ok = True

    if not valid_future:
        msg = f"Aeronautica Militare (meteo_am): finestre scadute (ultima al {latest_al or 'n.d.'}); aggiornamento manuale consigliato."
        avvisi.append(msg)
        return False, msg

    nota = f"Finestre AM valide (fino al {latest_al})" + ("; pagina AM raggiungibile." if fetched_ok else "; mantenuto testo verificato.")
    return True, nota


# ---------------- MAIN ----------------
def main() -> None:
    raw = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    missing = sorted(REQUIRED_KEYS - set(raw.keys()))
    if missing:
        raise ValueError(f"Chiavi mancanti in data.json: {missing}")

    now = datetime.now(ZoneInfo("Europe/Rome"))
    today = now.date()
    now_iso = now.isoformat(timespec="seconds")

    raw["oggi"] = today.isoformat()
    raw["aggiornato"] = now_iso

    esiti: list[dict] = []

    ok_pun, nota_pun = update_gme_daily(raw, today)
    esiti.append({"c": "PUN giornaliero e domani (GME)", "ok": ok_pun, "nota": nota_pun})

    ok_mon, nota_mon, avvisi = update_gme_monthly(raw, today)
    esiti.append({"c": "Sintesi mensile e fasce GME", "ok": ok_mon, "nota": nota_mon})

    ok_fw, nota_fw = update_gme_weekly(raw, today)
    esiti.append({"c": "Mercato a termine (report settimanale GME)", "ok": ok_fw, "nota": nota_fw})

    ok_temp, nota_temp = update_temperatures(raw, today, now_iso)
    esiti.append({"c": "Temperature regionali e Milano live (Open-Meteo)", "ok": ok_temp, "nota": nota_temp})

    ok_news, nota_news = update_news(raw, today)
    esiti.append({"c": "Notizie energia (RSS)", "ok": ok_news, "nota": nota_news})

    esiti.append({
        "c": "Struttura JSON",
        "ok": True,
        "nota": "Tutte le chiavi richieste verificate e allineate.",
    })

    ok_am, nota_am = update_meteo_am(raw, today, avvisi)
    esiti.append({"c": "Tendenza 4 settimane (Aeronautica Militare)", "ok": ok_am, "nota": nota_am})

    ok_out, nota_out = check_outlook_staleness(raw, today, avvisi)
    esiti.append({"c": "Freschezza outlook stagionale (C3S/ECMWF)", "ok": ok_out, "nota": nota_out})

    raw["avvisi"] = avvisi
    raw["controlli"] = {
        "data": now_iso,
        "esiti": esiti,
    }
    if ok_temp:
        raw["aggiornato_completo"] = now_iso

    DATA_PATH.write_text(
        json.dumps(raw, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Aggiornamento completato ({now_iso}). Controlli superati: {sum(e['ok'] for e in esiti)}/{len(esiti)}")


if __name__ == "__main__":
    main()

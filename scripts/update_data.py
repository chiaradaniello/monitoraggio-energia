#!/usr/bin/env python3
"""
Script automatico di aggiornamento completo per data.json (GitHub Actions):
1. PUN giornaliero + domani + anno precedente dai PDF ufficiali GME
2. Sintesi mensile GME (Baseload mensile + prezzi zonali) e Prezzo medio per fasce
3. Report settimanale MGP/MTE GME (mercato a termine forward + settimane_gme, con auto-riparazione da PDF ufficiali)
4. Temperature regionali (previsioni 1-7 gg, 8-14 gg, storico mese corrente e anno precedente) + Milano live via Open-Meteo
5. Ultime notizie energia dai feed RSS ANSA / QualEnergia
6. Tendenza 4 settimane Aeronautica Militare (meteoam.it, con rendering JS headless Chrome/Playwright) + controllo freschezza outlook
"""
from __future__ import annotations

import base64
import calendar
import io
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from html import unescape
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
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
UA = "Mozilla/5.0 (compatible; MonitoraggioEnergiaBot/2.3; +https://github.com)"

MESI_IT = [
    "Gennaio", "Febbraio", "Marzo", "Aprile", "Maggio", "Giugno",
    "Luglio", "Agosto", "Settembre", "Ottobre", "Novembre", "Dicembre",
]
MESI_SHORT = ["gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic"]
MESI_IT_MAP = {m.lower(): i + 1 for i, m in enumerate(MESI_IT)}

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


def pdf_pages_text(data: bytes) -> list[str]:
    if not data or not data.startswith(b"%PDF"):
        return []
    if PdfReader:
        try:
            reader = PdfReader(io.BytesIO(data))
            pages = [(p.extract_text() or "") for p in reader.pages]
            if any(pages):
                return pages
        except Exception:
            pass
    if pdfplumber:
        try:
            with pdfplumber.open(io.BytesIO(data)) as pdf:
                return [(p.extract_text() or "") for p in pdf.pages]
        except Exception:
            pass
    return []


def pdf_text(data: bytes) -> str:
    return "\n".join(pdf_pages_text(data))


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
    flat = re.sub(r"\s+", " ", text)
    num_re = r"(\d{1,4},\d{2})"

    m_base = re.search(r"Baseload[^\d]{0,40}" + num_re, flat, re.IGNORECASE)
    base = parse_it_num(m_base.group(1)) if m_base else None

    m_spot = re.search(
        r"PUN\s+Index\s+GME\s+"
        r"(\d{1,4},\d{2})(?:\s+[+-]?\d{1,4},\d{2}\s+[+-]?\d+,\d+%)?\s+"
        r"(\d{1,4},\d{2})(?:\s+[+-]?\d{1,4},\d{2}\s+[+-]?\d+,\d+%)?\s+"
        r"(\d{1,4},\d{2})",
        flat,
        re.IGNORECASE,
    )
    if m_spot:
        b_sp = parse_it_num(m_spot.group(1))
        p_sp = parse_it_num(m_spot.group(2))
        op_sp = parse_it_num(m_spot.group(3))
        if b_sp and 5.0 <= b_sp <= 2000.0:
            out: dict[str, float] = {"v": b_sp}
            if p_sp and 5.0 <= p_sp <= 2000.0:
                out["peak"] = p_sp
            if op_sp and 5.0 <= op_sp <= 2000.0:
                out["offpeak"] = op_sp
            return out

    if base is None or not (5.0 <= base <= 2000.0):
        return None

    out = {"v": base}
    m_peak = re.search(r"(?<!Fuori\s)(?:Picco|Peak\s*(?:load)?)[^\d]{0,40}" + num_re, flat, re.IGNORECASE)
    m_off = re.search(r"(?:Fuori\s*Picco|Off[-\s]*Peak(?:\s*load)?)[^\d]{0,40}" + num_re, flat, re.IGNORECASE)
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
    if not PdfReader and not pdfplumber:
        return False, "Librerie PDF non installate; PUN giornaliero non aggiornato."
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
        f"Giorni aggiunti: {len(added_days)} ({', '.join(added_days[-5:]) if added_days else 'nessuno nuovo'})"
        f"{tom_note}."
    )
    return has_today or bool(added_days), nota


# ---------------- 2. GME MENSILE & FASCE ----------------
def _extract_monthly_zones(txt: str) -> list[float] | None:
    """Estrae i 7 prezzi zonali Baseload dalla sezione 'Prezzo zonale' della sintesi mensile GME."""
    flat = re.sub(r"\s+", " ", txt)
    z_sec = re.search(r"Prezzo\s+zonale(.{0,3000})", flat, re.IGNORECASE)
    if not z_sec:
        return None
    sec = z_sec.group(1)

    pairs = re.findall(r"(\d{1,4},\d{2})\s+[+-]?\d+,\d+%", sec)
    if len(pairs) >= 7:
        vals = [parse_it_num(x) for x in pairs[:7]]
        if all(v is not None and 10.0 <= v <= 2000.0 for v in vals):
            return [float(v) for v in vals if v is not None]

    z_bl = re.search(r"Baseload((?:\s+\d{1,4},\d{2}(?:\s+[+-]?\d+,\d+%)?){7})", sec, re.IGNORECASE)
    if z_bl:
        raw_nums = re.findall(r"(\d{1,4},\d{2})(?!\s*%)", z_bl.group(1))
        vals = [parse_it_num(x) for x in raw_nums[:7]]
        if len(vals) == 7 and all(v is not None and 10.0 <= v <= 2000.0 for v in vals):
            return [float(v) for v in vals if v is not None]
    return None


def update_gme_monthly(raw: dict, today: date) -> tuple[bool, str, list[str]]:
    avvisi: list[str] = []
    if not PdfReader and not pdfplumber:
        return False, "Librerie PDF non installate.", avvisi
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
            flat = re.sub(r"\s+", " ", txt)
            m_bl = re.search(r"Baseload[^\d]{0,40}(\d{1,4},\d{2})", flat, re.IGNORECASE)
            if not m_bl:
                m_bl = re.search(r"PUN\s+Index\s+GME\s+(\d{1,4},\d{2})", flat, re.IGNORECASE)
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
            z_vals = _extract_monthly_zones(txt)
            if z_vals and len(z_vals) == 7 and raw.get("zone_mese", {}).get("m", "") <= target_ym:
                raw["zone_mese"] = {
                    "m": target_ym,
                    "zone": [{"z": zn, "v": nv} for zn, nv in zip(zone_names, z_vals)],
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
            for day in range(1, 12)
        ] + [
            f"https://www.mercatoelettrico.org/Portals/0/Documents/it-IT/{cy}{cm}{day:02d}Prezzomedioperfasce{m_cap}{y_s}.pdf"
            for day in range(1, 12)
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


# ---------------- 3. GME SETTIMANALE (FORWARD MTE + PUN SETTIMANALE) ----------------
def parse_gme_weekly_pdf(pdf_bytes: bytes) -> tuple[float | None, dict[str, float], int | None]:
    """
    Legge dal PDF settimanale ufficiale GME (generato con Spotfire):
    1) PUN Index GME Baseload medio della settimana (Pagina 1)
    2) Prezzi di controllo (€/MWh) MTE per ogni codice BL-* (Pagina 4, prima di MPEG/PCE)
    3) Numero totale di negoziazioni/contratti scambiati sull'MTE in settimana
    """
    pages = pdf_pages_text(pdf_bytes)
    if not pages:
        return None, {}, None

    pun_week: float | None = None
    p1_flat = re.sub(r"\s+", " ", pages[0])
    m_pun = re.search(
        r"PUN\s+Index\s+GME\s+(\d{1,4},\d{2})\s+[+-]?\d{1,4},\d{2}\s+[+-]?\d+,\d+%",
        p1_flat,
        re.IGNORECASE,
    )
    if m_pun:
        v_p = parse_it_num(m_pun.group(1))
        if v_p is not None and 10.0 <= v_p <= 1500.0:
            pun_week = v_p

    code_re = re.compile(r"\b((?:BL|PL)-(?:M-\d{4}-\d{2}|Q-\d{4}-\d{2}|Y-\d{4}))\b")
    mte_prices: dict[str, float] = {}
    total_trades: int | None = None

    for page_raw in pages:
        if "BL-" not in page_raw or "controllo" not in page_raw.lower():
            continue
        flat = re.sub(r"\s+", " ", page_raw)

        m_mte = re.search(r"\bMTE\b", flat)
        m_hdr = re.search(r"Prezzo\s+min\s*\(€/MWh\)", flat, re.IGNORECASE)
        m_end = re.search(r"\bMPEG\b", flat)
        if m_mte and m_hdr and m_mte.end() < m_hdr.start():
            num_block = flat[m_mte.end(): m_hdr.start()]
            lbl_block = flat[m_hdr.end(): m_end.start() if (m_end and m_end.start() > m_hdr.end()) else len(flat)]
            codes = code_re.findall(lbl_block)

            row_matches = list(
                re.finditer(r"(\d{1,4},\d{2})\s+[+-]?\d+,\d+%\s+(\d+)\b", num_block)
            )
            if codes and len(row_matches) == len(codes):
                trades_sum = 0
                for code, rm in zip(codes, row_matches):
                    val = parse_it_num(rm.group(1))
                    trades_sum += int(rm.group(2))
                    if code.startswith("BL-") and val is not None and 15.0 <= val <= 1000.0:
                        mte_prices[code.upper()] = val
                total_trades = trades_sum
                break

            ctrl_vals = [
                parse_it_num(m.group(1))
                for m in re.finditer(r"(\d{1,4},\d{2})\s+[+-]?\d+,\d+%", num_block)
            ]
            ctrl_vals_clean = [v for v in ctrl_vals if v is not None]
            if codes and len(ctrl_vals_clean) == len(codes):
                for code, val in zip(codes, ctrl_vals_clean):
                    if code.startswith("BL-") and 15.0 <= val <= 1000.0:
                        mte_prices[code.upper()] = val
                break

    if not mte_prices and pdfplumber:
        try:
            with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
                for page in pdf.pages:
                    ptxt = page.extract_text() or ""
                    if "BL-" not in ptxt or "controllo" not in ptxt.lower():
                        continue
                    words = page.extract_words() or []
                    ctrl_w = [w for w in words if w["text"].lower() == "controllo"]
                    code_words = [w for w in words if code_re.fullmatch(w["text"])]
                    if not ctrl_w or not code_words:
                        continue
                    x_ctrl = ctrl_w[0]["x0"]
                    for cw in code_words:
                        c_name = cw["text"].upper()
                        if not c_name.startswith("BL-"):
                            continue
                        same_row = [
                            w for w in words
                            if abs(w["top"] - cw["top"]) <= 3.5
                            and re.fullmatch(r"\d{1,4},\d{2}", w["text"])
                        ]
                        if same_row:
                            best = min(same_row, key=lambda w: abs(w["x0"] - x_ctrl))
                            val = parse_it_num(best["text"])
                            if val is not None and 15.0 <= val <= 1000.0:
                                mte_prices[c_name] = val
        except Exception:
            pass

    return pun_week, mte_prices, total_trades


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


def _fetch_official_weekly_report(w: int, approx_monday: date) -> tuple[date, str, bytes] | None:
    search_days = [approx_monday + timedelta(days=offset) for offset in (0, 1, 2, -1, 3)]
    for cand_d in search_days:
        for u in _weekly_candidate_urls(cand_d, w):
            b = http_get(u, timeout=12)
            if b and b.startswith(b"%PDF"):
                return cand_d, u, b
    return None


def _week_needs_repair(wk_entry: dict, daily_by_d: dict[str, float]) -> bool:
    v = wk_entry.get("v")
    if not isinstance(v, (int, float)) or not (30.0 <= float(v) <= 500.0):
        return True
    dal_s, al_s = str(wk_entry.get("dal") or ""), str(wk_entry.get("al") or "")
    if dal_s and al_s:
        try:
            d0, d1 = date.fromisoformat(dal_s), date.fromisoformat(al_s)
            vals = [
                daily_by_d[(d0 + timedelta(days=i)).isoformat()]
                for i in range((d1 - d0).days + 1)
                if (d0 + timedelta(days=i)).isoformat() in daily_by_d
            ]
            if len(vals) >= 5 and abs(float(v) - (sum(vals) / len(vals))) > 25.0:
                return True
        except ValueError:
            pass
    return False


def update_gme_weekly(raw: dict, today: date) -> tuple[bool, str]:
    if not PdfReader and not pdfplumber:
        return False, "Librerie PDF non installate."

    fw = raw.get("forward") or {}
    cur_week = int(fw.get("settimana") or 0)
    old_pub = str(fw.get("pubblicato") or "")
    notes: list[str] = []

    daily_by_d = {
        x["d"]: float(x["v"])
        for x in (raw.get("giornaliero") or [])
        if isinstance(x, dict) and "d" in x and isinstance(x.get("v"), (int, float))
    }

    wk_list: list[dict] = [x for x in (raw.get("settimane_gme") or []) if isinstance(x, dict)]
    repaired_wks: list[int] = []
    for entry in wk_list:
        w_num = int(entry.get("w") or 0)
        al_s = str(entry.get("al") or "")
        if w_num <= 0 or not al_s or not _week_needs_repair(entry, daily_by_d):
            continue
        try:
            pub_mon = date.fromisoformat(al_s) + timedelta(days=1)
        except ValueError:
            continue
        found = _fetch_official_weekly_report(w_num, pub_mon)
        if found:
            _, _, pdf_b = found
            pun_w, _, _ = parse_gme_weekly_pdf(pdf_b)
            if pun_w is not None:
                entry["v"] = pun_w
                repaired_wks.append(w_num)
    if repaired_wks:
        wk_list.sort(key=lambda x: x.get("w", 0))
        raw["settimane_gme"] = wk_list
        notes.append(f"Ripristinati PUN settimanali da PDF GME per sett. {repaired_wks}")

    prod_list = fw.get("prodotti") or []
    forward_corrupted = (not prod_list) or any(
        not isinstance(p, dict)
        or not isinstance(p.get("v"), (int, float))
        or not (25.0 <= float(p["v"]) <= 500.0)
        or not isinstance(p.get("prev"), (int, float))
        or not (25.0 <= float(p["prev"]) <= 500.0)
        or (float(p["prev"]) > 0 and abs(float(p["v"]) / float(p["prev"]) - 1.0) > 2.0)
        for p in prod_list
    )

    recent_mondays: list[tuple[date, int, int]] = []
    for back in range(25, -1, -1):
        d_cand = today - timedelta(days=back)
        if d_cand.weekday() == 0:
            ref_thu = d_cand - timedelta(days=4)
            iso_y, iso_w, _ = ref_thu.isocalendar()
            recent_mondays.append((d_cand, iso_y, iso_w))

    cur_ym = today.strftime("%Y-%m")
    m_targets = [add_months(cur_ym, 1), add_months(cur_ym, 2), add_months(cur_ym, 3)]
    q_start = add_months(cur_ym, 4)
    qy, qm = map(int, q_start.split("-"))
    q_num = (qm - 1) // 3 + 1
    q_months = [f"{qy:04d}-{(q_num - 1) * 3 + i:02d}" for i in (1, 2, 3)]
    q_code = f"BL-Q-{qy:04d}-{q_num:02d}"
    mc_code = f"BL-M-{cur_ym}"

    prev_prices: dict[str, float] = {}
    if not forward_corrupted:
        for p in prod_list:
            code = p.get("code") or (f"BL-M-{p['m']}" if p.get("m") else "")
            if code and isinstance(p.get("v"), (int, float)):
                prev_prices[code] = float(p["v"])

    updated_any = False
    for pub_mon, rep_year, w in recent_mondays:
        is_newer = (old_pub == "") or (pub_mon.isoformat() > old_pub)
        is_repair_window = forward_corrupted and (pub_mon >= today - timedelta(days=16))
        if not is_newer and not is_repair_window:
            continue

        found = _fetch_official_weekly_report(w, pub_mon)
        if not found:
            continue
        actual_pub_d, used_url, pdf_bytes = found
        pun_week, extracted, trades = parse_gme_weekly_pdf(pdf_bytes)
        if not extracted:
            continue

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

        if not new_prodotti:
            continue

        old_gme_sett = raw.get("fonti", {}).get("gme_settimanale", {})
        if old_gme_sett.get("url") and old_gme_sett.get("url") != used_url:
            raw.setdefault("fonti", {})["gme_settimanale_prev"] = {
                "nome": old_gme_sett.get("nome", ""),
                "url": old_gme_sett["url"],
                "tipo": "ufficiale",
            }

        fw["settimana"] = w
        fw["pubblicato"] = actual_pub_d.isoformat()
        if trades is not None:
            fw["scambi"] = trades
        fw["prodotti"] = new_prodotti

        mc_val = extracted.get(mc_code)
        if mc_val is not None:
            fw["mese_corrente"] = {
                "m": cur_ym,
                "v": mc_val,
                "code": mc_code,
                "settimana": w,
            }
        raw["forward"] = fw

        mon_end = pub_mon - timedelta(days=1)
        mon_start = mon_end - timedelta(days=6)
        if pun_week is not None:
            wk_cur = [x for x in (raw.get("settimane_gme") or []) if isinstance(x, dict) and x.get("w") != w]
            wk_cur.append({
                "w": w,
                "dal": mon_start.isoformat(),
                "al": mon_end.isoformat(),
                "v": pun_week,
            })
            wk_cur.sort(key=lambda x: x.get("w", 0))
            raw["settimane_gme"] = wk_cur

        span = f"{mon_start.day} {MESI_SHORT[mon_start.month - 1]}–{mon_end.day} {MESI_SHORT[mon_end.month - 1]}"
        raw.setdefault("fonti", {})["gme_settimanale"] = {
            "nome": f"GME · Report settimanale MGP/MTE n. {w}/{rep_year} ({span})",
            "url": used_url,
            "tipo": "ufficiale",
        }

        prev_prices = {p["code"]: p["v"] for p in new_prodotti}
        old_pub = actual_pub_d.isoformat()
        cur_week = w
        updated_any = True
        notes.append(f"Letto PDF GME sett. n. {w}/{rep_year} ({actual_pub_d.isoformat()}, PUN={pun_week}, {len(new_prodotti)} prodotti MTE)")

    latest_expected_monday = today - timedelta(days=today.weekday())
    already_up_to_date = (
        not forward_corrupted
        and bool(old_pub)
        and date.fromisoformat(old_pub) >= latest_expected_monday - timedelta(days=7 if today.weekday() == 0 else 0)
    )

    if updated_any:
        return True, "; ".join(notes)
    if already_up_to_date:
        msg = f"Report settimanale GME n. {cur_week} ({old_pub}) già aggiornato e verificato."
        if notes:
            msg = "; ".join(notes) + "; " + msg
        return True, msg
    return False, f"Nessun nuovo PDF settimanale pubblicato per il lunedì corrente (ultimo valido: n. {cur_week} del {old_pub or 'n.d.'})."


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
            "past_days": 35,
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
    prev_ym = add_months(cur_ym, -1)
    tm_obj = raw.setdefault("temp_mese", {})
    month_changed = tm_obj.get("mese") != cur_ym
    tm_obj["mese"] = cur_ym
    yesterday = today - timedelta(days=1)
    tm_obj["fino_al"] = yesterday.isoformat() if today.day > 1 else cur_ym + "-01"

    tp_stazioni: dict[str, list[list[float]]] = {}
    prox_y25: dict[str, list[list[float]]] = raw.get("temp_prox", {}).get("y25", {}) if not month_changed else {}
    t_mesi_staz = raw.setdefault("temp_mesi", {}).setdefault("stazioni", {})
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

        if rid in t_mesi_staz and prev_ym not in t_mesi_staz[rid]:
            nd_prev = days_in_month(prev_ym)
            p_pairs = [by_date[f"{prev_ym}-{d_i:02d}"] for d_i in range(1, nd_prev + 1) if f"{prev_ym}-{d_i:02d}" in by_date]
            if len(p_pairs) == nd_prev:
                avg_min = round(sum(p[0] for p in p_pairs) / nd_prev, 1)
                avg_max = round(sum(p[1] for p in p_pairs) / nd_prev, 1)
                avg_med = round((avg_min + avg_max) / 2.0, 1)
                t_mesi_staz[rid][prev_ym] = [avg_min, avg_max, avg_med]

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

            if rid in tm_regs:
                ly_cur_ym = f"{today.year - 1:04d}-{today.month:02d}"
                nd_ly = days_in_month(ly_cur_ym)
                y25_month = [
                    aby_date[f"{ly_cur_ym}-{d_i:02d}"]
                    for d_i in range(1, nd_ly + 1)
                    if f"{ly_cur_ym}-{d_i:02d}" in aby_date
                ]
                if len(y25_month) == nd_ly:
                    tm_regs[rid]["y25"] = y25_month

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
        raw["news"] = (collected + old_news)[:4]
        return True, f"Aggiornati {len(collected)} articoli recenti su energia/gas."
    return True, "Nessuna nuova notizia rilevante nei feed RSS; mantenute le ultime disponibili."


# ---------------- 6. AERONAUTICA MILITARE (4 SETTIMANE) & OUTLOOK STAGIONALE ----------------
METEO_AM_URL = "https://www.meteoam.it/it/previsioni-mensili"
C3S_OUTLOOK_URL = "https://climate.copernicus.eu/seasonal-forecasts"
ILMETEO_OUTLOOK_URL = "https://www.ilmeteo.it/portale/meteo-stagionali"

EN_MONTHS_MAP = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
}
SEASON_LABELS_IT = {
    12: "inverno",
    1: "tardo inverno",
    2: "inizio primavera",
    3: "primavera",
    4: "tarda primavera",
    5: "inizio estate",
    6: "estate",
    7: "tarda estate",
    8: "inizio autunno",
    9: "autunno",
    10: "tardo autunno",
    11: "inizio inverno",
}


def _classify_am_temp(paragraph: str) -> str:
    """Classifica il segnale termico ('sopra', 'sotto', 'media') isolando la frase sulle temperature."""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?;])\s+", paragraph) if s.strip()]
    therm_sents = [s for s in sentences if re.search(r"termic|temperatur", s, re.IGNORECASE)]
    target = " ".join(therm_sents) if therm_sents else (sentences[-1] if sentences else paragraph)
    main_clause = re.split(
        r"\b(?:eccezion\s+fatta|ad\s+eccezione|fatta\s+eccezione|salvo|tranne)\b",
        target,
        flags=re.IGNORECASE,
    )[0]
    t_low = main_clause.lower()
    sopra_hits = len(
        re.findall(
            r"al di sopra|sopra (?:la|le|della|delle) medi|sopra la norma|anomalia positiva|segnale positivo|valori superiori|più cald|piu' cald",
            t_low,
        )
    )
    sotto_hits = len(
        re.findall(
            r"al di sotto|sotto (?:la|le|della|delle) medi|sotto la norma|anomalia negativa|segnale negativo|valori inferiori|più fredd|piu' fredd",
            t_low,
        )
    )
    if sopra_hits > sotto_hits:
        return "sopra"
    if sotto_hits > sopra_hits:
        return "sotto"
    return "media"


def _summarize_am_text(paragraph: str) -> str:
    """Compatta il paragrafo settimanale AM preservando per intero l'indicazione termica."""
    clean = re.sub(r"\s+", " ", paragraph).strip()
    clean = re.split(
        r"\s*\.\s+Articoli\s+recenti|\bArticoli\s+recenti\b|\bIn\s+primo\s+piano\b|\bOsservazioni\s+e\s+Previsioni\b",
        clean,
        flags=re.IGNORECASE,
    )[0].strip()
    if len(clean) <= 360:
        return clean
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", clean) if s.strip()]
    therm = [s for s in sentences if re.search(r"termic|temperatur", s, re.IGNORECASE)]
    if therm and sentences:
        first_s = sentences[0]
        therm_s = " ".join(therm)
        if first_s not in therm:
            combo = f"{first_s} {therm_s}"
            if len(combo) <= 380:
                return combo
        return therm_s if len(therm_s) <= 380 else (therm_s[:377].rsplit(" ", 1)[0] + "...")
    return clean[:357].rsplit(" ", 1)[0] + "..."


def parse_meteo_am_weeks(raw_text: str) -> list[dict]:
    """Estrae le 4 finestre settimanali ufficiali dal testo renderizzato di meteoam.it/it/previsioni-mensili."""
    if not raw_text:
        return []
    txt = re.sub(r"\s+", " ", unescape(raw_text))
    m_start = re.search(r"Uno\s+sguardo\s+alle\s+prossime\s+settimane", txt, re.IGNORECASE)
    if m_start:
        sub = txt[m_start.end():]
        m_per = re.search(
            r"Periodo\s*:\s*\d{1,2}\s+[A-Za-zàìùéè]+(?:\s+\d{4})?\s*[-–—]\s*\d{1,2}\s+[A-Za-zàìùéè]+\s+\d{4}",
            sub,
            re.IGNORECASE,
        )
        if m_per:
            sub = sub[m_per.end():]
    else:
        sub = txt

    sub = re.split(
        r"\bArticoli\s+recenti\b|\bIn\s+primo\s+piano\b|\bOsservazioni\s+e\s+Previsioni\b",
        sub,
        flags=re.IGNORECASE,
    )[0]

    mesi_alt = "|".join(MESI_IT_MAP.keys())
    hdr_re = re.compile(
        rf"(?<!Periodo:\s)(?<!Periodo:)\b(\d{{1,2}})(?:\s+({mesi_alt})(?:\s+(\d{{4}}))?)?\s*[-–—]\s*(\d{{1,2}})\s+({mesi_alt})\s+(\d{{4}})\b",
        re.IGNORECASE,
    )
    matches = list(hdr_re.finditer(sub))
    weeks: list[dict] = []
    for idx, m in enumerate(matches):
        d1_s, m1_s, y1_s, d2_s, m2_s, y2_s = m.groups()
        m2 = MESI_IT_MAP[m2_s.lower()]
        y2 = int(y2_s)
        m1 = MESI_IT_MAP[m1_s.lower()] if m1_s else m2
        y1 = int(y1_s) if y1_s else (y2 - 1 if m1 > m2 else y2)
        try:
            d_from = date(y1, m1, int(d1_s))
            d_to = date(y2, m2, int(d2_s))
        except ValueError:
            continue
        if not (4 <= (d_to - d_from).days <= 9):
            continue
        body_start = m.end()
        body_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(sub)
        body = sub[body_start:body_end].strip(" .:-–—")
        if len(body) < 30:
            continue
        weeks.append({
            "dal": d_from.isoformat(),
            "al": d_to.isoformat(),
            "temp": _classify_am_temp(body),
            "testo": _summarize_am_text(body),
        })
    return weeks[:4]


def _ws_recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("WebSocket EOF")
        buf.extend(chunk)
    return bytes(buf)


def _ws_send_text(sock: socket.socket, text: str) -> None:
    payload = text.encode("utf-8")
    mask_key = os.urandom(4)
    header = bytearray([0x81])
    n = len(payload)
    if n < 126:
        header.append(0x80 | n)
    elif n < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", n))
    header.extend(mask_key)
    masked = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
    sock.sendall(bytes(header) + masked)


def _ws_recv_text(sock: socket.socket) -> str:
    chunks: list[bytes] = []
    while True:
        b1, b2 = _ws_recv_exact(sock, 2)
        fin = bool(b1 & 0x80)
        opcode = b1 & 0x0F
        masked = bool(b2 & 0x80)
        length = b2 & 0x7F
        if length == 126:
            length = struct.unpack("!H", _ws_recv_exact(sock, 2))[0]
        elif length == 127:
            length = struct.unpack("!Q", _ws_recv_exact(sock, 8))[0]
        mask_key = _ws_recv_exact(sock, 4) if masked else b""
        data = _ws_recv_exact(sock, length) if length else b""
        if masked:
            data = bytes(b ^ mask_key[i % 4] for i, b in enumerate(data))
        if opcode == 0x8:
            raise ConnectionError("WebSocket closed")
        if opcode == 0x9:
            pong = bytearray([0x8A, 0x80 | min(len(data), 125)]) + os.urandom(4)
            sock.sendall(bytes(pong))
            continue
        if opcode in (0x0, 0x1):
            chunks.append(data)
            if fin:
                return b"".join(chunks).decode("utf-8", errors="replace")


def _fetch_rendered_text_via_chrome(url: str, ready_fn=None, timeout_s: int = 18) -> str:
    """
    Renderizza una pagina web usando Google Chrome / Chromium preinstallato
    sui runner GitHub Actions (ubuntu-latest) tramite Chrome DevTools Protocol.
    """
    chrome_bin = None
    for cand in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge"):
        found = shutil.which(cand)
        if found:
            chrome_bin = found
            break
    if not chrome_bin:
        return ""

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s_port:
        s_port.bind(("127.0.0.1", 0))
        port = s_port.getsockname()[1]

    proc = subprocess.Popen(
        [
            chrome_bin,
            "--headless=new",
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--disable-extensions",
            "--remote-allow-origins=*",
            f"--remote-debugging-port={port}",
            url,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        ws_url = ""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            raw_targets = http_get(f"http://127.0.0.1:{port}/json", timeout=2)
            if raw_targets:
                try:
                    targets = json.loads(raw_targets.decode("utf-8"))
                    for t in targets:
                        if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                            ws_url = t["webSocketDebuggerUrl"]
                            break
                except Exception:
                    pass
            if ws_url:
                break
            time.sleep(0.4)

        if ws_url:
            parsed = urlparse(ws_url)
            host = parsed.hostname or "127.0.0.1"
            ws_port = parsed.port or port
            path = parsed.path or "/"
            with socket.create_connection((host, ws_port), timeout=5) as sock:
                key = base64.b64encode(os.urandom(16)).decode("ascii")
                handshake = (
                    f"GET {path} HTTP/1.1\r\n"
                    f"Host: {host}:{ws_port}\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Key: {key}\r\n"
                    "Sec-WebSocket-Version: 13\r\n\r\n"
                )
                sock.sendall(handshake.encode("ascii"))
                resp_hdr = b""
                while b"\r\n\r\n" not in resp_hdr:
                    chunk = sock.recv(1024)
                    if not chunk:
                        break
                    resp_hdr += chunk
                if b"101" in resp_hdr.splitlines()[0]:
                    msg_id = 1
                    best_txt = ""
                    while time.monotonic() < deadline:
                        cmd = json.dumps({
                            "id": msg_id,
                            "method": "Runtime.evaluate",
                            "params": {
                                "expression": "document.body ? document.body.innerText : ''",
                                "returnByValue": True,
                            },
                        })
                        _ws_send_text(sock, cmd)
                        while True:
                            raw_msg = _ws_recv_text(sock)
                            obj = json.loads(raw_msg)
                            if obj.get("id") == msg_id:
                                val = obj.get("result", {}).get("result", {}).get("value") or ""
                                if isinstance(val, str) and len(val) > len(best_txt):
                                    best_txt = val
                                break
                        msg_id += 1
                        if ready_fn and ready_fn(best_txt):
                            return best_txt
                        if not ready_fn and len(best_txt) > 800:
                            return best_txt
                        time.sleep(0.9)
                    if best_txt:
                        return best_txt
    except Exception:
        pass
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    try:
        res = subprocess.run(
            [
                chrome_bin,
                "--headless=new",
                "--no-sandbox",
                "--disable-gpu",
                "--disable-dev-shm-usage",
                "--virtual-time-budget=12000",
                "--dump-dom",
                url,
            ],
            capture_output=True,
            timeout=20,
        )
        if res.stdout:
            return clean_html(res.stdout.decode("utf-8", errors="ignore"))
    except Exception:
        pass
    return ""


def fetch_meteo_am_weeks() -> list[dict]:
    """Prova nell'ordine: 1) HTTP statico, 2) Playwright (se presente), 3) Chrome headless preinstallato."""
    html_bytes = http_get(METEO_AM_URL, timeout=12)
    if html_bytes:
        static_txt = clean_html(html_bytes.decode("utf-8", errors="ignore"))
        wks = parse_meteo_am_weeks(static_txt)
        if len(wks) >= 3:
            return wks

    try:
        from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page(user_agent=UA)
                page.goto(METEO_AM_URL, wait_until="networkidle", timeout=20000)
                body_txt = page.inner_text("body")
                wks = parse_meteo_am_weeks(body_txt)
                if len(wks) >= 3:
                    return wks
            finally:
                browser.close()
    except Exception:
        pass

    rendered_txt = _fetch_rendered_text_via_chrome(
        METEO_AM_URL,
        ready_fn=lambda t: len(parse_meteo_am_weeks(t)) >= 3,
    )
    if rendered_txt:
        wks = parse_meteo_am_weeks(rendered_txt)
        if len(wks) >= 3:
            return wks
    return []


def update_meteo_am(raw: dict, today: date, avvisi: list[str]) -> tuple[bool, str]:
    meteo_am = raw.setdefault("meteo_am", {})
    old_weeks = [w for w in (meteo_am.get("settimane") or []) if isinstance(w, dict)]

    scraped_weeks = fetch_meteo_am_weeks()
    auto_updated = False
    if len(scraped_weeks) >= 3:
        old_last = max((str(w.get("al") or "") for w in old_weeks), default="")
        new_last = max((str(w.get("al") or "") for w in scraped_weeks), default="")
        if new_last >= old_last:
            meteo_am["settimane"] = scraped_weeks
            old_weeks = scraped_weeks
            auto_updated = True

    if not old_weeks:
        return False, "meteo_am assente o vuoto e lettura automatica non riuscita."

    valid_future = False
    latest_al = ""
    first_dal = str(old_weeks[0].get("dal") or "")
    for w in old_weeks:
        al_s = str(w.get("al") or "")
        if al_s:
            latest_al = max(latest_al, al_s)
            try:
                if date.fromisoformat(al_s[:10]) >= today - timedelta(days=2):
                    valid_future = True
            except ValueError:
                pass

    if not valid_future:
        msg = f"Aeronautica Militare (meteo_am): finestre scadute (ultima al {latest_al or 'n.d.'}); aggiornamento automatico non disponibile."
        avvisi.append(msg)
        return False, msg

    if auto_updated:
        return True, f"Aggiornate automaticamente {len(old_weeks)} settimane AM ({first_dal} .. {latest_al}) da meteoam.it."
    return True, f"Finestre AM valide (fino al {latest_al}); mantenuto ultimo bollettino verificato."


def parse_c3s_outlook(raw_text: str) -> dict | None:
    """
    Estrae l'ultimo bollettino mensile ufficiale da Copernicus C3S (climate.copernicus.eu/seasonal-forecasts):
    data di emissione (es. '10 December 2026'), trimestre di riferimento, direzione termica sud-Europa e sintesi.
    """
    if not raw_text:
        return None
    txt = re.sub(r"\s+", " ", unescape(raw_text))
    m_sec = re.search(
        r"Highlights\s+of\s+the\s+latest\s+seasonal\s+forecasts\s+(.+?)\s+About\s+the\s+seasonal\s+forecasts",
        txt,
        re.IGNORECASE,
    )
    sub = m_sec.group(1) if m_sec else txt
    en_m_alt = "|".join(EN_MONTHS_MAP.keys())
    m_date = re.search(rf"\b(\d{{1,2}})\s+({en_m_alt})\s+(\d{{4}})\b", sub, re.IGNORECASE)
    if not m_date:
        return None
    day_n = int(m_date.group(1))
    mon_n = EN_MONTHS_MAP[m_date.group(2).lower()]
    yr_n = int(m_date.group(3))
    try:
        emesso_d = date(yr_n, mon_n, day_n)
    except ValueError:
        return None

    body = sub[m_date.end():]
    body = re.sub(r"(?:seasonal\s+forecast\s+chart\s*)+", " ", body, flags=re.IGNORECASE)
    body = re.sub(r"\s+", " ", body).strip()
    if len(body) < 40:
        return None

    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", body) if s.strip()]
    eu_idx = [
        i for i, s in enumerate(sents)
        if re.search(r"\b(Europe|European|continent|Mediterranean|southwestern|southern)\b", s, re.IGNORECASE)
        and not re.search(r"\b(equatorial\s+Pacific|Niño3|Nino3)\b", s, re.IGNORECASE)
    ]
    eu_sents = (
        [s for s in sents[eu_idx[0]:] if not re.search(r"\b(equatorial\s+Pacific|Niño3|Nino3)\b", s, re.IGNORECASE)]
        if eu_idx else sents
    )
    temp_sents = [
        s for s in eu_sents
        if re.search(r"temperatur|above-average|above average|below-average|below average|warmer|colder|mild", s, re.IGNORECASE)
    ]
    south_sents = [
        s for s in temp_sents
        if re.search(
            r"southwestern|southern|south-west|south-east|Mediterranean|across\s+Europe|most\s+of\s+Europe|all\s+of\s+Europe",
            s,
            re.IGNORECASE,
        )
    ]
    eval_txt = " ".join(south_sents if south_sents else temp_sents).lower()

    above_hits = len(re.findall(
        r"above[-\s]average|warmer[-\s]than[-\s]average|higher[-\s]than[-\s]average|mild\s+conditions|positive\s+anomal|likely\s+to\s+be\s+warm",
        eval_txt,
    ))
    below_hits = len(re.findall(
        r"below[-\s]average|colder[-\s]than[-\s]average|lower[-\s]than[-\s]average|cold\s+conditions|negative\s+anomal|likely\s+to\s+be\s+cold",
        eval_txt,
    ))
    if above_hits > below_hits:
        temp_dir = "sopra"
    elif below_hits > above_hits:
        temp_dir = "sotto"
    else:
        temp_dir = "media"

    emesso_ym = f"{yr_n:04d}-{mon_n:02d}"
    periodo = [add_months(emesso_ym, 1), add_months(emesso_ym, 2), add_months(emesso_ym, 3)]
    first_m = int(periodo[0].split("-")[1])
    last_m = int(periodo[2].split("-")[1])
    etichetta = SEASON_LABELS_IT[first_m]
    span_it = f"{MESI_IT[first_m - 1].lower()}-{MESI_IT[last_m - 1].lower()}"

    dir_it = {
        "sopra": "temperature sopra la media climatologica",
        "sotto": "temperature sotto la media climatologica",
        "media": "temperature prossime alla media climatologica",
    }[temp_dir]

    excerpt = " ".join(temp_sents[:2] if temp_sents else eu_sents[:2]).strip()
    if len(excerpt) > 250:
        excerpt = excerpt[:247].rsplit(" ", 1)[0] + "..."

    testo_it = (
        f"Bollettino C3S del {day_n} {MESI_IT[mon_n - 1].lower()} {yr_n} ({etichetta}, {span_it}): "
        f"indicazione prevalente di {dir_it} sul settore sud-europeo e mediterraneo. "
        f'Estratto ufficiale: "{excerpt}"'
    )

    return {
        "emesso": emesso_d.isoformat(),
        "periodo": periodo,
        "etichetta": etichetta,
        "temp": temp_dir,
        "testo": testo_it,
        "url": C3S_OUTLOOK_URL,
    }


def parse_ilmeteo_stagionali(raw_text: str, today: date) -> dict | None:
    """
    Estrae, se presenti nella pagina ilMeteo '/portale/meteo-stagionali', i trimestri ECMWF con anomalie in °C.
    Non inventa alcun valore: aggiorna solo se individua esplicitamente almeno 2 trimestri futuri con gradi °C.
    """
    if not raw_text:
        return None
    txt = re.sub(r"\s+", " ", unescape(raw_text))
    mesi_names = [m.lower() for m in MESI_IT]
    mesi_alt = "|".join(mesi_names)

    tri_re = re.compile(
        rf"\b({mesi_alt})\s*(?:[-–/,e\s]+\s*({mesi_alt})\s*)?[-–/,e\s]+\s*({mesi_alt})(?:\s+(20\d{{2}}))?\b",
        re.IGNORECASE,
    )
    found_sections: list[tuple[list[str], int, int]] = []
    cur_ym = today.strftime("%Y-%m")

    for m in tri_re.finditer(txt):
        m1_n = MESI_IT_MAP[m.group(1).lower()]
        m3_n = MESI_IT_MAP[m.group(3).lower()]
        expected_m2 = (m1_n % 12) + 1
        expected_m3 = ((m1_n + 1) % 12) + 1
        if m3_n != expected_m3:
            continue
        if m.group(2) and MESI_IT_MAP[m.group(2).lower()] != expected_m2:
            continue

        if m.group(4):
            end_y = int(m.group(4))
            start_y = end_y - 1 if m1_n > m3_n else end_y
        else:
            start_y = today.year
            cand_ym = f"{start_y:04d}-{m1_n:02d}"
            if cand_ym < add_months(cur_ym, -1):
                start_y += 1
        first_ym = f"{start_y:04d}-{m1_n:02d}"
        if first_ym < cur_ym or first_ym > add_months(cur_ym, 6):
            continue
        tri_months = [first_ym, add_months(first_ym, 1), add_months(first_ym, 2)]
        found_sections.append((tri_months, m.start(), m.end()))

    if len(found_sections) < 2:
        return None

    dedup_secs: list[tuple[list[str], int, int]] = []
    seen_tri: set[tuple[str, ...]] = set()
    for tri_m, st_i, en_i in found_sections:
        key = tuple(tri_m)
        if key not in seen_tri:
            seen_tri.add(key)
            dedup_secs.append((tri_m, st_i, en_i))

    anom_range_re = re.compile(
        r"(?:(fino\s+a|circa|oltre)\s+)?([+-]?\d(?:[.,]\d)?)\s*(?:/|÷|a|e|-|–)\s*([+-]?\d(?:[.,]\d)?)\s*°\s*C?",
        re.IGNORECASE,
    )
    anom_single_re = re.compile(
        r"(?:(fino\s+a|circa|oltre)\s+)?([+-]\d(?:[.,]\d)?)\s*°\s*C",
        re.IGNORECASE,
    )

    trimestri: list[dict] = []
    for idx, (tri_m, _, en_i) in enumerate(dedup_secs):
        next_st = dedup_secs[idx + 1][1] if idx + 1 < len(dedup_secs) else min(len(txt), en_i + 900)
        seg = txt[en_i:min(next_st, en_i + 900)].strip(" .:-–—")
        if len(seg) < 20:
            continue
        lo_v: float | None = None
        hi_v: float | None = None
        qual = ""
        mr = anom_range_re.search(seg)
        if mr:
            qual = re.sub(r"\s+", " ", (mr.group(1) or "")).lower().strip()
            v1 = float(mr.group(2).replace(",", "."))
            v2 = float(mr.group(3).replace(",", "."))
            if mr.group(2).startswith("+") and v2 > 0 and not mr.group(3).startswith("-"):
                v2 = abs(v2)
            if mr.group(2).startswith("-") and v2 > 0 and not mr.group(3).startswith("+"):
                v2 = -abs(v2)
            lo_v, hi_v = min(v1, v2), max(v1, v2)
        else:
            ms = anom_single_re.search(seg)
            if ms:
                qual = re.sub(r"\s+", " ", (ms.group(1) or "")).lower().strip()
                v1 = float(ms.group(2).replace(",", "."))
                lo_v = hi_v = v1

        if lo_v is None or hi_v is None or not (-6.0 <= lo_v <= 6.0 and -6.0 <= hi_v <= 6.0):
            continue

        lo_clean = int(lo_v) if lo_v.is_integer() else round(lo_v, 1)
        hi_clean = int(hi_v) if hi_v.is_integer() else round(hi_v, 1)
        sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", seg) if len(s.strip()) > 15]
        desc = sents[0] if sents else seg[:180]
        if len(desc) > 200:
            desc = desc[:197].rsplit(" ", 1)[0] + "..."
        trimestri.append({
            "mesi": tri_m,
            "lo": lo_clean,
            "hi": hi_clean,
            "q": qual if qual in ("fino a", "circa", "oltre") else "",
            "testo": desc,
        })

    if len(trimestri) < 2:
        return None

    agg_ym = add_months(trimestri[0]["mesi"][0], -1)
    if agg_ym > cur_ym:
        agg_ym = cur_ym
    ay, am = map(int, agg_ym.split("-"))
    next_ym = add_months(agg_ym, 1)
    _, nm_i = map(int, next_ym.split("-"))
    return {
        "aggiornamento": f"{MESI_IT[am - 1].lower()} {ay}",
        "mese_agg": agg_ym,
        "letto": today.isoformat(),
        "prossimo": f"entro l'11 {MESI_IT[nm_i - 1].lower()}",
        "url": ILMETEO_OUTLOOK_URL,
        "modello": "ECMWF",
        "trimestri": trimestri[:4],
    }


def update_outlook_and_check(raw: dict, today: date, avvisi: list[str]) -> tuple[bool, str]:
    """
    Aggiorna automaticamente:
    1) Copernicus C3S da https://climate.copernicus.eu/seasonal-forecasts (fonte ufficiale europea ECMWF)
    2) ilMeteo stagionali ECMWF da https://www.ilmeteo.it/portale/meteo-stagionali (se raggiungibile e aggiornato)
    Poi verifica la freschezza complessiva dell'outlook stagionale.
    """
    outlook = raw.setdefault("outlook", {})
    notes: list[str] = []

    # 1. Aggiornamento ufficiale Copernicus C3S
    c3s_bytes = http_get(C3S_OUTLOOK_URL, timeout=18)
    c3s_txt = clean_html(c3s_bytes.decode("utf-8", errors="ignore")) if c3s_bytes else ""
    parsed_c3s = parse_c3s_outlook(c3s_txt)
    if not parsed_c3s:
        rendered_c3s = _fetch_rendered_text_via_chrome(
            C3S_OUTLOOK_URL,
            ready_fn=lambda t: parse_c3s_outlook(t) is not None,
        )
        parsed_c3s = parse_c3s_outlook(rendered_c3s)

    old_c3s = outlook.get("c3s") or {}
    if parsed_c3s and parsed_c3s.get("emesso", "") >= str(old_c3s.get("emesso") or ""):
        changed = parsed_c3s.get("emesso") != old_c3s.get("emesso")
        outlook["c3s"] = parsed_c3s
        if changed:
            notes.append(f"Copernicus C3S aggiornato al bollettino del {parsed_c3s['emesso']}")

    # 2. Tentativo di aggiornamento ilMeteo stagionali ECMWF
    ilm_bytes = http_get(ILMETEO_OUTLOOK_URL, timeout=15)
    ilm_txt = clean_html(ilm_bytes.decode("utf-8", errors="ignore")) if ilm_bytes else ""
    parsed_ilm = parse_ilmeteo_stagionali(ilm_txt, today)
    if not parsed_ilm:
        rendered_ilm = _fetch_rendered_text_via_chrome(
            ILMETEO_OUTLOOK_URL,
            ready_fn=lambda t: parse_ilmeteo_stagionali(t, today) is not None,
            timeout_s=15,
        )
        parsed_ilm = parse_ilmeteo_stagionali(rendered_ilm, today)

    old_ilm = outlook.get("ilmeteo") or {}
    if parsed_ilm and parsed_ilm.get("mese_agg", "") >= str(old_ilm.get("mese_agg") or ""):
        first_old = ((old_ilm.get("trimestri") or [{}])[0].get("mesi") or [""])[0]
        first_new = parsed_ilm["trimestri"][0]["mesi"][0]
        if first_new >= first_old:
            outlook["ilmeteo"] = parsed_ilm
            notes.append(f"ECMWF/ilMeteo stagionale aggiornato ({parsed_ilm['aggiornamento']})")

    # 3. Verifica freschezza: la fonte primaria ufficiale è Copernicus C3S (pubblicata il 10 di ogni mese)
    c3s_cur = outlook.get("c3s") or {}
    emesso = str(c3s_cur.get("emesso") or "")
    c3s_age: int | None = None
    if emesso:
        try:
            c3s_age = (today - date.fromisoformat(emesso[:10])).days
        except ValueError:
            pass

    ilm_cur = outlook.get("ilmeteo") or {}
    cur_ym = today.strftime("%Y-%m")
    needed_months = {add_months(cur_ym, 1), add_months(cur_ym, 2), add_months(cur_ym, 3)}
    covered_months = {
        m
        for tri in (ilm_cur.get("trimestri") or [])
        if isinstance(tri, dict)
        for m in (tri.get("mesi") or [])
    }
    ilm_covers_horizon = needed_months.issubset(covered_months)

    # C3S esce il giorno 10 di ogni mese -> ciclo fisiologico fino a 31-32 gg (+ margine festivi = 42 gg)
    c3s_fresh = c3s_age is not None and c3s_age <= 42

    if not c3s_fresh:
        msg = (
            f"Outlook stagionale datato: Copernicus C3S fermo al {emesso or 'n.d.'}"
            + (f" ({c3s_age} gg fa)." if c3s_age is not None else ".")
        )
        avvisi.append(msg)
        return False, msg

    if not ilm_covers_horizon:
        msg = (
            f"Copernicus C3S aggiornato ({emesso}), ma i trimestri ECMWF/ilMeteo "
            f"non coprono tutti i prossimi 3 mesi ({sorted(needed_months)})."
        )
        avvisi.append(msg)
        return False, msg

    ilm_note = (
        f"trimestri ECMWF/ilMeteo validi fino a {max(covered_months)} (agg. {ilm_cur.get('aggiornamento', 'n.d.')})"
        if covered_months else "nessun trimestre ilMeteo"
    )
    prefix = ("; ".join(notes) + "; ") if notes else ""
    return True, f"{prefix}Copernicus C3S valido ({emesso}, {c3s_age} gg fa); {ilm_note}."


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

    ok_out, nota_out = update_outlook_and_check(raw, today, avvisi)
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

import json
from datetime import datetime
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen
from zoneinfo import ZoneInfo

DATA_PATH = Path("data.json")
REQUIRED_KEYS = {
    "aggiornato",
    "oggi",
    "mensile",
    "giornaliero",
    "domani",
    "forward",
    "fasce_mese",
    "zone_mese",
    "meteo_am",
    "news",
    "fonti",
    "temp",
    "sensibilita",
    "temp_mese",
    "ipotesi",
    "avvisi",
    "controlli",
}

# Coordinate di riferimento (Milano) per Open-Meteo
OPEN_METEO_URL = (
    "https://api.open-meteo.com/v1/forecast"
    "?latitude=45.4642&longitude=9.1900"
    "&current=temperature_2m"
    "&daily=temperature_2m_max,temperature_2m_min"
    "&timezone=Europe%2FRome"
)

BOT_LABELS = {
    "Meteo Open-Meteo",
    "Sync automatico GitHub Actions",
}


def fetch_meteo() -> dict | None:
    try:
        with urlopen(OPEN_METEO_URL, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None


def main() -> None:
    raw = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    missing = sorted(REQUIRED_KEYS - set(raw.keys()))
    if missing:
        raise ValueError(f"Chiavi mancanti in data.json: {missing}")

    now = datetime.now(ZoneInfo("Europe/Rome"))
    now_iso = now.isoformat(timespec="seconds")
    raw["oggi"] = now.strftime("%Y-%m-%d")
    raw["aggiornato"] = now_iso

    controlli = raw.setdefault("controlli", {})
    if not isinstance(controlli, dict):
        controlli = {}
        raw["controlli"] = controlli
    controlli["data"] = now_iso

    esiti = controlli.get("esiti")
    if not isinstance(esiti, list):
        esiti = []
    # Rimuove le precedenti voci del bot per evitare accumuli/duplicati
    esiti = [e for e in esiti if not (isinstance(e, dict) and e.get("c") in BOT_LABELS)]

    meteo = fetch_meteo()
    current = meteo.get("current") if isinstance(meteo, dict) else None
    temp_attuale = current.get("temperature_2m") if isinstance(current, dict) else None

    if isinstance(temp_attuale, (int, float)):
        daily = meteo.get("daily") if isinstance(meteo.get("daily"), dict) else {}
        t_max_list = daily.get("temperature_2m_max") or []
        t_min_list = daily.get("temperature_2m_min") or []
        t_max = t_max_list[0] if t_max_list else None
        t_min = t_min_list[0] if t_min_list else None

        temp_block = raw.get("temp")
        if not isinstance(temp_block, dict):
            temp_block = {}
            raw["temp"] = temp_block

        temp_block["attuale_c"] = temp_attuale
        temp_block["max_oggi_c"] = t_max
        temp_block["min_oggi_c"] = t_min
        temp_block["fonte_meteo"] = "Open-Meteo"
        temp_block["aggiornato_meteo"] = now_iso

        # Allinea la data completa solo quando la fetch meteo ha avuto successo
        raw["aggiornato_completo"] = now_iso

        esiti.append({
            "c": "Meteo Open-Meteo",
            "ok": True,
            "nota": f"Aggiornata temperatura di riferimento ({temp_attuale} °C).",
        })
    else:
        esiti.append({
            "c": "Meteo Open-Meteo",
            "ok": False,
            "nota": "Fetch meteo non disponibile; mantenuto ultimo valore valido.",
        })

    esiti.append({
        "c": "Sync automatico GitHub Actions",
        "ok": True,
        "nota": "Timestamp aggiornato e struttura JSON verificata.",
    })

    controlli["esiti"] = esiti[-20:]

    DATA_PATH.write_text(
        json.dumps(raw, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()

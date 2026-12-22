import json
from datetime import datetime
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen
from zoneinfo import ZoneInfo

DATA_PATH = Path("data.json")
REQUIRED_KEYS = {
    "aggiornato", "oggi", "mensile", "giornaliero", "domani", "forward",
    "fasce_mese", "zone_mese", "meteo_am", "news", "fonti", "temp",
    "sensibilita", "temp_mese", "ipotesi", "avvisi", "controlli",
}

# Coordinate di riferimento (es. Milano) per Open-Meteo
OPEN_METEO_URL = (
    "https://api.open-meteo.com/v1/forecast"
    "?latitude=45.4642&longitude=9.1900"
    "&current=temperature_2m"
    "&daily=temperature_2m_max,temperature_2m_min"
    "&timezone=Europe%2FRome"
)


def fetch_meteo() -> dict | None:
    try:
        with urlopen(OPEN_METEO_URL, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (URLError, TimeoutError, json.JSONDecodeError):
        return None


def main() -> None:
    raw = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    missing = sorted(REQUIRED_KEYS - set(raw.keys()))
    if missing:
        raise ValueError(f"Chiavi mancanti in data.json: {missing}")

    now = datetime.now(ZoneInfo("Europe/Rome"))
    raw["oggi"] = now.strftime("%Y-%m-%d")
    raw["aggiornato"] = now.isoformat(timespec="seconds")

    controlli = raw.setdefault("controlli", {})
    controlli["data"] = raw["aggiornato"]
    esiti = controlli.setdefault("esiti", [])

    meteo = fetch_meteo()
    if meteo and "current" in meteo and "temperature_2m" in meteo["current"]:
        temp_attuale = meteo["current"]["temperature_2m"]
        daily = meteo.get("daily", {})
        t_max = (daily.get("temperature_2m_max") or [None])[0]
        t_min = (daily.get("temperature_2m_min") or [None])[0]

        temp_block = raw.setdefault("temp", {})
        if isinstance(temp_block, dict):
            temp_block["attuale_c"] = temp_attuale
            temp_block["max_oggi_c"] = t_max
            temp_block["min_oggi_c"] = t_min
            temp_block["fonte_meteo"] = "Open-Meteo"
            temp_block["aggiornato_meteo"] = raw["aggiornato"]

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

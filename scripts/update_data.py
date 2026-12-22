import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

DATA_PATH = Path("data.json")
REQUIRED_KEYS = {
    "aggiornato", "oggi", "mensile", "giornaliero", "domani", "forward",
    "fasce_mese", "zone_mese", "meteo_am", "news", "fonti", "temp",
    "sensibilita", "temp_mese", "ipotesi", "avvisi", "controlli",
}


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
    esiti.append({
        "c": "Sync automatico GitHub Actions",
        "ok": True,
        "nota": "Timestamp aggiornato e struttura JSON verificata; inserimento dati esterni da collegare.",
    })
    controlli["esiti"] = esiti[-20:]

    DATA_PATH.write_text(
        json.dumps(raw, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()

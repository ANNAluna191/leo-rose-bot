"""Справочник действующих веществ. Бот не выдумывает препараты сам."""

from __future__ import annotations

import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_PATH = Path(__file__).resolve().parent / "data" / "treatments.json"

NO_TREATMENT_CLASSES = {"healthy", "not_rose", "unknown", "chlorosis"}


class TreatmentBook:
    def __init__(self, path: Path = DEFAULT_PATH) -> None:
        self.path = path
        self._data: dict[str, dict] = {}
        self.version = "unknown"
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            logger.warning("Справочник препаратов не найден: %s", self.path)
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.error("Не удалось прочитать справочник препаратов: %s", exc)
            return

        if not isinstance(raw, dict):
            logger.error("Справочник препаратов должен быть JSON-объектом")
            return

        meta = raw.pop("_meta", {})
        if isinstance(meta, dict):
            self.version = str(meta.get("version", "unknown"))
        for code, value in raw.items():
            if isinstance(value, dict) and isinstance(value.get("active_ingredients"), list):
                self._data[code] = value

    def lookup(self, class_code: str) -> dict:
        """Возвращает безопасный TREATMENT_RESULT. Без брендов, дозировок и сроков."""
        code = (class_code or "unknown").strip().lower()
        entry = self._data.get(code)

        if code in NO_TREATMENT_CLASSES or not entry:
            return {
                "found": False,
                "for_class": code,
                "active_ingredients": [],
                "products": [],
                "dosage": None,
                "waiting_period_days": None,
                "notes": "Нет проверенной схемы для этого класса. Уточните у агронома сообщества.",
                "source": f"treatments.json, версия {self.version}",
            }

        ingredients = [
            str(item)
            for item in entry.get("active_ingredients", [])
            if isinstance(item, (str, int, float))
        ][:4]
        return {
            "found": True,
            "for_class": code,
            "active_ingredients": ingredients,
            "products": [],
            "dosage": None,
            "waiting_period_days": None,
            "interval_days": entry.get("interval_days"),
            "repeat_count": entry.get("repeat_count"),
            "notes": str(entry.get("notes", "")),
            "source": f"treatments.json, версия {self.version}",
        }

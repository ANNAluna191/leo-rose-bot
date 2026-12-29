"""Запись обращений в Excel с защитой от формул и блокировок файла."""

from __future__ import annotations

import csv
import logging
import os
import threading
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

from security import excel_safe

logger = logging.getLogger(__name__)

HEADERS = [
    "datetime",
    "dialog_id",
    "user_id_hash",
    "region",
    "user_text",
    "photo_count",
    "photo_path",
    "is_rose",
    "image_quality",
    "top_class",
    "top_confidence",
    "other_classes",
    "severity",
    "affected_percent",
    "bot_diagnosis",
    "bot_recommendations",
    "treatment_source",
    "needs_more_photos",
    "response_text",
    "model_vision",
    "model_text",
    "latency_ms",
    "status",
    "manager_verdict",
    "manager_comment",
    "manager_reply",
    "consent_training",
    "error",
]

WIDTHS = {
    "datetime": 20,
    "dialog_id": 22,
    "user_id_hash": 18,
    "region": 20,
    "user_text": 40,
    "photo_path": 42,
    "bot_diagnosis": 26,
    "bot_recommendations": 40,
    "response_text": 60,
    "error": 30,
}


class ExcelLogger:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fallback_path = path.with_name("requests_fallback.csv")
        self._lock = threading.Lock()
        self._workbook = None
        self._sheet = None
        self._open()

    def _open(self) -> None:
        if self.path.exists():
            try:
                workbook = load_workbook(self.path)
                sheet = workbook.active
                header = [cell.value for cell in sheet[1]]
                if header[: len(HEADERS)] == HEADERS:
                    self._workbook = workbook
                    self._sheet = sheet
                    return
                logger.warning("Заголовки Excel не совпадают — создаю новый файл")
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                self.path = self.path.with_name(f"requests_{stamp}.xlsx")
            except Exception as exc:  # noqa: BLE001
                logger.error("Не удалось открыть Excel (%s), создаю новый", exc)
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                self.path = self.path.with_name(f"requests_{stamp}.xlsx")

        self._workbook = Workbook()
        self._sheet = self._workbook.active
        self._sheet.title = "requests"
        self._sheet.append(HEADERS)
        for cell in self._sheet[1]:
            cell.font = Font(bold=True)
            cell.alignment = Alignment(vertical="center", wrap_text=True)
        self._sheet.freeze_panes = "A2"
        for index, name in enumerate(HEADERS, start=1):
            self._sheet.column_dimensions[get_column_letter(index)].width = WIDTHS.get(name, 18)
        self._save()

    def log(self, record: dict) -> None:
        with self._lock:
            row = [excel_safe(record.get(header, "")) for header in HEADERS]
            self._sheet.append(row)
            try:
                self._save()
                return
            except OSError as exc:
                logger.warning("Excel занят или недоступен (%s). Пишу в CSV.", exc)
            except Exception:
                logger.exception("Не удалось сохранить Excel. Пишу в CSV.")

            try:
                self._sheet.delete_rows(self._sheet.max_row)
            except Exception:
                logger.exception("Не удалось откатить строку в памяти Excel")

            try:
                self._append_csv(row)
            except OSError:
                logger.exception("Не удалось записать обращение ни в Excel, ни в CSV")

    def _save(self) -> None:
        temp = self.path.with_name(self.path.name + ".tmp")
        self._workbook.save(temp)
        os.replace(temp, self.path)

    def _append_csv(self, row: list[str]) -> None:
        exists = self.fallback_path.exists()
        with self.fallback_path.open("a", newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle, delimiter=";")
            if not exists:
                writer.writerow(HEADERS)
            writer.writerow(row)

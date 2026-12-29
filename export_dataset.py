"""Экспорт подтверждённых фото в датасет для будущего дообучения.

В датасет попадают только строки, где менеджер явно поставил
`consent_training=true` и заполнил `manager_verdict` кодом класса.
Без согласия пользователя фото в датасет не попадают.

Запуск:
    python export_dataset.py
    python export_dataset.py --out data/dataset.jsonl
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from openpyxl import load_workbook

from config import BASE_DIR
from security import sanitize_for_log

ALLOWED_LABELS = {
    "black_spot",
    "powdery_mildew",
    "downy_mildew",
    "rust",
    "gray_mold",
    "chlorosis",
    "aphids",
    "spider_mite",
    "thrips",
    "scale_insect",
    "healthy",
}


def _truthy(value: object) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "да"}


def _existing(path_text: str) -> Path | None:
    candidate = Path(path_text)
    path = candidate if candidate.is_absolute() else BASE_DIR / candidate
    return path if path.is_file() else None


def export_rows(excel_path: Path, out_path: Path) -> int:
    """Пишет JSONL и возвращает число записей. Без PII и без ID пользователей."""
    if not excel_path.exists():
        raise FileNotFoundError(f"Журнал не найден: {excel_path}")

    workbook = load_workbook(excel_path, read_only=True, data_only=True)
    sheet = workbook.active
    rows = sheet.iter_rows(values_only=True)
    headers = [str(value or "") for value in next(rows, [])]
    index = {name: position for position, name in enumerate(headers)}

    def cell(row: tuple, name: str) -> object:
        position = index.get(name)
        return row[position] if position is not None and position < len(row) else None

    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        count = 0
        with out_path.open("w", encoding="utf-8") as handle:
            for row in rows:
                if not _truthy(cell(row, "consent_training")):
                    continue

                label = str(cell(row, "manager_verdict") or "").strip().lower()
                if label not in ALLOWED_LABELS:
                    continue

                paths = [
                    item.strip()
                    for item in str(cell(row, "photo_path") or "").split(";")
                    if item.strip()
                ]
                for path_text in paths:
                    path = _existing(path_text)
                    if path is None:
                        continue
                    record = {
                        "image": (
                            str(path.relative_to(BASE_DIR))
                            if path.is_relative_to(BASE_DIR)
                            else str(path)
                        ),
                        "label": label,
                        "vision_top": str(cell(row, "top_class") or ""),
                        "vision_confidence": cell(row, "top_confidence"),
                        "manager_comment": sanitize_for_log(
                            cell(row, "manager_comment") or "", 500
                        ),
                        "source": "vk",
                    }
                    handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                    count += 1

        return count
    finally:
        workbook.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Экспорт фото для дообучения")
    parser.add_argument(
        "--excel",
        type=Path,
        default=BASE_DIR / "data" / "requests.xlsx",
        help="журнал обращений",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=BASE_DIR / "data" / "dataset.jsonl",
        help="куда писать JSONL",
    )
    args = parser.parse_args()

    try:
        count = export_rows(args.excel, args.out)
    except FileNotFoundError as exc:
        print(exc)
        return 2

    print(f"Записей в датасете: {count}")
    print(f"Файл: {args.out}")
    if count == 0:
        print(
            "Пусто: нужны строки с consent_training=true и manager_verdict "
            "из списка классов."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

from openpyxl import load_workbook

from storage import HEADERS, ExcelLogger


def test_excel_logger_creates_file_and_escapes_formula(tmp_path):
    path = tmp_path / "requests.xlsx"
    logger = ExcelLogger(path)
    logger.log({"datetime": "2026-01-01", "user_text": "=HYPERLINK(1)", "status": "answered"})

    assert path.exists()
    workbook = load_workbook(path)
    sheet = workbook.active
    assert [cell.value for cell in sheet[1]] == HEADERS
    row = {header: sheet.cell(row=2, column=index + 1).value for index, header in enumerate(HEADERS)}
    assert row["user_text"] == "'=HYPERLINK(1)"
    assert row["status"] == "answered"


def test_excel_falls_back_to_csv_when_save_fails(tmp_path, monkeypatch):
    path = tmp_path / "requests.xlsx"
    logger = ExcelLogger(path)

    def broken_save():
        raise RuntimeError("диск недоступен")

    monkeypatch.setattr(logger, "_save", broken_save)
    logger.log({"datetime": "2026-01-01", "status": "answered"})

    fallback = path.with_name("requests_fallback.csv")
    assert fallback.exists()
    assert "answered" in fallback.read_text(encoding="utf-8-sig")

import json

from export_dataset import export_rows
from storage import ExcelLogger


def _log(logger: ExcelLogger, photo, consent: str, verdict: str) -> None:
    logger.log(
        {
            "photo_path": str(photo),
            "consent_training": consent,
            "manager_verdict": verdict,
            "manager_comment": "телефон +7 999 123-45-67",
            "top_class": "black_spot",
            "top_confidence": 0.8,
        }
    )


def test_export_only_consented_and_labelled(tmp_path):
    excel = tmp_path / "requests.xlsx"
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(b"fake-image")

    logger = ExcelLogger(excel)
    _log(logger, photo, "true", "black_spot")
    _log(logger, photo, "false", "rust")
    _log(logger, photo, "true", "неизвестно")

    out = tmp_path / "dataset.jsonl"
    assert export_rows(excel, out) == 1

    lines = out.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["label"] == "black_spot"
    assert record["image"] == str(photo)
    assert "999" not in record["manager_comment"]

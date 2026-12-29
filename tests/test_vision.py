from llm import merge_vision_results, normalize_vision


def _result(code: str, confidence: float, is_rose: bool = True, quality: str = "good") -> dict:
    return normalize_vision(
        {
            "is_rose": is_rose,
            "image_quality": quality,
            "top": [{"class": code, "confidence": confidence, "evidence": "тест"}],
            "severity": "moderate",
            "affected_area_percent": 20,
            "needs_more_photos": False,
            "recommended_shots": [],
            "notes": "тест",
        }
    )


def test_confidence_is_clamped():
    result = normalize_vision(
        {
            "is_rose": True,
            "image_quality": "отличное",
            "top": [{"class": "black_spot", "confidence": 4, "evidence": "пятна"}],
            "severity": "ужас",
        }
    )
    assert result["image_quality"] == "acceptable"
    assert 0 <= result["top"][0]["confidence"] <= 1
    assert result["severity"] in {"none", "mild", "moderate", "severe"}


def test_not_rose_overrides_top():
    result = normalize_vision(
        {
            "is_rose": False,
            "image_quality": "good",
            "top": [{"class": "black_spot", "confidence": 0.9}],
        }
    )
    assert result["top"][0]["class"] == "not_rose"
    assert result["is_rose"] is False


def test_low_confidence_not_rose_does_not_cancel_rose():
    result = normalize_vision(
        {
            "is_rose": True,
            "image_quality": "good",
            "top": [
                {"class": "black_spot", "confidence": 0.8},
                {"class": "not_rose", "confidence": 0.1},
            ],
        }
    )
    assert result["is_rose"] is True
    assert result["top"][0]["class"] == "black_spot"
    assert all(item["class"] != "not_rose" for item in result["top"])


def test_disease_beats_healthy_across_photos():
    merged = merge_vision_results([_result("healthy", 0.99), _result("black_spot", 0.72)])
    assert merged["top"][0]["class"] == "black_spot"
    assert merged["severity"] == "moderate"


def test_single_healthy_photo_stays_healthy():
    merged = merge_vision_results([_result("healthy", 0.91)])
    assert merged["top"][0]["class"] == "healthy"


def test_string_false_is_parsed_as_false():
    result = normalize_vision(
        {
            "is_rose": "false",
            "image_quality": "good",
            "top": [{"class": "black_spot", "confidence": 0.9}],
        }
    )
    assert result["is_rose"] is False
    assert result["top"][0]["class"] == "not_rose"


def test_one_rose_among_foreign_photos_is_rose():
    merged = merge_vision_results(
        [_result("not_rose", 0.99, is_rose=False), _result("healthy", 0.80)]
    )
    assert merged["is_rose"] is True
    assert merged["top"][0]["class"] == "healthy"

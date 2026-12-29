from treatments import TreatmentBook


def test_known_class_has_ingredients_but_no_brands():
    book = TreatmentBook()
    result = book.lookup("black_spot")
    assert result["found"] is True
    assert result["active_ingredients"]
    assert result["products"] == []
    assert result["dosage"] is None
    assert result["waiting_period_days"] is None


def test_service_classes_have_no_treatment():
    book = TreatmentBook()
    for code in ("healthy", "not_rose", "unknown", "chlorosis"):
        result = book.lookup(code)
        assert result["found"] is False
        assert result["active_ingredients"] == []


def test_unknown_class_is_safe():
    result = TreatmentBook().lookup("some_new_disease")
    assert result["found"] is False

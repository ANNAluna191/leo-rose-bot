from prompts import PLACEHOLDERS, fill_prompt, format_history, load_prompts


def test_prompt_file_is_parsed():
    prompts = load_prompts()
    assert "ОГРАНИЧЕНИЯ" in prompts["main"]
    assert "black_spot" in prompts["vision"]
    assert "{{VISION_RESULT}}" in prompts["main"]


def test_placeholders_are_filled():
    prompts = load_prompts()
    values = {key: f"<{key}>" for key in PLACEHOLDERS}
    filled = fill_prompt(prompts["main"], values)
    assert "{{" not in filled
    assert "<VISION_RESULT>" in filled


def test_history_is_plain_text():
    history = [
        {"role": "user", "content": "Что с листом?"},
        {"role": "assistant", "content": "Похоже на пятнистость."},
    ]
    text = format_history(history, limit=10)
    assert "Пользователь: Что с листом?" in text
    assert "Лео: Похоже" in text
    assert format_history([], limit=10) == "История пуста."


def test_braces_inside_values_do_not_break_prompt():
    prompts = load_prompts()
    values = {key: f"<{key}>" for key in PLACEHOLDERS}
    values["VISION_RESULT"] = '{"notes": "на листе {{НЕ_ПЛЕЙСХОЛДЕР}}"}'
    filled = fill_prompt(prompts["main"], values)
    assert "на листе {{НЕ_ПЛЕЙСХОЛДЕР}}" in filled

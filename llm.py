"""Клиент GPT-4o через ProxyAPI: зрение + текст."""

from __future__ import annotations

import base64
import json
import logging
import re
from typing import Any

from openai import BadRequestError, OpenAI

from config import Settings
from prompts import SECURITY_GUARD
from security import sanitize_free_text

logger = logging.getLogger(__name__)

VALID_QUALITY = {"good", "acceptable", "poor"}
VALID_SEVERITY = {"none", "mild", "moderate", "severe"}
SERVICE_CLASSES = {"healthy", "not_rose", "unknown"}
KNOWN_CLASSES = {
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
    "not_rose",
    "unknown",
}


class LLMError(RuntimeError):
    pass


def _strip_fences(text: str) -> str:
    value = (text or "").strip()
    if value.startswith("```"):
        value = re.sub(r"^```[a-zA-Z]*\s*", "", value)
        value = re.sub(r"\s*```$", "", value)
    return value.strip()


def _json_from_text(text: str) -> dict:
    value = _strip_fences(text)
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        start = value.find("{")
        end = value.rfind("}")
        if start < 0 or end <= start:
            raise LLMError("Модель вернула не JSON")
        try:
            parsed = json.loads(value[start : end + 1])
        except json.JSONDecodeError as exc:
            raise LLMError("Модель вернула повреждённый JSON") from exc
    if not isinstance(parsed, dict):
        raise LLMError("Модель вернула JSON не того типа")
    return parsed


def _clamp(value: Any, low: float, high: float, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes", "да", "есть"}
    return default


def normalize_vision(data: dict) -> dict:
    """Приводит ответ зрения к предсказуемой схеме."""
    is_rose = _as_bool(data.get("is_rose"), False)
    quality = str(data.get("image_quality", "poor")).strip().lower()
    if quality not in VALID_QUALITY:
        quality = "acceptable" if is_rose else "poor"

    raw_top = data.get("top")
    if isinstance(raw_top, dict):
        raw_top = [raw_top]
    if not isinstance(raw_top, list):
        raw_top = []

    top: list[dict] = []
    seen: set[str] = set()
    for item in raw_top[:3]:
        if not isinstance(item, dict):
            continue
        code = re.sub(r"[^a-z_]", "", str(item.get("class", "unknown")).lower()) or "unknown"
        if code not in KNOWN_CLASSES:
            code = "unknown"
        if code in seen:
            continue
        seen.add(code)
        top.append(
            {
                "class": code,
                "confidence": round(_clamp(item.get("confidence"), 0.0, 1.0), 3),
                "evidence": sanitize_free_text(item.get("evidence", ""), 300)
                or "Признаки на снимке описаны моделью без деталей.",
            }
        )

    top = [item for item in top if item["class"] != "not_rose"]

    if not is_rose:
        top = [{"class": "not_rose", "confidence": 0.95, "evidence": "На фото не роза."}]
    elif not top:
        top = [{"class": "unknown", "confidence": 0.0, "evidence": "Недостаточно данных."}]

    severity = str(data.get("severity", "none")).strip().lower()
    if severity not in VALID_SEVERITY:
        severity = "none" if top[0]["class"] in {"healthy", "not_rose"} else "moderate"

    shots = data.get("recommended_shots")
    if not isinstance(shots, list):
        shots = []
    shots = [sanitize_free_text(item, 120) for item in shots if str(item).strip()][:4]

    raw_parts = data.get("plant_parts")
    if not isinstance(raw_parts, list):
        raw_parts = []

    return {
        "is_rose": is_rose,
        "image_quality": quality,
        "plant_parts": [
            str(part)[:30]
            for part in raw_parts
            if isinstance(part, (str, int, float))
        ][:5],
        "top": top,
        "severity": severity,
        "affected_area_percent": int(_clamp(data.get("affected_area_percent"), 0, 100)),
        "needs_more_photos": _as_bool(data.get("needs_more_photos"), False),
        "recommended_shots": shots,
        "notes": sanitize_free_text(data.get("notes", ""), 400),
    }


def merge_vision_results(results: list[dict]) -> dict:
    """Объединяет до трёх снимков одного сообщения."""
    if not results:
        raise LLMError("Нет результатов зрения")

    def top_conf(result: dict) -> float:
        top = result.get("top") or [{}]
        return float(top[0].get("confidence", 0.0))

    def has_problem(result: dict) -> bool:
        top = result.get("top") or [{}]
        return top[0].get("class") not in SERVICE_CLASSES

    problem = [item for item in results if item.get("is_rose") and has_problem(item)]
    rose_results = [item for item in results if item.get("is_rose")]

    if not rose_results:
        base = dict(max(results, key=top_conf))
        base["is_rose"] = False
        base["top"] = [{"class": "not_rose", "confidence": 0.95, "evidence": "На фото не роза."}]
        return base

    base = max(problem or rose_results, key=top_conf)

    merged: dict[str, dict] = {}
    for result in results:
        if not result.get("is_rose"):
            continue
        for item in result.get("top", []):
            code = item.get("class", "unknown")
            if code in SERVICE_CLASSES and problem:
                continue
            if code not in merged or item.get("confidence", 0) > merged[code].get("confidence", 0):
                merged[code] = item

    ordered = sorted(merged.values(), key=lambda item: item.get("confidence", 0), reverse=True)[:3]
    severity_rank = {"none": 0, "mild": 1, "moderate": 2, "severe": 3}
    severity = max(
        (result.get("severity", "none") for result in rose_results),
        key=lambda value: severity_rank.get(value, 0),
    )

    output = dict(base)
    output["is_rose"] = True
    output["top"] = ordered or base.get("top")
    output["severity"] = severity
    output["affected_area_percent"] = max(
        int(result.get("affected_area_percent", 0)) for result in rose_results
    )
    notes = [result.get("notes", "") for result in rose_results if result.get("notes")]
    output["notes"] = sanitize_free_text(" | ".join(dict.fromkeys(notes)), 500)
    output["needs_more_photos"] = any(result.get("needs_more_photos") for result in rose_results)
    shots: list[str] = []
    for result in rose_results:
        shots.extend(result.get("recommended_shots", []))
    output["recommended_shots"] = list(dict.fromkeys(shots))[:4]
    return output


class LLMClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.client = OpenAI(
            api_key=settings.proxyapi_key,
            base_url=settings.proxyapi_base_url,
            timeout=settings.request_timeout,
            max_retries=2,
        )
        from prompts import load_prompts

        self.vision_prompt = load_prompts()["vision"]

    def analyze_photo(self, image_bytes: bytes, mime: str = "image/jpeg") -> dict:
        b64 = base64.b64encode(image_bytes).decode("ascii")
        data_url = f"data:{mime};base64,{b64}"
        messages = [
            {"role": "system", "content": self._vision_prompt()},
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": "Проанализируй фото розы и верни строго JSON по схеме.",
                    },
                    {
                        "type": "image_url",
                        "image_url": {"url": data_url, "detail": "high"},
                    },
                ],
            },
        ]

        try:
            try:
                response = self.client.chat.completions.create(
                    model=self.settings.vision_model,
                    messages=messages,
                    temperature=0,
                    max_tokens=900,
                    response_format={"type": "json_object"},
                )
            except BadRequestError:
                # На случай, если конкретный прокси не поддержал json_object.
                response = self.client.chat.completions.create(
                    model=self.settings.vision_model,
                    messages=messages,
                    temperature=0,
                    max_tokens=900,
                )
        except Exception as exc:
            raise LLMError(f"Ошибка зрения: {type(exc).__name__}") from exc

        content = response.choices[0].message.content or ""
        try:
            return normalize_vision(_json_from_text(content))
        except LLMError:
            raise
        except Exception as exc:
            raise LLMError(f"Не удалось разобрать ответ зрения: {type(exc).__name__}") from exc

    def generate_reply(self, system_prompt: str, user_text: str) -> str:
        system = system_prompt + SECURITY_GUARD
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": f"<user_message>\n{user_text}\n</user_message>"},
        ]
        try:
            response = self.client.chat.completions.create(
                model=self.settings.text_model,
                messages=messages,
                temperature=self.settings.temperature,
                max_tokens=self.settings.max_tokens,
            )
        except Exception as exc:
            raise LLMError(f"Ошибка текстовой модели: {type(exc).__name__}") from exc

        reply = (response.choices[0].message.content or "").strip()
        if not reply:
            raise LLMError("Модель вернула пустой ответ")
        return reply

    def _vision_prompt(self) -> str:
        return self.vision_prompt

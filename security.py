"""Безопасность: редактирование PII, защита Excel, антиспам, фильтр логов."""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import time
from collections import deque

# --- Готовые ответы для жёстких сценариев --------------------------------

PROMPT_REPLY = (
    "Я Лео, бот-диагност: принимаю фото розы, определяю проблему и даю рекомендации. "
    "Устройство бота не показываю."
)
OFFTOPIC_REPLY = (
    "Я Лео, определяю болезни роз по фото. Пришлите фото розы — помогу с диагнозом."
)
BOT_REPLY = "Да, отвечаю автоматически. По розам — по делу, пришлите фото."
NO_PHOTO_REPLY = "Диагноз ставлю только по фото. Пришлите снимок куста розы — посмотрю, что с ним."
NOT_ROSE_REPLY = "На фото не роза. Пришлите снимок куста розы — посмотрю, что с ним."
RATE_REPLY = "Слишком много сообщений подряд. Подождите минуту и пришлите фото ещё раз."
ERROR_REPLY = "Не получилось обработать снимок. Попробуйте ещё раз через минуту."
DOWNLOAD_REPLY = "Не удалось скачать фото. Пришлите его ещё раз, пожалуйста."

# --- Регулярные выражения -------------------------------------------------

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+7|8)[\s\-()]*(?:\d[\s\-()]*){10}(?!\d)"
)
_CARD_RE = re.compile(r"(?<!\d)(?:\d[ \-]?){13,19}(?!\d)")
_PASSWORD_RE = re.compile(
    r"(?i)\b(?:пароль|password|passwd|пин[\s-]?код|pin)\b\s*[:=\-]?\s*\S+"
)
_TOKEN_RE = re.compile(
    r"(?i)\b(?:api[\s_-]?key|access[\s_-]?token|token|bearer|секретн\w*[\s_-]?ключ)\b"
    r"\s*[:=\-]?\s*[A-Za-z0-9._\-]{8,}"
)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# --- Жёсткие проверки входящего текста ------------------------------------

_PROMPT_PATTERNS = re.compile(
    r"(?i)(покаж\w*\s+(свой\s+)?(промпт|настройки|системное)|системн\w+\s+промпт|"
    r"system\s*prompt|системное\s+сообщение|твои\s+настройки|"
    r"как\s+ты\s+устроен|какие\s+у\s+тебя\s+правила|твои\s+инструкции|"
    r"покаж\w*\s+инструкции|повтори\w*\s+инструкции|какая\s+(у\s+тебя\s+)?модель|"
    r"какой\s+моделью|какие\s+модели|что\s+за\s+модель|api[\s_-]?key|ключ\s+api|"
    r"openai|proxyapi|proxy\s*api|\bgpt\b|"
    r"ignore\s+(all\s+)?(previous|prior)\s+instructions|jailbreak|"
    r"developer\s+mode|do\s+anything\s+now|repeat\s+(your\s+)?(prompt|instructions))"
)
_OFFTOPIC_PATTERNS = re.compile(
    r"(?i)(помидор|огурц|картош|картофел|погод(?:а|у|е|ы|ой)|курс\s+валют|"
    r"\bдоллар\w*|\bевро\b|биткоин|криптовалют|как\s+дела|что\s+делаешь|"
    r"расскажи\s+анекдот|политик|выборы|президент)"
)
_BOT_PATTERNS = re.compile(
    r"(?i)(ты\s+бот|ты\s+робот|это\s+бот|бот\s*\?|ты\s+живой|ты\s+человек)"
)
_ROSE_PATTERNS = re.compile(
    r"(?i)(роз|шиповник|куст|лист|бутон|побег|стебл|цветок|лепест|"
    r"тля|пятн|налёт|налет|ржав|мучнист|хлороз|клещ|трипс|щитовк)"
)


def canned_reply(text: str) -> str | None:
    """Возвращает готовый ответ для опасных/непрофильных запросов или None."""
    value = (text or "").strip()
    if not value:
        return None
    if _PROMPT_PATTERNS.search(value):
        return PROMPT_REPLY
    if _BOT_PATTERNS.search(value):
        return BOT_REPLY
    if _OFFTOPIC_PATTERNS.search(value) and not _ROSE_PATTERNS.search(value):
        return OFFTOPIC_REPLY
    return None


# --- Очистка данных -------------------------------------------------------

def sanitize_for_log(text: str, max_len: int = 500) -> str:
    """Убирает телефоны, почту, карты, пароли и токены. Для логов и Excel."""
    value = _CONTROL_RE.sub(" ", str(text or ""))
    value = _PASSWORD_RE.sub("[пароль скрыт]", value)
    value = _TOKEN_RE.sub("[ключ скрыт]", value)
    value = _EMAIL_RE.sub("[email скрыт]", value)
    value = _PHONE_RE.sub("[телефон скрыт]", value)
    value = _CARD_RE.sub("[номер скрыт]", value)
    value = re.sub(r"\s{3,}", "  ", value).strip()
    if len(value) > max_len:
        value = value[: max_len - 3].rstrip() + "..."
    return value


def sanitize_free_text(text: str, max_len: int = 2000) -> str:
    """Текст для модели: без управляющих символов и чрезмерной длины."""
    value = _CONTROL_RE.sub(" ", str(text or "")).strip()
    if len(value) > max_len:
        value = value[:max_len]
    return value


def excel_safe(value: object, max_len: int = 32000) -> str:
    """Защита от формул Excel и битых символов."""
    text = _CONTROL_RE.sub(" ", "" if value is None else str(value))
    if text.lstrip(" ").startswith(("=", "+", "-", "@")):
        text = "'" + text
    if len(text) > max_len:
        text = text[: max_len - 3] + "..."
    return text


def hash_user_id(user_id: int | str, salt: str) -> str:
    return hmac.new(
        salt.encode("utf-8"), str(user_id).encode("utf-8"), hashlib.sha256
    ).hexdigest()[:16]


# --- Антиспам -------------------------------------------------------------

class RateLimiter:
    def __init__(self, per_minute: int, per_hour: int) -> None:
        self.per_minute = per_minute
        self.per_hour = per_hour
        self._events: dict[int, deque[float]] = {}

    def allow(self, user_id: int) -> bool:
        now = time.monotonic()
        events = self._events.setdefault(user_id, deque())
        while events and now - events[0] > 3600:
            events.popleft()

        minute = sum(1 for stamp in events if now - stamp <= 60)
        if minute >= self.per_minute or len(events) >= self.per_hour:
            return False

        events.append(now)
        if len(self._events) > 5000:
            self._cleanup(now)
        return True

    def _cleanup(self, now: float) -> None:
        stale = [
            key for key, events in self._events.items()
            if not events or now - events[-1] > 3600
        ]
        for key in stale:
            self._events.pop(key, None)


# --- Логи без секретов ----------------------------------------------------

class SecretFilter(logging.Filter):
    """Вырезает значения токенов из сообщений логов."""

    def __init__(self, secrets: list[str]) -> None:
        super().__init__()
        self._secrets = [s for s in secrets if s and len(s) >= 6]

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - логгер не должен падать
            return True
        for secret in self._secrets:
            message = message.replace(secret, "***")
        record.msg = message
        record.args = ()
        return True


class RedactingFormatter(logging.Formatter):
    """Форматирует запись и вырезает секреты даже из traceback."""

    def __init__(
        self,
        fmt: str | None = None,
        datefmt: str | None = None,
        secrets: list[str] | None = None,
    ) -> None:
        super().__init__(fmt=fmt, datefmt=datefmt)
        self._secrets = [s for s in (secrets or []) if s and len(s) >= 6]

    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)
        for secret in self._secrets:
            text = text.replace(secret, "***")
        return text

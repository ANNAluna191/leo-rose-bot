"""Лео — бот-диагност роз для сообщества ВКонтакте.

Запуск:
    python main.py
Проверка настроек без подключения к ВК:
    python main.py --check
"""

from __future__ import annotations

import argparse
import json
import logging
import secrets
import sys
import threading
import time
from collections import defaultdict, deque
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

import vk_api
from vk_api.bot_longpoll import VkBotEventType, VkBotLongPoll

from config import BASE_DIR, ConfigError, Settings, load_settings
from llm import LLMClient, LLMError, merge_vision_results
from photos import (
    PhotoError,
    cleanup_photos,
    download_photo,
    photo_urls,
    prepare_image,
    save_photo,
)
from prompts import PromptError, fill_prompt, format_history, load_prompts
from security import (
    DOWNLOAD_REPLY,
    ERROR_REPLY,
    NO_PHOTO_REPLY,
    NOT_ROSE_REPLY,
    OFFTOPIC_REPLY,
    RATE_REPLY,
    RateLimiter,
    RedactingFormatter,
    SecretFilter,
    canned_reply,
    hash_user_id,
    sanitize_for_log,
    sanitize_free_text,
)
from storage import ExcelLogger
from treatments import TreatmentBook

logger = logging.getLogger("leo")

CLASS_RU = {
    "black_spot": "чёрная пятнистость",
    "powdery_mildew": "мучнистая роса",
    "downy_mildew": "ложная мучнистая роса",
    "rust": "ржавчина",
    "gray_mold": "серая гниль",
    "chlorosis": "хлороз",
    "aphids": "тля",
    "spider_mite": "паутинный клещ",
    "thrips": "трипсы",
    "scale_insect": "щитовка",
    "healthy": "признаков болезней и вредителей не видно",
    "not_rose": "не роза",
    "unknown": "недостаточно данных",
}

SERVICE_CLASSES = {"healthy", "not_rose", "unknown"}


def setup_logging(settings: Settings) -> None:
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass

    fmt = "%(asctime)s %(levelname)s %(name)s: %(message)s"
    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(RedactingFormatter(fmt, secrets=settings.secrets))
    file_handler = RotatingFileHandler(
        settings.log_dir / "leo.log",
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setFormatter(RedactingFormatter(fmt, secrets=settings.secrets))

    secret_filter = SecretFilter(settings.secrets)
    for handler in (stream, file_handler):
        handler.addFilter(secret_filter)

    logging.basicConfig(level=logging.INFO, handlers=[stream, file_handler], force=True)
    for noisy in ("httpx", "httpcore", "openai", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def is_supported_event(event_type: object, test_outgoing_photos: bool) -> bool:
    """message_new — входящие; message_reply — исходящие, только в тестовом режиме."""
    name = getattr(event_type, "value", str(event_type))
    if name == VkBotEventType.MESSAGE_NEW.value:
        return True
    return test_outgoing_photos and name == VkBotEventType.MESSAGE_REPLY.value


def is_fresh_message(
    event_date: int,
    local_time: float,
    time_offset: float,
    max_age: int = 900,
) -> bool:
    """Свежесть события с учётом разницы локальных часов и времени ВК."""
    if not event_date:
        return True
    return local_time + time_offset - event_date <= max_age


def select_outgoing_photos(
    history_items: list[dict],
    group_id: int,
    local_time: float,
    time_offset: float,
) -> list[dict]:
    """Исходящие фото сообщества из истории диалога, от старых к новым.

    Нужны для тестового режима: ВК не всегда присылает Long Poll событие
    на фото, отправленное из интерфейса сообщества, поэтому бот
    дополнительно просматривает историю диалогов.
    """
    if not group_id:
        return []
    selected: list[dict] = []
    for message in reversed(history_items):
        if not message.get("out"):
            continue
        if int(message.get("from_id") or 0) != -group_id:
            continue
        if not photo_urls(message.get("attachments") or [], 1):
            continue
        if not is_fresh_message(
            int(message.get("date") or 0),
            local_time,
            time_offset,
        ):
            continue
        selected.append(message)
    return selected


def split_message(text: str, limit: int = 3500) -> list[str]:
    """ВК не любит слишком длинные сообщения — режем по абзацам."""
    value = (text or "").strip()
    if not value:
        return []
    chunks: list[str] = []
    while len(value) > limit:
        cut = value.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = value.rfind(" ", 0, limit)
        if cut < 1:
            cut = limit
        chunk = value[:cut].strip()
        if chunk:
            chunks.append(chunk)
        value = value[cut:].strip()
    if value:
        chunks.append(value)
    return chunks


def treatment_for(merged: dict, confidence_threshold: float, book: TreatmentBook) -> dict:
    top = (merged.get("top") or [{}])[0]
    code = top.get("class", "unknown")
    confidence = float(top.get("confidence", 0.0))

    if not merged.get("is_rose") or code in SERVICE_CLASSES:
        return {
            "found": False,
            "for_class": code,
            "active_ingredients": [],
            "products": [],
            "dosage": None,
            "waiting_period_days": None,
            "notes": "Препараты не нужны или диагноз не требует назначения.",
            "source": f"treatments.json, версия {book.version}",
        }
    if confidence < confidence_threshold:
        return {
            "found": False,
            "for_class": code,
            "active_ingredients": [],
            "products": [],
            "dosage": None,
            "waiting_period_days": None,
            "notes": "Уверенность ниже порога: лечение не назначается до повторного снимка.",
            "source": f"treatments.json, версия {book.version}",
        }
    return book.lookup(code)


def log_record(
    *,
    settings: Settings,
    user_id: int,
    peer_id: int,
    text: str,
    photo_paths: list[Path],
    merged: dict | None,
    treatment: dict | None,
    reply: str,
    latency_ms: int,
    status: str,
    error: str = "",
    photo_count: int | None = None,
) -> dict:
    top = ((merged or {}).get("top") or [{}])[0]
    others = ((merged or {}).get("top") or [])[1:]
    code = top.get("class", "")

    return {
        "datetime": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "dialog_id": f"vk-{hash_user_id(f'peer:{peer_id}', settings.user_hash_salt)}",
        "user_id_hash": hash_user_id(user_id, settings.user_hash_salt),
        "region": "не указан",
        "user_text": sanitize_for_log(text, 500),
        "photo_count": photo_count if photo_count is not None else len(photo_paths),
        "photo_path": "; ".join(
            str(path.relative_to(BASE_DIR)) if path.is_relative_to(BASE_DIR) else str(path)
            for path in photo_paths
        ),
        "is_rose": (merged or {}).get("is_rose", ""),
        "image_quality": (merged or {}).get("image_quality", ""),
        "top_class": code,
        "top_confidence": top.get("confidence", ""),
        "other_classes": "; ".join(
            f"{item.get('class')}:{item.get('confidence')}" for item in others
        ),
        "severity": (merged or {}).get("severity", ""),
        "affected_percent": (merged or {}).get("affected_area_percent", ""),
        "bot_diagnosis": CLASS_RU.get(code, code),
        "bot_recommendations": (
            ", ".join((treatment or {}).get("active_ingredients", []))
            or (treatment or {}).get("notes", "")
        ),
        "treatment_source": (treatment or {}).get("source", ""),
        "needs_more_photos": (merged or {}).get("needs_more_photos", ""),
        "response_text": sanitize_for_log(reply, 1500),
        "model_vision": f"proxyapi/{settings.vision_model}",
        "model_text": f"proxyapi/{settings.text_model}",
        "latency_ms": latency_ms,
        "status": status,
        "manager_verdict": "",
        "manager_comment": "",
        "manager_reply": "",
        "consent_training": "false",
        "error": sanitize_for_log(error, 300),
    }


class LeoBot:
    def __init__(self, settings: Settings, prompts: dict[str, str], book: TreatmentBook) -> None:
        self.settings = settings
        self.prompts = prompts
        self.book = book
        self.llm = LLMClient(settings)
        self.excel = ExcelLogger(settings.excel_path)
        self.limiter = RateLimiter(settings.rate_per_minute, settings.rate_per_hour)
        self.history: dict[int, list[dict[str, str]]] = defaultdict(list)
        self._recent_messages: deque[tuple[int, int]] = deque(maxlen=500)
        self._message_lock = threading.RLock()
        self._last_cleanup = datetime.now().date()

        self.vk_session = vk_api.VkApi(
            token=settings.vk_token,
            api_version=settings.vk_api_version,
        )
        self.vk = self.vk_session.get_api()
        # Отдельная сессия для тестового опроса истории: requests.Session
        # не рассчитан на одновременные запросы из двух потоков.
        self.poll_session = vk_api.VkApi(
            token=settings.vk_token,
            api_version=settings.vk_api_version,
        )
        self.poll_vk = self.poll_session.get_api()
        self.time_offset = self._server_time_offset()
        self.longpoll = VkBotLongPoll(self.vk_session, settings.vk_group_id, wait=25)

    def _server_time_offset(self) -> float:
        """Разница между временем ВК и локальными часами, секунды."""
        try:
            offset = int(self.vk.utils.getServerTime()) - int(time.time())
        except Exception:  # noqa: BLE001 - без времени ВК бот должен работать
            logger.warning("Не удалось получить время ВК, использую локальные часы")
            return 0.0
        if abs(offset) > 60:
            logger.warning(
                "Локальные часы отличаются от времени ВК на %s сек. "
                "Для фильтра старых сообщений использую время ВК.",
                offset,
            )
        return float(offset)

    # --- вспомогательные действия -------------------------------------

    def send(self, peer_id: int, text: str) -> None:
        for chunk in split_message(text):
            self.vk.messages.send(
                peer_id=peer_id,
                message=chunk,
                random_id=secrets.randbits(63),
            )

    def remember(self, user_id: int, role: str, content: str) -> None:
        record = {"role": role, "content": content}
        self.history[user_id].append(record)
        limit = self.settings.history_limit * 2
        if len(self.history[user_id]) > limit:
            self.history[user_id] = self.history[user_id][-limit:]
        if len(self.history) > 5000:
            self.history.pop(next(iter(self.history)))

    def maybe_cleanup_photos(self) -> None:
        today = datetime.now().date()
        if getattr(self, "_last_cleanup", None) == today:
            return
        self._last_cleanup = today
        removed = cleanup_photos(self.settings.photo_dir, self.settings.photo_retention_days)
        if removed:
            logger.info("Удалено старых фото: %s", removed)

    # --- обработка сообщения ------------------------------------------

    def handle_message(self, message: dict) -> None:
        started = time.monotonic()
        user_id = int(message.get("from_id") or 0)
        peer_id = int(message.get("peer_id") or user_id)
        raw_text = str(message.get("text") or "")
        text = sanitize_for_log(raw_text, 2000)
        attachments = message.get("attachments") or []

        message_id = int(message.get("id") or 0)

        outgoing = bool(message.get("out")) or user_id <= 0
        if outgoing:
            # В тестовом режиме разрешаем исходящие фото, отправленные
            # от имени сообщества. Только фото: текстовые ответы бота
            # и любые сообщения без картинки игнорируются, чтобы не
            # было зацикливания «бот ответил сам себе».
            if not self.settings.test_outgoing_photos:
                return
            group_id = self.settings.vk_group_id or 0
            if user_id != -group_id or peer_id <= 0:
                return
            if not photo_urls(attachments, 1):
                return
            # Диалог принадлежит пользователю peer_id, по нему и ведём
            # историю, лимиты и хеш в журнале.
            user_id = peer_id

        # Дедупликация — только после проверки, что сообщение вообще
        # будем обрабатывать. Иначе событие без ссылки на фото «съедало»
        # бы ключ, и копия из истории уже не обработалась бы.
        recent = getattr(self, "_recent_messages", None)
        if recent is not None and message_id:
            key = (peer_id, message_id)
            if key in recent:
                return
            recent.append(key)

        if outgoing:
            logger.info("Тестовый режим: обрабатываю исходящее фото")

        self.maybe_cleanup_photos()

        if not self.limiter.allow(user_id):
            self.send(peer_id, RATE_REPLY)
            self.excel.log(
                log_record(
                    settings=self.settings,
                    user_id=user_id,
                    peer_id=peer_id,
                    text=text,
                    photo_paths=[],
                    merged=None,
                    treatment=None,
                    reply=RATE_REPLY,
                    latency_ms=int((time.monotonic() - started) * 1000),
                    status="rate_limited",
                )
            )
            return

        canned = canned_reply(raw_text)
        if canned == OFFTOPIC_REPLY and attachments:
            # Фото важнее подписи: если человек прислал снимок розы,
            # анализируем его, а не отвечаем шаблоном про офтоп.
            canned = None
        if canned:
            self.send(peer_id, canned)
            self.excel.log(
                log_record(
                    settings=self.settings,
                    user_id=user_id,
                    peer_id=peer_id,
                    text=text,
                    photo_paths=[],
                    merged=None,
                    treatment=None,
                    reply=canned,
                    latency_ms=int((time.monotonic() - started) * 1000),
                    status="canned",
                )
            )
            return

        urls = photo_urls(attachments, self.settings.max_photos_per_message)
        if not urls:
            self.send(peer_id, NO_PHOTO_REPLY)
            self.excel.log(
                log_record(
                    settings=self.settings,
                    user_id=user_id,
                    peer_id=peer_id,
                    text=text,
                    photo_paths=[],
                    merged=None,
                    treatment=None,
                    reply=NO_PHOTO_REPLY,
                    latency_ms=int((time.monotonic() - started) * 1000),
                    status="no_photo",
                )
            )
            return

        saved_paths: list[Path] = []
        results: list[dict] = []

        for url in urls:
            try:
                raw = download_photo(
                    url,
                    self.settings.max_photo_bytes,
                    self.settings.request_timeout,
                )
                prepared = prepare_image(raw, self.settings.max_image_side)
            except PhotoError as exc:
                logger.warning("Фото не принято: %s", exc)
                continue

            if self.settings.store_photos:
                try:
                    saved_paths.append(save_photo(self.settings.photo_dir, prepared))
                except OSError as exc:
                    logger.warning("Не удалось сохранить фото: %s", exc)

            try:
                results.append(self.llm.analyze_photo(prepared))
            except LLMError as exc:
                logger.error("Ошибка зрения: %s", exc)
                continue

        if not results:
            self.send(peer_id, DOWNLOAD_REPLY)
            self.excel.log(
                log_record(
                    settings=self.settings,
                    user_id=user_id,
                    peer_id=peer_id,
                    text=text,
                    photo_paths=saved_paths,
                    merged=None,
                    treatment=None,
                    reply=DOWNLOAD_REPLY,
                    latency_ms=int((time.monotonic() - started) * 1000),
                    status="photo_error",
                    error="PhotoError",
                    photo_count=len(urls),
                )
            )
            return

        merged = merge_vision_results(results)

        if not merged.get("is_rose"):
            self.send(peer_id, NOT_ROSE_REPLY)
            self.excel.log(
                log_record(
                    settings=self.settings,
                    user_id=user_id,
                    peer_id=peer_id,
                    text=text,
                    photo_paths=saved_paths,
                    merged=merged,
                    treatment=None,
                    reply=NOT_ROSE_REPLY,
                    latency_ms=int((time.monotonic() - started) * 1000),
                    status="not_rose",
                    photo_count=len(urls),
                )
            )
            return

        treatment = treatment_for(merged, self.settings.confidence_threshold, self.book)
        history_text = format_history(self.history.get(user_id, []), self.settings.history_limit)

        system_prompt = fill_prompt(
            self.prompts["main"],
            {
                "TODAY": datetime.now().strftime("%Y-%m-%d"),
                "USER_REGION": "не указан",
                "PHOTO_COUNT": str(len(urls)),
                "CONFIDENCE_THRESHOLD": f"{self.settings.confidence_threshold:.2f}",
                "VISION_RESULT": json.dumps(merged, ensure_ascii=False, indent=2),
                "TREATMENT_RESULT": json.dumps(treatment, ensure_ascii=False, indent=2),
                "HISTORY": history_text,
            },
        )

        user_text = text or "Пользователь прислал фото без текста."
        try:
            reply = self.llm.generate_reply(system_prompt, user_text)
        except LLMError as exc:
            logger.error("Ошибка текстовой модели: %s", exc)
            self.send(peer_id, ERROR_REPLY)
            self.excel.log(
                log_record(
                    settings=self.settings,
                    user_id=user_id,
                    peer_id=peer_id,
                    text=text,
                    photo_paths=saved_paths,
                    merged=merged,
                    treatment=treatment,
                    reply=ERROR_REPLY,
                    latency_ms=int((time.monotonic() - started) * 1000),
                    status="llm_error",
                    error="LLMError",
                    photo_count=len(urls),
                )
            )
            return

        reply = sanitize_free_text(reply, 4000)
        self.send(peer_id, reply)
        self.remember(user_id, "user", user_text)
        self.remember(user_id, "assistant", reply)

        self.excel.log(
            log_record(
                settings=self.settings,
                user_id=user_id,
                peer_id=peer_id,
                text=text,
                photo_paths=saved_paths,
                merged=merged,
                treatment=treatment,
                reply=reply,
                latency_ms=int((time.monotonic() - started) * 1000),
                status="answered",
                photo_count=len(urls),
            )
        )

    # --- цикл Long Poll ------------------------------------------------

    def _start_outgoing_poller(self) -> None:
        self._seed_recent_messages()
        thread = threading.Thread(
            target=self._poll_outgoing_photos,
            name="leo-outgoing-test",
            daemon=True,
        )
        thread.start()
        logger.warning("Запущен фоновый опрос исходящих фото (тестовый режим)")

    def _seed_recent_messages(self) -> None:
        """Помечает уже существующие сообщения обработанными.

        Чтобы после перезапуска бот не отвечал повторно на старые
        исходящие фото из истории диалогов.
        """
        try:
            conversations = self.poll_vk.messages.getConversations(count=20)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Не удалось прочитать историю для тестового режима: %s",
                type(exc).__name__,
            )
            return
        seeded = 0
        for item in conversations.get("items", []):
            last = item.get("last_message") or {}
            peer_id = int(last.get("peer_id") or 0)
            if not 0 < peer_id < 2_000_000_000:
                continue
            try:
                history = self.poll_vk.messages.getHistory(peer_id=peer_id, count=20)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Не удалось прочитать историю диалога для теста: %s",
                    type(exc).__name__,
                )
                continue
            for index, message in enumerate(history.get("items", [])):
                message_id = int(message.get("id") or 0)
                if index == 0 and self._is_unanswered_outgoing_photo(message):
                    # Последнее сообщение — фото сообщества без ответа.
                    # Не помечаем его, чтобы тестовый опрос ответил.
                    logger.info(
                        "Тестовый режим: последнее исходящее фото без ответа "
                        "будет обработано"
                    )
                    continue
                if message_id:
                    self._recent_messages.append((peer_id, message_id))
                    seeded += 1
        logger.info("Тестовый режим: помечено старых сообщений %s", seeded)

    def _is_unanswered_outgoing_photo(self, message: dict) -> bool:
        group_id = self.settings.vk_group_id or 0
        return (
            bool(message.get("out"))
            and int(message.get("from_id") or 0) == -group_id
            and bool(photo_urls(message.get("attachments") or [], 1))
        )

    def _poll_outgoing_photos(self) -> None:
        """Страховка для тестового режима: ВК может не присылать событие
        на фото, отправленное из интерфейса сообщества."""
        while True:
            try:
                self._scan_outgoing_photos()
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Тестовый опрос исходящих фото: %s", type(exc).__name__
                )
            time.sleep(5)

    def _scan_outgoing_photos(self) -> None:
        conversations = self.poll_vk.messages.getConversations(count=20)
        for item in conversations.get("items", []):
            last = item.get("last_message") or {}
            peer_id = int(last.get("peer_id") or 0)
            if not 0 < peer_id < 2_000_000_000:
                continue
            history = self.poll_vk.messages.getHistory(peer_id=peer_id, count=20)
            candidates = select_outgoing_photos(
                history.get("items") or [],
                self.settings.vk_group_id or 0,
                time.time(),
                getattr(self, "time_offset", 0.0),
            )
            for message in candidates:
                with self._message_lock:
                    self.handle_message(message)

    def run(self) -> None:
        logger.info(
            "Лео запущен. Группа: %s. Модели: %s / %s",
            self.settings.vk_group_id,
            self.settings.vision_model,
            self.settings.text_model,
        )
        if self.settings.test_outgoing_photos:
            logger.warning(
                "Включён тестовый режим TEST_OUTGOING_PHOTOS: "
                "бот обрабатывает исходящие фото сообщества"
            )
            self._start_outgoing_poller()
        while True:
            try:
                for event in self.longpoll.listen():
                    if not is_supported_event(
                        event.type, self.settings.test_outgoing_photos
                    ):
                        continue
                    obj = event.object
                    if isinstance(obj, dict):
                        candidate = obj.get("message")
                        if isinstance(candidate, dict):
                            message = candidate
                        elif "from_id" in obj or "peer_id" in obj:
                            message = obj
                        else:
                            message = None
                    else:
                        message = getattr(obj, "message", None)
                    if not isinstance(message, dict):
                        continue
                    logger.info(
                        "Событие: %s, исходящее=%s, вложения=%s, ссылок_на_фото=%s",
                        getattr(event.type, "value", event.type),
                        bool(message.get("out")),
                        [
                            str(attachment.get("type"))
                            for attachment in message.get("attachments") or []
                        ],
                        len(photo_urls(message.get("attachments") or [], 3)),
                    )
                    event_date = int(message.get("date") or 0)
                    if not is_fresh_message(
                        event_date,
                        time.time(),
                        getattr(self, "time_offset", 0.0),
                    ):
                        continue
                    try:
                        with self._message_lock:
                            self.handle_message(message)
                    except Exception:
                        logger.exception("Ошибка обработки сообщения")
                        peer_id = int(message.get("peer_id") or message.get("from_id") or 0)
                        if peer_id:
                            try:
                                self.send(peer_id, ERROR_REPLY)
                            except Exception:
                                logger.exception("Не удалось отправить сообщение об ошибке")
            except KeyboardInterrupt:
                logger.info("Остановка по Ctrl+C")
                return
            except Exception as exc:  # noqa: BLE001
                logger.error("Long Poll прервался: %s. Повтор через 5 секунд.", type(exc).__name__)
                time.sleep(5)


def test_local_photo(
    settings: Settings,
    prompts: dict[str, str],
    book: TreatmentBook,
    path: Path,
) -> int:
    """Прогоняет одно локальное фото через ProxyAPI, не подключаясь к ВК."""
    if not settings.proxyapi_key:
        print("Не задан PROXYAPI_KEY в .env")
        return 2
    if not path.is_file():
        print(f"Файл не найден: {path}")
        return 2

    try:
        raw = path.read_bytes()
        if len(raw) > settings.max_photo_bytes:
            print("Файл больше MAX_PHOTO_BYTES")
            return 2
        prepared = prepare_image(raw, settings.max_image_side)
    except (OSError, PhotoError) as exc:
        print(f"Не удалось прочитать фото: {exc}")
        return 2

    try:
        llm = LLMClient(settings)
        merged = llm.analyze_photo(prepared)
        treatment = treatment_for(merged, settings.confidence_threshold, book)
        system_prompt = fill_prompt(
            prompts["main"],
            {
                "TODAY": datetime.now().strftime("%Y-%m-%d"),
                "USER_REGION": "не указан",
                "PHOTO_COUNT": "1",
                "CONFIDENCE_THRESHOLD": f"{settings.confidence_threshold:.2f}",
                "VISION_RESULT": json.dumps(merged, ensure_ascii=False, indent=2),
                "TREATMENT_RESULT": json.dumps(treatment, ensure_ascii=False, indent=2),
                "HISTORY": "История пуста.",
            },
        )
        reply = llm.generate_reply(
            system_prompt, "Тестовое фото для проверки настроек."
        )
    except (LLMError, PromptError) as exc:
        print(f"Ошибка модели: {exc}")
        return 2

    print("--- VISION_RESULT ---")
    print(json.dumps(merged, ensure_ascii=False, indent=2))
    print("--- TREATMENT_RESULT ---")
    print(json.dumps(treatment, ensure_ascii=False, indent=2))
    print("--- ОТВЕТ БОТА ---")
    print(reply)
    print("--- Проверка завершена. В ВК ничего не отправлено и не записано. ---")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Лео — бот-диагност роз ВКонтакте")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check",
        action="store_true",
        help="проверить настройки и промпт, не подключаясь к ВК",
    )
    mode.add_argument(
        "--test-photo",
        type=Path,
        metavar="FILE",
        help="прогнать локальное фото через ProxyAPI без ВК",
    )
    args = parser.parse_args()

    try:
        settings = load_settings(require_credentials=not args.test_photo)
    except ConfigError as exc:
        print(f"Ошибка конфигурации: {exc}")
        return 2

    setup_logging(settings)

    try:
        prompts = load_prompts()
    except PromptError as exc:
        logger.error("Ошибка промпта: %s", exc)
        return 2

    book = TreatmentBook()
    removed = cleanup_photos(settings.photo_dir, settings.photo_retention_days)
    if removed:
        logger.info("Удалено старых фото: %s", removed)

    if args.test_photo:
        return test_local_photo(settings, prompts, book, args.test_photo)

    if args.check:
        print("Конфигурация: OK")
        print(f"Группа ВК: {settings.vk_group_id}")
        print(f"ProxyAPI: {settings.proxyapi_base_url}")
        print(f"Модели: {settings.vision_model} / {settings.text_model}")
        print(f"Промпт: {len(prompts['main'])} символов, зрение: {len(prompts['vision'])} символов")
        print(f"Справочник препаратов: версия {book.version}")
        print(f"Excel: {settings.excel_path}")
        print(
            "Тестовый режим исходящих фото: "
            + ("ВКЛЮЧЁН" if settings.test_outgoing_photos else "выключен")
        )
        print("Секреты: заданы, в вывод не попадают")
        return 0

    try:
        bot = LeoBot(settings, prompts, book)
    except Exception as exc:  # noqa: BLE001
        logger.error("Не удалось подключиться к ВК: %s", type(exc).__name__)
        return 2

    bot.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

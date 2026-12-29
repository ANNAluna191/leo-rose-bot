"""Конфигурация бота. Все секреты читаются только из .env / окружения."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent


class ConfigError(RuntimeError):
    """Не хватает обязательных настроек."""


@dataclass(frozen=True)
class Settings:
    vk_token: str
    vk_group_id: int | None
    vk_api_version: str
    proxyapi_key: str
    proxyapi_base_url: str
    text_model: str
    vision_model: str
    confidence_threshold: float
    history_limit: int
    request_timeout: int
    max_tokens: int
    temperature: float

    excel_path: Path
    photo_dir: Path
    log_dir: Path
    store_photos: bool
    photo_retention_days: int
    max_photo_bytes: int
    max_image_side: int
    max_photos_per_message: int

    rate_per_minute: int
    rate_per_hour: int
    user_hash_salt: str
    test_outgoing_photos: bool

    @property
    def secrets(self) -> list[str]:
        return [self.vk_token, self.proxyapi_key]


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} должен быть целым числом") from exc


def _env_float(name: str, default: float) -> float:
    raw = _env(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} должен быть числом") from exc


def _env_bool(name: str, default: bool) -> bool:
    raw = _env(name).lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "да", "on"}:
        return True
    if raw in {"0", "false", "no", "нет", "off"}:
        return False
    raise ConfigError(f"{name} должен быть true или false")


def _load_or_create_salt(path: Path) -> str:
    """Стабильная соль для хеширования ID. Создаётся один раз, права 0600."""
    if path.exists():
        value = path.read_text(encoding="utf-8").strip()
        if value:
            return value
    path.parent.mkdir(parents=True, exist_ok=True)
    value = secrets.token_hex(32)
    path.write_text(value, encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        # На Windows ACL выставляется отдельно; файл всё равно в data/.
        pass
    return value


def load_settings(require_credentials: bool = True) -> Settings:
    """Читает .env. При require_credentials=False возвращает и пустые ключи (для тестов)."""
    load_dotenv(BASE_DIR / ".env", override=False)

    vk_token = _env("VK_TOKEN")
    proxyapi_key = _env("PROXYAPI_KEY")
    group_raw = _env("VK_GROUP_ID")
    group_id: int | None = None
    if group_raw:
        try:
            group_id = int(group_raw)
        except ValueError as exc:
            raise ConfigError("VK_GROUP_ID должен быть числом") from exc
        if group_id <= 0:
            raise ConfigError("VK_GROUP_ID указывается без минуса, например 123456789")

    missing: list[str] = []
    if not vk_token:
        missing.append("VK_TOKEN")
    if not proxyapi_key:
        missing.append("PROXYAPI_KEY")
    if group_id is None:
        missing.append("VK_GROUP_ID")

    if require_credentials and missing:
        raise ConfigError(
            "Не заполнены обязательные настройки: "
            + ", ".join(missing)
            + ". Скопируйте .env.example в .env и укажите значения."
        )

    threshold = _env_float("CONFIDENCE_THRESHOLD", 0.65)
    if not 0.0 <= threshold <= 1.0:
        raise ConfigError("CONFIDENCE_THRESHOLD должен быть от 0 до 1")

    temperature = _env_float("TEMPERATURE", 0.4)
    if not 0.0 <= temperature <= 1.5:
        raise ConfigError("TEMPERATURE должен быть от 0 до 1.5")

    salt = _env("USER_HASH_SALT")
    if not salt:
        salt = _load_or_create_salt(BASE_DIR / "data" / ".user_salt")

    return Settings(
        vk_token=vk_token,
        vk_group_id=group_id,
        vk_api_version=_env("VK_API_VERSION", "5.199"),
        proxyapi_key=proxyapi_key,
        proxyapi_base_url=_env("PROXYAPI_BASE_URL", "https://api.proxyapi.ru/openai/v1").rstrip("/"),
        text_model=_env("OPENAI_MODEL", "gpt-4o"),
        vision_model=_env("VISION_MODEL", "gpt-4o"),
        confidence_threshold=threshold,
        history_limit=max(2, _env_int("HISTORY_LIMIT", 10)),
        request_timeout=max(10, _env_int("REQUEST_TIMEOUT", 60)),
        max_tokens=max(200, _env_int("MAX_TOKENS", 900)),
        temperature=temperature,
        excel_path=BASE_DIR / _env("EXCEL_PATH", "data/requests.xlsx"),
        photo_dir=BASE_DIR / _env("PHOTO_DIR", "data/photos"),
        log_dir=BASE_DIR / _env("LOG_DIR", "logs"),
        store_photos=_env_bool("STORE_PHOTOS", True),
        photo_retention_days=max(1, _env_int("PHOTO_RETENTION_DAYS", 30)),
        max_photo_bytes=max(1_000_000, _env_int("MAX_PHOTO_BYTES", 15 * 1024 * 1024)),
        max_image_side=max(512, _env_int("MAX_IMAGE_SIDE", 1600)),
        max_photos_per_message=min(5, max(1, _env_int("MAX_PHOTOS_PER_MESSAGE", 3))),
        rate_per_minute=max(1, _env_int("RATE_PER_MINUTE", 5)),
        rate_per_hour=max(1, _env_int("RATE_PER_HOUR", 30)),
        user_hash_salt=salt,
        test_outgoing_photos=_env_bool("TEST_OUTGOING_PHOTOS", False),
    )

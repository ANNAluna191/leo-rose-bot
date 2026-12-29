"""Скачивание, проверка и обезличивание фотографий."""

from __future__ import annotations

import io
import logging
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import requests
from PIL import Image, UnidentifiedImageError

logger = logging.getLogger(__name__)

Image.MAX_IMAGE_PIXELS = 40_000_000  # защита от decompression bomb

USER_AGENT = "LeoVKRoseBot/1.0 (+community diagnostics)"
ALLOWED_DOC_EXT = {"jpg", "jpeg", "png", "webp"}


class PhotoError(RuntimeError):
    pass


def latest_photo_url(photo: dict) -> str | None:
    if not isinstance(photo, dict):
        return None
    sizes = photo.get("sizes") or []
    if not isinstance(sizes, list) or not sizes:
        return None

    best: dict | None = None
    best_area = -1
    for item in sizes:
        if not isinstance(item, dict):
            continue
        try:
            area = int(item.get("width", 0)) * int(item.get("height", 0))
        except (TypeError, ValueError):
            continue
        if area > best_area:
            best = item
            best_area = area

    url = best.get("url") if best else None
    return str(url) if url else None


def photo_urls(attachments: list[dict], limit: int) -> list[str]:
    """Достаёт ссылки на самые крупные версии фото и картинки-документы."""
    urls: list[str] = []
    for attachment in attachments or []:
        if len(urls) >= limit:
            break
        if not isinstance(attachment, dict):
            continue
        kind = attachment.get("type")
        if kind == "photo":
            url = latest_photo_url(attachment.get("photo") or {})
            if url:
                urls.append(url)
        elif kind == "doc":
            doc = attachment.get("doc") or {}
            if not isinstance(doc, dict):
                continue
            ext = str(doc.get("ext", "")).lower()
            if ext not in ALLOWED_DOC_EXT:
                continue
            url = doc.get("url")
            if not url:
                preview = (doc.get("preview") or {}).get("photo") or {}
                url = latest_photo_url(preview)
            if url:
                urls.append(str(url))
    return urls[:limit]


def download_photo(url: str, max_bytes: int, timeout: int) -> bytes:
    parsed = urlsplit(url or "")
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise PhotoError("Некорректная ссылка на фото")
    if parsed.username or parsed.password:
        raise PhotoError("Некорректная ссылка на фото")

    try:
        with requests.get(
            url,
            stream=True,
            timeout=(10, timeout),
            headers={"User-Agent": USER_AGENT},
            allow_redirects=True,
        ) as response:
            response.raise_for_status()
            content_type = (response.headers.get("Content-Type") or "").lower()
            if content_type and not content_type.startswith(
                ("image/", "application/octet-stream")
            ):
                raise PhotoError("Ссылка ведёт не на изображение")

            declared = response.headers.get("Content-Length")
            if declared and int(declared) > max_bytes:
                raise PhotoError("Фото слишком большое")

            buffer = bytearray()
            for chunk in response.iter_content(chunk_size=64 * 1024):
                if not chunk:
                    continue
                buffer.extend(chunk)
                if len(buffer) > max_bytes:
                    raise PhotoError("Фото слишком большое")
            if not buffer:
                raise PhotoError("Пустой файл")
            return bytes(buffer)
    except PhotoError:
        raise
    except (requests.RequestException, ValueError) as exc:
        raise PhotoError(f"Ошибка скачивания: {type(exc).__name__}") from exc


def prepare_image(raw: bytes, max_side: int) -> bytes:
    """Перекодирует в JPEG, убирает EXIF и уменьшает размер."""
    try:
        with Image.open(io.BytesIO(raw)) as image:
            image.load()
            if image.width < 32 or image.height < 32:
                raise PhotoError("Слишком маленькое изображение")
            image = image.convert("RGB")
            image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            output = io.BytesIO()
            image.save(output, format="JPEG", quality=85, optimize=True)
            data = output.getvalue()
            if not data:
                raise PhotoError("Не удалось перекодировать изображение")
            return data
    except PhotoError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise PhotoError(f"Некорректное изображение: {type(exc).__name__}") from exc


def save_photo(photo_dir: Path, data: bytes) -> Path:
    now = datetime.now()
    folder = photo_dir / now.strftime("%Y") / now.strftime("%m") / now.strftime("%d")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{uuid.uuid4().hex}.jpg"
    path.write_bytes(data)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def cleanup_photos(photo_dir: Path, retention_days: int) -> int:
    """Удаляет фото старше срока хранения. Возвращает число удалённых файлов."""
    if not photo_dir.exists():
        return 0
    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    removed = 0
    for path in photo_dir.rglob("*.jpg"):
        try:
            modified = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
            if modified < cutoff:
                path.unlink(missing_ok=True)
                removed += 1
        except OSError:
            continue
    return removed

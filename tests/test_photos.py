import io

import pytest
from PIL import Image

from photos import PhotoError, download_photo, photo_urls, prepare_image


def test_largest_photo_is_chosen():
    attachments = [
        {
            "type": "photo",
            "photo": {
                "sizes": [
                    {"url": "small", "width": 100, "height": 100},
                    {"url": "large", "width": 1200, "height": 900},
                ]
            },
        },
        {"type": "doc", "doc": {"ext": "jpg", "url": "doc-url"}},
    ]
    assert photo_urls(attachments, limit=3) == ["large", "doc-url"]


def test_doc_preview_and_non_image_doc():
    attachments = [
        {
            "type": "doc",
            "doc": {
                "ext": "png",
                "preview": {
                    "photo": {
                        "sizes": [
                            {"url": "preview-small", "width": 90, "height": 90},
                            {"url": "preview-large", "width": 900, "height": 600},
                        ]
                    }
                },
            },
        },
        {"type": "doc", "doc": {"ext": "pdf", "url": "pdf-url"}},
    ]
    assert photo_urls(attachments, limit=3) == ["preview-large"]


def test_malformed_attachments_are_skipped():
    attachments = [
        None,
        "photo",
        {"type": "photo", "photo": {"sizes": [None, {"width": None}, {"url": "ok", "width": 10, "height": 10}]}},
    ]
    assert photo_urls(attachments, limit=3) == ["ok"]


def test_non_http_photo_url_is_rejected():
    with pytest.raises(PhotoError):
        download_photo("file:///C:/secret.txt", max_bytes=1000, timeout=5)
    with pytest.raises(PhotoError):
        download_photo("https://user:pass@example.com/photo.jpg", max_bytes=1000, timeout=5)


def test_exif_and_size_are_stripped():
    image = Image.new("RGB", (3000, 2000), "red")
    exif = Image.Exif()
    exif[0x010F] = "Secret Phone"
    raw = io.BytesIO()
    image.save(raw, format="JPEG", exif=exif)

    prepared = prepare_image(raw.getvalue(), max_side=800)

    with Image.open(io.BytesIO(prepared)) as result:
        assert result.width <= 800
        assert result.height <= 800
        assert not dict(result.getexif())
        assert result.format == "JPEG"

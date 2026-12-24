"""Image attachment validation, storage, and shared document path/error helpers."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from slipway import SlipwayError
from slipway.config import slipway_dir
from slipway.keys import is_valid_key

IMAGE_MAX = 5 * 1024 * 1024
IMAGES_PER_COMMENT = 6
IMAGE_TYPES: dict[str, str] = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "webp": "image/webp",
    "gif": "image/gif",
}
ATTACH_RE = re.compile(r"^[a-f0-9]{24}\.(png|jpg|webp|gif)$")
_GIF_MAGIC_RE = re.compile(rb"^GIF8[79]a")


def http_error(code: int, message: str) -> SlipwayError:
    return SlipwayError(message, code=code)


def _sha256_hex(data: str | bytes) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def _dir_of(key: str) -> Path:
    if not is_valid_key(key):
        raise http_error(400, "bad ticket key")
    return slipway_dir() / key


def image_kind(buf: bytes) -> str | None:
    """Detect image format strictly from magic bytes (PNG, JPEG, WebP, GIF; SVG refused)."""
    if len(buf) > 8 and buf[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if len(buf) > 3 and buf[0] == 0xFF and buf[1] == 0xD8 and buf[2] == 0xFF:
        return "jpg"
    if len(buf) > 12 and buf[:4] == b"RIFF" and buf[8:12] == b"WEBP":
        return "webp"
    if len(buf) > 6 and _GIF_MAGIC_RE.match(buf[:6]):
        return "gif"
    return None


def _attach_dir(key: str) -> Path:
    return _dir_of(key) / "review" / "attachments"


def save_image(key: str, buf: bytes) -> dict[str, Any]:
    """Validate and content-address store an uploaded review attachment image."""
    if not buf or len(buf) > IMAGE_MAX:
        raise http_error(413, f"an image must be at most {IMAGE_MAX // (1024 * 1024)} MB")
    ext = image_kind(buf)
    if not ext:
        raise http_error(415, "only PNG, JPEG, WebP or GIF images")
    img_id = f"{_sha256_hex(buf)[:24]}.{ext}"
    target_dir = _attach_dir(key)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / img_id
    if not target.exists():
        target.write_bytes(buf)
    return {"id": img_id, "bytes": len(buf)}


def image_file(key: str, img_id: str) -> dict[str, Any] | None:
    """Resolve an attachment ID to its file path and MIME type, or None if invalid/missing."""
    sid = str(img_id)
    if not ATTACH_RE.fullmatch(sid):
        return None
    attach_dir = _attach_dir(key)
    target = attach_dir / sid
    try:
        if target.is_symlink() or not target.is_file():
            return None
        if not target.resolve().is_relative_to(attach_dir.resolve()):
            return None
    except OSError:
        return None
    ext = sid.rsplit(".", 1)[-1]
    return {"file": str(target), "path": target, "type": IMAGE_TYPES[ext]}


def _check_attachments(key: str, attachments: Any) -> list[str]:
    if not attachments:
        return []
    raw_list = attachments if isinstance(attachments, list) else [attachments]
    ids = list(dict.fromkeys(str(x) for x in raw_list))
    if len(ids) > IMAGES_PER_COMMENT:
        raise http_error(400, f"at most {IMAGES_PER_COMMENT} images per comment")
    for img_id in ids:
        if not image_file(key, img_id):
            raise http_error(400, "an image is missing; attach it again")
    return ids

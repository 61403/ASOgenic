"""Decode, inspect and freeze image bytes before a preflight or upload."""
from __future__ import annotations

import hashlib
import re
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from PIL import Image, UnidentifiedImageError

from asogenic.errors import validation_error
from asogenic.tools.media_io import BinarySource

_MAX_BYTES = 512 * 1024 * 1024
_MAX_PIXELS = 50_000_000
_EXTENSIONS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG"}


@contextmanager
def validated_image(source: BinarySource, *, file_name: str, expected_sha256: str | None = None) -> Iterator[tuple[BinarySource, dict[str, Any]]]:
    """Freeze the exact source bytes, fully decode them, and expose the same bytes to upload.

    Disk-backed temporary storage keeps large local files out of JSON and bounds memory usage. The
    original file cannot change the validated upload after the temporary copy has been made.
    """
    suffix = "." + file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    expected_format = _EXTENSIONS.get(suffix)
    if expected_format is None:
        raise validation_error("file extension must be .png, .jpg, or .jpeg", field_name="file_name")
    if expected_sha256 is not None and not re.fullmatch(r"[a-fA-F0-9]{64}", expected_sha256):
        raise validation_error("expected_sha256 must be a 64-character hex digest", field_name="expected_sha256")
    if source.size > _MAX_BYTES:
        raise validation_error("image exceeds the 512 MiB processing limit", field_name="image")
    with tempfile.TemporaryFile(mode="w+b") as frozen:
        sha256, md5 = hashlib.sha256(), hashlib.md5()
        for offset in range(0, source.size, 1024 * 1024):
            length = min(1024 * 1024, source.size - offset)
            chunk = source.read_range(offset, length)
            if len(chunk) != length:
                raise validation_error("image changed during inspection", field_name="image")
            frozen.write(chunk)
            sha256.update(chunk)
            md5.update(chunk)
        digest = sha256.hexdigest()
        if md5.hexdigest() != source.checksum:
            raise validation_error("image changed during inspection", field_name="image")
        if expected_sha256 is not None and digest != expected_sha256.lower():
            raise validation_error("image does not match the approved SHA-256", field_name="expected_sha256")
        try:
            frozen.seek(0)
            with Image.open(frozen) as image:
                image.verify()
            frozen.seek(0)
            with Image.open(frozen) as image:
                if image.format != expected_format:
                    raise validation_error("file content does not match its extension", field_name="file_name")
                width, height = image.size
                if width <= 0 or height <= 0 or width * height > _MAX_PIXELS:
                    raise validation_error("image dimensions exceed the 50-megapixel inspection limit", field_name="image")
                if getattr(image, "n_frames", 1) != 1:
                    raise validation_error("animated images are not supported", field_name="image")
                has_alpha = "A" in image.getbands() or "transparency" in image.info
                orientation = image.getexif().get(274, 1)
                image.load()
        except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
            raise validation_error("image is invalid, incomplete, or cannot be decoded", field_name="image") from exc
        if has_alpha:
            raise validation_error("image cannot contain an alpha channel or transparency", field_name="image")
        frozen.seek(0)
        stable_source = BinarySource(_data=None, _path=None, size=source.size, checksum=source.checksum, _stream=frozen)
        result = {"file_name": file_name, "format": expected_format, "width": width, "height": height,
                  "sha256": digest, "bytes": source.size, "has_alpha": has_alpha,
                  "exif_orientation": orientation,
                  "note": "Dimensions are raw pixels; Apple slot compatibility and visual quality require separate review."}
        yield stable_source, result


def inspect_image(*, file_name: str, image_base64: str | None = None, image_path: str | None = None,
                  expected_sha256: str | None = None) -> dict[str, Any]:
    source = BinarySource.from_inputs(base64_value=image_base64, file_path=image_path, field_name="image")
    with validated_image(source, file_name=file_name, expected_sha256=expected_sha256) as (_, details):
        return details

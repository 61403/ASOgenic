import base64
import hashlib
import io

import pytest
from PIL import Image

from asogenic import context
from asogenic.errors import ASOgenicError
from asogenic.tools.image_validation import inspect_image, validated_image
from asogenic.tools.media_io import BinarySource


def image_bytes(mode="RGB", *, format="PNG", transparency=None):
    image = Image.new(mode, (10, 20))
    buffer = io.BytesIO()
    options = {"transparency": transparency} if transparency is not None else {}
    image.save(buffer, format=format, **options)
    return buffer.getvalue()


def encoded(data):
    return base64.b64encode(data).decode()


def test_inspect_image_fully_decodes_reports_dimensions_and_hash():
    data = image_bytes()
    result = inspect_image(file_name="example.png", image_base64=encoded(data))
    assert (result["format"], result["width"], result["height"]) == ("PNG", 10, 20)
    assert result["sha256"] == hashlib.sha256(data).hexdigest()
    assert result["has_alpha"] is False


@pytest.mark.parametrize("data,name", [
    (image_bytes("RGBA"), "a.png"),
    (image_bytes("P", transparency=0), "a.png"),
    (image_bytes(), "a.jpg"),
    (b"not an image", "a.png"),
    (image_bytes()[:40], "a.png"),
])
def test_rejects_transparency_corrupt_or_mismatched_images(data, name):
    with pytest.raises(ASOgenicError):
        inspect_image(file_name=name, image_base64=encoded(data))


def test_approved_hash_is_checked_and_frozen_bytes_do_not_change(tmp_path):
    context.configure_runtime(context.LocalRuntime())
    path = tmp_path / "image.png"
    data = image_bytes()
    path.write_bytes(data)
    source = BinarySource.from_inputs(file_path=str(path), field_name="image")
    with validated_image(source, file_name="image.png", expected_sha256=hashlib.sha256(data).hexdigest()) as (frozen, _):
        path.write_bytes(b"changed")
        assert frozen.read_range(0, frozen.size) == data
    with pytest.raises(ASOgenicError, match="SHA-256"):
        inspect_image(file_name="image.png", image_base64=encoded(data), expected_sha256="a" * 64)

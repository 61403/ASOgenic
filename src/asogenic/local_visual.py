"""Local-only simulator capture and explicitly sourced frame composition.

This command never calls ASC. Simulator content, frame source and screen geometry require human
review; a checksum establishes file identity, not the authenticity of an Apple asset.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageOps, UnidentifiedImageError

_MAX_BYTES = 128 * 1024 * 1024
_MAX_PIXELS = 50_000_000


def _read_image(path: Path, *, frame: bool = False, png: bool = False) -> tuple[Image.Image, str]:
    with path.open("rb") as source:
        data = source.read(_MAX_BYTES + 1)
    if len(data) > _MAX_BYTES:
        raise ValueError("image exceeds the 128 MiB input limit")
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.width <= 0 or image.height <= 0 or image.width * image.height > _MAX_PIXELS:
                raise ValueError("image exceeds the 50-megapixel limit")
            if getattr(image, "n_frames", 1) != 1:
                raise ValueError("animated images are not supported")
            if png and image.format != "PNG":
                raise ValueError("simulator capture must be a PNG")
            if frame and (image.format != "PNG" or not ("A" in image.getbands() or "transparency" in image.info)):
                raise ValueError("frame must be a transparent PNG")
            image.load()
            rgba = image.convert("RGBA")
            if frame:
                if rgba.getchannel("A").getextrema()[0] == 255:
                    raise ValueError("frame must contain transparent pixels")
                result = rgba
            else:
                backing = Image.new("RGBA", rgba.size, "black")
                result = Image.alpha_composite(backing, rgba).convert("RGB")
    except (OSError, SyntaxError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
        raise ValueError("image cannot be decoded") from exc
    return result, hashlib.sha256(data).hexdigest()


def _save_png_new(image: Image.Image, output: Path) -> str:
    if output.suffix.lower() != ".png":
        raise ValueError("output must have a .png extension")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    data = buffer.getvalue()
    # Exclusive creation prevents accidental replacement, including symlinks.
    descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as target:
        target.write(data)
    return hashlib.sha256(data).hexdigest()


def capture(*, simulator: str, display: str | None, output: Path, context: str) -> dict[str, Any]:
    try:
        simulator = str(uuid.UUID(simulator)).upper()
    except ValueError:
        raise ValueError("simulator must be an explicit simulator UUID") from None
    if display is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", display):
        raise ValueError("display must be a display ID reported by simctl")
    if not context.strip() or len(context) > 2000:
        raise ValueError("provide a short description of the build, locale and screen being captured")
    if output.suffix.lower() != ".png":
        raise ValueError("output must have a .png extension")
    # Use a private temporary filename, then exclusively create the final output.
    with tempfile.TemporaryDirectory(prefix="asogenic-capture-") as directory:
        temporary = Path(directory) / "capture.png"
        command = ["xcrun", "simctl", "io", simulator, "screenshot"]
        if display is not None:
            command.append(f"--display={display}")
        command.append(str(temporary))
        completed = subprocess.run(command, capture_output=True, text=True, timeout=60, check=False)
        if completed.returncode:
            raise RuntimeError(f"simctl screenshot failed: {completed.stderr.strip()[:1000]}")
        image, raw_hash = _read_image(temporary, png=True)
        # Preserve native capture bytes, rather than re-encoding them.
        with temporary.open("rb") as source:
            descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as target:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    target.write(chunk)
        return {"operation": "simulator_capture", "output": str(output), "sha256": raw_hash,
                "width": image.width, "height": image.height, "simulator_uuid": simulator,
                "display": display, "context_claim": context,
                "note": "The simulator captured its current display; app identity, screen and context were not independently verified."}


def compose(*, source: Path, frame: Path, output: Path, frame_sha256: str, frame_source: str,
            bounds: tuple[int, int, int, int], radius: int, background: str, fit: str,
            confirm_official_frame: bool) -> dict[str, Any]:
    if confirm_official_frame is not True or not frame_source.strip():
        raise ValueError("supply the frame source and confirm it is the verified official asset for this device")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", frame_sha256):
        raise ValueError("frame SHA-256 must be 64 hexadecimal characters")
    screenshot, screenshot_hash = _read_image(source)
    bezel, bezel_hash = _read_image(frame, frame=True)
    if bezel_hash != frame_sha256.lower():
        raise ValueError("frame bytes do not match the reviewed SHA-256")
    x, y, width, height = bounds
    if min(x, y) < 0 or min(width, height) < 1 or x + width > bezel.width or y + height > bezel.height:
        raise ValueError("screen opening must lie inside the frame canvas")
    if radius < 0 or radius * 2 > min(width, height):
        raise ValueError("screen corner radius is invalid")
    if fit not in {"contain", "cover"}:
        raise ValueError("fit must be contain or cover")
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", background):
        raise ValueError("background must be an opaque #RRGGBB color")
    # Compose an opaque screen backing and a rounded mask before placing the bezel.
    screen = Image.new("RGB", (width, height), "black")
    if fit == "cover":
        fitted = ImageOps.fit(screenshot, (width, height), method=Image.Resampling.LANCZOS)
    else:
        fitted = ImageOps.contain(screenshot, (width, height), method=Image.Resampling.LANCZOS)
    screen.paste(fitted, ((width - fitted.width) // 2, (height - fitted.height) // 2))
    mask = Image.new("L", (width, height), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, width - 1, height - 1), radius=radius, fill=255)
    canvas = Image.new("RGBA", bezel.size, background)
    canvas.paste(screen.convert("RGBA"), (x, y), mask)
    canvas = Image.alpha_composite(canvas, bezel).convert("RGB")
    result_hash = _save_png_new(canvas, output)
    return {"operation": "frame_composition", "output": str(output), "sha256": result_hash,
            "width": canvas.width, "height": canvas.height,
            "source_capture": {"path": str(source), "sha256": screenshot_hash, "width": screenshot.width, "height": screenshot.height},
            "frame": {"path": str(frame), "sha256": bezel_hash, "source_claim": frame_source},
            "screen_opening": {"x": x, "y": y, "width": width, "height": height, "radius": radius},
            "fit": fit, "background": background,
            "note": "Frame authenticity, device match, screen geometry and capture provenance are user-supplied and unverified; inspect corners and validate the final Apple slot."}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="asogenic-visual", description="Local screenshot capture and reviewable frame composition")
    sub = parser.add_subparsers(dest="command", required=True)
    shot = sub.add_parser("capture", help="Capture a currently running simulator display")
    shot.add_argument("--simulator", required=True, help="Explicit simulator UUID")
    shot.add_argument("--display", help="Display ID from simctl io enumerate")
    shot.add_argument("--output", type=Path, required=True)
    shot.add_argument("--context", required=True, help="Build, locale, seed and screen; recorded as an unverified claim")
    framed = sub.add_parser("frame", help="Composite a reviewed official PNG frame around a capture")
    framed.add_argument("--source", type=Path, required=True)
    framed.add_argument("--frame", type=Path, required=True)
    framed.add_argument("--output", type=Path, required=True)
    framed.add_argument("--frame-sha256", required=True)
    framed.add_argument("--frame-source", required=True, help="Where the exact official frame was obtained")
    framed.add_argument("--bounds", type=int, nargs=4, required=True, metavar=("X", "Y", "WIDTH", "HEIGHT"))
    framed.add_argument("--radius", type=int, required=True)
    framed.add_argument("--background", default="#FFFFFF")
    framed.add_argument("--fit", choices=("contain", "cover"), default="contain")
    framed.add_argument("--confirm-official-frame", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "capture":
            result = capture(simulator=args.simulator, display=args.display, output=args.output, context=args.context)
        else:
            result = compose(source=args.source, frame=args.frame, output=args.output, frame_sha256=args.frame_sha256,
                             frame_source=args.frame_source, bounds=tuple(args.bounds), radius=args.radius,
                             background=args.background, fit=args.fit, confirm_official_frame=args.confirm_official_frame)
    except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"asogenic-visual: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from asogenic import local_visual


@pytest.fixture
def assets(tmp_path):
    source = tmp_path / "source.png"
    frame = tmp_path / "frame.png"
    Image.new("RGB", (8, 4), "red").save(source)
    Image.new("RGBA", (12, 12), (0, 0, 0, 0)).save(frame)
    return source, frame, hashlib.sha256(frame.read_bytes()).hexdigest()


def test_capture_uses_explicit_device_display_and_preserves_raw_bytes(tmp_path, monkeypatch):
    buf = io.BytesIO()
    Image.new("RGB", (8, 4), "red").save(buf, format="PNG")
    contents = buf.getvalue()
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        Path(command[-1]).write_bytes(contents)
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(local_visual.subprocess, "run", run)
    output = tmp_path / "capture.png"
    result = local_visual.capture(simulator="A0B1C2D3-1111-2222-3333-444455556666", display="2", output=output,
                                  context="Build 42, en-US, home screen")
    assert calls[0][0][:-1] == ["xcrun", "simctl", "io", "A0B1C2D3-1111-2222-3333-444455556666", "screenshot", "--display=2"]
    assert "shell" not in calls[0][1]
    assert output.read_bytes() == contents
    assert result["sha256"] == hashlib.sha256(contents).hexdigest()
    assert (result["width"], result["height"]) == (8, 4)
    assert "not independently verified" in result["note"]
    with pytest.raises(FileExistsError):
        local_visual.capture(simulator=result["simulator_uuid"], display="2", output=output, context="build")
    assert output.read_bytes() == contents


def test_capture_rejects_bad_arguments_and_failed_simulator(tmp_path, monkeypatch):
    def fail(*args, **kwargs):
        return SimpleNamespace(returncode=1, stderr="simulator not booted")

    monkeypatch.setattr(local_visual.subprocess, "run", fail)
    output = tmp_path / "capture.png"
    with pytest.raises(ValueError):
        local_visual.capture(simulator="booted", display=None, output=output, context="build")
    with pytest.raises(ValueError):
        local_visual.capture(simulator="a0b1c2d3-1111-2222-3333-444455556666", display="--bad/option", output=output, context="build")
    with pytest.raises(RuntimeError, match="not booted"):
        local_visual.capture(simulator="a0b1c2d3-1111-2222-3333-444455556666", display=None, output=output, context="build")
    assert not output.exists()


def test_frame_is_opaque_has_rounded_mask_and_records_provenance(tmp_path, assets):
    source, frame, digest = assets
    output = tmp_path / "result.png"
    result = local_visual.compose(source=source, frame=frame, output=output, frame_sha256=digest,
        frame_source="Official frame obtained from Apple", bounds=(2, 2, 8, 8), radius=3,
        background="#FFFFFF", fit="contain", confirm_official_frame=True)
    with Image.open(output) as image:
        assert image.mode == "RGB"
        assert image.getpixel((2, 2)) == (255, 255, 255)
        assert image.getpixel((6, 2)) == (0, 0, 0)  # opaque screen backing
        assert image.getpixel((6, 5)) == (255, 0, 0)
    assert result["source_capture"]["sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    assert result["frame"]["sha256"] == digest
    assert result["sha256"] == hashlib.sha256(output.read_bytes()).hexdigest()
    assert "unverified" in result["note"]
    with pytest.raises(FileExistsError):
        local_visual.compose(source=source, frame=frame, output=output, frame_sha256=digest,
            frame_source="Apple", bounds=(2, 2, 8, 8), radius=3, background="#FFFFFF", fit="cover",
            confirm_official_frame=True)


def test_cover_crops_proportionally_and_frame_is_composited_above(tmp_path, assets):
    source, frame, _ = assets
    with Image.open(frame) as f:
        overlay = f.copy()
    overlay.putpixel((6, 6), (0, 0, 255, 255))
    overlay.save(frame)
    result = tmp_path / "cover.png"
    local_visual.compose(source=source, frame=frame, output=result, frame_sha256=hashlib.sha256(frame.read_bytes()).hexdigest(),
        frame_source="Apple", bounds=(2, 2, 8, 8), radius=0, background="#FFFFFF", fit="cover", confirm_official_frame=True)
    with Image.open(result) as image:
        assert image.getpixel((6, 3)) == (255, 0, 0)
        assert image.getpixel((6, 6)) == (0, 0, 255)


@pytest.mark.parametrize("override", [{"frame_sha256": "a" * 64}, {"confirm_official_frame": False},
                                      {"bounds": (8, 8, 8, 8)}, {"radius": 5}, {"background": "transparent"}])
def test_frame_rejects_unreviewed_or_invalid_inputs(tmp_path, assets, override):
    source, frame, digest = assets
    args = {"source": source, "frame": frame, "output": tmp_path / "result.png", "frame_sha256": digest,
            "frame_source": "Apple", "bounds": (2, 2, 8, 8), "radius": 3, "background": "#FFFFFF",
            "fit": "contain", "confirm_official_frame": True}
    with pytest.raises(ValueError):
        local_visual.compose(**{**args, **override})
    assert not args["output"].exists()


def test_cli_produces_machine_readable_record(tmp_path, assets, capsys):
    source, frame, digest = assets
    status = local_visual.main(["frame", "--source", str(source), "--frame", str(frame), "--output", str(tmp_path / "out.png"),
        "--frame-sha256", digest, "--frame-source", "Apple", "--bounds", "2", "2", "8", "8", "--radius", "3", "--confirm-official-frame"])
    assert status == 0
    assert json.loads(capsys.readouterr().out)["operation"] == "frame_composition"


def test_capture_rejects_non_png_and_frame_rejects_opaque_overlay(tmp_path, assets, monkeypatch):
    def fake_run(command, **kwargs):
        Image.new("RGB", (8, 4), "red").save(command[-1], format="JPEG")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(local_visual.subprocess, "run", fake_run)
    with pytest.raises(ValueError, match="must be a PNG"):
        local_visual.capture(simulator="a0b1c2d3-1111-2222-3333-444455556666", display=None,
                             output=tmp_path / "capture.png", context="build")
    source, frame, _ = assets
    Image.new("RGBA", (12, 12), "white").save(frame)
    with pytest.raises(ValueError, match="transparent pixels"):
        local_visual.compose(source=source, frame=frame, output=tmp_path / "out.png",
            frame_sha256=hashlib.sha256(frame.read_bytes()).hexdigest(), frame_source="Apple", bounds=(2, 2, 8, 8),
            radius=3, background="#FFFFFF", fit="contain", confirm_official_frame=True)
    assert not (tmp_path / "capture.png").exists()
    assert not (tmp_path / "out.png").exists()


def test_outputs_are_private(tmp_path, assets):
    source, frame, digest = assets
    output = tmp_path / "out.png"
    local_visual.compose(source=source, frame=frame, output=output, frame_sha256=digest, frame_source="Apple",
        bounds=(2, 2, 8, 8), radius=3, background="#FFFFFF", fit="contain", confirm_official_frame=True)
    assert output.stat().st_mode & 0o077 == 0

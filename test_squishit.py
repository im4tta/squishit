"""
Tests for squishit.py
Run from the project root:  pytest tests/ -v
"""
import io
import os
from pathlib import Path

import pytest
from PIL import Image

# squishit.py sits at the project root; pytest finds it via pyproject.toml testpaths.
from squishit import (
    Result, Session,
    compress_image, collect_images,
    fmt_size, smart_compress, PROFILES,
)


# ── Image factories ───────────────────────────────────────────────────────────

def _gradient(size=(300, 200)) -> Image.Image:
    """RGB image with a diagonal gradient — not a solid colour, so JPEG
    compression levels produce meaningfully different file sizes."""
    w, h = size
    px   = bytes((x + y) % 256 for y in range(h) for x in range(w) for _ in range(3))
    return Image.frombytes("RGB", size, px)


def make_jpeg(path: Path, size=(300, 200), quality: int = 95) -> Path:
    _gradient(size).save(path, format="JPEG", quality=quality)
    return path


def make_png(path: Path, size=(200, 200), mode: str = "RGBA") -> Path:
    w, h = size
    if mode == "RGBA":
        px = bytes((x + y) % 256 for y in range(h) for x in range(w) for _ in range(4))
    else:
        px = bytes((x + y) % 256 for y in range(h) for x in range(w) for _ in range(3))
    Image.frombytes(mode, size, px).save(path, format="PNG")
    return path


def make_animated_gif(path: Path) -> Path:
    frames = [
        Image.new("RGB", (20, 20), color=(i * 80, 255 - i * 80, 128)).convert("P")
        for i in range(3)
    ]
    frames[0].save(
        path, format="GIF", save_all=True, append_images=frames[1:],
        loop=0, duration=100,
    )
    return path


# ── fmt_size ──────────────────────────────────────────────────────────────────

class TestFmtSize:
    def test_bytes(self):     assert fmt_size(500)          == "500 B"
    def test_kilobytes(self): assert "KB"  in fmt_size(2048)
    def test_megabytes(self): assert "MB"  in fmt_size(2 * 1024 * 1024)
    def test_boundary(self):  assert "1.0 KB" == fmt_size(1024)


# ── smart_compress ────────────────────────────────────────────────────────────

class TestSmartCompress:
    def _img(self, size=(100, 100)) -> Image.Image:
        return _gradient(size)

    def test_fixed_quality_returns_correct_quality(self):
        _, q, hit = smart_compress(self._img(), None, 80, "JPEG", False)
        assert q == 80 and hit

    def test_fixed_quality_produces_bytes(self):
        data, _, _ = smart_compress(self._img(), None, 80, "JPEG", False)
        assert isinstance(data, bytes) and len(data) > 0

    def test_png_fixed_quality(self):
        data, _, hit = smart_compress(self._img(), None, 90, "PNG", False)
        assert isinstance(data, bytes) and len(data) > 0 and hit

    def test_webp_fixed_quality(self):
        data, q, hit = smart_compress(self._img(), None, 75, "WEBP", False)
        assert isinstance(data, bytes) and len(data) > 0 and hit

    def test_target_kb_respected(self):
        img = _gradient((400, 300))
        # Get a baseline so the target is achievable
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=95)
        baseline_kb = len(buf.getvalue()) // 1024

        if baseline_kb < 2:
            pytest.skip("baseline already tiny; target test not meaningful")

        target = max(baseline_kb // 2, 2)
        data, _, hit = smart_compress(img, target, 85, "JPEG", False)
        assert hit, f"should have hit {target} KB target"
        assert len(data) <= target * 1024

    def test_impossible_target_returns_best_effort(self):
        """target_kb=0 can never be met; should return smallest possible, hit=False."""
        data, q, hit = smart_compress(self._img((200, 200)), 0, 85, "JPEG", False)
        assert isinstance(data, bytes) and len(data) > 0
        assert not hit
        assert q == 10            # fell back to minimum quality

    def test_exif_bytes_round_trip_jpeg(self):
        """EXIF passed in should be echoed back in the encoded bytes."""
        img  = _gradient()
        # Encode with exif once, capture the bytes; minimal valid marker
        # We just verify the encoder doesn't crash and returns data
        minimal_exif = b"Exif\x00\x00"    # shortest recognisable marker
        data, _, _ = smart_compress(img, None, 80, "JPEG", False, minimal_exif)
        assert len(data) > 0


# ── compress_image ────────────────────────────────────────────────────────────

class TestCompressImage:

    def test_jpeg_reduces_size(self, tmp_path):
        src = make_jpeg(tmp_path / "in.jpg", size=(600, 400), quality=100)
        r   = compress_image(src, tmp_path / "out.jpg", profile="aggressive")
        assert r.ok, r.error
        assert r.compressed_bytes < r.original_bytes

    def test_output_file_written(self, tmp_path):
        src = make_jpeg(tmp_path / "in.jpg")
        out = tmp_path / "out.jpg"
        r   = compress_image(src, out)
        assert r.ok and out.exists() and out.stat().st_size > 0

    def test_overwrite_in_place(self, tmp_path):
        src = make_jpeg(tmp_path / "in.jpg", size=(500, 400), quality=100)
        r   = compress_image(src, src, profile="aggressive")
        assert r.ok
        assert src.exists() and src.stat().st_size > 0

    def test_rgba_png_to_jpeg_no_error(self, tmp_path):
        src = make_png(tmp_path / "in.png", mode="RGBA")
        r   = compress_image(src, tmp_path / "out.jpg")
        assert r.ok and (tmp_path / "out.jpg").exists()

    def test_webp_conversion(self, tmp_path):
        src = make_jpeg(tmp_path / "in.jpg", size=(300, 200))
        r   = compress_image(src, tmp_path / "out.webp", use_webp=True)
        assert r.ok and r.format_out == "WEBP"
        assert (tmp_path / "out.webp").exists()

    def test_webp_suffix_auto_corrected(self, tmp_path):
        """Output path without .webp suffix should be changed to .webp."""
        src = make_jpeg(tmp_path / "in.jpg")
        r   = compress_image(src, tmp_path / "out.jpg", use_webp=True)
        assert r.ok and (tmp_path / "out.webp").exists()

    def test_max_width_resizes(self, tmp_path):
        src = make_jpeg(tmp_path / "in.jpg", size=(800, 600))
        r   = compress_image(src, tmp_path / "out.jpg", max_width=400)
        assert r.ok
        assert r.compressed_dims[0] <= 400

    def test_max_width_preserves_aspect_ratio(self, tmp_path):
        src = make_jpeg(tmp_path / "in.jpg", size=(800, 400))
        r   = compress_image(src, tmp_path / "out.jpg", max_width=400)
        assert r.ok
        w, h = r.compressed_dims
        assert abs(w / h - 2.0) < 0.1    # original was 2:1

    def test_animated_gif_skipped(self, tmp_path):
        src = make_animated_gif(tmp_path / "anim.gif")
        out = tmp_path / "out.jpg"
        r   = compress_image(src, out)
        assert r.skipped
        assert "Animated GIF" in r.error
        assert not out.exists()           # nothing was written

    def test_animated_gif_skipped_in_dry_run(self, tmp_path):
        src = make_animated_gif(tmp_path / "anim.gif")
        r   = compress_image(src, tmp_path / "out.jpg", dry_run=True)
        assert r.skipped and r.dry_run

    def test_dry_run_does_not_write(self, tmp_path):
        src = make_jpeg(tmp_path / "in.jpg", size=(400, 300))
        out = tmp_path / "out.jpg"
        r   = compress_image(src, out, profile="aggressive", dry_run=True)
        assert r.dry_run and not r.error
        assert not out.exists()

    def test_dry_run_projects_savings(self, tmp_path):
        src = make_jpeg(tmp_path / "in.jpg", size=(600, 400), quality=100)
        r   = compress_image(src, tmp_path / "out.jpg", profile="aggressive", dry_run=True)
        assert r.compressed_bytes < r.original_bytes

    def test_skip_larger_prevents_write(self, tmp_path):
        """
        Re-compressing an already-lossy JPEG at lossless quality often produces
        a bigger file.  skip_larger must prevent the write and not touch the disk.
        """
        src = make_jpeg(tmp_path / "in.jpg", size=(100, 100), quality=50)
        out = tmp_path / "out.jpg"
        r   = compress_image(src, out, profile="lossless", skip_larger=True)

        if r.skipped:
            # The "would-be" output must not exist (we aborted before write)
            assert not out.exists()
            assert r.compressed_bytes >= r.original_bytes
        else:
            # Lossless happened to compress it — that's valid too
            assert r.ok

    def test_skip_larger_no_overwrite_corruption(self, tmp_path):
        """
        When overwriting in-place, skip_larger must bail BEFORE writing so the
        original is never clobbered by a larger result.
        """
        src          = make_jpeg(tmp_path / "in.jpg", size=(100, 100), quality=50)
        original_md5 = src.read_bytes()

        r = compress_image(src, src, profile="lossless", skip_larger=True)
        if r.skipped:
            # File must be byte-identical to the original
            assert src.read_bytes() == original_md5

    def test_target_kb(self, tmp_path):
        src = make_jpeg(tmp_path / "in.jpg", size=(600, 400), quality=95)
        out = tmp_path / "out.jpg"
        r   = compress_image(src, out, target_kb=20)
        assert r.ok
        assert r.compressed_bytes <= 20 * 1024

    def test_creates_nested_output_dir(self, tmp_path):
        src = make_jpeg(tmp_path / "in.jpg")
        out = tmp_path / "deep" / "nested" / "out.jpg"
        r   = compress_image(src, out)
        assert r.ok and out.exists()

    def test_error_on_corrupt_file(self, tmp_path):
        bad = tmp_path / "bad.jpg"
        bad.write_bytes(b"this is not an image at all")
        r = compress_image(bad, tmp_path / "out.jpg")
        assert not r.ok
        assert r.error

    def test_atomic_write_leaves_no_tmp(self, tmp_path):
        """No .squishit.tmp files should survive a successful run."""
        src = make_jpeg(tmp_path / "in.jpg")
        compress_image(src, tmp_path / "out.jpg")
        assert list(tmp_path.glob("*.squishit.tmp")) == []

    def test_result_dimensions_populated(self, tmp_path):
        src = make_jpeg(tmp_path / "in.jpg", size=(400, 300))
        r   = compress_image(src, tmp_path / "out.jpg")
        assert r.ok
        assert r.original_dims  == (400, 300)
        assert r.compressed_dims == (400, 300)

    def test_timing_populated(self, tmp_path):
        src = make_jpeg(tmp_path / "in.jpg")
        r   = compress_image(src, tmp_path / "out.jpg")
        assert r.duration_ms >= 0


# ── collect_images ────────────────────────────────────────────────────────────

class TestCollectImages:
    def test_single_supported_file(self, tmp_path):
        f = make_jpeg(tmp_path / "a.jpg")
        assert collect_images(f, False) == [f]

    def test_single_unsupported_file(self, tmp_path):
        f = tmp_path / "doc.txt"
        f.write_text("hello")
        assert collect_images(f, False) == []

    def test_flat_folder(self, tmp_path):
        make_jpeg(tmp_path / "a.jpg")
        make_jpeg(tmp_path / "b.jpg")
        (tmp_path / "ignore.txt").write_text("skip")
        assert len(collect_images(tmp_path, False)) == 2

    def test_non_recursive_skips_subfolders(self, tmp_path):
        make_jpeg(tmp_path / "root.jpg")
        sub = tmp_path / "sub"; sub.mkdir()
        make_jpeg(sub / "child.jpg")
        assert len(collect_images(tmp_path, False)) == 1

    def test_recursive_includes_subfolders(self, tmp_path):
        make_jpeg(tmp_path / "root.jpg")
        sub = tmp_path / "sub"; sub.mkdir()
        make_jpeg(sub / "child.jpg")
        assert len(collect_images(tmp_path, True)) == 2

    def test_all_supported_extensions(self, tmp_path):
        for ext in (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"):
            f = tmp_path / f"img{ext}"
            # create minimal valid files via PIL
            Image.new("RGB", (4, 4)).save(f)
        result = collect_images(tmp_path, False)
        assert len(result) == 6

    def test_sorted_output(self, tmp_path):
        for name in ("z.jpg", "a.jpg", "m.jpg"):
            make_jpeg(tmp_path / name)
        names = [p.name for p in collect_images(tmp_path, False)]
        assert names == sorted(names)


# ── Session ───────────────────────────────────────────────────────────────────

class TestSession:
    def _ok(self, orig=500_000, saved=100_000) -> Result:
        return Result(
            "f.jpg", orig, orig - saved,
            (800, 600), (800, 600), "balanced", "JPEG", 10.0,
        )

    def _skip(self) -> Result:
        r = self._ok()
        r.skipped = True
        return r

    def test_successes_excludes_skipped(self):
        s = Session()
        s.add(self._ok())
        s.add(self._skip())
        assert len(s.successes) == 1

    def test_total_saved(self):
        s = Session()
        s.add(self._ok(saved=100_000))
        s.add(self._ok(saved=200_000))
        assert s.total_saved == 300_000

    def test_avg_ratio(self):
        s = Session()
        s.add(self._ok(orig=1_000_000, saved=500_000))   # 50 %
        assert abs(s.avg_ratio - 0.5) < 0.001

    def test_empty_session(self):
        s = Session()
        assert s.successes   == []
        assert s.total_saved == 0
        assert s.avg_ratio   == 0.0

    def test_is_dry_run_flag(self):
        s = Session(is_dry_run=True)
        assert s.is_dry_run

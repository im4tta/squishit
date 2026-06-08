#!/usr/bin/env python3
"""
╔══════════════════════════════════════════════╗
║   squishit.py — Smart Image Compressor       ║
║   github.com/im4tta/squishit                 ║
╚══════════════════════════════════════════════╝

Compress images intelligently with multiple profiles,
WebP conversion, smart quality targeting, and rich output.

## Install
    pip install Pillow          # only dependency

## Usage

### Interactive (no args)
    python squishit.py

### CLI
    squishit photo.jpg
    squishit ./photos/ --profile web --webp --recursive
    squishit image.png --target-kb 200
    squishit ./raw/ --out ./compressed/ --recursive --report
    squishit ./images/ --dry-run          # preview without writing
    squishit --list-profiles
"""

__version__ = "0.2.0"

import argparse
import io
import json
import os
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

from PIL import Image, ImageFile

ImageFile.LOAD_TRUNCATED_IMAGES = True

# ── Windows ANSI + NO_COLOR support ──────────────────────────────────────────
if sys.platform == "win32":
    os.system("color")                       # enable VT100 in classic cmd.exe

_COLOR = sys.stdout.isatty() and "NO_COLOR" not in os.environ

RESET   = "\033[0m"  if _COLOR else ""
BOLD    = "\033[1m"  if _COLOR else ""
DIM     = "\033[2m"  if _COLOR else ""
GREEN   = "\033[92m" if _COLOR else ""
YELLOW  = "\033[93m" if _COLOR else ""
CYAN    = "\033[96m" if _COLOR else ""
RED     = "\033[91m" if _COLOR else ""
MAGENTA = "\033[95m" if _COLOR else ""
WHITE   = "\033[97m" if _COLOR else ""


def c(text: object, *codes: str) -> str:
    return ("".join(codes) + str(text) + RESET) if _COLOR else str(text)


def bar(ratio: float, width: int = 20) -> str:
    n = int(ratio * width)
    return c("█" * n, GREEN) + c("░" * (width - n), DIM)


# ── Thread-safe print ─────────────────────────────────────────────────────────
_print_lock = threading.Lock()


def _say(*args, **kwargs) -> None:
    with _print_lock:
        print(*args, **kwargs)


# ── Compression Profiles ──────────────────────────────────────────────────────
PROFILES: dict = {
    "lossless":   {"desc": "Visually identical — optimize encoding only",  "quality": 95, "max_width": None, "webp_quality": 100, "webp_lossless": True},
    "balanced":   {"desc": "Best quality/size ratio (recommended)",        "quality": 85, "max_width": None, "webp_quality": 82,  "webp_lossless": False},
    "web":        {"desc": "Optimized for web delivery (max 1920 px)",     "quality": 82, "max_width": 1920, "webp_quality": 78,  "webp_lossless": False},
    "aggressive": {"desc": "Maximum compression, minor quality loss",      "quality": 70, "max_width": 1280, "webp_quality": 65,  "webp_lossless": False},
    "thumbnail":  {"desc": "Small preview images (max 400 px)",            "quality": 75, "max_width": 400,  "webp_quality": 70,  "webp_lossless": False},
}

SUPPORTED = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".gif"}


# ── Data Classes ──────────────────────────────────────────────────────────────

@dataclass
class Result:
    filename:         str
    original_bytes:   int
    compressed_bytes: int
    original_dims:    tuple
    compressed_dims:  tuple
    profile:          str
    format_out:       str
    duration_ms:      float
    skipped:          bool = False
    dry_run:          bool = False   # True = simulated, nothing written
    error:            str  = ""

    @property
    def saved_bytes(self) -> int:
        return self.original_bytes - self.compressed_bytes

    @property
    def ratio(self) -> float:
        return 1.0 - (self.compressed_bytes / self.original_bytes) if self.original_bytes else 0.0

    @property
    def ok(self) -> bool:
        return not self.skipped and not self.error


@dataclass
class Session:
    results:    list  = field(default_factory=list)
    start_time: float = field(default_factory=time.time)
    is_dry_run: bool  = False

    def add(self, r: Result) -> None:
        self.results.append(r)

    @property
    def successes(self) -> list:
        return [r for r in self.results if r.ok]

    @property
    def total_saved(self) -> int:
        return sum(r.saved_bytes for r in self.successes)

    @property
    def avg_ratio(self) -> float:
        s = self.successes
        return sum(r.ratio for r in s) / len(s) if s else 0.0


# ── Core Compression ──────────────────────────────────────────────────────────

def smart_compress(
    img:           Image.Image,
    target_kb:     Optional[int],
    quality:       int,
    fmt:           str,
    webp_lossless: bool,
    exif_bytes:    bytes = b"",
) -> tuple[bytes, int, bool]:
    """
    Encode *img* to *fmt*.  Returns ``(data, used_quality, hit_target)``.

    When *target_kb* is given, binary-searches for the highest quality that
    fits within the budget.  Falls back to quality=10 if the target is
    unreachable even at minimum quality.
    """
    def encode(q: int) -> bytes:
        buf = io.BytesIO()
        if fmt == "JPEG":
            kw: dict = {"quality": q, "optimize": True, "progressive": True, "subsampling": 2}
            if exif_bytes:
                kw["exif"] = exif_bytes
            img.save(buf, format="JPEG", **kw)
        elif fmt == "WEBP":
            kw = {"quality": q, "method": 6, "lossless": webp_lossless and q == 100}
            if exif_bytes:
                kw["exif"] = exif_bytes
            img.save(buf, format="WEBP", **kw)
        else:  # PNG
            img.save(buf, format="PNG", optimize=True, compress_level=9)
        return buf.getvalue()

    if target_kb is None:
        data = encode(quality)
        return data, quality, True

    target_bytes = target_kb * 1024
    lo, hi = 10, 95
    best: Optional[bytes] = None
    used = lo

    for _ in range(12):                    # 12 bisect rounds → ±1 quality unit
        mid  = (lo + hi) // 2
        data = encode(mid)
        if len(data) <= target_bytes:
            best, used = data, mid
            lo = mid + 1                   # fits → try higher quality
        else:
            hi = mid - 1                   # too big → try lower
        if lo > hi:
            break

    if best is None:                       # even q=10 exceeded target
        best = encode(10)
        used = 10

    return best, used, len(best) <= target_bytes


def compress_image(
    input_path:  Path,
    output_path: Path,
    profile:     str           = "balanced",
    use_webp:    bool          = False,
    target_kb:   Optional[int] = None,
    max_width:   Optional[int] = None,
    skip_larger: bool          = False,
    dry_run:     bool          = False,
) -> Result:
    t0        = time.perf_counter()
    cfg       = PROFILES[profile]
    orig_size = 0                          # set below; 0 is safe fallback for error path

    try:
        orig_size = input_path.stat().st_size
        img       = Image.open(input_path)
        orig_dims = img.size

        # ── Animated GIF guard ────────────────────────────────────────────────
        # Compressing an animated GIF would silently discard all frames.
        # Skip it and tell the user to use a dedicated tool instead.
        if input_path.suffix.lower() == ".gif" and getattr(img, "n_frames", 1) > 1:
            return Result(
                filename=input_path.name, original_bytes=orig_size,
                compressed_bytes=orig_size, original_dims=orig_dims,
                compressed_dims=orig_dims, profile=profile, format_out="GIF",
                duration_ms=(time.perf_counter() - t0) * 1000,
                skipped=True, dry_run=dry_run,
                error="Animated GIF — use a dedicated GIF optimizer",
            )

        # ── EXIF extraction ───────────────────────────────────────────────────
        # Preserve camera/GPS/copyright metadata through the compression round.
        # We drop it later if the image is resized or its colour mode changes,
        # because those transforms invalidate dimension/colourspace EXIF tags.
        exif_bytes: bytes = img.info.get("exif", b"")

        # ── Output format ─────────────────────────────────────────────────────
        if use_webp:
            fmt, quality, webp_lossless = "WEBP", cfg["webp_quality"], cfg["webp_lossless"]
            output_path = output_path.with_suffix(".webp")
        elif output_path.suffix.lower() in (".jpg", ".jpeg"):
            fmt, quality, webp_lossless = "JPEG", cfg["quality"], False
        elif output_path.suffix.lower() == ".png":
            fmt, quality, webp_lossless = "PNG", cfg["quality"], False
        else:                              # unknown / no suffix → default to JPEG
            fmt, quality, webp_lossless = "JPEG", cfg["quality"], False
            output_path = output_path.with_suffix(".jpg")

        # ── Mode conversion ───────────────────────────────────────────────────
        if fmt == "JPEG":
            if img.mode in ("RGBA", "LA"):
                # Flatten alpha onto white background; JPEG has no alpha channel
                bg = Image.new("RGB", img.size, (255, 255, 255))
                bg.paste(img, mask=img.split()[-1])
                img, exif_bytes = bg, b""
            elif img.mode not in ("RGB", "L"):
                img, exif_bytes = img.convert("RGB"), b""
        elif fmt == "WEBP" and img.mode not in ("RGB", "RGBA", "L", "LA"):
            img, exif_bytes = img.convert("RGB"), b""

        # ── Resize ────────────────────────────────────────────────────────────
        eff_max = max_width or cfg["max_width"]
        if eff_max and img.width > eff_max:
            scale      = eff_max / img.width
            img        = img.resize((eff_max, int(img.height * scale)), Image.LANCZOS)
            exif_bytes = b""              # stale dimension tags; drop EXIF

        out_dims = img.size

        # ── Encode ────────────────────────────────────────────────────────────
        data, used_q, hit_target = smart_compress(
            img, target_kb, quality, fmt, webp_lossless, exif_bytes
        )

        if not hit_target:
            _say(
                f"  {c('⚠', YELLOW)} {c(input_path.name, WHITE)}: "
                f"couldn't reach {target_kb} KB target "
                f"(best: {fmt_size(len(data))})"
            )

        # ── Skip-larger check — must happen BEFORE any write ──────────────────
        if skip_larger and len(data) >= orig_size:
            return Result(
                filename=input_path.name, original_bytes=orig_size,
                compressed_bytes=len(data), original_dims=orig_dims,
                compressed_dims=out_dims, profile=profile, format_out=fmt,
                duration_ms=(time.perf_counter() - t0) * 1000,
                skipped=True, dry_run=dry_run,
            )

        # ── Dry-run: return projected result without touching disk ─────────────
        if dry_run:
            return Result(
                filename=input_path.name, original_bytes=orig_size,
                compressed_bytes=len(data), original_dims=orig_dims,
                compressed_dims=out_dims, profile=profile, format_out=fmt,
                duration_ms=(time.perf_counter() - t0) * 1000, dry_run=True,
            )

        # ── Atomic write ──────────────────────────────────────────────────────
        # Write to a temp file in the same directory, then rename.
        # If the process is killed mid-write the original file is never touched.
        output_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=output_path.parent, suffix=".squishit.tmp")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            Path(tmp).replace(output_path)          # atomic on POSIX; safe on Win32
        except Exception:
            Path(tmp).unlink(missing_ok=True)        # clean up on failure
            raise

        return Result(
            filename=input_path.name, original_bytes=orig_size,
            compressed_bytes=len(data), original_dims=orig_dims,
            compressed_dims=out_dims, profile=profile, format_out=fmt,
            duration_ms=(time.perf_counter() - t0) * 1000,
        )

    except Exception as exc:
        return Result(
            filename=input_path.name, original_bytes=orig_size,
            compressed_bytes=orig_size, original_dims=(0, 0),
            compressed_dims=(0, 0), profile=profile, format_out="?",
            duration_ms=(time.perf_counter() - t0) * 1000, error=str(exc),
        )


# ── Output Helpers ────────────────────────────────────────────────────────────

def fmt_size(b: int) -> str:
    if b < 1_024:     return f"{b} B"
    if b < 1_048_576: return f"{b / 1_024:.1f} KB"
    return                   f"{b / 1_048_576:.2f} MB"


def print_banner() -> None:
    _say(c("""
  ███████╗ ██████╗ ██╗   ██╗██╗███████╗██╗  ██╗██╗████████╗
  ██╔════╝██╔═══██╗██║   ██║██║██╔════╝██║  ██║██║╚══██╔══╝
  ███████╗██║   ██║██║   ██║██║███████╗███████║██║   ██║   
  ╚════██║██║▄▄ ██║██║   ██║██║╚════██║██╔══██║██║   ██║   
  ███████║╚██████╔╝╚██████╔╝██║███████║██║  ██║██║   ██║   
  ╚══════╝ ╚══▀▀═╝  ╚═════╝ ╚═╝╚══════╝╚═╝  ╚═╝╚═╝   ╚═╝  
""", CYAN, BOLD))
    _say(c(f"  v{__version__}  ·  github.com/im4tta/squishit\n", DIM))


def print_result(r: Result) -> None:
    if r.error and not r.skipped:                     # hard failure
        _say(f"  {c('✗', RED, BOLD)}  {c(r.filename, WHITE)}  {c(r.error, RED)}")
        return
    if r.skipped:                                     # skip (GIF, skip-larger, etc.)
        label = c(r.error, YELLOW) if r.error else "already smallest — skipped"
        _say(f"  {c('–', YELLOW)}  {c(r.filename, DIM)}  {label}")
        return

    pct   = r.ratio * 100
    color = GREEN if pct >= 50 else YELLOW if pct >= 20 else DIM
    tag   = c(" [dry-run]", YELLOW) if r.dry_run else ""
    dims  = (
        c(f"  {r.original_dims[0]}×{r.original_dims[1]} → "
          f"{r.compressed_dims[0]}×{r.compressed_dims[1]}", DIM)
        if r.original_dims != r.compressed_dims else ""
    )
    _say(
        f"  {c('✓', GREEN, BOLD)}  {c(r.filename, WHITE, BOLD)}{tag}\n"
        f"     {bar(r.ratio)}  {c(f'{pct:.1f}% saved', color, BOLD)}\n"
        f"     {c(fmt_size(r.original_bytes), DIM)} → "
        f"{c(fmt_size(r.compressed_bytes), CYAN)}  "
        f"{c(f'({r.format_out}, {r.duration_ms:.0f}ms)', DIM)}{dims}"
    )


def print_summary(session: Session) -> None:
    ok      = session.successes
    n       = len(ok)
    errs    = [r for r in session.results if r.error and not r.skipped]
    skipped = [r for r in session.results if r.skipped]

    _say(c("\n  ─────────────────────────────────────────", DIM))
    label = "Dry-run Summary  (no files changed)" if session.is_dry_run else "Session Summary"
    _say(c(f"\n  {label}", WHITE, BOLD))
    _say(f"  {'Would process' if session.is_dry_run else 'Files processed'} : {c(n, CYAN, BOLD)}")
    if errs:    _say(f"  Errors          : {c(len(errs), RED, BOLD)}")
    if skipped: _say(f"  Skipped         : {c(len(skipped), YELLOW)}")
    if n:
        verb = "Est. savings  " if session.is_dry_run else "Total saved   "
        _say(f"  {verb}     : {c(fmt_size(session.total_saved), GREEN, BOLD)}")
        _say(f"  Avg reduction   : {c(f'{session.avg_ratio * 100:.1f}%', GREEN, BOLD)}")
        elapsed = time.time() - session.start_time
        _say(f"  Time elapsed    : {c(f'{elapsed:.2f}s', DIM)}")
    _say()


def export_report(session: Session, out_path: Path) -> None:
    rows = sorted(
        [{**asdict(r), "ratio_pct": round(r.ratio * 100, 2)} for r in session.results],
        key=lambda x: x["filename"],
    )
    out_path.write_text(json.dumps({
        "generated": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "version":   __version__,
        "summary": {
            "files":             len(session.successes),
            "total_saved_bytes": session.total_saved,
            "avg_reduction_pct": round(session.avg_ratio * 100, 2),
        },
        "results": rows,
    }, indent=2))
    _say(f"  {c('📄 Report saved →', MAGENTA)} {c(out_path, CYAN)}\n")


# ── CLI ───────────────────────────────────────────────────────────────────────

def interactive_menu() -> argparse.Namespace:
    """3-step interactive flow.  Returns a Namespace identical to what argparse yields."""
    print_banner()
    _say(c("  Quick Start Menu\n", WHITE, BOLD))

    # Step 1 — input path
    while True:
        _say(c("  [1/3] Image file or folder path:", CYAN))
        raw = input(c("  → ", GREEN)).strip().strip('"')
        if not raw:
            continue
        p = Path(raw)
        if not p.exists():
            _say(c(f"  ✗ Not found: {p}", RED))
            continue
        input_path = p
        break

    # Step 2 — profile
    _say(c("\n  [2/3] Compression profile:", CYAN))
    plist = list(PROFILES)
    for i, name in enumerate(plist, 1):
        marker = c("●", GREEN) if name == "balanced" else " "
        _say(f"     {marker} {i}. {c(name, CYAN, BOLD):<12} {PROFILES[name]['desc']}")
    _say(c("     (Enter = balanced)", DIM))

    choice = input(c("  → ", GREEN)).strip()
    try:
        profile = plist[int(choice) - 1] if choice else "balanced"
    except (ValueError, IndexError):
        profile = "balanced"

    # Step 3 — output destination + format
    _say(c("\n  [3/3] Where to save?", CYAN))
    _say(c("     1. Overwrite in-place", DIM))
    _say(c("     2. Save to new folder", DIM))
    if input_path.is_file():
        _say(c("     3. Save as new file", DIM))
    _say(c("     Append 'w' for WebP  (e.g. 2w)", DIM))

    out_raw  = input(c("  → ", GREEN)).strip().lower()
    webp     = "w" in out_raw
    out_raw  = out_raw.replace("w", "")
    out_path = None

    if out_raw == "2":
        _say(c("  Output folder:", CYAN))
        out_path = input(c("  → ", GREEN)).strip().strip('"') or None
    elif out_raw == "3" and input_path.is_file():
        _say(c("  Output file:", CYAN))
        out_path = input(c("  → ", GREEN)).strip().strip('"') or None

    # Confirm
    _say(c("\n  ─────────────────────────────────────────", DIM))
    _say(c("  Ready:", WHITE, BOLD))
    _say(f"  Input   : {c(input_path, CYAN)}")
    _say(f"  Profile : {c(profile, CYAN, BOLD)}")
    _say(f"  Output  : {c(out_path or 'Overwrite', CYAN)} ({'WebP' if webp else 'original format'})")
    _say(c("\n  Press Enter to start, Ctrl+C to cancel…", DIM))

    try:
        input()
    except KeyboardInterrupt:
        _say(c("\n  Cancelled.", YELLOW))
        sys.exit(0)

    return argparse.Namespace(
        input         = str(input_path),
        out           = out_path,
        profile       = profile,
        webp          = webp,
        target_kb     = None,
        max_width     = None,
        recursive     = input_path.is_dir(),
        skip_larger   = False,   # consistent with argparse default
        dry_run       = False,
        report        = False,
        no_banner     = True,    # banner already printed above
        workers       = None,
        list_profiles = False,
    )


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="squishit",
        description="Smart image compressor with multiple profiles and WebP support.",
        formatter_class=argparse.RawTextHelpFormatter,
        epilog=f"""\
profiles:
{chr(10).join(f'  {k:<12} {v["desc"]}' for k, v in PROFILES.items())}

examples:
  squishit photo.jpg
  squishit ./photos/ --profile web --webp --recursive
  squishit image.png --target-kb 150
  squishit ./raw/ --out ./compressed/ --recursive --report
  squishit ./images/ --dry-run

run without arguments for interactive menu mode.
""",
    )
    a = p.add_argument
    a("input",            nargs="?",                  help="Image file or folder to compress")
    a("--out",     "-o",                              help="Output file or folder (default: overwrite)")
    a("--profile", "-p",  choices=PROFILES, default="balanced",
                                                      help="Compression profile (default: balanced)")
    a("--webp",           action="store_true",        help="Convert output to WebP")
    a("--target-kb",      type=int,  metavar="KB",    help="Smart-target output size in KB")
    a("--max-width",      type=int,  metavar="PX",    help="Override max image width")
    a("--recursive", "-r",action="store_true",        help="Process subfolders recursively")
    a("--skip-larger",    action="store_true",        help="Skip if compressed result is larger")
    a("--dry-run",        action="store_true",        help="Preview without writing any files")
    a("--report",         action="store_true",        help="Export JSON report after processing")
    a("--workers",  "-w", type=int,  metavar="N",
                                                      help="Parallel workers for batch jobs (default: CPU count, max 8)")
    a("--no-banner",      action="store_true",        help="Suppress ASCII banner")
    a("--list-profiles",  action="store_true",        help="Show all profiles and exit")
    a("--version",        action="version", version=f"squishit {__version__}")
    return p


def collect_images(path: Path, recursive: bool) -> list[Path]:
    if path.is_file():
        return [path] if path.suffix.lower() in SUPPORTED else []
    glob = path.rglob("*") if recursive else path.glob("*")
    return sorted(p for p in glob if p.is_file() and p.suffix.lower() in SUPPORTED)


def main() -> None:
    parser = build_parser()
    args   = parser.parse_args()

    if args.list_profiles:
        _say(c("\n  Compression Profiles\n", BOLD))
        for name, cfg in PROFILES.items():
            _say(f"  {c(name, CYAN, BOLD):<22} {cfg['desc']}")
            _say(f"  {'':22} quality={cfg['quality']}  max_width={cfg['max_width'] or '—'}")
        _say()
        return

    if not args.input:
        try:
            args = interactive_menu()
        except KeyboardInterrupt:
            _say(c("\n  Exiting.", YELLOW))
            sys.exit(0)

    if not args.no_banner:
        print_banner()

    input_path = Path(args.input)
    if not input_path.exists():
        _say(c(f"  ✗ Path not found: {input_path}", RED))
        sys.exit(1)

    images = collect_images(input_path, args.recursive)
    if not images:
        _say(c("  No supported images found.", YELLOW))
        sys.exit(0)

    if args.dry_run:
        _say(c("  [DRY RUN — no files will be modified]\n", YELLOW, BOLD))

    _say(
        f"  Profile : {c(args.profile, CYAN, BOLD)}  ({PROFILES[args.profile]['desc']})\n"
        f"  Format  : {c('WebP' if args.webp else 'Auto', CYAN)}\n"
        f"  Files   : {c(len(images), CYAN, BOLD)}\n"
    )

    session = Session(is_dry_run=args.dry_run)
    workers = min(args.workers or os.cpu_count() or 4, 8)

    def _process(img_path: Path) -> Result:
        if args.out:
            out_root = Path(args.out)
            out_p = (
                (out_root if out_root.suffix else out_root / img_path.name)
                if input_path.is_file()
                else out_root / img_path.relative_to(input_path)
            )
        else:
            out_p = img_path

        return compress_image(
            input_path   = img_path,
            output_path  = out_p,
            profile      = args.profile,
            use_webp     = args.webp,
            target_kb    = args.target_kb,
            max_width    = args.max_width,
            skip_larger  = args.skip_larger,
            dry_run      = args.dry_run,
        )

    if len(images) > 1:
        with ThreadPoolExecutor(max_workers=min(workers, len(images))) as pool:
            for fut in as_completed({pool.submit(_process, p): p for p in images}):
                r = fut.result()
                session.add(r)
                print_result(r)
    else:
        r = _process(images[0])
        session.add(r)
        print_result(r)

    print_summary(session)

    if args.report and not args.dry_run:
        rp = (Path(args.out) if args.out else input_path.parent) / "squishit_report.json"
        export_report(session, rp)


if __name__ == "__main__":
    main()

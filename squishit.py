#!/usr/bin/env python3
"""
╔══════════════════════════════════════════════╗
║   squishit.py — Smart Image Compressor       ║
║   github.com/im4tta/squishit               ║
╚══════════════════════════════════════════════╝

Compress images intelligently with multiple profiles,
WebP conversion, smart quality targeting, and rich output.

## Install

```bash
pip install Pillow
```

## Usage

### Quick Start (Interactive)
Run without arguments for the 3-step menu:
```bash
python squishit.py
```

**3-step flow:**
1. Enter image file or folder path
2. Choose compression profile (1-5, Enter = balanced)
3. Select output: `1` (overwrite), `2` (new folder), `3` (new file), add `w` for WebP

### CLI Commands
```bash
# Single file (overwrite)
python squishit.py photo.jpg

# Save to new file
python squishit.py photo.png --out photo_compressed.jpg

# Convert to WebP
python squishit.py photo.jpg --webp

# Target exact file size
python squishit.py photo.jpg --target-kb 200

# Compress folder → new folder
python squishit.py ./raw/ --out ./compressed/ --profile web

# Recursive + WebP + JSON report
python squishit.py ./photos/ --out ./output/ --recursive --webp --report

# Skip files that get larger
python squishit.py ./images/ --skip-larger
"""

import os
import sys
import json
import time
import shutil
import argparse
from pathlib import Path
from dataclasses import dataclass, field, asdict
from typing import Optional
from PIL import Image, ImageFile

ImageFile.LOAD_TRUNCATED_IMAGES = True

# ── ANSI Colors (no extra deps) ───────────────────────────────────────────────

RESET  = "\033[0m"
BOLD   = "\033[1m"
DIM    = "\033[2m"
GREEN  = "\033[92m"
YELLOW = "\033[93m"
CYAN   = "\033[96m"
RED    = "\033[91m"
BLUE   = "\033[94m"
MAGENTA= "\033[95m"
WHITE  = "\033[97m"

def c(text, *codes): return "".join(codes) + str(text) + RESET
def bar(ratio, width=20):
    filled = int(ratio * width)
    return c("█" * filled, GREEN) + c("░" * (width - filled), DIM)

# ── Compression Profiles ──────────────────────────────────────────────────────

PROFILES = {
    "lossless": {
        "desc": "Visually identical — optimize encoding only",
        "quality": 95,
        "max_width": None,
        "webp_quality": 100,
        "webp_lossless": True,
    },
    "balanced": {
        "desc": "Best quality/size ratio (recommended)",
        "quality": 85,
        "max_width": None,
        "webp_quality": 82,
        "webp_lossless": False,
    },
    "web": {
        "desc": "Optimized for web delivery (max 1920px)",
        "quality": 82,
        "max_width": 1920,
        "webp_quality": 78,
        "webp_lossless": False,
    },
    "aggressive": {
        "desc": "Maximum compression, minor quality loss",
        "quality": 70,
        "max_width": 1280,
        "webp_quality": 65,
        "webp_lossless": False,
    },
    "thumbnail": {
        "desc": "Small preview images (max 400px)",
        "quality": 75,
        "max_width": 400,
        "webp_quality": 70,
        "webp_lossless": False,
    },
}

SUPPORTED = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".gif"}

# ── Data Classes ──────────────────────────────────────────────────────────────

@dataclass
class Result:
    filename: str
    original_bytes: int
    compressed_bytes: int
    original_dims: tuple
    compressed_dims: tuple
    profile: str
    format_out: str
    duration_ms: float
    skipped: bool = False
    error: str = ""

    @property
    def saved_bytes(self): return self.original_bytes - self.compressed_bytes
    @property
    def ratio(self): return 1 - (self.compressed_bytes / self.original_bytes) if self.original_bytes else 0
    @property
    def ok(self): return not self.skipped and not self.error

@dataclass
class Session:
    results: list = field(default_factory=list)
    start_time: float = field(default_factory=time.time)

    def add(self, r: Result): self.results.append(r)

    @property
    def successes(self): return [r for r in self.results if r.ok]
    @property
    def total_saved(self): return sum(r.saved_bytes for r in self.successes)
    @property
    def total_original(self): return sum(r.original_bytes for r in self.successes)
    @property
    def avg_ratio(self):
        if not self.successes: return 0
        return sum(r.ratio for r in self.successes) / len(self.successes)

# ── Core Compression ──────────────────────────────────────────────────────────

def smart_compress(
    img: Image.Image,
    target_kb: Optional[int],
    quality: int,
    output_format: str,
    webp_lossless: bool,
) -> tuple[bytes, int]:
    """Binary-search quality to hit target_kb, or use fixed quality."""
    import io

    def encode(q):
        buf = io.BytesIO()
        kw = {}
        if output_format == "JPEG":
            kw = {"quality": q, "optimize": True, "progressive": True, "subsampling": 2}
        elif output_format == "WEBP":
            kw = {"quality": q, "method": 6, "lossless": webp_lossless and q == 100}
        elif output_format == "PNG":
            kw = {"optimize": True, "compress_level": 9}
        img.save(buf, format=output_format, **kw)
        return buf.getvalue()

    if target_kb:
        lo, hi = 10, 95
        best = encode(hi)
        for _ in range(10):  # bisect up to 10 rounds
            mid = (lo + hi) // 2
            data = encode(mid)
            if len(data) <= target_kb * 1024:
                best = data
                lo = mid + 1
            else:
                hi = mid - 1
            if lo > hi:
                break
        return best, lo
    else:
        return encode(quality), quality


def compress_image(
    input_path: Path,
    output_path: Path,
    profile: str = "balanced",
    use_webp: bool = False,
    target_kb: Optional[int] = None,
    max_width: Optional[int] = None,
) -> Result:
    t0 = time.perf_counter()
    cfg = PROFILES[profile]
    orig_size = input_path.stat().st_size

    try:
        img = Image.open(input_path)
        orig_dims = img.size

        # Determine output format
        if use_webp:
            fmt = "WEBP"
            output_path = output_path.with_suffix(".webp")
            quality = cfg["webp_quality"]
            webp_lossless = cfg["webp_lossless"]
        elif output_path.suffix.lower() in (".jpg", ".jpeg"):
            fmt = "JPEG"
            quality = cfg["quality"]
            webp_lossless = False
        elif output_path.suffix.lower() == ".png":
            fmt = "PNG"
            quality = cfg["quality"]
            webp_lossless = False
        else:
            fmt = "JPEG"
            output_path = output_path.with_suffix(".jpg")
            quality = cfg["quality"]
            webp_lossless = False

        # Convert modes for JPEG
        if fmt == "JPEG" and img.mode in ("RGBA", "P", "LA", "L"):
            bg = Image.new("RGB", img.size, (255, 255, 255))
            if img.mode in ("RGBA", "LA"):
                bg.paste(img, mask=img.split()[-1])
            else:
                bg.paste(img.convert("RGB"))
            img = bg
        elif fmt in ("JPEG", "WEBP") and img.mode == "CMYK":
            img = img.convert("RGB")

        # Resize
        eff_max = max_width or cfg["max_width"]
        if eff_max and img.width > eff_max:
            ratio = eff_max / img.width
            img = img.resize((eff_max, int(img.height * ratio)), Image.LANCZOS)

        out_dims = img.size

        # Encode
        data, used_quality = smart_compress(img, target_kb, quality, fmt, webp_lossless)

        # Write
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(data)

        return Result(
            filename=input_path.name,
            original_bytes=orig_size,
            compressed_bytes=len(data),
            original_dims=orig_dims,
            compressed_dims=out_dims,
            profile=profile,
            format_out=fmt,
            duration_ms=(time.perf_counter() - t0) * 1000,
        )

    except Exception as e:
        return Result(
            filename=input_path.name,
            original_bytes=orig_size,
            compressed_bytes=orig_size,
            original_dims=(0, 0),
            compressed_dims=(0, 0),
            profile=profile,
            format_out="?",
            duration_ms=(time.perf_counter() - t0) * 1000,
            error=str(e),
        )

# ── Output Helpers ────────────────────────────────────────────────────────────

def fmt_size(b: int) -> str:
    if b < 1024: return f"{b} B"
    if b < 1024**2: return f"{b/1024:.1f} KB"
    return f"{b/1024**2:.2f} MB"

def print_banner():
    print(c("""
  ███████╗ ██████╗ ██╗   ██╗██╗███████╗██╗  ██╗██╗████████╗
  ██╔════╝██╔═══██╗██║   ██║██║██╔════╝██║  ██║██║╚══██╔══╝
  ███████╗██║   ██║██║   ██║██║███████╗███████║██║   ██║   
  ╚════██║██║▄▄ ██║██║   ██║██║╚════██║██╔══██║██║   ██║   
  ███████║╚██████╔╝╚██████╔╝██║███████║██║  ██║██║   ██║   
  ╚══════╝ ╚══▀▀═╝  ╚═════╝ ╚═╝╚══════╝╚═╝  ╚═╝╚═╝   ╚═╝  
""", CYAN, BOLD))
    print(c("  Smart Image Compressor  ·  github.com/yourname/squishit\n", DIM))

def print_result(r: Result, verbose: bool = False):
    if r.error:
        print(f"  {c('✗', RED, BOLD)}  {c(r.filename, WHITE)}  {c(r.error, RED)}")
        return
    if r.skipped:
        print(f"  {c('–', DIM)}  {c(r.filename, DIM)}  skipped")
        return

    saved_pct = r.ratio * 100
    color = GREEN if saved_pct >= 50 else YELLOW if saved_pct >= 20 else DIM

    bline = bar(r.ratio)
    dims_changed = r.original_dims != r.compressed_dims
    dims_str = ""
    if dims_changed:
        dims_str = c(f"  {r.original_dims[0]}×{r.original_dims[1]} → {r.compressed_dims[0]}×{r.compressed_dims[1]}", DIM)

    print(
        f"  {c('✓', GREEN, BOLD)}  {c(r.filename, WHITE, BOLD)}\n"
        f"     {bline}  {c(f'{saved_pct:.1f}% saved', color, BOLD)}\n"
        f"     {c(fmt_size(r.original_bytes), DIM)} → "
        f"{c(fmt_size(r.compressed_bytes), CYAN)}  "
        f"{c(f'({r.format_out}, {r.duration_ms:.0f}ms)', DIM)}"
        f"{dims_str}"
    )

def print_summary(session: Session):
    n = len(session.successes)
    errs = [r for r in session.results if r.error]
    skipped = [r for r in session.results if r.skipped]

    print(c("\n  ─────────────────────────────────────────", DIM))
    print(c(f"\n  Session Summary", WHITE, BOLD))
    print(f"  Files processed : {c(n, CYAN, BOLD)}")
    if errs:    print(f"  Errors          : {c(len(errs), RED, BOLD)}")
    if skipped: print(f"  Skipped         : {c(len(skipped), YELLOW)}")
    if n:
        print(f"  Total saved     : {c(fmt_size(session.total_saved), GREEN, BOLD)}")
        print(f"  Avg reduction   : {c(f'{session.avg_ratio*100:.1f}%', GREEN, BOLD)}")
        elapsed = time.time() - session.start_time
        print(f"  Time elapsed    : {c(f'{elapsed:.2f}s', DIM)}")
    print()

def export_report(session: Session, out_path: Path):
    data = {
        "generated": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "summary": {
            "files": len(session.successes),
            "total_saved_bytes": session.total_saved,
            "avg_reduction_pct": round(session.avg_ratio * 100, 2),
        },
        "results": [
            {**asdict(r), "ratio_pct": round(r.ratio * 100, 2)}
            for r in session.results
        ],
    }
    out_path.write_text(json.dumps(data, indent=2))
    print(f"  {c('📄 Report saved →', MAGENTA)} {c(out_path, CYAN)}\n")

# ── CLI ───────────────────────────────────────────────────────────────────────

def interactive_menu():
    """Interactive menu flow — 3 quick steps."""
    print_banner()
    print(c("  Quick Start Menu\n", WHITE, BOLD))

    # Step 1: Input
    while True:
        print(c("  [1/3] Image file or folder path:", CYAN))
        user_input = input(c("  → ", GREEN)).strip().strip('"')
        if not user_input:
            print(c("  Please provide a path.", YELLOW))
            continue
        input_path = Path(user_input)
        if not input_path.exists():
            print(c(f"  ✗ Path not found: {input_path}", RED))
            continue
        break

    # Step 2: Profile
    print(c("\n  [2/3] Compression profile:", CYAN))
    profiles_list = list(PROFILES.keys())
    for i, name in enumerate(profiles_list, 1):
        cfg = PROFILES[name]
        marker = c("●", GREEN) if name == "balanced" else " "
        print(f"     {marker} {i}. {c(name, CYAN, BOLD):<12} {cfg['desc']}")
    print(c("     (Enter = balanced)", DIM))

    profile_choice = input(c("  → ", GREEN)).strip()
    try:
        profile = profiles_list[int(profile_choice) - 1] if profile_choice else "balanced"
    except (ValueError, IndexError):
        profile = "balanced"

    # Step 3: Output destination + format
    print(c("\n  [3/3] Where to save?", CYAN))
    print(c("     1. Overwrite in-place", DIM))
    print(c("     2. Save to new folder", DIM))
    if input_path.is_file():
        print(c("     3. Save as new file", DIM))
    print(c("     Add 'w' for WebP (e.g., 2w, 3w)", DIM))

    out_choice = input(c("  → ", GREEN)).strip().lower()

    out_path = None
    webp = "w" in out_choice
    out_choice = out_choice.replace("w", "")

    if out_choice == "2":
        print(c("  Output folder:", CYAN))
        out_path = input(c("  → ", GREEN)).strip().strip('"')
    elif out_choice == "3" and input_path.is_file():
        print(c("  Output file:", CYAN))
        out_path = input(c("  → ", GREEN)).strip().strip('"')

    # Confirm
    print(c("\n  ─────────────────────────────────────────", DIM))
    print(c("  Ready:", WHITE, BOLD))
    print(f"  Input   : {c(input_path, CYAN)}")
    print(f"  Profile : {c(profile, CYAN, BOLD)}")
    print(f"  Output  : {c(out_path or 'Overwrite', CYAN)} ({'WebP' if webp else 'original format'})")

    print(c("\n  Press Enter to compress, Ctrl+C to cancel...", DIM))
    try:
        input()
    except KeyboardInterrupt:
        print(c("\n  Cancelled.", YELLOW))
        sys.exit(0)

    # Build args
    class MenuArgs:
        def __init__(self):
            self.input = str(input_path)
            self.out = out_path
            self.profile = profile
            self.webp = webp
            self.target_kb = None
            self.max_width = None
            self.recursive = input_path.is_dir()
            self.skip_larger = True
            self.report = False
            self.no_banner = False
            self.verbose = False
            self.list_profiles = False

    return MenuArgs()


def build_parser():
    p = argparse.ArgumentParser(
        prog="squishit",
        description="Smart image compressor with multiple profiles and WebP support.",
        formatter_class=argparse.RawTextHelpFormatter,
        epilog=f"""
profiles:
{chr(10).join(f'  {k:<12} {v["desc"]}' for k, v in PROFILES.items())}

examples:
  squishit photo.jpg
  squishit ./photos/ --profile web --webp
  squishit image.png --target-kb 150
  squishit ./raw/ --out ./compressed/ --recursive --report

run without arguments for interactive menu mode.
        """,
    )
    p.add_argument("input", nargs="?", help="Image file or folder to compress")
    p.add_argument("--out", "-o", help="Output file or folder (default: overwrite)")
    p.add_argument(
        "--profile", "-p",
        choices=PROFILES.keys(), default="balanced",
        help="Compression profile (default: balanced)",
    )
    p.add_argument("--webp", action="store_true", help="Convert output to WebP format")
    p.add_argument("--target-kb", type=int, metavar="KB", help="Smart-target file size in KB")
    p.add_argument("--max-width", type=int, metavar="PX", help="Override max width in pixels")
    p.add_argument("--recursive", "-r", action="store_true", help="Process folders recursively")
    p.add_argument("--skip-larger", action="store_true", help="Skip if compressed is larger than original")
    p.add_argument("--report", action="store_true", help="Export JSON report after processing")
    p.add_argument("--no-banner", action="store_true", help="Suppress ASCII banner")
    p.add_argument("--verbose", "-v", action="store_true", help="Verbose output")
    p.add_argument("--list-profiles", action="store_true", help="Show all profiles and exit")
    return p


def collect_images(path: Path, recursive: bool) -> list[Path]:
    if path.is_file():
        return [path] if path.suffix.lower() in SUPPORTED else []
    glob = path.rglob("*") if recursive else path.glob("*")
    return sorted(p for p in glob if p.is_file() and p.suffix.lower() in SUPPORTED)


def main():
    parser = build_parser()
    args = parser.parse_args()

    if args.list_profiles:
        print(c("\n  Compression Profiles\n", BOLD))
        for name, cfg in PROFILES.items():
            print(f"  {c(name, CYAN, BOLD):<22} {cfg['desc']}")
            print(f"  {'':22} quality={cfg['quality']}  max_width={cfg['max_width'] or '—'}")
        print()
        return

    # Launch interactive menu if no input provided
    if not args.input:
        try:
            args = interactive_menu()
        except KeyboardInterrupt:
            print(c("\n  Exiting.", YELLOW))
            sys.exit(0)

    if not args.no_banner:
        print_banner()

    input_path = Path(args.input)
    if not input_path.exists():
        print(c(f"  ✗ Path not found: {input_path}", RED))
        sys.exit(1)

    images = collect_images(input_path, args.recursive)
    if not images:
        print(c("  No supported images found.", YELLOW))
        sys.exit(0)

    print(
        f"  Profile : {c(args.profile, CYAN, BOLD)}  "
        f"({PROFILES[args.profile]['desc']})\n"
        f"  Format  : {c('WebP' if args.webp else 'Auto', CYAN)}\n"
        f"  Files   : {c(len(images), CYAN, BOLD)}\n"
    )

    session = Session()

    for img_path in images:
        # Determine output path
        if args.out:
            out_root = Path(args.out)
            if input_path.is_file():
                out_path = out_root if out_root.suffix else out_root / img_path.name
            else:
                rel = img_path.relative_to(input_path)
                out_path = out_root / rel
        else:
            out_path = img_path

        result = compress_image(
            input_path=img_path,
            output_path=out_path,
            profile=args.profile,
            use_webp=args.webp,
            target_kb=args.target_kb,
            max_width=args.max_width,
        )

        # Skip if compressed is larger
        if args.skip_larger and result.ok and result.compressed_bytes >= result.original_bytes:
            result.skipped = True
            if out_path != img_path and out_path.exists():
                out_path.unlink()

        session.add(result)
        print_result(result, verbose=args.verbose)

    print_summary(session)

    if args.report:
        report_path = (Path(args.out) if args.out else input_path.parent) / "squishit_report.json"
        export_report(session, report_path)


if __name__ == "__main__":
    main()

# 🗜️ squishit

> Smart image compressor with multiple profiles, WebP conversion, and rich terminal output.

```
  ███████╗ ██████╗ ██╗   ██╗██╗███████╗██╗  ██╗██╗████████╗
  ██╔════╝██╔═══██╗██║   ██║██║██╔════╝██║  ██║██║╚══██╔══╝
  ███████╗██║   ██║██║   ██║██║███████╗███████║██║   ██║   
  ╚════██║██║▄▄ ██║██║   ██║██║╚════██║██╔══██║██║   ██║   
  ███████║╚██████╔╝╚██████╔╝██║███████║██║  ██║██║   ██║   
  ╚══════╝ ╚══▀▀═╝  ╚═════╝ ╚═╝╚══════╝╚═╝  ╚═╝╚═╝   ╚═╝  
```

## Features

- **5 compression profiles** — lossless, balanced, web, aggressive, thumbnail
- **Smart quality targeting** — binary-searches quality to hit an exact KB target
- **WebP conversion** — modern format, up to 30% smaller than JPEG
- **Batch & recursive** — compress entire folder trees in one command
- **Zero fluff deps** — only requires `Pillow`
- **JSON report export** — machine-readable output for CI pipelines
- **Rich terminal output** — progress bars, color-coded savings, session summary

## Install

```bash
pip install Pillow
```

## Usage

### Quick Start (Interactive Menu)

Run without arguments for the 3-step guided flow:

```bash
python squishit.py
```

**3 simple steps:**
1. **Enter path** — image file or folder
2. **Pick profile** — `1` lossless, `2` balanced ★, `3` web, `4` aggressive, `5` thumbnail
3. **Save location** — `1` overwrite, `2` new folder, `3` new file — add `w` for WebP (e.g., `2w`)

### CLI Mode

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
```

## Profiles

| Profile      | Quality | Max Width | Description                            |
|--------------|---------|-----------|----------------------------------------|
| `lossless`   | 95      | —         | Optimize encoding only, no visual loss |
| `balanced`   | 85      | —         | Best quality/size ratio (default)      |
| `web`        | 82      | 1920px    | Optimized for web delivery             |
| `aggressive` | 70      | 1280px    | Maximum compression, minor loss        |
| `thumbnail`  | 75      | 400px     | Small preview images                   |

```bash
python squishit.py --list-profiles
```

## Options

```
  input                   Image file or folder
  --out, -o               Output file or folder
  --profile, -p           Compression profile (default: balanced)
  --webp                  Convert output to WebP
  --target-kb KB          Smart-target output size in KB
  --max-width PX          Override max image width
  --recursive, -r         Process folders recursively
  --skip-larger           Skip if result is larger than original
  --report                Export JSON report (squishit_report.json)
  --no-banner             Suppress ASCII banner
  --list-profiles         Show all profiles and exit
```

## Supported Formats

Input: `.jpg` `.jpeg` `.png` `.webp` `.bmp` `.tiff` `.gif`

Output: `.jpg` `.png` `.webp`

## Example Output

```
  ✓  vacation.jpg
     ████████████████░░░░  78.4% saved
     4.20 MB → 908.3 KB  (JPEG, 43ms)  3840×2160 → 1920×1080

  ✓  portrait.png
     ██████████░░░░░░░░░░  52.1% saved
     1.13 MB → 540.2 KB  (WEBP, 31ms)

  ─────────────────────────────────────────

  Session Summary
  Files processed : 24
  Total saved     : 61.2 MB
  Avg reduction   : 71.3%
  Time elapsed    : 3.41s
```

## License

MIT

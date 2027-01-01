#!/usr/bin/env python3
"""Rebuild the desktop's 32 px PNG icons from locally installed artwork.

The dashboard decodes the constants in memory. The installer registers the
same icons with the desktop so Argos can request them by name. Status never
converts images or writes PNGs.
"""
import base64
import glob
import io
import os
import sys

from PIL import Image

HOME = os.path.expanduser("~")
SIZE = 32
MAX_BYTES = 6000

AGENTS = {
    "codex": {"hints": ("codex", "chatgpt")},
    "hermes": {"hints": ("hermes",)},
    "opencode": {"hints": ("opencode",)},
    "zcode": {"hints": ("zcode",)},
    "claude": {"hints": ("claude",)},
    "deepseek": {"hints": ("deepseek", "deepai", "dsh")},
    "gemini": {"hints": ("gemini",)},
    "qwen": {"hints": ("qwen",)},
    "pi": {"hints": ("pi-coding-agent",)},
    "goose": {"hints": ("goose",)},
    "continue": {"hints": ("continue",)},
    "cline": {"hints": ("cline",)},
    "roo": {"hints": ("roo-code", "roo-cline")},
    "sdk": {"hints": ()},
}

DESKTOP_DIRS = [
    os.path.join(HOME, ".local/share/applications"),
    "/usr/share/applications",
]
ICON_ROOTS = [
    os.path.join(HOME, ".local/share/icons"),
    "/usr/share/icons",
    os.path.join(HOME, ".icons"),
]
INSTALL_DIRS = {
    "hermes": os.path.join(HOME, ".hermes"),
    "opencode": os.path.join(HOME, ".opencode"),
    "zcode": os.path.join(HOME, ".zcode"),
    "claude": os.path.join(HOME, ".claude"),
    "deepseek": os.path.join(HOME, ".dsh"),
}

# No local artwork exists for these agents on every machine; a monogram keeps
# the dashboard, panel and desktop installer complete without copying a
# third-party logo. Colours follow the agent's palette entry.
FALLBACKS = {
    "claude": ("CC", (217, 160, 91)),
    "deepseek": ("DS", (111, 156, 242)),
    "gemini": ("GM", (128, 170, 255)),
    "qwen": ("QW", (182, 156, 247)),
    "pi": ("PI", (241, 156, 156)),
    "goose": ("GS", (184, 203, 124)),
    "continue": ("CO", (105, 203, 210)),
    "cline": ("CL", (210, 185, 155)),
    "roo": ("RO", (229, 159, 198)),
    "sdk": ("SD", (164, 179, 201)),
}


def fallback_icon(agent):
    """32x32 PNG bytes with a two-letter monogram on a solid disc."""
    from PIL import ImageDraw, ImageFont
    label, rgb = FALLBACKS[agent]
    img = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse([0, 0, SIZE - 1, SIZE - 1], fill=rgb + (255,))
    font = ImageFont.load_default()
    left, top, right, bottom = draw.textbbox((0, 0), label, font=font)
    draw.text(((SIZE - (right - left)) / 2 - left,
               (SIZE - (bottom - top)) / 2 - top), label, font=font,
              fill=(20, 20, 24, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue(), (SIZE, SIZE)
SKIP_PARTS = {"node_modules", ".git", "cache", "pruned", "backups",
              "chromium-1208", "chromium-1248", "chromium-1254"}

# Bundled artwork for agents whose own install ships no icon. Checked before
# desktop themes and install dirs; provenance is recorded in tl/icons.py.
# claude.png is the official Claude mark (claude.ai/favicon.svg, 2027-01-01),
# rasterized at 256 px with ImageMagick; claude.svg is kept beside it as the
# original vector so the raster can be regenerated.
BUNDLED = {
    "claude": os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "icons", "claude.png"),
}


def find_bundled(agent):
    path = BUNDLED.get(agent)
    if path and os.path.isfile(path):
        return path
    return None


def desktop_icons():
    """{icon_name: (desktop_file, name_line)} from .desktop files whose
    Name/Icon/filename hints at a known agent."""
    out = {}
    for d in DESKTOP_DIRS:
        for path in sorted(glob.glob(os.path.join(d, "*.desktop"))):
            try:
                text = open(path, encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            low = (text + " " + os.path.basename(path)).lower()
            if not any(h in low for h in
                       sum((v["hints"] for v in AGENTS.values()), ())):
                continue
            icon = name = ""
            for line in text.splitlines():
                if line.startswith("Icon="):
                    icon = line[5:].strip()
                elif line.startswith("Name="):
                    name = line[5:].strip()
            if icon and not icon.startswith("tokenlens"):
                out.setdefault(icon, (path, name))
    return out


def find_in_themes(icon_name):
    """Theme layout: <root>/<theme>/<size>/apps/<name>.<ext>. Prefer 32x32,
    then sizes nearest 32, then scalable. PNG over SVG for direct decode."""
    import re
    candidates = []
    for root in ICON_ROOTS:
        for mid in ("*/*", "*/"):
            for path in glob.glob(os.path.join(root, mid, "apps",
                                               icon_name + ".*")):
                if path.lower().endswith((".png", ".svg", ".ico")):
                    candidates.append(path)

    pixmap = os.path.join('/usr/share/pixmaps', icon_name + '.png')
    if os.path.isfile(pixmap):
        candidates.append(pixmap)

    def size_rank(p):
        # walk up from the file, skipping the filename, to find the size dir
        for part in reversed(p.split(os.sep)[1:]):
            m = re.match(r"^(\d+)x(\d+)$", part)
            if m:
                px = int(m.group(1))
                return (0 if px == 32 else (1 if px >= 24 else 2),
                        abs(px - 32))
            if part == "scalable":
                return (1, 0)
        return (2, 0)

    candidates.sort(key=lambda p: (0 if p.lower().endswith(".png") else 1,
                                   size_rank(p)))
    return candidates[0] if candidates else None


def find_in_install_dirs(agent):
    root = INSTALL_DIRS.get(agent)
    if not root or not os.path.isdir(root):
        return None
    hits = []
    for dirpath, dirnames, filenames in os.walk(root):
        # never descend into content/session caches (they hold user images)
        dirnames[:] = [d for d in dirnames
                       if d not in SKIP_PARTS and d != "image-cache"
                       and not d.startswith("sess_")]
        if dirpath.count(os.sep) - root.count(os.sep) >= 4:
            dirnames[:] = []
            continue
        for fn in filenames:
            if fn.lower().endswith((".png", ".svg", ".ico", ".jpg",
                                    ".webp")) and agent in dirpath.lower():
                hits.append(os.path.join(dirpath, fn))
    hits.sort(key=lambda p: (0 if any(k in os.path.basename(p).lower()
                                      for k in ("icon", "logo")) else 1,
                             len(p)))
    return hits[0] if hits else None


def to_32_png(path):
    """Convert to 32x32 RGBA PNG bytes (PIL, already installed)."""
    img = Image.open(path)
    img.load()
    original = img.size
    if img.size != (SIZE, SIZE):
        img = img.resize((SIZE, SIZE), Image.LANCZOS)
    img = img.convert("RGBA")
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    data = buf.getvalue()
    if len(data) > MAX_BYTES:  # quantize (palette) to stay line-friendly
        q = img.quantize(colors=256, method=Image.FASTOCTREE)
        buf = io.BytesIO()
        q.save(buf, format="PNG", optimize=True)
        data = buf.getvalue()
    return data, original


def main():
    desk = desktop_icons()
    print("desktop Icon= entries found:")
    for icon, (path, name) in sorted(desk.items()):
        print(f"  {icon:<16} Name={name!r:<20} from {path}")
    icons, provenance, looked = {}, {}, []
    for agent, cfg in AGENTS.items():
        src = via = None
        for icon_name, (dpath, _name) in desk.items():
            if any(h in icon_name.lower() for h in cfg["hints"]):
                found = find_in_themes(icon_name)
                if found:
                    src, via = found, f"Icon={icon_name} in {dpath}"
                    break
        if src is None:
            src = find_in_install_dirs(agent)
            if src:
                via = f"install-dir scan of {INSTALL_DIRS[agent]}"
        if src is None:
            src = find_bundled(agent)
            if src:
                via = f"bundled tools/icons/{os.path.basename(src)}"
        if src is None:
            if agent in FALLBACKS:
                data, original = fallback_icon(agent)
                icons[agent] = base64.b64encode(data).decode("ascii")
                provenance[agent] = (
                    f"generated {FALLBACKS[agent][0]} monogram (32x32, "
                    f"{len(data)} B) via tools/build_icons.py fallback")
                print(f"  {agent}: {provenance[agent]}")
                continue
            looked.append(
                f"{agent}: looked in {DESKTOP_DIRS}, {ICON_ROOTS}, "
                f"{INSTALL_DIRS.get(agent, 'desktop icons only')} — no logo found")
            continue
        data, original = to_32_png(src)
        icons[agent] = base64.b64encode(data).decode("ascii")
        provenance[agent] = (f"{src} ({original[0]}x{original[1]}, "
                             f"{os.path.getsize(src)} B) -> 32x32 PNG "
                             f"({len(data)} B) via {via}")
        provenance[agent] = provenance[agent].replace(HOME + '/', '~/')
        print(f"  {agent}: {provenance[agent]}")
    for line in looked:
        print("  NOTE:", line)

    lines = [
        '"""Agent logo constants — GENERATED by tools/build_icons.py;',
        "do not edit by hand.",
        "",
        "The dashboard and named desktop icons share these 32x32 PNGs.",
        "",
        "Provenance:",
    ]
    for agent in sorted(provenance):
        lines.append(f"  {agent}: {provenance[agent]}")
    for line in looked:
        lines.append(f"  {line}")
    lines += [
        '"""',
        "",
        "AGENT_ICONS = {",
    ]
    for agent in sorted(icons):
        lines.append(f'    "{agent}": "{icons[agent]}",')
    lines += ["}", ""]
    out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "tl", "icons.py")
    with open(out, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"\nwrote {out} ({os.path.getsize(out)} B, {len(icons)} icons)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

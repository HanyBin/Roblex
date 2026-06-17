#!/usr/bin/env python3
"""
Roblox Trading YouTube Shorts Pipeline
Data: Rolimons /itemapi/itemdetails + Roblox thumbnails API (no Selenium for data).
Selenium kept only for rolimons item-page screenshots if ever needed — not used here.
"""
from __future__ import annotations

import io
import json
import random
import re
import subprocess
import sys
import time
import textwrap
from datetime import datetime
from pathlib import Path
from typing import Optional

import requests
from PIL import Image, ImageDraw, ImageFont, ImageFilter

# ── Config ────────────────────────────────────────────────────────────────────

CONFIG_PATH = Path(__file__).parent / "config.json"

def load_config() -> dict:
    with open(CONFIG_PATH) as f:
        return json.load(f)

CFG = load_config()

OUTPUT_DIR = Path(CFG["output_dir"])
ASSETS_DIR = Path(CFG["assets_dir"])
JOBS_DIR   = Path(CFG["jobs_dir"])

for d in (OUTPUT_DIR, ASSETS_DIR, JOBS_DIR):
    d.mkdir(parents=True, exist_ok=True)

USED_ITEMS_PATH = OUTPUT_DIR / "used_items.txt"


def _load_used_items() -> set[str]:
    """Return lowercase item names already covered in previous videos."""
    if not USED_ITEMS_PATH.exists():
        return set()
    return {line.strip().lower() for line in USED_ITEMS_PATH.read_text().splitlines() if line.strip()}


def _mark_item_used(name: str) -> None:
    """Append item name to used_items.txt (one name per line)."""
    with USED_ITEMS_PATH.open("a") as f:
        f.write(name + "\n")

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.rolimons.com/",
}

# ── Step 1: Data Collection (Rolimons API — no Selenium) ──────────────────────
#
# /itemapi/itemdetails returns all ~2500 limited items as:
#   { "items": { "assetId": [name, acronym, rap, value, value2, ...] } }
#
# "change" = (value − rap) / rap × 100  — the standard Rolimons demand metric.
# Items with biggest absolute change are the top movers.

def fetch_top_movers() -> list[dict]:
    url  = "https://www.rolimons.com/itemapi/itemdetails"
    resp = requests.get(url, headers=_HEADERS, timeout=20)
    resp.raise_for_status()
    raw = resp.json()

    candidates = []
    for asset_id, vals in raw.get("items", {}).items():
        name = vals[0] if vals else ""
        rap  = vals[2] if len(vals) > 2 else -1
        val  = vals[3] if len(vals) > 3 else -1

        if not name or rap <= 0 or val <= 0:
            continue

        change_pct = (val - rap) / rap * 100

        candidates.append({
            "id":       asset_id,
            "name":     name,
            "price":    float(rap),
            "value":    float(val),
            "change":   change_pct,
            "img_url":  "",           # filled later by thumbnail fetch
            "item_url": f"https://www.rolimons.com/item/{asset_id}",
            "timestamp": "",
        })

    # Top 3 by absolute % change; require RAP >= 10_000 to filter junk
    used = _load_used_items()
    candidates = [
        c for c in candidates
        if c["price"] >= 10_000 and c["name"].lower() not in used
    ]
    candidates.sort(key=lambda x: abs(x["change"]), reverse=True)
    return candidates[:3]


def collect_data() -> list[dict]:
    print("[1/5] Collecting data via Rolimons API …")
    items = fetch_top_movers()
    if not items:
        print("  ✗ No items returned.")
        sys.exit(1)

    out_path = JOBS_DIR / f"items_{_today()}.json"
    out_path.write_text(json.dumps(items, indent=2))
    for it in items:
        direction = "▲" if it["change"] > 0 else "▼"
        print(f"  {direction} {it['name']}  {it['change']:+.1f}%  RAP={int(it['price']):,}")
    print(f"  ✓ Saved → {out_path.name}")
    return items


# ── Step 2: Script Generation ─────────────────────────────────────────────────

def generate_script(item: dict) -> str:
    direction = "rose" if item["change"] > 0 else "dropped"
    pct       = abs(item["change"])
    verdict   = _verdict(item["change"])
    hook   = f"{item['name']} just {direction} {pct:.1f}% in value."
    why    = (
        f"Its RAP is {int(item['price']):,} Robux "
        f"with a projected value of {int(item['value']):,}."
    )
    advice = f"{verdict} — here's why."
    return f"{hook} {why} {advice}"


def _verdict(change: float) -> str:
    if change > 20:  return "Buy"
    if change > 0:   return "Hold"
    if change > -20: return "Hold"
    return "Sell"


def generate_scripts(items: list[dict]) -> list[dict]:
    """
    Load user-supplied scripts from custom_scripts_{today}.json.
    Items with no script are skipped with a warning — no auto-generation.
    """
    print("[2/5] Loading scripts …")
    custom_path = JOBS_DIR / f"custom_scripts_{_today()}.json"
    custom: dict[str, str] = {}
    if custom_path.exists():
        custom = json.loads(custom_path.read_text())

    ready = []
    for item in items:
        script = custom.get(item["id"], "").strip()
        if not script:
            print(f"  ⚠ No script for {item['name']} — skipping")
            continue
        slug = _slug(item["name"])
        path = JOBS_DIR / f"script_{slug}_{_today()}.txt"
        path.write_text(script)
        item["script"]      = script
        item["script_path"] = str(path)
        print(f"  ✓ {item['name']}")
        ready.append(item)

    if not ready:
        print("  ✗ No scripts provided. Add scripts in the UI before generating.")
        sys.exit(1)
    return ready


# ── Step 3: Asset Gathering ───────────────────────────────────────────────────

# ── 3a: Item thumbnail (Roblox Thumbnails API) ────────────────────────────────

def fetch_item_thumbnail(item: dict) -> str:
    """
    Download 420×420 PNG from Roblox, wrap in polaroid frame, save as PNG.
    Returns path to the polaroid PNG.
    """
    slug     = _slug(item["name"])
    out_path = JOBS_DIR / f"thumb_{slug}_{_today()}.png"

    asset_id = item["id"]
    api_url  = (
        f"https://thumbnails.roblox.com/v1/assets"
        f"?assetIds={asset_id}&size=420x420&format=Png"
    )
    try:
        r = requests.get(api_url, timeout=15)
        r.raise_for_status()
        data = r.json().get("data", [])
        if not data or data[0].get("state") != "Completed":
            raise ValueError("Thumbnail not ready")
        img_url = data[0]["imageUrl"]
        img_r   = requests.get(img_url, timeout=15)
        img_r.raise_for_status()
        thumb = Image.open(io.BytesIO(img_r.content)).convert("RGBA")
    except Exception as e:
        print(f"    ⚠ Thumbnail fetch failed ({e}) — using placeholder")
        thumb = Image.new("RGBA", (420, 420), (30, 30, 50, 255))

    polaroid = _make_polaroid(thumb)
    polaroid.save(str(out_path), "PNG")
    return str(out_path)


def _make_polaroid(img: Image.Image, border: int = 12, shadow_offset: int = 8) -> Image.Image:
    """Wrap image in a dark rounded card with gold border and soft drop shadow."""
    iw, ih    = img.size
    pad       = border

    total_w = iw + pad * 2 + shadow_offset
    total_h = ih + pad * 2 + shadow_offset
    canvas  = Image.new("RGBA", (total_w, total_h), (0, 0, 0, 0))

    # Shadow
    shadow = Image.new("RGBA", (iw + pad * 2, ih + pad * 2), (0, 0, 0, 160))
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=8))
    canvas.paste(shadow, (shadow_offset, shadow_offset), shadow)

    # Dark card with gold border
    card = Image.new("RGBA", (iw + pad * 2, ih + pad * 2), (0, 0, 0, 0))
    cd   = ImageDraw.Draw(card)
    cd.rounded_rectangle([0, 0, iw + pad*2 - 1, ih + pad*2 - 1],
                         radius=14, fill=(20, 20, 30, 230), outline=(255, 210, 0, 200), width=3)
    card.paste(img.convert("RGBA"), (pad, pad), img.convert("RGBA"))
    canvas.paste(card, (0, 0), card)

    return canvas


# ── 3b: YouTube background clip ──────────────────────────────────────────────

def _iso_dur(iso: str) -> "Optional[int]":
    m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso)
    if not m:
        return None
    h, mn, s = (int(x or 0) for x in m.groups())
    return h * 3600 + mn * 60 + s


def _yt_search_ids(q: str, api_key: str) -> list[tuple[str, str]]:
    """
    Return list of (video_id, title) from YouTube search.
    Filters: Gaming category, HD, short duration, top 10 results.
    """
    resp = requests.get(
        "https://www.googleapis.com/youtube/v3/search",
        params={
            "part":            "snippet",
            "q":               q,
            "type":            "video",          # CHANGED: explicit type=video
            "videoDuration":   "short",
            "videoCategoryId": "20",             # Gaming
            "videoDefinition": "high",           # HD only
            "maxResults":      10,
            "key":             api_key,
        },
        timeout=15,
    )
    resp.raise_for_status()
    return [
        (i["id"]["videoId"], i["snippet"]["title"])
        for i in resp.json().get("items", [])
        if i.get("id", {}).get("videoId")
    ]


def search_youtube(item_name: str) -> list[str]:
    """
    Return ordered list of candidate YouTube URLs to try.
    Only includes results whose title contains 'roblox' (case-insensitive).
    Falls back to generic query if primary yields nothing roblox-confirmed.
    """
    api_key = CFG.get("youtube_data_api_key", "")
    if not api_key or api_key.startswith("YOUR_"):
        print("    ⚠ YouTube API key not set")
        return []

    primary_q  = f"roblox limited item showcase trading {item_name}"
    fallback_q = "roblox trading limited items showcase 2025"

    candidates: list[str] = []

    for query in (primary_q, fallback_q):
        try:
            results = _yt_search_ids(query, api_key)
        except Exception as e:
            print(f"    ⚠ YouTube search error: {e}")
            continue

        # Check up to 5 results; only accept if title contains "roblox"
        MAX_ATTEMPTS = 5
        for vid_id, title in results[:MAX_ATTEMPTS]:
            if "roblox" in title.lower():
                url = f"https://www.youtube.com/watch?v={vid_id}"
                if url not in candidates:
                    candidates.append(url)

        if candidates:
            break   # primary returned roblox-confirmed results — skip fallback

    return candidates


def download_and_trim_clip(video_url: str, out_path: str) -> bool:
    """Download + trim to 18s. Returns True only if output > 500 KB.
    Hard timeout: 90s for yt-dlp, 60s for ffmpeg trim — prevents infinite hang."""
    raw = out_path.replace(".mp4", "_raw.mp4")
    try:
        res = subprocess.run(
            [
                "yt-dlp",
                "-f", "mp4",
                "--no-playlist",
                "--cookies-from-browser", "safari",
                "--socket-timeout", "20",
                "--retries", "2",
                "--fragment-retries", "2",
                "-o", raw,
                video_url,
            ],
            capture_output=True, text=True,
            timeout=90,  # hard kill after 90 seconds
        )
    except subprocess.TimeoutExpired:
        print("    yt-dlp timeout (>90s) — skipping clip")
        Path(raw).unlink(missing_ok=True)
        return False
    if res.returncode != 0 or not Path(raw).exists():
        print(f"    yt-dlp failed: {res.stderr[:200]}")
        return False
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-ss", "0", "-i", raw, "-t", "18",
             "-c:v", "libx264", "-c:a", "aac", out_path],
            capture_output=True,
            timeout=60,  # trim should never take more than 60s
        )
    except subprocess.TimeoutExpired:
        print("    ffmpeg trim timeout — skipping clip")
        Path(raw).unlink(missing_ok=True)
        Path(out_path).unlink(missing_ok=True)
        return False
    Path(raw).unlink(missing_ok=True)
    # Verify file is valid (> 500 KB)
    ok = Path(out_path).exists() and Path(out_path).stat().st_size > 500_000
    if not ok:
        Path(out_path).unlink(missing_ok=True)
    return ok


def gather_assets(items: list[dict]) -> list[dict]:
    print("[3/5] Gathering assets …")

    # Load optional per-item name overrides written by the UI
    names_path = JOBS_DIR / f"custom_item_names_{_today()}.json"
    name_overrides: dict[str, str] = (
        json.loads(names_path.read_text()) if names_path.exists() else {}
    )

    for item in items:
        slug = _slug(item["name"])

        # If user supplied a custom name, replace item["name"] entirely so every
        # downstream step (thumbnail, clip, metadata, title, used_items) uses it.
        override = name_overrides.get(item["id"], "").strip()
        if override:
            print(f"  ✓ Using custom item: {override}  (was: {item['name']})")
            item["name"] = override
        search_name = item["name"]

        print(f"  → Thumbnail for {search_name} …")
        item["thumbnail"] = fetch_item_thumbnail(item)
        print(f"    ✓ {Path(item['thumbnail']).name}")

        # CHANGED: search returns ordered list; try each until one downloads ok
        clip_path  = str(JOBS_DIR / f"clip_{slug}_{_today()}.mp4")
        candidates = search_youtube(search_name)
        item["clip"] = None
        for url in candidates:
            print(f"    Trying clip: {url}")
            if download_and_trim_clip(url, clip_path):
                item["clip"] = clip_path
                print(f"    ✓ Clip ok ({Path(clip_path).stat().st_size // 1024} KB)")
                break
            print(f"    ✗ Skipped (too small or failed)")

        if not item["clip"]:
            print("    ⚠ No valid clip found — will use colour background")
    return items


# ── Step 3c: ElevenLabs Voiceover ────────────────────────────────────────────

def generate_voiceover(script: str, out_path: str) -> bool:
    api_key  = CFG.get("roblox_el_key") or CFG.get("elevenlabs_api_key", "")
    voice_id = CFG.get("elevenlabs_voice_id", "")
    if not api_key or api_key.startswith("YOUR_"):
        print("    ⚠ ElevenLabs key not set")
        return False
    resp = requests.post(
        f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
        json={
            "text": script,
            "model_id": "eleven_multilingual_v2",
            "voice_settings": {
                "stability": 0.18,
                "similarity_boost": 0.85,
                "style": 0.55,
                "use_speaker_boost": True,
            },
        },
        headers={"xi-api-key": api_key, "Content-Type": "application/json"},
        timeout=60,
    )
    if resp.status_code != 200:
        print(f"    ✗ ElevenLabs {resp.status_code}: {resp.text[:200]}")
        return False
    Path(out_path).write_bytes(resp.content)
    return True


# ── Step 4: Video Assembly ────────────────────────────────────────────────────

FONTS_DIR  = ASSETS_DIR / "fonts"
FONTS_DIR.mkdir(parents=True, exist_ok=True)
ANTON_PATH = FONTS_DIR / "Anton-Regular.ttf"


def _ensure_fonts():
    """Download the Anton Google Font if not already present."""
    if ANTON_PATH.exists() and ANTON_PATH.stat().st_size > 10_000:
        return
    url = "https://github.com/google/fonts/raw/main/ofl/anton/Anton-Regular.ttf"
    try:
        r = requests.get(url, timeout=20)
        r.raise_for_status()
        ANTON_PATH.write_bytes(r.content)
        print(f"  ✓ Font downloaded: {ANTON_PATH.name}")
    except Exception as e:
        print(f"  ⚠ Font download failed: {e}")


def _get_font(size: int) -> "Union[ImageFont.FreeTypeFont, ImageFont.ImageFont]":
    _ensure_fonts()
    for path in [
        str(ANTON_PATH),
        "/System/Library/Fonts/Supplemental/Futura.ttc",
        "/System/Library/Fonts/Supplemental/Impact.ttf",
        "/Library/Fonts/SF-Pro-Display-Bold.otf",
        "/System/Library/Fonts/SFNSRounded.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "/System/Library/Fonts/SFNSDisplay.ttf",
        "/Library/Fonts/Arial Bold.ttf",
    ]:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


# ── 4a: Price badge (rounded rect + coloured border) ─────────────────────────

def render_price_badge(
    item: dict,
    canvas_w: int,
    out_path: str,
    y_top: int = 60,
    override_text: str = "",   # if set, display this instead of auto R$ +X%
) -> str:
    """
    Render a pill-shaped badge:
      R$ +211.1%
    • Rounded rectangle, black 80% opacity fill
    • 5px border: #00FF00 (positive) or #FF0000 (negative)   ← CHANGED: was 3px
    • Bold white text centred, base font 120px                ← CHANGED: was 100px
    • Strong drop shadow beneath badge
    • Auto-width = text_w + 80px padding, capped at canvas_w − 40px
    • Shrinks font down to 72px if text would overflow        ← CHANGED: was 60px
    Returns path to a transparent full-canvas PNG (height = y_top + badge_h + shadow).
    """
    change   = item["change"]
    positive = change >= 0
    border_c = (0, 255, 0, 255) if positive else (255, 0, 0, 255)
    sign     = "+" if positive else "-"
    # Use custom price text if provided, otherwise auto-calculated R$ ±X%
    text     = override_text if override_text else f"R$ {sign}{abs(change):.1f}%"

    canvas_h = y_top + 240   # enough room for badge + shadow at any y_top
    MAX_W    = canvas_w - 40
    PAD_X    = 40
    BORDER   = 5              # CHANGED: was 3
    RADIUS   = 26
    SHADOW   = 10             # shadow blur radius (new)

    # Find largest font that fits
    font_size = 120           # CHANGED: was 100
    dummy = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    while font_size >= 72:    # CHANGED: was 60
        font  = _get_font(font_size)
        bbox  = dummy.textbbox((0, 0), text, font=font)
        tw    = bbox[2] - bbox[0]
        if tw + PAD_X * 2 <= MAX_W:
            break
        font_size -= 6

    font    = _get_font(font_size)
    bbox    = dummy.textbbox((0, 0), text, font=font)
    tw      = bbox[2] - bbox[0]
    th      = bbox[3] - bbox[1]
    badge_w = min(tw + PAD_X * 2, MAX_W)
    badge_h = th + 36

    # ── Shadow layer (soft dark ellipse beneath badge) ────────────────────────
    shadow_layer = Image.new("RGBA", (badge_w + SHADOW * 4, badge_h + SHADOW * 4), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow_layer)
    sd.rounded_rectangle(
        [SHADOW * 2, SHADOW * 2, badge_w + SHADOW * 2, badge_h + SHADOW * 2],
        radius=RADIUS, fill=(0, 0, 0, 180),
    )
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=SHADOW))

    # ── Badge layer ───────────────────────────────────────────────────────────
    badge = Image.new("RGBA", (badge_w, badge_h), (0, 0, 0, 0))
    bd    = ImageDraw.Draw(badge)
    bd.rounded_rectangle([0, 0, badge_w - 1, badge_h - 1],
                         radius=RADIUS, fill=(0, 0, 0, 204))
    bd.rounded_rectangle([0, 0, badge_w - 1, badge_h - 1],
                         radius=RADIUS, outline=border_c, width=BORDER)
    tx = (badge_w - tw) // 2
    ty = (badge_h - th) // 2 - bbox[1]
    bd.text((tx, ty), text, font=font, fill=(255, 255, 255, 255))

    # ── Composite onto full-canvas transparent image ──────────────────────────
    canvas = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    bx     = (canvas_w - badge_w) // 2
    # shadow (offset slightly down-right)
    canvas.paste(shadow_layer,
                 (bx - SHADOW * 2 + 4, y_top - SHADOW * 2 + 6),
                 shadow_layer)
    # badge on top
    canvas.paste(badge, (bx, y_top), badge)

    canvas.save(out_path, "PNG")
    return out_path


# ── 4b: Format overlays ──────────────────────────────────────────────────────

def _badge_base(canvas_w: int, canvas_h: int, text: str,
                fill: tuple, border: tuple, font_size: int = 100) -> tuple[Image.Image, int]:
    """Shared pill-badge renderer. Returns (canvas RGBA image, badge_h)."""
    dummy  = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    PAD_X, BORDER, RADIUS, SHADOW = 40, 5, 26, 10
    MAX_W  = canvas_w - 40
    fs     = font_size
    while fs >= 60:
        font = _get_font(fs)
        bbox = dummy.textbbox((0, 0), text, font=font)
        if bbox[2] - bbox[0] + PAD_X * 2 <= MAX_W:
            break
        fs -= 6
    font    = _get_font(fs)
    bbox    = dummy.textbbox((0, 0), text, font=font)
    tw, th  = bbox[2] - bbox[0], bbox[3] - bbox[1]
    bw      = min(tw + PAD_X * 2, MAX_W)
    bh      = th + 36

    shadow_img = Image.new("RGBA", (bw + SHADOW * 4, bh + SHADOW * 4), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow_img)
    sd.rounded_rectangle([SHADOW*2, SHADOW*2, bw+SHADOW*2, bh+SHADOW*2],
                         radius=RADIUS, fill=(0, 0, 0, 180))
    shadow_img = shadow_img.filter(ImageFilter.GaussianBlur(radius=SHADOW))

    badge = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    bd    = ImageDraw.Draw(badge)
    bd.rounded_rectangle([0, 0, bw-1, bh-1], radius=RADIUS, fill=fill)
    bd.rounded_rectangle([0, 0, bw-1, bh-1], radius=RADIUS, outline=border, width=BORDER)
    bd.text(((bw-tw)//2, (bh-th)//2 - bbox[1]), text, font=font, fill=(255, 255, 255, 255))

    canvas = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    bx = (canvas_w - bw) // 2
    canvas.paste(shadow_img, (bx - SHADOW*2 + 4, 60 - SHADOW*2 + 6), shadow_img)
    canvas.paste(badge, (bx, 60), badge)
    return canvas, bh


def render_overlay_top_mover(item: dict, W: int, H: int, out_path: str) -> str:
    """Format 1 — green/red price badge; respects custom_price override."""
    render_price_badge(item, W, out_path, y_top=60,
                       override_text=item.get("custom_price", ""))
    return out_path


def render_overlay_missed_fortune(item: dict, W: int, H: int, out_path: str) -> str:
    """Format 2 — gold scheme + coin watermark."""
    old_price = int(item["price"] - item.get("change_amt", item["price"] * item["change"] / 100))
    text      = f"💰 WAS {int(old_price):,} → NOW {int(item['price']):,}"
    canvas, bh = _badge_base(W, H, text,
                             fill=(139, 105, 20, 220),
                             border=(255, 215, 0, 255))

    # Gold coin watermark: 3 stacked circles in bottom-right
    GOLD = (255, 215, 0, 200)
    draw = ImageDraw.Draw(canvas)
    cx, cy, r = W - 90, H - 90, 38
    for offset in (16, 8, 0):
        draw.ellipse([cx - r, cy - offset - r, cx + r, cy - offset + r],
                     fill=GOLD, outline=(180, 140, 0, 255), width=3)
        draw.ellipse([cx - r + 8, cy - offset - r + 8, cx + r - 8, cy - offset + r - 8],
                     outline=(255, 240, 100, 180), width=2)

    canvas.save(out_path, "PNG")
    return out_path


def render_overlay_item_history(item: dict, W: int, H: int, out_path: str) -> str:
    """Format 3 — blue scheme + price timeline bar at bottom."""
    canvas, _ = _badge_base(W, H, "📈 PRICE HISTORY",
                             fill=(10, 22, 40, 220),
                             border=(74, 144, 226, 255))
    draw = ImageDraw.Draw(canvas)

    # Timeline bar: 80% width, near bottom
    BAR_Y  = H - 160
    BAR_H  = 18
    BAR_X0 = int(W * 0.10)
    BAR_X1 = int(W * 0.90)
    BAR_W  = BAR_X1 - BAR_X0

    # Track background
    draw.rounded_rectangle([BAR_X0, BAR_Y, BAR_X1, BAR_Y + BAR_H],
                            radius=9, fill=(20, 40, 80, 180))
    # Progress fill — use change % (capped 10–100%)
    pct  = min(max(abs(item["change"]) / 200, 0.10), 1.0)
    fill_x = BAR_X0 + int(BAR_W * pct)
    draw.rounded_rectangle([BAR_X0, BAR_Y, fill_x, BAR_Y + BAR_H],
                            radius=9, fill=(74, 144, 226, 230))
    # Dot at right end
    draw.ellipse([fill_x - 10, BAR_Y - 5, fill_x + 10, BAR_Y + BAR_H + 5],
                 fill=(74, 144, 226, 255), outline=(255, 255, 255, 200), width=2)

    # Labels
    font_sm = _get_font(28)
    draw.text((BAR_X0, BAR_Y + BAR_H + 8), "THEN", font=font_sm, fill=(180, 200, 255, 200))
    draw.text((BAR_X1 - 40, BAR_Y + BAR_H + 8), "NOW", font=font_sm, fill=(255, 255, 255, 220))

    canvas.save(out_path, "PNG")
    return out_path


def render_overlay_steal_or_deal(item: dict, W: int, H: int, out_path: str) -> str:
    """Format 4 — split red/green badge + scales icon + verdict."""
    canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw   = ImageDraw.Draw(canvas)

    # ── Split badge ────────────────────────────────────────────────────────────
    BW, BH  = 680, 110
    bx      = (W - BW) // 2
    by      = 60
    RAD     = 26

    # Left half — red "STEAL? ❌"
    draw.rounded_rectangle([bx, by, bx + BW//2 + RAD, by + BH],
                            radius=RAD, fill=(180, 30, 30, 220))
    # Right half — green "DEAL? ✅"
    draw.rounded_rectangle([bx + BW//2 - RAD, by, bx + BW, by + BH],
                            radius=RAD, fill=(30, 140, 60, 220))
    # Shared border
    draw.rounded_rectangle([bx, by, bx + BW, by + BH],
                            radius=RAD, outline=(255, 255, 255, 180), width=3)
    # Divider line
    draw.line([(bx + BW//2, by + 8), (bx + BW//2, by + BH - 8)],
              fill=(255, 255, 255, 120), width=2)

    font_b = _get_font(52)
    # Left text
    tl = "STEAL? ❌"
    bl = draw.textbbox((0, 0), tl, font=font_b)
    draw.text((bx + (BW//2 - (bl[2]-bl[0]))//2,
               by + (BH - (bl[3]-bl[1]))//2 - bl[1]),
              tl, font=font_b, fill=(255, 255, 255, 255))
    # Right text
    tr = "DEAL? ✅"
    br = draw.textbbox((0, 0), tr, font=font_b)
    draw.text((bx + BW//2 + (BW//2 - (br[2]-br[0]))//2,
               by + (BH - (br[3]-br[1]))//2 - br[1]),
              tr, font=font_b, fill=(255, 255, 255, 255))

    # ── Scales/balance icon (top-left) ────────────────────────────────────────
    sx, sy = 52, 60
    GREY   = (220, 220, 220, 200)
    draw.line([(sx, sy + 18), (sx + 70, sy + 18)], fill=GREY, width=4)  # beam
    draw.line([(sx + 35, sy + 18), (sx + 35, sy + 60)], fill=GREY, width=4)  # pole
    draw.arc([sx, sy + 6, sx + 34, sy + 24], 180, 0, fill=GREY, width=3)   # left pan
    draw.arc([sx + 36, sy + 6, sx + 70, sy + 24], 180, 0, fill=GREY, width=3)  # right pan
    draw.ellipse([sx + 28, sy, sx + 42, sy + 14], fill=GREY)              # pivot

    # ── Verdict text ───────────────────────────────────────────────────────────
    verdict     = "DEAL" if item["change"] > 0 else "STEAL"
    verdict_col = (60, 220, 100, 255) if item["change"] > 0 else (220, 60, 60, 255)
    font_v = _get_font(160)
    bv     = draw.textbbox((0, 0), verdict, font=font_v)
    vx     = (W - (bv[2] - bv[0])) // 2
    vy     = H - 400
    for dx, dy in [(-4,0),(4,0),(0,-4),(0,4)]:
        draw.text((vx+dx, vy+dy), verdict, font=font_v, fill=(0, 0, 0, 200))
    draw.text((vx, vy), verdict, font=font_v, fill=verdict_col)

    canvas.save(out_path, "PNG")
    return out_path


# Dispatch table
def render_overlay_then_vs_now(item: dict, W: int, H: int, out_path: str) -> str:
    """
    Format 5 — split pill badge:
    Left half: dark blue, "THEN" label + original price
    Right half: gold,     "NOW"  label + current RAP
    """
    canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw   = ImageDraw.Draw(canvas)

    # Compute original price (before the change)
    rap       = int(item["price"])
    change_pct = item["change"]
    original  = int(rap / (1 + change_pct / 100)) if change_pct != -100 else 0

    BW, BH  = 900, 120
    bx      = (W - BW) // 2
    by      = 60
    RAD     = 26
    BORDER  = 5

    # Left half — dark blue "THEN"
    draw.rounded_rectangle([bx, by, bx + BW // 2 + RAD, by + BH],
                            radius=RAD, fill=(10, 22, 60, 220))
    # Right half — gold "NOW"
    draw.rounded_rectangle([bx + BW // 2 - RAD, by, bx + BW, by + BH],
                            radius=RAD, fill=(120, 85, 10, 220))
    # Shared border
    draw.rounded_rectangle([bx, by, bx + BW, by + BH],
                            radius=RAD, outline=(255, 255, 255, 180), width=BORDER)
    # Divider
    draw.line([(bx + BW // 2, by + 8), (bx + BW // 2, by + BH - 8)],
              fill=(255, 255, 255, 120), width=2)

    font_label = _get_font(30)
    font_price = _get_font(48)

    def _draw_half(label: str, price_str: str, half_bx: int, half_w: int):
        lb = draw.textbbox((0, 0), label, font=font_label)
        pb = draw.textbbox((0, 0), price_str, font=font_price)
        lw, lh = lb[2] - lb[0], lb[3] - lb[1]
        pw, ph = pb[2] - pb[0], pb[3] - pb[1]
        total_h = lh + 4 + ph
        top_y   = by + (BH - total_h) // 2
        draw.text((half_bx + (half_w - lw) // 2, top_y),
                  label, font=font_label, fill=(200, 220, 255, 200))
        draw.text((half_bx + (half_w - pw) // 2, top_y + lh + 4),
                  price_str, font=font_price, fill=(255, 255, 255, 255))

    _draw_half("THEN", f"{original:,} R$", bx, BW // 2)
    _draw_half("NOW",  f"{rap:,} R$",      bx + BW // 2, BW // 2)

    canvas.save(out_path, "PNG")
    return out_path


def render_overlay_roblox_drama(item: dict, W: int, H: int, out_path: str) -> str:
    """
    Format 6 — red/black drama badge:
    Top row: 🔥 DRAMA  (bright red label)
    Bottom row: price change text
    """
    canvas, _ = _badge_base(
        W, H,
        text=f"🔥 DRAMA  R$ {'+' if item['change'] >= 0 else ''}{item['change']:.1f}%",
        fill=(80, 5, 5, 220),
        border=(220, 20, 20, 255),
        font_size=90,
    )
    canvas.save(out_path, "PNG")
    return out_path


_OVERLAY_RENDERERS = {
    "top_mover":      render_overlay_top_mover,
    "missed_fortune": render_overlay_missed_fortune,
    "item_history":   render_overlay_item_history,
    "steal_or_deal":  render_overlay_steal_or_deal,
    "then_vs_now":    render_overlay_then_vs_now,
    "roblox_drama":   render_overlay_roblox_drama,
}


# ── Background music ──────────────────────────────────────────────────────────

MUSIC_DIR = ASSETS_DIR / "music"
MUSIC_DIR.mkdir(parents=True, exist_ok=True)

_MUSIC_TRACKS = [
    ("https://www.chosic.com/wp-content/uploads/2021/02/Reaching-Out(chosic.com).mp3", "music_1.mp3"),
    ("https://www.chosic.com/wp-content/uploads/2022/10/scott-buckley-moonlight(chosic.com).mp3", "music_2.mp3"),
]


def _ensure_music():
    """
    Download the royalty-free background tracks if not already present.
    Downloads directly via HTTP (no yt-dlp / JS runtime needed).
    Skips any track that already exists and is > 50 KB.
    """
    for url, fname in _MUSIC_TRACKS:
        out = MUSIC_DIR / fname
        if out.exists() and out.stat().st_size > 50_000:
            continue
        print(f"  → Downloading music: {fname} …")
        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                              "AppleWebKit/537.36 (KHTML, like Gecko) "
                              "Chrome/120.0.0.0 Safari/537.36",
                "Referer": "https://www.chosic.com/",
            }
            with requests.get(url, stream=True, timeout=30, headers=headers) as r:
                r.raise_for_status()
                with open(out, "wb") as f:
                    for chunk in r.iter_content(chunk_size=8192):
                        if chunk:
                            f.write(chunk)
            if out.exists() and out.stat().st_size > 50_000:
                print(f"    ✓ {fname}  ({out.stat().st_size // 1024} KB)")
            else:
                print(f"    ⚠ Music download failed for {fname}: file too small")
                out.unlink(missing_ok=True)
        except Exception as e:
            print(f"    ⚠ Music download error ({fname}): {e}")
            out.unlink(missing_ok=True)


def _pick_music_track() -> "Optional[Path]":
    """Return a random available music track, or None if the folder is empty."""
    available = [
        MUSIC_DIR / fname
        for _, fname in _MUSIC_TRACKS
        if (MUSIC_DIR / fname).exists() and (MUSIC_DIR / fname).stat().st_size > 50_000
    ]
    return random.choice(available) if available else None


def _add_bg_music(video_path: str, dur: float) -> None:
    """
    Mix a random background music track into video_path at -18 dB (~0.126 linear).
    Music loops for the full video duration via -stream_loop -1.
    Overwrites video_path in-place (uses a temp file then renames).
    Silently skips if no music tracks are available.
    """
    music = _pick_music_track()
    if not music:
        print("    ℹ No music tracks found — skipping music mix")
        return
    tmp = video_path.replace(".mp4", "_bgm.mp4")
    cmd = [
        "ffmpeg", "-y",
        "-i", video_path,
        "-stream_loop", "-1", "-i", str(music),
        "-filter_complex",
        (
            "[0:a]volume=1.0[vo];"
            "[1:a]volume=0.126[mus];"
            "[vo][mus]amix=inputs=2:duration=first:dropout_transition=2[a]"
        ),
        "-map", "0:v",
        "-map", "[a]",
        "-t", str(dur),
        "-c:v", "copy",
        "-c:a", "aac", "-ar", "44100",
        tmp,
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if res.returncode != 0:
            print(f"    ⚠ Music mix error: {res.stderr[:200]}")
            Path(tmp).unlink(missing_ok=True)
            return
        Path(video_path).unlink()
        Path(tmp).rename(video_path)
        print(f"    ✓ Music: {music.name} mixed at -18 dB")
    except subprocess.TimeoutExpired:
        print("    ⚠ Music mix timeout — video kept without music")
        Path(tmp).unlink(missing_ok=True)


# ── Funny Moment format ───────────────────────────────────────────────────────

_AGE_RESTRICT_SIGNALS = (
    "age-restricted", "age restricted", "confirm your age",
    "sign in to confirm your age", "inappropriate for some users",
    "requires authentication", "login required", "private video",
)

_TS_RE = re.compile(r'\b(\d{1,2}):(\d{2})\b')


def _fetch_comment_timestamps(video_id: str, api_key: str) -> "Optional[int]":
    """
    Fetch up to 100 top comments for a YouTube video and find the timestamp
    mentioned most often (weighted by likes+1 so zero-like comments still count).
    Returns the best timestamp as seconds, or None if none found / API unavailable.
    """
    if not api_key or api_key.startswith("YOUR_"):
        return None
    try:
        resp = requests.get(
            "https://www.googleapis.com/youtube/v3/commentThreads",
            params={
                "part":      "snippet",
                "videoId":   video_id,
                "maxResults": 100,
                "order":     "relevance",
                "key":       api_key,
            },
            timeout=10,
        )
        if not resp.ok:
            print(f"    ⚠ Comments API {resp.status_code}: {resp.text[:80]}")
            return None

        ts_score: dict[int, int] = {}
        for item in resp.json().get("items", []):
            snip  = item["snippet"]["topLevelComment"]["snippet"]
            text  = snip.get("textDisplay", "")
            likes = snip.get("likeCount", 0) + 1   # +1 so 0-like still counts
            for m, s in _TS_RE.findall(text):
                secs = int(m) * 60 + int(s)
                if secs < 10:           # skip 0:00-0:09 (intros/outros)
                    continue
                ts_score[secs] = ts_score.get(secs, 0) + likes

        if not ts_score:
            print("    ℹ No timestamps in comments — using random start")
            return None

        best = max(ts_score, key=ts_score.__getitem__)
        print(f"    ✓ Comment timestamp: {best // 60}:{best % 60:02d} "
              f"(score={ts_score[best]}, from {len(ts_score)} unique stamps)")
        return best
    except Exception as e:
        print(f"    ⚠ Comment timestamp error: {e}")
        return None


def _tiktok_download(query: str, out_path: str) -> bool:
    """
    TikTok fallback: try the hashtag page for the query, then #roblox.
    Best-effort — may fail if TikTok requires auth.
    Returns True if a valid clip (>200 KB) was downloaded.
    """
    # Build hashtag: "funny roblox moments" → "funnyrobloxmoments"
    tag_specific = re.sub(r"[^a-z0-9]", "", query.lower())[:25] or "roblox"
    urls_to_try = [
        f"https://www.tiktok.com/tag/{tag_specific}",
        "https://www.tiktok.com/tag/roblox",
        "https://www.tiktok.com/tag/robloxfunny",
    ]
    raw_path = out_path.replace(".mp4", "_raw.mp4")

    for url in urls_to_try:
        print(f"    TikTok: {url}")
        try:
            res = subprocess.run(
                ["yt-dlp",
                 "--no-playlist", "--no-warnings",
                 "--socket-timeout", "20", "--retries", "2",
                 "--max-downloads", "1",
                 "-f", "mp4/best",
                 "-o", raw_path,
                 url],
                capture_output=True, text=True, timeout=120,
            )
            combined = (res.stderr + res.stdout).lower()
            if any(sig in combined for sig in _AGE_RESTRICT_SIGNALS):
                print("    ✗ TikTok: age-restricted")
                Path(raw_path).unlink(missing_ok=True)
                continue
            if Path(raw_path).exists() and Path(raw_path).stat().st_size > 200_000:
                Path(raw_path).rename(out_path)
                print(f"    ✓ TikTok clip: {Path(out_path).stat().st_size // 1024} KB")
                return True
            print(f"    ✗ TikTok failed (rc={res.returncode}): {(res.stderr or '')[:80]}")
        except subprocess.TimeoutExpired:
            print("    ⚠ TikTok timeout")
        except Exception as e:
            print(f"    ⚠ TikTok error: {e}")
        Path(raw_path).unlink(missing_ok=True)

    return False


def _yt_funny_search(query: str) -> list[str]:
    """
    Use yt-dlp --get-id to search YouTube.
    Filters age-restricted content upfront with --match-filter.
    Requests 15 results (ytsearch15) so that after filtering we still
    have enough candidates; caps output at 10 via --max-downloads.
    Returns list of video IDs (may be empty).
    """
    try:
        res = subprocess.run(
            ["yt-dlp",
             "--get-id",
             "--no-playlist",
             "--no-warnings",
             "--socket-timeout", "20",
             "--match-filter", "age_limit < 18",  # skip 18+ upfront
             "--max-downloads", "10",             # cap at 10 IDs
             f"ytsearch15:{query} #shorts",        # request 15 so filtering leaves ≥10
             ],
            capture_output=True, text=True, timeout=45,
        )
        ids = [ln.strip() for ln in res.stdout.strip().splitlines() if ln.strip()]
        if ids:
            print(f"    ✓ Found {len(ids)} suitable results for: {query!r}")
            return ids
        # returncode may be non-zero just because --max-downloads hit; that's fine
        if "ERROR" in res.stderr or (res.returncode != 0 and not ids):
            print(f"    ⚠ yt-dlp search problem (rc={res.returncode}): {res.stderr[:150]}")
        else:
            print(f"    ⚠ No results returned for: {query!r}")
    except subprocess.TimeoutExpired:
        print("    ⚠ yt-dlp search timeout (>45s)")
    except Exception as e:
        print(f"    ⚠ yt-dlp search error: {e}")
    return []


def _download_funny_segment(video_id: str, out_path: str,
                             start_sec: int, dur_sec: int) -> bool:
    """
    Download a specific time segment using yt-dlp --download-sections.
    • Detects age-restriction errors and returns False immediately (don't retry).
    • --extractor-args youtube:skip=dash avoids some sign-in redirects.
    • Hard timeout: 120 seconds.
    Returns True only if output file exists and is > 200 KB.
    """
    end_sec  = start_sec + dur_sec
    def ts(s: int) -> str:
        return f"{s // 60}:{s % 60:02d}"
    section  = f"*{ts(start_sec)}-{ts(end_sec)}"
    url      = f"https://www.youtube.com/watch?v={video_id}"
    raw_path = out_path.replace(".mp4", "_raw.mp4")

    print(f"    Segment {ts(start_sec)}→{ts(end_sec)}  id={video_id}")
    try:
        res = subprocess.run(
            ["yt-dlp", "-f", "18/22/best[ext=mp4]/best",
             "--no-playlist", "--no-warnings",
             "--socket-timeout", "15", "--retries", "3", "--fragment-retries", "3",
             "--extractor-args", "youtube:player_client=android",
             "--download-sections", section,
             "--force-keyframes-at-cuts",
             "-o", raw_path, url],
            capture_output=True, text=True, timeout=90,
        )
        combined = (res.stderr + res.stdout).lower()

        # Detect age-restriction / sign-in wall — skip immediately
        if any(sig in combined for sig in _AGE_RESTRICT_SIGNALS):
            print(f"    ✗ Age-restricted — skipping {video_id}")
            Path(raw_path).unlink(missing_ok=True)
            return False

        if res.returncode != 0 or not Path(raw_path).exists():
            snippet = (res.stderr or res.stdout)[:150].strip()
            print(f"    ✗ Download failed (rc={res.returncode}): {snippet}")
            Path(raw_path).unlink(missing_ok=True)
            return False

        size = Path(raw_path).stat().st_size
        if size < 200_000:
            print(f"    ✗ File too small ({size // 1024} KB) — skipping")
            Path(raw_path).unlink(missing_ok=True)
            return False

        Path(raw_path).rename(out_path)
        return True

    except subprocess.TimeoutExpired:
        print(f"    ⚠ Segment download timeout (>60s) — skipping {video_id}")
        Path(raw_path).unlink(missing_ok=True)
        return False


def _render_funny_caption_png(text: str, cw: int, ch: int, out_path: str):
    """
    Full-frame 1080×1920 PNG: opaque black bg + large centred bold white text.
    Used as the intro card before the funny clip plays.
    """
    img  = Image.new("RGBA", (cw, ch), (0, 0, 0, 255))
    draw = ImageDraw.Draw(img)

    FONT_SIZE = 78
    font      = _get_font(FONT_SIZE)
    LINE_H    = int(FONT_SIZE * 1.35)
    MAX_W     = cw - 140

    # Word-wrap
    words    = text.split()
    lines: list[str] = []
    cur = ""
    for word in words:
        test = (cur + " " + word).strip()
        bw   = draw.textbbox((0, 0), test, font=font)[2]
        if bw > MAX_W and cur:
            lines.append(cur)
            cur = word
        else:
            cur = test
    if cur:
        lines.append(cur)

    total_h = len(lines) * LINE_H
    y = (ch - total_h) // 2

    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        lw   = bbox[2] - bbox[0]
        x    = (cw - lw) // 2
        # Black stroke
        for dx, dy in [(-3, 0), (3, 0), (0, -3), (0, 3),
                        (-2, -2), (2, -2), (-2, 2), (2, 2)]:
            draw.text((x + dx, y + dy), line, font=font, fill=(0, 0, 0, 255))
        # White fill
        draw.text((x, y), line, font=font, fill=(255, 255, 255, 255))
        y += LINE_H

    img.save(out_path, "PNG")


def _render_watermark_png(text: str, canvas_w: int, out_path: str):
    """
    Small semi-transparent watermark PNG.
    Caller positions it at top-right via FFmpeg overlay filter.
    """
    FONT_SIZE = 36
    font      = _get_font(FONT_SIZE)
    dummy     = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    bbox      = dummy.textbbox((0, 0), text, font=font)
    tw, th    = bbox[2] - bbox[0], bbox[3] - bbox[1]
    PAD = 12

    img  = Image.new("RGBA", (tw + PAD * 2, th + PAD * 2), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # Shadow
    for dx, dy in [(-2, 0), (2, 0), (0, -2), (0, 2), (-1, -1), (1, -1), (-1, 1), (1, 1)]:
        draw.text((PAD + dx, PAD + dy), text, font=font, fill=(0, 0, 0, 190))
    # Text
    draw.text((PAD, PAD), text, font=font, fill=(255, 255, 255, 220))
    img.save(out_path, "PNG")


def _render_caption_overlay_png(text: str, cw: int, ch: int, out_path: str) -> None:
    """
    Transparent cw×ch PNG with the caption drawn at the top-center (y=60):
    a rounded semi-transparent dark box behind bold yellow text with a
    black outline — meant to be composited over the video with ffmpeg's
    `overlay` filter (no drawtext/libfreetype needed).
    """
    img  = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    FONT_SIZE = 80
    font      = _get_font(FONT_SIZE)
    LINE_H    = int(FONT_SIZE * 1.35)
    MAX_W     = cw - 140

    # Word-wrap
    words    = text.split()
    lines: list[str] = []
    cur = ""
    for word in words:
        test = (cur + " " + word).strip()
        bw   = draw.textbbox((0, 0), test, font=font)[2]
        if bw > MAX_W and cur:
            lines.append(cur)
            cur = word
        else:
            cur = test
    if cur:
        lines.append(cur)

    BLOCK_Y  = 60
    PAD_X    = 36
    PAD_Y    = 24
    max_lw   = max(draw.textbbox((0, 0), line, font=font)[2] for line in lines)
    block_w  = max_lw + PAD_X * 2
    block_h  = len(lines) * LINE_H + PAD_Y * 2
    block_x  = (cw - block_w) // 2

    # Background rounded rectangle: semi-transparent black with orange border
    draw.rounded_rectangle(
        [block_x, BLOCK_Y, block_x + block_w, BLOCK_Y + block_h],
        radius=24,
        fill=(0, 0, 0, 180),
        outline=(255, 165, 0, 255),
        width=3,
    )

    y = BLOCK_Y + PAD_Y
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        lw   = bbox[2] - bbox[0]
        x    = (cw - lw) // 2
        # Yellow stroke
        for dx, dy in [(-4, 0), (4, 0), (0, -4), (0, 4),
                        (-3, -3), (3, -3), (-3, 3), (3, 3)]:
            draw.text((x + dx, y + dy), line, font=font, fill=(255, 220, 0, 255))
        # White fill
        draw.text((x, y), line, font=font, fill=(255, 255, 255, 255))
        y += LINE_H

    img.save(out_path, "PNG")


def _run_ffmpeg(cmd: list[str], step_name: str, timeout: int = 180) -> bool:
    """Run an ffmpeg command, printing the FULL stderr on failure."""
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, timeout=timeout)
        if res.returncode != 0:
            print(f"    ✗ {step_name} failed (rc={res.returncode}):")
            print(res.stderr)
            return False
        return True
    except subprocess.TimeoutExpired as e:
        print(f"    ⚠ {step_name} timeout (>{timeout}s)")
        if e.stderr:
            print(e.stderr if isinstance(e.stderr, str) else e.stderr.decode(errors="ignore"))
        return False


def _build_funny_final(raw_clip: str, W: int, H: int,
                        caption: str, wm_png: str, out_path: str) -> bool:
    """
    Build the final Funny Moment video in three passes (more robust than a
    single complex filtergraph — easier to debug, and isolates audio issues
    from video issues):

    Pass 1 — video: scale/crop to 1080x1920 + watermark overlay + caption
             drawtext (emoji stripped, special chars escaped) → temp_v.mp4
    Pass 2 — audio: game audio + intro TTS (first 2-3s, via adelay=0) +
             background music (amix at -10dB) if a music track is available,
             otherwise just copy/encode the original clip's audio → temp_a.aac
    Pass 3 — merge temp_v + temp_a → out_path

    Returns True on success (output exists and is > 500 KB).
    """
    # Strip emoji / non-ASCII for the overlay caption too — keeps things tidy
    cap_text = re.sub(r'[^\x00-\x7F]+', '', caption).strip()
    music = _pick_music_track()

    out_p    = Path(out_path)
    temp_v   = out_p.with_name(out_p.stem + "_temp_v.mp4")
    temp_a   = out_p.with_name(out_p.stem + "_temp_a.aac")
    cap_png  = out_p.with_name(out_p.stem + "_caption.png")
    tts_path = out_p.with_name(out_p.stem + "_intro_vo.mp3")

    # Short intro voiceover of the caption (first 2-3 seconds of the video)
    has_tts = generate_voiceover(cap_text, str(tts_path)) if cap_text else False
    if has_tts and not tts_path.exists():
        has_tts = False

    # ── Pass 1: video (scale/crop + watermark + caption overlay PNG) ──────
    # ffmpeg here has no libfreetype/drawtext — render the caption with
    # Pillow instead and composite it via the overlay filter.
    _render_caption_overlay_png(cap_text, W, H, str(cap_png))

    video_filter = (
        # Фон: масштаб с запасом на 1080x1920, размытие
        f"[0:v]scale=1080:1920:force_original_aspect_ratio=increase,"
        f"crop=1080:1920,setsar=1,gblur=sigma=25[bg];"

        # Основной клип: вписать в ширину 1080, высота по пропорции
        f"[0:v]scale=1080:-2:flags=lanczos,setsar=1[fg];"

        # Наложить клип по центру на размытый фон
        f"[bg][fg]overlay=x=0:y=(H-h)/2[v_base];"

        # Caption PNG поверх
        f"[v_base][1:v]overlay=0:0[v_cap];"

        # Watermark
        f"[2:v]scale=-1:-1[wm];"
        f"[v_cap][wm]overlay=W-w-20:20[vt]"
    )
    cmd1 = [
        "ffmpeg", "-y",
        "-i", raw_clip,
        "-loop", "1", "-i", str(cap_png),
        "-loop", "1", "-i", wm_png,
        "-filter_complex", video_filter,
        "-map", "[vt]", "-an",
        "-c:v", "libx264", "-preset", "slow", "-crf", "18",
        "-t", "30",
        str(temp_v),
    ]
    ok1 = _run_ffmpeg(cmd1, "Pass 1 (video)", timeout=60)
    cap_png.unlink(missing_ok=True)
    if not ok1:
        return False

    # ── Pass 2: audio (game audio [+ intro TTS] [+ music]) ─────────────────
    audio_inputs  = ["-i", raw_clip]
    audio_streams = ["[0:a]volume=1.0[game_audio]"]
    mix_labels    = ["[game_audio]"]
    next_idx      = 1

    if has_tts:
        audio_inputs += ["-i", str(tts_path)]
        # Delay the intro VO by 0ms (plays from the start) and pad with silence
        audio_streams.append(f"[{next_idx}:a]adelay=0|0,volume=1.4[intro_vo]")
        mix_labels.append("[intro_vo]")
        next_idx += 1

    if music:
        audio_inputs += ["-stream_loop", "-1", "-i", str(music)]
        audio_streams.append(f"[{next_idx}:a]volume=0.30[music]")
        mix_labels.append("[music]")
        next_idx += 1

    if len(mix_labels) > 1:
        audio_streams.append(
            "".join(mix_labels)
            + f"amix=inputs={len(mix_labels)}:duration=first:dropout_transition=2[a]"
        )
        audio_map = "[a]"
    else:
        audio_map = "0:a"

    if len(audio_inputs) > 2:  # more than just raw_clip → need filter_complex
        cmd2 = (
            ["ffmpeg", "-y"] + audio_inputs +
            ["-filter_complex", ";".join(audio_streams),
             "-map", audio_map,
             "-c:a", "aac", "-ar", "44100",
             "-shortest", "-t", "30",
             str(temp_a)]
        )
        if not _run_ffmpeg(cmd2, "Pass 2 (audio + music/intro)", timeout=60):
            return False
    else:
        print("    ℹ No music/intro audio available — using original clip audio only")
        cmd2 = [
            "ffmpeg", "-y",
            "-i", raw_clip,
            "-map", "0:a",
            "-c:a", "aac", "-ar", "44100",
            "-shortest", "-t", "30",
            str(temp_a),
        ]
        if not _run_ffmpeg(cmd2, "Pass 2 (audio copy)", timeout=60):
            return False

    tts_path.unlink(missing_ok=True)

    # ── Pass 3: merge video + audio ────────────────────────────────────────
    cmd3 = [
        "ffmpeg", "-y",
        "-i", str(temp_v),
        "-i", str(temp_a),
        "-map", "0:v", "-map", "1:a",
        "-c:v", "copy", "-c:a", "copy",
        "-shortest", "-t", "30",
        out_path,
    ]
    ok = _run_ffmpeg(cmd3, "Pass 3 (merge)", timeout=60)

    temp_v.unlink(missing_ok=True)
    temp_a.unlink(missing_ok=True)

    if not ok:
        return False

    if out_p.exists() and out_p.stat().st_size > 500_000:
        return True
    print("    ✗ Output file missing or too small")
    return False


def generate_funny_moment_video(
    caption:       str,
    search_query:  str = "funny roblox moments",
) -> "Optional[str]":
    """
    Full pipeline for the 😂 Funny Moment format:
    1. yt-dlp search → pick random video from top 10
    2. Comment-timestamp detection → download a 20-35s segment (format 18 / worst mp4)
    3. Single-pass FFmpeg: vertical crop, caption text from frame 1, original
       game audio kept, background music mixed in at -20dB, watermark overlay.
    No separate intro clip, no TTS, no concat — straight to final MP4.
    """
    slug  = _slug(caption)[:24] or "funny"
    today = _today()
    out_path = OUTPUT_DIR / f"funny_{slug}_{today}.mp4"
    W, H = 1080, 1920

    _ensure_music()
    _ensure_fonts()

    print(f"\n[Funny Moment] {caption[:70]}")
    print(f"  Query: {search_query!r}")

    raw_clip   = str(JOBS_DIR / f"funny_raw_{slug}_{today}.mp4")
    dur_sec    = random.randint(22, 30)
    downloaded = False
    api_key    = CFG.get("youtube_data_api_key", "")

    # 1. YouTube search
    print("  → Searching YouTube …")
    video_ids = _yt_funny_search(search_query)

    if video_ids:
        print(f"    Candidates: {len(video_ids)}")
        shuffled = video_ids[:]
        random.shuffle(shuffled)

        for attempt, vid_id in enumerate(shuffled, 1):
            print(f"    Attempt {attempt}/{len(shuffled)}: {vid_id}")

            # Comment-timestamp detection: find the most-discussed moment
            print("    Fetching comment timestamps …")
            ts_sec    = _fetch_comment_timestamps(vid_id, api_key)
            start_sec = ts_sec if ts_sec is not None else random.randint(5, 45)

            if _download_funny_segment(vid_id, raw_clip, start_sec, dur_sec):
                downloaded = True
                break

    # 2. TikTok fallback if YouTube had nothing or all attempts failed
    if not downloaded:
        if video_ids:
            print("  → YouTube: all attempts failed — trying TikTok …")
        else:
            print("  → No YouTube results — trying TikTok …")
        downloaded = _tiktok_download(search_query, raw_clip)

    if not downloaded:
        print("  ✗ No suitable videos found — try a different search query")
        return None

    # 3. Watermark PNG
    wm_png = str(JOBS_DIR / f"funny_wm_{slug}_{today}.png")
    _render_watermark_png("NoobHighlights", W, wm_png)
    print("    ✓ Watermark PNG rendered")

    # 4. Single-pass build: crop, caption, original audio + music, watermark
    print("  → Building final video …")
    if not _build_funny_final(raw_clip, W, H, caption, wm_png, str(out_path)):
        print("  ✗ Final video build failed")
        return None

    print(f"  ✓ Funny Moment ready: {out_path.name}  "
          f"({out_path.stat().st_size // 1024} KB)")
    return str(out_path)

# ── 4c: Subtitles (script only — no video metadata) ──────────────────────────

def build_subtitle_pngs(
    script: str, canvas_w: int, canvas_h: int, job_dir: Path, slug: str,
    audio_dur: float = 0.0,
) -> list[dict]:
    """
    Split script into sentences, distribute evenly across audio_dur.
    Each PNG shows for exactly its time window — no overlap, no drift.
    Falls back to 2 s/sentence when audio_dur is unknown.
    """
    # Split on sentence boundaries; keep non-empty sentences
    raw = re.split(r'(?<=[.!?])\s+', script.strip())
    sentences = [s.strip() for s in raw if s.strip()]
    if not sentences:
        sentences = [script.strip()]

    n   = len(sentences)
    dur = audio_dur if audio_dur > 1.0 else n * 2.0
    slot = dur / n          # seconds per sentence

    entries = []
    for i, text in enumerate(sentences):
        out_path = str(job_dir / f"sub_{slug}_{i:02d}.png")
        _render_subtitle_png(text, canvas_w, canvas_h, out_path)
        start = round(i * slot, 3)
        end   = round(start + slot, 3)
        entries.append({"path": out_path, "start": start, "end": end})
    return entries


def _render_subtitle_png(text: str, cw: int, ch: int, out_path: str) -> None:
    """
    Render one subtitle card:
    • 56 px bold white text, 2 px black stroke
    • Black rounded-rect background, 85% opacity
    • Auto-width (max 90% of frame), fixed 80 px from bottom
    """
    FONT_SIZE = 62
    PAD_X, PAD_Y = 32, 20
    RADIUS       = 18
    BOTTOM_MARGIN = 220
    MAX_W        = int(cw * 0.90)

    font  = _get_font(FONT_SIZE)
    dummy = ImageDraw.Draw(Image.new("RGBA", (1, 1)))

    # Wrap to fit MAX_W
    lines = textwrap.wrap(text, width=32) or [text]
    # Tighten wrap until all lines fit MAX_W
    for width in range(32, 8, -2):
        lines = textwrap.wrap(text, width=width) or [text]
        if all((dummy.textbbox((0,0), l, font=font)[2]) <= MAX_W - PAD_X*2 for l in lines):
            break

    line_h  = FONT_SIZE + 10
    text_h  = line_h * len(lines)
    max_lw  = max(dummy.textbbox((0,0), l, font=font)[2] for l in lines)
    box_w   = min(max_lw + PAD_X * 2, MAX_W)
    box_h   = text_h + PAD_Y * 2

    # Draw background pill
    pill = Image.new("RGBA", (box_w, box_h), (0, 0, 0, 0))
    pd   = ImageDraw.Draw(pill)
    pd.rounded_rectangle([0, 0, box_w-1, box_h-1],
                         radius=RADIUS, fill=(10, 10, 10, 230))
    # Yellow accent bar at top of pill
    pd.rounded_rectangle([0, 0, box_w-1, 5],
                         radius=RADIUS, fill=(255, 210, 0, 255))

    # Draw each text line with strong stroke then white fill
    y = PAD_Y + 4
    for line in lines:
        bbox = dummy.textbbox((0, 0), line, font=font)
        tw   = bbox[2] - bbox[0]
        x    = (box_w - tw) // 2
        for dx, dy in [(-3,0),(3,0),(0,-3),(0,3),(-2,-2),(2,-2),(-2,2),(2,2)]:
            pd.text((x+dx, y+dy), line, font=font, fill=(0, 0, 0, 255))
        pd.text((x, y), line, font=font, fill=(255, 255, 255, 255))
        y += line_h

    # Composite pill centred horizontally, fixed 80 px from bottom
    img  = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    px   = (cw - box_w) // 2
    py   = ch - BOTTOM_MARGIN - box_h
    img.paste(pill, (px, py), pill)
    img.save(out_path, "PNG")


# ── 4c: Main video assembly ───────────────────────────────────────────────────

def assemble_video(item: dict) -> str:
    _ensure_music()
    slug        = _slug(item["name"])
    output_path = OUTPUT_DIR / f"{slug}_{_today()}.mp4"
    vo_path     = str(JOBS_DIR / f"vo_{slug}_{_today()}.mp3")
    thumbnail   = item["thumbnail"]
    clip        = item.get("clip")
    script      = item["script"]

    W, H = 1080, 1920

    print(f"  → Voiceover for {item['name']} …")
    has_vo = generate_voiceover(script, vo_path)

    # CHANGED: video duration = audio duration (not fixed 30s)
    DUR = _audio_duration(vo_path) if has_vo and Path(vo_path).exists() else 30.0
    print(f"    ℹ Video duration: {DUR:.1f}s")

    # Format overlay PNG (dispatched by item["format"])
    fmt          = item.get("format", "top_mover")
    custom_price = item.get("custom_price", "").strip()
    overlay_png  = str(JOBS_DIR / f"overlay_{fmt}_{slug}_{_today()}.png")
    renderer     = _OVERLAY_RENDERERS.get(fmt, render_overlay_top_mover)
    renderer(item, W, H, overlay_png)

    # Subtitle PNGs — timed to exact audio duration
    sub_entries = build_subtitle_pngs(script, W, H, JOBS_DIR, f"{slug}_{_today()}", DUR)

    # ── FFmpeg input index map ────────────────────────────────────────────────
    # 0   : background (clip loop or colour)
    # 1   : item thumbnail (polaroid PNG)
    # 2   : format overlay PNG (full-canvas)
    # 3…N : subtitle PNGs
    # N+1 : audio

    if clip and Path(clip).exists():
        bg_args = ["-stream_loop", "-1", "-t", str(DUR), "-i", clip]
    else:
        bg_args = ["-f", "lavfi", "-t", str(DUR),
                   "-i", f"color=c=0x1a1a2e:s={W}x{H}:r=30"]

    audio_args = (["-i", vo_path] if has_vo and Path(vo_path).exists()
                  else ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"])
    audio_idx  = 3 + len(sub_entries)

    sub_args = []
    for e in sub_entries:
        sub_args += ["-i", e["path"]]

    all_inputs = bg_args + ["-i", thumbnail, "-i", overlay_png] + sub_args + audio_args

    # ── Filter graph ──────────────────────────────────────────────────────────
    fc = []

    # BG: scale to canvas, dim to 30%; Item History gets an additional blue tint
    bg_filter = (
        f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,"
        f"crop={W}:{H},setsar=1,colorchannelmixer=aa=0.30"
    )
    if fmt == "item_history":
        bg_filter += ",colorbalance=bs=0.3"   # push shadows towards blue
    bg_filter += "[bg]"
    fc.append(bg_filter)

    # Thumbnail: 55% of frame width; centred at 45% of frame height
    THUMB_W  = int(W * 0.55)
    THUMB_CY = int(H * 0.45)
    fc.append(f"[1:v]scale={THUMB_W}:-1:flags=lanczos,format=yuva420p[thumb]")
    fc.append(f"[bg][thumb]overlay=x=(W-w)/2:y={THUMB_CY}-h/2[v0]")

    # Overlay format PNG (full-canvas, transparent — carries badge/watermark/etc.)
    fc.append("[v0][2:v]overlay=0:0[v1]")

    # Subtitle overlays (timed)
    cur = "v1"
    for i, e in enumerate(sub_entries):
        nxt = f"v{i+2}"
        fc.append(
            f"[{cur}][{3+i}:v]overlay=0:0"
            f":enable='between(t,{e['start']},{e['end']})'[{nxt}]"
        )
        cur = nxt
    fc.append(f"[{cur}]copy[out]")

    cmd = all_inputs + [
        "-filter_complex", ";".join(fc),
        "-map", "[out]",
        "-map", f"{audio_idx}:a",
        "-t", str(DUR),
        "-c:v", "libx264", "-preset", "fast", "-crf", "23",
        "-c:a", "aac", "-ar", "44100",
        "-pix_fmt", "yuv420p",
        "-r", "30",
        "-y", str(output_path),
    ]

    print(f"  → Assembling {output_path.name} …")
    res = subprocess.run(["ffmpeg"] + cmd, capture_output=True, text=True)
    if res.returncode != 0:
        print(f"    ✗ FFmpeg:\n{res.stderr[-1200:]}")
        return ""
    print(f"    ✓ Saved → {output_path}")

    # Mix background music at -18 dB
    print("  → Mixing background music …")
    _add_bg_music(str(output_path), DUR)

    return str(output_path)


# ── Millionaire format ────────────────────────────────────────────────────────

# ── player data ───────────────────────────────────────────────────────────────

def fetch_roblox_userid(player_name: str) -> "Optional[str]":
    """Look up Roblox user ID by exact username."""
    try:
        r = requests.post(
            "https://users.roblox.com/v1/usernames/users",
            json={"usernames": [player_name], "excludeBannedUsers": False},
            timeout=10,
        )
        print(f"    ℹ Roblox user lookup HTTP {r.status_code}")
        if r.ok:
            data = r.json().get("data", [])
            if data:
                uid = str(data[0]["id"])
                print(f"    ✓ Found '{data[0].get('name')}' → uid={uid}")
                return uid
            else:
                print(f"    ⚠ No user found for '{player_name}' — check spelling")
                print(f"      (Roblox usernames are case-sensitive; raw response: {r.text[:200]})")
        else:
            print(f"    ⚠ Roblox API error {r.status_code}: {r.text[:200]}")
    except Exception as e:
        print(f"    ⚠ fetch_roblox_userid exception: {e}")
    return None


def fetch_player_avatar_url(user_id: str) -> "Optional[str]":
    """Return 720×720 avatar thumbnail URL for a Roblox user."""
    try:
        r = requests.get(
            "https://thumbnails.roblox.com/v1/users/avatar"
            f"?userIds={user_id}&size=720x720&format=Png",
            timeout=10,
        )
        if r.ok:
            data = r.json().get("data", [])
            if data and data[0].get("state") == "Completed":
                return data[0]["imageUrl"]
    except Exception:
        pass
    return None


def _fetch_items_by_name(item_names: list) -> list[Image.Image]:
    """
    Search Roblox catalog by name and return thumbnail images.
    Tries category=3 (Accessories/Hats) first, then no-category fallback.
    Picks the result whose name most closely matches the input.
    """
    imgs = []
    for i, name in enumerate(item_names[:3]):
        if i > 0:
            time.sleep(8)      # Roblox catalog API allows ~1 burst per 5-8s window
        aid = _resolve_catalog_id(name)
        if not aid:
            print(f"    ⚠ No catalog match for '{name}'")
            continue
        try:
            api = (f"https://thumbnails.roblox.com/v1/assets"
                   f"?assetIds={aid}&size=420x420&format=Png")
            ir = requests.get(api, timeout=10)
            if ir.ok:
                d = ir.json().get("data", [])
                if d and d[0].get("state") == "Completed":
                    img_r = requests.get(d[0]["imageUrl"], timeout=10)
                    if img_r.ok:
                        imgs.append(Image.open(io.BytesIO(img_r.content)).convert("RGBA"))
        except Exception as e:
            print(f"    ⚠ Thumbnail fetch failed for '{name}': {e}")
    return imgs


def _get_asset_name(aid: str) -> str:
    """Fetch a single asset's display name from economy.roblox.com."""
    try:
        r = requests.get(
            f"https://economy.roblox.com/v2/assets/{aid}/details",
            timeout=8,
        )
        if r.ok:
            return r.json().get("Name", "")
    except Exception:
        pass
    return ""


def _resolve_catalog_id(name: str) -> "Optional[str]":
    """
    Return the Roblox asset ID that best matches `name`.
    Search order:
      1. category=3  (Accessories/Hats, no sales filter — broader results)
      2. no filters  (all categories fallback)
    Fetches item names lazily one-by-one — stops as soon as a substring match
    is found, minimising economy API calls and avoiding rate limits.
    Retries once on 429 with a 4-second wait per search pass.
    """
    name_lower = name.lower()
    search_passes = [
        {"keyword": name, "limit": 10, "category": 3},
        {"keyword": name, "limit": 10},
    ]
    for params in search_passes:
        for attempt in range(2):
            try:
                r = requests.get(
                    "https://catalog.roblox.com/v1/search/items",
                    params=params, timeout=10,
                )
                if r.status_code == 429:
                    if attempt == 0:
                        time.sleep(7)
                        continue
                    break
                if not r.ok:
                    break
                results = r.json().get("data", [])
                if not results:
                    break

                first_id, first_name = None, ""
                for item in results:
                    iid   = str(item["id"])
                    time.sleep(0.8)        # brief pause before each economy API call
                    iname = _get_asset_name(iid)
                    print(f"    catalog hit: '{iname or iid}'")

                    if first_id is None:
                        first_id, first_name = iid, iname

                    # Substring match — return immediately, no more API calls
                    if iname and (name_lower in iname.lower() or
                                  iname.lower() in name_lower):
                        print(f"    ✓ Matched '{name}' → '{iname}'")
                        return iid

                # No substring match found — use first result
                if first_id:
                    print(f"    ~ No exact match for '{name}' — using first: '{first_name}'")
                    return first_id

            except Exception as e:
                print(f"    ⚠ Catalog search error for '{name}': {e}")
                break
    return None


def _search_player_items_from_web_by_id(user_id: str) -> list[str]:
    """
    Fallback: search DuckDuckGo for the player's username, extract Roblox item names
    from snippets, then resolve them to asset IDs via Roblox catalog search.
    """
    try:
        # First get username from user_id
        r = requests.get(f"https://users.roblox.com/v1/users/{user_id}", timeout=10)
        username = r.json().get("name", "") if r.ok else ""
        if not username:
            return []

        print(f"    → Web search for {username} roblox items …")
        query = f"{username} roblox limited items inventory worth"
        ddg = requests.get(
            "https://html.duckduckgo.com/html/",
            params={"q": query},
            headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"},
            timeout=15,
        )
        if not ddg.ok:
            return []

        # Extract text snippets from results
        snippets = re.findall(r'result__snippet[^>]*>([^<]{20,300})', ddg.text)
        full_text = " ".join(snippets)

        # Search Roblox catalog for any item-like phrases found in text
        # Common patterns: capitalized multi-word names like "Dominus Aureus", "Korblox"
        candidates = re.findall(r'\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,4})\b', full_text)
        # Filter to likely Roblox item names (2-5 words, no common English phrases)
        stopwords = {"The Player", "This Item", "Roblox Studio", "Some Items", "These Items",
                     "All Rights", "New York", "United States"}
        candidates = [c for c in candidates if c not in stopwords and len(c) > 6]
        # Deduplicate, keep order
        seen = set()
        unique = [c for c in candidates if not (c in seen or seen.add(c))]

        asset_ids = []
        for name in unique[:10]:
            try:
                cr = requests.get(
                    "https://catalog.roblox.com/v1/search/items",
                    params={"keyword": name, "category": "Accessories", "limit": 3},
                    headers=_HEADERS, timeout=10,
                )
                if cr.ok:
                    for item in cr.json().get("data", []):
                        aid = str(item.get("id", ""))
                        if aid and aid not in asset_ids:
                            asset_ids.append(aid)
                if len(asset_ids) >= 9:
                    break
            except Exception:
                continue

        print(f"    ✓ Found {len(asset_ids)} items via web search")
        return asset_ids
    except Exception as e:
        print(f"    ⚠ Web search fallback failed: {e}")
        return []


def fetch_player_rolimons_item_thumbs(user_id: str) -> list[Image.Image]:
    """
    Fetch random limited items from player's Roblox inventory directly.
    Uses Roblox Inventory API — no Rolimons dependency.
    """
    import random
    try:
        # Fetch collectibles (limiteds) from Roblox inventory API
        asset_ids = []
        cursor = ""
        for _ in range(3):  # max 3 pages = up to 300 items
            url = (f"https://inventory.roblox.com/v1/users/{user_id}/assets/collectibles"
                   f"?sortOrder=Asc&limit=100"
                   + (f"&cursor={cursor}" if cursor else ""))
            r = requests.get(url, headers=_HEADERS, timeout=15)
            if not r.ok:
                break
            data = r.json()
            for item in data.get("data", []):
                aid = item.get("assetId")
                if aid:
                    asset_ids.append(str(aid))
            cursor = data.get("nextPageCursor") or ""
            if not cursor:
                break

        if not asset_ids:
            print(f"    ⚠ Inventory empty/private — searching web for {user_id} items …")
            asset_ids = _search_player_items_from_web_by_id(user_id)

        if not asset_ids:
            return []

        # Pick 3 random items from the pool
        random.shuffle(asset_ids)
        chosen = asset_ids[:3]

        imgs = []
        for aid in chosen:
            api = (f"https://thumbnails.roblox.com/v1/assets"
                   f"?assetIds={aid}&size=420x420&format=Png")
            ir = requests.get(api, timeout=10)
            if ir.ok:
                d = ir.json().get("data", [])
                if d and d[0].get("state") == "Completed":
                    img_r = requests.get(d[0]["imageUrl"], timeout=10)
                    if img_r.ok:
                        imgs.append(Image.open(io.BytesIO(img_r.content)).convert("RGBA"))
        return imgs
    except Exception:
        return []


def _download_pil(url: str) -> "Optional[Image.Image]":
    try:
        r = requests.get(url, timeout=15)
        if r.ok:
            return Image.open(io.BytesIO(r.content)).convert("RGBA")
    except Exception:
        pass
    return None


# ── animation helpers ─────────────────────────────────────────────────────────

def _bounce_ease(t: float) -> float:
    """t 0→1 gives scale 0→1.2→1.0 (overshoot + settle)."""
    t = max(0.0, min(1.0, t))
    if t < 0.6: return t / 0.6 * 1.2
    return 1.2 - (t - 0.6) / 0.4 * 0.2


def _ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1 - (1 - t) ** 3


def _render_gold_badge_pil(text: str, canvas_w: int) -> Image.Image:
    """Gold pill badge as a standalone RGBA PIL image (not full-canvas)."""
    PAD_X, PAD_Y = 40, 18
    BORDER, RADIUS, SHADOW = 5, 26, 10
    MAX_W = canvas_w - 40
    fs = 100
    dummy = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    while fs >= 60:
        font = _get_font(fs)
        bbox = dummy.textbbox((0, 0), text, font=font)
        if bbox[2] - bbox[0] + PAD_X * 2 <= MAX_W:
            break
        fs -= 6
    font    = _get_font(fs)
    bbox    = dummy.textbbox((0, 0), text, font=font)
    tw, th  = bbox[2] - bbox[0], bbox[3] - bbox[1]
    bw      = min(tw + PAD_X * 2, MAX_W)
    bh      = th + PAD_Y * 2

    shadow_img = Image.new("RGBA", (bw + SHADOW * 4, bh + SHADOW * 4), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow_img)
    sd.rounded_rectangle([SHADOW*2, SHADOW*2, bw+SHADOW*2, bh+SHADOW*2],
                         radius=RADIUS, fill=(0, 0, 0, 180))
    shadow_img = shadow_img.filter(ImageFilter.GaussianBlur(radius=SHADOW))

    badge = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    bd    = ImageDraw.Draw(badge)
    bd.rounded_rectangle([0, 0, bw-1, bh-1], radius=RADIUS, fill=(139, 105, 20, 220))
    bd.rounded_rectangle([0, 0, bw-1, bh-1], radius=RADIUS,
                         outline=(255, 215, 0, 255), width=BORDER)
    bd.text(((bw-tw)//2, (bh-th)//2 - bbox[1]), text, font=font,
            fill=(255, 255, 255, 255))

    out = Image.new("RGBA", (bw + SHADOW*4, bh + SHADOW*4), (0, 0, 0, 0))
    out.paste(shadow_img, (0, 0), shadow_img)
    out.paste(badge, (SHADOW*2, SHADOW*2), badge)
    return out


def _make_gradient_bg(w: int, h: int, out_path: str) -> str:
    """
    Generate a dark navy→purple→near-black vertical gradient PNG
    with a radial vignette for use as fallback background.
    Replaces solid black when yt-dlp clip download fails.
    """
    # Multi-stop vertical gradient
    stops = [
        (0.00, (8,  5, 30)),   # top: deep navy-blue
        (0.35, (15, 7, 40)),   # upper-mid: dark purple
        (0.65, (9,  5, 25)),   # lower-mid: dark indigo
        (1.00, (4,  3, 14)),   # bottom: near-black
    ]
    img  = Image.new("RGB", (w, h))
    draw = ImageDraw.Draw(img)
    for y in range(h):
        t = y / max(h - 1, 1)
        # find the two stops surrounding t
        s = 0
        for i in range(len(stops) - 1):
            if t <= stops[i + 1][0]:
                s = i
                break
        t0, c0 = stops[s]
        t1, c1 = stops[s + 1]
        seg = (t - t0) / max(t1 - t0, 1e-6)
        c = tuple(int(c0[j] + (c1[j] - c0[j]) * seg) for j in range(3))
        draw.line([(0, y), (w - 1, y)], fill=c)

    # Radial vignette — darken the four edges with a subtle black overlay
    vignette = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    vdraw    = ImageDraw.Draw(vignette)
    cx, cy   = w / 2, h / 2
    steps    = 80
    for i in range(steps, 0, -1):
        frac  = i / steps              # 1 = outermost, 0 = center
        alpha = int(140 * frac ** 2)   # quadratic falloff, max ~140/255
        rw    = int(cx * (1 + frac * 0.6))
        rh    = int(cy * (1 + frac * 0.55))
        x0    = max(0, cx - rw)
        y0    = max(0, cy - rh)
        x1    = min(w, cx + rw)
        y1    = min(h, cy + rh)
        vdraw.ellipse([x0, y0, x1, y1], fill=(0, 0, 0, alpha))
    img = img.convert("RGBA")
    img.paste(Image.new("RGBA", (w, h), (0, 0, 0, 0)), mask=None)
    img = Image.alpha_composite(img, vignette).convert("RGB")
    img.save(out_path, optimize=True)
    return out_path


def render_millionaire_frames(
    avatar:      Image.Image,
    item_imgs:   list[Image.Image],
    W: int, H: int,
    dur: float,
    badge:       Image.Image,
    out_dir:     Path,
    player_name: str = "",
) -> int:
    """
    Render transparent RGBA overlay frames at 30 fps.
    Returns frame count written to out_dir/mill_NNNNN.png.
    """
    FPS          = 30
    total_frames = max(1, int(dur * FPS))
    AVATAR_W     = int(W * 0.68)
    AVATAR_CY    = int(H * 0.45)
    AVATAR_DUR   = 0.7
    BADGE_DUR    = 0.5
    ITEM_W       = 220
    ITEM_DUR     = 0.55
    # Item appear times spaced across audio duration
    item_t0 = [max(2.0, dur * 0.30),
               max(5.0, dur * 0.55),
               max(8.0, dur * 0.75)]

    # Pre-scale avatar
    aw = AVATAR_W
    ah = int(avatar.height * aw / avatar.width)
    avatar_full = avatar.resize((aw, ah), Image.LANCZOS)

    # Pre-scale items + polaroid frame; fill missing slots with avatar crop
    item_scaled = []
    for img in item_imgs[:3]:
        iw = ITEM_W
        ih = int(img.height * iw / img.width)
        item_scaled.append(_make_polaroid(img.resize((iw, ih), Image.LANCZOS)))
    av_thumb = avatar.resize((ITEM_W, ITEM_W), Image.LANCZOS)
    while len(item_scaled) < 3:
        item_scaled.append(_make_polaroid(av_thumb))

    for fi in range(total_frames):
        t     = fi / FPS
        frame = Image.new("RGBA", (W, H), (0, 0, 0, 0))

        # Gold badge: slides down from above
        bp   = _ease_out_cubic(min(t / BADGE_DUR, 1.0))
        bw_b, bh_b = badge.size
        bx   = (W - bw_b) // 2
        by   = int(-bh_b + (380 + bh_b) * bp)
        frame.paste(badge, (bx, by), badge)

        # Avatar: bounce-scale in
        av_sc = _bounce_ease(min(t / AVATAR_DUR, 1.0))
        if av_sc > 0.01:
            cw = max(1, int(avatar_full.width  * av_sc))
            ch = max(1, int(avatar_full.height * av_sc))
            av = avatar_full.resize((cw, ch), Image.LANCZOS)
            frame.paste(av, ((W - cw) // 2, AVATAR_CY - ch // 2), av)

        # Player name label below avatar
        if player_name and av_sc > 0.5:
            name_font = _get_font(44)
            dummy_d   = ImageDraw.Draw(Image.new("RGBA", (1,1)))
            nb        = dummy_d.textbbox((0,0), player_name, font=name_font)
            nw        = nb[2]   # use absolute right edge, not width diff
            nh        = nb[3] - nb[1]
            PAD_X, PAD_Y = 24, 12
            box_w     = nw + PAD_X * 2
            box_h     = nh + PAD_Y * 2
            name_bg   = Image.new("RGBA", (box_w, box_h), (0,0,0,0))
            nbd       = ImageDraw.Draw(name_bg)
            nbd.rounded_rectangle([0,0,box_w-1,box_h-1], radius=12, fill=(10,10,10,210), outline=(255,210,0,200), width=2)
            for dx,dy in [(-2,0),(2,0),(0,-2),(0,2)]:
                nbd.text((PAD_X+dx, PAD_Y+dy-nb[1]), player_name, font=name_font, fill=(0,0,0,255))
            nbd.text((PAD_X, PAD_Y-nb[1]), player_name, font=name_font, fill=(255,210,0,255))
            nx = (W - box_w) // 2
            ny = AVATAR_CY + int(avatar_full.height * av_sc / 2) + 10
            frame.paste(name_bg, (nx, ny), name_bg)

        # Items: fly in from alternating sides with bounce scale
        for idx, (it_img, t0) in enumerate(zip(item_scaled, item_t0)):
            if t < t0:
                continue
            elapsed = t - t0
            sc      = _bounce_ease(min(elapsed / ITEM_DUR, 1.0))
            iw_sc   = max(1, int(it_img.width  * sc))
            ih_sc   = max(1, int(it_img.height * sc))
            it      = it_img.resize((iw_sc, ih_sc), Image.LANCZOS)
            from_right = (idx % 2 == 1)
            fly_p      = _ease_out_cubic(min(elapsed / (ITEM_DUR * 0.7), 1.0))
            target_x   = W - ITEM_W - 40 if from_right else 40
            start_x    = W + 60          if from_right else -ITEM_W - 60
            fx  = int(start_x + (target_x - start_x) * fly_p)
            fy  = int(H * 0.63) + idx * (int(it_img.height * 0.55) + 10) - ih_sc // 2
            frame.paste(it, (fx, max(0, fy)), it)

        frame.save(str(out_dir / f"mill_{fi:05d}.png"), "PNG")
        if fi % 30 == 0:
            print(f"      frame {fi+1}/{total_frames}\r", end="", flush=True)

    print()
    return total_frames


# ── full millionaire pipeline ─────────────────────────────────────────────────

def generate_millionaire_video(
    player_name: str,
    script:      str,
    total_value: str = "",
    item_names:  list = None,
) -> str:
    """Fetch player data, animate, assemble and return output MP4 path."""
    _ensure_music()
    slug       = _slug(player_name)
    today      = _today()
    out_path   = OUTPUT_DIR / f"mill_{slug}_{today}.mp4"
    vo_path    = str(JOBS_DIR / f"vo_mill_{slug}_{today}.mp3")
    frames_dir = JOBS_DIR / f"mill_frames_{slug}_{today}"
    import shutil
    if frames_dir.exists():
        shutil.rmtree(frames_dir)
    frames_dir.mkdir()
    W, H = 1080, 1920

    print(f"\n[Millionaire] {player_name}")

    # 1. Voiceover
    print("  → Voiceover …")
    has_vo = generate_voiceover(script, vo_path)
    DUR    = _audio_duration(vo_path) if has_vo and Path(vo_path).exists() else 20.0
    print(f"    ℹ Duration: {DUR:.1f}s")

    # 2. Roblox data
    print(f"  → Roblox lookup: {player_name} …")
    user_id    = fetch_roblox_userid(player_name)
    avatar_img = None
    item_imgs  = []
    if user_id:
        av_url = fetch_player_avatar_url(user_id)
        if av_url:
            avatar_img = _download_pil(av_url)
            if avatar_img:
                print(f"    ✓ Avatar downloaded ({avatar_img.width}×{avatar_img.height})")
            else:
                print(f"    ⚠ Avatar URL found but download failed: {av_url[:80]}")
        else:
            print(f"    ⚠ Avatar URL lookup returned nothing for uid={user_id}")
        # Fetch inventory items only when no explicit item_names given
        if not item_names:
            item_imgs = fetch_player_rolimons_item_thumbs(user_id)
            print(f"    ✓ {len(item_imgs)} item image(s) from inventory")
    else:
        print(f"    ⚠ Falling back to placeholder avatar for '{player_name}'")

    # Fetch item images by name regardless of user_id success —
    # when item_names are explicitly provided, always use them
    if item_names:
        item_imgs = _fetch_items_by_name(item_names)
        print(f"    ✓ {len(item_imgs)} item image(s) from manual list: {item_names}")

    if avatar_img is None:
        avatar_img = Image.new("RGBA", (720, 720), (40, 40, 70, 255))
        print("    ℹ Using placeholder avatar")

    # 3. Background clip — try 3 queries in order, filter titles before downloading
    print(f"  → YouTube clip …")
    clip_path   = str(JOBS_DIR / f"mill_clip_{slug}_{today}.mp4")
    clip        = None
    api_key     = CFG.get("youtube_data_api_key", "")
    MILL_KEYWORDS = {"roblox", "trading", "limited", "inventory", "showcase"}
    mill_queries = [
        f"{player_name} roblox inventory showcase",
        "roblox richest player trading limiteds showcase",
        "roblox limited items trading 2025 showcase",
    ]
    for query in mill_queries:
        if clip:
            break
        try:
            results = _yt_search_ids(query, api_key)
        except Exception as e:
            print(f"    ⚠ Search error: {e}")
            continue
        for vid_id, title in results[:5]:
            title_lower = title.lower()
            if not any(kw in title_lower for kw in MILL_KEYWORDS):
                print(f"    ✗ Skipping '{title[:50]}' (no relevant keywords)")
                continue
            url = f"https://www.youtube.com/watch?v={vid_id}"
            print(f"    Trying: {url}  [{title[:45]}]")
            if download_and_trim_clip(url, clip_path):
                clip = clip_path
                break
    grad_path = str(JOBS_DIR / f"mill_gradbg_{slug}_{today}.png")
    if not clip:
        print("    ⚠ No valid clip found — generating gradient background")
        _make_gradient_bg(W, H, grad_path)
        print(f"    ✓ Gradient background saved")

    # 4. Gold badge PIL image
    badge_text = total_value if total_value else player_name
    badge_img  = _render_gold_badge_pil(badge_text, W)

    # 5. Animation frames
    print(f"  → Rendering frames …")
    n_frames = render_millionaire_frames(
        avatar_img, item_imgs, W, H, DUR, badge_img, frames_dir,
        player_name=player_name,
    )

    # 6. Subtitle PNGs
    sub_entries = build_subtitle_pngs(
        script, W, H, JOBS_DIR, f"mill_{slug}_{today}", DUR
    )

    # 7. FFmpeg assembly
    # Inputs: [0] bg  [1] frame-seq  [2..N] subtitles  [N+1] audio
    if clip and Path(clip).exists():
        bg_args = ["-stream_loop", "-1", "-t", str(DUR), "-i", clip]
    else:
        # Use pre-generated gradient PNG (looks much better than solid black)
        bg_args = ["-loop", "1", "-t", str(DUR), "-i", grad_path]

    frame_seq  = str(frames_dir / "mill_%05d.png")
    audio_args = (["-i", vo_path] if has_vo and Path(vo_path).exists()
                  else ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"])
    audio_idx  = 2 + len(sub_entries)

    sub_args = []
    for e in sub_entries:
        sub_args += ["-i", e["path"]]

    all_inputs = (
        bg_args
        + ["-framerate", "30", "-t", str(DUR), "-i", frame_seq]
        + sub_args + audio_args
    )

    fc = []
    fc.append(
        f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,"
        f"crop={W}:{H},setsar=1,colorchannelmixer=aa=0.35[bg]"
    )
    fc.append("[bg][1:v]overlay=0:0[v0]")
    cur = "v0"
    for i, e in enumerate(sub_entries):
        nxt = f"vs{i}"
        fc.append(
            f"[{cur}][{2+i}:v]overlay=0:0"
            f":enable='between(t,{e['start']},{e['end']})'[{nxt}]"
        )
        cur = nxt
    fc.append(f"[{cur}]copy[out]")

    cmd = all_inputs + [
        "-filter_complex", ";".join(fc),
        "-map", "[out]",
        "-map", f"{audio_idx}:a",
        "-t", str(DUR),
        "-c:v", "libx264", "-preset", "fast", "-crf", "23",
        "-c:a", "aac", "-ar", "44100",
        "-pix_fmt", "yuv420p",
        "-r", "30",
        "-y", str(out_path),
    ]

    print(f"  → Assembling {out_path.name} …")
    res = subprocess.run(["ffmpeg"] + cmd, capture_output=True, text=True)
    if res.returncode != 0:
        print(f"    ✗ FFmpeg:\n{res.stderr[-1200:]}")
        return ""
    print(f"    ✓ Saved → {out_path}")

    # Mix background music at -18 dB
    print("  → Mixing background music …")
    _add_bg_music(str(out_path), DUR)

    # Metadata
    (OUTPUT_DIR / f"mill_{slug}_{today}_meta.txt").write_text(
        f"TITLE:\n{player_name} is Roblox's biggest trader. "
        f"#roblox #robloxtrades #shorts\n\n"
        f"HASHTAGS:\n#roblox #robloxtrading #millionaire #limiteds #shorts\n"
    )
    _mark_item_used(player_name)
    return str(out_path)


# ── Step 5: Output ────────────────────────────────────────────────────────────

def write_metadata(item: dict, video_path: str):
    if not video_path:
        return
    direction = "rose" if item["change"] > 0 else "crashed"
    pct  = abs(item["change"])
    slug = _slug(item["name"])

    title    = (
        f"{item['name']} just {direction} {pct:.1f}%. "
        f"Here's what happened. #roblox #robloxtrades #shorts"
    )
    hashtags = "#roblox #robloxtrades #shorts #robloxtrading #limiteds"

    txt_path = OUTPUT_DIR / f"{slug}_{_today()}_meta.txt"
    txt_path.write_text(f"TITLE:\n{title}\n\nHASHTAGS:\n{hashtags}\n")
    print(f"    ✓ Metadata → {txt_path.name}")

    # ── YouTube description ───────────────────────────────────────────────────
    # Extract sentence 2 from the voiceover script (split on ". ")
    script      = item.get("script", "")
    sentences   = [s.strip() for s in script.split(".") if s.strip()]
    sentence_2  = (sentences[1] + ".") if len(sentences) > 1 else sentences[0] + "." if sentences else ""

    # Guess item type from name (hat, crown, face, etc.) — fallback "limited"
    name_lower  = item["name"].lower()
    item_type   = next(
        (t for t in ("crown", "hat", "face", "sword", "mask", "hood", "wing", "chain", "band")
         if t in name_lower),
        "limited"
    )

    description = (
        f"{item['name']} just moved {item['change']:+.1f}% in value. "
        f"{sentence_2}\n\n"
        f"{item['name']} value 2026, Roblox limited price history, "
        f"rarest Roblox {item_type} explained.\n\n"
        f"Subscribe @NoobHighlights"
    )

    desc_path = OUTPUT_DIR / f"{slug}_{_today()}_description.txt"
    desc_path.write_text(description)
    print(f"    ✓ Description → {desc_path.name}")

    # Mark item as used so it won't appear in future runs
    _mark_item_used(item["name"])
    print(f"    ✓ Marked as used → {item['name']}")


def assemble_and_output(items: list[dict]):
    print("[4/5] Assembling videos …")
    print("[5/5] Writing output …")
    for item in items:
        write_metadata(item, assemble_video(item))


# ── Helpers ───────────────────────────────────────────────────────────────────

def _today() -> str:
    return datetime.now().strftime("%Y%m%d")

def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:40]

def _parse_number(text: str) -> "Optional[float]":
    text = text.replace(",", "").replace("%", "").replace("+", "").strip()
    try:
        return float(text)
    except ValueError:
        return None

def _audio_duration(path: str) -> float:
    """Return audio duration in seconds via ffprobe. Falls back to 30.0."""
    try:
        probe = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json",
             "-show_streams", path],
            capture_output=True, text=True, timeout=10,
        )
        if probe.returncode == 0:
            data = json.loads(probe.stdout)
            for stream in data.get("streams", []):
                dur = float(stream.get("duration", 0))
                if dur > 0:
                    return round(dur + 0.3, 2)  # tiny tail buffer
    except Exception:
        pass
    return 30.0


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    print("=" * 60)
    print("  Roblox Trading Shorts Pipeline")
    print(f"  {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 60)

    def _arg(flag: str) -> "Optional[str]":
        idx = sys.argv.index(flag) if flag in sys.argv else -1
        return sys.argv[idx + 1] if idx >= 0 and idx + 1 < len(sys.argv) else None

    # ── Funny Moment: separate pipeline ─────────────────────────────────────
    if "--funny-moment" in sys.argv:
        job_path = JOBS_DIR / f"funny_{_today()}.json"
        if not job_path.exists():
            print("  ✗ No funny_YYYYMMDD.json job file found.")
            sys.exit(1)
        data   = json.loads(job_path.read_text())
        result = generate_funny_moment_video(
            caption      = data.get("caption", ""),
            search_query = data.get("search_query", "funny roblox moments"),
        )
        sys.exit(0 if result else 1)

    # ── Millionaire: separate data source, separate pipeline ─────────────────
    if "--millionaire" in sys.argv:
        mill_path = JOBS_DIR / f"millionaire_{_today()}.json"
        if not mill_path.exists():
            print("  ✗ No millionaire job file found.")
            sys.exit(1)
        data   = json.loads(mill_path.read_text())
        result = generate_millionaire_video(
            data["player_name"],
            data["script"],
            data.get("total_value", ""),
            data.get("item_names", []),
        )
        sys.exit(0 if result else 1)

    single_id   = _arg("--item-id")
    single_fmt  = _arg("--format")   # top_mover | missed_fortune | item_history | steal_or_deal

    items = collect_data()
    if single_id:
        items = [it for it in items if it["id"] == single_id]
        if not items:
            print(f"  ✗ Item id '{single_id}' not found in today's movers.")
            sys.exit(1)
        print(f"  ℹ Single-item mode: {items[0]['name']}")

    # Load per-item format overrides saved by the UI
    fmt_path = JOBS_DIR / f"custom_formats_{_today()}.json"
    fmt_map: dict[str, str] = json.loads(fmt_path.read_text()) if fmt_path.exists() else {}

    # Load optional custom price strings saved by the UI
    price_path = JOBS_DIR / f"custom_prices_{_today()}.json"
    price_map: dict[str, str] = json.loads(price_path.read_text()) if price_path.exists() else {}

    for it in items:
        it["format"]       = single_fmt or fmt_map.get(it["id"], "top_mover")
        it["custom_price"] = price_map.get(it["id"], "").strip()

    items = generate_scripts(items)
    items = gather_assets(items)
    assemble_and_output(items)
    print("\nDone! Check output/roblox/ready/ for your videos.")


if __name__ == "__main__":
    main()

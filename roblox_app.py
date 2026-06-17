#!/usr/bin/env python3
"""
Roblox Pipeline Web UI — Flask app on port 5001.
3-step workflow:
  1. Shows top 3 movers
  2. User fills in voiceover script for each item
  3. "Generate Videos" appears only when all scripts filled
"""

import json
import random
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from flask import Flask, Response, jsonify, request, send_from_directory

BASE    = Path(__file__).parent
CFG     = json.loads((BASE / "config.json").read_text())
OUT_DIR = BASE / CFG["output_dir"]
JOBS    = BASE / CFG["jobs_dir"]

app = Flask(__name__, static_folder=None)

# ── Pipeline state ─────────────────────────────────────────────────────────────
# Keyed by run-id: "all" for Generate All, or the item_id for single runs.
_logs:    dict[str, list[str]] = {}
_running: dict[str, bool]      = {}
_lock = threading.Lock()


# ── API ───────────────────────────────────────────────────────────────────────

def _fetch_movers_fresh():
    """Run collect_data() in a subprocess and return path to today's JSON."""
    today = datetime.now().strftime("%Y%m%d")
    try:
        subprocess.run(
            [sys.executable, "-c",
             "import sys; sys.path.insert(0, '.'); "
             "from roblox_pipeline import collect_data; collect_data()"],
            cwd=str(BASE), capture_output=True, text=True, timeout=60,
        )
    except Exception:
        pass
    return JOBS / f"items_{today}.json"


@app.get("/api/movers")
def api_movers():
    today  = datetime.now().strftime("%Y%m%d")
    cached = JOBS / f"items_{today}.json"
    if not cached.exists():
        cached = _fetch_movers_fresh()
    if cached.exists():
        return jsonify(json.loads(cached.read_text()))
    return jsonify([])


@app.get("/api/refresh-movers")
def api_refresh_movers():
    """Force re-fetch from Rolimons, overwriting today's cache."""
    today   = datetime.now().strftime("%Y%m%d")
    cached  = JOBS / f"items_{today}.json"
    cached.unlink(missing_ok=True)          # delete cache so collect_data fetches fresh
    cached  = _fetch_movers_fresh()
    if cached.exists():
        return jsonify(json.loads(cached.read_text()))
    return jsonify({"error": "Could not fetch movers"}), 500


@app.get("/api/videos")
def api_videos():
    today   = datetime.now().strftime("%Y%m%d")
    results = []
    for mp4 in OUT_DIR.glob(f"*_{today}.mp4"):
        slug     = mp4.stem.replace(f"_{today}", "")
        meta_txt = OUT_DIR / f"{slug}_{today}_meta.txt"
        title, hashtags = "", ""
        if meta_txt.exists():
            section = None
            for line in meta_txt.read_text().splitlines():
                if line.strip() == "TITLE:":       section = "title"
                elif line.strip() == "HASHTAGS:":  section = "hashtags"
                elif section == "title" and line.strip():
                    title = line.strip(); section = None
                elif section == "hashtags" and line.strip():
                    hashtags = line.strip(); section = None

        # CHANGED: include file creation time for display + sorting
        ctime = mp4.stat().st_ctime
        results.append({
            "slug":     slug,
            "filename": mp4.name,
            "title":    title,
            "hashtags": hashtags,
            "size_mb":  round(mp4.stat().st_size / 1_048_576, 1),
            "ctime":    ctime,
            # Human-readable: "May 30, 2026 at 22:15"
            "generated": datetime.fromtimestamp(ctime).strftime("%-d %B %Y at %H:%M"),
        })

    # CHANGED: sort newest first
    results.sort(key=lambda v: v["ctime"], reverse=True)
    return jsonify(results)


def _save_json(filename: str, data: dict):
    """Merge data into a today-stamped JSON job file."""
    path     = JOBS / filename.format(today=datetime.now().strftime("%Y%m%d"))
    existing = json.loads(path.read_text()) if path.exists() else {}
    existing.update(data)
    path.write_text(json.dumps(existing))

def _save_scripts(scripts: dict):
    if scripts:
        _save_json("custom_scripts_{today}.json", scripts)

def _save_formats(formats: dict):
    if formats:
        _save_json("custom_formats_{today}.json", formats)

def _save_item_names(item_names: dict):
    filtered = {k: v for k, v in item_names.items() if v and v.strip()}
    if filtered:
        _save_json("custom_item_names_{today}.json", filtered)

def _save_prices(prices: dict):
    filtered = {k: v for k, v in prices.items() if v and v.strip()}
    if filtered:
        _save_json("custom_prices_{today}.json", filtered)


def _launch(run_id: str, extra_args: list[str]):
    """Start roblox_pipeline.py in a background thread under run_id."""
    with _lock:
        if _running.get(run_id):
            return False
        _running[run_id] = True
        _logs[run_id]    = []

    def _worker():
        proc = subprocess.Popen(
            [sys.executable, str(BASE / "roblox_pipeline.py")] + extra_args,
            cwd=str(BASE),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        for line in proc.stdout:
            with _lock:
                _logs[run_id].append(line.rstrip())
        proc.wait()
        with _lock:
            _logs[run_id].append(f"__DONE__{proc.returncode}")
            _running[run_id] = False

    threading.Thread(target=_worker, daemon=True).start()
    return True


@app.post("/api/run")
def api_run():
    """Generate all items. Body: { scripts, formats, item_names, custom_prices }"""
    body = request.get_json(silent=True) or {}
    _save_scripts(body.get("scripts", {}))
    _save_formats(body.get("formats", {}))
    _save_item_names(body.get("item_names", {}))
    _save_prices(body.get("custom_prices", {}))
    if not _launch("all", []):
        return jsonify({"status": "already_running"}), 409
    return jsonify({"status": "started", "run_id": "all"})


@app.post("/api/run/<item_id>")
def api_run_one(item_id: str):
    """Generate a single item. Body: { scripts, formats, item_names, custom_prices }"""
    body    = request.get_json(silent=True) or {}
    _save_scripts(body.get("scripts", {}))
    _save_formats(body.get("formats", {}))
    _save_item_names(body.get("item_names", {}))
    _save_prices(body.get("custom_prices", {}))
    fmt     = body.get("formats", {}).get(item_id, "top_mover")
    if not _launch(item_id, ["--item-id", item_id, "--format", fmt]):
        return jsonify({"status": "already_running"}), 409
    return jsonify({"status": "started", "run_id": item_id})


@app.get("/api/log/<run_id>")
def api_log(run_id: str):
    def _stream():
        sent = 0
        while True:
            with _lock:
                all_lines = _logs.get(run_id, [])
                lines     = all_lines[sent:]
                sent     += len(lines)
                running   = _running.get(run_id, False)
            for line in lines:
                yield f"data: {line}\n\n"
            if not running and not lines:
                break
            time.sleep(0.3)
    return Response(_stream(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/millionaire")
def api_millionaire():
    """Body: { player_name, script, total_value }"""
    body  = request.get_json(silent=True) or {}
    today = datetime.now().strftime("%Y%m%d")
    (JOBS / f"millionaire_{today}.json").write_text(json.dumps({
        "player_name": body.get("player_name", ""),
        "script":      body.get("script", ""),
        "total_value": body.get("total_value", ""),
        "item_names":  body.get("item_names", []),
    }))
    if not _launch("millionaire", ["--millionaire"]):
        return jsonify({"status": "already_running"}), 409
    return jsonify({"status": "started", "run_id": "millionaire"})


_FUNNY_QUERIES = [
    "roblox funny moments #shorts",
    "roblox fails #shorts 2025",
    "roblox trading funny #shorts",
    "roblox unexpected moments #shorts",
    "roblox moments that hit different #shorts",
]


@app.post("/api/funny")
def api_funny():
    """Body: { caption, search_query }"""
    body  = request.get_json(silent=True) or {}
    today = datetime.now().strftime("%Y%m%d")
    (JOBS / f"funny_{today}.json").write_text(json.dumps({
        "caption":      body.get("caption", ""),
        "search_query": body.get("search_query") or random.choice(_FUNNY_QUERIES),
    }))
    if not _launch("funny", ["--funny-moment"]):
        return jsonify({"status": "already_running"}), 409
    return jsonify({"status": "started", "run_id": "funny"})


@app.get("/videos/<path:filename>")
def serve_video(filename):
    return send_from_directory(OUT_DIR, filename)


@app.get("/")
def index():
    from flask import make_response
    resp = make_response(HTML_PAGE)
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    return resp


# ── Single-page UI ────────────────────────────────────────────────────────────

HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Roblox Pipeline v2</title>
<style>
  :root {
    --bg:      #0d0d14;
    --surface: #15151f;
    --card:    #1c1c2a;
    --border:  #2a2a3d;
    --accent:  #6c63ff;
    --green:   #22c55e;
    --red:     #ef4444;
    --text:    #e2e2f0;
    --muted:   #7878a0;
    --radius:  12px;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { background: var(--bg); color: var(--text); font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; min-height: 100vh; }

  header {
    background: var(--surface); border-bottom: 1px solid var(--border);
    padding: 18px 32px; display: flex; align-items: center; gap: 14px;
  }
  header .logo { font-size: 26px; }
  header h1 { font-size: 20px; font-weight: 700; letter-spacing: -.3px; }
  header p  { font-size: 13px; color: var(--muted); margin-top: 2px; }

  main { max-width: 980px; margin: 0 auto; padding: 32px 24px 80px; }
  section { margin-bottom: 40px; }
  h2 { font-size: 13px; font-weight: 600; color: var(--muted); text-transform: uppercase;
       letter-spacing: .09em; margin-bottom: 16px; display: flex; align-items: center; gap: 8px; }
  .step-badge {
    background: var(--accent); color: #fff; border-radius: 50%;
    width: 20px; height: 20px; display: inline-flex; align-items: center;
    justify-content: center; font-size: 11px; font-weight: 800; flex-shrink: 0;
  }

  /* ── Movers ── */
  .movers { display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: 16px; }
  .mover-card {
    background: var(--card); border: 1px solid var(--border); border-radius: var(--radius);
    padding: 0; overflow: hidden; transition: border-color .2s;
  }
  .mover-card:hover { border-color: var(--accent); }
  .mover-top { padding: 18px 20px 14px; }
  .mover-name  { font-size: 15px; font-weight: 700; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .mover-price { font-size: 12px; color: var(--muted); margin-top: 3px; }
  .mover-change { font-size: 28px; font-weight: 800; margin-top: 6px; }
  .mover-change.up   { color: var(--green); }
  .mover-change.down { color: var(--red); }

  /* ── Script input (Step 2) ── */
  .script-area {
    border-top: 1px solid var(--border); padding: 14px 20px 16px;
    display: flex; flex-direction: column; gap: 8px;
  }
  .script-label { font-size: 11px; color: var(--muted); font-weight: 600;
                  text-transform: uppercase; letter-spacing: .06em; }
  .script-input {
    width: 100%; background: var(--bg); border: 1px solid var(--border);
    border-radius: 8px; color: var(--text); font-size: 13px; line-height: 1.5;
    padding: 10px 12px; resize: vertical; min-height: 90px; font-family: inherit;
    transition: border-color .2s;
    outline: none;
  }
  .script-input:focus { border-color: var(--accent); }
  .script-input.filled { border-color: var(--green); }
  .char-count { font-size: 11px; color: var(--muted); text-align: right; }
  .char-count.good { color: var(--green); }

  .skeleton { background: var(--border); border-radius: 6px; animation: pulse 1.4s infinite; }
  @keyframes pulse { 0%,100%{opacity:.4} 50%{opacity:.9} }

  /* ── Refresh button ── */
  .refresh-btn {
    display: inline-flex; align-items: center; gap: 6px;
    background: transparent; color: var(--muted); font-size: 12px; font-weight: 600;
    border: 1px solid var(--border); border-radius: 8px; padding: 5px 12px;
    cursor: pointer; transition: color .2s, border-color .2s;
    margin-left: 10px; vertical-align: middle;
  }
  .refresh-btn:hover { color: var(--text); border-color: var(--accent); }
  .refresh-btn:disabled { opacity: .4; cursor: not-allowed; }
  .refresh-btn.spinning span { display: inline-block; animation: spin .7s linear infinite; }

  /* ── Custom item name input ── */
  .custom-name-input {
    width: 100%; background: var(--bg); border: 1px solid var(--border);
    border-radius: 8px; color: var(--text); font-size: 12px;
    padding: 7px 10px; outline: none; font-family: inherit;
    transition: border-color .2s;
  }
  .custom-name-input:focus { border-color: var(--accent); }
  .custom-name-input:not(:placeholder-shown) { border-color: #f59e0b; color: #f59e0b; }
  .custom-name-label { font-size: 10px; color: var(--muted); text-transform: uppercase;
                       letter-spacing: .06em; font-weight: 600; }

  /* ── Format selector ── */
  .format-select {
    width: 100%; background: var(--bg); border: 1px solid var(--border);
    border-radius: 8px; color: var(--text); font-size: 13px; padding: 8px 10px;
    cursor: pointer; outline: none; transition: border-color .2s;
    appearance: none; background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='8' viewBox='0 0 12 8'%3E%3Cpath d='M1 1l5 5 5-5' stroke='%237878a0' stroke-width='1.5' fill='none'/%3E%3C/svg%3E");
    background-repeat: no-repeat; background-position: right 10px center;
    padding-right: 30px;
  }
  .format-select:focus { border-color: var(--accent); }
  .format-select option { background: var(--card); }

  /* ── Per-card generate button ── */
  .card-gen-area {
    border-top: 1px solid var(--border); padding: 12px 20px 14px;
    display: flex; flex-direction: column; gap: 8px;
  }
  .card-gen-btn {
    display: inline-flex; align-items: center; justify-content: center; gap: 8px;
    width: 100%; background: #23233a; color: var(--text); font-size: 13px; font-weight: 600;
    border: 1px solid var(--border); border-radius: 8px; padding: 10px 16px;
    cursor: pointer; transition: background .15s, border-color .15s;
  }
  .card-gen-btn:hover:not(:disabled) { background: var(--accent); border-color: var(--accent); color: #fff; }
  .card-gen-btn:disabled { opacity: .45; cursor: not-allowed; }
  .card-gen-btn.done { background: #1a3a24; border-color: var(--green); color: var(--green); }

  /* ── Progress bar (per-card) ── */
  .progress-wrap {
    height: 4px; background: var(--border); border-radius: 2px; overflow: hidden; display: none;
  }
  .progress-bar {
    height: 100%; width: 0%; background: var(--accent); border-radius: 2px;
    transition: width .4s ease;
  }
  .progress-bar.indeterminate {
    width: 40%; animation: slide 1.2s ease-in-out infinite;
  }
  @keyframes slide {
    0%   { margin-left: -40%; }
    100% { margin-left: 100%; }
  }
  .card-status { font-size: 11px; color: var(--muted); min-height: 14px; }

  /* ── Step 3: Generate All button ── */
  #step3 { transition: opacity .3s; }
  #step3.hidden { opacity: 0; pointer-events: none; height: 0; overflow: hidden; margin: 0; }

  .gen-all-btn {
    display: inline-flex; align-items: center; gap: 10px;
    background: var(--accent); color: #fff; font-size: 16px; font-weight: 700;
    border: none; border-radius: var(--radius); padding: 16px 36px;
    cursor: pointer; transition: opacity .2s, transform .1s;
  }
  .gen-all-btn:hover:not(:disabled) { opacity: .88; }
  .gen-all-btn:active:not(:disabled) { transform: scale(.97); }
  .gen-all-btn:disabled { opacity: .45; cursor: not-allowed; }
  .spinner {
    width: 16px; height: 16px; border: 2px solid rgba(255,255,255,.3);
    border-top-color: #fff; border-radius: 50%; display: none;
    animation: spin .7s linear infinite;
  }
  @keyframes spin { to { transform: rotate(360deg); } }

  .hint { font-size: 13px; color: var(--muted); margin-top: 10px; }

  /* ── Global log console (Generate All) ── */
  #log-box {
    background: #070710; border: 1px solid var(--border); border-radius: var(--radius);
    padding: 16px; font-family: 'SF Mono', 'Fira Code', monospace; font-size: 12px;
    color: #9de9b0; max-height: 280px; overflow-y: auto; display: none; margin-top: 16px;
    white-space: pre-wrap; word-break: break-all;
  }

  /* ── Videos ── */
  .videos { display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 20px; }
  .video-card {
    background: var(--card); border: 1px solid var(--border); border-radius: var(--radius);
    overflow: hidden; display: flex; flex-direction: column; transition: border-color .2s;
  }
  .video-card:hover { border-color: var(--accent); }
  .video-card video { width: 100%; aspect-ratio: 9/16; object-fit: cover; background: #000; display: block; }
  .video-info { padding: 14px 16px; display: flex; flex-direction: column; gap: 6px; flex: 1; }
  .video-title { font-size: 13px; font-weight: 600; line-height: 1.4; }
  .video-hashtags { font-size: 12px; color: var(--accent); }
  .video-meta  { font-size: 11px; color: var(--muted); }
  .video-date  { font-size: 11px; color: var(--muted); margin-top: 2px; }
  .dl-btn {
    display: block; text-align: center; margin: 0 16px 14px;
    background: var(--accent); color: #fff; text-decoration: none;
    padding: 10px; border-radius: 8px; font-size: 13px; font-weight: 700;
    transition: opacity .2s;
  }
  .dl-btn:hover { opacity: .85; }
  .empty-state { color: var(--muted); font-size: 14px; padding: 8px 0; }

  /* ── Funny Moment section ── */
  #funny-section { border-top: 1px solid var(--border); padding-top: 32px; }
  #funny-section h2 { color: #ff6b35; }
  .funny-form  { display: flex; flex-direction: column; gap: 14px; max-width: 620px; }
  .funny-field { display: flex; flex-direction: column; gap: 6px; }
  .funny-input {
    background: var(--bg); border: 1px solid var(--border); border-radius: 8px;
    color: var(--text); font-size: 13px; padding: 10px 12px; outline: none;
    font-family: inherit; transition: border-color .2s;
  }
  .funny-input:focus { border-color: #ff6b35; }
  .funny-log {
    background: #0d0a07; border: 1px solid var(--border); border-radius: var(--radius);
    padding: 14px; font-family: 'SF Mono','Fira Code',monospace; font-size: 12px;
    color: #ff9f70; max-height: 220px; overflow-y: auto; display: none; margin-top: 8px;
    white-space: pre-wrap; word-break: break-all;
  }
  .funny-btn {
    display: inline-flex; align-items: center; gap: 10px;
    background: #7a2f0a; color: #fff; font-size: 15px; font-weight: 700;
    border: 2px solid #ff6b35; border-radius: var(--radius); padding: 14px 32px;
    cursor: pointer; transition: opacity .2s, transform .1s;
  }
  .funny-btn:hover:not(:disabled) { opacity: .85; }
  .funny-btn:active:not(:disabled) { transform: scale(.97); }
  .funny-btn:disabled { opacity: .45; cursor: not-allowed; }

  /* ── Millionaire section ── */
  #millionaire-section { border-top: 1px solid var(--border); padding-top: 32px; }
  #millionaire-section h2 { color: #FFD700; }
  .mill-form  { display: flex; flex-direction: column; gap: 14px; max-width: 620px; }
  .mill-field { display: flex; flex-direction: column; gap: 6px; }
  .mill-input {
    background: var(--bg); border: 1px solid var(--border); border-radius: 8px;
    color: var(--text); font-size: 13px; padding: 10px 12px; outline: none;
    font-family: inherit; transition: border-color .2s;
  }
  .mill-input:focus { border-color: #FFD700; }
  .mill-log {
    background: #070710; border: 1px solid var(--border); border-radius: var(--radius);
    padding: 14px; font-family: 'SF Mono','Fira Code',monospace; font-size: 12px;
    color: #FFD700; max-height: 220px; overflow-y: auto; display: none; margin-top: 8px;
    white-space: pre-wrap; word-break: break-all;
  }
  .mill-btn {
    display: inline-flex; align-items: center; gap: 10px;
    background: #8B6914; color: #fff; font-size: 15px; font-weight: 700;
    border: 2px solid #FFD700; border-radius: var(--radius); padding: 14px 32px;
    cursor: pointer; transition: opacity .2s, transform .1s;
  }
  .mill-btn:hover:not(:disabled) { opacity: .85; }
  .mill-btn:active:not(:disabled) { transform: scale(.97); }
  .mill-btn:disabled { opacity: .45; cursor: not-allowed; }
</style>
</head>
<body>
<header>
  <span class="logo">🎮</span>
  <div>
    <h1>Roblox Trading Pipeline</h1>
    <p>Daily Shorts automation — rolimons.com → ElevenLabs → YouTube Shorts</p>
  </div>
</header>

<main>

  <!-- STEP 1 + 2: Movers + Scripts -->
  <section>
    <h2>
      <span class="step-badge">1</span> Today's Top Movers &nbsp;·&nbsp; <span class="step-badge">2</span> Voiceover Scripts
      <button class="refresh-btn" id="refresh-btn" onclick="refreshMovers()">
        <span>🔄</span> Refresh
      </button>
    </h2>
    <p class="hint" id="scripts-hint" style="margin-bottom:16px;display:none;">
      Fill in the voiceover script for each item — the Generate button unlocks when all 3 are filled.
    </p>
    <div class="movers" id="movers-grid">
      <!-- skeleton -->
      <div class="mover-card"><div class="mover-top"><div class="skeleton" style="height:18px;width:65%;"></div><div class="skeleton" style="height:12px;width:45%;margin-top:6px;"></div><div class="skeleton" style="height:30px;width:38%;margin-top:8px;"></div></div></div>
      <div class="mover-card"><div class="mover-top"><div class="skeleton" style="height:18px;width:65%;"></div><div class="skeleton" style="height:12px;width:45%;margin-top:6px;"></div><div class="skeleton" style="height:30px;width:38%;margin-top:8px;"></div></div></div>
      <div class="mover-card"><div class="skeleton" style="height:18px;width:65%;"></div><div class="skeleton" style="height:12px;width:45%;margin-top:6px;"></div><div class="skeleton" style="height:30px;width:38%;margin-top:8px;"></div></div>
    </div>
  </section>

  <!-- STEP 3: Generate All -->
  <section id="step3" class="hidden">
    <h2><span class="step-badge">3</span> Generate Videos</h2>
    <button class="gen-all-btn" id="run-btn" onclick="runAll()">
      <div class="spinner" id="spinner"></div>
      <span id="btn-label">▶ Generate All</span>
    </button>
    <p class="hint">Or use the individual Generate buttons on each card above.</p>
    <pre id="log-box"></pre>
  </section>

  <!-- FUNNY MOMENT -->
  <section id="funny-section">
    <h2>😂 Funny Moment</h2>
    <div class="funny-form">
      <div class="funny-field">
        <div class="script-label">Search query</div>
        <input class="funny-input" id="funny-query" type="text"
               placeholder="e.g. roblox obby fail compilation"
               value="funny roblox moments">
      </div>
      <div class="funny-field">
        <div class="script-label">Caption / intro text</div>
        <textarea class="funny-input" id="funny-caption" rows="3"
          placeholder="e.g. This guy thought he could speed run this obby…"></textarea>
      </div>
      <button class="funny-btn" id="funny-btn" onclick="generateFunny()">
        <div class="spinner" id="funny-spinner"></div>
        <span id="funny-label">▶ Generate Funny Moment</span>
      </button>
      <div class="progress-wrap" id="funny-prog-wrap" style="display:none;margin-top:10px">
        <div class="progress-bar indeterminate" id="funny-prog"></div>
      </div>
      <div class="card-status" id="funny-status"></div>
      <pre class="funny-log" id="funny-log"></pre>
      <div id="funny-preview" style="display:none;margin-top:18px;">
        <video id="funny-video" controls playsinline
               style="width:100%;max-width:340px;border-radius:12px;box-shadow:0 4px 24px #0008;display:block;margin:0 auto;"></video>
        <a id="funny-download" style="display:block;text-align:center;margin-top:10px;color:var(--accent);">⬇ Download</a>
      </div>
    </div>
  </section>

  <!-- MILLIONAIRE -->
  <section id="millionaire-section">
    <h2>🏆 Roblox Millionaire</h2>
    <div class="mill-form">
      <div class="mill-field">
        <div class="script-label">Player name</div>
        <input class="mill-input" id="mill-player" type="text"
               placeholder="e.g. Linkmon99">
      </div>
      <div class="mill-field">
        <div class="script-label">Total value (optional)</div>
        <input class="mill-input" id="mill-value" type="text"
               placeholder="e.g. 300,000,000 R$">
      </div>
      <div class="mill-field">
        <div class="script-label">Items to show (optional — one per line, e.g. Dominus Aureus)</div>
        <textarea class="mill-input" id="mill-items" rows="3"
          placeholder="Leave empty to fetch automatically&#10;e.g. Dominus Aureus&#10;Korblox Deathspeaker&#10;Clockwork Shades"></textarea>
      </div>
      <div class="mill-field">
        <div class="script-label">Voiceover script</div>
        <textarea class="mill-input" id="mill-script" rows="4"
          placeholder="This player owns the rarest items in all of Roblox…"></textarea>
      </div>
      <button class="mill-btn" id="mill-btn" onclick="generateMillionaire()">
        <div class="spinner" id="mill-spinner"></div>
        <span id="mill-label">▶ Generate Millionaire Video</span>
      </button>
      <div class="progress-wrap" id="mill-prog-wrap" style="display:none;margin-top:10px">
        <div class="progress-bar indeterminate" id="mill-prog"></div>
      </div>
      <div class="card-status" id="mill-status"></div>
      <pre class="mill-log" id="mill-log"></pre>
      <div id="mill-preview" style="display:none;margin-top:18px;">
        <video id="mill-video" controls playsinline
               style="width:100%;max-width:340px;border-radius:12px;box-shadow:0 4px 24px #0008;display:block;margin:0 auto;"></video>
        <a id="mill-download" download style="display:block;text-align:center;margin-top:10px;color:#FFD700;font-size:13px;font-weight:600;">⬇ Download</a>
      </div>
    </div>
  </section>

  <!-- Output -->
  <section>
    <h2>Today's Videos</h2>
    <div class="videos" id="videos-grid">
      <p class="empty-state" id="no-videos">No videos generated yet for today.</p>
    </div>
  </section>

</main>

<script>
const fmt = n => Number(n).toLocaleString('en-US');
const scripts      = {};
const formats      = {};    // item_id → format string
const itemNames    = {};    // item_id → custom item name (optional override)
const customPrices = {};    // item_id → custom price string (optional override)
let moversData     = [];

// ── Helpers ───────────────────────────────────────────────────────────────────

// Map log lines to a 0-100 progress value
const STAGES = [
  { pattern: /Collecting data/,    pct: 10 },
  { pattern: /Generating scripts/, pct: 20 },
  { pattern: /Thumbnail for/,      pct: 35 },
  { pattern: /Downloading clip/,   pct: 50 },
  { pattern: /Voiceover for/,      pct: 65 },
  { pattern: /Assembling/,         pct: 80 },
  { pattern: /Saved →/,            pct: 95 },
];
function logToProgress(line) {
  for (const s of STAGES) if (s.pattern.test(line)) return s.pct;
  return null;
}

// ── SSE runner — shared by per-card and Generate All ─────────────────────────

function startRun({ url, body, onLine, onDone, onError }) {
  fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }).then(r => {
    if (!r.ok) { onError('already running'); return; }
    return r.json();
  }).then(json => {
    if (!json) return;
    const es = new EventSource(`/api/log/${json.run_id}`);
    es.onmessage = e => {
      const line = e.data;
      if (line.startsWith('__DONE__')) {
        es.close();
        onDone(parseInt(line.replace('__DONE__', '')));
      } else {
        onLine(line);
      }
    };
    es.onerror = () => { es.close(); onError('SSE error'); };
  });
}

// ── Refresh movers ────────────────────────────────────────────────────────────

async function refreshMovers() {
  const btn = document.getElementById('refresh-btn');
  btn.disabled = true;
  btn.classList.add('spinning');
  btn.querySelector('span').textContent = '🔄';
  document.getElementById('movers-grid').innerHTML =
    '<p class="empty-state" style="padding:20px 0">Fetching fresh data from Rolimons…</p>';

  try {
    const data = await fetch('/api/refresh-movers').then(r => r.json());
    if (data.error) throw new Error(data.error);
    moversData = [];
    // Reset state maps so stale data from old cards doesn't persist
    Object.keys(scripts).forEach(k => delete scripts[k]);
    Object.keys(formats).forEach(k => delete formats[k]);
    Object.keys(itemNames).forEach(k => delete itemNames[k]);
    Object.keys(customPrices).forEach(k => delete customPrices[k]);
    document.getElementById('step3').classList.add('hidden');
    await loadMovers(data);   // re-render with fresh data
  } catch (e) {
    document.getElementById('movers-grid').innerHTML =
      `<p class="empty-state">⚠ Refresh failed: ${e.message}</p>`;
  } finally {
    btn.disabled = false;
    btn.classList.remove('spinning');
  }
}

// ── Movers + per-card buttons ─────────────────────────────────────────────────

function checkAllFilled() {
  if (!moversData.length) return;
  const ok = moversData.every(item => (scripts[item.id] || '').trim().length >= 20);
  document.getElementById('step3').classList.toggle('hidden', !ok);
}

async function loadMovers(prefetched = null) {
  const data = prefetched || await fetch('/api/movers').then(r => r.json());
  const grid = document.getElementById('movers-grid');

  if (!data.length) {
    grid.innerHTML = '<p class="empty-state">Fetching today\'s movers… refresh in a moment.</p>';
    return;
  }
  moversData = data;
  document.getElementById('scripts-hint').style.display = '';

  grid.innerHTML = data.map(item => {
    const up  = item.change >= 0;
    const pct = (up ? '+' : '') + item.change.toFixed(1) + '%';
    return `
      <div class="mover-card" id="card-${item.id}">
        <div class="mover-top">
          <div class="mover-name" title="${item.name}">${item.name}</div>
          <div class="mover-price">${fmt(item.price)} R$ RAP</div>
          <div class="mover-change ${up ? 'up' : 'down'}">${pct}</div>
        </div>
        <div class="script-area">
          <div class="custom-name-label" style="margin-bottom:4px;">Custom item name <span style="color:var(--muted);font-weight:400;text-transform:none;">(optional — overrides auto-detected)</span></div>
          <input class="custom-name-input" id="itemname-${item.id}" type="text"
            placeholder="e.g. Dominus Aureus — leave empty to use '${item.name}'"
            oninput="itemNames['${item.id}']=this.value.trim()">
          <div class="custom-name-label" style="margin-top:10px;margin-bottom:4px;">Current price <span style="color:var(--muted);font-weight:400;text-transform:none;">(optional)</span></div>
          <input class="custom-name-input" id="price_${item.id}" type="text"
            placeholder="e.g. 4,200,000 R$"
            oninput="customPrices['${item.id}']=this.value.trim()">
          <div class="script-label" style="margin-top:10px;">Voiceover script</div>
          <textarea class="script-input" id="script-${item.id}"
            placeholder="Paste your voiceover script here…"
            oninput="onScriptInput('${item.id}')"
          ></textarea>
          <div class="char-count" id="chars-${item.id}"></div>
        </div>
        <div class="card-gen-area">
          <select class="format-select" id="fmt-${item.id}" onchange="onFormatChange('${item.id}')">
            <option value="top_mover">🏆 Top Mover</option>
            <option value="missed_fortune">💰 Missed Fortune</option>
            <option value="item_history">📈 Item History</option>
            <option value="steal_or_deal">⚖️ Steal or Deal</option>
            <option value="then_vs_now">🕰️ Then vs Now</option>
            <option value="roblox_drama">🔥 Roblox Drama</option>
          </select>
          <button class="card-gen-btn" id="genbtn-${item.id}"
            onclick="runOne('${item.id}')" disabled>▶ Generate this video</button>
          <div class="progress-wrap" id="prog-wrap-${item.id}">
            <div class="progress-bar indeterminate" id="prog-${item.id}"></div>
          </div>
          <div class="card-status" id="status-${item.id}"></div>
        </div>
      </div>`;
  }).join('');

  data.forEach(item => {
    scripts[item.id]      = "";
    formats[item.id]      = "top_mover";
    itemNames[item.id]    = "";
    customPrices[item.id] = "";
    // buttons start disabled; onScriptInput enables them once text is present
  });
}

function onFormatChange(id) {
  formats[id] = document.getElementById(`fmt-${id}`).value;
}

function onScriptInput(id) {
  const ta    = document.getElementById(`script-${id}`);
  const chars = document.getElementById(`chars-${id}`);
  const btn   = document.getElementById(`genbtn-${id}`);
  const text  = ta.value.trim();
  scripts[id] = text;
  const words = text.split(/\s+/).filter(Boolean).length;
  const ok    = text.length >= 20;
  ta.classList.toggle('filled', ok);
  chars.textContent  = ok ? `${words} words` : 'Script required';
  chars.className    = `char-count ${ok ? 'good' : ''}`;
  if (btn) btn.disabled = !ok;   // enable per-card button only when script is present
  checkAllFilled();               // enable Generate All only when ALL scripts filled
}

// ── Per-card generate ─────────────────────────────────────────────────────────

function runOne(id) {
  const btn    = document.getElementById(`genbtn-${id}`);
  const wrap   = document.getElementById(`prog-wrap-${id}`);
  const bar    = document.getElementById(`prog-${id}`);
  const status = document.getElementById(`status-${id}`);

  btn.disabled = true;
  wrap.style.display = 'block';
  bar.className = 'progress-bar indeterminate';
  status.textContent = 'Starting…';

  startRun({
    url:  `/api/run/${id}`,
    body: { scripts: { [id]: scripts[id] }, formats: { [id]: formats[id] },
            item_names: { [id]: itemNames[id] || '' },
            custom_prices: { [id]: customPrices[id] || '' } },
    onLine(line) {
      const pct = logToProgress(line);
      if (pct !== null) {
        bar.className = 'progress-bar';
        bar.style.width = pct + '%';
        status.textContent = line.replace(/^\s+/, '').substring(0, 60);
      }
    },
    onDone(code) {
      bar.className = 'progress-bar';
      bar.style.width = '100%';
      if (code === 0) {
        btn.textContent = '✓ Done';
        btn.classList.add('done');
        status.textContent = 'Video ready ↓';
        loadVideos();
      } else {
        btn.disabled = false;
        btn.textContent = '▶ Generate this video';
        status.textContent = '⚠ Error — try again';
        bar.style.background = 'var(--red)';
      }
    },
    onError(msg) {
      btn.disabled = false;
      wrap.style.display = 'none';
      status.textContent = `⚠ ${msg}`;
    },
  });
}

// ── Generate All ──────────────────────────────────────────────────────────────

function runAll() {
  const btn    = document.getElementById('run-btn');
  const spin   = document.getElementById('spinner');
  const label  = document.getElementById('btn-label');
  const logBox = document.getElementById('log-box');

  btn.disabled         = true;
  spin.style.display   = 'block';
  label.textContent    = 'Running…';
  logBox.style.display = 'block';
  logBox.textContent   = '';

  startRun({
    url:  '/api/run',
    body: { scripts, formats, item_names: itemNames, custom_prices: customPrices },
    onLine(line) {
      logBox.textContent += line + '\n';
      logBox.scrollTop = logBox.scrollHeight;
    },
    onDone(code) {
      btn.disabled = false;
      spin.style.display = 'none';
      label.textContent  = code === 0 ? '▶ Generate All' : '⚠ Error — retry?';
      if (code === 0) loadVideos();
    },
    onError() {
      btn.disabled = false;
      spin.style.display = 'none';
      label.textContent  = '▶ Generate All';
    },
  });
}

// ── Videos ────────────────────────────────────────────────────────────────────

async function loadVideos() {
  const data  = await fetch('/api/videos').then(r => r.json());
  const grid  = document.getElementById('videos-grid');
  const empty = document.getElementById('no-videos');
  if (!data.length) { empty.style.display = ''; return; }
  empty.style.display = 'none';
  grid.innerHTML = data.map(v => `
    <div class="video-card">
      <video src="/videos/${v.filename}" controls muted playsinline preload="metadata"></video>
      <div class="video-info">
        <div class="video-title">${v.title || v.slug}</div>
        <div class="video-hashtags">${v.hashtags}</div>
        <div class="video-meta">${v.size_mb} MB · MP4 1080×1920</div>
        <div class="video-date">Generated: ${v.generated}</div>
      </div>
      <a class="dl-btn" href="/videos/${v.filename}" download="${v.filename}">⬇ Download</a>
    </div>`).join('');
}

// ── Funny Moment ──────────────────────────────────────────────────────────────

function generateFunny() {
  const query   = document.getElementById('funny-query').value.trim();
  const caption = document.getElementById('funny-caption').value.trim();

  const btn    = document.getElementById('funny-btn');
  const spin   = document.getElementById('funny-spinner');
  const label  = document.getElementById('funny-label');
  const wrap   = document.getElementById('funny-prog-wrap');
  const prog   = document.getElementById('funny-prog');
  const status = document.getElementById('funny-status');
  const log    = document.getElementById('funny-log');

  if (!caption) {
    status.textContent = '⚠ Caption text is required.';
    return;
  }

  btn.disabled       = true;
  spin.style.display = 'block';
  label.textContent  = 'Generating…';
  wrap.style.display = 'block';
  prog.className     = 'progress-bar indeterminate';
  prog.style.background = '';
  log.style.display  = 'block';
  log.textContent    = '';
  status.textContent = '';

  startRun({
    url:  '/api/funny',
    body: { caption, search_query: query || 'funny roblox moments' },
    onLine(line) {
      const pct = logToProgress(line);
      if (pct !== null) {
        prog.className   = 'progress-bar';
        prog.style.width = pct + '%';
        prog.style.background = '#ff6b35';
        status.textContent = line.replace(/^\s+/, '').substring(0, 70);
      }
      log.textContent += line + '\n';
      log.scrollTop = log.scrollHeight;
    },
    onDone(code) {
      prog.className   = 'progress-bar';
      prog.style.width = '100%';
      btn.disabled     = false;
      spin.style.display = 'none';
      label.textContent  = '▶ Generate Funny Moment';
      if (code === 0) {
        status.textContent = '✓ Video ready';
        loadVideos();
        // Find the newest funny_ file from the server — avoids UTC vs local date mismatch
        fetch('/api/videos').then(r => r.json()).then(videos => {
          const match = videos.find(v => v.filename.startsWith('funny_'));
          if (!match) return;
          const vid     = document.getElementById('funny-video');
          const dl      = document.getElementById('funny-download');
          const preview = document.getElementById('funny-preview');
          vid.src = `/videos/${match.filename}`;
          dl.href = `/videos/${match.filename}`;
          dl.textContent = `⬇ Download ${match.filename}`;
          preview.style.display = 'block';
          preview.scrollIntoView({ behavior: 'smooth', block: 'center' });
        });
      } else {
        status.textContent    = '⚠ Error — check log above';
        prog.style.background = 'var(--red)';
      }
    },
    onError(msg) {
      btn.disabled       = false;
      spin.style.display = 'none';
      label.textContent  = '▶ Generate Funny Moment';
      status.textContent = `⚠ ${msg}`;
    },
  });
}

// ── Millionaire ───────────────────────────────────────────────────────────────

function generateMillionaire() {
  const player     = document.getElementById('mill-player').value.trim();
  const value      = document.getElementById('mill-value').value.trim();
  const script     = document.getElementById('mill-script').value.trim();
  const itemsRaw   = document.getElementById('mill-items').value.trim();
  const item_names = itemsRaw ? itemsRaw.split('\n').map(s => s.trim()).filter(Boolean) : [];

  const btn    = document.getElementById('mill-btn');
  const spin   = document.getElementById('mill-spinner');
  const label  = document.getElementById('mill-label');
  const wrap   = document.getElementById('mill-prog-wrap');
  const prog   = document.getElementById('mill-prog');
  const status = document.getElementById('mill-status');
  const log    = document.getElementById('mill-log');

  if (!player || !script) {
    status.textContent = '⚠ Player name and script are required.';
    return;
  }

  btn.disabled       = true;
  spin.style.display = 'block';
  label.textContent  = 'Generating…';
  wrap.style.display = 'block';
  prog.className     = 'progress-bar indeterminate';
  prog.style.background = '';
  log.style.display  = 'block';
  log.textContent    = '';
  status.textContent = '';

  startRun({
    url:  '/api/millionaire',
    body: { player_name: player, script, total_value: value, item_names },
    onLine(line) {
      const pct = logToProgress(line);
      if (pct !== null) {
        prog.className    = 'progress-bar';
        prog.style.width  = pct + '%';
        prog.style.background = '#FFD700';
        status.textContent = line.replace(/^\s+/, '').substring(0, 70);
      }
      log.textContent += line + '\n';
      log.scrollTop = log.scrollHeight;
    },
    onDone(code) {
      prog.className   = 'progress-bar';
      prog.style.width = '100%';
      btn.disabled     = false;
      spin.style.display = 'none';
      label.textContent = '▶ Generate Millionaire Video';
      if (code === 0) {
        status.textContent = '✓ Video ready';
        loadVideos();
        // Find the newest mill_ file from the server — avoids UTC vs local date mismatch
        const playerSlug = document.getElementById('mill-player').value.trim().toLowerCase().replace(/\s+/g,'_');
        fetch('/api/videos').then(r => r.json()).then(videos => {
          const match = videos.find(v => v.filename.startsWith(`mill_${playerSlug}_`));
          if (!match) return;
          const vid     = document.getElementById('mill-video');
          const dl      = document.getElementById('mill-download');
          const preview = document.getElementById('mill-preview');
          vid.src = `/videos/${match.filename}`;
          dl.href = `/videos/${match.filename}`;
          dl.textContent = `⬇ Download ${match.filename}`;
          preview.style.display = 'block';
          preview.scrollIntoView({ behavior: 'smooth', block: 'center' });
        });
      } else {
        status.textContent    = '⚠ Error — check log above';
        prog.style.background = 'var(--red)';
      }
    },
    onError(msg) {
      btn.disabled       = false;
      spin.style.display = 'none';
      label.textContent  = '▶ Generate Millionaire Video';
      status.textContent = `⚠ ${msg}`;
    },
  });
}

loadMovers();
loadVideos();
</script>
</body>
</html>
"""

if __name__ == "__main__":
    print("Roblox Pipeline UI → http://localhost:5001")
    app.run(host="0.0.0.0", port=5001, debug=False, threaded=True)

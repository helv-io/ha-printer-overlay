#!/usr/bin/env python3
"""Telemetry scraper, Pillow RGBA multi-zone HUD renderer, M3U server, and Ingress UI backend."""

import copy
import re
import io
import json
import os
import sys
import threading
import time
import socket
import urllib.request
import urllib.error
from urllib.parse import urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from PIL import Image, ImageDraw, ImageFont

OPTIONS_PATH = "/data/options.json"
LAYOUT_PATH = "/data/layout.json"
PRINTERS_PATH = "/data/printers.json"
GO2RTC_CONFIG_PATH = "/tmp/go2rtc.yaml"
GO2RTC_API = "http://127.0.0.1:1988"
STREAM_PREFIX = "printer_overlay_"
INDEX_PATH = "/app/index.html"
OVERLAY_PNG_PATH = "/tmp/overlay.png"
SUPERVISOR_API = "http://supervisor/core/api/states"
HTTP_PORT = 8098
CANVAS_W = 1280
CANVAS_H = 720
SLOTS = ("top_left", "top_center", "top_right", "bottom_left", "bottom_center", "bottom_right")
IDLE_STAGES = {
    "", "idle", "finish", "finished", "complete", "completed",
    "offline", "unavailable", "unknown", "none", "standby", "ready", "off",
}
IDLE_HIDDEN_IDS = {"layer", "eta"}
IDLE_HIDDEN_LABELS = {"layer", "eta", "remaining", "time left", "progress"}
BAR_POSITIONS = ("right", "left", "top", "bottom", "off")
LABEL_POSITIONS = ("end", "middle", "start", "follow", "off")
DEFAULT_BAR_RGB = (52, 211, 153)

FONT_BOLD_PATH = "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"
FONT_REG_PATH = "/usr/share/fonts/dejavu/DejaVuSans.ttf"

state_lock = threading.Lock()
render_cond = threading.Condition(state_lock)
def new_state():
    return {
        "png": b"",
        "slots": {s: "" for s in SLOTS},
        "progress_pct": None,
        "updated_at": 0.0,
        "version": 0,
    }


latest_state = new_state()
# Per-printer render state, keyed by printer id. latest_state mirrors the default printer.
printer_states = {}
printers_lock = threading.RLock()


def load_options():
    try:
        with open(OPTIONS_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def default_layout_from_options(opts):
    items = []
    if opts.get("nozzle_temp_entity"):
        items.append({
            "id": "nozzle",
            "enabled": True,
            "position": "top_left",
            "label": "Nozzle",
            "entity": opts.get("nozzle_temp_entity", "sensor.bambu_p1s_nozzle_temperature"),
            "target_entity": opts.get("nozzle_target_entity", "sensor.bambu_p1s_nozzle_target_temperature") or "",
            "format": "temp",
        })
    if opts.get("bed_temp_entity"):
        items.append({
            "id": "bed",
            "enabled": True,
            "position": "top_left",
            "label": "Bed",
            "entity": opts.get("bed_temp_entity", "sensor.bambu_p1s_bed_temperature"),
            "target_entity": opts.get("bed_target_entity", "sensor.bambu_p1s_bed_target_temperature") or "",
            "format": "temp",
        })
    if opts.get("remaining_time_entity"):
        items.append({
            "id": "eta",
            "enabled": True,
            "position": "bottom_left",
            "label": "ETA",
            "entity": opts.get("remaining_time_entity", "sensor.bambu_p1s_remaining_time"),
            "target_entity": "",
            "format": "duration",
        })
    if opts.get("layer_entity"):
        items.append({
            "id": "layer",
            "enabled": True,
            "position": "bottom_left",
            "label": "Layer",
            "entity": opts.get("layer_entity", "sensor.bambu_p1s_current_layer"),
            "target_entity": opts.get("total_layers_entity", "sensor.bambu_p1s_total_layer_count") or "",
            "format": "ratio",
        })
    if opts.get("status_entity"):
        items.append({
            "id": "status",
            "enabled": True,
            "position": "bottom_right",
            "label": "",
            "entity": opts.get("status_entity", "sensor.bambu_p1s_current_stage"),
            "target_entity": "",
            "format": "status",
        })
    return {
        "camera_source": opts.get("camera_source", "camera.bambu_p1s_camera"),
        "stream_name": opts.get("stream_name", "printer_overlay"),
        "channel_name": opts.get("channel_name", "3D Printer"),
        "public_host": (opts.get("public_host") or "").strip(),
        "poll_interval": int(opts.get("poll_interval", 5)),
        "output_fps": int(opts.get("output_fps", 2)),
        "font_size": int(opts.get("font_size", 24)),
        "box_opacity": int(opts.get("box_opacity", 68)),
        "progress_bar_side": opts.get("progress_bar_side", "right"),
        "progress_bar_backdrop": bool(opts.get("progress_bar_backdrop", False)),
        "progress_label_position": opts.get("progress_label_position", "end"),
        "progress_bar_color": opts.get("progress_bar_color", "#34D399"),
        "progress_entity": opts.get("progress_entity", "sensor.bambu_p1s_print_progress"),
        "stage_entity": opts.get("stage_entity", opts.get("status_entity", "sensor.bambu_p1s_current_stage")),
        "hide_when_idle": bool(opts.get("hide_when_idle", True)),
        "text_style": opts.get("text_style", "outline"),
        "text_color": opts.get("text_color", "#FFFFFF"),
        "outline_color": opts.get("outline_color", "#000000"),
        "outline_width": int(opts.get("outline_width", 3)),
        "label_order": opts.get("label_order", "value_first"),
        "tabular_labels": normalize_tabular_mode(opts.get("tabular_labels", "shared")),
        "hwaccel": str(opts.get("hwaccel", "cpu")).strip().lower(),
        "progress_bar_width": int(opts.get("progress_bar_width", 18)),
        "progress_bar_radius": int(opts.get("progress_bar_radius", 5)),
        "progress_backdrop_radius": int(opts.get("progress_backdrop_radius", 9)),
        "items": items,
    }


def normalize_tabular_mode(val):
    if isinstance(val, bool):
        return "shared" if val else "off"
    v = str(val or "shared").strip().lower()
    if v in ("shared", "corner", "off"):
        return v
    if v in ("true", "1", "on", "yes"):
        return "shared"
    if v in ("false", "0", "no"):
        return "off"
    return "shared"


def resolve_stage_entity(layout):
    ent = (layout.get("stage_entity") or "").strip()
    if ent:
        return ent
    for it in layout.get("items", []):
        if it.get("id") == "status" or it.get("format") == "status":
            e = (it.get("entity") or "").strip()
            if e:
                return e
    return ""


def parse_hex_color(value, default):
    v = str(value or "").strip().lstrip("#")
    if len(v) == 3:
        v = "".join(c * 2 for c in v)
    try:
        if len(v) != 6:
            raise ValueError
        return tuple(int(v[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        v = default.lstrip("#")
        return tuple(int(v[i:i + 2], 16) for i in (0, 2, 4))


# ---------------------------------------------------------------------------
# Multi-printer store (/data/printers.json)
#
# printers.json: {"version": 2, "printers": [ {"id": ..., "name": ..., <layout fields>}, ... ]}
# Order matters: the first printer is the default. The legacy stream name
# (stream_name option, default "printer_overlay") and /snapshot.jpg always point
# at the default printer. Each printer also has its own stream
# "printer_overlay_<id>" and still "/snapshot/<id>.jpg".
# ---------------------------------------------------------------------------

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
META_KEYS = ("id", "name")


def slugify(value):
    s = re.sub(r"[^a-z0-9]+", "-", str(value or "").strip().lower()).strip("-")
    return s[:40].strip("-")


def overlay_path(printer_id):
    return f"/tmp/overlay_{printer_id}.png"


def legacy_stream_name():
    name = str(load_options().get("stream_name", "printer_overlay") or "").strip() or "printer_overlay"
    return name


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def _legacy_layout():
    """The v0.3.x single-printer layout: saved layout.json, else App options."""
    opts = load_options()
    data = _read_json(LAYOUT_PATH)
    if isinstance(data, dict) and "items" in data:
        data["stream_name"] = opts.get("stream_name", data.get("stream_name", "printer_overlay"))
        base = default_layout_from_options(opts)
        for k, v in base.items():
            data.setdefault(k, v)
        return data
    return default_layout_from_options(opts)


def _unique_id(base, taken):
    base = slugify(base) or "printer"
    if base in ("printer_overlay",):
        base = "printer"
    cand, n = base, 2
    while cand in taken:
        cand = f"{base}-{n}"
        n += 1
    return cand


def _migrate_if_needed():
    data = _read_json(PRINTERS_PATH)
    if isinstance(data, dict) and isinstance(data.get("printers"), list) and data["printers"]:
        return data
    layout = _legacy_layout()
    name = str(layout.get("channel_name") or "3D Printer").strip() or "3D Printer"
    printer = dict(layout)
    printer["id"] = _unique_id(name, set())
    printer["name"] = name
    data = {"version": 2, "printers": [printer]}
    _write_json(PRINTERS_PATH, data)
    src = "layout.json" if os.path.exists(LAYOUT_PATH) else "App options"
    print(f"[scraper] migrated single-printer config from {src} to printers.json (id={printer['id']})", flush=True)
    return data


def list_printers():
    with printers_lock:
        data = _migrate_if_needed()
        return [copy.deepcopy(p) for p in data["printers"] if isinstance(p, dict) and p.get("id")]


def default_printer_id():
    printers = list_printers()
    return printers[0]["id"] if printers else ""


def get_printer(printer_id):
    for p in list_printers():
        if p["id"] == printer_id:
            return p
    return None


def resolve_printer(printer_id):
    """Printer by id, or the default printer when printer_id is empty/None."""
    if not printer_id:
        printers = list_printers()
        return printers[0] if printers else None
    return get_printer(printer_id)


def _sync_legacy_layout(printers):
    """Keep layout.json equal to the default printer so a downgrade keeps working."""
    if not printers:
        return
    legacy = {k: v for k, v in printers[0].items() if k not in META_KEYS}
    try:
        _write_json(LAYOUT_PATH, legacy)
    except Exception as e:
        print(f"[scraper] could not sync layout.json: {e}", file=sys.stderr, flush=True)


def _save_printers(printers):
    _write_json(PRINTERS_PATH, {"version": 2, "printers": printers})
    _sync_legacy_layout(printers)


def stream_name_for(printer_id):
    return STREAM_PREFIX + printer_id


def load_layout():
    """Legacy accessor: the default printer's layout."""
    p = resolve_printer(None)
    if p is None:
        return _legacy_layout()
    return {k: v for k, v in p.items() if k not in META_KEYS}


def save_layout(layout):
    """Legacy accessor: save onto the default printer."""
    with printers_lock:
        printers = list_printers()
        if not printers:
            return
        cur = printers[0]
        for k, v in layout.items():
            if k not in META_KEYS:
                cur[k] = v
        _save_printers(printers)


class PrinterError(Exception):
    def __init__(self, message, code=400):
        super().__init__(message)
        self.code = code


def add_printer(payload):
    payload = payload if isinstance(payload, dict) else {}
    with printers_lock:
        printers = list_printers()
        taken = {p["id"] for p in printers}
        name = str(payload.get("name") or "").strip() or f"Printer {len(printers) + 1}"
        req_id = str(payload.get("id") or "").strip().lower()
        if req_id:
            if not SLUG_RE.match(req_id):
                raise PrinterError("id must be 1-40 chars: a-z, 0-9, '-' or '_'")
            if req_id in taken:
                raise PrinterError(f"id '{req_id}' already exists", 409)
            pid = req_id
        else:
            pid = _unique_id(name, taken)
        # Start from the App option defaults, then copy look settings from the default printer.
        base = default_layout_from_options(load_options())
        if printers and payload.get("copy_style", True):
            src = printers[0]
            for k in src:
                if k in META_KEYS or k in ("camera_source", "items", "channel_name", "progress_entity", "stage_entity"):
                    continue
                base[k] = copy.deepcopy(src[k])
        if payload.get("copy_from"):
            src = next((p for p in printers if p["id"] == payload["copy_from"]), None)
            if src is None:
                raise PrinterError("copy_from printer not found", 404)
            base = {k: copy.deepcopy(v) for k, v in src.items() if k not in META_KEYS}
        incoming = payload.get("layout") if isinstance(payload.get("layout"), dict) else payload
        merge_layout(base, {k: v for k, v in incoming.items() if k not in META_KEYS + ("copy_from", "copy_style")})
        if "camera_source" not in incoming and not payload.get("copy_from"):
            base["camera_source"] = str(payload.get("camera_source") or "").strip()
        if "items" not in incoming and not payload.get("copy_from"):
            # Blank telemetry for a new printer; the user maps its own sensors.
            # Use the default printer's item rows as the template.
            if printers and printers[0].get("items"):
                base["items"] = copy.deepcopy(printers[0]["items"])
            for it in base.get("items", []):
                it["entity"] = ""
                it["target_entity"] = ""
            base["progress_entity"] = ""
            base["stage_entity"] = ""
        base["channel_name"] = str(incoming.get("channel_name") or name).strip() or name
        printer = dict(base)
        printer["id"] = pid
        printer["name"] = name
        printers.append(printer)
        _save_printers(printers)
        return copy.deepcopy(printer)


def update_printer(printer_id, payload):
    payload = payload if isinstance(payload, dict) else {}
    with printers_lock:
        printers = list_printers()
        idx = next((i for i, p in enumerate(printers) if p["id"] == printer_id), None)
        if idx is None:
            raise PrinterError("printer not found", 404)
        cur = printers[idx]
        incoming = dict(payload)
        if isinstance(payload.get("layout"), dict):
            incoming.update(payload["layout"])
        merge_layout(cur, {k: v for k, v in incoming.items() if k not in META_KEYS + ("layout",)})
        if "name" in payload:
            name = str(payload.get("name") or "").strip()
            if name:
                cur["name"] = name
        printers[idx] = cur
        _save_printers(printers)
        return copy.deepcopy(cur)


def delete_printer(printer_id):
    with printers_lock:
        printers = list_printers()
        if not any(p["id"] == printer_id for p in printers):
            raise PrinterError("printer not found", 404)
        if len(printers) <= 1:
            raise PrinterError("cannot delete the last printer", 409)
        printers = [p for p in printers if p["id"] != printer_id]
        _save_printers(printers)
    with render_cond:
        printer_states.pop(printer_id, None)
    try:
        os.remove(overlay_path(printer_id))
    except OSError:
        pass
    # The default may have changed; refresh the legacy overlay mirror.
    return printers


def reorder_printers(order):
    with printers_lock:
        printers = list_printers()
        ids = [p["id"] for p in printers]
        if not isinstance(order, list) or sorted(order) != sorted(ids):
            raise PrinterError("order must list every printer id exactly once")
        by_id = {p["id"]: p for p in printers}
        printers = [by_id[i] for i in order]
        _save_printers(printers)
        return printers


# ---------------------------------------------------------------------------
# go2rtc config sync
# ---------------------------------------------------------------------------

_go2rtc_lock = threading.Lock()
_go2rtc_applied = {"streams": None}


def desired_go2rtc_streams():
    printers = list_printers()
    streams = {}
    for p in printers:
        streams[stream_name_for(p["id"])] = f"exec:/app/ffmpeg_wrapper.py {{output}} {p['id']}"
    if printers:
        alias_src = f"rtsp://127.0.0.1:8558/{stream_name_for(printers[0]['id'])}"
        legacy = legacy_stream_name()
        if legacy not in streams:
            streams[legacy] = alias_src
        if "printer_overlay" not in streams:
            streams["printer_overlay"] = alias_src
    return streams


def write_go2rtc_config(streams=None):
    streams = streams if streams is not None else desired_go2rtc_streams()
    lines = [
        "api:",
        '  listen: ":1988"',
        "rtsp:",
        '  listen: ":8558"',
        "webrtc:",
        '  listen: ""',
        "log:",
        "  level: info",
        "streams:",
    ]
    for name, src in streams.items():
        lines.append(f"  {json.dumps(name)}:")
        lines.append(f"    - {json.dumps(src)}")
    tmp = GO2RTC_CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, GO2RTC_CONFIG_PATH)


def _go2rtc_request(method, path):
    req = urllib.request.Request(GO2RTC_API + path, method=method)
    with urllib.request.urlopen(req, timeout=4) as r:
        return r.status, r.read()


def sync_go2rtc(force=False):
    """Write go2rtc config and, if the running streams differ, restart go2rtc so it reloads it.

    go2rtc refuses exec sources added through its API, so a restart is the reliable way.
    Unchanged stream sets never restart go2rtc.
    """
    with _go2rtc_lock:
        desired = desired_go2rtc_streams()
        write_go2rtc_config(desired)
        try:
            _, body = _go2rtc_request("GET", "/api/streams")
            live = json.loads(body.decode("utf-8") or "{}") or {}
        except Exception:
            # go2rtc not up yet (startup): it will read the file we just wrote.
            return False
        live_src = {}
        for name, info in live.items():
            prods = (info or {}).get("producers") or []
            live_src[name] = prods[0].get("url") if prods else None
        if not force and live_src == desired:
            return True
        try:
            _go2rtc_request("POST", "/api/restart")
            print(f"[scraper] go2rtc restarting with streams: {', '.join(desired)}", flush=True)
        except Exception as e:
            # go2rtc drops the connection while it restarts; only report real failures.
            if isinstance(e, urllib.error.HTTPError):
                print(f"[scraper] go2rtc restart failed: {e}", file=sys.stderr, flush=True)
        return True


def go2rtc_watchdog():
    """Re-apply streams if go2rtc restarted and lost API-created streams."""
    while True:
        time.sleep(10)
        try:
            sync_go2rtc()
        except Exception as e:
            print(f"[scraper] go2rtc sync error: {e}", file=sys.stderr, flush=True)


def fetch_entity(entity_id, token):
    if not entity_id:
        return None
    req = urllib.request.Request(
        f"{SUPERVISOR_API}/{entity_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            val = data.get("state")
            if val in (None, "", "unknown", "unavailable"):
                return None
            unit = (data.get("attributes") or {}).get("unit_of_measurement", "")
            return str(val).strip(), str(unit).strip()
    except Exception:
        return None


def fetch_all_entities(token):
    req = urllib.request.Request(SUPERVISOR_API, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=6) as resp:
        states = json.loads(resp.read().decode("utf-8"))
    out = []
    for s in states:
        eid = s.get("entity_id", "")
        if not eid.startswith(("sensor.", "binary_sensor.", "camera.", "number.", "switch.", "select.")):
            continue
        attrs = s.get("attributes") or {}
        out.append({
            "entity_id": eid,
            "name": attrs.get("friendly_name", eid),
            "state": s.get("state", ""),
            "unit": attrs.get("unit_of_measurement", ""),
        })
    out.sort(key=lambda x: x["entity_id"])
    return out


def fetch_camera_snapshot(camera_source, token):
    headers = {"Authorization": f"Bearer {token}"}
    if "://" in camera_source:
        req = urllib.request.Request(camera_source)
        with urllib.request.urlopen(req, timeout=6) as r:
            return r.read()
    # Try Core directly via access_token, fallback to Supervisor proxy
    try:
        req = urllib.request.Request("http://supervisor/core/info", headers=headers)
        with urllib.request.urlopen(req, timeout=3) as r:
            info = json.loads(r.read().decode("utf-8")).get("data") or {}
        port = int(info.get("port") or 8123)
        scheme = "https" if info.get("ssl") else "http"
        req2 = urllib.request.Request(f"{SUPERVISOR_API}/{camera_source}", headers=headers)
        with urllib.request.urlopen(req2, timeout=3) as r:
            st = json.loads(r.read().decode("utf-8"))
        tok = (st.get("attributes") or {}).get("access_token")
        if tok:
            with urllib.request.urlopen(f"{scheme}://homeassistant:{port}/api/camera_proxy/{camera_source}?token={tok}", timeout=5) as r:
                return r.read()
    except Exception:
        pass
    req = urllib.request.Request(f"http://supervisor/core/api/camera_proxy/{camera_source}", headers=headers)
    with urllib.request.urlopen(req, timeout=6) as r:
        return r.read()


def fmt_num(raw):
    try:
        num = float(raw)
        if abs(num - round(num)) < 0.05:
            return str(int(round(num)))
        return f"{num:.1f}"
    except ValueError:
        return raw


def format_duration(raw, unit):
    try:
        val = float(raw)
    except ValueError:
        return raw
    u = unit.lower()
    if u in ("h", "hr", "hrs", "hour", "hours"):
        mins = int(round(val * 60))
    elif u in ("s", "sec", "secs", "second", "seconds"):
        mins = int(round(val / 60))
    else:
        mins = int(round(val))
    if mins <= 0:
        return "0m"
    h, m = divmod(mins, 60)
    if h > 0:
        return f"{h}h {m:02d}m"
    return f"{m}m"


def format_item_value(item, token):
    cur = fetch_entity(item.get("entity"), token)
    tgt = fetch_entity(item.get("target_entity"), token) if item.get("target_entity") else None
    fmt = item.get("format", "auto")

    if cur is None:
        return "--"

    raw, unit = cur
    if fmt == "temp":
        u = unit or "°C"
        c_s = fmt_num(raw)
        if tgt is not None:
            return f"{c_s}/{fmt_num(tgt[0])}{u}"
        return f"{c_s}{u}"
    if fmt == "percent":
        return f"{fmt_num(raw)}%"
    if fmt == "ratio":
        c_s = fmt_num(raw)
        if tgt is not None:
            return f"{c_s}/{fmt_num(tgt[0])}"
        return c_s
    if fmt == "duration":
        return format_duration(raw, unit)
    if fmt == "status":
        return raw.replace("_", " ").strip().title()
    # auto
    if unit in ("°C", "°F", "C", "F"):
        c_s = fmt_num(raw)
        return f"{c_s}/{fmt_num(tgt[0])}{unit}" if tgt else f"{c_s}{unit}"
    if unit == "%":
        return f"{fmt_num(raw)}%"
    val_s = fmt_num(raw) if raw.replace(".", "", 1).replace("-", "", 1).isdigit() else raw.replace("_", " ").title()
    if tgt is not None:
        return f"{val_s}/{fmt_num(tgt[0])}{(' ' + unit) if unit else ''}"
    return f"{val_s}{(' ' + unit) if unit else ''}"


def get_font(path, size):
    try:
        return ImageFont.truetype(path, size)
    except Exception:
        return ImageFont.load_default()


def fill_color(bar_rgb, prog_pct):
    if prog_pct is not None and prog_pct >= 100 and tuple(bar_rgb) == DEFAULT_BAR_RGB:
        return (96, 165, 250, 245)
    return tuple(bar_rgb) + (245,)


def clamp(v, lo, hi):
    if lo > hi:
        return (lo + hi) / 2
    return max(lo, min(hi, v))


def render_overlay(layout, token, publish=True, printer_id=None):
    font_size = max(12, min(48, int(layout.get("font_size", 24))))
    box_opacity = max(0, min(100, int(layout.get("box_opacity", 68))))
    box_alpha = int(round(box_opacity * 2.55))
    bar_side = layout.get("progress_bar_side") or layout.get("progress_bar_position") or "right"
    if bar_side not in BAR_POSITIONS:
        bar_side = "right"
    bar_backdrop = bool(layout.get("progress_bar_backdrop", False))
    label_pos = str(layout.get("progress_label_position", "end") or "end").strip().lower()
    if label_pos not in LABEL_POSITIONS:
        label_pos = "end"
    bar_rgb = parse_hex_color(layout.get("progress_bar_color"), "#34D399")
    hide_when_idle = bool(layout.get("hide_when_idle", True))

    # Fetch progress percentage
    prog_pct = None
    if bar_side != "off" and layout.get("progress_entity"):
        p_tup = fetch_entity(layout.get("progress_entity"), token)
        if p_tup is not None:
            try:
                prog_pct = max(0.0, min(100.0, float(p_tup[0])))
            except ValueError:
                prog_pct = None

    # Fetch stage entity for hide_when_idle
    stage_entity = resolve_stage_entity(layout)
    stage_raw = ""
    if stage_entity:
        st_tup = fetch_entity(stage_entity, token)
        if st_tup is not None:
            stage_raw = str(st_tup[0] or "").strip()
    stage_norm = stage_raw.lower()
    is_idle = False
    if hide_when_idle:
        if stage_entity:
            if stage_norm in IDLE_STAGES:
                is_idle = True
        elif prog_pct is None or prog_pct <= 0:
            is_idle = True

    show_bar = (bar_side != "off") and (not is_idle)

    # Group enabled items by slot
    slot_lines = {s: [] for s in SLOTS}
    for item in layout.get("items", []):
        if not item.get("enabled", True):
            continue
        pos = item.get("position", "top_right")
        if pos not in slot_lines:
            continue
        item_id = str(item.get("id") or "").strip().lower()
        label = (item.get("label") or "").strip()
        if is_idle and (item_id in IDLE_HIDDEN_IDS or label.lower() in IDLE_HIDDEN_LABELS):
            continue
        val_str = format_item_value(item, token)
        slot_lines[pos].append((item_id, label, val_str))

    # bottom_left: ETA on the top line, Layer on the bottom line (Layer sits on the bottom edge).
    bl = slot_lines["bottom_left"]
    eta_rows = [r for r in bl if r[0] == "eta"]
    layer_rows = [r for r in bl if r[0] == "layer"]
    if eta_rows and layer_rows:
        first_idx = min(bl.index(eta_rows[0]), bl.index(layer_rows[0]))
        rest = [r for r in bl if r[0] not in ("eta", "layer")]
        slot_lines["bottom_left"] = rest[:first_idx] + eta_rows + layer_rows + rest[first_idx:]
    slot_lines = {k: [(lbl, val) for _, lbl, val in v] for k, v in slot_lines.items()}

    slot_texts = {
        s: "\n".join(f"{lbl}: {val}" if lbl else val for lbl, val in slot_lines[s]) for s in SLOTS
    }
    if publish:
        # Atomically write per-slot textfiles
        for s in SLOTS:
            tmp = f"/tmp/overlay_{s}.txt.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(slot_texts[s])
            os.replace(tmp, f"/tmp/overlay_{s}.txt")

    # Render 1280x720 RGBA HUD canvas
    img = Image.new("RGBA", (CANVAS_W, CANVAS_H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    font_val = get_font(FONT_BOLD_PATH, font_size)
    font_lbl = get_font(FONT_REG_PATH, max(12, int(round(font_size * 0.86))))
    font_pct = get_font(FONT_BOLD_PATH, max(14, int(round(font_size * 0.82))))

    text_style = layout.get("text_style", "outline")
    if text_style not in ("outline", "backdrop"):
        text_style = "outline"
    tabular_mode = normalize_tabular_mode(layout.get("tabular_labels", "shared"))
    label_order = layout.get("label_order", "value_first")
    if label_order not in ("value_first", "label_first"):
        label_order = "value_first"
    try:
        outline_width = max(0, min(8, int(layout.get("outline_width", 3))))
    except (TypeError, ValueError):
        outline_width = 3
    text_rgb = parse_hex_color(layout.get("text_color"), "#FFFFFF")
    outline_rgb = parse_hex_color(layout.get("outline_color"), "#000000")

    bg_fill = (14, 17, 23, box_alpha)
    border_col = (255, 255, 255, min(55, box_alpha))
    if text_style == "outline":
        lbl_col = text_rgb + (255,)
        val_col = text_rgb + (255,)
        stroke_kw = {"stroke_width": outline_width, "stroke_fill": outline_rgb + (255,)}
    else:
        lbl_col = (203, 213, 225, 235)
        val_col = (255, 255, 255, 255)
        stroke_kw = {}

    margin_x = 20
    margin_y = 18
    bar_clearance = 68

    left_margin = margin_x + (bar_clearance if (show_bar and bar_side == "left") else 0)
    right_margin = margin_x + (bar_clearance if (show_bar and bar_side == "right") else 0)

    # 1. Draw vertical progress bar (right or left)
    if show_bar and bar_side in ("right", "left"):
        ref = draw.textbbox((0, 0), "100%", font=font_pct)
        ref_w = ref[2] - ref[0]
        text_pad = 3
        pill_w = ref_w + 2 * text_pad
        try:
            bar_w = max(4, min(pill_w - 8, int(layout.get("progress_bar_width", 18))))
        except (TypeError, ValueError):
            bar_w = 18
        try:
            bar_radius = max(0, min(bar_w / 2, float(layout.get("progress_bar_radius", 5))))
        except (TypeError, ValueError):
            bar_radius = 5
        try:
            pill_radius = max(0, min(pill_w // 2, int(layout.get("progress_backdrop_radius", 9))))
        except (TypeError, ValueError):
            pill_radius = 9
        bar_margin = (pill_w - bar_w) / 2
        edge_inset = 10

        if bar_side == "right":
            px1 = CANVAS_W - edge_inset
            px0 = px1 - pill_w
        else:
            px0 = edge_inset
            px1 = px0 + pill_w
        cx = (px0 + px1) / 2

        clearance = int(round(edge_inset + pill_w + 12))
        if bar_side == "right":
            right_margin = max(right_margin, clearance)
        else:
            left_margin = max(left_margin, clearance)

        pct_text = f"{int(round(prog_pct))}%" if prog_pct is not None else "--%"
        pb = draw.textbbox((0, 0), pct_text, font=font_pct)
        ph = pb[3] - pb[1]

        py0 = 18
        label_gap = pb[1] + ph + 14
        end_margin = bar_margin if bar_backdrop else 4
        if label_pos == "end":
            bar_top = py0 + label_gap
            bar_bot = CANVAS_H - 24 - end_margin
        elif label_pos == "start":
            bar_top = py0 + end_margin
            bar_bot = CANVAS_H - 24 - label_gap
        else:
            bar_top = py0 + end_margin
            bar_bot = CANVAS_H - 24 - end_margin
        bar_h = bar_bot - bar_top
        if label_pos == "start":
            # Mirror of the "end" layout: same gap between bar end and backdrop end.
            py1 = CANVAS_H - 24 + (bar_margin - end_margin)
        else:
            py1 = bar_bot + bar_margin
        py0_box = py0 if label_pos == "end" else py0 - (bar_margin - end_margin)

        bx0 = cx - bar_w / 2
        bx1 = cx + bar_w / 2

        if bar_backdrop:
            draw.rounded_rectangle([px0, py0_box, px1, py1], radius=pill_radius, fill=bg_fill, outline=border_col, width=1)
            draw.rounded_rectangle([bx0, bar_top, bx1, bar_bot], radius=bar_radius, fill=(255, 255, 255, 36))
            fill_h = 0
            if prog_pct is not None and prog_pct > 0:
                fill_h = max(bar_w, int(round(bar_h * (prog_pct / 100.0))))
                fy0 = max(bar_top, bar_bot - fill_h)
                draw.rounded_rectangle([bx0, fy0, bx1, bar_bot], radius=bar_radius, fill=fill_color(bar_rgb, prog_pct))
        else:
            # Outline style: no tall backdrop box; crisp black outline on % text and bar track
            pct_stroke_w = max(2, outline_width) if text_style == "outline" else 2
            pct_stroke = {"stroke_width": pct_stroke_w, "stroke_fill": outline_rgb + (255,)}
            # Dark translucent track
            draw.rounded_rectangle([bx0, bar_top, bx1, bar_bot], radius=bar_radius, fill=(0, 0, 0, 120))
            # Active fill inside track
            fill_h = 0
            if prog_pct is not None and prog_pct > 0:
                fill_h = max(bar_w, int(round(bar_h * (prog_pct / 100.0))))
                fy0 = max(bar_top, bar_bot - fill_h)
                draw.rounded_rectangle([bx0 + 1, fy0 + 1, bx1 - 1, bar_bot - 1], radius=max(1, bar_radius - 1), fill=fill_color(bar_rgb, prog_pct))
            # Crisp 2px outer black border on top so edges stay razor-sharp
            draw.rounded_rectangle([bx0, bar_top, bx1, bar_bot], radius=bar_radius, fill=None, outline=outline_rgb + (235,), width=2)

        # Percentage label
        if label_pos != "off":
            half = ph / 2
            if label_pos == "end":
                ly = py0 + 10 - pb[1]
                anchor = "mt"
            elif label_pos == "start":
                ly = bar_bot + 14 - pb[1]
                anchor = "mt"
            elif label_pos == "middle":
                ly = (bar_top + bar_bot) / 2
                anchor = "mm"
            else:  # follow: centered on the fill edge, kept inside the bar
                edge = bar_bot - fill_h
                ly = clamp(edge, bar_top + half + 2, bar_bot - half - 2)
                anchor = "mm"
            if bar_backdrop and label_pos in ("end", "start"):
                draw.text((cx, ly), pct_text, font=font_pct, fill=val_col, anchor=anchor)
            else:
                pct_stroke_w = max(2, outline_width) if text_style == "outline" else 2
                draw.text((cx, ly), pct_text, font=font_pct, fill=text_rgb + (255,), anchor=anchor,
                          stroke_width=pct_stroke_w, stroke_fill=outline_rgb + (255,))

    top_push = 0
    bottom_push = 0

    # 1b. Draw horizontal progress bar (top or bottom)
    if show_bar and bar_side in ("top", "bottom"):
        ref = draw.textbbox((0, 0), "100%", font=font_pct)
        ref_w = ref[2] - ref[0]
        ref_h = ref[3] - ref[1]
        try:
            bar_t = max(4, min(60, int(layout.get("progress_bar_width", 18))))
        except (TypeError, ValueError):
            bar_t = 18
        try:
            bar_radius = max(0, min(bar_t / 2, float(layout.get("progress_bar_radius", 5))))
        except (TypeError, ValueError):
            bar_radius = 5
        pad = max(6, int(round(bar_t * 0.45)))
        gap = 14
        edge_inset = 10
        side_inset = margin_x

        pct_text = f"{int(round(prog_pct))}%" if prog_pct is not None else "--%"
        pb = draw.textbbox((0, 0), pct_text, font=font_pct)
        pct_h = pb[3] - pb[1]

        if bar_backdrop:
            pill_h = max(bar_t, ref_h) + 2 * pad
            pill_x0 = side_inset
            pill_x1 = CANVAS_W - side_inset
            inner_x0 = pill_x0 + pad + 4
            inner_x1 = pill_x1 - pad - 4
        else:
            pill_h = max(bar_t, ref_h + 2 * max(2, outline_width))
            pill_x0 = side_inset
            pill_x1 = CANVAS_W - side_inset
            inner_x0 = pill_x0 + 2
            inner_x1 = pill_x1 - 2

        if bar_side == "top":
            pill_y0 = edge_inset
            pill_y1 = pill_y0 + pill_h
        else:
            pill_y1 = CANVAS_H - edge_inset
            pill_y0 = pill_y1 - pill_h
        cy = (pill_y0 + pill_y1) / 2

        # end: label right of the bar; start: label left of the bar; otherwise bar uses full width
        if label_pos == "end":
            bx0 = inner_x0
            bx1 = inner_x1 - ref_w - gap
        elif label_pos == "start":
            bx0 = inner_x0 + ref_w + gap
            bx1 = inner_x1
        else:
            bx0 = inner_x0
            bx1 = inner_x1
        by0 = cy - bar_t / 2
        by1 = cy + bar_t / 2

        if bar_backdrop:
            try:
                pill_radius = max(0, min(pill_h / 2, int(layout.get("progress_backdrop_radius", 9))))
            except (TypeError, ValueError):
                pill_radius = 9
            draw.rounded_rectangle([pill_x0, pill_y0, pill_x1, pill_y1], radius=pill_radius, fill=bg_fill, outline=border_col, width=1)
            draw.rounded_rectangle([bx0, by0, bx1, by1], radius=bar_radius, fill=(255, 255, 255, 36))
            fill_w = 0
            if prog_pct is not None and prog_pct > 0:
                fill_w = max(bar_t, int(round((bx1 - bx0) * (prog_pct / 100.0))))
                draw.rounded_rectangle([bx0, by0, min(bx1, bx0 + fill_w), by1], radius=bar_radius, fill=fill_color(bar_rgb, prog_pct))
        else:
            pct_stroke_w = max(2, outline_width) if text_style == "outline" else 2
            pct_stroke = {"stroke_width": pct_stroke_w, "stroke_fill": outline_rgb + (255,)}
            draw.rounded_rectangle([bx0, by0, bx1, by1], radius=bar_radius, fill=(0, 0, 0, 120))
            fill_w = 0
            if prog_pct is not None and prog_pct > 0:
                fill_w = max(bar_t, int(round((bx1 - bx0) * (prog_pct / 100.0))))
                fx1 = min(bx1, bx0 + fill_w)
                draw.rounded_rectangle([bx0 + 1, by0 + 1, fx1 - 1, by1 - 1], radius=max(1, bar_radius - 1), fill=fill_color(bar_rgb, prog_pct))
            draw.rounded_rectangle([bx0, by0, bx1, by1], radius=bar_radius, fill=None, outline=outline_rgb + (235,), width=2)

        # Percentage label, vertically centered on the bar centerline
        if label_pos != "off":
            half_w = (pb[2] - pb[0]) / 2
            if label_pos == "end":
                lx, anchor = inner_x1, "rm"
            elif label_pos == "start":
                lx, anchor = inner_x0, "lm"
            elif label_pos == "middle":
                lx, anchor = (bx0 + bx1) / 2, "mm"
            else:  # follow
                lx = clamp(bx0 + fill_w, bx0 + half_w + 2, bx1 - half_w - 2)
                anchor = "mm"
            if bar_backdrop and label_pos in ("end", "start"):
                draw.text((lx, cy), pct_text, font=font_pct, fill=val_col, anchor=anchor)
            else:
                pct_stroke_w = max(2, outline_width) if text_style == "outline" else 2
                draw.text((lx, cy), pct_text, font=font_pct, fill=text_rgb + (255,), anchor=anchor,
                          stroke_width=pct_stroke_w, stroke_fill=outline_rgb + (255,))

        # Push text on the same edge away from the bar footprint, with breathing room.
        if bar_side == "top":
            top_push = int(round(pill_y1 + 12))
        else:
            bottom_push = int(round(CANVAS_H - pill_y0 + 12))

    # 2. Measure all non-empty slots first (needed for shared label column mode)
    pad_x = 16
    pad_y = 10
    line_gap = max(6, int(round(font_size * 0.3)))
    lbl_gap = 10

    slot_measured = {}
    for slot in SLOTS:
        lines = slot_lines[slot]
        if not lines:
            continue
        measured = []
        max_w = 0
        total_h = 0
        for idx, (lbl, val) in enumerate(lines):
            vb = draw.textbbox((0, 0), val, font=font_val)
            vw, vh = vb[2] - vb[0], vb[3] - vb[1]
            if lbl:
                lb = draw.textbbox((0, 0), lbl, font=font_lbl)
                lw, lh = lb[2] - lb[0], lb[3] - lb[1]
                row_w = lw + lbl_gap + vw
                row_h = max(lh, vh)
            else:
                lw, lh = 0, 0
                row_w = vw
                row_h = vh
            measured.append((lbl, val, lw, lh, vw, vh, row_w, row_h))
            max_w = max(max_w, row_w)
            total_h += row_h + (line_gap if idx > 0 else 0)
        slot_measured[slot] = (measured, max_w, total_h)

    # Compute shared value-column widths per side for tabular_mode == "shared"
    shared_vw = {"left": 0, "right": 0, "center": 0}
    shared_lw = {"left": 0, "right": 0, "center": 0}
    shared_labeled_count = {"left": 0, "right": 0, "center": 0}
    for slot, (measured, _, _) in slot_measured.items():
        side = "left" if slot.endswith("_left") else ("right" if slot.endswith("_right") else "center")
        for m in measured:
            if m[0]:
                shared_labeled_count[side] += 1
                shared_vw[side] = max(shared_vw[side], m[4])
                shared_lw[side] = max(shared_lw[side], m[2])

    # 3. Draw non-empty corner / center slots
    for slot in SLOTS:
        if slot not in slot_measured:
            continue
        measured, max_w, total_h = slot_measured[slot]
        side = "left" if slot.endswith("_left") else ("right" if slot.endswith("_right") else "center")
        slot_labeled = sum(1 for m in measured if m[0])

        use_shared = (tabular_mode == "shared" and label_order == "value_first" and shared_labeled_count[side] > 1 and slot_labeled > 0)
        use_corner = (tabular_mode == "corner" and label_order == "value_first" and slot_labeled > 1)

        if use_shared:
            col_vw = shared_vw[side]
            col_lw = max(m[2] for m in measured if m[0])
            tab_w = col_vw + lbl_gap + col_lw
            max_w = max(max_w, tab_w)
        elif use_corner:
            col_vw = max(m[4] for m in measured if m[0])
            col_lw = max(m[2] for m in measured if m[0])
            tab_w = col_vw + lbl_gap + col_lw
            max_w = max(max_w, tab_w)
        else:
            col_vw = 0
            tab_w = 0

        box_w = max_w + pad_x * 2
        box_h = total_h + pad_y * 2

        if slot.endswith("_left"):
            x0 = left_margin
        elif slot.endswith("_right"):
            x0 = CANVAS_W - right_margin - box_w
        else:
            x0 = (CANVAS_W - box_w) // 2

        if slot.startswith("top_"):
            y0 = max(margin_y, top_push)
        else:
            y0 = CANVAS_H - max(margin_y, bottom_push) - box_h

        if text_style == "backdrop":
            draw.rounded_rectangle([x0, y0, x0 + box_w, y0 + box_h], radius=10, fill=bg_fill, outline=border_col, width=1)

        cy = y0 + pad_y
        for lbl, val, lw, lh, vw, vh, row_w, row_h in measured:
            if slot.endswith("_right"):
                rx = x0 + box_w - pad_x - row_w
            elif slot.endswith("_center"):
                rx = x0 + (box_w - row_w) // 2
            else:
                rx = x0 + pad_x

            if lbl and label_order == "value_first" and (use_shared or use_corner):
                if slot.endswith("_right"):
                    vx = x0 + box_w - pad_x - tab_w
                elif slot.endswith("_center"):
                    vx = x0 + (box_w - tab_w) // 2
                else:
                    vx = x0 + pad_x
                draw.text((vx, cy + (row_h - vh) // 2), val, font=font_val, fill=val_col, **stroke_kw)
                draw.text((vx + col_vw + lbl_gap, cy + (row_h - lh) // 2), lbl, font=font_lbl, fill=lbl_col, **stroke_kw)
            elif lbl and label_order == "value_first":
                draw.text((rx, cy + (row_h - vh) // 2), val, font=font_val, fill=val_col, **stroke_kw)
                draw.text((rx + vw + lbl_gap, cy + (row_h - lh) // 2), lbl, font=font_lbl, fill=lbl_col, **stroke_kw)
            elif lbl:
                draw.text((rx, cy + (row_h - lh) // 2), lbl, font=font_lbl, fill=lbl_col, **stroke_kw)
                draw.text((rx + lw + lbl_gap, cy + (row_h - vh) // 2), val, font=font_val, fill=val_col, **stroke_kw)
            else:
                draw.text((rx, cy + (row_h - vh) // 2), val, font=font_val, fill=val_col, **stroke_kw)
            cy += row_h + line_gap

    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=1)
    png_bytes = buf.getvalue()

    if not publish:
        # Draft preview: never touch the live overlay, text files, or status.
        return png_bytes

    if printer_id is None:
        printer_id = default_printer_id()
    png_path = overlay_path(printer_id)
    tmp_png = png_path + ".tmp"
    with open(tmp_png, "wb") as f:
        f.write(png_bytes)
    os.replace(tmp_png, png_path)
    if printer_id == default_printer_id():
        # Legacy path kept for the default printer.
        tmp_legacy = OVERLAY_PNG_PATH + ".tmp"
        with open(tmp_legacy, "wb") as f:
            f.write(png_bytes)
        os.replace(tmp_legacy, OVERLAY_PNG_PATH)

    with render_cond:
        st = printer_states.setdefault(printer_id, new_state())
        st["png"] = png_bytes
        st["slots"] = slot_texts
        st["progress_pct"] = prog_pct
        st["is_idle"] = is_idle
        st["stage"] = stage_raw
        st["updated_at"] = time.time()
        st["version"] += 1
        if printer_id == default_printer_id():
            latest_state.update(st)
        render_cond.notify_all()

    return slot_texts, prog_pct


def poll_loop(token):
    next_due = {}
    while True:
        now = time.monotonic()
        printers = list_printers()
        ids = {p["id"] for p in printers}
        for pid in list(next_due):
            if pid not in ids:
                next_due.pop(pid, None)
        for p in printers:
            pid = p["id"]
            if now < next_due.get(pid, 0):
                continue
            interval = max(1, int(p.get("poll_interval", 5) or 5))
            next_due[pid] = now + interval
            try:
                render_overlay(p, token, printer_id=pid)
            except Exception as e:
                print(f"[scraper] poll error ({pid}): {e}", file=sys.stderr, flush=True)
        time.sleep(0.5)


def get_go2rtc_streams():
    try:
        with urllib.request.urlopen("http://127.0.0.1:1988/api/streams", timeout=2) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return {}


def host_only(value):
    """Hostname from a bare host, host:port, or URL; any port is dropped. IPv6 is bracketed."""
    value = (value or "").strip()
    if not value:
        return ""
    if "://" not in value:
        if value.count(":") > 1 and not value.startswith("["):
            return f"[{value.split('/')[0]}]"  # bare IPv6
        # Give urlparse a scheme so "host:8123" is not read as scheme "host".
        value = "//" + value
    try:
        host = urlparse(value).hostname or ""
    except ValueError:
        return ""
    return f"[{host}]" if ":" in host else host


def supervisor_get(path, token):
    req = urllib.request.Request(
        f"http://supervisor/{path}",
        headers={"Authorization": f"Bearer {token}"},
    )
    with urllib.request.urlopen(req, timeout=5) as r:
        data = json.loads(r.read().decode("utf-8"))
    if isinstance(data, dict) and isinstance(data.get("data"), dict):
        return data["data"]
    return data if isinstance(data, dict) else {}


_local_host_cache = {"host": "", "expires": 0.0}
_local_host_lock = threading.Lock()
LOCAL_HOST_TTL = 300


def discover_local_host(token):
    """HA Local network host: internal_url, else reverse DNS of the LAN IPv4, else the LAN IPv4."""
    try:
        host = host_only(supervisor_get("core/api/config", token).get("internal_url") or "")
        if host:
            return host
    except Exception:
        pass

    ipv4 = ""
    try:
        interfaces = supervisor_get("network/info", token).get("interfaces") or []
        chosen = next((i for i in interfaces if i.get("primary")), None) or next(
            (i for i in interfaces if i.get("connected")), None
        )
        addresses = ((chosen or {}).get("ipv4") or {}).get("address") or []
        if addresses:
            ipv4 = addresses[0].split("/")[0]
    except Exception:
        pass

    if ipv4:
        # PTR gives the LAN DNS name (hostname + local search domain) without hardcoding either.
        try:
            name = socket.gethostbyaddr(ipv4)[0].rstrip(".")
            if name and name != ipv4:
                return host_only(name)
        except Exception:
            pass
        return ipv4

    try:
        hostname = (supervisor_get("host/info", token).get("hostname") or "").strip()
        if hostname:
            return hostname
    except Exception:
        pass
    return ""


def local_host(token):
    now = time.time()
    with _local_host_lock:
        if _local_host_cache["host"] and now < _local_host_cache["expires"]:
            return _local_host_cache["host"]
    host = discover_local_host(token)
    if host:
        with _local_host_lock:
            _local_host_cache.update(host=host, expires=now + LOCAL_HOST_TTL)
    return host


_internal_host_cache = ""


def internal_host(token):
    """App's internal Docker hostname on the hassio network (e.g. local-printer-overlay)."""
    global _internal_host_cache
    if _internal_host_cache:
        return _internal_host_cache
    host = ""
    if token:
        try:
            host = (supervisor_get("addons/self/info", token).get("hostname") or "").strip()
        except Exception:
            host = ""
    if not host:
        # Supervisor sets the container hostname to the App's internal DNS name.
        host = socket.gethostname().strip()
    if host:
        _internal_host_cache = host
    return host


def merge_layout(current, incoming):
    """Apply validated fields from incoming onto current (in place) and return it."""
    if "progress_bar_position" in incoming and "progress_bar_side" not in incoming:
        incoming = dict(incoming, progress_bar_side=incoming["progress_bar_position"])
    for k in ("camera_source", "channel_name", "public_host", "progress_bar_side", "progress_entity", "stage_entity"):
        if k in incoming:
            current[k] = str(incoming[k]).strip()
    if current.get("progress_bar_side") not in BAR_POSITIONS:
        current["progress_bar_side"] = "right"
    for k in ("poll_interval", "output_fps", "font_size", "box_opacity"):
        if k in incoming:
            current[k] = int(incoming[k])
    for k in ("progress_bar_backdrop", "hide_when_idle"):
        if k in incoming:
            current[k] = bool(incoming[k])
    if "tabular_labels" in incoming:
        current["tabular_labels"] = normalize_tabular_mode(incoming["tabular_labels"])
    if incoming.get("hwaccel") in ("cpu", "vaapi", "nvenc"):
        current["hwaccel"] = incoming["hwaccel"]
    for k, lo, hi in (("progress_bar_width", 4, 80), ("progress_bar_radius", 0, 40), ("progress_backdrop_radius", 0, 40)):
        if k in incoming:
            current[k] = max(lo, min(hi, int(incoming[k])))
    if "outline_width" in incoming:
        current["outline_width"] = max(0, min(8, int(incoming["outline_width"])))
    if incoming.get("text_style") in ("outline", "backdrop"):
        current["text_style"] = incoming["text_style"]
    if incoming.get("label_order") in ("value_first", "label_first"):
        current["label_order"] = incoming["label_order"]
    if "progress_label_position" in incoming:
        lp = str(incoming["progress_label_position"] or "").strip().lower()
        current["progress_label_position"] = lp if lp in LABEL_POSITIONS else "end"
    for k in ("text_color", "outline_color", "progress_bar_color"):
        if k in incoming:
            current[k] = str(incoming[k]).strip()
    if "items" in incoming and isinstance(incoming["items"], list):
        clean_items = []
        for i, it in enumerate(incoming["items"]):
            pos = it.get("position", "top_right")
            if pos not in SLOTS:
                pos = "top_right"
            clean_items.append({
                "id": str(it.get("id") or f"item_{i}"),
                "enabled": bool(it.get("enabled", True)),
                "position": pos,
                "label": str(it.get("label") or "").strip(),
                "entity": str(it.get("entity") or "").strip(),
                "target_entity": str(it.get("target_entity") or "").strip(),
                "format": str(it.get("format") or "auto").strip(),
            })
        current["items"] = clean_items
    return current


class Handler(BaseHTTPRequestHandler):
    token = ""

    def send_bytes(self, code, content_type, data, extra_headers=None):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, code, obj):
        self.send_bytes(code, "application/json; charset=utf-8", json.dumps(obj).encode("utf-8"))

    def resolve_host(self, layout):
        # Explicit public_host wins; otherwise HA's Local network host.
        configured = host_only(layout.get("public_host"))
        if configured:
            return configured
        discovered = local_host(self.token)
        if discovered:
            return discovered
        # Last resort: the host the client used (Ingress UI falls back to window.location too).
        req_host = self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or "127.0.0.1"
        return host_only(req_host.split(",")[0]) or "127.0.0.1"

    def stream_urls(self, layout, stream_name=None):
        host = self.resolve_host(layout)
        stream_name = stream_name or layout.get("stream_name", "printer_overlay")
        return host, {
            "m3u": f"http://{host}:8098/printer.m3u",
            "hls": f"http://{host}:1988/api/stream.m3u8?src={stream_name}",
            "mjpeg": f"http://{host}:1988/api/stream.mjpeg?src={stream_name}",
            "rtsp": f"rtsp://{host}:8558/{stream_name}",
        }

    def ha_camera_urls(self, layout, stream_name=None, snapshot_path="snapshot.jpg"):
        host = internal_host(self.token)
        stream_name = stream_name or layout.get("stream_name", "printer_overlay")
        return host, {
            "rtsp": f"rtsp://{host}:8558/{stream_name}",
            "snapshot": f"http://{host}:8098/{snapshot_path}",
        }

    # ----- printer helpers -------------------------------------------------

    def printer_view(self, p, printers):
        """Public description of a printer with its URLs."""
        pid = p["id"]
        is_default = bool(printers) and printers[0]["id"] == pid
        own_stream = stream_name_for(pid)
        host, urls = self.stream_urls(p, own_stream)
        ihost, ha = self.ha_camera_urls(p, own_stream, f"snapshot/{pid}.jpg")
        out = {
            "id": pid,
            "name": p.get("name") or pid,
            "default": is_default,
            "stream": own_stream,
            "layout": {k: v for k, v in p.items() if k not in META_KEYS},
            "urls": urls,
            "snapshot": f"http://{host}:8098/snapshot/{pid}.jpg",
            "internal_host": ihost,
            "ha_camera": ha,
        }
        if is_default:
            legacy = legacy_stream_name()
            out["legacy"] = {
                "stream": legacy,
                "rtsp": f"rtsp://{ihost}:8558/{legacy}",
                "snapshot": f"http://{ihost}:8098/snapshot.jpg",
            }
        return out

    def printers_payload(self):
        printers = list_printers()
        return {
            "printers": [self.printer_view(p, printers) for p in printers],
            "default": printers[0]["id"] if printers else "",
            "legacy_stream": legacy_stream_name(),
            "internal_host": internal_host(self.token),
        }

    def read_json_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length > 0 else b"{}"
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except Exception:
            raise PrinterError("invalid JSON")
        return data if isinstance(data, dict) else {}

    def query_params(self, query):
        from urllib.parse import parse_qs
        return {k: v[-1] for k, v in parse_qs(query).items()}

    def overlay_bytes_for(self, pid):
        with state_lock:
            st = printer_states.get(pid) or {}
            data = st.get("png", b"")
        if not data:
            try:
                with open(overlay_path(pid), "rb") as f:
                    data = f.read()
            except OSError:
                data = b""
        return data

    def compose_snapshot(self, printer, overlay_png):
        raw_bytes = fetch_camera_snapshot(printer.get("camera_source") or "", self.token)
        base = Image.open(io.BytesIO(raw_bytes))
        base.load()
        base = base.convert("RGBA")
        if overlay_png:
            ov = Image.open(io.BytesIO(overlay_png)).convert("RGBA")
            if ov.size != base.size:
                ov = ov.resize(base.size, Image.Resampling.LANCZOS)
            base = Image.alpha_composite(base, ov)
        out = io.BytesIO()
        base.convert("RGB").save(out, format="JPEG", quality=88)
        return out.getvalue()

    def serve_snapshot(self, printer_id):
        # Lightweight still for Home Assistant camera thumbnails: one JPEG from the source
        # camera with the current overlay composited. Never starts the ffmpeg encoder.
        printer = resolve_printer(printer_id)
        if printer is None:
            self.send_bytes(404, "text/plain; charset=utf-8", b"printer not found\n")
            return
        pid = printer["id"]
        try:
            ov = self.overlay_bytes_for(pid)
            if not ov:
                try:
                    ov = render_overlay(printer, self.token, publish=False)
                except Exception:
                    ov = b""
            jpeg = self.compose_snapshot(printer, ov)
        except Exception as e:
            self.send_bytes(502, "text/plain; charset=utf-8", f"camera unavailable: {e}\n".encode("utf-8"))
            return
        self.send_bytes(200, "image/jpeg", jpeg)

    def after_printers_changed(self, rerender=None):
        sync_go2rtc()
        if rerender:
            p = get_printer(rerender)
            if p:
                try:
                    render_overlay(p, self.token, printer_id=p["id"])
                except Exception as e:
                    print(f"[scraper] render error ({p['id']}): {e}", file=sys.stderr, flush=True)
        # Default printer may have changed: refresh the legacy mirror overlay.
        d = resolve_printer(None)
        if d and d["id"] != rerender:
            try:
                render_overlay(d, self.token, printer_id=d["id"])
            except Exception:
                pass

    @staticmethod
    def split_printer_path(path):
        """Return (pid, tail) for /api/printers/<pid>[/<tail>] or None."""
        from urllib.parse import unquote
        parts = [unquote(x) for x in path.strip("/").split("/")]
        if len(parts) < 2 or parts[0] != "api" or parts[1] != "printers":
            return None
        if len(parts) == 2:
            return "", ""
        return parts[2], "/".join(parts[3:])

    # ----- GET -------------------------------------------------------------

    def do_GET(self):
        raw_path = self.path
        path, _, query = raw_path.partition("?")

        if path in ("/", "/index.html"):
            with open(INDEX_PATH, "rb") as f:
                self.send_bytes(200, "text/html; charset=utf-8", f.read())
            return

        if path in ("/printer.m3u", "/playlist.m3u"):
            printers = list_printers()
            mjpeg = "format=mjpeg" in query
            lines = ["#EXTM3U"]
            for i, p in enumerate(printers):
                host = self.resolve_host(p)
                # The default printer keeps the legacy stream name in the playlist.
                stream = legacy_stream_name() if i == 0 else stream_name_for(p["id"])
                if mjpeg:
                    stream_url = f"http://{host}:1988/api/stream.mjpeg?src={stream}"
                else:
                    stream_url = f"http://{host}:1988/api/stream.m3u8?src={stream}"
                channel = str(p.get("channel_name") or p.get("name") or p["id"]).replace('"', "'")
                tvg = "printer" if i == 0 else f"printer_{p['id']}"
                lines.append(f'#EXTINF:-1 tvg-id="{tvg}" tvg-name="{channel}" group-title="Cameras",{channel}')
                lines.append(stream_url)
            body = ("\n".join(lines) + "\n").encode("utf-8")
            self.send_bytes(200, "audio/x-mpegurl; charset=utf-8", body)
            return

        if path == "/overlay.png":
            self.send_bytes(200, "image/png", self.overlay_bytes_for(default_printer_id()))
            return

        if path.startswith("/overlay/") and path.endswith(".png"):
            from urllib.parse import unquote
            pid = unquote(path[len("/overlay/"):-4])
            if get_printer(pid) is None:
                self.send_error(404)
                return
            self.send_bytes(200, "image/png", self.overlay_bytes_for(pid))
            return

        if path == "/overlay.pngpipe" or (path.startswith("/overlay/") and path.endswith(".pngpipe")):
            pid = default_printer_id()
            if path != "/overlay.pngpipe":
                from urllib.parse import unquote
                pid = unquote(path[len("/overlay/"):-len(".pngpipe")])
                if get_printer(pid) is None:
                    self.send_error(404)
                    return
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                # Send 2 frames immediately so ffmpeg image2pipe finishes probing in <50ms
                init_data = self.overlay_bytes_for(pid)
                if init_data:
                    self.wfile.write(init_data)
                    self.wfile.write(init_data)
                    self.wfile.flush()
                while True:
                    with render_cond:
                        render_cond.wait(timeout=1.0)
                    data = self.overlay_bytes_for(pid)
                    if data:
                        self.wfile.write(data)
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            return

        if path == "/api/printers":
            self.send_json(200, self.printers_payload())
            return

        pp = self.split_printer_path(path)
        if pp and pp[0]:
            pid, tail = pp
            p = get_printer(pid)
            if p is None:
                self.send_json(404, {"error": "printer not found"})
                return
            if tail == "":
                self.send_json(200, self.printer_view(p, list_printers()))
                return
            if tail == "preview.jpg":
                try:
                    self.send_bytes(200, "image/jpeg", self.compose_snapshot(p, self.overlay_bytes_for(pid)))
                except Exception as e:
                    self.send_json(502, {"error": str(e)})
                return
            self.send_error(404)
            return

        if path == "/api/config":
            q = self.query_params(query)
            printer = resolve_printer(q.get("printer"))
            if printer is None:
                self.send_json(404, {"error": "printer not found"})
                return
            printers = list_printers()
            layout = {k: v for k, v in printer.items() if k not in META_KEYS}
            view = self.printer_view(printer, printers)
            host, urls = self.stream_urls(layout, legacy_stream_name() if view["default"] else view["stream"])
            self.send_json(200, {
                "layout": layout,
                "printer": {"id": printer["id"], "name": printer.get("name"), "default": view["default"]},
                "stream_host": host,
                "urls": urls,
                "internal_host": view["internal_host"],
                "ha_camera": view["ha_camera"],
            })
            return

        if path == "/api/entities":
            try:
                self.send_json(200, {"entities": fetch_all_entities(self.token)})
            except Exception as e:
                self.send_json(502, {"error": str(e)})
            return

        if path in ("/api/status", "/health"):
            streams = get_go2rtc_streams()
            q = self.query_params(query)
            printer = resolve_printer(q.get("printer"))
            if printer is None:
                self.send_json(404, {"error": "printer not found"})
                return
            printers = list_printers()
            layout = printer

            def stream_stat(name):
                sinfo = streams.get(name) or {}
                consumers = sinfo.get("consumers") or []
                producers = sinfo.get("producers") or []
                return len(consumers), any(bool(pr.get("medias")) for pr in producers)

            own = stream_name_for(printer["id"])
            n_cons, active = stream_stat(own)
            if printer["id"] == printers[0]["id"]:
                c2, a2 = stream_stat(legacy_stream_name())
                n_cons += c2
                active = active or a2
            with state_lock:
                st = printer_states.get(printer["id"]) or new_state()
                payload = {
                    "updated_at": st["updated_at"],
                    "progress_pct": st["progress_pct"],
                    "slots": st["slots"],
                    "active_transcoding": active,
                    "consumers": n_cons,
                    "is_idle": st.get("is_idle", False),
                    "stage": st.get("stage", ""),
                }
            payload["printer"] = printer["id"]
            payload["printers"] = [
                {"id": p["id"], "name": p.get("name"), "stream": stream_name_for(p["id"]),
                 "consumers": stream_stat(stream_name_for(p["id"]))[0]}
                for p in printers
            ]
            payload["streams"] = sorted(streams.keys())
            host, urls = self.stream_urls(layout, own)
            payload["stream_host"] = host
            payload["urls"] = urls
            self.send_json(200, payload)
            return

        if path == "/snapshot.jpg":
            self.serve_snapshot(None)
            return

        if path.startswith("/snapshot/") and path.endswith(".jpg"):
            from urllib.parse import unquote
            self.serve_snapshot(unquote(path[len("/snapshot/"):-4]))
            return

        if path == "/api/preview.jpg":
            q = self.query_params(query)
            printer = resolve_printer(q.get("printer"))
            if printer is None:
                self.send_json(404, {"error": "printer not found"})
                return
            try:
                self.send_bytes(200, "image/jpeg", self.compose_snapshot(printer, self.overlay_bytes_for(printer["id"])))
            except Exception as e:
                self.send_json(502, {"error": str(e)})
            return

        self.send_error(404)

    # ----- POST ------------------------------------------------------------

    def do_POST(self):
        path, _, query = self.path.partition("?")
        try:
            incoming = self.read_json_body()
        except PrinterError as e:
            self.send_json(400, {"error": str(e)})
            return
        q = self.query_params(query)

        if path == "/api/printers":
            try:
                p = add_printer(incoming)
            except PrinterError as e:
                self.send_json(e.code, {"error": str(e)})
                return
            self.after_printers_changed(p["id"])
            self.send_json(201, {"ok": True, "printer": self.printer_view(p, list_printers()), **self.printers_payload()})
            return

        if path == "/api/printers/order":
            try:
                reorder_printers(incoming.get("order"))
            except PrinterError as e:
                self.send_json(e.code, {"error": str(e)})
                return
            self.after_printers_changed()
            self.send_json(200, {"ok": True, **self.printers_payload()})
            return

        pp = self.split_printer_path(path)
        if pp and pp[0]:
            pid, tail = pp
            if tail == "":
                self.update_printer_request(pid, incoming)
                return
            if tail == "test":
                self.test_printer(pid, incoming)
                return
            if tail == "preview.jpg":
                self.draft_preview(pid, incoming)
                return
            self.send_error(404)
            return

        if path == "/api/preview.jpg":
            pid = incoming.get("printer") or q.get("printer")
            self.draft_preview(pid, incoming)
            return

        if path == "/api/config":
            pid = incoming.get("printer") if isinstance(incoming.get("printer"), str) else q.get("printer")
            printer = resolve_printer(pid)
            if printer is None:
                self.send_json(404, {"error": "printer not found"})
                return
            try:
                current = update_printer(printer["id"], incoming)
                self.after_printers_changed(current["id"])
                self.send_json(200, {"ok": True, "layout": {k: v for k, v in current.items() if k not in META_KEYS},
                                     "printer": {"id": current["id"], "name": current.get("name")}})
            except PrinterError as e:
                self.send_json(e.code, {"error": str(e)})
            except Exception as e:
                self.send_json(400, {"error": str(e)})
            return

        if path == "/api/reset":
            pid = incoming.get("printer") or q.get("printer")
            printer = resolve_printer(pid)
            if printer is None:
                self.send_json(404, {"error": "printer not found"})
                return
            layout = default_layout_from_options(load_options())
            current = update_printer(printer["id"], layout)
            self.after_printers_changed(current["id"])
            self.send_json(200, {"ok": True, "layout": {k: v for k, v in current.items() if k not in META_KEYS}})
            return

        self.send_error(404)

    def do_PUT(self):
        self.do_printer_write()

    def do_PATCH(self):
        self.do_printer_write()

    def do_printer_write(self):
        path = self.path.split("?", 1)[0]
        pp = self.split_printer_path(path)
        if not (pp and pp[0] and pp[1] == ""):
            self.send_error(404)
            return
        try:
            incoming = self.read_json_body()
        except PrinterError as e:
            self.send_json(400, {"error": str(e)})
            return
        self.update_printer_request(pp[0], incoming)

    def do_DELETE(self):
        path = self.path.split("?", 1)[0]
        pp = self.split_printer_path(path)
        if not (pp and pp[0] and pp[1] == ""):
            self.send_error(404)
            return
        try:
            delete_printer(pp[0])
        except PrinterError as e:
            self.send_json(e.code, {"error": str(e)})
            return
        self.after_printers_changed()
        self.send_json(200, {"ok": True, **self.printers_payload()})

    def update_printer_request(self, pid, incoming):
        try:
            p = update_printer(pid, incoming)
        except PrinterError as e:
            self.send_json(e.code, {"error": str(e)})
            return
        except Exception as e:
            self.send_json(400, {"error": str(e)})
            return
        self.after_printers_changed(p["id"])
        self.send_json(200, {"ok": True, "printer": self.printer_view(p, list_printers()), **self.printers_payload()})

    def test_printer(self, pid, incoming):
        """Check that a printer's camera (or a draft camera_source) returns an image."""
        p = get_printer(pid) if pid != "test" else None
        src = str(incoming.get("camera_source") or (p or {}).get("camera_source") or "").strip()
        if pid != "test" and p is None:
            self.send_json(404, {"error": "printer not found"})
            return
        if not src:
            self.send_json(400, {"ok": False, "error": "no camera source"})
            return
        try:
            raw = fetch_camera_snapshot(src, self.token)
            img = Image.open(io.BytesIO(raw))
            img.load()
            self.send_json(200, {"ok": True, "camera_source": src, "width": img.size[0], "height": img.size[1], "bytes": len(raw)})
        except Exception as e:
            self.send_json(502, {"ok": False, "camera_source": src, "error": str(e)})

    def draft_preview(self, pid, incoming):
        # Draft preview: merge over the saved layout without saving or touching the live overlay.
        try:
            if isinstance(incoming.get("layout"), dict):
                incoming = dict(incoming["layout"], printer=incoming.get("printer"))
            printer = resolve_printer(pid if isinstance(pid, str) else None)
            if printer is None:
                self.send_json(404, {"error": "printer not found"})
                return
            draft = merge_layout(copy.deepcopy(printer), {k: v for k, v in incoming.items() if k not in META_KEYS + ("printer",)})
            overlay = render_overlay(draft, self.token, publish=False)
            self.send_bytes(200, "image/jpeg", self.compose_snapshot(draft, overlay))
        except Exception as e:
            self.send_json(502, {"error": str(e)})

    def log_message(self, fmt, *args):
        pass


def main():
    token = os.environ.get("SUPERVISOR_TOKEN", "")
    Handler.token = token
    if "--write-go2rtc-config" in sys.argv:
        write_go2rtc_config()
        return
    printers = list_printers()
    write_go2rtc_config()
    for p in printers:
        try:
            render_overlay(p, token, printer_id=p["id"])
        except Exception as e:
            print(f"[scraper] initial render error ({p['id']}): {e}", file=sys.stderr, flush=True)
    print(f"[scraper] {len(printers)} printer(s): " + ", ".join(f"{p['id']} ({stream_name_for(p['id'])})" for p in printers), flush=True)
    print("[scraper] initial overlay rendered", flush=True)

    threading.Thread(target=poll_loop, args=(token,), daemon=True).start()
    threading.Thread(target=go2rtc_watchdog, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", HTTP_PORT), Handler)
    print(f"[scraper] serving Ingress UI, M3U, snapshots, and PNG pipe on :{HTTP_PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()

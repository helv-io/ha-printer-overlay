#!/usr/bin/env python3
"""On-demand wrapper invoked by go2rtc.

Single-input architecture: reads JPEG frames from the Home Assistant camera
(multipart MJPEG), composites the latest overlay PNG (/tmp/overlay.png, rendered
by scraper.py) onto each frame with Pillow, and pipes raw RGB frames into
ffmpeg's stdin at a steady rate. ffmpeg encodes H.264 (CPU libx264, VAAPI, or
NVENC with automatic CPU fallback) and publishes to go2rtc."""

import io
import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.request

from PIL import Image

OPTIONS_PATH = "/data/options.json"
LAYOUT_PATH = "/data/layout.json"
OVERLAY_PNG_PATH = "/tmp/overlay.png"
PRINTERS_PATH = "/data/printers.json"

# Printer id passed by go2rtc as the second argument ("exec:/app/ffmpeg_wrapper.py {output} <id>").
# Empty means the default (first) printer, which keeps the legacy exec line working.
PRINTER_ID = ""


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def load_printer():
    """This wrapper's printer from printers.json (by PRINTER_ID, else the first), or None."""
    data = _read_json(PRINTERS_PATH)
    printers = data.get("printers") if isinstance(data, dict) else None
    if not isinstance(printers, list):
        return None
    printers = [p for p in printers if isinstance(p, dict) and p.get("id")]
    if not printers:
        return None
    if PRINTER_ID:
        for p in printers:
            if p["id"] == PRINTER_ID:
                return p
        return {}  # printer was deleted: do not fall back to another printer's camera
    return printers[0]


def load_setting(key, default):
    printer = load_printer()
    if printer is not None:
        val = printer.get(key)
        return val if val not in (None, "") else default
    for path in (LAYOUT_PATH, OPTIONS_PATH):
        data = _read_json(path)
        if isinstance(data, dict):
            val = data.get(key)
            if val not in (None, ""):
                return val
    return default


def load_camera_source():
    printer = load_printer()
    if printer is not None:
        return (printer.get("camera_source") or "").strip()
    for path in (LAYOUT_PATH, OPTIONS_PATH):
        data = _read_json(path)
        if isinstance(data, dict):
            src = (data.get("camera_source") or "").strip()
            if src:
                return src
    return "camera.bambu_p1s_camera"


def overlay_png_path():
    if PRINTER_ID:
        return f"/tmp/overlay_{PRINTER_ID}.png"
    printer = load_printer()
    if printer and printer.get("id"):
        path = f"/tmp/overlay_{printer['id']}.png"
        if os.path.exists(path):
            return path
    return OVERLAY_PNG_PATH


def resolve_ha_camera_url(entity_id, token):
    headers = {"Authorization": f"Bearer {token}"}
    core_host = "homeassistant"
    core_port = 8123
    core_ssl = False
    try:
        req = urllib.request.Request("http://supervisor/core/info", headers=headers)
        with urllib.request.urlopen(req, timeout=4) as r:
            info = json.loads(r.read().decode("utf-8")).get("data") or {}
            core_port = int(info.get("port") or 8123)
            core_ssl = bool(info.get("ssl"))
    except Exception:
        pass

    access_token = None
    try:
        req = urllib.request.Request(f"http://supervisor/core/api/states/{entity_id}", headers=headers)
        with urllib.request.urlopen(req, timeout=4) as r:
            st = json.loads(r.read().decode("utf-8"))
            access_token = (st.get("attributes") or {}).get("access_token")
    except Exception:
        pass

    if access_token:
        scheme = "https" if core_ssl else "http"
        return f"{scheme}://{core_host}:{core_port}/api/camera_proxy_stream/{entity_id}?token={access_token}", False

    return f"http://supervisor/core/api/camera_proxy_stream/{entity_id}", True


def open_camera(camera_source, token):
    headers = {}
    if "://" in camera_source:
        url = camera_source
    else:
        url, needs_auth = resolve_ha_camera_url(camera_source, token)
        if needs_auth:
            headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    return urllib.request.urlopen(req, timeout=20)


def jpeg_frames(resp):
    """Yield complete JPEG images from a multipart MJPEG (or raw JPEG) byte stream."""
    buf = b""
    while True:
        chunk = resp.read1(65536) if hasattr(resp, "read1") else resp.read(65536)
        if not chunk:
            return
        buf += chunk
        while True:
            soi = buf.find(b"\xff\xd8")
            if soi < 0:
                buf = buf[-1:]
                break
            eoi = buf.find(b"\xff\xd9", soi + 2)
            if eoi < 0:
                if soi > 0:
                    buf = buf[soi:]
                break
            yield buf[soi:eoi + 2]
            buf = buf[eoi + 2:]


_overlay_cache = {"mtime": None, "img": None}


def latest_overlay(size):
    try:
        path = overlay_png_path()
        mtime = os.stat(path).st_mtime_ns
    except OSError:
        return None
    if mtime != _overlay_cache["mtime"] or _overlay_cache["img"] is None:
        try:
            with open(path, "rb") as f:
                data = f.read()
            _overlay_cache["img"] = Image.open(io.BytesIO(data)).convert("RGBA")
            _overlay_cache["mtime"] = mtime
        except Exception:
            return _overlay_cache["img"]
    img = _overlay_cache["img"]
    if img is not None and img.size != size:
        img = img.resize(size, Image.LANCZOS)
    return img


def composite_rgb(jpeg):
    frame = Image.open(io.BytesIO(jpeg)).convert("RGBA")
    ov = latest_overlay(frame.size)
    if ov is not None:
        frame = Image.alpha_composite(frame, ov)
    rgb = frame.convert("RGB")
    return rgb.size, rgb.tobytes()


_latest = {"size": None, "rgb": None}
_latest_lock = threading.Lock()


def camera_reader(camera_source, token):
    while True:
        camera_source = load_camera_source() or camera_source
        if not camera_source:
            time.sleep(3)
            continue
        try:
            resp = open_camera(camera_source, token)
            print("[wrapper] camera opened", file=sys.stderr, flush=True)
        except Exception as e:
            print(f"[wrapper] camera open failed: {e}", file=sys.stderr, flush=True)
            time.sleep(2)
            continue
        try:
            nfr = 0
            for jpeg in jpeg_frames(resp):
                nfr += 1
                try:
                    size, rgb = composite_rgb(jpeg)
                except Exception as e:
                    print(f"[wrapper] composite failed: {e}", file=sys.stderr, flush=True)
                    continue
                with _latest_lock:
                    _latest["size"] = size
                    _latest["rgb"] = rgb
                if nfr <= 2:
                    print(f"[wrapper] frame {nfr} {size}", file=sys.stderr, flush=True)
        except Exception as e:
            print(f"[wrapper] camera read error: {e}", file=sys.stderr, flush=True)
        finally:
            try:
                resp.close()
            except Exception:
                pass
        time.sleep(1)


def ffmpeg_has_encoder(name):
    try:
        out = subprocess.check_output(
            ["ffmpeg", "-hide_banner", "-encoders"],
            stderr=subprocess.DEVNULL,
            timeout=5,
        ).decode("utf-8", "replace")
        return f" {name} " in out
    except Exception:
        return False


def build_ffmpeg_args(w, h, fps, gop, hwaccel, output_url):
    mode = (hwaccel or "cpu").strip().lower()
    pre = ["ffmpeg", "-hide_banner", "-loglevel", "warning"]
    inp = [
        "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{w}x{h}", "-framerate", str(fps),
        "-i", "pipe:0", "-an",
    ]

    enc = None
    if mode == "vaapi":
        if os.path.exists("/dev/dri/renderD128") and ffmpeg_has_encoder("h264_vaapi"):
            pre += ["-vaapi_device", "/dev/dri/renderD128"]
            enc = [
                "-vf", "format=nv12,hwupload",
                "-c:v", "h264_vaapi", "-qp", "20",
                "-g", str(gop), "-bf", "0",
            ]
            print("[wrapper] using hwaccel=vaapi (/dev/dri/renderD128)", file=sys.stderr, flush=True)
        else:
            print("[wrapper] hwaccel=vaapi unavailable, falling back to cpu (libx264)", file=sys.stderr, flush=True)
    elif mode == "nvenc":
        if os.path.exists("/dev/nvidia0") and ffmpeg_has_encoder("h264_nvenc"):
            enc = [
                "-c:v", "h264_nvenc", "-preset", "p1", "-tune", "ll", "-cq", "20",
                "-pix_fmt", "yuv420p", "-g", str(gop), "-bf", "0",
            ]
            print("[wrapper] using hwaccel=nvenc", file=sys.stderr, flush=True)
        else:
            print("[wrapper] hwaccel=nvenc unavailable, falling back to cpu (libx264)", file=sys.stderr, flush=True)

    if enc is None:
        enc = [
            "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
            "-crf", "18", "-pix_fmt", "yuv420p",
            "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0",
            "-x264-params", "repeat-headers=1",
        ]

    out = ["-rtsp_transport", "tcp", "-f", "rtsp", output_url] if output_url else ["-f", "mpegts", "-"]
    return pre + inp + enc + out


def main():
    global PRINTER_ID
    output_url = sys.argv[1] if len(sys.argv) > 1 else None
    if len(sys.argv) > 2:
        PRINTER_ID = sys.argv[2].strip()
    token = os.environ.get("SUPERVISOR_TOKEN", "")
    camera_source = load_camera_source()
    hwaccel = str(load_setting("hwaccel", "cpu"))
    out_fps = max(1, min(30, int(load_setting("output_fps", 2))))
    # Run at >= 4 fps with gop=1 (every frame is an IDR keyframe with SPS/PPS) so
    # go2rtc's 0.5s HLS segments always receive video frames and never emit empty 376-byte segments.
    fps = max(4, out_fps)
    gop = 1 if fps <= 6 else fps

    threading.Thread(target=camera_reader, args=(camera_source, token), daemon=True).start()

    while True:
        with _latest_lock:
            size = _latest["size"]
        if size:
            break
        time.sleep(0.05)
    w, h = size

    args = build_ffmpeg_args(w, h, fps, gop, hwaccel, output_url)
    ff = subprocess.Popen(args, stdin=subprocess.PIPE)
    print(f"[wrapper] ffmpeg started {w}x{h}@{fps} gop={gop} hwaccel={hwaccel}", file=sys.stderr, flush=True)

    def stop(*_):
        try:
            ff.terminate()
        except Exception:
            pass
        os._exit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    period = 1.0 / fps
    next_t = time.monotonic()
    while True:
        if ff.poll() is not None:
            os._exit(ff.returncode or 0)
        with _latest_lock:
            rgb = _latest["rgb"]
            cur = _latest["size"]
        if rgb is not None and cur == (w, h):
            try:
                ff.stdin.write(rgb)
                ff.stdin.flush()
            except (BrokenPipeError, OSError):
                os._exit(0)
        next_t += period
        delay = next_t - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        else:
            next_t = time.monotonic()


if __name__ == "__main__":
    main()

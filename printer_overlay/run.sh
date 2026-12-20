#!/bin/sh
set -eu

python3 - <<'PY'
import json
with open("/data/options.json", "r", encoding="utf-8") as f:
    opts = json.load(f)
stream_name = opts.get("stream_name", "printer_overlay").strip() or "printer_overlay"
cfg = f"""api:
  listen: ":1988"
rtsp:
  listen: ":8558"
webrtc:
  listen: ""
log:
  level: info
streams:
  {stream_name}:
    - "exec:/app/ffmpeg_wrapper.py {{output}}"
"""
with open("/tmp/go2rtc.yaml", "w", encoding="utf-8") as f:
    f.write(cfg)
PY

python3 -u /app/scraper.py &
SCRAPER_PID=$!

sleep 1

echo "[run] starting go2rtc with /tmp/go2rtc.yaml"
/usr/local/bin/go2rtc -config /tmp/go2rtc.yaml &
GO2RTC_PID=$!

trap 'kill $SCRAPER_PID $GO2RTC_PID 2>/dev/null || true' TERM INT
wait $GO2RTC_PID

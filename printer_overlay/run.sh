#!/bin/sh
set -eu

# Migrate/load printers and write /tmp/go2rtc.yaml before go2rtc starts.
python3 -u /app/scraper.py &
SCRAPER_PID=$!

i=0
while [ ! -f /tmp/go2rtc.yaml ] && [ "$i" -lt 100 ]; do
  sleep 0.2
  i=$((i + 1))
done
if [ ! -f /tmp/go2rtc.yaml ]; then
  echo "[run] go2rtc config missing, writing minimal config"
  printf 'api:\n  listen: ":1988"\nrtsp:\n  listen: ":8558"\nwebrtc:\n  listen: ""\nstreams: {}\n' > /tmp/go2rtc.yaml
fi

# Supervise go2rtc: it is restarted if it exits. Stream changes are applied
# live through the go2rtc API by scraper.py, so viewers of other printers stay connected.
GO2RTC_PID=""
trap 'kill $SCRAPER_PID $GO2RTC_PID 2>/dev/null || true; exit 0' TERM INT
while true; do
  echo "[run] starting go2rtc with /tmp/go2rtc.yaml"
  /usr/local/bin/go2rtc -config /tmp/go2rtc.yaml &
  GO2RTC_PID=$!
  wait $GO2RTC_PID || true
  if ! kill -0 $SCRAPER_PID 2>/dev/null; then
    echo "[run] scraper exited, stopping"
    exit 1
  fi
  echo "[run] go2rtc exited, restarting"
  sleep 1
done

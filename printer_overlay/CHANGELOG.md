# Changelog

## 0.3.0

- Added `progress_bar_backdrop` toggle (default `false`): renders crisp outlined percentage text and a clean 2 px bordered vertical progress bar without a tall dark backdrop box.
- Added `hide_when_idle` toggle (default `true`) and `stage_entity` config: automatically hides the progress bar, `Layer`, and `ETA` while keeping temperatures and stage visible when the printer is idle or finished.
- Upgraded `tabular_labels` to a 3-way selector (`shared`, `corner`, `off`, default `shared`) so left-side slots align on a single vertical label column.
- Fixed empty odd HLS `.ts` segments in `go2rtc` by enforcing IDR keyframes and continuous H.264 pacing in `ffmpeg_wrapper.py`.
- Added optional `hwaccel` selector (`cpu`, `vaapi`, `nvenc`, default `cpu`) with automatic graceful fallback to `libx264`.
- Added Home Assistant App `icon.png` (256x256) and `logo.png` (512x512).
- Updated base image to `alpine:3.25` and updated UI/documentation wording to Home Assistant App.

## 0.2.0

- Added interactive Ingress UI with live preview, 6 corner/edge text slots, outline/pill text styles, tabular label alignment, and on-demand `go2rtc` encoding.

## 0.1.0

- Initial release.

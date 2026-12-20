# Changelog

## 0.3.2

- Stream and playlist URLs default to Home Assistant's Local network host; `public_host` overrides. Ports in either are ignored.

## 0.3.1

- Shortened UI labels, `config.yaml` descriptions, and docs.

## 0.3.0

- Added `progress_bar_backdrop` (default `false`).
- Added `hide_when_idle` (default `true`) and `stage_entity`.
- `tabular_labels` is now `shared`, `corner`, or `off` (default `shared`).
- Fixed empty odd HLS `.ts` segments from `go2rtc`.
- Added `hwaccel` (`cpu`, `vaapi`, `nvenc`, default `cpu`) with fallback to `libx264`.
- Added `icon.png` and `logo.png`.
- Base image `alpine:3.25`.

## 0.2.0

- Ingress UI with live preview, 6 text slots, outline/backdrop text styles, and on-demand encoding.

## 0.1.0

- Initial release.

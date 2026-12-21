# Changelog

## 0.3.4

- Lightweight `GET /snapshot.jpg` on port 8098: one camera frame with the overlay composited, without starting the encoder.
- Web UI section "Add to Home Assistant" with the Generic Camera Stream Source and Still Image URLs on the App's internal hostname.
- README: expose the overlaid stream as a Home Assistant camera entity.

## 0.3.3

- Progress bar positions `top` and `bottom` (horizontal); text on that edge moves out of the way.
- `progress_label_position`: `end`, `middle`, `start`, `follow`, `off`.
- `progress_bar_color`.
- Web UI previews unsaved changes live. Reset reloads the saved config instead of restoring defaults.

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

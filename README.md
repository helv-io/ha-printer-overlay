# 3D Printer Camera Overlay — Home Assistant App

A lightweight Home Assistant App that composites live 3D printer telemetry (nozzle/bed temperatures, ETA, layer progress, print stage, and a vertical progress bar) onto any Home Assistant camera entity and serves the resulting stream via `go2rtc` (HLS, WebRTC, RTSP, and MJPEG).

Designed for zero idle CPU: FFmpeg only spawns on-demand when a viewer or TV connects to `go2rtc`, and tears down automatically once all viewers disconnect.

## Installation

[![Add Repository to Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fhelv-io%2Fha-printer-overlay)

1. Click the badge above, or in Home Assistant go to **Settings → Apps → App Store → ⋮ (top right) → Repositories** and add:
   ```
   https://github.com/helv-io/ha-printer-overlay
   ```
2. Install **3D Printer Camera Overlay** and start the App.
3. Open **Open Web UI** (Ingress) to configure your camera entity, telemetry slots, progress bar, and live preview.

## Features

- **Interactive Ingress UI** with live preview and instant config persistence.
- **6 Flexible Text Slots** (`top_left`, `top_center`, `top_right`, `bottom_left`, `bottom_center`, `bottom_right`) powered by Home Assistant entity templates (`{{ states('sensor.your_entity') }}`).
- **Movie-Subtitle Outline or Pill Style**, configurable font size, outline width/color, label order (`value_first` or `label_first`), and 3-way `tabular_labels` alignment (`shared`, `corner`, or `off`).
- **Clean Vertical Progress Bar** with optional `progress_bar_backdrop` toggle (default `false` for maximum frame visibility with crisp 2 px outline and outlined percentage text).
- **Idle Auto-Hide** (`hide_when_idle`, default `true`): automatically hides the progress bar, `Layer`, and `ETA` when the printer stage is idle or finished, while keeping nozzle/bed temperatures and stage visible.
- **On-Demand Hardware-Accelerated Encoding** (`hwaccel`: `cpu`, `vaapi`, or `nvenc`, default `cpu`) with automatic fallback to `libx264` if hardware acceleration is unavailable.
- **Multiple Stream Outputs** via `go2rtc`:
  - HLS: `http://<home-assistant>:1984/api/stream.m3u8?src=printer_overlay`
  - WebRTC / MSE: `http://<home-assistant>:1984/stream.html?src=printer_overlay`
  - RTSP: `rtsp://<home-assistant>:8554/printer_overlay`

## License

MIT

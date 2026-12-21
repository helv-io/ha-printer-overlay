# 3D Printer Camera Overlay

Home Assistant App that draws 3D printer telemetry and a vertical progress bar on a camera stream and serves it via `go2rtc`. Encoding runs only while a viewer is connected.

## Install

[![Add Repository to Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fhelv-io%2Fha-printer-overlay)

1. Add `https://github.com/helv-io/ha-printer-overlay` under **Settings → Apps → App Store → ⋮ → Repositories**.
2. Install **3D Printer Camera Overlay** and start it.
3. Configure it in the App's **Web UI**.

## Options

| Option | Default | Description |
| --- | --- | --- |
| `camera_source` | `camera.bambu_p1s_camera` | Camera entity or stream URL |
| `bed_temp_entity`, `bed_target_entity` | Bambu P1S sensors | Bed temperature and target |
| `nozzle_temp_entity`, `nozzle_target_entity` | Bambu P1S sensors | Nozzle temperature and target |
| `progress_entity` | `sensor.bambu_p1s_print_progress` | Progress % |
| `status_entity` | `sensor.bambu_p1s_current_stage` | Stage text |
| `stage_entity` | `sensor.bambu_p1s_current_stage` | Stage used for idle detection |
| `layer_entity`, `total_layers_entity` | Bambu P1S sensors | Layer count |
| `remaining_time_entity` | `sensor.bambu_p1s_remaining_time` | ETA |
| `progress_bar_side` | `right` | `right`, `left`, `top`, `bottom`, `off` (`top`/`bottom` are horizontal) |
| `progress_bar_backdrop` | `false` | Dark backdrop behind the bar |
| `progress_label_position` | `end` | `end`, `middle`, `start`, `follow`, `off` |
| `progress_bar_color` | `#34D399` | Fill color |
| `progress_bar_width` | `18` | px |
| `progress_bar_radius` | `5` | px |
| `progress_backdrop_radius` | `9` | px |
| `hide_when_idle` | `true` | Hide bar, Layer and ETA when idle |
| `text_style` | `outline` | `outline`, `backdrop` |
| `text_color` | `#FFFFFF` | |
| `outline_color` | `#000000` | |
| `outline_width` | `3` | px |
| `label_order` | `value_first` | `value_first`, `label_first` |
| `tabular_labels` | `shared` | `shared`, `corner`, `off` |
| `hwaccel` | `cpu` | `cpu`, `vaapi`, `nvenc`; falls back to `libx264` |
| `poll_interval` | `5` | s |
| `output_fps` | `2` | |
| `stream_name` | `printer_overlay` | go2rtc stream name |
| `channel_name` | `3D Printer` | Name in the M3U playlist |
| `font_size` | `24` | px |
| `box_opacity` | `68` | % |
| `public_host` | `""` | Host override for stream URLs (port ignored) |

Overlay items and slots can also be edited in the Web UI, which previews unsaved changes live.

## Streams

| | URL |
| --- | --- |
| M3U | `http://<home-assistant>:8098/printer.m3u` |
| HLS | `http://<home-assistant>:1988/api/stream.m3u8?src=printer_overlay` |
| MJPEG | `http://<home-assistant>:1988/api/stream.mjpeg?src=printer_overlay` |
| RTSP | `rtsp://<home-assistant>:8558/printer_overlay` |

Stream URLs default to Home Assistant's Local network URL, falling back to the host's LAN address; set `public_host` to override.

## Expose as a Home Assistant Camera

Create a native `camera.*` entity with the built-in **Generic Camera** integration:

1. In Home Assistant, go to **Settings → Devices & Services → Add Integration → Generic Camera**.
2. Enter:
   - **Still Image URL**: `http://<app-hostname>:8098/snapshot.jpg`
   - **Stream Source URL**: `rtsp://<app-hostname>:8558/printer_overlay`
3. Leave username and password blank, keep RTSP transport on **TCP**, and submit. Home Assistant's built-in `go2rtc` serves the stream as WebRTC.

Copy the exact URLs from **Add to Home Assistant** in the App's Web UI. `<app-hostname>` is the App's internal container hostname: `local-printer-overlay` for a local install, `<repo-hash>-printer-overlay` when installed from a repository. Prefer it over `127.0.0.1`: it stays on Home Assistant's Docker network and keeps working if the App's host ports are unmapped.

`/snapshot.jpg` (port 8098) returns one camera frame with the current overlay composited, so dashboard thumbnails never start the encoder. Port 1988 serves go2rtc HTTP, HLS, and MJPEG.

## License

MIT

# FFmpeg notes (Task 1 early check)

## Pinned build
- Source: `github.com/BtbN/FFmpeg-Builds`, tag `autobuild-2026-12-02-15-56`,
  asset `ffmpeg-n8.1.4-win64-lgpl-shared-8.1.zip`, 81,589,117 bytes,
  SHA-256 `0bb240b7edbdc115c647ae84164180412c0efa47fadffd2ba4ab70119f7d8bbd` (from the GitHub release asset digest).
- The shared LGPL build was chosen (≈82 MB) over the static one (≈171 MB); it matches the spec's "~90 MB".
- BtbN deletes old autobuild tags after a few weeks. The manifest therefore lists a second mirror: a copy of the
  same zip attached to ScriptCut's own GitHub release (to be uploaded when the repo is published; LGPL allows this
  with a source offer, which NOTICE gives).

## Encoders
The download-and-run of the BtbN zip was blocked in the build session (the sandbox refused to execute a freshly
downloaded binary), so the LGPL encoder list could not be confirmed on this machine. BtbN's LGPL builds are configured
with ffnvcodec, AMF, libvpl/QSV and MediaFoundation, so `hevc_nvenc`, `hevc_amf`, `hevc_qsv` and `h264_mf` are
**expected** but **not verified here**. Verify on the clean-machine run (`ffmpeg -hide_banner -encoders`).

The local test FFmpeg (a GPL "essentials" build, used only for tests) has: libx264, libx265, h264_mf, hevc_mf,
h264_nvenc, hevc_nvenc, hevc_qsv, hevc_amf, aac, aac_mf. Tests mask libx264/libx265 when checking the LGPL fallback.

## libx264 / libx265 call sites in the source engine
| File | Line (source) | Use | Free v1 |
|---|---|---|---|
| `video_assembler.py` | 274 | libx265 fallback when NVENC fails | replaced by `encoders.pick()` chain (Task 6) |
| `proxy_manager.py` | 129 | libx264 ultrafast preview proxy fallback | replaced by `encoders.pick()` chain (Task 4) |
| `companion_sync.py` | 921 | libx265 fallback (multi-camera render) | not used by the free core |
| `multi_source.py` | 141, 346 | proxy / normalise | module not copied |
| `render_backend.py` | 119–140 | CPU render backend | module not copied |

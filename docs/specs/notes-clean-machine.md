# Clean-machine check

## 2026-12-11, development PC (not a clean machine)

Windows Sandbox is not enabled on this PC, so the Sandbox run is still open.

- `scriptcut\bootstrap.ps1` into an empty runtime folder (`SCRIPTCUT_RUNTIME_DIR`): downloaded Python 3.12.10
  embeddable (MD5 matched python.org) and pip 26.3.1, installed `requirements.txt` with `--only-binary=:all:`,
  exit 0 in 58 s. The Visual C++ runtime was already present, so its install path did not run.
- Second run: exit 0 in 0.35 s, no downloads. `ctranslate2, av, onnxruntime, faster_whisper, fastapi` import.
- `ScriptCut.bat --no-browser` started the app from that runtime. The setup screen downloaded the pinned LGPL
  FFmpeg and the speech model (about 1.7 GB in total) and both passed their checks.
- The LGPL FFmpeg lists `h264_mf`, `hevc_nvenc`, `hevc_qsv` and `hevc_amf`; it has no `libx264`.
- In Edge (Playwright, 1440x900): uploaded `tests/fixtures/generated/talk.mp4`, 26 words transcribed, cut one
  word, exported. Result `talk_v1.mp4`: HEVC `hvc1` 1080x1920, AAC 48 kHz stereo, 9.67 s (from 16 s), plus
  `talk_v1.srt`. No console errors.
- First bootstrap attempt failed: pip run as `pip.whl\pip` refuses to install pip on Windows. Fixed by running
  pip as a module from the wheel through a `runpy` shim.

2026-12-13, from the published repo: fresh `git clone` of the public `main` (`5c8e13b`) with `LOCALAPPDATA`
pointed at an empty folder. `ScriptCut.bat --no-browser` bootstrapped Python and the packages (pip reused its
wheel cache), then the setup screen's Install downloaded FFmpeg and the model in about 6.5 minutes; all six
files matched their pins. Through the API: a 10 s spoken MP4 (Windows TTS) transcribed in 14 s to 22 words with
one repeated-take suggestion and a browser preview proxy; export took 2 s: `hevc_nvenc`, HEVC `hvc1` plus AAC,
7.7 s, with an SRT. The original sources answered, so the `deps-v1` mirror was only checked by direct download
(tokenizer bytes matched; `model.bin` returned 200 with the full length).
Files that the Claude desktop app writes to `%LOCALAPPDATA%` are stored under
`AppData\Local\Packages\Claude_<id>\LocalCache\Local`. The owner's own terminal does not see them.

Still to do: the same run in Windows Sandbox or on a fresh laptop from the GitHub ZIP, which also covers the
Visual C++ runtime install.

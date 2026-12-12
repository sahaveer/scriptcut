# ScriptCut Free v1 — Design

Status: approved in conversation, 2026-12-03. Source app: `AI/VIDEO EDITING UNIVERSE/drift_ai_studio` (the private "ScriptCut Studio").

## Why

Creators get stuck on the first rough cut. ScriptCut turns a talking-head recording into a clean first cut by editing its transcript. It will be released as a free open-source app (Apache-2.0) on GitHub, with paid Pro add-ons later. The creator's existing private app works but cannot ship: it has no login, it has file-system holes, and its paths, presets and names are tied to one person. Its UI also shows 52 controls at once and needs a guide video to learn.

**Success** means a creator who has never seen ScriptCut can:
1. download it from GitHub onto a fresh Windows laptop;
2. finish one-click setup;
3. produce an edited MP4 and SRT without help, a guide or a video;
4. see no errors on the way.

## Goals

- **Free core:** add a video or audio recording; local transcription; transcript editing (click a word to cut or restore it); cutting long pauses; AI suggestions for repeated takes; three pacing levels; undo and redo; basic audio enhancement (the existing FFmpeg EQ, compressor and limiter); simple captions (4 presets, SRT export); MP4 export.
- **Audio-first flow:** start from an MP3, WAV or M4A, edit it, then attach the matching video. All edits are kept, and the attach step checks that the audio matches.
- **Guided UI:** a 4-step flow (Add → AI first cut → Review → Export) that works on desktop and at phone widths, with advanced tools tucked away.
- **No hard-coded paths, names or personal presets.** Everything comes from a config module with sensible per-user defaults.
- **Secure by default:**
  - listens only on `127.0.0.1`;
  - checks the Host header and the Origin exactly;
  - requires a session token;
  - never accepts a file path or folder from the browser; media and projects are referred to by IDs that the server issues.
- **One-click first run:** a setup screen detects or downloads FFmpeg and the Whisper model, then checks that each one runs.
- **Windows 10/11 x64 only.**

## Non-goals (v1)

- Linux and macOS (later).
- Phone pairing over Tailscale, DeepFilter noise removal, AI Storyboard, kinetic caption studio, multi-camera and screen sync, B-roll, Drift and DaVinci launchers, CapCut and EDL export. These are Pro or later.
- A signed installer or Microsoft Store package. That is a later layer; v1 ships as a GitHub download with a one-click launcher.
- Licence keys and the add-on loader. A later layer, but v1 keeps a clean module boundary so they can be added.

## Anti-goals (a failure even if it works)

- Any endpoint that reads, lists, writes or deletes a path the browser supplies.
- A first screen with more than one obvious thing to do.
- AI changes applied without the user seeing and accepting them. Retake suggestions are cards to accept, never automatic cuts.
- Losing a user's edits: saves are atomic, keep a backup, and edits made in a stale tab are rejected.
- Personal data in the public repo: names, `.env`, tunnel configs, drive paths, or old media history.

## Constraints from the source project (keep these)

- Transcription uses `faster-whisper` with `large-v3-turbo`, CPU int8 by default (it measured as fast as the GTX 1650), `vad_filter=False`, `word_timestamps=True`, `condition_on_previous_text=False`, then re-anchoring to the audio and word-boundary refinement. A smaller "Lite" model may be offered after v1 as an explicit option, never as the default.
- Cut geometry, lead-in and lead-out floors, silence thresholds (0.75 s default), pacing profiles, the 3 ms anti-click fades, frame-aligned segments, HEVC `hvc1` with faststart and stereo AAC, and SRT millisecond rounding all stay as validated in `MODEL_FEATURE_LOCKS.md`.
- The `.drift` project format (version 11) stays as the save format, so existing projects open.

## Approaches considered

| Approach | Verdict |
|---|---|
| Refactor the existing 6,000-line server and 15,000-line `app.js` in place | Rejected. Too entangled to make safe and simple, and the button clutter would survive. |
| **Copy the engine modules; write a new small server and a new UI (chosen)** | Keeps the proven maths and tests, while replacing the parts that are unsafe and confusing. |
| Rewrite the engine as well | Rejected. It throws away validated timing and audio work. |

Distribution approaches considered: a hosted SaaS (rejected: backend cost and upkeep); full cloud (rejected); a desktop download (chosen); the Microsoft Store (later, for free signing); open-source with SignPath free signing (later).

## Architecture

```
ScriptCut/
  ScriptCut.bat              one-click launcher (sets up the runtime on first run, then starts the app)
  scriptcut/
    config.py                all paths: %LOCALAPPDATA%\ScriptCut\{tools,models,runtime},
                             Documents\ScriptCut\{projects,media,exports}; env overrides
    engine/                  copied from drift_ai_studio/core, de-personalised, paths from config
    server/
      app.py                 FastAPI factory + security middleware
      state.py               active project, undo/redo, revision, commit_edit
      routes_*.py            setup, projects, media (upload/attach), edit, captions, export
    setup/tools.py           detect/download/verify FFmpeg + model, resumable, checksums
    web/                     static UI: index.html, app.css, app.js (+ small modules), no CDN
  tests/                     pytest: engine (ported), API, security, setup; UI smoke via Playwright
  docs/
```

- **Security middleware:**
  - The Host header must be `127.0.0.1:<port>` or `localhost:<port>`.
  - Any request with a body must carry an Origin that exactly matches one of those.
  - Every `/api/*` request needs the `sc_session` cookie, a random token set when the launcher opens the app's URL.
- **Files are referred to by ID.** Projects by ID: a `.drift` file in the projects folder. Media by ID: files in the media folder. Exports by ID. The video endpoint streams only the active project's media or its exports.
- **Uploads:** the upload ID is a server-issued UUID. File names are sanitised and the extension is checked against an allow-list. Uploads are chunked and resumable, with a size cap.
- **One active project at a time** (a local, single-user app). Each edit carries the `revision`; a stale one returns 409 and the UI reloads.

## UI

One window, four steps shown as a stepper at the top. Only the current step's main action is a primary button.

1. **Add your recording.** A large drop zone with "Choose file". It accepts video or audio, and the frame shape is auto-detected from the video. For audio, the user picks "Vertical 9:16 / Horizontal 16:9 / Square" (default 9:16). There is a "Recent projects" list below.
2. **AI first cut.** A progress bar with plain steps: "Listening to your audio… Finding pauses… Looking for repeated takes…". When it finishes, it moves to Review automatically.
3. **Review.**
   - **Left:** the transcript. Click a word to cut it or bring it back; drag to select several words. Pause chips (e.g. "1.2 s pause") can be clicked to cut or keep them.
   - **Right:** the video preview, which plays the edited version, with Undo and Redo.
   - **Top:** "AI suggestions (3)", a list of repeated takes, each with ▶ Listen, Accept and Dismiss. There is a single "Pacing: Tight / Natural / Relaxed" control.
   - **Video bar:** a time saved summary ("Cut 0:42 → 0:31").
   - **"Captions" switch:** off by default; when on, it shows 4 preset tiles and a preview overlay.
   - **Audio-only projects:** a notice says "Add the matching video when you're on your computer", with an "Attach video" button.
4. **Export.**
   - One button: "Export video".
   - Options in a small panel: "Enhance voice" (on), "Include captions file (.srt)" (on), and quality (default "Same as original").
   - Progress, then "Open folder" and "Play".

Visual language: near-black background, one accent colour, Inter typeface (bundled), Lucide-style inline SVG icons (no emoji), 14 px minimum body text, and 44 px minimum touch targets on phones. Light theme later.

Keyboard shortcuts: Space plays or pauses; Backspace cuts the selection; Enter restores it; Ctrl+Z and Ctrl+Y undo and redo. A small "?" shows them.

"Fix word" (edit a word's text) lives in a "⋯ More" menu on a word. It is never in the main toolbar. Re-transcribe, refine word timing and the "Lite" model option are planned for after v1.

## First-run setup

A setup screen appears when tools are missing:

| Tool | Source | Size | Check |
|---|---|---|---|
| FFmpeg (LGPL build) | BtbN GitHub release (pinned version + SHA-256) | ~90 MB | `ffmpeg -version`; `-encoders` checked for `hevc_nvenc` and `libx264`/`mpeg4` fallbacks |
| Whisper model `large-v3-turbo` | Hugging Face `mobiuslabsgmbh/faster-whisper-large-v3-turbo` (pinned revision) | 1.6 GB | file sizes + a 2-second test transcription |
| Disk space | — | — | at least 3 GB free before starting |

- **FFmpeg on PATH:** if a working FFmpeg is already installed, it is used and that step is skipped.
- **Downloads:** they resume after interruptions, files are checked for damage, and a second mirror is used if the first fails. Plain-language errors come with a Retry button.
- **Python runtime:** `ScriptCut.bat` downloads the official Python embeddable package (pinned version + hash), installs the pinned wheels into `%LOCALAPPDATA%\ScriptCut\runtime`, and starts the app. A later installer will include this runtime.

## Encoder fallback (no GPL encoders required)

An LGPL FFmpeg build has no libx264 or libx265, so export picks an encoder in this order: `hevc_nvenc` (NVIDIA) → `hevc_qsv` (Intel) → `hevc_amf` (AMD) → `h264_mf` (Windows Media Foundation, any PC). The encoder chosen is shown in the export panel.

## Testing

- The ported engine tests must pass. Any failing ported test is either fixed or documented as obsolete, with a reason.
- **API tests:** every route; security tests (host, origin, token, traversal, unknown IDs); stale revision → 409; the audio-first → attach video flow keeps the words and cuts identical.
- **UI smoke test** (Playwright, if available, otherwise the built-in browser): every visible button on every step, at 1440×900 and 390×844, with no console errors.
- **Clean-machine test:** a fresh Windows Sandbox (or a new laptop) downloads the GitHub zip, runs `ScriptCut.bat`, completes setup and exports a clip.

## Left to the builder

- Exact component styling within the visual language above.
- Mapping the old pacing profiles to Tight, Natural and Relaxed: Tight = the old fast butt-cut profile (renamed), Natural = `tutorial_explainer`, Relaxed = `premium_documentary`.
- Caption presets kept for free: Bold Pop (the old bold yellow preset, renamed), Clean, Neon, Bilingual. Personal and celebrity names are removed from labels.
- Which engine modules not needed by the free core are left out of the copy.

## Calls made by Claude (please check)

- Project folder: a `ScriptCut` folder next to the source app's workspace. User data goes in `Documents\ScriptCut`, and tools and models in `%LOCALAPPDATA%\ScriptCut`.
- Python 3.12 embeddable, for the widest wheel support.
- The LGPL FFmpeg plus hardware-encoder fallback chain, chosen to avoid GPL redistribution concerns.
- Captions are an optional switch in Review, not a separate step.

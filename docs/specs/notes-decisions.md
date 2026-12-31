# Decisions made while building Free v1

Each line: what was decided — why — what it costs if wrong.

## Task 1
- **Forbidden-strings test is case-insensitive and its list is base64-encoded** — the plan and the test itself would
  otherwise contain the strings they forbid — cost if wrong: none functionally; the list is slightly less readable.
- **Old pacing and caption keys that contain a celebrity name are not kept as aliases** (the plan said keep old keys
  as aliases). Unknown pacing keys fall back to Natural, unknown caption keys to Bold Pop (the old default style).
  Non-name keys (`tutorial_explainer`, `premium_documentary`, `neon_cyber`, `cinematic_clean`, `bilingual_india`)
  are kept as aliases — a public repo must not carry a celebrity name — cost: an old project saved with the old fast
  profile reopens as Natural pacing (its cuts are unchanged; only future pacing re-application differs).
- **Personal creator traits trimmed to generic built-ins** (T01, T02, T05–T08); channel-specific T01L and the 1.1x
  playback trait T11 removed; no traits/profile files are read — cost: none for the free core.
- **`storage.py` not copied**; its temp-folder role is `runtime_paths.temp_dir()` from config — the old module allowed
  arbitrary client-supplied storage roots.
- **Engine calls FFmpeg by name** (`"ffmpeg"`/`"ffprobe"`); `runtime_paths.configure_local_engines()` puts the app's
  tools folder first on PATH at start-up and after setup — avoids threading a path through 4,000 lines of engine.
- **DeepFilter removed** from `audio_mastering` (Pro add-on).
- **Real-voice test fixtures not copied** (personal recordings); 9 tests xfail with reason. Synthetic SAPI speech is used
  for new tests.
- **LGPL FFmpeg pinned to the BtbN shared build** (≈82 MB) at tag `autobuild-2026-12-02-15-56`, SHA-256 from GitHub's
  asset digest. The download-and-run check was blocked in the build session; encoder availability in the LGPL build is
  expected, not verified (see notes-ffmpeg.md) — cost: if `h264_mf` were missing, export on non-GPU PCs would fail;
  the clean-machine test must confirm.
- **Python 3.12 venv** at `.venv` for development (Python 3.14 is also installed).
- **The first commit (docs) contains the creator's name and a user path.** The docs were cleaned in Task 1, but the
  history still has them. Rewriting history was not done (no resets in a shared folder). Before publishing, create the
  public repo from a squashed commit (e.g. `git checkout --orphan public && git commit`), so `git log -p` is clean.

## Review of Tasks 1–2 (fixed)
- **Default port is 8516, not 8506** — the creator's own Studio uses 8506, and on Windows a loopback bind can succeed
  next to a 0.0.0.0 listener. Start-up now skips any port that already answers and binds with SO_EXCLUSIVEADDRUSE,
  handing that socket to uvicorn — cost: the plan's "default 8506" is not followed.
- **Session cookie is named `sc_session_<port>`** and parsed with Starlette's tolerant parser; websocket handshakes need
  the exact Origin and the cookie.
- **Transcriber uses the installed model folder first**, then the Hugging Face id (downloading into the ScriptCut
  models folder, never the user's HF cache). Default device is CPU int8; overrides are `SCRIPTCUT_MODEL`,
  `SCRIPTCUT_DEVICE`, `SCRIPTCUT_COMPUTE_TYPE`.
- **`apply_ai_smart_draft` no longer deletes retake words** (it only cuts pauses and returns suggestions) — the audit's
  auto-apply bug; covered by `tests/engine/test_first_cut_rules.py`.
- **Tight pacing no longer carries `playback_speed: 1.1`.**
- **Documents** uses the Windows known folder (OneDrive redirection) when it lies inside the user profile.
- Kept: engine calls FFmpeg by bare name after `configure_local_engines()`; Task 7 calls it again after install and
  flattens the BtbN zip into `tools/ffmpeg/bin`.

## Task 7: first-run setup

- **Second mirror:** the code tries every URL in a file's `urls` list in order (tested). The pinned manifest lists only the
  original source for now (BtbN release, Hugging Face at a pinned revision). The ScriptCut GitHub release will be added
  as the second URL when the repo is published, because it does not exist yet and a made-up URL would only fail.
- **Model hashes** were computed from the Hugging Face cache at the pinned revision `0a363e91…` (same bytes as the
  download). The FFmpeg hash is GitHub's own asset digest; the download itself was not run in the build session.
- **Run checks:** FFmpeg must answer `-version`; the model must load and transcribe 2 s of silence. The encoder list is
  not checked at setup time: the export picks a working encoder with a 1-frame test encode (Task 6).
- **Status does not run the model check** (it would take several seconds on every call); it checks the file sizes.
- **Disk check:** 3 GB free on the drive the files go to, before any download; the message names the drive.

## Review of Tasks 3–6 (fixed)

- **One export at a time, atomically:** `Jobs.start_exclusive` checks and starts under one lock (a double click got two exports writing the same file).
- **Preview build failures are harmless:** `make_proxy` returns None on any error; a transcription job only deletes its media if no project was saved yet.
- **Encoder:** the 1-frame test now uses the exact export arguments (`encoders.video_args`); `-tune uhq` is gone. If the first piece of an export fails, the next encoders in the chain are tried.
- **One ScriptCut per work folder:** a lock file in the temp folder (released by Windows if the app dies). A second launch opens the running app's address instead of starting a second server.
- **Delete:** refused while an export or attach runs. Files are moved by plain rename, media first, and put back if any rename fails ("still in use" message instead of a half-moved project).
- **Attached video slightly shorter than the audio:** the project takes the shorter length, and the export trims keep segments to the real video length.
- **Deferred (minor):** failed-export leftovers in the exports folder; non-Latin names becoming "recording"; `CON.backup`-style names; names with `..` rejected; the 413 wording on size mismatch; a late duplicate chunk truncating; `finish` race; no free-space check for uploads and no trash purge; two attaches at once; one transcription at a time; some raw engine messages; stale-tab bad id → 422 instead of 409.

## Task 8: the 4-step UI

- **Look:** graphite background, one accent (amber), a red used only to mark cut words and pauses, Inter (variable, OFL, bundled from the fontsource package), Lucide-style inline SVG icons. The transcript is the editing surface; the "Cut 0:16.2 → 0:09.7" figure is the one large number.
- **Time format:** tenths of a second for recordings under 10 minutes (so one cut word visibly changes the figure), m:ss above that.
- **Interaction:** click a word to cut or bring it back; drag (mouse) to select several, then Cut / Bring back / Play / Fix word in a small bar; right-click or long-press a word for the "More" menu (Fix word, Play from here). Taps on phones toggle a word. Pause chips are shown only for pauses of 0.4 s or more.
- **Phone:** player, then undo/redo and time saved, then the transcript, then captions, attach notice and Continue. Every button is at least 44 px tall at 390 px (a test checks this); pause chips are 44 px tall there too.
- **Captions preview:** while paused, the overlay shows the next caption so the chosen style is visible.
- **`GET /api/project?if_open=1`** returns `null` when no project is open, so the start-up check does not log a 404 in the browser console.
- **UI tests** use Playwright with the installed Edge or Chrome (`channel="msedge"`), so no browser download is needed. Playwright string predicates need `eval`, which the CSP rightly blocks, so the tests use function predicates.
- **Not in v1 UI:** keyboard-only word navigation (arrow keys through words). Keyboard users can still play, undo/redo, use every button, and cut by selecting with Shift+click. Recorded as a follow-up.

## Task 9: launcher and packaging (2026-12-11; Sandbox run open)
- **Python 3.12.10 embeddable** is pinned: it is the last 3.12 release with Windows binaries. python.org publishes
  only an MD5 for it, so the bootstrap checks that MD5 and a SHA-256 computed on 2026-12-11 from a download
  whose MD5 matched (`4acbed6d...25a3c3`).
- **pip 26.3.1 wheel** pinned by PyPI's SHA-256 and run as a module from inside the wheel through a `runpy`
  shim. `python pip.whl\pip install` failed: pip refuses to modify itself on Windows when started that way.
  No get-pip.py.
- **The bat calls the bootstrap on every start** (the plan said only when python.exe is missing), so a changed
  requirements.txt is installed after an update. The bootstrap skips when a python.exe from the runtime is
  running, so packages are never changed under a live app.
- **python.exe is swapped in last**: it marks the runtime as present, so an interrupted swap is redone.
- **VC++ runtime**: installed only if `ctranslate2, av, onnxruntime, numpy, faster_whisper` fail to import;
  the download is accepted only with a valid Microsoft Authenticode signature (no fixed hash: aka.ms changes).
- **The embeddable Python ignores the working folder and PYTHONPATH**, so the bat adds the app folder with a
  `runpy` shim; `%~dp0.` avoids a trailing backslash escaping the closing quote.
- **CI** installs FFmpeg through `scriptcut.setup.tools.install` (same pinned download and check as the setup
  screen). A second CI job runs the bootstrap twice on Windows PowerShell 5.1 and imports the packages.
- Known nit: pip's `Scripts\*.exe` wrappers point at the staging folder after the swap. The app never uses them.

## Task 10: full verification (2026-12-12)

- `pytest -q` with only the LGPL FFmpeg the app installs on PATH and the fixtures rebuilt from scratch:
  186 passed, 2 skipped (caption burner, not in the free core), 51 xfailed (each with its reason).
- **The tests assumed a GPL FFmpeg.** Clip generation used `libx264` and one test used the `mpdecimate`
  filter; neither is in the LGPL build, so CI (which installs that build) would have failed. Test clips now
  come from `tests/media.py` `vcodec()`: libx264 when present, else the built-in `mpeg4`. The VFR screen
  clip uses `select` + `-fps_mode vfr` (same frames at 0, 3, 6, 9 s). `make_fixtures.py` uses `-q:v 31` so
  `talk.mp4` (1080x1920) stays at about 8.6 MB, under three 8 MiB upload parts.
- `scriptcut/engine/proxy_manager.py` still falls back to libx264, but nothing in the app calls it (the
  server builds previews through `encoders.pick`). Left as is; remove it when the engine is trimmed.
- UI tests: 5 passed (setup gating at both sizes, desktop video flow, phone audio-first flow, 10k words).
- Click audit: `scripts/button_audit.py`, results in `notes-button-audit.md` (89 checks, 0 failed after
  two UI fixes: stepper locked during the first cut; drag back to the first word selects just it).
- Personal data: `test_no_personal_data` passes on the working tree. In `git log -p` the forbidden list
  matches the first docs commit (removed in the next commit), one brand string in a test (added and
  removed in two later commits) and the author name and email of every commit. Publishing from a squashed
  orphan commit removes all of it; pick the public author identity at that point.

## Publishing (2026-12-12; published)

- Local branch `public-v1` is one parentless commit whose tree equals `main`, authored with the
  owner's chosen public identity. The forbidden list finds nothing in its tree or commit message.
  A fresh clone of it passes the full suite.
- Published 2026-12-12: `public-v1` was pushed as the public repo's `main` (local remote `public`).
  Do not rebuild or force-push it any more. For each later change on `main`, add one child commit with
  the chosen public identity in `GIT_AUTHOR_NAME`, `GIT_AUTHOR_EMAIL`, `GIT_COMMITTER_NAME`,
  `GIT_COMMITTER_EMAIL`:
  `git branch -f public-v1 $(git commit-tree "main^{tree}" -p public-v1 -F <message file>)`, then
  `git push public public-v1:main`.
- The first push failed CI at parse time: an unquoted `--only-binary=:all: -r` in the workflow is
  invalid YAML (`: ` starts a mapping). The run line is now quoted.
- Push only `public-v1` (as the public repo's `main`), never `main`: `main` keeps the history with
  personal data. The GitHub account name that owns the repo is public too, so choose it with that in mind.
- 2026-12-13: release `deps-v1` on the public repo mirrors all six setup files (GitHub asset digests match the
  pinned SHA-256). Each manifest `urls` list now has the release URL second, after the original source.
  `test_no_personal_data` allows only the `github.com/<owner>/scriptcut/` prefix, since release URLs must name the owner.
- Known nit: the UI tests rewrite `docs/screenshots/*.png` on every run.
- 2026-12-12: the measured-layout caption burner (burned captions drawn from the Storyboard layout) landed
  in the paid Studio only. It is not part of the free core: there is no Storyboard here and the caption
  burner test stays skipped. No code change was needed here before publishing.
- 2026-12-13: Setup supports multiple pinned Whisper models and saves the active model and CPU or GPU choice in the models folder. Existing Turbo installs remain usable without settings.
- 2026-12-31: Frame shape, several clips, Clean voice, lossless master, export bar with free space check, and phone editing.
  - Clips are stored in `meta.clips` by media id, with one joined preview file. The export reads the original recordings.
    Clip and preview ids are also kept in `meta.old_media`, so deletion and the start-up clean-up treat them as in use.
  - Frame shape has a position slider. There is no face search: it would need another model.
  - Phone editing binds only to a 100.64.0.0/10 address from the Tailscale command, has its own cookie, and blocks setup,
    Explorer and the phone switch itself from the phone.
  - A lossless master needs clips with the same picture size, colour and sound format. It ignores the frame shape.

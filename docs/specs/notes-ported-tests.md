# Ported engine tests

Source tests were copied into `tests/engine/` with `core.` → `scriptcut.engine.`.

## Not copied
| Source test | Why |
|---|---|
| test_append_clips, test_multipart_sync, test_multi_angle_sync | multi-camera / multi-part sources are Pro or later |
| test_render_runner, test_scenes, test_storyboard_bridge, test_timeline_*, test_zoom_api | modules not in the free core |
| test_traits_gap_wiring | the personal creator-traits pacing profile and the timeline module were removed |
| test_workflow::test_launch_uses_separate_copy (still present, xfails) | desktop NLE launcher is a non-goal |

## xfail (with reason) — listed in `tests/engine/conftest.py`
- **Real-voice fixtures** (9 tests in test_audio_events, test_cut_geometry, test_transcriber, test_word_timing): they need
  short clips of the original creator's voice. Personal recordings are not published. The same behaviour is covered by
  the synthetic-speech fixtures in `tests/server`.
- **Pre-existing failures** (5 tests in test_cut_geometry: manual cut edges with no audio envelope): they fail in the
  source app as well. Manual cut edges are not exposed in Free v1.
- **Personal traits** (3 tests in test_creator_traits): channel-specific traits, 1.1x playback and the proposed-trait
  seed file were removed.
- **Caption hand-off export** (1 test in test_caption_emphasis_stitch): `caption_export` is not part of the free core.
- **Old server endpoints** (`tests/engine/legacy_server.py`): any ported test that called the old `web_server` module
  xfails at the first call with reason "old web_server endpoint; replaced by the new server API (tests/server)".

## Skipped
- test_caption_emphasis_stitch: 2 tests skip themselves because the external caption burner script is not present.

## Edits to kept tests
- Old fast pacing key → `tight`; caption preset → `bold_pop`.
- The EDL, scene-fingerprint and Zoom re-transcribe asserts in test_sentence_reorder were dropped (modules not copied).
- Test media temp folder comes from `scriptcut.config` (an isolated temp dir set by `tests/conftest.py`).

## xfail audit (2026-12-03)

An independent check of all 52 xfails found no port regressions:
- the 10 voice-fixture tests pass on this engine when pointed at the private recordings;
- the 28 legacy and feature tests cover things Free does not have;
- the remaining tests also fail in the source app.

One of those, `test_tail_cut_does_not_keep_deleted_word`, was a real bug on a live path: a cut at the end of the video kept up to 350 ms of the deleted outro. It is now fixed (the tail cut is capped at the first deleted word) and the test runs normally.

Also fixed: a missing `logger` in `drift_schema.py` that turned a failed pause harmonisation on project open into a `NameError`.

The xfail markers are now `strict=True`.

The voice count is 10, not 9. `test_no_envelope_falls_back` and `test_user_edge_overrides` also need a voice fixture, and the first of them has an out-of-date expectation (the "struck word removed whole" rule). `test_workflow` xfails as a whole because its setUp touches the old server.

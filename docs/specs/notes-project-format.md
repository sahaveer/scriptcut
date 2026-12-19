# Notes: the `.scriptcut` project format (version 1)

One file per project, `projects/<id>.scriptcut` (JSON, UTF-8, written atomically with a `.bak`).
It replaces the old pair `<id>.drift` (version 11) + `<id>.json`. ScriptCut never writes `.drift` again.

Code: `scriptcut/project_format.py` (read, write, migrate) and `scriptcut/server/state.py` (load and save
boundary, listing, revisions, sections, layout).

## Top level

| Key | Content |
|---|---|
| `format` | `"scriptcut-project"` |
| `version` | `1` |
| `revision` | project revision at the last save (32 hex) |
| `meta` | ScriptCut metadata (was `<id>.json`), minus the media keys below |
| `media` | `media_id, proxy_id, kind, aspect, width, height, fps, raw_duration, assets` |
| `edit` | edit fields and the other model fields the round trip needs |
| `captions` | shared caption state |
| `extensions` | `{<extension_id>: {...}}`, opaque, written back exactly as loaded |

## Field table: what the `.drift` round trip carried and where it lands

`.drift` source: `DriftProjectModel.to_drift_json` (writer) and `load_from_drift_file` (reader).

| Model attribute | `.drift` location | `.scriptcut` location | Notes |
|---|---|---|---|
| `project_name` | `projectName` | `edit.project_name` | |
| `project_id` | `id` | `edit.project_id` | |
| `created_at` | `createdAt` | `edit.created_at` | |
| `fps` | `fps`, `assets[0].fps` | `media.fps` | |
| `width`, `height` (canvas) | `width`, `height` | `edit.canvas_width`, `edit.canvas_height` | judgement call 1 |
| `orig_width`, `orig_height` | `assets[0].width/height` | `media.width`, `media.height` | judgement call 1 |
| `raw_duration` | `assets[0].durationUs` / 1e6 | `media.raw_duration` | stored exactly (the `.drift` kept microseconds) |
| `asset_duration_us` | `assets[0].durationUs` | `edit.asset_duration_us` | |
| `asset_id` | `assets[0].id` | `edit.asset_id` | |
| `video_path` | `assets[0].path` | not stored | resolved from `media.media_id` on load (judgement call 2) |
| `words` | `aiStudio.words` | `edit.words` | edit field |
| `silences` | `aiStudio.silences` | `edit.silences` | edit field |
| `timeline_order` | `aiStudio.timelineOrder` | `edit.timeline_order` | edit field |
| `cut_edges` | `aiStudio.cutEdges` | `edit.cut_edges` | edit field; sanitised on load as before |
| `tail_padding_sec` | `aiStudio.tailPaddingSec` | `edit.tail_padding_sec` | edit field |
| `lead_in_sec` | `aiStudio.leadInSec` | `edit.lead_in_sec` | edit field |
| `sentence_gap_sec` | `aiStudio.sentenceGapSec` | `edit.sentence_gap_sec` | edit field, `null` when unset |
| `intra_sentence_clamp_sec` | `aiStudio.intraSentenceClampSec` | `edit.intra_sentence_clamp_sec` | edit field, `null` when unset |
| `active_pacing_profile` | `aiStudio.activePacingProfile` | `edit.active_pacing_profile` | edit field |
| `audio_enhanced` | `aiStudio.audioEnhanced` | `edit.audio_enhanced` | |
| `caption_position_x/y` | `aiStudio.captionPosX/Y` | `edit.caption_position_x/y` | judgement call 3 |
| `caption_custom_styles` | `aiStudio.captionCustomStyles` | `edit.caption_custom_styles` | judgement call 3 |
| companion fields | `aiStudio.companionVideo` | `edit.companion_video` (`null` when no path) | |
| `timeline_parts` | `aiStudio.timelineParts` | `edit.timeline_parts` | |
| `broll_clips` | `aiStudio.brollClips` | `edit.broll_clips` | |
| `story_plan` | `aiStudio.storyPlan` | `edit.story_plan` | |
| `input_project_dir` | `aiStudio.inputProjectDir` | `edit.input_project_dir` | |
| `sources`, `clip_offsets`, `proxy_path` | `aiStudio.sources/clip_offsets/proxy_path` | `edit.sources/clip_offsets/proxy_path` | verbatim, as the `.drift` held them |
| `caption_style` | `aiStudio.captionStyle` | `captions.default_style.preset` | caption edit field |
| `caption_style_fields` (new) | - | `captions.default_style.fields` | stored, never read by the free app |
| `caption_cues` | `aiStudio.captionCues` | `captions.cues` | caption edit field |
| `caption_emphasis_groups` | `aiStudio.captionEmphasisGroups` | `captions.emphasis_groups` | caption edit field |
| `caption_word_entries` (new) | - | `captions.word_entries` | caption edit field |
| `caption_transcript_words` (new) | - | `captions.caption_words` | caption edit field |
| `caption_seam_word_ids` (new) | - | `captions.seam_word_ids` | caption edit field |
| - | - | `captions.revision` | caption content hash (below) |
| - | - | `captions.layout` | measured layout, stamped with `caption_revision` |
| `other_tracks`, `read_only`, `_source_document` | tracks, desktop document | not stored | only for desktop-edited `.drift`; such a file is not migrated (judgement call 4) |
| `audio_envelope` | not saved | not stored | cached in `<id>.env.npy` next to the project as before |

Volatile values the `.drift` writer stamped on every save (the round-trip tests strip them):
`modifiedAt`, the video clip ids (`clip_<n>_<random>`), and `aiStudio.timelineHash` (a hash over the clip ids).

`meta` keeps every `<id>.json` key except `media_id`, `proxy_id`, `kind`, `aspect` (those live in `media`).
In memory `Studio.meta` stays one flat dict, so the rest of the server is unchanged.

## Caption revision

`caption_revision(model)` is the first 16 hex characters of the SHA-256 of the canonical JSON
(`sort_keys=True`, compact separators) of `caption_inputs(model)`: preset, style fields, cues, emphasis groups,
word entries, caption words, seam word ids, caption position, custom styles, and the kept segments rounded to
3 decimals. Cue times map to output time through the kept segments, so a pause-only cut, a pacing or a padding
change also changes the revision. Undo restores the same content, so it restores the same hash.

## Keys this version does not write itself

Unknown top-level keys, unknown `media` keys and `media.assets` are read with the document and written back
unchanged on every save. Start-up cleanup counts every `media.assets[].media_id` as referenced.

## Judgement calls

1. **Canvas and media size.** `media.width/height` describe the media file (`orig_width/orig_height`). The output
   canvas size is an edit-side value, stored as `edit.canvas_width/canvas_height`.
2. **No absolute paths for the main media.** `video_path` is resolved from `media.media_id` on every load (as the
   old open already did, overriding the `.drift` path). If the media folder is missing, the model gets an empty
   path and the project still opens. `sources` and `proxy_path` are kept verbatim because the round trip needs them.
3. **Legacy caption position and custom styles** are not edit fields and are not part of the extension-owned
   `default_style.fields` bag, so they sit in `edit` under their model names. They still count as caption inputs.
4. **Migration scope.** A pair is migrated only when both `<id>.drift` and `<id>.json` exist, the `.json` is an
   object, the `.drift` loads, it is not a desktop-edited (read-only) document, and its media resolves (the
   project's media folder from `media_id`, else the path inside the `.drift`). Otherwise it is skipped, logged and
   not listed. Old files are never changed. Migration runs on list and on open.
5. **Load-time normalisation** (cut-edge sanitising, duration reconciliation, pause settling) runs on every load,
   for both formats, exactly as the `.drift` reader did, so opening a project behaves as before.
6. **Revision on open.** Opening a project takes the revision stored in the file when it is valid, so the file and
   the open project agree. Every save writes the new revision first and the project takes it only on success.
7. **Section handlers.** A section's `on_load` runs on open and `on_save` on every save. If either raises, the error
   is logged and the section is kept as held, so a broken extension can never block saving or lose data.
8. **Stale layout.** `caption_layout()` returns the layout only while its stamp matches the current caption
   revision; after an undo back to that content it is valid again.
9. **Unreadable `.scriptcut`** (bad JSON, wrong format or version): logged and left out of the list; never changed.
10. **Failed migrations** are remembered by `(id, .drift mtime_ns, .json mtime_ns)` and retried only when a file
    changes. Start-up cleanup never touches previous-format files, including a `.drift` without its `.json`.

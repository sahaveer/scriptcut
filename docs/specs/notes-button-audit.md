# Button audit (Task 10, 2026-12-12)

Every visible control on every step, clicked in Microsoft Edge (Playwright, headless) against a running app
(`python -m scriptcut --port 8532`, work folders redirected to a temp folder, the LGPL FFmpeg and the
installed speech model). Media: `tests/fixtures/generated/talk.mp3`, then `talk.mp4` attached to it.
Each row checks the visible result (state, toast, edited length, playback), not only that the click landed.

Result: 89 checks, 0 failed.

## Found and fixed during the audit

- The stepper's Add button stayed clickable during the AI first cut. Clicking it showed Add, then the finished
  job pulled the user back to Review about 15 s later. The stepper is now locked while the first cut runs
  (`scriptcut/web/js/app.js`); the step has no cancel and moves to Review by itself, as the design says.
- The selection bar's "Fix word" (shown for a one-word selection) could not be reached with a mouse: a
  press-and-release on one word cuts it, and dragging back onto the first word kept the two-word selection.
  Dragging back onto the first word now selects just that word (`scriptcut/web/js/transcript.js`).

## Notes

- Phone (390x844, touch): a tap cuts one word. Multi-select, the selection bar and the right-click menu are
  desktop-only by design; the long-press menu was not testable headless.
- Open folder was stubbed in the browser so no Explorer window opened; the request is checked, the route
  itself is covered by the server tests.
- "?" opens the shortcuts only on the Review step; the help button works on every step.
- Accepting the last AI suggestion collapses the suggestions panel; Undo restores the suggestion with the
  panel collapsed.

## Checks

| Size | Step | Control | Result | What happened |
|---|---|---|---|---|
| desktop 1440x900 | 1 Add | Keyboard shortcuts (?) button | pass | opens, Close and Escape close it |
| desktop 1440x900 | 1 Add | Stepper | pass | add:off, progress:off, review:off, export:off (no project yet) |
| desktop 1440x900 | 1 Add | Layout | pass | no sideways scroll (1440<=1440) |
| desktop 1440x900 | 1 Add | Choose file (keyboard) | pass | Enter opens the file picker (multiple=False) |
| desktop 1440x900 | 1 Add | Choose file (click) | pass | click opens the file picker |
| desktop 1440x900 | 1 Add | Wrong file type | pass | toast: Choose a video (MP4, MOV) or audio file (MP3, WAV, M4A). |
| desktop 1440x900 | 1 Add | Drop zone | pass | highlights on drag-over, clears on leave |
| desktop 1440x900 | 1 Add | Frame shape (3 options) | pass | each selects only itself: Vertical 9:16, Horizontal 16:9, Square |
| desktop 1440x900 | 1 Add | Start AI first cut | pass | progress shown, stepper locked, then review with 26 words |
| desktop 1440x900 | 2 AI first cut | Layout (progress) | pass | checked during Start (no controls on this step except Try again on error) |
| desktop 1440x900 | 3 Review | Layout | pass | no sideways scroll (1440<=1440) |
| desktop 1440x900 | 3 Review | Stepper | pass | add:on, progress:off, review:off, export:on |
| desktop 1440x900 | 3 Review | Attach video (keyboard) | pass | Enter opens the file picker (input.click fired) |
| desktop 1440x900 | 3 Review | Export before attaching (Back to review) | pass | audio-only export says attach first; Back to review returns |
| desktop 1440x900 | 3 Review | Attach video | pass | uploads, attaches, notice hides |
| desktop 1440x900 | 3 Review | AI suggestions toggle | pass | AI suggestions (1): opens and closes |
| desktop 1440x900 | 3 Review | Suggestion: Listen | pass | plays from the repeated take |
| desktop 1440x900 | 3 Review | Suggestion: Accept (+Undo) | pass | Cut 0:16.2 → 0:09.6 -> Cut 0:16.2 → 0:07.3; Undo brings it back |
| desktop 1440x900 | 3 Review | Suggestion: Dismiss (+Ctrl+Z) | pass | removes it; Ctrl+Z brings it back |
| desktop 1440x900 | 3 Review | Pacing (Tight, Relaxed, Natural) | pass | tight 0:09.6; relaxed 0:10.3; natural 0:09.6 |
| desktop 1440x900 | 3 Review | Word click | pass | click cuts (Cut 0:16.2 → 0:09.6 -> Cut 0:16.2 → 0:09.3); Undo restores |
| desktop 1440x900 | 3 Review | Redo / Ctrl+Z / Ctrl+Y | pass | Redo button, Ctrl+Z, Ctrl+Y all work |
| desktop 1440x900 | 3 Review | Select several words (drag) | pass | selection bar: Cut, Play, Clear selection |
| desktop 1440x900 | 3 Review | Selection bar: Play | pass | plays from the selection |
| desktop 1440x900 | 3 Review | Selection bar: Cut | pass | Cut 0:16.2 → 0:09.6 -> Cut 0:16.2 → 0:08.1; selection clears |
| desktop 1440x900 | 3 Review | Selection bar: Bring back | pass | selecting cut words offers Bring back: Cut 0:16.2 → 0:08.1 -> Cut 0:16.2 → 0:09.6 |
| desktop 1440x900 | 3 Review | Backspace / Enter on selection | pass | Backspace cuts the selection, Enter brings it back |
| desktop 1440x900 | 3 Review | Selection bar: Clear (x) | pass | hides the bar |
| desktop 1440x900 | 3 Review | Selection bar: Fix word | pass | prompt, word text changes; Undo restores |
| desktop 1440x900 | 3 Review | Right-click menu | pass | menu: Fix word, Play from here; both work; outside click closes |
| desktop 1440x900 | 3 Review | Pause chip | pass | 5 chips; click toggles, Ctrl+Z restores |
| desktop 1440x900 | 3 Review | Play / pause (button, Space) | pass | button and Space play/pause; label switches |
| desktop 1440x900 | 3 Review | Position slider | pass | seek to middle -> 6.8s (raw) |
| desktop 1440x900 | 3 Review | ? key | pass | ? opens help, Escape closes |
| desktop 1440x900 | 3 Review | Captions switch + 4 styles | pass | switch shows/hides styles; each style selects: bold_pop, clean, neon, bilingual |
| desktop 1440x900 | 3 Review | (set-up) cut one word before export | pass | Cut 0:16.2 → 0:09.5 |
| desktop 1440x900 | 3 Review | Continue to export | pass | opens Export |
| desktop 1440x900 | 4 Export | Layout | pass | no sideways scroll (1440<=1440) |
| desktop 1440x900 | 4 Export | Enhance voice + captions file switches | pass | toggle on/off: Enhance voice, Include captions file (.srt) |
| desktop 1440x900 | 4 Export | Export video | pass | Saved talk_v9.mp4 and its captions file. |
| desktop 1440x900 | 4 Export | Open folder | pass | sends POST /api/exports/<id>/reveal (stubbed so no Explorer window opens) |
| desktop 1440x900 | 4 Export | Play (exported file) | pass | plays the export (9.5s) |
| desktop 1440x900 | 4 Export | Export again | pass | Saved talk_v10.mp4 and its captions file. |
| desktop 1440x900 | 4 Export | Stepper (Review <-> Export) | pass | Review and Export steps switch both ways |
| desktop 1440x900 | 1 Add (return) | Recent project: open | pass | 1 recent project(s); open goes to Review |
| desktop 1440x900 | 1 Add (return) | ScriptCut logo link | pass | reloads; reopens the current project |
| desktop 1440x900 | 1 Add (return) | Recent project: delete | pass | confirm, then removed from the list |
| desktop 1440x900 | all | Console errors | pass | none |
| phone 390x844 | 1 Add | Keyboard shortcuts (?) button | pass | opens, Close and Escape close it |
| phone 390x844 | 1 Add | Stepper | pass | add:off, progress:off, review:off, export:off (no project yet) |
| phone 390x844 | 1 Add | Layout | pass | no sideways scroll (390<=390) |
| phone 390x844 | 1 Add | Choose file (keyboard) | pass | Enter opens the file picker (multiple=False) |
| phone 390x844 | 1 Add | Choose file (click) | pass | click opens the file picker |
| phone 390x844 | 1 Add | Wrong file type | pass | toast: Choose a video (MP4, MOV) or audio file (MP3, WAV, M4A). |
| phone 390x844 | 1 Add | Drop zone | pass | highlights on drag-over, clears on leave |
| phone 390x844 | 1 Add | Frame shape (3 options) | pass | each selects only itself: Vertical 9:16, Horizontal 16:9, Square |
| phone 390x844 | 1 Add | Start AI first cut | pass | progress shown, stepper locked, then review with 26 words |
| phone 390x844 | 2 AI first cut | Layout (progress) | pass | checked during Start (no controls on this step except Try again on error) |
| phone 390x844 | 3 Review | Layout | pass | no sideways scroll (390<=390) |
| phone 390x844 | 3 Review | Stepper | pass | add:on, progress:off, review:off, export:on |
| phone 390x844 | 3 Review | Attach video (keyboard) | pass | Enter opens the file picker (input.click fired) |
| phone 390x844 | 3 Review | Export before attaching (Back to review) | pass | audio-only export says attach first; Back to review returns |
| phone 390x844 | 3 Review | Attach video | pass | uploads, attaches, notice hides |
| phone 390x844 | 3 Review | AI suggestions toggle | pass | AI suggestions (1): opens and closes |
| phone 390x844 | 3 Review | Suggestion: Listen | pass | plays from the repeated take |
| phone 390x844 | 3 Review | Suggestion: Accept (+Undo) | pass | Cut 0:16.2 → 0:09.6 -> Cut 0:16.2 → 0:07.3; Undo brings it back |
| phone 390x844 | 3 Review | Suggestion: Dismiss (+Ctrl+Z) | pass | removes it; Ctrl+Z brings it back |
| phone 390x844 | 3 Review | Pacing (Tight, Relaxed, Natural) | pass | tight 0:09.6; relaxed 0:10.3; natural 0:09.6 |
| phone 390x844 | 3 Review | Word click | pass | tap cuts (Cut 0:16.2 → 0:09.6 -> Cut 0:16.2 → 0:09.3); Undo restores |
| phone 390x844 | 3 Review | Redo / Ctrl+Z / Ctrl+Y | pass | Redo button, Ctrl+Z, Ctrl+Y all work |
| phone 390x844 | 3 Review | Multi-select, selection bar, right-click menu | pass | not on touch by design (tap cuts one word); long-press menu not testable headless |
| phone 390x844 | 3 Review | Pause chip | pass | 5 chips; click toggles, Ctrl+Z restores |
| phone 390x844 | 3 Review | Play / pause (button, Space) | pass | button and Space play/pause; label switches |
| phone 390x844 | 3 Review | Position slider | pass | seek to middle -> 6.8s (raw) |
| phone 390x844 | 3 Review | ? key | pass | ? opens help, Escape closes |
| phone 390x844 | 3 Review | Captions switch + 4 styles | pass | switch shows/hides styles; each style selects: bold_pop, clean, neon, bilingual |
| phone 390x844 | 3 Review | (set-up) cut one word before export | pass | Cut 0:16.2 → 0:09.5 |
| phone 390x844 | 3 Review | Continue to export | pass | opens Export |
| phone 390x844 | 4 Export | Layout | pass | no sideways scroll (390<=390) |
| phone 390x844 | 4 Export | Enhance voice + captions file switches | pass | toggle on/off: Enhance voice, Include captions file (.srt) |
| phone 390x844 | 4 Export | Export video | pass | Saved talk_v11.mp4 and its captions file. |
| phone 390x844 | 4 Export | Open folder | pass | sends POST /api/exports/<id>/reveal (stubbed so no Explorer window opens) |
| phone 390x844 | 4 Export | Play (exported file) | pass | plays the export (9.5s) |
| phone 390x844 | 4 Export | Export again | pass | Saved talk_v12.mp4 and its captions file. |
| phone 390x844 | 4 Export | Stepper (Review <-> Export) | pass | Review and Export steps switch both ways |
| phone 390x844 | 1 Add (return) | Recent project: open | pass | 1 recent project(s); open goes to Review |
| phone 390x844 | 1 Add (return) | ScriptCut logo link | pass | reloads; reopens the current project |
| phone 390x844 | 1 Add (return) | Recent project: delete | pass | confirm, then removed from the list |
| phone 390x844 | all | Console errors | pass | none |

# EDGE builder: heuristic usability evaluation

**Date:** 2026-11-30 · **Version evaluated:** `main` @ 814e7c1 · **Method:** Nielsen's 10 heuristics, severity 0–4

## Status

The 10 major issues (U-01 to U-10) are **fixed**. All of the work landed together on 2026-11-30.

| Issue | Fix |
|---|---|
| U-01 Timeline | The ruler sits above the bars on the same scale, and tick labels are thinned when there isn't room. The cause was an unscoped library CSS rule. |
| U-02 Correct answer that can't be given | A new error in Check, validate and preflight, with a one-click "Add y to the keys". The test-run verdict warns instead of "passed". |
| U-03 Saving | Autosave (on by default, can be turned off in Preferences). The YAML view keeps the draft and shows parse errors inline, on the right line. Home marks unsaved changes. |
| U-04 Unreadable files | Home and Open… list them with "Open the text to fix it". Import recognises EDGE YAML. |
| U-05 Live console | A "Timing & output" health strip. No sound device is a must-fix item before a real session of an experiment that plays sounds. |
| U-06 Export all sessions | The scope is explicit. Merged files have a `dry_run` column, test runs are named `test-01`, and errors use plain words. |
| U-07 History | Each version has a change summary, times show seconds, the current version is marked, Restore shows a preview, and Restore can be undone. |
| U-08 Cameras | Add device lists every kind, follows the feature switches, and search finds Expert-only kinds. |
| U-09 Trial-list link | The source chip is always visible inside a trial list. "Not used yet: link it…" is on the column header. |
| U-10 Picture file names | Bare names resolve in `images/`, `sounds/` and `videos/`. Empty cells are flagged, and names that match in more than one folder are reported. |

The severity 2 and 1 issues are still open.

## Method

Three evaluators worked independently. Each one drove the real builder in Chromium with Playwright, using real clicks and key presses. Each started from a fresh config, so the defaults were Simple mode with the assistant off. Every screen was checked at 1440×900 and at 1024×700, in light and dark mode.

| Evaluator | Perspective | Main paths |
|---|---|---|
| E1 | First-time researcher who is not a programmer | Home → wizard → build screens, trial list and timing → Try it → test run → Data; adapting the Stroop example |
| E2 | Lab researcher who uses EDGE every week | Task library and themes, Run page and live console (real sessions under a virtual display), Data and export, devices and plug-and-play, feature settings, history, multi-select and copy/paste |
| E3 | Accessibility, visual design and errors | Keyboard-only use, focus, contrast (measured as WCAG ratios), 1024 px layout, broken or missing files, invalid input, undo, help and tutorials |

**Merging.** Duplicate findings were merged into one issue. The consensus severity takes the evaluators' ratings and weighs them by three things:

- **Frequency:** how often target users will meet the problem.
- **Impact:** lost work, wrong data or a lost session counts most.
- **Persistence:** whether users can learn their way around it.

The **Found by** column shows which evaluators found each issue independently. Issues found by more than one are the most reliable.

**Severity scale (Nielsen):**

| Severity | Meaning |
|---|---|
| 0 | Not a problem |
| 1 | Cosmetic |
| 2 | Minor: low priority |
| 3 | Major: important to fix, high priority |
| 4 | Catastrophe: must fix before release |

## Summary

| Severity | Count |
|---|---|
| 4 (catastrophe) | 0 |
| 3 (major) | 10 |
| 2 (minor) | 21 |
| 1 (cosmetic) | 5 |
| **Total** | **36** |

**No catastrophes were found.** Every core task could be completed, and recovery paths exist for the worst failures.

**The major issues fall into three themes:**

1. **The app reports "all good" when it isn't.**
   - Correct answers that can't be pressed still pass the check (U-02).
   - The live console stays green while frames drop and sound is missing (U-05).
   - Files with a YAML error disappear from the lists (U-04).
2. **Work and data can be lost or mixed up.**
   - Builder edits are not autosaved, and draft YAML is thrown away (U-03).
   - Versions in History look identical, and a restore can't be undone (U-07).
   - "Export all sessions" mixes test runs in as participant 001 (U-06).
3. **Core features are hard to find.**
   - The link from a component to a trial-list column only appears on hover (U-09).
   - Uploaded pictures can't be referenced by the name the app shows (U-10).
   - Cameras can't be added from Add device (U-08).
   - The timeline ruler doesn't line up with the bars (U-01).

## Issues

### Severity 3: major

| ID | Issue | Heuristics | Where | Found by |
|---|---|---|---|---|
| U-01 | **The timeline ruler doesn't line up with the bars.** `.tl-grid` lays out the ruler and the tracks in two side-by-side columns. The ruler sits over empty space, the bars are about 164 px wide with no scale, the tick labels collide ("2.53.0 s"), and the playhead doesn't sit under the ruler. At 1024 px the Rules row is cut off. ![](usability/u01_timeline.png) | H1, H8 | Build › Screen › timeline (every screen) | E1, E3 |
| U-02 | **A correct answer participants can't press isn't flagged, and the test run still "passes".** Example: adding a YELLOW/`y` row to Stroop when the keys are r/g/b, or a constant `xx`. The check says "No problems" and the test run is a green "passed", even at 0 % correct. The wizard catches the same mistake; the builder doesn't. ![](usability/u02_impossible_answer_passes.png) | H5, H9, H1 | Key press inspector, trial list, Check, Test run | E1 |
| U-03 | **Builder edits are not autosaved, and draft YAML is thrown away.** After an edit, "Unsaved changes" stays for 20 s or more. Going Home doesn't prompt, and Home shows no unsaved marker. Closing the tab lost work for two evaluators, and there's no draft recovery. Undoing back to the saved state still shows the experiment as changed. Text typed in the YAML view disappears when you switch views, with no warning. YAML parse errors appear only in a toast, which names the wrong line and covers the Apply button. The wizard, templates and the library *do* save straight away, so the save model is inconsistent. ![](usability/u03_yaml_error.png) | H3, H5, H1, H4, H9 | Build header, Home, Expert › YAML tab | E1, E2, E3 |
| U-04 | **Experiment files with a YAML error disappear from Home and from Open… without a word.** Import then calls such a file "not a PsychoPy… experiment" instead of reporting the error on its line. ![](usability/u04_broken_file_missing.png) | H9, H1 | Home, Open…, Import | E3 |
| U-05 | **The live console stays all green while the session is broken.** In one session 27.6 % of frames dropped, and the auditory experiment had no sound device. Both showed up only afterwards, on Data. Before the start, "No sound device" was only a detail inside a collapsed checklist row, and "Start anyway" was offered. ![](usability/u05_live_console.png) | H1, H5 | Run › live session, Before you start | E2 |
| U-06 | **"Export all sessions" quietly includes test runs, depending on the selected tab.** On the Tests & tries tab, the merged trials file contains the virtual participant as **001**, with no `dry_run` column. On the Participants tab, the export fails with an absolute path and a CLI flag (`--include-dry-runs`) that a GUI user can't apply. ![](usability/u06_export_all.png) | H5, H9 | Data › Export all sessions | E2 |
| U-07 | **Versions in History can't be told apart, and a restore can't be undone.** Every entry reads "today 06:56 · Saved by you". There's no change summary, diff or marker for the current version. Restore applies immediately, has no Undo, and clears the undo stack. ![](usability/u07_history.png) | H6, H3 | Experiment menu › History… | E2 |
| U-08 | **Cameras can't be added from Add device, even though the Cameras feature is on.** Searching for "camera", "webcam" or "video" finds nothing. Expert mode shows only "Simulated camera". Yet the Kind drop-down lists "Camera (video)", and nothing hints that Expert mode shows more. ![](usability/u08_add_camera.png) | H4, H6 | Build › Devices › Add device | E2 |
| U-09 | **The way to link a property to the trial list is hidden until you hover.** The "Same on every trial" chip, which leads to *From the trial list › column*, only appears on hover. Linking the trial list to the stimulus is the central idea of trial-based experiments. ![](usability/u09_hidden_trial_list_link.png) | H6, H10 | Component inspector | E1 |
| U-10 | **Uploaded pictures can't be referenced by the name the app shows.** The chooser lists "face_sad.png", but a trial-list cell only works with `images/face_sad.png`. The error just says "check the spelling", without suggesting the right name. Cells have no picker or autocomplete, and empty picture cells aren't flagged. ![](usability/u10_picture_paths.png) | H9, H6, H4 | Picture chooser, trial list, Problems | E1 |

### Severity 2: minor

| ID | Issue | Heuristics | Where | Found by |
|---|---|---|---|---|
| U-11 | **Bad numbers are handled silently.** Typing `abc` into "Lasts at most" reverts the value, and only a toast says why. A negative value (`-1`) is accepted and shown as "After -1 s" in *In words* and *How it ends*. The error appears only in the Problems popover. | H9, H5 | Screen inspector | E3 |
| U-12 | **The same thing gets different numbers.** Trial counts for one experiment: 10 or 15 (wizard), 15 (status bar), 22 (toast), 16 or 18 (Test), 20 (Data badge), 38 or 49 (preview rows). Accuracy shows as 87 % and 83 % on the same card. Test status says "Not tested yet" in the main window and "Tested just now" in the Experimenter window, and the last test-run card vanishes after a reload. | H4, H1, H2 | Wizard, status bar, Test, Data, Experimenter window | E1, E2 |
| U-13 | **A missing conditions file isn't flagged where people work.** The storyboard looks normal, and the status bar says "2 trials" while the inspector says 0 rows. "Go there" leads to an inspector with no error and no fix button. Run shows "flow[1]: …" twice and still offers "Start anyway". | H1, H9, H4 | Storyboard, inspector, Run | E3 |
| U-14 | **Simulated device tests look like real passes.** "Use the simulator" turns a real failure into a green OK and a "test passed" toast. The readiness checklist never shows the real failure. The Real/Simulated switch on Run resets to Real on every visit, and contradicts the device warnings. | H1, H5, H2, H4 | Test › Device tests, Run › This session | E2 |
| U-15 | **Status during session start contradicts itself.** "Recording P001" appears before anything is recorded. "Starting…" is shown three times. An EEG experiment reports "No device records a signal". A failed start then toasts "session … ended". | H1 | Run, while a session starts | E2 |
| U-16 | **Undo toasts go stale and undo the wrong thing.** Clicking Undo on the "Removed feedback" toast restored "thanks" instead. Old toasts survive Ctrl Z and follow the user to Home. | H1, H3 | Storyboard deletes | E3 |
| U-17 | **Developer wording leaks into the interface.** Examples: "aborted = True in the sessions table", "DeviceError [Errno 111]", "syntax error: invalid syntax" (shown twice), an unlabelled "50 Hz 0.1" tile, and the tags "BUILDER_GUIDE" and "MCP" in Ctrl+K. A session the experimenter stopped deliberately gets a red **Errors** badge. "Measure accuracy: no trials matched" appears after a short try. | H2, H9 | Data, Test, live tiles, Measures, Ctrl+K | E1, E2, E3 |
| U-18 | **The fix for an unknown name isn't offered where you type.** "Did you mean resp.corr?" appears only in the Problems popover, not at the field. The card summary turns ungrammatical. If you leave the field quickly, the inline error never appears. | H9, H6 | Measures › "Only when" | E3 |
| U-19 | **A required Picture with nothing chosen still shows "No problems".** | H5, H1 | Picture component, Check | E1 |
| U-20 | **Previews misrepresent the screen.** The library n-back rest screen shows "End of block **undefined** of 3". Storyboard thumbnails crop instruction text at both edges. | H1, H8 | Screen view, storyboard thumbnails | E2, E3 |
| U-21 | **Help and the tutorial don't fit beginners.** Search snippets show raw Markdown, and developer topics rank high. Articles answer with YAML code blocks clipped at the panel edge, and the empty state says "ask the assistant" when the assistant is off. The tutorial coach doesn't take focus, Esc does nothing, it has no ARIA live region, and at 1024 px it covers "Add a screen". | H10, H2, H7 | Help panel, first tutorial | E3 |
| U-22 | **Device toasts are spurious or late.** "Marker stream 'EDGE-Markers' connected · probably · vm · Open an experiment…" appears while an experiment is open and no devices are set up, and again after the session has ended. "Open Run" appears while the user is already on Run. | H2, H1, H8 | Toasts | E1, E2 |
| U-23 | **The wizard's default, "Practice until good enough", brings in concepts the user didn't ask for.** It creates a workflow with phases, nested "blocks" and "trials" lists, and "rounds". It's also what makes the trial count vary (see U-12). | H2, H8 | Wizard step 4 → storyboard | E1 |
| U-24 | **The Stroop example can't show a Stroop effect as shipped.** It has no congruency column and no declared measures. "Ink" is suggested as a measure. Run says "Not ready yet", with the warning printed twice. | H2, H10 | Examples › Stroop | E1 |
| U-25 | **Shift-click toggles single screens instead of selecting a range.** The header "A → B" looks like a range, but isn't one. | H4 | Storyboard multi-select | E2 |
| U-26 | **Library search is weak.** There's no relevance ranking: "Stroop task" comes 7th. There's no typo tolerance: "stoop" finds nothing. Synonyms give different results: "go no-go" finds 6, "go/no-go" 2, "gonogo" 0. There are no filters for input device, language or duration. | H7 | Task library | E2 |
| U-27 | **The library's theme filter becomes hidden state.** It stays on invisibly after you pick a category. It isn't carried into the theme dialog, which defaults to C2. Cancel goes back to Home instead of the library. | H4, H7, H3 | Library › Operational adaptations | E2 |
| U-28 | **Pause doesn't work on screens that wait for a key.** It stays at "Pausing at the next screen…" indefinitely. | H1, H3 | Run › console | E2 |
| U-29 | **The same actions have different names.** "Run it" means a test run, but "Run" means a real participant. Previews are started by "Try it", "Try this screen", "Only one screen" and "Test now". The card says "max 2.5 s" while the screen field says "until a response". The menu says `?` opens the shortcuts, but it opens Help. "Remove from the experiment" and "Delete screen" sit side by side with no explanation of the difference. | H4, H2 | Storyboard, inspector, Test, ⋯ menu | E1, E3 |
| U-30 | **Experiments can't be deleted or renamed from Home.** Two experiments both named "stroop" can only be told apart by the grey path under the name. | H3 | Home › row ⋯ menu | E3 |
| U-31 | **At 1024 px, controls lose their labels and give no tooltip.** The Storyboard/Screen toggles, the Try-it chevron and the breadcrumb become icons only, with no tooltip. The flow strip is cut off. The app uses three different tooltip mechanisms. | H6, H4, H8 | Build toolbar at 1024 px | E1, E3 |

### Severity 1: cosmetic

| ID | Issue | Heuristics | Where | Found by |
|---|---|---|---|---|
| U-32 | **The two export menus offer different formats.** Session export has TSV and JSON; all-sessions export doesn't, and bundles CSV with Excel. | H4 | Data export menus | E2 |
| U-33 | **The theme codes C2, UAV, EW and Video are not explained** on the chips you filter by. | H2, H6 | Task library | E2 |
| U-34 | **Typed names are renamed without notice.** "face trial" becomes `face_trial`. | H1, H4 | Add screen / New column dialogs | E1 |
| U-35 | **The wizard doesn't add a correct key to the allowed keys.** The mismatch only shows on Create; the message itself is good. | H5, H7 | Wizard steps 1–2 | E1 |
| U-36 | **Small gaps.** Checklist rows repeat their summary in the details, and Ctrl+K has no "Export data" action. | H8, H7 | Run checklist, Ctrl+K | E2 |

## Issues by heuristic

Each issue counts once under every heuristic it is tagged with.

| Heuristic | Issues |
|---|---|
| H1 Visibility of system status | U-01, 02, 03, 04, 05, 12, 13, 14, 15, 16, 19, 20, 22, 28, 34 |
| H2 Match with the real world | U-12, 14, 17, 21, 22, 23, 24, 29, 33 |
| H3 User control and freedom | U-03, 07, 16, 27, 28, 30 |
| H4 Consistency and standards | U-03, 08, 10, 12, 13, 14, 25, 27, 29, 31, 32, 34 |
| H5 Error prevention | U-02, 03, 05, 06, 11, 14, 19, 35 |
| H6 Recognition rather than recall | U-07, 08, 09, 10, 18, 31, 33 |
| H7 Flexibility and efficiency | U-21, 26, 27, 35, 36 |
| H8 Aesthetic and minimalist design | U-01, 20, 22, 23, 31, 36 |
| H9 Error recognition and recovery | U-02, 03, 04, 06, 10, 11, 13, 17, 18 |
| H10 Help and documentation | U-09, 21, 24 |

**H1 (system status) and H4 (consistency) dominate.** The most valuable fixes are two:

- Make every "ready", "passed" or "green" indicator reflect the real state.
- Use one source of truth for trial counts, test status and save state.

## Recommended fix order

1. **Silent wrong data:**
   - Check that correct answers can be pressed, in the builder and in the test-run verdict (U-02).
   - Give the console live frame-drop and audio health, and block the start when an experiment with sounds has no sound device (U-05).
   - Scope "Export all sessions" explicitly, and give test runs a `dry_run` column and test IDs (U-06).
2. **Lost work:**
   - Autosave, or keep a recoverable draft, and keep the text of the YAML view (U-03).
   - List unreadable files with "Open as text to fix" (U-04).
   - Label History entries with what changed, and add Undo to Restore (U-07).
3. **Discoverability of core tasks:**
   - Show the trial-list link permanently (U-09).
   - Resolve or suggest media paths (U-10).
   - Add Camera to Add device (U-08).
   - Fix the timeline grid (U-01).
4. **Consistency:** one source for counts and status (U-12); a vocabulary of Run (real participant), test run and Try it (U-29); plain-language messages (U-17).
5. **The remaining minor and cosmetic items.**

## Strengths

Two or three evaluators reported each of these independently.

1. **The start is approachable.** Home explains screens and trial lists in one sentence. The wizard asks plain questions and shows a live preview of one trial, a time estimate and "Paste rows from a spreadsheet".
2. **"In words" summaries** turn timing into prose you can check. Inspector hints are plain and specific.
3. **Forgiving editing.**
   - Undo tooltips name the action.
   - Deleting gives an Undo toast instead of a nag dialog.
   - Copying and pasting between experiments explains any renames.
   - Leaving with unsaved changes asks Save / Don't save / Cancel.
4. **The Problems popover is precise,** with "Go there" links and "Did you mean…" suggestions. The wizard's own errors include a "Go to step 2" button.
5. **The spreadsheet-like trial-list editor.** Enter and the arrow keys move between cells. You can paste from Excel. Badges show what each column is used for, and a live line gives "rows × repeats = trials".
6. **Running sessions safely.**
   - The "Before you start" checklist gathers everything in one place.
   - A failed start explains the cause and reassures that nothing was recorded.
   - Stopping keeps the data and records a reason.
   - The next participant ID fills in automatically.
   - The console reattaches after the browser is closed.
7. **The task library is rich.** Cards show duration, input, language, measures and citation. "Use and try it" pilots a task in one step, and a CITATION.md is created with each task.
8. **Keyboard and accessibility basics are solid.**
   - No text failed WCAG AA contrast in either theme, at either width.
   - Focus is always visible.
   - Dialogs and menus trap focus and close with Esc.
   - The storyboard can be navigated with the arrow keys.
   - F6 cycles between regions.
   - Ctrl+K works as a command palette.
9. **The layout works at 1024×700,** with no horizontal scrolling and side panels that collapse. Dark mode is a real theme, not an inversion.
10. **Device errors you can act on.** For example, the Gazepoint error asks whether Gazepoint Control is running and whether the firewall port is open. Plug-and-play scanning lists what it looked at.

## Limitations

- These are expert evaluations, not tests with real participants. Severity ratings are judgements.
- Real hardware wasn't available. Devices ran as simulators, and live sessions ran under a virtual display with software rendering, which partly explains the dropped frames in U-05. What U-05 is about is that the console didn't warn; the frame drops themselves are not the issue.
- The assistant was evaluated only as off, which is the default.

# Component reference

Generated from the code by `edge docs build`. Every component also accepts the scheduling properties
(see [Timing properties](#timing-properties)) and `marker`.

## Stimulus

### dots

Random-dot kinematogram (RDK). n dots in an aperture, a fraction (coherence) moving in one direction, the others as noise; dot size, speed and lifetime; reproducible with a seed.

| property | type | default | description |
|---|---|---|---|
| `n_dots` | int | `100` | number of dots |
| `coherence` | float | `0.5` | fraction of dots moving in the signal direction |
| `direction` | float | `0.0` | signal direction in degrees: 0 = right, 90 = up, 180 = left, 270 = down |
| `speed` | float | `100` | dot speed in window units per second |
| `dot_size` | float | `4` | dot diameter (window units) |
| `lifetime` | int | `0` | frames a dot lives before it is re-plotted somewhere else; 0 = for ever |
| `noise_dots` | choice: same / random_walk / random_position | `same` | noise dots: same (each keeps a random direction), random_walk (new direction every frame) or random_position (re-plotted every frame) |
| `field_shape` | choice: circle / square | `circle` | shape of the aperture |
| `size` | vec2 | `[300, 300]` | aperture width, height (window units) |
| `color` | color | `white` | dot colour |
| `seed` | int |  | the same seed gives the same dots; empty = new ones each time (reproducible from the session's seed) |
| `pos` | vec2 | `[0, 0]` | position (window units, origin centre) |
| `opacity` | float | `1.0` | 0 (invisible) to 1 (opaque) |
| `ori` | float | `0.0` | rotation, degrees clockwise |
| `units` | choice: (default) / px / norm / height / deg |  | empty = experiment default |

Records (data columns `<id>.<name>`):

| column | meaning | units |
|---|---|---|
| `onset` | Onset of this component (s from routine start, at the screen flip) | s |
| `duration` | How long this component was active (s) | s |
| `frames` | Screen refreshes this component was drawn on | frames |
| `seed` | Random seed of this component |  |
| `n_signal` | Number of signal (coherent) dots of this component at its onset |  |

### fixation

Fixation cross.

| property | type | default | description |
|---|---|---|---|
| `shape` | choice: cross / circle | `cross` | cross or a dot (circle) |
| `size` | float | `40` | cross width and height |
| `radius` | float | `6` | dot radius (shape: circle) |
| `vertices` | list |  | polygon vertices [[x,y],...] |
| `start` | vec2 | `[-50, 0]` | line start point [x, y] (shape: line) |
| `end` | vec2 | `[50, 0]` | line end point [x, y] (shape: line) |
| `fill` | color | `white` | fill colour; 'transparent' for outlines only |
| `line_color` | color |  | outline colour (empty = no outline) |
| `line_width` | float | `4` | thickness of the cross lines |
| `pos` | vec2 | `[0, 0]` | position (window units, origin centre) |
| `opacity` | float | `1.0` | 0 (invisible) to 1 (opaque) |
| `ori` | float | `0.0` | rotation, degrees clockwise |
| `units` | choice: (default) / px / norm / height / deg |  | empty = experiment default |

Records (data columns `<id>.<name>`):

| column | meaning | units |
|---|---|---|
| `onset` | Onset of this component (s from routine start, at the screen flip) | s |
| `duration` | How long this component was active (s) | s |

### gabor

Gabor patch (grating in a Gaussian window). Sigma, phase, orientation, contrast and drift (tf).

| property | type | default | description |
|---|---|---|---|
| `sf` | float | `2.0` | spatial frequency (cycles per degree, or per pixel: see sf_units) |
| `sf_units` | choice: cycles/deg / cycles/px | `cycles/deg` | cycles/deg uses the monitor's width and viewing distance (Experiment settings → Screen) |
| `phase` | float | `0.0` | phase in cycles (0.5 = half a cycle) |
| `tf` | float | `0.0` | temporal frequency in Hz: drifts the bars (positive: towards the right at orientation 0) |
| `wave` | choice: sin / sqr | `sin` | sine wave or square wave |
| `contrast` | float | `1.0` | Michelson contrast, 0 (uniform grey) to 1 (full); linear on a gamma-calibrated monitor |
| `color` | color | `white` | colour of the bright parts (white = a grey-level pattern around mid grey) |
| `sigma` | float | `30` | standard deviation of the Gaussian window (window units) |
| `size` | vec2 |  | width, height of the patch; empty = 6 × sigma (the window fades out inside it) |
| `pos` | vec2 | `[0, 0]` | position (window units, origin centre) |
| `opacity` | float | `1.0` | 0 (invisible) to 1 (opaque) |
| `ori` | float | `0.0` | rotation, degrees clockwise |
| `units` | choice: (default) / px / norm / height / deg |  | empty = experiment default |

Records (data columns `<id>.<name>`):

| column | meaning | units |
|---|---|---|
| `onset` | Onset of this component (s from routine start, at the screen flip) | s |
| `duration` | How long this component was active (s) | s |
| `frames` | Screen refreshes this component was drawn on | frames |
| `sf_cpd` | Spatial frequency of this component as shown (cycles per degree) | c/deg |
| `phase` | Phase of this component at its onset (cycles) | cycles |

### grating

Sine/square grating (drifts with tf). Spatial frequency in cycles/deg or cycles/px, phase, orientation, contrast and a mask (circle, gauss, raisedcos).

| property | type | default | description |
|---|---|---|---|
| `sf` | float | `2.0` | spatial frequency (cycles per degree, or per pixel: see sf_units) |
| `sf_units` | choice: cycles/deg / cycles/px | `cycles/deg` | cycles/deg uses the monitor's width and viewing distance (Experiment settings → Screen) |
| `phase` | float | `0.0` | phase in cycles (0.5 = half a cycle) |
| `tf` | float | `0.0` | temporal frequency in Hz: drifts the bars (positive: towards the right at orientation 0) |
| `wave` | choice: sin / sqr | `sin` | sine wave or square wave |
| `contrast` | float | `1.0` | Michelson contrast, 0 (uniform grey) to 1 (full); linear on a gamma-calibrated monitor |
| `mask` | choice: none / circle / gauss / raisedcos | `none` | none (a square patch), circle, gauss (Gaussian), raisedcos (circle with soft edges) |
| `sigma` | float |  | Gaussian mask's standard deviation (window units); empty = size / 6 |
| `edge` | float | `0.2` | raised-cosine mask: width of the soft edge, as a fraction of the radius |
| `color` | color | `white` | colour of the bright parts (white = a grey-level pattern around mid grey) |
| `size` | vec2 | `[256, 256]` | width, height of the patch (window units) |
| `pos` | vec2 | `[0, 0]` | position (window units, origin centre) |
| `opacity` | float | `1.0` | 0 (invisible) to 1 (opaque) |
| `ori` | float | `0.0` | rotation, degrees clockwise |
| `units` | choice: (default) / px / norm / height / deg |  | empty = experiment default |

Records (data columns `<id>.<name>`):

| column | meaning | units |
|---|---|---|
| `onset` | Onset of this component (s from routine start, at the screen flip) | s |
| `duration` | How long this component was active (s) | s |
| `frames` | Screen refreshes this component was drawn on | frames |
| `sf_cpd` | Spatial frequency of this component as shown (cycles per degree) | c/deg |
| `phase` | Phase of this component at its onset (cycles) | cycles |

### html

An HTML page: consent, questionnaires, demographics, rich instructions or a custom JS task. Form fields become data columns; {{variable}} placeholders show trial values.

| property | type | default | description |
|---|---|---|---|
| `file` | file |  | path to an .html file (relative to the experiment) |
| `html` | text |  | inline HTML (used when no file is given) |
| `display` | choice: auto / webview / browser | `auto` | auto = pywebview window if installed, otherwise the system browser |
| `fullscreen` | bool | `True` | show the page full screen |
| `continue_button` | choice: auto / yes / no | `auto` | auto: add a Continue button when the page has no form |
| `continue_label` | str | `Continue` | text of the automatic Continue button |

Records (data columns `<id>.<name>`):

| column | meaning | units |
|---|---|---|
| `submitted` | 1 if the page this component was submitted |  |
| `rt` | Time (s) from showing the page this component to its submission | s |
| `onset` | Onset of this component (s from routine start) | s |

### image

Image file (png, jpg, bmp ...). Size defaults to the image's native size.

| property | type | default | description |
|---|---|---|---|
| `image` | file |  | image file (png, jpg …) relative to the experiment, or $column **(required)** |
| `size` | vec2 |  | width, height; empty = native size |
| `pos` | vec2 | `[0, 0]` | position (window units, origin centre) |
| `opacity` | float | `1.0` | 0 (invisible) to 1 (opaque) |
| `ori` | float | `0.0` | rotation, degrees clockwise |
| `units` | choice: (default) / px / norm / height / deg |  | empty = experiment default |

Records (data columns `<id>.<name>`):

| column | meaning | units |
|---|---|---|
| `onset` | Onset of this component (s from routine start, at the screen flip) | s |
| `duration` | How long this component was active (s) | s |

### movie

Video file, frame-locked to the screen. MP4, WebM, MOV …; the item ends with the video (or loops); the data say when its first frame appeared and whether frames were dropped.

| property | type | default | description |
|---|---|---|---|
| `movie` | file |  | video file (mp4, webm, mov …) relative to the experiment, or $column **(required)** |
| `size` | vec2 |  | width, height; empty = the video's own size |
| `loop` | bool | `False` | start again at the end (until the item's duration ends) |
| `volume` | float | `1.0` | sound track volume, 0 (muted) to 1 |
| `pos` | vec2 | `[0, 0]` | position (window units, origin centre) |
| `opacity` | float | `1.0` | 0 (invisible) to 1 (opaque) |
| `ori` | float | `0.0` | rotation, degrees clockwise |
| `units` | choice: (default) / px / norm / height / deg |  | empty = experiment default |

Records (data columns `<id>.<name>`):

| column | meaning | units |
|---|---|---|
| `onset` | Onset of this component (s from routine start, at the screen flip) | s |
| `first_frame` | When the first video frame of this component appeared (s from routine start, at the flip) | s |
| `duration` | How long this component was on the screen (s) | s |
| `movie_duration` | Length of the video file of this component (s) | s |
| `frames_shown` | Video frames of this component that were shown | frames |
| `frames_dropped` | Video frames of this component that were never shown although their time came | frames |
| `frames_repeated` | Screen refreshes on which this component showed a frame longer than its time | frames |
| `ended` | Whether this component played to its end (1) or was stopped earlier (0) |  |

### noise

Visual noise (white, pink, brown, binary). Pink is 1/f, brown 1/f²; static or a new sample every frame (dynamic), reproducible with a seed.

| property | type | default | description |
|---|---|---|---|
| `noise_type` | choice: white / pink / brown / binary | `white` | white, pink (1/f, like natural images), brown (1/f²) or binary (black/white checks) |
| `element_size` | float |  | size of one noise element (window units); empty = one screen pixel |
| `dynamic` | bool | `False` | a new noise sample every update_frames refreshes |
| `update_frames` | int | `1` | dynamic noise: refreshes per noise sample (1 = every frame) |
| `seed` | int |  | the same seed gives the same noise; empty = a new one each time (reproducible from the session's seed) |
| `contrast` | float | `1.0` | Michelson contrast, 0 (uniform grey) to 1 (full); linear on a gamma-calibrated monitor |
| `mask` | choice: none / circle / gauss / raisedcos | `none` | none (a square patch), circle, gauss (Gaussian), raisedcos (circle with soft edges) |
| `sigma` | float |  | Gaussian mask's standard deviation (window units); empty = size / 6 |
| `edge` | float | `0.2` | raised-cosine mask: width of the soft edge, as a fraction of the radius |
| `color` | color | `white` | colour of the bright parts (white = a grey-level pattern around mid grey) |
| `size` | vec2 | `[256, 256]` | width, height of the patch (window units) |
| `pos` | vec2 | `[0, 0]` | position (window units, origin centre) |
| `opacity` | float | `1.0` | 0 (invisible) to 1 (opaque) |
| `ori` | float | `0.0` | rotation, degrees clockwise |
| `units` | choice: (default) / px / norm / height / deg |  | empty = experiment default |

Records (data columns `<id>.<name>`):

| column | meaning | units |
|---|---|---|
| `onset` | Onset of this component (s from routine start, at the screen flip) | s |
| `duration` | How long this component was active (s) | s |
| `frames` | Screen refreshes this component was drawn on | frames |
| `seed` | Noise seed used by this component |  |
| `samples` | Number of different noise samples this component showed |  |

### shape

Rectangle, circle, ellipse, triangle, polygon, line or cross.

| property | type | default | description |
|---|---|---|---|
| `shape` | choice: rect / circle / ellipse / triangle / polygon / line / cross | `rect` | rect, circle, ellipse, triangle, polygon, line or cross |
| `size` | vec2 | `[100, 100]` | width, height (rect/ellipse/triangle) or size (cross) |
| `radius` | float | `50` | circle radius |
| `vertices` | list |  | polygon vertices [[x,y],...] |
| `start` | vec2 | `[-50, 0]` | line start point [x, y] (shape: line) |
| `end` | vec2 | `[50, 0]` | line end point [x, y] (shape: line) |
| `fill` | color | `white` | fill colour; 'transparent' for outlines only |
| `line_color` | color |  | outline colour (empty = no outline) |
| `line_width` | float | `2` | outline / line thickness |
| `pos` | vec2 | `[0, 0]` | position (window units, origin centre) |
| `opacity` | float | `1.0` | 0 (invisible) to 1 (opaque) |
| `ori` | float | `0.0` | rotation, degrees clockwise |
| `units` | choice: (default) / px / norm / height / deg |  | empty = experiment default |

Records (data columns `<id>.<name>`):

| column | meaning | units |
|---|---|---|
| `onset` | Onset of this component (s from routine start, at the screen flip) | s |
| `duration` | How long this component was active (s) | s |

### sound

Play a sound file or a pure tone (number = frequency in Hz).

| property | type | default | description |
|---|---|---|---|
| `sound` | file | `440` | file path or tone frequency in Hz |
| `volume` | float | `1.0` | 0 to 1 |
| `tone_duration` | float | `0.2` | length of a pure tone in seconds (for numeric sounds) |

Records (data columns `<id>.<name>`):

| column | meaning | units |
|---|---|---|
| `onset` | Onset of this component (s from routine start) | s |

### survey

A questionnaire page: single and multiple choice, Likert items and matrices, sliders, text, rank order, constant sum and more, plus validated scales (PHQ-9, GAD-7, Big Five, SUS …) with automatic scoring. Every answer and score becomes a data column.

| property | type | default | description |
|---|---|---|---|
| `questions` | survey |  | the questions, in order; {instrument: phq9} adds a library questionnaire **(required)** |
| `title` | str |  | heading on the first page |
| `language` | str |  | page language, e.g. en, de, es, fr, he: translates buttons and messages; he switches to right-to-left |
| `direction` | choice: auto / ltr / rtl | `auto` | auto follows the language, or the first letters of the title and questions |
| `intro` | text |  | instructions under the title (HTML allowed) |
| `progress_bar` | bool | `True` | show progress across pages |
| `allow_back` | bool | `True` | participants may go back to earlier pages |
| `submit_label` | str |  | text of the last button (default: Submit) |
| `next_label` | str |  | text of the Next button |
| `back_label` | str |  | text of the Back button |
| `scores` | dict |  | extra scores: {name: {items: [...], method: sum|mean, reverse: [...], bands: [[max, label]]}} |
| `labels` | dict |  | translate messages, e.g. {required: 'Bitte beantworten Sie diese Frage.'} |
| `css` | text |  | extra CSS for the page |
| `display` | choice: auto / webview / browser | `auto` | auto = pywebview window if installed, otherwise the system browser |
| `fullscreen` | bool | `True` | show the page full screen |

Records (data columns `<id>.<name>`):

| column | meaning | units |
|---|---|---|
| `submitted` | 1 if the survey this component was completed |  |
| `rt` | Time (s) from showing the survey this component to its submission | s |
| `onset` | Onset of this component (s from routine start) | s |

### text

Text: instructions, words, feedback. Supports expressions, e.g. "$f'Score: {score}'".

| property | type | default | description |
|---|---|---|---|
| `text` | text |  | what to show; use $column for trial values or an f-string: $f'Score: {score}' **(required)** |
| `color` | color | `white` | name (red), hex (#ff8800), or $expression |
| `height` | float | `40` | letter height (window units) |
| `font` | str |  | font family; empty = system default |
| `bold` | bool | `False` | bold text |
| `italic` | bool | `False` | italic text |
| `wrap_width` | float |  | maximum line width before wrapping (window units) |
| `direction` | choice: auto / ltr / rtl | `auto` | text direction; auto detects Hebrew (right-to-left) |
| `pos` | vec2 | `[0, 0]` | position (window units, origin centre) |
| `opacity` | float | `1.0` | 0 (invisible) to 1 (opaque) |
| `ori` | float | `0.0` | rotation, degrees clockwise |
| `units` | choice: (default) / px / norm / height / deg |  | empty = experiment default |

Records (data columns `<id>.<name>`):

| column | meaning | units |
|---|---|---|
| `onset` | Onset of this component (s from routine start, at the screen flip) | s |
| `duration` | How long this component was active (s) | s |

## Response

### device_response

A response from an external device: a button box, fMRI buttons, a foot pedal, a voice key, a TTL line (e.g. wait for the scanner trigger). RT is measured from this component's onset flip.

| property | type | default | description |
|---|---|---|---|
| `device` | device |  | the input device (empty = the first input device) |
| `inputs` | list |  | inputs that count, e.g. [left, right] or [voice]; empty = any |
| `correct` | str |  | the correct input (often a trial-list column: $correct_button) |
| `store` | choice: first / last / all | `first` | which input to keep when several arrive |
| `keys` | dict |  | keyboard keys that also count, e.g. {f: left, j: right}: for Try it, piloting without the box, or as a backup |
| `discard_previous` | bool | `True` | ignore inputs that happened before onset |
| `response_marker` | str |  | marker sent at the moment of the response |

Records (data columns `<id>.<name>`):

| column | meaning | units |
|---|---|---|
| `input` | Which input of this component responded (button / line name); empty = no response |  |
| `rt` | Response time (s) of this component, from its onset flip to the input | s |
| `corr` | Correctness of its response: 1 = correct, 0 = incorrect (only with `correct`) |  |
| `time` | Master-clock time (s) of its response | s |
| `device` | Device that produced its response |  |

### gamepad

A response on a gamepad or joystick: which button (a, b, x, y, lb, rb, lt, rt, up, down …), its RT from this item's onset, the stick positions at that moment; optionally pushing a stick past a threshold counts as the response, and the stick positions can be saved on every frame.

| property | type | default | description |
|---|---|---|---|
| `buttons` | list |  | buttons that count, e.g. [a, b] or [lb, rb]; stick directions too (stick_left, stick_right …); empty = any |
| `correct` | str |  | the correct button (often a trial-list column: $correct_button) |
| `axis_threshold` | float |  | pushing a stick this far (0..1) counts as a response (stick_left, stick_up …); empty = only buttons |
| `deadzone` | float | `0.1` | stick positions closer to the centre than this count as 0 |
| `track` | bool | `False` | save the stick positions on every frame |
| `gamepad` | int |  | which controller: 0 = the first; empty = any |
| `keys` | dict |  | keyboard keys that also count, e.g. {f: lb, j: rb}: for Try it and piloting without a gamepad |
| `response_marker` | str |  | marker sent at the moment of the response |

Records (data columns `<id>.<name>`):

| column | meaning | units |
|---|---|---|
| `button` | Which button (or stick direction) of this component responded; empty = no response |  |
| `rt` | Response time (s) of this component, from its onset flip to the response | s |
| `corr` | Correctness of its response: 1 = correct, 0 = incorrect (only with `correct`) |  |
| `time` | Master-clock time (s) of its response | s |
| `axes` | Stick and trigger positions at its response (lx, ly, rx, ry: -1..1, up and right positive; lt, rt: 0..1) |  |
| `gamepad` | Which controller gave its response |  |
| `path` | Stick positions on every frame of this component (time, lx, ly, rx, ry) (only with `track`) |  |

### keyboard

Collect key presses with RT measured from the component's onset flip.

| property | type | default | description |
|---|---|---|---|
| `keys` | list |  | allowed keys, e.g. [f, j]; empty = any |
| `store` | choice: first / last / all | `first` | which key to keep when several are pressed: first, last or all |
| `correct` | str |  | correct key (often an expression: $corr_key) |
| `discard_previous` | bool | `True` | ignore keys pressed before onset |
| `record_release` | bool | `False` | also store key-up times (durations) |
| `response_marker` | str |  | marker sent at the moment of the response, e.g. $f'resp_{resp.keys}' |

Records (data columns `<id>.<name>`):

| column | meaning | units |
|---|---|---|
| `keys` | Key(s) pressed in this component; empty = no response |  |
| `rt` | Response time (s) of this component, from its onset flip to the response | s |
| `corr` | Correctness of its response: 1 = correct, 0 = incorrect (only with `correct`) |  |
| `time` | Master-clock time (s) of its response | s |
| `duration` | How long the key was held down in this component (s) (only with `record_release`) | s |

### microphone

Record a spoken answer: a WAV file per screen in the session folder (audio/…), with the moment speech starts (rt) and stops, found by the same detector as the voice key. Records for its duration, until the screen ends, or until the participant stops speaking.

| property | type | default | description |
|---|---|---|---|
| `samplerate` | int | `44100` | samples per second (44100 or 48000 for speech; 16000 is enough for transcription) |
| `channels` | choice: 1 / 2 | `1` | 1 = mono (one microphone), 2 = stereo |
| `device` | str |  | microphone name or number (empty = the computer's default input) |
| `voice_key` | device |  | a voice key device that times the speech onset (empty = the experiment's voice key, if it has one; otherwise the onset is found in the recording) |
| `stop_after_speech` | bool | `False` | stop recording (and finish this item) once the participant has spoken and then been quiet |
| `threshold_db` | float | `-30.0` | loudness (dB below full scale) that counts as speech |
| `min_ms` | float | `15.0` | it must stay loud this long to count as speech (ignores clicks) |
| `release_ms` | float | `300.0` | quiet this long after speech = they stopped speaking |
| `response_marker` | str |  | marker sent at the moment speech starts |

Records (data columns `<id>.<name>`):

| column | meaning | units |
|---|---|---|
| `file` | The recording made by this component (WAV file, relative to the session folder) |  |
| `rt` | Speech onset in this component: seconds from its onset flip until speech started; empty = no speech | s |
| `offset` | Speech offset in this component: seconds from its onset flip until speech ended | s |
| `duration` | Length of the recording made by this component (s) | s |
| `source` | What timed the speech onset in this component: voice_key (the voice key device), recording (the detector on the recording), browser (Try it) |  |

### mouse

Mouse clicks and touchscreen taps, optionally restricted to clickable components (e.g. images/shapes); a swipe in a given direction can be the response, and every finger on the screen can be saved.

| property | type | default | description |
|---|---|---|---|
| `buttons` | list | `['left']` | buttons that count as a response: left, middle, right |
| `clickable` | list |  | ids of components in this routine that can be clicked |
| `correct` | str |  | id of the correct clickable component (with swipe: the correct direction) |
| `track` | bool | `False` | save the full mouse trajectory |
| `touch` | bool | `True` | taps on a touchscreen count like clicks |
| `swipe` | list |  | swipe directions that are the response, e.g. [left, right]; empty = clicks and taps |
| `swipe_distance` | float | `0.1` | shortest swipe, as a fraction of the screen height (shorter = a tap) |
| `record_touches` | bool | `False` | save every finger's positions (multi-touch) |
| `response_marker` | str |  | marker sent at the moment of the click |

Records (data columns `<id>.<name>`):

| column | meaning | units |
|---|---|---|
| `clicked` | Which target was clicked in this component |  |
| `rt` | Response time (s) of this component, from its onset flip to the response | s |
| `corr` | Correctness of its response: 1 = correct, 0 = incorrect (only with `correct`) |  |
| `x` | Horizontal response position in this component (experiment units) |  |
| `y` | Vertical response position in this component (experiment units) |  |
| `button` | Mouse button used in this component (touch = a finger on a touchscreen) |  |
| `path` | Mouse trajectory in this component (time, x, y) (only with `track`) |  |
| `swipe` | Direction of the swipe that answered this component (left, right, up, down) (only with `swipe`) |  |
| `touches` | Every finger on the touchscreen during this component (time, finger, down/move/up, x, y) (only with `record_touches`) |  |
| `n_touches` | Most fingers on the touchscreen at the same time during this component (only with `record_touches`) |  |

### slider

Rating scale / visual analogue scale answered with the mouse (or arrow keys + return).

| property | type | default | description |
|---|---|---|---|
| `ticks` | list | `[1, 2, 3, 4, 5, 6, 7]` | tick values; the first and last are the ends of the scale |
| `labels` | list |  | labels spread along the scale |
| `granularity` | float | `1` | 0 = continuous |
| `pos` | vec2 | `[0, -150]` | centre of the scale |
| `size` | vec2 | `[800, 30]` | width and height of the scale |
| `color` | color | `white` | colour of the bar, ticks and labels |
| `marker_color` | color | `#ff9900` | colour of the selected-value marker |
| `units` | str |  | empty = experiment default |
| `require_confirm` | bool | `False` | press return/space to confirm |

Records (data columns `<id>.<name>`):

| column | meaning | units |
|---|---|---|
| `rating` | Rating given on this component |  |
| `rt` | Response time (s) of this component, from its onset flip to the response | s |
| `history` | All values selected in this component (time, value) |  |

## Eyetracking

### calibrate

Run the eye tracker's calibration (Tobii: drawn by EDGE; Gazepoint: native window).

| property | type | default | description |
|---|---|---|---|
| `device` | device |  | gaze device id (default: first gaze device) |

Records (data columns `<id>.<name>`):

| column | meaning | units |
|---|---|---|
| `result` | Result of this component (ok, poor, partial, failed, aborted) |  |
| `mean_error` | Mean calibration error of this component | deg |

### gaze_follow

Move another visual component to the current gaze position (moving windows, masks, gaze cursors).

| property | type | default | description |
|---|---|---|---|
| `device` | device |  | gaze device id (default: first gaze device) |
| `target` | component |  | id of the visual component to move **(required)** |
| `offset` | vec2 | `[0, 0]` | [x, y] added to the gaze position |
| `smoothing` | float | `0.0` | 0..1 exponential smoothing |

### gaze_roi

Area of interest. Tracks entries, first-entry latency and dwell time; can end the routine after a continuous dwell (gaze-contingent triggers, fixation checks).

| property | type | default | description |
|---|---|---|---|
| `device` | device |  | gaze device id (default: first gaze device) |
| `target` | component |  | use another component's area (e.g. an image) |
| `shape` | choice: circle / rect | `circle` | circle or rect (ignored when target is set) |
| `pos` | vec2 | `[0, 0]` | centre of the area |
| `radius` | float | `100` | radius (shape: circle) |
| `size` | vec2 | `[200, 200]` | width, height (shape: rect) |
| `units` | str |  | empty = experiment default |
| `dwell` | float |  | seconds of continuous dwell that complete the ROI |
| `show` | bool | `False` | draw the ROI outline (debug) |

Records (data columns `<id>.<name>`):

| column | meaning | units |
|---|---|---|
| `entered` | 1 if gaze entered this component |  |
| `first_entry` | Time (s) from onset until gaze first entered this component | s |
| `dwell_time` | Total gaze dwell time (s) in this component | s |
| `entries` | Number of gaze entries into this component |  |
| `completed` | 1 if the dwell criterion of this component was met |  |
| `rt` | Time (s) from onset until the dwell criterion of this component was met | s |

## Hardware

### marker

Send an event marker at this component's onset (time-locked to the screen flip) to all devices or a chosen subset: TTL codes, LSL markers, Gazepoint USER_DATA, Tobii sample tags.

| property | type | default | description |
|---|---|---|---|
| `label` | str |  | e.g. $f'stim_{condition}' **(required)** |
| `code` | int |  | TTL code 1-255 (auto-assigned from the label if empty) |
| `devices` | list |  | device ids; empty = all marker-capable devices |
| `offset_label` | str |  | optional marker sent when the component stops |

Records (data columns `<id>.<name>`):

| column | meaning | units |
|---|---|---|
| `label` | Marker label sent by this component |  |
| `code` | TTL code sent by this component |  |

## Logic

### code

Full Python for anything the builder can't express. Snippets run when the routine begins (on_begin), every frame (on_frame) and when it ends (on_end), with access to trial variables, component results, `vars`, `session`, `marker(label)` and `end_routine()`. Assigned names persist as variables.

| property | type | default | description |
|---|---|---|---|
| `on_begin` | code |  | runs while the routine is prepared (before stimuli resolve) |
| `on_frame` | code |  | runs every frame (`t` = predicted flip time) |
| `on_end` | code |  | runs when the routine ends |

### variable

Set experiment variables from expressions, e.g. set: {score: '$score + resp.corr'}.

| property | type | default | description |
|---|---|---|---|
| `set` | dict |  | variables to assign: {name: value or $expression} **(required)** |
| `when` | choice: start / end | `start` | start: before the routine is shown (later components see the new value); end: after it |

Records one column per variable it sets (`<id>.<variable>`).

### wait

Does nothing; use with a duration to hold the routine (ISI, blank screen).

| property | type | default | description |
|---|---|---|---|

## Timing properties

Available on every component:

| property | description |
|---|---|
| `disabled` | skip this component (bool or expression) |
| `duration` | seconds; empty = until the routine ends |
| `duration_frames` | duration in frames |
| `end_routine` | end the routine when this component responds or times out |
| `if` | include this component only when the expression is true (checked at routine start) |
| `save` | include its results in the data |
| `start` | seconds from the routine's first flip (number or expression) |
| `start_after` | start when another component (by id) stops |
| `start_frame` | start on frame N |
| `start_if` | start when an expression becomes true |
| `stop_if` | stop when an expression becomes true |
| `marker` | label (or `{onset, offset, code}`) sent to every device at the component's onset flip |

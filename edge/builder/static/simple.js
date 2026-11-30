/* simple.js: the wizard, Try it and the Run page (SPEC W20, W10 "Try it", W11). Owner: P4b.
 *   wizard   - "Answer a few questions": a dialog with a stepper and a live preview of one trial (openWizard,
 *              createFromWizard); it creates <name>/<name>.yaml, opens it and starts a test run
 *   try it   - do the experiment yourself in the builder with the real engine and simulated hardware: tryIt(scope)
 *              starts at once (no chooser), the overlay #play has dark chrome and an end panel docked at its bottom
 *              (startPlay, stopPlay, playTrySound, finishPlay)
 *   run      - the Run workspace page: before the session (participant, session, devices, screen, preflight,
 *              unreviewed assistant code, today's sessions), the live monitor while it records, and the result
 *              after it (renderRunPage, runDialog, startRun; S.run and EDGE.emit("run"))
 */
"use strict";
/* The experimenter console (console.js: queue, notes, pause/stop) only while it is turned on (Preferences › Features). */
const sdOn = () => typeof studyDayCard === "function" && EDGE.feature("study_day");

/* ================================================================== the wizard (W20) */
const W = {step: 0, a: null, preview: null, dlg: null, name: "", nameTouched: false, paste: false, body: null, foot: null, thumb: null, est: null};
const WIZ_STEPS = ["What they see", "How they respond", "Timing", "Practice & feedback", "Blocks & texts", "Questionnaires & devices"];

function wizardDefaults() {
  return {name: "my_experiment", stimulus: {kind: "word", items: [
    {stimulus: "LEFT", correct: "f", condition: "left"}, {stimulus: "RIGHT", correct: "j", condition: "right"}]},
    response: {kind: "keys", keys: ["f", "j"]}, timing: {fixation: 0.5, stimulus_duration: "", response_deadline: 2, iti: 0.5},
    feedback: true, practice: {mode: "until", criterion: 0.8, max_rounds: 3}, blocks: {count: 2, repeats: 2, order: "random"},
    instructions: "", thanks: "", devices: [], questionnaires: []};
}

function openWizard() {
  // answers of a wizard closed without creating are kept until the page reloads
  const kept = W.kept; W.kept = null; W.created = false; W.err = null;
  W.step = kept ? kept.step : 0; W.a = kept ? kept.a : wizardDefaults(); W.name = kept ? kept.name : ""; W.nameTouched = !!kept?.name; W.paste = false;
  const stepper = h("ol", {class: "wiz-stepper", "aria-label": "Steps"});
  const page = h("div", {class: "wiz-page", role: "region", "aria-live": "polite"});
  const thumb = h("canvas", {class: "wiz-thumb", width: 480, height: 270, role: "img", "aria-label": "Preview of one trial"});
  const est = h("p", {class: "wiz-est t-small", role: "status"}, "Working it out…");
  const preview = h("aside", {class: "wiz-preview", "aria-label": "Preview"}, h("h3", {class: "t-overline"}, "Preview of one trial"), h("div", {class: "wiz-thumbwrap"}, thumb), est);
  const nameIn = h("input", {class: "input", id: "wiz-name", value: "", placeholder: "e.g. word task", autocomplete: "off", spellcheck: "false",
    oninput: (e) => { W.name = e.target.value; W.nameTouched = true; wizNameHint(); }});
  const nameHint = h("span", {class: "t-caption wiz-namehint"});
  const back = h("button", {type: "button", class: "btn", onclick: () => { if (W.step > 0) { W.step--; renderWizard(); } }}, "Back");
  const next = h("button", {type: "button", class: "btn primary", onclick: () => { if (W.step < WIZ_STEPS.length - 1) { W.step++; renderWizard(); } else createFromWizard(); }}, "Next");
  const createNow = h("button", {type: "button", class: "btn", title: "Create it now with the other answers as they are", onclick: () => createFromWizard()}, "Create and test");
  const foot = h("div", {class: "wiz-foot"}, h("label", {for: "wiz-name", class: "wiz-namelbl"}, "Name"), nameIn, nameHint, h("span", {class: "grow"}), back, createNow, next);
  const root = h("div", {class: "wiz"}, h("div", {class: "wiz-main"}, stepper, page, preview), foot);
  Object.assign(W, {stepperEl: stepper, pageEl: page, thumb, est, nameIn, nameHint, backBtn: back, nextBtn: next, createBtn: createNow, preview});
  const p = ui.dialog({title: "New experiment: answer a few questions", icon: "checklist", size: "lg", body: root, buttons: [],
    initialFocus: "#wiz-name", onOpen: (dlg, close) => { W.dlg = dlg; W.close = close; dlg.classList.add("wizard-dialog"); }});
  if (kept?.name) nameIn.value = kept.name;
  renderWizard();
  if (kept) { wizNameHint(); toast("Your answers from before are still here.", {action: {label: "Start over", run: () => { W.a = wizardDefaults(); W.step = 0; W.name = ""; nameIn.value = ""; renderWizard(); wizPreview(); wizNameHint(); }}}); }
  p.then(() => { if (!W.created && W.a) W.kept = {a: W.a, name: W.name, step: W.step}; W.dlg = null; W.close = null; });
}
function wizSlug() { return ui.slug(W.name || W.a?.name || "") || "my_experiment"; }
async function wizNameHint() {
  const slug = wizSlug();
  W.nameHint.textContent = `saved as ${slug}/${slug}.yaml`;
}

function renderWizard() {
  if (!W.dlg) return;
  const a = W.a;
  // the stepper
  W.stepperEl.replaceChildren(...WIZ_STEPS.map((t, i) => h("li", {}, h("button", {type: "button", class: "wiz-st" + (i === W.step ? " on" : i < W.step ? " done" : ""),
    "aria-current": i === W.step ? "step" : null, onclick: () => { W.step = i; renderWizard(); }},
  h("span", {class: "n", "aria-hidden": "true"}, i < W.step ? icon("check") : String(i + 1)), h("span", {class: "t"}, t, i < W.step ? h("span", {class: "sr-only"}, " (done)") : null)))));
  const page = W.pageEl;
  const els = [];
  const radio = (group, value, label, sub, on, ic) => h("button", {type: "button", role: "radio", class: "wiz-choice" + (ic ? "" : " dot"), "aria-checked": on ? "true" : "false", "data-group": group,
    onclick: () => { value(); renderWizard(); }}, ic ? h("span", {class: "wc-ic"}, icon(ic, "m")) : null, h("span", {class: "wc-t"}, h("b", {}, label), sub ? h("small", {}, sub) : null));
  const group = (label, ...kids) => { const g = h("div", {class: "wiz-row", role: "radiogroup", "aria-label": label}, ...kids); wizRadioCards(g); return g; };
  let fid = 0;
  const num = (label, get, set, help, unit = "s") => {
    const id = "wiz-f-" + (++fid);
    const inp = h("input", {class: "input num", id, inputmode: "decimal", value: get() ?? "", placeholder: unit === "s" ? "none" : "",
      oninput: (e) => { const v = e.target.value.trim().replace(",", "."); set(v === "" ? "" : +v); wizPreview(); }});
    return h("div", {class: "field"}, h("label", {for: id}, label), unit ? h("div", {class: "input-wrap wiz-num"}, inp, h("span", {class: "suffix"}, unit)) : h("div", {class: "wiz-num"}, inp),
      help ? h("div", {class: "help"}, help) : null);
  };
  const text = (label, get, set, ph, rows) => {
    const id = "wiz-f-" + (++fid);
    return h("div", {class: "field"}, h("label", {for: id}, label),
      rows ? h("textarea", {class: "input", id, rows, dir: "auto", placeholder: ph || "", oninput: (e) => { set(e.target.value); wizPreview(); }}, get() || "")
        : h("input", {class: "input", id, dir: "auto", value: get() ?? "", placeholder: ph || "", oninput: (e) => { set(e.target.value); wizPreview(); }}));
  };
  const check = (label, sub, on, set, title) => {
    const id = "wiz-c-" + (++fid);
    const cb = h("input", {type: "checkbox", id, onchange: (e) => { set(e.target.checked); wizPreview(); }}); cb.checked = !!on;
    return h("label", {class: "wiz-check", for: id, title: title || null}, cb, h("span", {}, h("b", {}, label), sub ? h("small", {}, sub) : null));
  };
  const title = h("h3", {class: "t-title-s wiz-title"}, ["What do participants see?", "How do participants respond?", "Timing", "Practice and feedback", "Blocks and texts", "Questionnaires and devices"][W.step]);
  els.push(title);
  if (W.err) els.push(h("div", {class: "alert danger wiz-err", role: "alert"}, icon("error"), h("div", {}, W.err.text,
    W.err.step !== undefined && W.err.step !== W.step ? h("div", {class: "actions"}, h("button", {type: "button", class: "btn sm", onclick: () => { W.step = W.err.step; W.err = null; renderWizard(); }}, `Go to step ${W.err.step + 1}, ${WIZ_STEPS[W.err.step]}`)) : null)));
  if (W.step === 0) {
    els.push(group("What participants see",
      radio("kind", () => { a.stimulus.kind = "word"; }, "Words", "Text on the screen", a.stimulus.kind === "word", "text"),
      radio("kind", () => { a.stimulus.kind = "picture"; }, "Pictures", "Image files", a.stimulus.kind === "picture", "image"),
      radio("kind", () => { a.stimulus.kind = "sound"; }, "Sounds", "Files, or a tone in Hz", a.stimulus.kind === "sound", "sound"),
      radio("kind", () => { a.stimulus.kind = "shape"; }, "Shapes", "Circle, rectangle, cross…", a.stimulus.kind === "shape", "shape")));
    const keys = a.response.kind === "keys";
    els.push(h("p", {class: "t-small t-2"}, keys ? "One row per stimulus. The correct key is the right answer (leave it empty when there is none). The condition is a label for your analysis, e.g. congruent or incongruent."
      : "One row per stimulus. The condition is a label for your analysis."));
    const first = a.stimulus.kind === "picture" ? "Picture file (in images/)" : a.stimulus.kind === "sound" ? "Sound file or Hz" : a.stimulus.kind === "shape" ? "Shape" : "Word";
    const tbl = h("table", {class: "grid wiz-items"}, h("thead", {}, h("tr", {}, h("th", {}, first), keys ? h("th", {class: "k"}, "Correct key") : null, h("th", {}, "Condition"), h("th", {class: "x"}, h("span", {class: "sr-only"}, "Remove")))));
    const body = h("tbody");
    a.stimulus.items.forEach((it, i) => body.append(h("tr", {},
      h("td", {}, h("input", {class: "input", value: it.stimulus ?? "", "aria-label": `${first}, row ${i + 1}`, oninput: (e) => { it.stimulus = e.target.value; wizPreview(); }})),
      keys ? h("td", {class: "k"}, h("input", {class: "input mono", value: it.correct ?? "", "aria-label": `Correct key, row ${i + 1}`, oninput: (e) => { it.correct = e.target.value; wizPreview(); }})) : null,
      h("td", {}, h("input", {class: "input", value: it.condition ?? "", "aria-label": `Condition, row ${i + 1}`, oninput: (e) => { it.condition = e.target.value; wizPreview(); }})),
      h("td", {class: "x"}, h("button", {type: "button", class: "btn ghost icon sm", "aria-label": `Remove row ${i + 1}`, title: "Remove", onclick: () => { a.stimulus.items.splice(i, 1); renderWizard(); }}, icon("trash"))))));
    tbl.append(body);
    els.push(h("div", {class: "table-wrap wiz-tablewrap"}, tbl));
    els.push(h("div", {class: "wiz-btns"},
      h("button", {type: "button", class: "btn sm", onclick: () => { a.stimulus.items.push({stimulus: "", correct: "", condition: ""}); renderWizard();
        setTimeout(() => W.pageEl.querySelector("tbody tr:last-child input")?.focus(), 0); }}, icon("plus"), "Row"),
      h("button", {type: "button", class: "btn sm ghost", "aria-expanded": W.paste ? "true" : "false", onclick: () => { W.paste = !W.paste; renderWizard(); }}, icon("table"), "Paste rows from a spreadsheet")));
    if (W.paste) {
      const ta = h("textarea", {class: "input mono", rows: 5, id: "wiz-paste", placeholder: "RED\tr\tcongruent\nGREEN\tg\tincongruent",
        // Escape cancels the paste only, never the whole wizard and its answers
        onkeydown: (e) => { if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); W.paste = false; renderWizard(); setTimeout(() => W.pageEl.querySelector("[aria-expanded]")?.focus(), 0); } }});
      els.push(h("div", {class: "field wiz-paste"}, h("label", {for: "wiz-paste"}, "Paste rows: stimulus, correct key, condition (tab or comma separated), one per line"), ta,
        h("div", {class: "wiz-btns"}, h("button", {type: "button", class: "btn sm primary", onclick: () => {
          let rows = ta.value.split(/\r?\n/).filter((l) => l.trim()).map((l) => { const c = l.split(/\t|,/).map((x) => x.trim()); return {stimulus: c[0], correct: c[1] || "", condition: c[2] || ""}; });
          // a header row copied with the data ("stimulus  correct key  condition") is not a trial
          const head = rows[0] && rows.length > 1 && (/^(stim(ulus|uli)?|words?|pictures?|images?|files?|sounds?|texts?|items?)$/i.test(rows[0].stimulus)
            || /^(correct( ?key| ?answer| ?response)?|keys?|answers?|responses?)$/i.test(rows[0].correct)
            || /^(conditions?|cond|types?|category|categories|groups?)$/i.test(rows[0].condition));
          if (head) rows = rows.slice(1);
          if (!rows.length) { ta.focus(); return; }
          const before = a.stimulus.items.filter((it) => String(it.stimulus ?? "").trim()).length;
          a.stimulus.items = rows; W.paste = false; W.err = null; renderWizard(); wizPreview();
          toast(`${before ? `Replaced the ${countWord(before, "row")} with ` : "Used "}${countWord(rows.length, "pasted row")}${head ? " (left out the header row)" : ""}.`);
        }}, "Use these rows"), h("button", {type: "button", class: "btn sm ghost", onclick: () => { W.paste = false; renderWizard(); }}, "Cancel"))));
      setTimeout(() => $("#wiz-paste")?.focus(), 0);
    }
    if (a.stimulus.kind === "picture") els.push(h("p", {class: "t-caption"}, "After creating, put the picture files in the images/ folder next to the experiment. EDGE makes placeholders until then."));
  } else if (W.step === 1) {
    const r = a.response;
    els.push(group("How participants respond",
      radio("resp", () => { r.kind = "keys"; }, "Press a key", "e.g. F for left, J for right", r.kind === "keys", "keyboard"),
      radio("resp", () => { r.kind = "mouse"; }, "Click", "On the stimulus", r.kind === "mouse", "mouse"),
      radio("resp", () => { r.kind = "rating"; }, "Rate on a scale", "e.g. 1 to 7", r.kind === "rating", "rating"),
      radio("resp", () => { r.kind = "none"; }, "No response", "Just watch or listen", r.kind === "none", "eye")));
    if (r.kind === "keys") {
      // a key press changes only the chips (not the whole step), so the box keeps the focus for the next key
      const mkChips = () => inspKeyChips(r.keys || [], (v) => {
        r.keys = v; const old = $("#wiz-keys")?.closest(".keychips"), nu = mkChips();
        if (old) { old.replaceWith(nu); nu.querySelector("#wiz-keys")?.focus({preventScroll: true}); } else renderWizard();
        wizPreview();
      }, "wiz-keys");
      const chips = typeof inspKeyChips === "function" ? mkChips()
        : h("input", {class: "input", id: "wiz-keys", value: (r.keys || []).join(" "), oninput: (e) => { r.keys = e.target.value.split(/[\s,]+/).filter(Boolean); wizPreview(); }});
      els.push(h("div", {class: "field"}, h("label", {for: "wiz-keys"}, "Keys participants may press"), chips,
        h("div", {class: "help"}, "Click the box and press the keys. Key names: letters, digits, space, left, right, up, down, return.")));
    }
    if (r.kind === "rating") els.push(h("div", {class: "row2"}, num("Points on the scale", () => r.ticks ?? 7, (v) => r.ticks = v || 7, "", ""),
      text("Labels at the ends (separated by a comma)", () => (r.labels || ["not at all", "very much"]).join(", "), (v) => r.labels = v.split(",").map((x) => x.trim()).filter(Boolean))));
  } else if (W.step === 2) {
    const t = a.timing;
    els.push(h("div", {class: "row2"},
      num("Fixation cross before each stimulus", () => t.fixation, (v) => t.fixation = v === "" ? 0 : v, "0: none"),
      num("Show the stimulus for", () => t.stimulus_duration, (v) => t.stimulus_duration = v, "Empty: until they respond")),
    h("div", {class: "row2"},
      a.response.kind !== "none" ? num("Time limit to respond", () => t.response_deadline, (v) => t.response_deadline = v, "Empty: wait as long as it takes. With a limit, a missing answer counts as too slow.") : h("span"),
      num("Blank pause between trials", () => t.iti, (v) => t.iti = v === "" ? 0 : v)));
  } else if (W.step === 3) {
    const pr = a.practice, keys = a.response.kind === "keys";
    els.push(check("Show “Correct!” or “Wrong” after each trial in the main part too", keys ? "Practice always shows feedback." : "Feedback needs correct keys (step 1).", a.feedback, (v) => { a.feedback = v; }));
    els.push(h("h4", {class: "wiz-sub"}, "Practice"));
    els.push(group("Practice",
      radio("prac", () => { pr.mode = "none"; }, "No practice", "", pr.mode === "none"),
      radio("prac", () => { pr.mode = "once"; }, "Practice once", "Every stimulus once", pr.mode === "once"),
      radio("prac", () => { pr.mode = "until"; }, "Practice until good enough", "Repeat until accurate", pr.mode === "until")));
    if (pr.mode === "until") {
      els.push(h("div", {class: "row2"}, num("Proportion correct needed (0–1)", () => pr.criterion, (v) => pr.criterion = v, "", ""), num("At most this many rounds", () => pr.max_rounds, (v) => pr.max_rounds = v, "", "")));
      if (!keys) els.push(h("div", {class: "alert warning"}, icon("warning"), h("div", {}, "Needs correct keys: without them practice runs once.")));
    }
  } else if (W.step === 4) {
    const b = a.blocks;
    const oid = "wiz-order";
    els.push(h("div", {class: "row2"},
      num("Number of blocks", () => b.count, (v) => b.count = Math.max(1, Math.round(+v || 1)), "", ""),
      num("Each stimulus appears, per block", () => b.repeats, (v) => b.repeats = Math.max(1, Math.round(+v || 1)), "", "times")),
    h("div", {class: "field"}, h("label", {for: oid}, "Order within a block"), h("select", {class: "input", id: oid, onchange: (e) => { b.order = e.target.value; wizPreview(); }},
      [["random", "Shuffled each time"], ["sequential", "As listed"], ["fullrandom", "Shuffled across repeats"]].map(([v, l]) => { const o = h("option", {value: v}, l); if (b.order === v) o.selected = true; return o; }))),
    b.count > 1 ? text("Text on the break screen between blocks", () => b.break_text, (v) => b.break_text = v, "Take a short break. Press SPACE when ready.") : null,
    text("Instructions (empty: written for you from your answers)", () => a.instructions, (v) => a.instructions = v, "", 3),
    text("Goodbye text", () => a.thanks, (v) => a.thanks = v, "Thank you! You're done."));
  } else if (W.step === 5) {
    const opts = [["sim_eyetracker", "Eye tracker", "Simulated for now; switch to Tobii or Gazepoint in the device settings"],
      ["sim_eeg", "EEG", "Simulated for now; switch to g.tec or an LSL stream"], ["lsl_markers", "LSL markers", "Send every event to LabRecorder"],
      ["ttl_loopback", "Trigger box (TTL)", "Simulated for now; switch to serial TTL or a parallel port"]];
    const withSurveys = EDGE.feature("surveys");       // the questionnaire library (Preferences › Features)
    if (withSurveys) els.push(h("p", {class: "t-small t-2"}, "Consent and demographics come before the task, the others after it. Each is a validated, scored questionnaire; change them later in the survey editor."));
    else a.questionnaires = [];
    const qbox = h("div", {class: "wiz-qs", hidden: withSurveys ? null : ""});
    let cat = null;
    for (const ins of withSurveys ? S.schema.survey.library : []) {
      if (ins.category !== cat) { cat = ins.category; qbox.append(h("div", {class: "wiz-qcat t-overline"}, cat)); }
      qbox.append(check(ins.title, `${countWord(ins.items, "item")} · about ${ins.minutes} min`, a.questionnaires.includes(ins.id),
        (v) => { a.questionnaires = v ? [...a.questionnaires, ins.id] : a.questionnaires.filter((x) => x !== ins.id); }, ins.description));
    }
    els.push(qbox, h("h4", {class: "wiz-sub"}, "Devices"), h("p", {class: "t-small t-2"}, "Optional. Everything works without hardware; devices can be added or changed later."));
    const dbox = h("div", {class: "wiz-devs"});
    for (const [type, label, sub] of opts) dbox.append(check(label, sub, a.devices.includes(type), (v) => { a.devices = v ? [...a.devices, type] : a.devices.filter((x) => x !== type); }));
    els.push(dbox);
  }
  page.replaceChildren(...els.filter(Boolean));
  page.scrollTop = 0;
  const last = W.step === WIZ_STEPS.length - 1;
  W.backBtn.disabled = W.step === 0;
  W.nextBtn.replaceChildren(); put(W.nextBtn, last ? icon("test") : null, last ? "Create and test" : "Next", last ? null : icon("chev-right"));
  W.nextBtn.querySelectorAll(".ic").forEach((x) => x.classList.toggle("after", !last));
  W.createBtn.hidden = last;
  if (!W.nameTouched) { W.nameIn.placeholder = "e.g. word task"; }
  wizNameHint();
  wizPreview();
}
/* Radio cards: one tab stop, arrow keys move (APG radio group). */
function wizRadioCards(g) {
  const radios = () => [...g.querySelectorAll('[role="radio"]')];
  const on = radios().find((b) => b.getAttribute("aria-checked") === "true") || radios()[0];
  radios().forEach((b) => { b.tabIndex = b === on ? 0 : -1; });
  g.addEventListener("keydown", (e) => {
    const list = radios(), i = list.indexOf(document.activeElement);
    if (i < 0 || !["ArrowRight", "ArrowDown", "ArrowLeft", "ArrowUp"].includes(e.key)) return;
    e.preventDefault();
    const j = (i + (["ArrowRight", "ArrowDown"].includes(e.key) ? 1 : -1) + list.length) % list.length;
    const grp = list[j].dataset.group;
    list[j].click();
    setTimeout(() => W.pageEl?.querySelector(`[role=radio][data-group="${grp}"][aria-checked=true]`)?.focus(), 0);
  });
}

function wizardAnswers() {
  const a = clone(W.a);
  a.name = wizSlug();
  for (const k of ["stimulus_duration", "response_deadline"]) if (a.timing[k] === "") a.timing[k] = "none";
  if (a.response.kind !== "keys") a.stimulus.items.forEach((it) => delete it.correct);
  return a;
}
let _wizT = null;
function wizPreview() {
  clearTimeout(_wizT);
  _wizT = setTimeout(async () => {
    if (!W.dlg) return;
    try {
      const r = await api("/api/wizard", {answers: wizardAnswers()});
      if (!W.dlg) return;
      if (!r.ok) {
        wizEstError(r.error);
        wizPlainThumb();       // the answers can't make an experiment yet: still show the first stimulus, never a stale one
        return;
      }
      W.est.className = "wiz-est t-small";
      const e = r.estimate || {};
      W.est.replaceChildren(`This makes ${EDGE.fmt.estimate({trials: e.trials, seconds: e.seconds}).replace(" · ", ", ")}.`);
      W.doc = r.experiment;
      const rid = wizTrialScreen(r.experiment);
      if (typeof drawThumbnail === "function" && rid) {
        try { drawThumbnail(r.experiment, W.thumb, {rid, path: null}); } catch { /* the preview is a nicety */ }
        W.thumb.setAttribute("aria-label", `Preview of one trial: screen “${rid}”`);
      }
    } catch (e) {
      wizEstError(e.message);
      wizPlainThumb();
    }
  }, 250);
}
/* Why the answers can't make an experiment yet, with a button to the step where it is fixed ("… in step 2, …"). */
function wizEstError(text) {
  W.est.className = "wiz-est t-small bad";
  const m = String(text || "").match(/\bin step (\d)\b/i), n = m ? +m[1] : 0;
  W.est.replaceChildren(icon("warning"), " ", text || "",
    n && n - 1 !== W.step ? h("div", {}, h("button", {type: "button", class: "btn sm", onclick: () => { W.step = n - 1; renderWizard(); wizPreview(); }}, `Go to step ${n}`)) : null);
}
/* A plain preview while the answers can't be turned into an experiment yet: the first stimulus, as words. */
function wizPlainThumb() {
  const cv = W.thumb, ctx = cv?.getContext?.("2d"); if (!ctx) return;
  const first = (W.a?.stimulus?.items || []).find((it) => String(it.stimulus ?? "").trim());
  ctx.setTransform(1, 0, 0, 1, 0, 0);     // drawThumbnail leaves its own scale behind
  ctx.fillStyle = "#000"; ctx.fillRect(0, 0, cv.width, cv.height);
  if (!first) return;
  ctx.fillStyle = "#fff"; ctx.textAlign = "center"; ctx.textBaseline = "middle"; ctx.font = `${Math.round(cv.height / 9)}px sans-serif`;
  ctx.fillText(String(first.stimulus).split(/[\\/]/).pop().slice(0, 40), cv.width / 2, cv.height / 2);
  cv.setAttribute("aria-label", `Preview of one trial: ${first.stimulus}`);
}
/* The trial screen of the generated experiment: "trial", or the first screen inside a trial list. */
function wizTrialScreen(doc) {
  if (doc.routines?.trial) return "trial";
  let found = null;
  const walk = (nodes, inLoop) => (nodes || []).forEach((n) => {
    if (found) return;
    const r = typeof n === "string" ? n : n?.routine;
    if (r && inLoop) { found = r; return; }
    if (n && typeof n === "object") { walk(n.children, inLoop || n.loop !== undefined); walk(n.then, inLoop); walk(n.else, inLoop); Object.values(n.states || {}).forEach((s) => walk(s.run, inLoop)); }
  });
  walk(doc.flow, false);
  return found || Object.keys(doc.routines || {})[0] || null;
}
function describeWizardFlow(doc) {
  const names = [];
  walkFlowOf(doc.flow, (n) => { const r = routineOfNode(n); if (typeof r === "string" && !names.includes(r)) names.push(r); });
  return "screens " + names.join(" → ") + ".";
}
function walkFlowOf(nodes, fn) {
  for (const n of nodes || []) { fn(n); if (n && typeof n === "object") { walkFlowOf(n.children, fn); walkFlowOf(n.then, fn); walkFlowOf(n.else, fn);
    for (const st of Object.values(n.states || {})) walkFlowOf(st.run, fn); } }
}

async function createFromWizard() {
  const a = wizardAnswers();
  const slug = a.name;
  let name = slug, n = 2;
  let files = [];
  try { files = (await api("/api/files")).files.map((f) => f.path); } catch { /* the server says so below */ }
  while (files.includes(`${name}/${name}.yaml`)) name = `${slug}_${n++}`;
  a.name = name;
  if (typeof confirmLeaveDirty === "function" && !(await confirmLeaveDirty())) return;
  const btn = W.nextBtn;
  if (btn) { btn.setAttribute("aria-busy", "true"); btn.disabled = true; }
  let r;
  try { r = await api("/api/wizard", {answers: a, save_as: `${name}/${name}.yaml`}); }
  catch (e) {
    if (btn) { btn.removeAttribute("aria-busy"); btn.disabled = false; }
    if (!e.data || e.data.ok !== false) return toast(e.message, {tone: "danger", ms: 8000});
    r = e.data;                 // the answers can't make an experiment: said inside the wizard, below
  }
  if (!r.ok) {
    if (btn) { btn.removeAttribute("aria-busy"); btn.disabled = false; }
    // said inside the wizard, next to the answers (a toast would cover the buttons), with a way to the step that fixes it
    const st = (String(r.error || "").match(/\bin step (\d)\b/i) || [])[1];
    W.err = {text: r.error, step: st ? +st - 1 : /keys participants may press|response keys/i.test(r.error || "") ? 1 : undefined};
    renderWizard(); W.pageEl.querySelector(".wiz-err")?.scrollIntoView({block: "nearest"});
    return;
  }
  W.created = true;
  W.close?.(null);
  clearDraft();
  await openFile(r.path, {silent: true});
  S.view = "story";
  EDGE.go("build");
  toast(`Created ${r.path}: ${EDGE.fmt.estimate({trials: r.estimate?.trials, seconds: r.estimate?.seconds})}. Checking it with a virtual participant…`);
  await dryRun();
  if (a.stimulus.kind === "picture") toast(`Put your pictures in ${name}/images/ (the names in the trial list must match).`, {ms: 10000});
}

/* ================================================================== Try it (W10) */
const P = {on: false, sound: 0, scale: 1, size: [1280, 720], audio: null, imgs: {}, keysDown: new Set(), back: null, last: null, opener: null, routine: null};
const KEYMAP = {" ": "space", "Enter": "return", "ArrowLeft": "left", "ArrowRight": "right", "ArrowUp": "up", "ArrowDown": "down",
  "Escape": "escape", "Backspace": "backspace", "Tab": "tab", "Shift": "lshift", "Control": "lctrl", "Alt": "lalt"};

/* Try it at once: the whole experiment, or only the open screen (5 trials). The Try ▾ menu and the Test card say which. */
function tryIt(scope = "all") {
  if (scope === "screen" && S.routine && S.exp.routines[S.routine]) return startPlay(S.routine);
  return startPlay(null);
}

async function startPlay(routine) {
  if (P.on) return;
  if (typeof assistantCodeGate === "function" && !(await assistantCodeGate())) return;
  let r, err = null;
  try { r = await api("/api/play/start", {experiment: S.exp, path: S.path, routine, max_trials: 5,
    reviewed_code: typeof reviewedCodeHashes === "function" ? reviewedCodeHashes() : []}); }
  catch (e) { err = e.message; }
  if (r && !r.ok && r.unread_code) {      // the server knows code the assistant wrote that nobody has read
    try { window.Assistant?.syncCode?.(); } catch { /* no assistant panel */ }
    if (typeof assistantCodeGate === "function" && await assistantCodeGate(r.unread_code)) startPlay(routine);
    return;
  }
  if (err !== null || !r?.ok) {
    // must-fix problems: show them where they are (the Problems popover), not as a raw message
    S.strict = true;
    try { if (typeof validate === "function") await validate(); } catch { /* the message below says it */ }
    const n = typeof problemGroups === "function" ? problemGroups().error.length : (S.issues || []).filter((i) => i.level === "error").length;
    if (n && typeof openProblems === "function") openProblems({reason: `Can't start yet: ${countWord(n, "thing")} to fix.`});
    else toast(`Try it couldn't start: ${builderWords(err || r?.error || "the experiment has a problem")}`, {tone: "danger", ms: 8000});
    return;
  }
  P.on = true; P.sound = 0; P.size = r.size; P.routine = routine; P.last = null;
  P.opener = document.activeElement;
  P.back = {ws: S.ws, view: S.view, routine: S.routine, sel: S.sel ? clone(S.sel) : null};
  const el = $("#play");
  el.replaceChildren();
  el.setAttribute("role", "dialog"); el.setAttribute("aria-modal", "true"); el.setAttribute("aria-label", "Try it");
  el.classList.remove("hidden", "ended");
  const cv = h("canvas", {id: "play-canvas", tabindex: "0", role: "img", "aria-label": "The experiment, as a participant sees it"});
  const frame = h("iframe", {id: "play-page", class: "hidden", title: "Web page of the experiment"});
  let est = null;
  try { est = !routine && typeof storyEstimate === "function" ? storyEstimate(() => {}) : null; } catch { est = null; }
  P.inLoop = !!routine && typeof loopsAround === "function" && loopsAround(routine).length > 0;
  // a screen that reads an earlier screen's answer ("feedback" reads resp from "trial") is tried together with it
  P.together = routine && Array.isArray(r.screens) && r.screens.length > 1 ? r.screens : null;
  const scope = routine ? ` · ${playScopeName()}${P.inLoop ? ", 5 trials" : ""}` : est && est.trials ? ` · ${countWord(est.trials, "trial")}` : "";
  const stop = h("button", {type: "button", class: "btn sm play-stop", onclick: stopPlay}, icon("stop"), "Stop");
  put(el, h("div", {class: "play-bar"},
    h("span", {class: "play-title"}, h("b", {}, `Trying “${S.exp.name || docName()}”`), h("span", {class: "play-scope"}, scope)),
    h("span", {class: "play-hint"}, ((S.exp.devices || []).some((d) => ["tobii", "gazepoint", "sim_eyetracker", "mouse_gaze"].includes(d.type)) ? "Your mouse is your gaze · " : "") + (playUsesMic() ? "Your microphone records · " : "") + "Respond like a participant · Esc stops"),
    h("span", {class: "play-rec", hidden: ""}, icon("microphone"), "Recording"),
    h("span", {class: "play-camrec", hidden: ""}, icon("camera"), "Filming"), h("span", {class: "grow"}), playCamToggle(), stop),
  h("div", {class: "play-stage"}, cv, frame),
  h("div", {class: "play-end", id: "play-end", hidden: ""}));
  const fit = () => {
    const stage = el.querySelector(".play-stage"); const [w, hh] = P.size;
    const k = Math.min(stage.clientWidth / w, stage.clientHeight / hh);
    cv.width = Math.max(1, Math.round(w * k)); cv.height = Math.max(1, Math.round(hh * k)); P.scale = k;
    frame.style.width = cv.width + "px"; frame.style.height = cv.height + "px";
    if (P.last) drawPlayFrame(cv, P.last);
  };
  fit(); window.addEventListener("resize", fit); P.fit = fit;
  cv.addEventListener("mousedown", (e) => playMouse(e, cv, true));
  cv.addEventListener("mouseup", (e) => playMouse(e, cv, false));
  cv.addEventListener("mousemove", (e) => { if (!P._mv || Date.now() - P._mv > 40) { P._mv = Date.now(); playMouse(e, cv, null); } });
  playMediaAttach(cv);      // touches, gamepads and the microphone (below)
  document.addEventListener("keydown", playKey, true);
  document.addEventListener("keyup", playKey, true);
  // a web page or survey screen has the keys: its bridge reports Esc (edge: "escape") from inside the frame
  P.onMsg = (e) => { if (P.on && e.source === frame.contentWindow && e.data && e.data.edge === "escape") stopPlay(); };
  window.addEventListener("message", P.onMsg);
  cv.focus({preventScroll: true});
  ui.announce(`Trying ${S.exp.name || docName()}. Respond like a participant. Escape stops.`);
  playLoop(cv, frame);
}

/* "only “instructions”", or "“trial” and “feedback”" when the screen is tried with the one whose answer it reads */
function playScopeName() { return P.together ? P.together.map((x) => `“${x}”`).join(" and ") : `only “${P.routine}”`; }
function playMouse(e, cv, down) {
  if (!P.on) return;
  const r = cv.getBoundingClientRect();
  const x = (e.clientX - r.left - cv.width / 2) / P.scale, y = -(e.clientY - r.top - cv.height / 2) / P.scale;
  const name = down === null ? "move" : ["left", "middle", "right"][e.button] || "left";
  api("/api/play/input", {kind: "mouse", name, down: down !== false, pos: [x, y]}).catch(() => {});
}
function playKey(e) {
  if (!P.on || e.target?.closest?.("#play-page")) return;
  if (e.target?.closest?.(".play-bar") && (e.key === "Enter" || e.key === " " || e.key === "Tab")) return;   // the Stop button stays usable
  e.preventDefault(); e.stopPropagation();
  const name = KEYMAP[e.key] || e.key.toLowerCase();
  const down = e.type === "keydown";
  if (down && e.repeat) return;
  if (name === "escape" && down) { stopPlay(); return; }
  api("/api/play/input", {kind: "key", name, down}).catch(() => {});
}

async function playLoop(cv, frame) {
  let fails = 0;
  while (P.on) {
    let f;
    try { f = await api(`/api/play/frame?sound=${P.sound}`); fails = 0; }
    catch (e) {
      // a frame that carries the experiment's error ({running: false, error}) is the end, not a hiccup
      if (e.data && e.data.running === false) f = e.data;
      else if (++fails > 50) f = {running: false, error: "The builder stopped answering. Is it still running?"};
      else { await new Promise((r) => setTimeout(r, 200)); continue; }
    }
    if (!P.on) return;
    if (f.drawn) { P.last = f; drawPlayFrame(cv, f); }
    playMediaFrame(f);
    playCamFrame(f);
    if (f.trial !== undefined) playCounter(f);
    for (const snd of f.sounds || []) { P.sound = Math.max(P.sound, snd.id); playTrySound(snd); }
    if (f.page) { if (frame.dataset.src !== f.page) { frame.src = f.page; frame.dataset.src = f.page; } frame.classList.remove("hidden"); }
    else if (!frame.classList.contains("hidden")) { frame.classList.add("hidden"); frame.dataset.src = ""; cv.focus?.(); }
    if (!f.running) { finishPlay(f); return; }
    await new Promise((r) => requestAnimationFrame(r));
  }
}

/* The Try-it bar: "· trial 3 of 18" while a trial runs (the server counts them), the plan before and between. */
function playCounter(f) {
  const el = document.querySelector("#play .play-scope"); if (!el) return;
  const total = f.trials || (P.routine && P.inLoop ? 5 : null), n = f.trial || 0;
  const counter = f.in_trial && n ? (total && n <= total ? `trial ${n} of ${total}` : `trial ${n}`) : null;
  const text = P.routine ? ` · ${playScopeName()}` + (P.inLoop ? `, ${counter || countWord(total || 5, "trial")}` : "")
    : counter ? ` · ${counter}` : total ? ` · ${countWord(total, "trial")}` : "";
  if (el.textContent !== text) el.textContent = text;
}

function cssColor(c, fallback) {
  if (c === null || c === undefined) return fallback;
  if (Array.isArray(c)) {
    let v = c.map(Number);
    if (v.some((x) => x < 0)) v = v.map((x) => (x + 1) * 127.5);
    else if (v.every((x) => x <= 1) && c.some((x) => String(x).includes("."))) v = v.map((x) => x * 255);
    return `rgba(${v[0] | 0},${v[1] | 0},${v[2] | 0},${v.length > 3 ? v[3] / 255 : 1})`;
  }
  return String(c) === "transparent" ? "rgba(0,0,0,0)" : String(c);
}

function drawPlayFrame(cv, f) {
  const ctx = cv.getContext("2d"), k = P.scale;
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.fillStyle = cssColor(f.background, "#000"); ctx.fillRect(0, 0, cv.width, cv.height);
  ctx.translate(cv.width / 2, cv.height / 2); ctx.scale(k, -k);
  for (const [kind, p] of f.drawn || []) {
    const [x, y] = p.pos || [0, 0];
    ctx.save(); ctx.translate(x, y); ctx.rotate(-(p.ori || 0) * Math.PI / 180);
    ctx.globalAlpha = Math.max(0, Math.min(1, p.opacity ?? 1));
    if (kind === "text") {
      ctx.scale(1, -1); ctx.fillStyle = cssColor(p.color, "#fff");
      const hgt = p.height || 40; ctx.font = `${p.italic ? "italic " : ""}${p.bold ? "bold " : ""}${hgt}px ${p.font || "sans-serif"}`;
      ctx.textAlign = "center"; ctx.textBaseline = "middle";
      ctx.direction = p.direction === "rtl" || (p.direction !== "ltr" && /[֐-׿יִ-ﭏ]/.test(String(p.text ?? ""))) ? "rtl" : "ltr";
      const lines = wrapLines(ctx, String(p.text ?? ""), p.wrap_width || P.size[0] * 0.9);
      lines.forEach((ln, i) => ctx.fillText(ln, 0, (i - (lines.length - 1) / 2) * hgt * 1.25));
    } else if (kind === "image") {
      const img = playImage(p.image);
      if (img.complete && img.naturalWidth) { const sz = p.size || [img.naturalWidth, img.naturalHeight]; ctx.scale(1, -1); ctx.drawImage(img, -sz[0] / 2, -sz[1] / 2, sz[0], sz[1]); }
      else { ctx.strokeStyle = "#888"; ctx.strokeRect(-100, -75, 200, 150); }
    } else if (typeof drawStimFrame === "function" && drawStimFrame(ctx, kind, p)) {
      /* video, gratings, Gabors, noise, dots: stimuli.js */
    } else {
      ctx.fillStyle = cssColor(p.fill, "#fff"); ctx.strokeStyle = cssColor(p.line_color, cssColor(p.fill, "#fff")); ctx.lineWidth = p.line_width || 2;
      const sz = Array.isArray(p.size) ? p.size : [p.size || 100, p.size || 100];
      const fillIt = p.fill !== null && p.fill !== "transparent", strokeIt = !!p.line_color;
      ctx.beginPath();
      if (kind === "rect") ctx.rect(-sz[0] / 2, -sz[1] / 2, sz[0], sz[1]);
      else if (kind === "circle") ctx.arc(0, 0, p.radius || 50, 0, 2 * Math.PI);
      else if (kind === "ellipse") ctx.ellipse(0, 0, sz[0] / 2, sz[1] / 2, 0, 0, 2 * Math.PI);
      else if (kind === "polygon" && (p.vertices || []).length) { p.vertices.forEach(([vx, vy], i) => i ? ctx.lineTo(vx, vy) : ctx.moveTo(vx, vy)); ctx.closePath(); }
      if (kind === "line" || kind === "cross") {
        ctx.strokeStyle = cssColor(p.line_color || p.fill, "#fff");
        if (kind === "line") { ctx.moveTo(...(p.start || [-50, 0])); ctx.lineTo(...(p.end || [50, 0])); }
        else { const s = sz[0] / 2; ctx.moveTo(-s, 0); ctx.lineTo(s, 0); ctx.moveTo(0, -s); ctx.lineTo(0, s); }
        ctx.stroke();
      } else { if (fillIt) ctx.fill(); if (strokeIt) ctx.stroke(); }
    }
    ctx.restore();
  }
  if (typeof stimFrameDone === "function") stimFrameDone();     // pause videos that are no longer shown
}
function wrapLines(ctx, text, width) {
  const out = [];
  for (const para of text.split("\n")) {
    let line = "";
    for (const w of para.split(" ")) {
      const t = line ? line + " " + w : w;
      if (ctx.measureText(t).width > width && line) { out.push(line); line = w; } else line = t;
    }
    out.push(line);
  }
  return out;
}
function playImage(src) {
  if (!P.imgs[src]) { const im = new Image(); im.src = `/api/file?path=${encodeURIComponent((S.path ? S.path.replace(/[^/]*$/, "") : "") + src)}`; P.imgs[src] = im; }
  return P.imgs[src];
}
/* A sound event of the running experiment ({source, volume, tone_duration}): a tone in Hz or a file next to it.
 * (It used to be a second global playSound, which the asset picker's playSound in widgets.js silently replaced.) */
function playTrySound(snd) {
  try {
    const src = snd.source;
    if (typeof src === "number" || /^\d+(\.\d+)?$/.test(String(src))) {
      P.audio ||= new (window.AudioContext || window.webkitAudioContext)();
      const osc = P.audio.createOscillator(), g = P.audio.createGain();
      osc.frequency.value = +src; g.gain.value = 0.2 * (snd.volume ?? 1);
      osc.connect(g).connect(P.audio.destination); osc.start(); osc.stop(P.audio.currentTime + (+snd.tone_duration || +snd.duration || 0.3));
    } else if (src) {
      const a = new Audio(`/api/file?path=${encodeURIComponent((S.path ? S.path.replace(/[^/]*$/, "") : "") + src)}`); a.volume = Math.max(0, Math.min(1, snd.volume ?? 1));
      a.play().catch(() => {});
    }
  } catch { /* sound is best effort in the browser */ }
}

async function stopPlay() {
  if (!P.on) return;
  try { const st = await api("/api/play/stop", {}); finishPlay({...st, running: false}); } catch { finishPlay({running: false}); }
}
/* The session ended: the end panel docks at the bottom of the overlay (W10) instead of a dialog. */
function finishPlay(f) {
  if (!P.on) return;
  P.on = false;
  playMediaDetach();
  if (typeof stimStopVideos === "function") stimStopVideos();
  document.removeEventListener("keydown", playKey, true); document.removeEventListener("keyup", playKey, true);
  if (P.onMsg) { window.removeEventListener("message", P.onMsg); P.onMsg = null; }
  S.triedAt = Date.now();
  EDGE.emit("tried", {at: S.triedAt, routine: P.routine, error: !!f.error});
  const el = $("#play");
  el.classList.add("ended");
  el.querySelector(".play-stop")?.remove();
  el.querySelector(".play-hint").textContent = "";
  const res = f.result || {};
  const title = f.error ? "The experiment stopped with a problem" : res.aborted ? "Stopped" : "Done!";
  const facts = [];
  if (res.screens !== undefined) {
    facts.push(countWord(res.trials ?? 0, "trial"), countWord(res.responses ?? 0, "response"));
    if (res.accuracy != null) facts.push(`${Math.round(res.accuracy * 100)} % correct`);
    if (res.mean_rt != null) facts.push(`${Math.round(res.mean_rt * 1000)} ms mean`);
  }
  const end = $("#play-end");
  // a participant's last Space or Enter must not start the whole try again: focus goes to the panel's title, and a key
  // press on Try again in the first second after the end is ignored (a click always works)
  const endedAt = Date.now();
  const again = h("button", {type: "button", class: "btn primary", onclick: (e) => { if (e.detail === 0 && Date.now() - endedAt < 1000) return; closePlay(false); startPlay(P.routine); }}, icon("refresh"), "Try again");
  const data = h("button", {type: "button", class: "btn", onclick: () => {
    closePlay(false);
    const dir = String(res.data_dir || "").replace(/\\/g, "/").split("/").filter(Boolean).pop() || null;
    if (typeof D !== "undefined") { D.filter = "tests"; D.sel = null; D.pick = dir; }
    EDGE.go("data");
  }}, icon("results"), "See this data");
  const back = h("button", {type: "button", class: "btn", onclick: () => closePlay(true)}, "Back to editing");
  end.replaceChildren(
    h("div", {class: "pe-main"},
      h("div", {class: "pe-head " + (f.error ? "bad" : res.aborted ? "stopped" : "ok")}, icon(f.error ? "error" : res.aborted ? "stop" : "success", "m"), h("b", {class: "pe-title", tabindex: "-1"}, title), facts.length ? h("span", {class: "pe-facts"}, facts.join(" · ")) : null),
      f.error ? stoppedBox(f.problem, f.error, {bare: true, before: () => closePlay(false)}) : null,
      f.error && S.mode === "expert" && (f.log || []).length ? h("details", {class: "pe-log"}, h("summary", {}, "Log"), h("pre", {class: "mono"}, (f.log || []).join("\n"))) : null,
      !f.error && res.note ? h("p", {class: "pe-note"}, "Times measured in a browser are approximate. Use Run with a participant for real data.") : null),
    h("div", {class: "pe-btns"}, again, res.data_dir ? data : null, back));
  end.hidden = false;
  P.fit?.();
  end.addEventListener("keydown", (e) => { if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closePlay(true); } });
  P.release = ui.trapFocus(el);
  setTimeout(() => end.querySelector(".pe-title")?.focus(), 0);
  ui.announce(`${title}${facts.length ? (/[.!?]$/.test(title) ? " " : ". ") + facts.join(", ") + "." : ""}`);
}
/* Close the overlay; "Back to editing" returns to the workspace, screen and selection you started from. */
function closePlay(restore) {
  const el = $("#play");
  window.removeEventListener("resize", P.fit);
  P.release?.(); P.release = null;
  el.classList.add("hidden"); el.classList.remove("ended"); el.replaceChildren();
  el.removeAttribute("role"); el.removeAttribute("aria-modal");
  if (restore && P.back) {
    const b = P.back;
    if (b.routine && S.exp.routines[b.routine]) S.routine = b.routine;
    S.sel = b.sel; if (typeof fixSelection === "function") fixSelection();
    if (b.ws === "build" && b.view) S.view = b.view;
    if (S.ws !== b.ws) EDGE.go(b.ws); else renderAll();
    if (P.opener && P.opener.isConnected) P.opener.focus?.();
  }
}

/* ================================================================== Try it: microphone, gamepads, touch
 * A microphone item asks for a recording in the frame ({record: [{file, samplerate, channels, threshold_db, min_ms,
 * release_ms}]}): the browser records the microphone (getUserMedia, raw samples so the file is a real WAV), tells the
 * engine when speech starts and stops (the voice key's detector, the same thresholds) and, when the item stops, uploads
 * the WAV to /api/play/audio, which saves it in this Try it's session folder under that name only. Gamepads come from
 * the browser's Gamepad API (standard mapping: a b x y lb rb lt rt back start ls rs up down left right guide; sticks
 * lx ly rx ry with up positive), touches from touch events (every finger, with its id). */
const PM = {stream: null, ctx: null, src: null, recs: new Map(), pads: {}, micAsked: null, micError: null, touchT: {}};
const PAD_NAMES = ["a", "b", "x", "y", "lb", "rb", "lt", "rt", "back", "start", "ls", "rs", "up", "down", "left", "right", "guide"];
const playUsesMic = () => Object.values(S.exp?.routines || {}).some((r) => (r.components || []).some((c) => c.type === "microphone" && c.disabled !== true));

function playMediaAttach(cv) {
  cv.style.touchAction = "none";
  const touch = (phase) => (e) => {
    if (!P.on) return;
    e.preventDefault();        // no emulated mouse clicks on top of the touches
    const r = cv.getBoundingClientRect();
    for (const t of e.changedTouches) {
      if (phase === "move") { const last = PM.touchT[t.identifier] || 0; if (Date.now() - last < 30) continue; PM.touchT[t.identifier] = Date.now(); }
      const x = (t.clientX - r.left - cv.width / 2) / P.scale, y = -(t.clientY - r.top - cv.height / 2) / P.scale;
      api("/api/play/input", {kind: "touch", name: phase, down: phase !== "up", pos: [x, y], id: t.identifier}).catch(() => {});
    }
  };
  cv.addEventListener("touchstart", touch("down"), {passive: false});
  cv.addEventListener("touchmove", touch("move"), {passive: false});
  cv.addEventListener("touchend", touch("up"), {passive: false});
  cv.addEventListener("touchcancel", touch("up"), {passive: false});
  PM.pads = {};
  if (playUsesMic()) playMic();      // ask for the microphone now, not when the first recording should start
}

function playMic() {      // one request for the microphone per Try it (the browser asks the person once)
  PM.micAsked ||= (async () => {
    try {
      if (!navigator.mediaDevices?.getUserMedia) throw new Error("this browser can't record (it needs http://127.0.0.1 or localhost)");
      PM.stream = await navigator.mediaDevices.getUserMedia({audio: {echoCancellation: false, noiseSuppression: false, autoGainControl: false}});
    } catch (e) {
      PM.micError = e && e.name === "NotAllowedError" ? "the microphone wasn't allowed" : (e && e.message) || "no microphone";
      toast(`Try it can't record: ${PM.micError}. Voice recordings stay empty; allow the microphone and try again.`, {tone: "warning", ms: 9000});
    }
    return PM.stream;
  })();
  return PM.micAsked;
}

/* The voice key's detector (edge/devices/inputs.py VoiceDetector): loud for min_ms = onset, quiet for release_ms = offset. */
function voiceDetector(sr, db, minMs, releaseMs, onEvent) {
  const high = Math.pow(10, db / 20), low = high * 0.5, win = Math.max(1, Math.floor(sr * 0.002));
  let on = false, cand = null, n = 0, peak = 0, k = 0;
  return (samples) => {     // one block of samples; events say how long ago (s) they happened, before the block's end
    const found = [];
    for (let i = 0; i < samples.length; i++) {
      peak = Math.max(peak, Math.abs(samples[i])); n++;
      if (++k < win) continue;
      const t = (n - win) / sr; k = 0;
      if (!on) {
        if (peak >= high) { if (cand === null) cand = t; if (t - cand >= minMs / 1000) { on = true; found.push([true, cand]); cand = null; } }
        else cand = null;
      } else if (peak < low) { if (cand === null) cand = t; if (t - cand >= releaseMs / 1000) { on = false; found.push([false, cand]); cand = null; } }
      else cand = null;
      peak = 0;
    }
    for (const [down, t] of found) onEvent(down, Math.max(0, n / sr - t));
  };
}

async function playRecStart(o) {
  const rec = {file: o.file, sr: 44100, ch: Math.max(1, Math.min(2, +o.channels || 1)), chunks: [], node: null, done: false};
  PM.recs.set(o.file, rec);
  const stream = await playMic();
  if (!stream || rec.done) return;
  try {
    if (!PM.ctx || PM.ctx.state === "closed") {
      // the item's sample rate if the browser can resample the microphone to it, else the microphone's own rate
      try { PM.ctx = new AudioContext({sampleRate: +o.samplerate || 44100}); PM.src = PM.ctx.createMediaStreamSource(stream); }
      catch { try { PM.ctx?.close(); } catch { /* not open */ } PM.ctx = new AudioContext(); PM.src = PM.ctx.createMediaStreamSource(stream); }
    }
    if (PM.ctx.state === "suspended") await PM.ctx.resume().catch(() => {});
    rec.sr = PM.ctx.sampleRate;
    const detect = voiceDetector(rec.sr, +o.threshold_db || -30, +o.min_ms || 15, +o.release_ms || 300,
      (down, ago) => { if (!rec.done) api("/api/play/input", {kind: "speech", name: "voice", down, ago}).catch(() => {}); });
    const node = PM.ctx.createScriptProcessor(1024, rec.ch, rec.ch);
    node.onaudioprocess = (e) => {
      if (rec.done) return;
      const chans = [];
      for (let c = 0; c < rec.ch; c++) chans.push(new Float32Array(e.inputBuffer.getChannelData(Math.min(c, e.inputBuffer.numberOfChannels - 1))));
      rec.chunks.push(chans);
      detect(chans[0]);
    };
    PM.src.connect(node); node.connect(PM.ctx.destination);      // (a script processor only runs while connected)
    rec.node = node;
  } catch (e) { PM.micError = e.message || String(e); toast(`Try it can't record: ${PM.micError}`, {tone: "warning", ms: 9000}); }
}

function wavBlob(rec) {
  const n = rec.chunks.reduce((a, c) => a + c[0].length, 0), ch = rec.ch;
  const buf = new ArrayBuffer(44 + n * ch * 2), v = new DataView(buf);
  const str = (o, s) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)); };
  str(0, "RIFF"); v.setUint32(4, 36 + n * ch * 2, true); str(8, "WAVE"); str(12, "fmt ");
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, ch, true); v.setUint32(24, rec.sr, true);
  v.setUint32(28, rec.sr * ch * 2, true); v.setUint16(32, ch * 2, true); v.setUint16(34, 16, true);
  str(36, "data"); v.setUint32(40, n * ch * 2, true);
  let o = 44;
  for (const chans of rec.chunks) for (let i = 0; i < chans[0].length; i++) for (let c = 0; c < ch; c++) {
    const s = Math.max(-1, Math.min(1, chans[c][i])); v.setInt16(o, s < 0 ? s * 0x8000 : s * 0x7fff, true); o += 2;
  }
  return new Blob([buf], {type: "audio/wav"});
}

async function playRecStop(file) {
  const rec = PM.recs.get(file); if (!rec) return;
  PM.recs.delete(file); rec.done = true;
  try { rec.node?.disconnect(); } catch { /* already gone */ }
  if (!rec.chunks.length) return;           // nothing was recorded (no microphone)
  try {
    const r = await fetch(`/api/play/audio?file=${encodeURIComponent(file)}`, {method: "POST", headers: {"Content-Type": "audio/wav"}, body: wavBlob(rec)});
    const j = await r.json().catch(() => ({}));
    if (!j.ok && j.error) console.warn("recording not saved:", j.error);
  } catch { /* the builder went away: nothing to keep it in */ }
}

function playPads() {
  const pads = navigator.getGamepads ? [...navigator.getGamepads()] : [];
  pads.forEach((gp, i) => {
    if (!gp || !gp.connected) return;
    const prev = PM.pads[i] || (PM.pads[i] = {b: [], a: {}});
    const std = gp.mapping === "standard";
    gp.buttons.forEach((b, k) => {
      const down = !!b.pressed, name = std ? PAD_NAMES[k] || `button${k + 1}` : `button${k + 1}`;
      if (down !== !!prev.b[k]) { prev.b[k] = down; api("/api/play/input", {kind: "gamepad", name, down, gamepad: i}).catch(() => {}); }
      if (std && (k === 6 || k === 7)) axis(k === 6 ? "lt" : "rt", b.value);
    });
    gp.axes.forEach((v, k) => {
      const name = std ? ["lx", "ly", "rx", "ry"][k] || `axis${k + 1}` : ["lx", "ly", "rx", "ry"][k] || `axis${k + 1}`;
      axis(name, name === "ly" || name === "ry" ? -v : v);      // the browser's up is -1; EDGE's is +1
    });
    function axis(name, v) {
      v = Math.round(v * 1000) / 1000;
      if (Math.abs(v - (prev.a[name] ?? 0)) < 0.02) return;
      prev.a[name] = v;
      api("/api/play/input", {kind: "gamepad_axis", name, value: v, gamepad: i}).catch(() => {});
    }
  });
}

function playMediaFrame(f) {
  const want = new Set((f.record || []).map((o) => o.file));
  for (const o of f.record || []) if (!PM.recs.has(o.file)) playRecStart(o);
  for (const file of [...PM.recs.keys()]) if (!want.has(file)) playRecStop(file);
  playPads();
  const rec = $("#play .play-rec");
  if (rec) rec.hidden = !want.size;
}

function playMediaDetach() {
  playCamDetach();
  for (const file of [...PM.recs.keys()]) playRecStop(file);
  try { PM.stream?.getTracks().forEach((t) => t.stop()); } catch { /* already stopped */ }
  try { PM.ctx?.close(); } catch { /* already closed */ }
  PM.stream = PM.ctx = PM.src = PM.micAsked = null; PM.micError = null; PM.pads = {};
}

/* ================================================================== Try it: the browser's camera (opt-in)
 * An experiment with a camera device lists it in the frame ({video: ["face"]}) while it would film. Nothing is filmed
 * unless the person presses "Use my camera" in the Try-it bar (off at every start): then the browser films with this
 * computer's camera (getUserMedia + MediaRecorder, WebM) and, when the camera stops, uploads the file to
 * /api/play/video, which keeps it as video/<camera>.webm in this try's own session folder, for a camera of the running
 * Try it only. Real sessions film with EDGE itself (edge/devices/camera.py), with every frame's time. */
const PV = {on: false, stream: null, recs: new Map(), asked: null};
const playHasCamera = () => EDGE.feature("cameras") && (S.exp?.devices || []).some((d) => d.type === "camera" || d.type === "sim_camera");
function playCamToggle() {
  if (!playHasCamera()) return null;
  PV.on = false;
  const b = h("button", {type: "button", class: "btn sm ghost play-cam", "aria-pressed": "false", "data-fkey": "play:camera",
    "data-tip": "Film yourself with this computer's camera while you try it; the video is saved with this try's data. Off unless you turn it on."},
  icon("camera"), "Use my camera");
  b.onclick = () => playCamSet(!PV.on);
  return b;
}
function playCamSet(on) {
  PV.on = on;
  const b = $("#play .play-cam");
  if (b) { b.setAttribute("aria-pressed", String(on)); b.classList.toggle("on", on); b.replaceChildren(icon("camera"), on ? "Camera on" : "Use my camera"); }
  if (!on) for (const d of [...PV.recs.keys()]) playCamStop(d);
  ui.announce(on ? "Your camera films this try." : "Your camera is off.");
}
function playCamStream() {
  PV.asked ||= (async () => {
    try {
      if (!navigator.mediaDevices?.getUserMedia) throw new Error("this browser can't film here (it needs http://127.0.0.1 or localhost)");
      PV.stream = await navigator.mediaDevices.getUserMedia({video: true, audio: false});
    } catch (e) {
      const why = e && e.name === "NotAllowedError" ? "the camera wasn't allowed" : e && e.name === "NotReadableError" ? "the camera is busy in another program" : (e && e.message) || "no camera";
      toast(`Try it can't film: ${why}.`, {tone: "warning", ms: 8000});
      PV.asked = null; playCamSet(false);
    }
    return PV.stream;
  })();
  return PV.asked;
}
async function playCamStart(dev) {
  const rec = {chunks: [], mr: null, done: false};
  PV.recs.set(dev, rec);
  const stream = await playCamStream();
  if (!stream || rec.done) return;
  try {
    const type = ["video/webm;codecs=vp9", "video/webm;codecs=vp8", "video/webm"].find((t) => window.MediaRecorder?.isTypeSupported?.(t));
    if (!type) throw new Error("this browser can't record WebM video");
    rec.mr = new MediaRecorder(stream, {mimeType: type});
    rec.mr.ondataavailable = (e) => { if (e.data && e.data.size) rec.chunks.push(e.data); };
    rec.mr.onstop = () => playCamUpload(dev, rec);
    rec.mr.start(1000);
  } catch (e) { toast(`Try it can't film: ${e.message || e}`, {tone: "warning", ms: 8000}); }
}
function playCamStop(dev) {
  const rec = PV.recs.get(dev); if (!rec) return;
  PV.recs.delete(dev); rec.done = true;
  try { if (rec.mr && rec.mr.state !== "inactive") rec.mr.stop(); } catch { /* already stopped */ }
}
async function playCamUpload(dev, rec) {
  if (!rec.chunks.length) return;
  try {
    const r = await fetch(`/api/play/video?device=${encodeURIComponent(dev)}`, {method: "POST", headers: {"Content-Type": "video/webm"}, body: new Blob(rec.chunks, {type: "video/webm"})});
    const j = await r.json().catch(() => ({}));
    if (!j.ok && j.error) console.warn("camera recording not saved:", j.error);
  } catch { /* the builder went away: nothing to keep it in */ }
}
function playCamFrame(f) {
  const want = new Set(PV.on ? (f.video || []) : []);
  for (const d of want) if (!PV.recs.has(d)) playCamStart(d);
  for (const d of [...PV.recs.keys()]) if (!want.has(d)) playCamStop(d);
  const pill = $("#play .play-camrec");
  if (pill) pill.hidden = !PV.recs.size;
}
function playCamDetach() {
  for (const d of [...PV.recs.keys()]) playCamStop(d);
  const stream = PV.stream;
  PV.stream = PV.asked = null; PV.on = false;
  document.querySelector("#play .play-camrec")?.setAttribute("hidden", "");
  document.querySelector("#play .play-cam")?.remove();
  // the recorder hands over its last piece just after stop(): release the camera a moment later
  if (stream) setTimeout(() => { try { stream.getTracks().forEach((t) => t.stop()); } catch { /* already stopped */ } }, 500);
}

/* ================================================================== Run with a participant (W11) */
const RUN = {key: "", form: null, info: null, pf: null, pfKey: "", mustFix: [], rec: null, recKey: "", poll: null, mon: null, status: null, today: null, todayKey: "",
  verdict: null, anyway: false, starting: false};
/* Kept name: "Run with a participant" goes to the Run page. */
function runDialog() { EDGE.go("run"); }

function runPhase() {
  if (S.noDoc || !S.exp) return "nodoc";
  if (S.run && S.run.path && S.run.path !== S.path && S.run.running) return "other";
  if (S.run && (!S.run.path || S.run.path === S.path)) return S.run.running ? "live" : "after";
  return "before";
}
function renderRunPage(el) {
  el = el || $("#ws-run");
  if (!el) return;
  const phase = runPhase();
  const key = `${phase}|${S.path || ""}|${S.run?.id || ""}`;
  const a = document.activeElement;
  const keep = a && el.contains(a) ? a.dataset?.fkey : null;
  const scroll = el.scrollTop;
  if (phase === "live") {
    if (RUN.key !== key || !el.querySelector(".run-live")) { RUN.key = key; el.replaceChildren(runLiveView()); }
    runPoll();
    return;
  }
  RUN.key = key;
  if (phase === "after") el.replaceChildren(runAfterView());
  else if (phase === "other") el.replaceChildren(runOtherView());
  else if (phase === "nodoc") el.replaceChildren(h("div", {class: "empty"}, h("p", {}, "Open an experiment first.")));
  else el.replaceChildren(runBeforeView());
  el.scrollTop = scroll;
  if (keep) el.querySelector(`[data-fkey="${CSS.escape(keep)}"]`)?.focus({preventScroll: true});
}
const runHead = (title, extra) => h("header", {class: "page-head"}, h("h1", {class: "t-title-l", id: "run-title"}, title), h("span", {class: "grow"}), extra || null);
function runDataDir() { return (RUN.info?.data_dir || (S.path ? S.path.replace(/[^/]*$/, "") + ((S.exp.settings?.data || {}).dir || "data") : "data")).replace(/\/?$/, "/"); }

/* ---------------- before the session */
function runBeforeView() {
  const exp = S.exp;
  if (!RUN.form || RUN.form.path !== S.path) {
    RUN.form = {path: S.path, pid: "", ses: "1", simulate: false, fullscreen: !!(exp.settings?.window?.fullscreen ?? S.schema?.default_settings?.window?.fullscreen ?? false), extra: {}};
    RUN.info = null; RUN.anyway = false; RUN.verdict = null;
    if (S.path) api(`/api/next_participant?path=${encodeURIComponent(S.path)}`).then((info) => {
      RUN.info = info;
      if (!RUN.form.pid) RUN.form.pid = info.suggestion;
      if (S.ws === "run" && runPhase() === "before") renderRunPage();
    }).catch(() => {});
  }
  const F = RUN.form;
  const hasDevices = (exp.devices || []).length > 0;
  // this session
  const sess = h("section", {class: "card pad run-card run-session", "aria-labelledby": "run-sess-title"}, h("h2", {class: "t-title-s", id: "run-sess-title"}, "This session"));
  const used = RUN.info?.used || [];
  const pidWarn = F.pid && used.includes(F.pid.trim());
  const pid = h("input", {class: "input run-pid", id: "run-pid", value: F.pid, autocomplete: "off", spellcheck: "false", "data-fkey": "run:pid", "aria-describedby": "run-pid-help",
    oninput: (e) => { F.pid = e.target.value; const w = used.includes(F.pid.trim()); help.replaceChildren(...pidHelp(w)); help.classList.toggle("warn", w); }});
  const help = h("div", {class: "help" + (pidWarn ? " warn" : ""), id: "run-pid-help"}, ...pidHelp(pidWarn));
  function pidHelp(warn) {
    if (warn) return [icon("warning"), ` Participant ${F.pid.trim()} already has data. A new session folder is made; nothing is overwritten.`];
    if (!used.length) return [RUN.info ? "The first participant of this experiment." : ""];
    return [`Next free number. ${runUsedRange(used)} already ${used.length === 1 ? "has" : "have"} data.`];
  }
  sess.append(h("div", {class: "field"}, h("label", {for: "run-pid"}, "Participant ID"), pid, help));
  sess.append(h("div", {class: "field"}, h("label", {for: "run-ses"}, "Session"),
    h("input", {class: "input num run-ses", id: "run-ses", value: F.ses, inputmode: "numeric", "data-fkey": "run:ses", oninput: (e) => { F.ses = e.target.value; }})));
  const segRow = (label, id, opts, value, on) => { const s = ui.seg(opts, value, on); s.setAttribute("aria-labelledby", id); return h("div", {class: "field run-segrow"}, h("span", {class: "label", id}, label), s); };
  if (hasDevices) put(sess, segRow("Devices", "run-dev-l", [{value: "real", label: "Real devices"}, {value: "sim", label: "Simulated"}], F.simulate ? "sim" : "real",
    (v) => { F.simulate = v === "sim"; renderRunPage(); }),
  F.simulate ? h("p", {class: "t-caption run-note"}, "No hardware is used: every device is simulated. Use it for a pilot without the lab equipment.") : null);
  sess.append(segRow("Screen", "run-scr-l", [{value: "1", label: "Full screen"}, {value: "0", label: "In a window"}], F.fullscreen ? "1" : "0", (v) => { F.fullscreen = v === "1"; }));
  const mon = exp.settings?.window?.screen ?? 0;
  if (sdOn()) sess.append(participantScreenField());      // console.js: the real monitors
  else sess.append(h("p", {class: "t-small run-monitor"}, h("span", {class: "label"}, "Monitor"), ` ${+mon === 0 ? "Main (1)" : `Monitor ${+mon + 1}`} `,
    h("button", {type: "button", class: "linkbtn", onclick: () => (typeof openSettings === "function" ? openSettings("screen") : null)}, "Change")));
  const extraFields = Object.entries(exp.settings?.participant || {}).filter(([k]) => !["participant", "session"].includes(k));
  if (extraFields.length) {
    const box = h("div", {class: "run-extra"}, h("h3", {class: "t-small run-sub"}, "Also asked"));
    for (const [k, dflt] of extraFields) {
      const id = "run-x-" + k;
      if (!(k in F.extra)) F.extra[k] = dflt ?? "";
      box.append(h("div", {class: "field"}, h("label", {for: id}, inspCapWords(k)), h("input", {class: "input", id, value: F.extra[k] ?? "", "data-fkey": "run:x:" + k, oninput: (e) => { F.extra[k] = e.target.value; }})));
    }
    box.append(h("p", {class: "t-caption"}, "Fields from Experiment settings › Participant info."));
    sess.append(box);
  }
  // what will be recorded
  const recKey = String(S.rev) + "|" + (S.path || "");
  if (RUN.recKey !== recKey || !RUN.rec) {
    RUN.recKey = recKey;
    RUN.rec = h("div", {class: "run-rec"}, h("p", {class: "t-caption"}, "Working out what is recorded…"));
    const host = RUN.rec;
    if (typeof recordingSummary === "function") recordingSummary().then((b) => { host.replaceChildren(...(b ? [b] : [h("p", {class: "t-caption"}, "Couldn't work it out.")])); });
  }
  sess.append(h("h3", {class: "t-small run-sub"}, "What will be recorded"), RUN.rec);
  // before you start: the preflight, unreviewed assistant code
  const pre = h("section", {class: "card pad run-card run-pre", "aria-labelledby": "run-pre-title"});
  const pfHead = h("div", {class: "card-head"}, h("h2", {class: "t-title-s", id: "run-pre-title"}, "Before you start"));
  pre.append(pfHead);
  const pfKey = `${S.path || ""}|${S.fingerprint || ""}`;
  if (!S.path) {
    pre.append(h("div", {class: "alert info"}, icon("info"), h("div", {}, h("b", {}, "Not saved yet"), "The check runs on the saved experiment. Save it to check it; Start session saves it first.",
      h("div", {class: "actions"}, h("button", {type: "button", class: "btn sm", onclick: async () => { if (await save()) renderRunPage(); }}, icon("save"), "Save")))));
  } else {
    if (RUN.pfKey !== pfKey || !RUN.pf) {
      RUN.pfKey = pfKey; RUN.verdict = null; RUN.anyway = false; RUN.mustFix = [];
      RUN.pf = typeof preflightBox === "function" ? preflightBox((v, r) => { RUN.verdict = v; RUN.mustFix = r?.must_fix || []; if (S.ws === "run" && runPhase() === "before") renderRunPage(); }) : h("div");
    }
    pfHead.append(h("button", {type: "button", class: "btn sm ghost", "data-fkey": "run:recheck", onclick: () => { RUN.pfKey = ""; renderRunPage(); }}, icon("refresh"), "Check again"));
    if (S.dirty) pre.append(h("p", {class: "t-caption run-note"}, "This checks the saved version. Start session saves your changes first."));
    pre.append(RUN.pf);
  }
  const code = runUnreviewedCode();
  if (code.length) pre.append(h("div", {class: "alert warning run-code"}, icon("warning"), h("div", {},
    h("b", {}, code.length === 1 ? "Code written by the assistant hasn't been reviewed" : `${code.length} pieces of code written by the assistant haven't been reviewed`),
    h("ul", {class: "plain"}, code.map((c) => h("li", {}, `“${c.routine}” › ${c.id} `,
      h("button", {type: "button", class: "btn sm ghost", onclick: () => EDGE.select({kind: "component", routine: c.routine, id: c.id}, {pulse: true})}, "Review it"),
      h("button", {type: "button", class: "btn sm ghost", onclick: () => { try { inspAssistantApi()?.markReviewed?.(c.routine, c.id); } catch { /* no assistant */ } RUN.pfKey = ""; setTimeout(renderRunPage, 300); }}, "I've read it")))),
    h("p", {class: "t-caption"}, "Read the code before running real participants: it runs with full access to this computer."))));
  pre.append(runToday());
  // the sticky footer: [Start anyway] [Start session]
  const nogo = RUN.verdict === "no-go";
  const busy = S.path && !RUN.verdict;
  const blocked = !!S.proposal;
  // a must-fix item (no sound device for an experiment with sounds) can't be started past with real participants;
  // a pilot with every device simulated still can, and Test runs and Try it never need it
  const must = nogo && (RUN.mustFix || []).length > 0 && !F.simulate;
  const start = h("button", {type: "button", class: "btn primary lg run-start", "data-fkey": "run:start", "aria-busy": RUN.starting ? "true" : null,
    disabled: blocked || must || (nogo && !RUN.anyway) || RUN.starting ? "" : null, onclick: () => runStartSession()},
  RUN.starting ? h("span", {class: "spin"}) : icon("run"), RUN.starting ? "Starting…" : !S.path || S.dirty ? "Save and start" : busy ? "Start session" : "Start session");
  const anyway = nogo && !RUN.anyway && !blocked && !must ? h("button", {type: "button", class: "linkbtn run-anyway", onclick: () => { RUN.anyway = true; renderRunPage(); }}, "Start anyway (not recommended)") : null;
  const foot = h("footer", {class: "run-foot"},
    h("p", {class: "t-small t-2" + (must ? " run-mustfix" : "")}, blocked ? "Apply or discard the assistant's changes first."
      : must ? `Fix this first: ${RUN.mustFix[0]}. Then press Check again.` : `The experiment opens in its own window. Data is saved to ${runDataDir()} as it runs.`),
    h("span", {class: "grow"}), anyway, start);
  return h("div", {class: "run-page"}, runHead("Run with a participant", helpLink("BUILDER_GUIDE", "", "running a session")),
    h("div", {class: "run-grid"}, sess, pre), sdOn() ? studyDayCard() : "", foot);
}
function inspAssistantApi() { return !EDGE.feature("assistant") ? null : window.Assistant || (typeof Assistant !== "undefined" ? Assistant : null); }
function runUnreviewedCode() {
  try { const A = inspAssistantApi(); return (A && typeof A.unreviewedCode === "function" ? A.unreviewedCode(S.exp) : []) || []; } catch { return []; }
}
function runUsedRange(used) {
  const nums = used.filter((u) => /^\d+$/.test(u)).sort((a, b) => +a - +b);
  const others = used.filter((u) => !/^\d+$/.test(u));
  const parts = [];
  if (nums.length) {
    const contiguous = nums.every((n, i) => i === 0 || +n === +nums[i - 1] + 1);
    parts.push(contiguous && nums.length > 2 ? `${nums[0]}–${nums[nums.length - 1]}` : nums.slice(0, 5).join(", ") + (nums.length > 5 ? ", …" : ""));
  }
  if (others.length) parts.push(others.slice(0, 3).join(", ") + (others.length > 3 ? ", …" : ""));
  return parts.join(", ");
}
/* Today's sessions of this experiment: "005 done 09:02 · 006 stopped early 09:40". */
function runToday() {
  const box = h("div", {class: "run-today"});
  const key = `${S.path}|${S.files?.length || 0}|${S.run?.id || ""}`;
  const draw = () => {
    const today = new Date().toDateString();
    const mine = (RUN.today || []).filter((s) => !s.dry_run && (typeof sessionBelongs === "function" ? sessionBelongs(s) : true) && s.started && new Date(s.started).toDateString() === today);
    box.replaceChildren(h("h3", {class: "t-small run-sub"}, "Today"),
      mine.length ? h("ul", {class: "run-today-list"}, mine.slice(0, 8).map((s) => h("li", {},
        icon(s.aborted ? "warning" : s.errors ? "error" : "success", s.aborted ? "c-warn" : s.errors ? "c-bad" : "c-ok"),
        h("b", {}, String(s.participant ?? "?")), ` session ${s.session ?? 1} · ${clock(s.started)}`, s.aborted ? " · stopped early (data kept)" : s.errors ? ` · ${countWord(s.errors, "problem")} in the report` : "")))
        : h("p", {class: "t-caption"}, "No sessions yet today."),
      h("button", {type: "button", class: "btn sm ghost", onclick: () => { if (typeof D !== "undefined") { D.filter = "participants"; D.sel = null; } EDGE.go("data"); }}, "All sessions in Data", icon("chev-right")));
  };
  if (RUN.todayKey !== key) {
    RUN.todayKey = key;
    api("/api/sessions").then((r) => { RUN.today = r.sessions || []; draw(); }).catch(() => { RUN.today = []; draw(); });
  }
  draw();
  return box;
}
async function runStartSession() {
  if (S.proposal) return toast("Apply or discard the assistant's changes first");
  const F = RUN.form;
  if (!F.pid.trim()) { toast("Type a participant ID first."); $("#run-pid")?.focus(); return; }
  S.strict = true;
  try { if (typeof validate === "function") await validate(); } catch { /* the last check stands */ }   // fresh, e.g. right after Undo
  if (typeof renderIssues === "function") renderIssues();
  const errors = (S.issues || []).filter((i) => i.level === "error");
  if (errors.length && !RUN.anyway) {      // refuse before saving: a version that can't run is not written over the file
    if (typeof openProblems === "function") openProblems({reason: `Can't start yet: ${countWord(errors.length, "thing")} to fix.`});
    return;
  }
  if (!S.path || S.dirty) { if (!(await save())) return; }
  RUN.starting = true; renderRunPage();
  try { await startRun(F.pid.trim(), F.ses.trim() || "1", !!F.simulate, F.fullscreen, F.extra); }
  finally { RUN.starting = false; if (S.ws === "run") renderRunPage(); }
}
/* Start a real session (the experiment opens in its own window) and show the live monitor. */
async function startRun(participant, session, simulate, fullscreen, extra = {}) {
  if (!participant) { toast("Type a participant ID first."); return; }
  let run_id;
  try { ({run_id} = await api("/api/run", {path: S.path, participant: {...extra, participant, session: session || "1"}, simulate: !!simulate, fullscreen: fullscreen !== false})); }
  catch (e) { toast(`The session couldn't start: ${e.message}`, {tone: "danger", ms: 8000}); return; }
  S.run = {id: run_id, path: S.path, participant, session: session || "1", startedAt: Date.now(), running: true, simulate: !!simulate};
  RUN.status = null; RUN.mon = null; RUN.key = "";
  ui.announce(`Recording participant ${participant}, session ${session || 1}.`, {assertive: true});
  EDGE.emit("run", S.run);
  if (S.ws !== "run") EDGE.go("run"); else renderRunPage();
}

/* ---------------- during the session: the live monitor on the page */
function runLiveView() {
  const r = S.run;
  RUN.mon = typeof monitorView === "function" ? monitorView() : {el: h("div"), update: () => {}};
  const stop = h("button", {type: "button", class: "btn danger run-stopbtn", "data-fkey": "run:stop", onclick: () => runStopSession()}, icon("stop"), "Stop session");
  const head = h("div", {class: "run-livehead", role: "status"},
    h("span", {class: "rec-dot", "aria-hidden": "true"}), h("b", {}, `Recording participant ${r.participant}, session ${r.session ?? 1}`),
    h("span", {class: "run-clock t-2", id: "run-clock"}, ""), h("span", {class: "grow"}), stop);
  const stLine = h("p", {class: "t-small t-2 run-stline", id: "run-stline"}, r.recovered ? "Found the session again after the page reloaded." : "Starting: opening the window and connecting devices…");
  const log = h("pre", {class: "run-log mono", id: "run-log"});
  const cams = h("div", {class: "run-cams", id: "run-cams", hidden: ""});
  return h("div", {class: "run-live"}, runHead("Run with a participant"), h("section", {class: "card pad run-livecard"}, head, stLine, cams,
    sdOn() ? consoleLivePanel() : "", RUN.mon.el,      // console.js: pause, quality, notes
    h("details", {class: "run-logbox"}, h("summary", {}, "Log"), log)),
  h("p", {class: "t-caption run-note"}, "You can keep working: the recording pill on the Run tab brings you back here. Saved changes apply to the next participant."));
}
function runPoll() {
  if (RUN.poll || !S.run?.id) return;
  const tick = async () => {
    RUN.poll = null;
    const run = S.run;
    if (!run?.id) return;
    let st;
    try { st = await api(`/api/run_status?id=${encodeURIComponent(run.id)}`); }
    catch (e) {
      if (/unknown run/i.test(e.message)) { S.run = null; EDGE.emit("run", null); if (S.ws === "run") renderRunPage(); return; }
      if (S.ws === "run") RUN.poll = setTimeout(tick, 1500);
      return;
    }
    RUN.status = st;
    if (S.run !== run) return;
    runLiveUpdate(st);
    if (!st.running) {
      if (S.run.running) {
        S.run.running = false; S.run.returncode = st.returncode; S.run.endedAt = Date.now();
        ui.announce(`The session of participant ${S.run.participant} ended.`, {assertive: true});
        EDGE.emit("run", S.run);
        if (typeof refreshFiles === "function") refreshFiles().then(() => { if (typeof renderBadges === "function") renderBadges(); });
      }
      RUN.todayKey = "";
      if (S.ws === "run") renderRunPage();
      return;
    }
    if (S.ws === "run") RUN.poll = setTimeout(tick, 800);
  };
  RUN.poll = setTimeout(tick, 0);
}
/* Cameras of the running session: a small picture every 2 s (preview: true), frames per second and dropped frames. */
function runCamerasUpdate(st) {
  const box = $("#run-cams"), cams = st.monitor?.camera || {};
  if (!box || !S.run?.id) return;
  const ids = Object.keys(cams);
  box.hidden = !ids.length;
  for (const id of ids) {
    const c = cams[id];
    let fig = box.querySelector(`[data-cam="${CSS.escape(id)}"]`);
    if (!fig) {
      fig = h("figure", {class: "run-cam", "data-cam": id}, h("img", {alt: `What the camera “${id}” films`, width: "160"}), h("figcaption", {class: "t-caption"}));
      box.append(fig);
    }
    const key = `${c.frames}`;
    const img = fig.querySelector("img");
    if (img.dataset.key !== key) { img.dataset.key = key; img.src = `/api/run_camera?id=${encodeURIComponent(S.run.id)}&device=${encodeURIComponent(id)}&n=${key}`; }
    fig.querySelector("figcaption").textContent = `${id}: ${c.fps_measured ? c.fps_measured + " frames/s" : "starting"} · ${c.dropped || 0} dropped · video, personal data`;
  }
}
function runLiveUpdate(st) {
  RUN.mon?.update(st);
  runCamerasUpdate(st);
  if (typeof consoleLiveUpdate === "function") consoleLiveUpdate(st);
  const log = $("#run-log"); if (log) log.textContent = (st.output || []).slice(-40).join("\n");
  const line = $("#run-stline");
  if (line) line.textContent = st.stopping ? "Stopping: saving the data…" : st.running ? (st.monitor?.start ? "The experiment window is open." : "Starting: opening the window and connecting devices…") : "";
  const clk = $("#run-clock");
  if (clk && S.run) {
    const t0 = S.run.startedAt || Date.now(), s = Math.max(0, (Date.now() - t0) / 1000);
    const M = st.monitor || {}, exp = M.start?.expected_trials, n = (M.end || M.last || {}).trials ?? (M.last ? M.last.n : 0) ?? 0;
    const el = (M.end || M.devices || M.last || {}).elapsed || s;
    const left = exp && n > 1 && n < exp ? ` · about ${runMmss(el / n * (exp - n))} left` : "";
    clk.textContent = `${runMmss(el)} elapsed${left}`;
  }
}
const runMmss = (s) => `${Math.floor(s / 60)}:${String(Math.round(s % 60) % 60).padStart(2, "0")}`;
async function runStopSession() {
  if (!S.run?.running) return;
  if (sdOn()) return studyStop();       // console.js: stop with a reason
  const ok = await ui.confirm({title: "Stop this session?", message: "Everything recorded so far is kept.", ok: "Stop session", cancel: "Keep running", danger: true});
  if (!ok || !S.run?.running) return;
  const b = document.querySelector(".run-stopbtn");
  if (b) { b.disabled = true; b.replaceChildren(h("span", {class: "spin"}), "Stopping…"); }
  try { await api(`/api/run_stop?id=${encodeURIComponent(S.run.id)}`, {}); } catch (e) { toast(`Couldn't stop it: ${e.message}`, {tone: "danger"}); }
}

/* ---------------- after the session */
function runAfterView() {
  const r = S.run, st = RUN.status || {};
  const out = st.output || [];
  const saved = out.find((l) => l.startsWith("Saved to "));
  const why = out.find((l) => l.startsWith("EDGE could not run"));
  const crash = st.monitor?.end?.crash;
  const stopped = !crash && (st.monitor?.end?.aborted || st.returncode === 1);
  const trials = st.monitor?.end?.trials ?? st.monitor?.last?.n;
  const secs = r.endedAt && r.startedAt ? Math.max(1, Math.round((r.endedAt - r.startedAt) / 1000)) : null;
  const facts = [`participant ${r.participant}`, secs ? (secs < 90 ? `${secs} s` : `${Math.round(secs / 60)} min`) : null, trials != null ? countWord(trials, "trial") : null,
    saved ? runShortPath(saved.replace(/^Saved to /, "")) : null].filter(Boolean).join(" · ");
  // it never started (no window, a device missing…): nothing was recorded, so no data to see and the same participant next time
  const neverStarted = !saved && !(trials > 0) && (!!why || crash?.phase === "setup");
  if (neverStarted) return runNotStartedView(why, crash, out);
  let banner;
  if (why) banner = h("div", {class: "alert danger"}, icon("error"), h("div", {}, h("b", {}, "The session couldn't start"), cap(builderWords(why.replace("EDGE could not run the experiment: ", "")))));
  else if (st.returncode === 0 && !stopped) banner = h("div", {class: "alert success"}, icon("success"), h("div", {}, h("b", {}, "Session saved"), facts));
  else if (stopped) banner = h("div", {class: "alert warning"}, icon("warning"), h("div", {}, h("b", {}, "Stopped early; the data so far is saved"), facts));
  else if (st.returncode !== undefined && st.returncode !== null) banner = h("div", {class: "alert danger"}, icon("error"), h("div", {}, h("b", {}, `The session ended with a problem (code ${st.returncode})`), facts));
  else banner = h("div", {class: "alert info"}, icon("info"), h("div", {}, h("b", {}, "The session ended"), facts));
  const checks = (st.monitor?.end?.measures || st.monitor?.end?.checks || []);
  const next = RUN.info?.suggestion && RUN.info.suggestion !== String(r.participant) ? RUN.info.suggestion : (/^\d+$/.test(String(r.participant)) ? String(+r.participant + 1).padStart(String(r.participant).length, "0") : "");
  const card = h("section", {class: "card pad run-after"}, banner,
    crash && typeof crashBox === "function" ? crashBox(crash) : null,
    Array.isArray(checks) && checks.length ? h("div", {class: "run-checks t-small"}, h("span", {}, "Measures vs expected:"),
      checks.map((c) => h("span", {class: "chip " + (c.ok === false ? "warning" : "success"), "data-tip": c.ok === false ? (c.notes || []).join("; ") : `${c.label || c.id}: as expected`},
        icon(c.ok === false ? "warning" : "check"), c.label || c.id,
        h("span", {class: "sr-only"}, c.ok === false ? `: ${(c.notes || []).join("; ")}` : ": as expected")))) : null,
    h("div", {class: "run-afterbtns"},
      h("button", {type: "button", class: "btn primary", "data-fkey": "run:data", onclick: () => { if (typeof D !== "undefined") { D.filter = "participants"; D.sel = null; D.pick = saved ? saved.replace(/^Saved to /, "").replace(/\\/g, "/").split("/").filter(Boolean).pop() : null; } runClear(); EDGE.go("data"); }}, icon("results"), "See the data"),
      h("button", {type: "button", class: "btn", "data-fkey": "run:next", onclick: () => { runClear(); RUN.form = null; renderRunPage(); }}, `Next participant${next ? ` (${next})` : ""}`),
      h("button", {type: "button", class: "btn ghost", onclick: () => { runClear(); EDGE.go("build"); }}, "Back to Build")),
    out.length ? h("details", {class: "run-logbox", open: why ? "" : null}, h("summary", {}, "Log"), h("pre", {class: "run-log mono"}, out.slice(-60).join("\n"))) : null);
  const extra = sdOn() ? [h("div", {class: "sd-after"}, notesPanel({run: r.id})), studyDayCard()] : [];
  return h("div", {class: "run-page"}, runHead("Run with a participant"), card, ...extra);
}
/* A session that failed before anything was recorded: one message in plain words, Try again with the same participant. */
function runNotStartedView(why, crash, out) {
  const raw = crash ? `${crash.type}: ${crash.message}` : String(why || "").replace("EDGE could not run the experiment: ", "");
  const text = runStartWords(raw, crash);
  const card = h("section", {class: "card pad run-after"},
    h("div", {class: "alert danger", role: "alert"}, icon("error"), h("div", {}, h("b", {}, "The session couldn't start"), h("p", {}, text),
      h("p", {class: "t-small t-2"}, "Nothing was recorded, so the next try uses the same participant."),
      S.mode === "expert" ? h("details", {}, h("summary", {}, "Details"), h("pre", {class: "mono errtext"}, builderWords(raw))) : null)),
    h("div", {class: "run-afterbtns"},
      h("button", {type: "button", class: "btn primary", "data-fkey": "run:again", onclick: () => { runClear(); renderRunPage(); }}, icon("refresh"), "Try again"),
      h("button", {type: "button", class: "btn", onclick: () => (typeof supportBundle === "function" ? supportBundle() : null)}, icon("package"), "Make a support bundle"),
      h("button", {type: "button", class: "btn ghost", onclick: () => { runClear(); EDGE.go("build"); }}, "Back to Build")),
    S.mode === "expert" && out.length ? h("details", {class: "run-logbox"}, h("summary", {}, "Log"), h("pre", {class: "run-log mono"}, out.slice(-60).join("\n"))) : null);
  return h("div", {class: "run-page"}, runHead("Run with a participant"), card);
}
/* Why a session (or a device) couldn't start, as a sentence (§4.1 #6): the raw text only in Expert mode. */
function runStartWords(raw, crash) {
  const t = String(raw || "");
  if (/NoSuchDisplay|cannot connect to "?None|no screen is available|xlib|\bDISPLAY\b/i.test(t))
    return "No screen is available to open the experiment window on (for example over a remote connection). Run it on the computer with the monitor, or check it here with Test run or Try it.";
  if (/Gazepoint|tobii|eye ?tracker/i.test(t) && /refused|cannot reach|not found|no .*found|timed? ?out/i.test(t))
    return "The eye tracker isn't answering. Is its software running (for example Gazepoint Control) and the tracker connected?";
  if (/serial|ttyS|ttyUSB|COM\d/i.test(t))
    return "The trigger box (serial port) can't be opened. Is it plugged in, and is the port in Devices the right one?";
  if (/permission/i.test(t)) return "EDGE isn't allowed to open something it needs (a file or a device). " + cap(builderWords(t.replace(/^\w+Error:\s*/, "")));
  const hint = crash?.hint && !/edge validate|support-bundle/.test(crash.hint) ? " " + cap(builderWords(crash.hint)) : "";
  return cap(builderWords(t.replace(/^\w+(Error|Exception):\s*/, ""))) + hint;
}
/* "/home/…/stroop/data/007_1_…" -> "stroop/data/007_1_…" (the folder next to the experiment, as people know it). */
function runShortPath(p) {
  const path = String(p || "").replace(/\\/g, "/");
  const dir = (S.run?.path || S.path || "").split("/").slice(0, -1).join("/");
  const i = dir ? path.lastIndexOf("/" + dir + "/") : -1;
  return i >= 0 ? path.slice(i + 1) : path.split("/").filter(Boolean).slice(-3).join("/");
}
function runClear() { S.run = null; RUN.status = null; RUN.mon = null; RUN.key = ""; RUN.pfKey = ""; EDGE.emit("run", null); }
function runOtherView() {
  const r = S.run;
  const name = (r.path || "").split("/").pop().replace(/\.(ya?ml|json)$/i, "");
  return h("div", {class: "run-page"}, runHead("Run with a participant"),
    h("div", {class: "alert info"}, icon("run"), h("div", {}, h("b", {}, `A session of “${name}” is recording`), `Participant ${r.participant}. Start the next one when it has ended.`,
      h("div", {class: "actions"}, h("button", {type: "button", class: "btn sm", onclick: () => (typeof openRunningSession === "function" ? openRunningSession() : null)}, "Open it")))));
}
/* While the Run page is open, keep polling a running session (after a reload, P1 restores S.run from /api/runs). */
EDGE.on("workspace", ({ws}) => { if (ws === "run" && S.run?.running) runPoll(); });
EDGE.on("doc:loaded", () => { RUN.form = null; RUN.pf = null; RUN.pfKey = ""; RUN.rec = null; RUN.recKey = ""; RUN.todayKey = ""; });
EDGE.on("doc:saved", () => { if (S.ws === "run") renderRunPage(); });

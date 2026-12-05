"use strict";

const get = (id) => document.getElementById(id);
const player = get("player");
const watched = new Set();
const editDurationMs = 12000;
// Browser media clocks and event timestamps can round at slightly different boundaries.
const timingToleranceMs = 250;
let playbackMs = {left: 0, right: 0};
let attempt;
const finishedBreaks = new Set();
let study;
let playingBoth = false;
let sending = false;
let poll;

function validPlaybackMs(value) {
  return value && ["left", "right"].every(side =>
    Number.isSafeInteger(value[side]) && value[side] >= editDurationMs - timingToleranceMs);
}

function message(text) {
  get("error").textContent = text || "";
  get("error").hidden = !text;
}

function setButtons() {
  const ready = watched.size === 2 && !sending;
  get("choice-a").disabled = !ready;
  get("choice-b").disabled = !ready;
  get("report-issue").disabled = sending;
  get("pilot-form").querySelector("button").disabled = sending;
}

function showStatus(title, detail, continuation) {
  get("status-title").textContent = title;
  get("status-detail").textContent = detail;
  get("status").hidden = false;
  const resume = get("resume");
  resume.hidden = !continuation;
  resume.onclick = continuation || null;
}

function display(next) {
  clearTimeout(poll);
  study = next;
  watched.clear();
  attempt = undefined;
  playbackMs = {left: 0, right: 0};
  playingBoth = false;
  player.pause();
  player.removeAttribute("src");
  player.load();
  get("status").hidden = true;
  get("trial").hidden = true;
  get("feedback").hidden = true;
  if (next.stage === "pilot_feedback") {
    get("feedback").hidden = false;
    return;
  }
  if (next.stage !== "trial") {
    let text = next.detail;
    if (next.ready_at) {
      const time = new Date(next.ready_at * 1000).toLocaleTimeString([], {hour: "numeric", minute: "2-digit"});
      text += " The repeat session opens at " + time + ".";
    }
    showStatus(next.title, text);
    if (next.stage === "waiting") poll = setTimeout(refresh, 12000);
    return;
  }
  const key = next.design + ":" + next.done;
  if (next.phase === "main" && next.done && next.done % next.block_size === 0 && !finishedBreaks.has(key)) {
    showStatus("Time for a break", next.done + " of " + next.total + " choices saved.", () => {
      finishedBreaks.add(key);
      showTrial(next);
    });
    return;
  }
  showTrial(next);
}

function showTrial(next) {
  const phaseName = {pilot: "Pilot", main: "Main study", repeats: "Repeats"}[next.phase];
  get("status").hidden = true;
  get("trial").hidden = false;
  get("progress-label").textContent = phaseName + " · " + next.done + " of " + next.total + " saved";
  get("progress").max = next.total;
  get("progress").value = next.done;
  get("playing").textContent = "";
  get("hint").textContent = next.trial.previous_issue
    ? "This pair was previously flagged. Try playback again."
    : "Watch both edits before choosing.";
  get("confidence").checked = false;
  get("issue-detail").value = "";
  get("issues").open = false;
  get("replay-a").hidden = true;
  get("replay-b").hidden = true;
  get("pause-edit").hidden = true;
  setButtons();
}

async function refresh() {
  try {
    const response = await fetch("/api/state", {cache: "no-store"});
    if (!response.ok) throw new Error("The study could not load. Retrying.");
    message("");
    display(await response.json());
  } catch (err) {
    message(err.message);
    poll = setTimeout(refresh, 4000);
  }
}

function stopClock() {
  if (!attempt || attempt.started === null) return;
  const elapsed = performance.now() - attempt.started;
  playbackMs[attempt.side] += elapsed;
  attempt.elapsed += elapsed;
  attempt.started = null;
}

async function resumeEdit() {
  const current = attempt;
  try {
    await player.play();
  } catch (err) {
    if (current !== attempt) return;
    if (err.name === "NotAllowedError") {
      get("pause-edit").textContent = "Resume";
      get("hint").textContent = "Press Resume to play this edit.";
    } else if (err.name !== "AbortError") {
      get("hint").textContent = "This edit could not play. Try again or report a playback problem.";
    }
  }
}

function playEdit(which) {
  if (!study?.trial) return;
  stopClock();
  attempt = {side: which, started: null, elapsed: 0, valid: true};
  const name = which === "left" ? "A" : "B";
  player.src = study.trial[which];
  player.defaultPlaybackRate = 1;
  player.playbackRate = 1;
  get("playing").textContent = "Edit " + name;
  player.setAttribute("aria-label", "Edit " + name);
  get("pause-edit").hidden = false;
  get("pause-edit").textContent = "Pause";
  resumeEdit();
}

get("play-both").addEventListener("click", () => { playingBoth = true; playEdit("left"); });
get("replay-a").addEventListener("click", () => { playingBoth = false; playEdit("left"); });
get("replay-b").addEventListener("click", () => { playingBoth = false; playEdit("right"); });
get("pause-edit").addEventListener("click", () => {
  if (player.paused) resumeEdit();
  else player.pause();
});
player.addEventListener("playing", () => {
  if (!attempt || player.paused) return;
  if (attempt.started === null) attempt.started = performance.now();
  get("pause-edit").textContent = "Pause";
});
player.addEventListener("pause", () => {
  if (player.paused) {
    stopClock();
    get("pause-edit").textContent = "Resume";
  }
});
player.addEventListener("waiting", stopClock);
player.addEventListener("seeking", () => { if (attempt) attempt.valid = false; });
player.addEventListener("ratechange", () => {
  if (player.playbackRate !== 1) {
    if (attempt) attempt.valid = false;
    player.playbackRate = 1;
  }
});
player.addEventListener("ended", () => {
  if (!attempt || !player.ended) return;
  stopClock();
  const {side, valid, elapsed} = attempt;
  attempt = undefined;
  get("pause-edit").hidden = true;
  const replay = get(side === "left" ? "replay-a" : "replay-b");
  replay.hidden = false;
  const ranges = player.played;
  const complete = ranges.length === 1 && ranges.start(0) <= 0.05 &&
    ranges.end(0) >= player.duration - 0.05 && Math.abs(player.duration - editDurationMs / 1000) <= 0.05;
  if (!valid || !complete || elapsed < editDurationMs - timingToleranceMs) {
    playingBoth = false;
    get("hint").textContent = "Play both edits at normal speed from start to finish. Use Play both edits to try again.";
    setButtons();
    return;
  }
  watched.add(side);
  if (side === "left" && playingBoth) {
    playEdit("right");
    return;
  }
  playingBoth = false;
  if (watched.size === 2) get("hint").textContent = "Both edits played. Choose the one you prefer.";
  setButtons();
});

async function save(path, payload) {
  if (sending) return;
  sending = true;
  setButtons();
  message("");
  try {
    const response = await fetch(path, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload),
    });
    const next = await response.json();
    if (!response.ok) throw new Error(next.error || "The response could not be saved.");
    display(next);
  } catch (err) {
    message(err.message);
  } finally {
    sending = false;
    setButtons();
  }
}

function choice(which) {
  if (watched.size !== 2) return;
  const elapsed = {...playbackMs};
  if (attempt && attempt.started !== null) elapsed[attempt.side] += performance.now() - attempt.started;
  save("/api/choice", {design: study.design, trial_id: study.trial.id, side: which, watched: true,
    playback_ms: {left: Math.round(elapsed.left), right: Math.round(elapsed.right)},
    low_confidence: get("confidence").checked});
}

get("choice-a").addEventListener("click", () => choice("left"));
get("choice-b").addEventListener("click", () => choice("right"));
get("report-issue").addEventListener("click", () => {
  save("/api/issue", {design: study.design, trial_id: study.trial.id, detail: get("issue-detail").value});
});
get("pilot-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const checks = Object.fromEntries([...event.target.querySelectorAll("input")].map(item => [item.name, item.checked]));
  save("/api/pilot-feedback", {design: study.design, checks, note: get("pilot-note").value});
});

refresh();

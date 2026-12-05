"use strict";

(() => {
  const pilot = JSON.parse(document.getElementById("offline-pilot").textContent);
  const key = "cs329h-pilot-" + pilot.design;
  const byId = Object.fromEntries(pilot.trials.map(row => [row.id, row]));
  const empty = () => ({design: pilot.design, choices: [], issues: [], feedback: null});
  let record = empty();
  try {
    const saved = JSON.parse(localStorage.getItem(key));
    if (saved && saved.design === pilot.design && Array.isArray(saved.choices) && Array.isArray(saved.issues)) {
      record = saved;
    }
  } catch {}
  const video = new Map();
  const download = document.getElementById("download-pilot");

  function clipUrl(key) {
    if (video.has(key)) return video.get(key);
    const encoded = document.getElementById(key).textContent;
    const decoded = atob(encoded);
    const data = new Uint8Array(decoded.length);
    for (let index = 0; index < decoded.length; index++) data[index] = decoded.charCodeAt(index);
    const url = URL.createObjectURL(new Blob([data], {type: "video/mp4"}));
    video.set(key, url);
    return url;
  }

  function current() {
    const answered = new Set(record.choices.map(row => row.id));
    const counts = new Map();
    for (const issue of record.issues) counts.set(issue.id, (counts.get(issue.id) || 0) + 1);
    return pilot.trials.filter(row => !answered.has(row.id))
      .sort((a, b) => (counts.get(a.id) || 0) - (counts.get(b.id) || 0))[0];
  }

  function state() {
    download.hidden = !record.feedback;
    if (record.feedback) {
      return {stage: "finished", title: "Pilot complete",
        detail: "Download your pilot responses and keep the JSON file."};
    }
    const trial = current();
    if (!trial) return {stage: "pilot_feedback", design: pilot.design};
    return {stage: "trial", phase: "pilot", design: pilot.design, done: record.choices.length,
      total: pilot.trials.length, block_size: pilot.trials.length,
      trial: {id: trial.id, left: clipUrl(trial.left), right: clipUrl(trial.right),
        previous_issue: record.issues.some(row => row.id === trial.id)}};
  }

  function save(route, body) {
    if (body.design !== pilot.design || record.feedback) throw Error("This response is no longer current.");
    if (route === "/api/pilot-feedback") {
      if (current()) throw Error("Finish the comparisons before saving feedback.");
      record.feedback = {checks: body.checks, note: body.note, recorded_at: new Date().toISOString()};
      return;
    }
    const trial = current();
    if (!trial || !byId[body.trial_id] || body.trial_id !== trial.id) {
      throw Error("The study has moved to another trial. Reopen the page to continue.");
    }
    const base = {id: trial.id, recorded_at: new Date().toISOString()};
    if (route === "/api/choice" && body.watched === true && validPlaybackMs(body.playback_ms)
        && ["left", "right"].includes(body.side) && typeof body.low_confidence === "boolean") {
      record.choices.push({...base, side: body.side, low_confidence: body.low_confidence, playback_ms: body.playback_ms});
    } else if (route === "/api/issue") {
      record.issues.push({...base, detail: body.detail || "Playback problem"});
    } else {
      throw Error("Play both edits before making a choice.");
    }
  }

  window.pilotRequest = async function (route, options) {
    try {
      if (route !== "/api/state") {
        save(route, JSON.parse(options.body));
        try { localStorage.setItem(key, JSON.stringify(record)); } catch {}
      }
      return {ok: true, json: async () => state()};
    } catch (err) {
      return {ok: false, json: async () => ({error: err.message})};
    }
  };

  download.addEventListener("click", () => {
    const file = new Blob([JSON.stringify(record, null, 2) + "\n"], {type: "application/json"});
    const url = URL.createObjectURL(file);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = "cs329h-pilot-responses.json";
    document.body.append(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
})();

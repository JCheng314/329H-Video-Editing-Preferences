"use strict";

(() => {
  const design = JSON.parse(document.getElementById("offline-study").textContent);
  const storageKey = "cs329h-main-" + design.id;
  const firstIds = new Set(design.first.map(row => row.id));
  const trialIds = new Set([...firstIds, ...design.repeats.map(row => row.id)]);
  const choices = new Map();
  const issues = [];
  const assets = new Map();
  const picker = document.getElementById("source-folder");
  const download = document.getElementById("download-main");
  const restore = document.getElementById("restore-main");
  const storageNote = document.getElementById("storage-note");
  const video = document.getElementById("player");
  let activeUrls = [];
  try {
    const stored = JSON.parse(localStorage.getItem(storageKey));
    if (stored?.design === design.id) {
      for (const row of stored.choices) choices.set(row.id, row);
      issues.push(...stored.issues);
    }
  } catch {
    storageNote.hidden = false;
  }

  function snapshot() {
    return {design: design.id, choices: [...choices.values()], issues};
  }

  function save() {
    try {
      localStorage.setItem(storageKey, JSON.stringify(snapshot()));
    } catch {
      storageNote.hidden = false;
    }
  }

  function mergeBackup(data) {
    if (data?.design !== design.id || !Array.isArray(data.choices) || !Array.isArray(data.issues))
      throw Error("This response file belongs to another study or is unreadable.");
    const next = new Map(choices);
    const seen = new Set();
    for (const row of data.choices) {
      if (!trialIds.has(row.id) || seen.has(row.id) || !["left", "right"].includes(row.side)
          || typeof row.low_confidence !== "boolean" || !Number.isFinite(Date.parse(row.recorded_at))
          || ("playback_ms" in row && !validPlaybackMs(row.playback_ms)))
        throw Error("The response file contains an invalid or duplicated choice.");
      seen.add(row.id);
      const prior = next.get(row.id);
      if (prior && (prior.side !== row.side || prior.low_confidence !== row.low_confidence
          || (row.playback_ms && (Date.parse(row.recorded_at) !== Date.parse(prior.recorded_at)
              || (prior.playback_ms && ["left", "right"].some(side => prior.playback_ms[side] !== row.playback_ms[side]))))))
        throw Error("A choice in the backup conflicts with a choice saved in this browser.");
      if (!prior || (!prior.playback_ms && row.playback_ms)) next.set(row.id, row);
    }
    const delayed = [...next.values()].filter(row => !firstIds.has(row.id));
    if (delayed.length) {
      if (design.first.some(row => !next.has(row.id))) throw Error("The backup's first pass is incomplete.");
      const last = Math.max(...design.first.map(row => Date.parse(next.get(row.id).recorded_at)));
      if (delayed.some(row => Date.parse(row.recorded_at) < last + design.delay * 1000))
        throw Error("A repeat in the backup predates the scheduled repeat session.");
    }
    const addIssues = data.issues.filter(row => {
      if (!trialIds.has(row.id) || typeof row.detail !== "string" || row.detail.length > 500
          || !Number.isFinite(Date.parse(row.recorded_at)))
        throw Error("The response file contains an invalid playback issue.");
      return !issues.some(old => old.id === row.id && old.recorded_at === row.recorded_at && old.detail === row.detail);
    });
    for (const [id, row] of next) choices.set(id, row);
    issues.push(...addIssues);
  }

  function syncBrowser() {
    let saved;
    try {
      saved = localStorage.getItem(storageKey);
    } catch {
      return;
    }
    if (saved) mergeBackup(JSON.parse(saved));
  }

  function schedule() {
    const first = design.first.filter(row => choices.has(row.id));
    if (first.length < design.first.length) return {trials: design.first, phase: "main"};
    const lastChoice = Math.max(...first.map(row => Date.parse(choices.get(row.id).recorded_at)));
    const readyAt = lastChoice + design.delay * 1000;
    return {trials: design.repeats, phase: "repeats", readyAt};
  }

  function pending(trials) {
    const counts = new Map();
    for (const row of issues) counts.set(row.id, (counts.get(row.id) || 0) + 1);
    return trials.filter(row => !choices.has(row.id))
      .sort((a, b) => (counts.get(a.id) || 0) - (counts.get(b.id) || 0))[0];
  }

  function clip(path) {
    const file = assets.get(path);
    if (!file) return encodeURI(path);
    const url = URL.createObjectURL(file);
    activeUrls.push(url);
    return url;
  }

  function state() {
    const {trials, phase, readyAt} = schedule();
    download.disabled = !choices.size;
    for (const url of activeUrls) URL.revokeObjectURL(url);
    activeUrls = [];
    if (readyAt > Date.now()) {
      return {stage: "waiting", title: "First pass complete",
        detail: "Download your responses. Return to this page for the 12 repeats.",
        ready_at: readyAt / 1000};
    }
    const row = pending(trials);
    if (!row) return {stage: "finished", title: "All 156 choices saved",
      detail: "Download your responses and keep the JSON file."};
    return {stage: "trial", phase, done: trials.filter(trial => choices.has(trial.id)).length,
      total: trials.length, block_size: design.blockSize, design: design.id,
      trial: {id: row.id, left: clip(row.left), right: clip(row.right),
        previous_issue: issues.some(issue => issue.id === row.id)}};
  }

  window.offlineRequest = async function (route, options) {
    try {
      syncBrowser();
      if (route !== "/api/state") {
        const body = JSON.parse(options.body);
        const {trials, readyAt} = schedule();
        const row = pending(trials);
        if (readyAt > Date.now() || !row || body.design !== design.id || body.trial_id !== row.id)
          throw Error("This comparison is no longer active. Reload to resume.");
        const record = {id: row.id, recorded_at: new Date().toISOString()};
        if (route === "/api/choice" && body.watched === true && validPlaybackMs(body.playback_ms) && ["left", "right"].includes(body.side)
            && typeof body.low_confidence === "boolean") {
          choices.set(row.id, {...record, side: body.side, low_confidence: body.low_confidence,
            playback_ms: body.playback_ms});
        } else if (route === "/api/issue") {
          issues.push({...record, detail: body.detail || "Playback problem"});
        } else {
          throw Error("Play both edits before choosing.");
        }
        save();
      }
      const data = state();
      return {ok: true, json: async () => data};
    } catch (err) {
      return {ok: false, json: async () => ({error: err.message})};
    }
  };

  picker.addEventListener("change", () => {
    assets.clear();
    for (const file of picker.files) {
      const parts = file.webkitRelativePath.split("/");
      assets.set("rendered/" + parts.slice(1).join("/"), file);
    }
    refresh();
  });

  restore.addEventListener("change", async () => {
    const file = restore.files[0];
    if (!file) return;
    try {
      mergeBackup(JSON.parse(await file.text()));
      save();
      refresh();
    } catch (err) {
      message(err.message);
    } finally {
      restore.value = "";
    }
  });

  video.addEventListener("error", () => {
    document.getElementById("hint").textContent =
      "Video unavailable. Open this page in your regular browser or select the rendered folder above.";
  });

  download.addEventListener("click", () => {
    const file = new Blob([JSON.stringify(snapshot(), null, 2) + "\n"], {type: "application/json"});
    const url = URL.createObjectURL(file);
    const a = document.createElement("a");
    a.href = url;
    a.download = "cs329h-main-responses.json";
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
})();

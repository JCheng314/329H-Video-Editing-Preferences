"use strict";

// Run with Node's built-in test runner. Each fixture has its own browser storage and clock.
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function fixture(phase, saved = null) {
  const values = new Map();
  const nodes = new Map();
  const trials = [{id: "pair", left: "clip1", right: "clip2"}];
  const data = phase === "pilot" ? {design: "fixture", trials} :
    {id: "fixture", first: trials, repeats: [], delay: 0, blockSize: 1};
  const storageKey = "cs329h-" + phase + "-fixture";
  if (saved) values.set(storageKey, JSON.stringify(saved));
  function element(id) {
    if (!nodes.has(id)) {
      const events = new Map();
      nodes.set(id, {
        addEventListener(name, listener) { events.set(name, [...(events.get(name) || []), listener]); },
        emit(name) { for (const callback of events.get(name) || []) callback({target: this}); },
        querySelector() { return element(id + "-button"); },
        setAttribute() {}, removeAttribute() {},
      });
    }
    return nodes.get(id);
  }
  const video = element("player");
  let clock = 0;
  Object.assign(video, {
    duration: 12, played: {length: 1, start: () => 0, end: () => 12},
    play() { this.paused = false; this.ended = false; this.emit("playing"); return Promise.resolve(); },
    pause() { this.paused = true; this.emit("pause"); }, load() {},
  });
  const main = phase === "main";
  element(main ? "offline-study" : "offline-pilot").textContent = JSON.stringify(data);
  for (const id of ["clip1", "clip2"]) element(id).textContent = "YQ==";
  const localStorage = {getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value)};
  const context = vm.createContext({document: {getElementById: element}, window: {}, localStorage,
    performance: {now: () => clock}, Blob, URL, atob, setTimeout, clearTimeout});
  function source(name) { return readFileSync(join(__dirname, "web", name), "utf8"); }
  const route = main ? "offlineRequest" : "pilotRequest";
  vm.runInContext(source(phase + "-offline.js"), context);
  vm.runInContext(source("app.js").replaceAll("await fetch(", "await window." + route + "("), context);
  function end(ms) {
    clock += ms;
    video.pause();
    video.ended = true;
    video.emit("ended");
  }
  return {video, element, end, tick(ms) { clock += ms; },
    saved: () => JSON.parse(localStorage.getItem(storageKey)),
    request: (url, body) => context.window[route](url, body && {body: JSON.stringify(body)})};
}

for (const phase of ["main", "pilot"]) {
  test(phase + " requires two complete normal-speed edits and exports both timers", async () => {
    const f = fixture(phase);
    await new Promise(setImmediate);
    const button = id => f.element(id);
    const play = () => button("play-both").emit("click");
    const locked = () => assert.equal(button("choice-a").disabled, true);
    const rejectedFirst = () => {
      locked();
      assert.equal(button("playing").textContent, "Edit A");
    };
    locked();
    play();
    f.end(500);
    rejectedFirst();
    play();
    f.video.emit("seeking");
    f.end(12000);
    rejectedFirst();
    play();
    f.video.playbackRate = 2;
    f.video.emit("ratechange");
    assert.equal(f.video.playbackRate, 1);
    f.end(12000);
    rejectedFirst();
    play();
    f.video.played.length = 2;
    f.end(12000);
    rejectedFirst();
    f.video.played.length = 1;
    play();
    f.tick(5000);
    f.video.emit("waiting");
    f.tick(28000);
    f.video.emit("playing");
    f.end(7000);
    locked();
    assert.equal(button("playing").textContent, "Edit B");
    f.tick(1000);
    button("pause-edit").emit("click");
    f.tick(30000);
    button("pause-edit").emit("click");
    f.end(11000);
    assert.equal(button("choice-a").disabled, false);
    button("replay-b").emit("click");
    f.end(12000);
    button("choice-b").emit("click");
    await new Promise(setImmediate);
    const [choice] = f.saved().choices;
    assert.equal(choice.side, "right");
    assert.deepEqual(choice.playback_ms, {left: 48500, right: 24000});
  });
}

test("historical main backups resume without adding a playback measurement", async () => {
  const archive = {design: "fixture", choices: [{id: "pair", side: "right", low_confidence: false,
    recorded_at: "2000-01-01T12:00:00Z"}], issues: []};
  const f = fixture("main", archive);
  assert.equal((await (await f.request("/api/state")).json()).stage, "finished");
  assert.deepEqual(f.saved(), archive);
});

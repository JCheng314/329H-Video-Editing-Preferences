"""Run the single-participant labeling page on this computer."""

import argparse
import hashlib
import json
import re
import sqlite3
import threading
import webbrowser
from contextlib import closing
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import judgments
import protocol

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
READY_FILE = protocol.PROTOCOL_DIR / "main-ready.json"
PILOT_CHECKS = ("playback", "pacing", "color", "audio", "workload")
LOCK = threading.Lock()
CHUNK_SIZE = 256 * 1024


def main_release(design):
    """Read the media-release record and check that it names this frozen design."""
    release = protocol.read_json(READY_FILE)
    if release["design_id"] != design["design_id"]:
        raise ValueError("The media release record does not match the frozen study.")
    return release


def repeat_delay_seconds(design):
    """Return the effective repeat delay, including any recorded release amendment."""
    return main_release(design).get("repeat_delay_seconds", design["repeat_delay_seconds"])


def study_state():
    """Return the participant view, active design, and pending trials for the current phase."""
    pilot_path = protocol.PROTOCOL_DIR / "pilot.json"
    if not pilot_path.exists():
        return {"stage": "waiting", "title": "The pilot is being prepared", "detail": "This page will refresh when the clips are ready."}, None, []
    pilot = protocol.load_protocol("pilot")
    feedback = judgments.pilot_feedback(pilot["design_id"])
    if feedback is None:
        state, pending = trial_state(pilot, pilot["trials"], "pilot")
        if not pending:
            state = {"stage": "pilot_feedback", "design": pilot["design_id"]}
        return state, pilot, pending
    if not feedback["approved"]:
        return {"stage": "waiting", "title": "Pilot feedback saved", "detail": "The team will review your feedback before opening the main study."}, None, []

    if not READY_FILE.exists():
        return {"stage": "waiting", "title": "Pilot complete", "detail": "The main study will open here after the clips pass verification."}, None, []
    main = protocol.load_protocol("main")
    delay = repeat_delay_seconds(main)
    state, pending = trial_state(main, main["trials"], "main")
    if pending:
        return state, main, pending

    results = trial_times(main, main["trials"])
    latest = max(datetime.fromisoformat(value) for value in results.values())
    remains = delay - (datetime.now(timezone.utc) - latest).total_seconds()
    if remains > 0:
        ready_at = latest.timestamp() + delay
        return {"stage": "waiting", "title": "First pass complete", "detail": "Come back for the 12 repeat comparisons when the later session opens.", "ready_at": ready_at}, None, []
    state, pending = trial_state(main, main["repeats"], "repeats")
    if pending:
        return state, main, pending
    return {"stage": "finished", "title": "All 156 judgments saved", "detail": "Your choices are ready for analysis. You can close this page."}, None, []


def trial_times(design, trials):
    """Look up completion timestamps for the supplied trials across their split stores."""
    keys = {trial["id"] for trial in trials}
    out = {}
    for split in {trial["split"] for trial in trials}:
        out.update({key: value for key, value in judgments.completed(split, design["design_id"]).items() if key in keys})
    return out


def trial_state(design, trials, phase):
    """Build the blinded display state and order pending trials by previous playback issues."""
    completed = trial_times(design, trials)
    pending = [trial for trial in trials if trial["id"] not in completed]
    attempts = {}
    for split in {trial["split"] for trial in pending}:
        attempts.update(judgments.issues(split, design["design_id"]))
    # A playback problem sends that comparison to the back of the current queue.
    pending.sort(key=lambda trial: attempts.get(trial["id"], 0))
    state = {"stage": "trial", "phase": phase, "done": len(completed), "total": len(trials),
             "block_size": design.get("block_size", len(trials)), "design": design["design_id"]}
    if pending:
        key = pending[0]["id"]
        state["trial"] = {"id": key, "left": f"/clips/{key}/left", "right": f"/clips/{key}/right",
                          "previous_issue": bool(attempts.get(key))}
    return state, pending


def current_trial(payload):
    """Reject stale requests and return the design and current scheduled comparison."""
    state, design, pending = study_state()
    if state["stage"] != "trial" or payload.get("design") != design["design_id"]:
        raise ValueError("This trial is no longer active. Reload to continue.")
    current = pending[0]
    if payload.get("trial_id") != current["id"]:
        raise ValueError("The study has moved to another trial. Reload to continue.")
    return design, current


def pilot_clearance():
    """Require positive pilot feedback for the exact media recipe that will be released."""
    design = protocol.load_protocol("pilot")
    feedback = judgments.pilot_feedback(design["design_id"])
    if feedback is None or not feedback["approved"]:
        raise ValueError("The participant must complete and approve the pilot first.")
    if design["design_id"] != protocol.build_pilot(protocol.read_json(protocol.SOURCE_MANIFEST))["design_id"]:
        raise ValueError("The pilot media recipe changed after approval. Prepare a fresh pilot.")
    return design


def validated_playback(value):
    """Validate browser-measured milliseconds at normal speed for both displayed edits."""
    if not isinstance(value, dict) or set(value) != {"left", "right"}:
        raise ValueError("Playback times for both edits are required.")
    # Match the browser's 250 ms end-event tolerance for the 12-second stimuli.
    if any(type(ms) is not int or not 11750 <= ms <= 2**53 - 1 for ms in value.values()):
        raise ValueError("Play both edits from start to finish at normal speed.")
    return value["left"], value["right"]


def store_choice(conn, database, design_id, trial_id, choice, confidence, stamp, playback=None):
    """Insert one canonical choice and any measured playback in the caller's transaction."""
    if database not in ("main", "test"):
        raise ValueError("Unknown attached database.")
    key = (design_id, trial_id)
    prior = conn.execute(f"SELECT choice_a, low_confidence, recorded_at FROM {database}.choice "
                         "WHERE design_id=? AND trial_id=?", key).fetchone()
    if prior is None:
        conn.execute(f"INSERT INTO {database}.choice VALUES (?, ?, ?, ?, ?)",
                     (*key, choice, confidence, stamp))
    elif prior[:2] != (choice, confidence) or (playback is not None and prior[2] != stamp):
        raise ValueError("The response conflicts with a previously saved choice.")
    if playback is None:
        return  # Historical exports contain choices but no measured playback.
    conn.execute(f"CREATE TABLE IF NOT EXISTS {database}.playback (design_id TEXT, trial_id TEXT, "
                 "left_ms INTEGER NOT NULL, right_ms INTEGER NOT NULL, PRIMARY KEY (design_id, trial_id))")
    prior_time = conn.execute(f"SELECT left_ms, right_ms FROM {database}.playback "
                              "WHERE design_id=? AND trial_id=?", key).fetchone()
    if prior_time is not None and prior_time != playback:
        raise ValueError("Playback times conflict with a previous measurement.")
    conn.execute(f"INSERT OR IGNORE INTO {database}.playback VALUES (?, ?, ?, ?)", (*key, *playback))


def record_live_choice(design, trial, payload):
    """Commit the displayed-side choice and both browser playback clocks together."""
    side, confidence = payload.get("side"), payload.get("low_confidence")
    if payload.get("watched") is not True or side not in ("left", "right") or type(confidence) is not bool:
        raise ValueError("Watch both edits, then choose a side and a confidence flag.")
    playback = validated_playback(payload.get("playback_ms"))
    choice = int((side == "left") == trial["left_is_a"])
    path = judgments.database_path(trial["split"])
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as conn, conn:
        conn.executescript(judgments.SCHEMA)
        conn.execute("BEGIN IMMEDIATE")
        store_choice(conn, "main", design["design_id"], trial["id"], choice, int(confidence),
                     judgments.now_iso(), playback)


class App(BaseHTTPRequestHandler):
    """Serve the local participant interface and route media and response requests."""
    def log_message(self, format, *args):
        """Emit server-error logs while keeping routine polling quiet."""
        # Normal browser polling is intentionally quiet.
        if len(args) > 1 and str(args[1]).startswith("5"):
            super().log_message(format, *args)

    def send_json(self, value, status=200):
        """Write a UTF-8 JSON response with the supplied status and disabled caching."""
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        """Serve the study interface, current state, or assigned side of the active clip pair."""
        url = urlsplit(self.path).path
        try:
            if url in ("/", "/app.css", "/app.js"):
                assets = {"/": ("index.html", "text/html"), "/app.css": ("app.css", "text/css"),
                          "/app.js": ("app.js", "text/javascript")}
                name, kind = assets[url]
                return self.serve_file(WEB / name, kind + "; charset=utf-8")
            if url == "/api/state":
                with LOCK:
                    state, _, _ = study_state()
                return self.send_json(state)
            match = re.fullmatch(r"/clips/(trial-[0-9a-f]{16})/(left|right)", url)
            if match:
                trial_id, side = match.groups()
                with LOCK:
                    state, _, pending = study_state()
                    if state["stage"] != "trial" or trial_id != pending[0]["id"]:
                        return self.send_error(404)
                    trial = pending[0]
                    canonical_a = (side == "left") == trial["left_is_a"]
                    variant = trial["a"] if canonical_a else trial["b"]
                return self.serve_file(protocol.rendered_path(trial["scene"], variant), "video/mp4")
            self.send_error(404)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except (KeyError, OSError, ValueError, sqlite3.Error) as exc:
            print(f"Labeling error: {exc}", flush=True)
            self.send_json({"error": "The study files could not be read. Try again or contact the study team."}, 500)

    def serve_file(self, path, content_type):
        """Stream an asset, honoring a single byte range for browser media playback."""
        if not path.is_file():
            return self.send_error(404)
        size = path.stat().st_size
        start, end = 0, size - 1
        requested = self.headers.get("Range") if content_type == "video/mp4" else None
        if requested:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", requested.strip())
            if match and match.group(1):
                start = int(match.group(1))
                end = min(end, int(match.group(2))) if match.group(2) else end
            elif match and match.group(2):
                start = max(0, size - int(match.group(2)))
            if not match or not any(match.groups()) or start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
        self.send_response(206 if requested else 200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if content_type == "video/mp4":
            self.send_header("Accept-Ranges", "bytes")
        if requested:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with path.open("rb") as source:
            source.seek(start)
            left = end - start + 1
            while left:
                chunk = source.read(min(CHUNK_SIZE, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    def do_POST(self):
        """Validate a study submission, save it, and return the next participant view."""
        route = urlsplit(self.path).path
        if route not in ("/api/choice", "/api/issue", "/api/pilot-feedback"):
            return self.send_error(404)
        if (self.headers.get("Origin") not in (None, f"http://{self.headers.get('Host')}")
                or self.headers.get_content_type() != "application/json"):
            return self.send_json({"error": "The request must come from this study page."}, 403)
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 8192:
                raise ValueError("The response is empty or too long.")
            payload = json.loads(self.rfile.read(size))
            if not isinstance(payload, dict):
                raise ValueError("Invalid judgment.")
            with LOCK:
                if route == "/api/pilot-feedback":
                    self.complete_pilot(payload)
                else:
                    design, trial = current_trial(payload)
                    if route == "/api/choice":
                        record_live_choice(design, trial, payload)
                    else:
                        detail = payload.get("detail", "")
                        if not isinstance(detail, str) or len(detail) > 500:
                            raise ValueError("Keep the playback note under 500 characters.")
                        judgments.record_issue(design["design_id"], trial, detail.strip() or "Playback problem")
                state, _, _ = study_state()
            self.send_json(state)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except (KeyError, TypeError, ValueError) as exc:
            self.send_json({"error": str(exc)}, 400)
        except (OSError, sqlite3.Error) as exc:
            print(f"Judgment error: {exc}", flush=True)
            self.send_json({"error": "The response could not be saved. Try again."}, 500)

    def complete_pilot(self, payload):
        """Validate the current pilot's five checklist responses and store its feedback."""
        state, design, _ = study_state()
        if state["stage"] != "pilot_feedback" or payload.get("design") != design["design_id"]:
            raise ValueError("The pilot feedback page is no longer active.")
        checks = payload.get("checks")
        note = payload.get("note", "")
        if (not isinstance(checks, dict) or set(checks) != set(PILOT_CHECKS)
                or any(type(value) is not bool for value in checks.values())):
            raise ValueError("Answer all five checks.")
        if not isinstance(note, str) or len(note) > 1500:
            raise ValueError("Keep the feedback under 1,500 characters.")
        judgments.record_pilot_feedback(design["design_id"], checks, note.strip())


def promote_draft(design):
    """Verify all frozen scene checksums before promoting prepared renders for collection."""
    receipt = protocol.read_json(ROOT / "media_qa" / "main-draft-ready.json")
    actual_manifest = hashlib.sha256(protocol.SOURCE_MANIFEST.read_bytes()).hexdigest()
    if actual_manifest != receipt["manifest_sha256"]:
        raise ValueError("The draft was rendered with a different recipe or source manifest.")
    report = protocol.read_json(ROOT / "media_qa" / "main-draft.json")
    expected = {scene["id"] for scene in design["studied_sources"]["scenes"]}
    verified = {scene["scene"] for scene in report["scenes"] if scene["variants"] == 8}
    if verified != expected:
        raise ValueError("The draft must pass independent verification for every planned main scene.")
    checksums = {scene["id"]: scene["variants"] for scene in protocol.read_json(ROOT / "render_logs" / "main.json")}
    if set(checksums) != expected:
        raise ValueError("The draft checksum list does not cover the frozen main scenes.")
    source = (ROOT / "rendered-draft").resolve()
    target = (ROOT / "rendered").resolve()
    if source.parent != ROOT or target.parent != ROOT:
        raise ValueError("The render folders must stay inside the study folder.")
    ready_to_move = []
    for scene in sorted(expected):
        staging_dir = (source / scene).resolve()
        final_dir = (target / scene).resolve()
        if staging_dir.parent != source or final_dir.parent != target:
            raise ValueError("An unexpected scene path escaped its render folder.")
        folder = final_dir if final_dir.exists() else staging_dir
        for variant in checksums[scene]:
            path = folder / f"{variant['variant']}.mp4"
            if not path.is_file():
                raise ValueError(f"Missing verified draft clip {path.name} in {scene}.")
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != variant["sha256"]:
                    raise ValueError(f"Draft clip checksum changed for {scene}/{path.name}.")
        if len(checksums[scene]) != 8:
            raise ValueError(f"The checksum list must include eight edits for {scene}.")
        if folder == staging_dir:
            ready_to_move.append((staging_dir, final_dir))
    for staging_dir, final_dir in ready_to_move:
        staging_dir.rename(final_dir)


def main():
    """Serve the interface, report progress, freeze the schedule, or open main collection."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("serve", "freeze-study", "open-main", "status"), nargs="?", default="serve")
    parser.add_argument("--port", type=int, default=8329)
    parser.add_argument("--open-browser", action="store_true")
    parser.add_argument("--promote-draft", action="store_true")
    args = parser.parse_args()
    try:
        if args.action == "freeze-study":
            result = protocol.freeze_study(pilot_clearance()["design_id"])
            print(f"Study {result['design_id'][:12]} is frozen.")
        elif args.action == "open-main":
            main_design = protocol.load_protocol("main")
            if main_design["pilot_design_id"] != pilot_clearance()["design_id"]:
                raise ValueError("The current pilot does not match the frozen main protocol.")
            if args.promote_draft:
                promote_draft(main_design)
            for scene in main_design["studied_sources"]["scenes"]:
                if any(not protocol.rendered_path(scene["id"], variant).is_file() for variant in range(8)):
                    raise ValueError(f"Render all eight versions of {scene['id']} before opening collection.")
            if READY_FILE.exists():
                main_release(main_design)
            else:
                protocol.write_json(READY_FILE, {"design_id": main_design["design_id"], "opened_at": judgments.now_iso()})
            print("Main collection is open.")
        elif args.action == "status":
            state, _, _ = study_state()
            print(json.dumps({key: value for key, value in state.items() if key not in ("design", "trial")}, indent=2))
        else:
            address = f"http://127.0.0.1:{args.port}"
            with ThreadingHTTPServer(("127.0.0.1", args.port), App) as server:
                print(f"Labeling study at {address}", flush=True)
                if args.open_browser:
                    threading.Timer(0.3, webbrowser.open, args=(address,)).start()
                server.serve_forever()
    except KeyboardInterrupt:
        return
    except (KeyError, OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()

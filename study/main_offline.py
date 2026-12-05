"""Build the local main entry point or import a validated main-study export."""

import argparse
from contextlib import closing
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3

import judgments
import label_app
from pilot_offline import utc_timestamp
import protocol

ROOT = protocol.ROOT
WEB = ROOT / "web"
OUTPUT = ROOT / "Open Main Study.html"


def trial_payload(trial):
    """Resolve randomized display order to the two local render paths for a trial."""
    a, b = trial["a"], trial["b"]
    left, right = (a, b) if trial["left_is_a"] else (b, a)
    return {"id": trial["id"], "left": f"rendered/{trial['scene']}/{left}.mp4",
            "right": f"rendered/{trial['scene']}/{right}.mp4"}


def make_page():
    """Build the resumable main-study HTML from the frozen schedule and verified paths."""
    design = protocol.load_protocol("main")
    data = {"id": design["design_id"], "blockSize": design["block_size"],
            "delay": label_app.repeat_delay_seconds(design),
            "first": [trial_payload(row) for row in design["trials"]],
            "repeats": [trial_payload(row) for row in design["repeats"]]}
    for trial in data["first"] + data["repeats"]:
        if any(not (ROOT / trial[side]).is_file() for side in ("left", "right")):
            raise ValueError("A frozen comparison is missing a video.")
    css = (WEB / "app.css").read_text(encoding="utf-8")
    app = (WEB / "app.js").read_text(encoding="utf-8").replace("await fetch(", "await window.offlineRequest(")
    adapter = (WEB / "main-offline.js").read_text(encoding="utf-8")
    html = (WEB / "index.html").read_text(encoding="utf-8")
    html = html.replace('<link rel="stylesheet" href="/app.css">', f"<style>\n{css}</style>")
    html = html.replace('<script src="/app.js" defer></script>', "")
    html = html.replace("<h1>Video editing study</h1>", "<h1>Video editing study · Main study</h1>")
    html = html.replace('<main class="container">', '''<main class="container">
      <section class="card" aria-label="Study controls">
        <button id="download-main" class="primary" disabled>Download responses</button>
        <p id="storage-note" class="muted" hidden>Browser storage is unavailable. Download your choices before closing this page.</p>
        <details>
          <summary>Restore progress from a response backup</summary>
          <label for="restore-main">Select a previously downloaded response JSON.</label>
          <input id="restore-main" type="file" accept=".json,application/json">
        </details>
        <details>
          <summary>Video playback help</summary>
          <label for="source-folder">If videos cannot load, select the rendered folder from the study folder.</label>
          <input id="source-folder" type="file" webkitdirectory multiple>
        </details>
      </section>''')
    payload = json.dumps(data).replace("<", "\\u003c")
    html = html.replace("</body>", f'<script type="application/json" id="offline-study">{payload}</script>'
                        f'<script>\n{adapter}\n</script><script>\n{app}\n</script></body>')
    temporary = OUTPUT.with_suffix(".tmp")
    temporary.write_text(html, encoding="utf-8")
    temporary.replace(OUTPUT)
    return OUTPUT


def import_main(path):
    """Import a full or partial offline export atomically across the two split databases."""
    design = protocol.load_protocol("main")
    repeat_delay = timedelta(seconds=label_app.repeat_delay_seconds(design))
    records = protocol.read_json(path)
    if records["design"] != design["design_id"]:
        raise ValueError("This export belongs to another study.")
    scheduled = {row["id"]: row for row in design["trials"] + design["repeats"]}
    first = {row["id"] for row in design["trials"]}
    choices, issues = {}, []
    for row in records["choices"]:
        key = row["id"]
        if key not in scheduled or key in choices or row["side"] not in ("left", "right") or type(row["low_confidence"]) is not bool:
            raise ValueError("An exported choice is invalid or duplicated.")
        # Display A is the left video; the frozen design determines whether that video is canonical A.
        choices[key] = (int((row["side"] == "left") == scheduled[key]["left_is_a"]),
                        int(row["low_confidence"]), utc_timestamp(row["recorded_at"]),
                        label_app.validated_playback(row["playback_ms"]) if "playback_ms" in row else None)
    for row in records["issues"]:
        if row["id"] not in scheduled or not isinstance(row["detail"], str) or len(row["detail"]) > 500:
            raise ValueError("An exported playback issue is invalid.")
        issues.append((row["id"], utc_timestamp(row["recorded_at"]), row["detail"]))
    repeats = set(choices) - first
    if repeats:
        if not first.issubset(choices):
            raise ValueError("The export contains repeats before the first pass is complete.")
        last = max(datetime.fromisoformat(choices[key][2]) for key in first)
        if any(datetime.fromisoformat(choices[key][2]) < last + repeat_delay
               for key in repeats):
            raise ValueError("An exported repeat was recorded before the repeat session.")
    # Attach both existing split stores so a conflicting export cannot be partially applied.
    pool, test = (judgments.database_path(split) for split in ("pool", "test"))
    pool.parent.mkdir(parents=True, exist_ok=True)
    for location in (pool, test):
        with closing(sqlite3.connect(location, timeout=10)) as conn, conn:
            conn.executescript(judgments.SCHEMA)
    with closing(sqlite3.connect(pool, timeout=10)) as conn, conn:
        conn.execute("ATTACH DATABASE ? AS test", (str(test),))
        conn.execute("BEGIN IMMEDIATE")
        for key, values in choices.items():
            db = "test" if scheduled[key]["split"] == "test" else "main"
            label_app.store_choice(conn, db, design["design_id"], key, *values)
        for key, stamp, detail in issues:
            db = "test" if scheduled[key]["split"] == "test" else "main"
            item = (design["design_id"], key, stamp, detail)
            conn.execute(f"INSERT INTO {db}.issue SELECT ?, ?, ?, ? WHERE NOT EXISTS "
                         f"(SELECT 1 FROM {db}.issue WHERE design_id=? AND trial_id=? AND recorded_at=? AND detail=?)",
                         (*item, *item))
    return len(choices)


def main():
    """Generate the offline page or import the specified main-study response file."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--import-responses", type=Path)
    args = parser.parse_args()
    try:
        if args.import_responses:
            print(f"Accepted {import_main(args.import_responses)} unique study choices.")
        else:
            print(make_page())
    except (AttributeError, KeyError, OSError, TypeError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()

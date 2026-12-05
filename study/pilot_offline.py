"""Create a portable pilot with embedded videos or import a participant export."""

import argparse
import base64
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import judgments
import label_app
import protocol

ROOT = protocol.ROOT
WEB = ROOT / "web"
OUTPUT = ROOT / "Open Pilot Offline.html"


def offline_html(path):
    """Embed each distinct pilot clip once and write the self-contained labeling page."""
    design = protocol.load_protocol("pilot")
    html = (WEB / "index.html").read_text(encoding="utf-8")
    css = (WEB / "app.css").read_text(encoding="utf-8")
    app = (WEB / "app.js").read_text(encoding="utf-8").replace("await fetch(", "await window.pilotRequest(")
    offline = (WEB / "pilot-offline.js").read_text(encoding="utf-8")
    if design.get("audio_treatment") == protocol.AMBIENCE_VS_MUSIC:
        html = html.replace("<title>Video editing study</title>", "<title>Video editing study | montage pilot</title>")
        html = html.replace("<h1>Video editing study</h1>", "<h1>Video editing study · Montage pilot</h1>")
    elif design.get("audio_treatment") == protocol.ORIGINAL_VS_MUSIC:
        html = html.replace("<title>Video editing study</title>", "<title>Video editing study | revised pilot</title>")
        html = html.replace("<h1>Video editing study</h1>", "<h1>Video editing study · Revised pilot</h1>")

    html = html.replace('<link rel="stylesheet" href="/app.css">', f"<style>\n{css}</style>")
    html = html.replace('<script src="/app.js" defer></script>', "")
    status_button = '<button id="resume" class="primary" hidden>Continue</button>'
    html = html.replace(status_button, status_button + '\n'
                        '      <button id="download-pilot" class="primary" hidden>'
                        'Download pilot responses</button>')
    trial_rows, media = [], {}
    for trial in design["trials"]:
        left, right = (trial["a"], trial["b"]) if trial["left_is_a"] else (trial["b"], trial["a"])
        media_ids = []
        for variant in (left, right):
            asset = protocol.rendered_path(trial["scene"], variant)
            if asset not in media:
                media[asset] = f"pilot-clip-{len(media)}"
            media_ids.append(media[asset])
        trial_rows.append({"id": trial["id"], "left": media_ids[0], "right": media_ids[1]})
    payload = json.dumps({"design": design["design_id"], "trials": trial_rows})
    before, after = html.split("</body>", 1)
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as output:
        output.write(before)
        output.write(f'<script type="application/json" id="offline-pilot">{payload}</script>\n')
        for asset, key in media.items():
            clip = base64.b64encode(asset.read_bytes()).decode("ascii")
            output.write(f'<script type="application/octet-stream" id="{key}">{clip}</script>\n')
        output.write(f"<script>\n{offline}\n</script>\n<script>\n{app}\n</script>\n</body>")
        output.write(after)
    temporary.replace(path)


def utc_timestamp(value):
    """Convert a timezone-aware response timestamp to UTC at SQLite's second precision."""
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("A response timestamp has no time zone.")
    return stamp.astimezone(timezone.utc).isoformat(timespec="seconds")


def validated_export(path):
    """Validate a completed pilot export and normalize choices, issues, and feedback."""
    design = protocol.load_protocol("pilot")
    saved = protocol.read_json(path)
    design_id = design["design_id"]
    if saved["design"] != design_id:
        raise ValueError("The export is from a different pilot. Use the latest offline pilot.")
    trials = {row["id"]: row for row in design["trials"]}
    choices, issues = {}, []
    for row in saved["choices"]:
        key = row["id"]
        if key not in trials or key in choices or row["side"] not in ("left", "right"):
            raise ValueError("Invalid or repeated pilot choice.")
        if type(row["low_confidence"]) is not bool:
            raise ValueError("Invalid confidence flag.")
        choice_a = (row["side"] == "left") == trials[key]["left_is_a"]
        choices[key] = (int(choice_a), int(row["low_confidence"]), utc_timestamp(row["recorded_at"]),
                        label_app.validated_playback(row["playback_ms"]) if "playback_ms" in row else None)
    if choices.keys() != trials.keys():
        raise ValueError("Complete all pilot comparisons before exporting.")
    for row in saved["issues"]:
        if row["id"] not in trials or not isinstance(row["detail"], str) or len(row["detail"]) > 500:
            raise ValueError("Invalid playback issue.")
        issues.append((row["id"], utc_timestamp(row["recorded_at"]), row["detail"]))
    feedback = saved["feedback"]
    checks, note = feedback["checks"], feedback["note"]
    if (set(checks) != set(label_app.PILOT_CHECKS) or any(type(value) is not bool for value in checks.values())
            or not isinstance(note, str) or len(note) > 1500):
        raise ValueError("Invalid pilot feedback.")
    return design_id, choices, issues, utc_timestamp(feedback["recorded_at"]), checks, note.strip()


def import_export(path):
    """Import a complete pilot in one transaction and reject conflicting prior records."""
    design_id, choices, issues, stamp, checks, note = validated_export(path)
    destination = judgments.database_path("pilot")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(destination, timeout=10)) as conn, conn:
        conn.executescript(judgments.SCHEMA)
        conn.execute("BEGIN IMMEDIATE")
        for key, values in choices.items():
            label_app.store_choice(conn, "main", design_id, key, *values)
        for issue in issues:
            row = (design_id, *issue)
            conn.execute("INSERT INTO issue SELECT ?, ?, ?, ? WHERE NOT EXISTS "
                         "(SELECT 1 FROM issue WHERE design_id=? AND trial_id=? AND recorded_at=? AND detail=?)",
                         (*row, *row))
        prior = conn.execute("SELECT checks, note FROM pilot_feedback WHERE design_id = ?", (design_id,)).fetchone()
        if prior and (json.loads(prior[0]), prior[1]) != (checks, note):
            raise ValueError("Existing browser feedback differs from the offline export. Existing feedback was preserved.")
        conn.execute("INSERT OR IGNORE INTO pilot_feedback VALUES (?, ?, ?, ?, ?)",
                     (design_id, stamp, int(all(checks.values())), json.dumps(checks), note))
    return len(choices)


def main():
    """Generate the portable pilot or import a completed pilot response file."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--import-responses", type=Path)
    args = parser.parse_args()
    try:
        if args.import_responses:
            print(f"Imported {import_export(args.import_responses)} pilot comparisons.")
        else:
            offline_html(OUTPUT)
            print(OUTPUT)
    except (AttributeError, KeyError, OSError, TypeError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()

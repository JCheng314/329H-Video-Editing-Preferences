"""Transactional local records. The test file is opened for final scoring only."""

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LABEL_DIR = ROOT / "judgments"
SPLITS = ("pilot", "pool", "test")

SCHEMA = """
CREATE TABLE IF NOT EXISTS choice (
    design_id TEXT NOT NULL,
    trial_id TEXT NOT NULL,
    choice_a INTEGER NOT NULL CHECK (choice_a IN (0, 1)),
    low_confidence INTEGER NOT NULL CHECK (low_confidence IN (0, 1)),
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (design_id, trial_id)
);
CREATE TABLE IF NOT EXISTS issue (
    design_id TEXT NOT NULL,
    trial_id TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pilot_feedback (
    design_id TEXT PRIMARY KEY,
    recorded_at TEXT NOT NULL,
    approved INTEGER NOT NULL CHECK (approved IN (0, 1)),
    checks TEXT NOT NULL,
    note TEXT NOT NULL
);
"""


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def database_path(split):
    if split not in SPLITS:
        raise ValueError("Unknown judgment split.")
    return LABEL_DIR / f"{split}.sqlite3"


def read_rows(split, query, parameters):
    path = database_path(split)
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(query, parameters)]


def write(split, query, parameters):
    path = database_path(split)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as conn, conn:
        conn.executescript(SCHEMA)
        return conn.execute(query, parameters).rowcount


def completed(split, design_id):
    return {row["trial_id"]: row["recorded_at"] for row in read_rows(
        split, "SELECT trial_id, recorded_at FROM choice WHERE design_id = ?", (design_id,))}


def issues(split, design_id):
    return {row["trial_id"]: row["attempts"] for row in read_rows(
        split, "SELECT trial_id, COUNT(*) AS attempts FROM issue WHERE design_id = ? GROUP BY trial_id",
        (design_id,))}


def choices(split, design_id):
    return {row["trial_id"]: row for row in read_rows(
        split,
        "SELECT trial_id, choice_a, low_confidence, recorded_at FROM choice WHERE design_id = ?",
        (design_id,))}


def record_choice(design_id, trial, side, low_confidence):
    if side not in ("left", "right") or type(low_confidence) is not bool:
        raise ValueError("Choose one edit and provide a valid confidence flag.")
    chose_a = (side == "left") == trial["left_is_a"]
    return write(trial["split"], "INSERT OR IGNORE INTO choice VALUES (?, ?, ?, ?, ?)",
                 (design_id, trial["id"], int(chose_a), int(low_confidence), now_iso()))


def record_issue(design_id, trial, detail):
    return write(trial["split"], "INSERT INTO issue VALUES (?, ?, ?, ?)",
                 (design_id, trial["id"], now_iso(), detail))


def pilot_feedback(design_id):
    rows = read_rows("pilot", "SELECT * FROM pilot_feedback WHERE design_id = ?", (design_id,))
    return rows[0] if rows else None


def record_pilot_feedback(design_id, checks, note):
    return write("pilot", "INSERT OR IGNORE INTO pilot_feedback VALUES (?, ?, ?, ?, ?)",
                 (design_id, now_iso(), int(all(checks.values())), json.dumps(checks), note))

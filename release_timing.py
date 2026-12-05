"""Prepare the release's elapsed-time tables from private or already public study records."""

import csv
from datetime import datetime, timedelta
from hashlib import sha256
from io import StringIO
import json


CHOICE_FILES = ("study/results/reference/judgments.csv", "study/results/study/judgments.csv")
FIELDS = ("design_id", "split", "trial_id", "choice_a", "low_confidence")
EARLY_SEAL = "study/protocol/evaluation-freeze-pre-optimizer-fix.json"
FINAL_SEAL = "study/protocol/evaluation-freeze.json"
RELEASE = "study/protocol/main-ready.json"
TIME_BASIS = "seconds_from_first_response"


def choice_table(path):
    """Return one complete table and its clock type, rejecting missing or mixed time fields."""
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        for clock in ("recorded_at", "elapsed_seconds"):
            if reader.fieldnames == [*FIELDS, clock]:
                rows = list(reader)
                if not rows or any(None in row or None in row.values() for row in rows):
                    raise ValueError(f"Empty or incomplete choice data in {path.name}.")
                return clock, rows
    raise ValueError(f"Unexpected fields or mixed timing formats in {path.name}.")


def time_value(value, private):
    """Read a timezone-aware whole-second instant or a signed integer elapsed time."""
    if private:
        instant = datetime.fromisoformat(value)
        if instant.utcoffset() is None or instant.microsecond:
            raise ValueError("An original timestamp lacks a time zone or whole-second precision.")
        return instant
    if type(value) is int or (isinstance(value, str) and str(int(value)) == value):
        return int(value)
    raise ValueError("Public timing fields must contain whole elapsed seconds.")


def elapsed(value, origin):
    """Measure a whole-second difference on the input clock."""
    difference = value - origin
    return difference // timedelta(seconds=1) if isinstance(difference, timedelta) else difference


def make_public_timing(root):
    """Validate both choice tables and lifecycle records and project them onto one relative clock."""
    design = json.loads((root / "study/protocol/study.json").read_text(encoding="utf-8"))
    trials = {row["id"]: row for row in design["trials"] + design["repeats"]}
    clock, rows = choice_table(root / CHOICE_FILES[0])
    if choice_table(root / CHOICE_FILES[1]) != (clock, rows):
        raise ValueError("The archived and reference choice tables differ in data or timing basis.")
    if len(rows) != len(trials) or {row["trial_id"] for row in rows} != set(trials):
        raise ValueError("The choice archive does not cover every scheduled trial exactly once.")
    private = clock == "recorded_at"
    times = {}
    for row in rows:
        key = row["trial_id"]
        if (row["design_id"] != design["design_id"] or row["split"] != trials[key]["split"]
                or row["choice_a"] not in ("0", "1") or row["low_confidence"] not in ("0", "1")):
            raise ValueError("A choice conflicts with the frozen design or contains an invalid value.")
        times[key] = time_value(row[clock], private)
    first = [times[row["id"]] for row in design["trials"]]
    repeats = [times[row["id"]] for row in design["repeats"]]
    origin = min(first)
    if (not private and origin != 0) or max(first) > min(repeats):
        raise ValueError("The first-pass and repeat times are inconsistent with the release clock.")
    csv_buffer = StringIO(newline="")
    writer = csv.DictWriter(csv_buffer, fieldnames=[*FIELDS, "elapsed_seconds"], lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({**{name: row[name] for name in FIELDS},
                         "elapsed_seconds": elapsed(times[row["trial_id"]], origin)})
    output = {name: csv_buffer.getvalue().encode("utf-8") for name in CHOICE_FILES}

    events = {}
    for name, time_keys in ((EARLY_SEAL, ("frozen_at",)), (FINAL_SEAL, ("frozen_at",)),
                            (RELEASE, ("opened_at", "repeat_delay_changed_at"))):
        record = json.loads((root / name).read_text(encoding="utf-8"))
        expected_fields = {"design_id", "source_sha256"} if name != RELEASE else {
            "design_id", "repeat_delay_seconds", "repeat_delay_reason"}
        public_keys = [key + "_elapsed_seconds" for key in time_keys]
        expected_fields.update(time_keys if private else [*public_keys, "time_basis"])
        if (set(record) != expected_fields or record["design_id"] != design["design_id"]
                or (not private and record["time_basis"] != TIME_BASIS)):
            raise ValueError(f"Lifecycle record {name} has a different timing basis or design.")
        if name != RELEASE:
            validate_seal(root, name, record["source_sha256"])
        for key, public_key in zip(time_keys, public_keys):
            value = time_value(record.pop(key if private else public_key), private)
            record[public_key] = elapsed(value, origin)
            events[name, key] = value
        record["time_basis"] = TIME_BASIS
        output[name] = (json.dumps(record, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")

    revised = events[FINAL_SEAL, "frozen_at"]
    if not (events[EARLY_SEAL, "frozen_at"] <= events[RELEASE, "opened_at"] <= origin <= revised <= max(first)
            <= events[RELEASE, "repeat_delay_changed_at"] <= min(repeats)):
        raise ValueError("The lifecycle records and choices do not share the documented chronology.")
    counts = {split: sum(times[row["id"]] <= revised for row in design["trials"] if row["split"] == split)
              for split in ("pool", "test")}
    if counts != {"pool": 12, "test": 6}:
        raise ValueError("The timing does not reproduce the documented 18 choices at the second seal.")
    return output


def validate_seal(root, name, recorded):
    """Verify all three sealed source hashes before publishing the seal on a relative clock."""
    if set(recorded) != {"analysis.py", "judgments.py", "protocol.py"}:
        raise ValueError(f"Unexpected sealed source list in {name}.")
    for module, expected in recorded.items():
        path = root / "study" / module
        if name == EARLY_SEAL and module == "analysis.py":
            path = root / "study/protocol/archive/analysis-pre-optimizer-fix.py"
        if sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"{path.name} does not match its seal.")

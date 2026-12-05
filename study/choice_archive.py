"""Read public elapsed-time choice tables and the collection system's native UTC tables."""

import csv
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import analysis


CHOICE_FIELDS = ("design_id", "split", "trial_id", "choice_a", "low_confidence")


def saved_time(row):
    """Return the saved time in the archive's own coordinates for ordering and differences."""
    if "elapsed_seconds" in row:
        value = row["elapsed_seconds"]
        if not value.isascii() or not value.isdecimal():
            raise ValueError("Public choice times must be nonnegative whole seconds.")
        return timedelta(seconds=int(value))
    stamp = datetime.fromisoformat(row["recorded_at"])
    if stamp.utcoffset() is None:
        raise ValueError("The native choice timestamp must include a UTC offset.")
    return stamp


@contextmanager
def evaluator_input(path, design):
    """Validate the time column and expose the exact value in the sealed reader's required slot."""
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        names = reader.fieldnames or []
        relative = "elapsed_seconds" in names
        time_field = "elapsed_seconds" if relative else "recorded_at"
        required = {*CHOICE_FIELDS, time_field}
        if len(names) != len(required) or set(names) != required:
            raise ValueError(f"Unexpected choice archive columns in {path}.")
        rows = list(reader)

    first_pass = {trial["id"] for trial in design["trials"]}
    first_pass_seconds = []
    for row in rows:
        if set(row) != required or any(value is None for value in row.values()):
            raise ValueError(f"Malformed choice row in {path}.")
        when = saved_time(row)
        if relative and row["trial_id"] in first_pass:
            first_pass_seconds.append(when)

    if not relative:
        yield path, False
        return
    if not first_pass_seconds or min(first_pass_seconds) != timedelta(0):
        raise ValueError("The earliest public first-pass choice must have elapsed_seconds equal to zero.")

    with TemporaryDirectory(prefix="cs329h-choice-input-") as temporary:
        native = Path(temporary) / "judgments.csv"
        # The sealed evaluator carries this string through its export without parsing it as a date.
        # Copy the duration verbatim into that slot only for the lifetime of this private adapter.
        with native.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=[*CHOICE_FIELDS, "recorded_at"])
            writer.writeheader()
            for row in rows:
                writer.writerow({**{field: row[field] for field in CHOICE_FIELDS}, "recorded_at": row[time_field]})
        yield native, True


def validated_records(design, path):
    """Apply the frozen manifest checks and return choices with their archive's time column."""
    with evaluator_input(path, design) as (native, relative):
        records = analysis.archived_records(design, native)
    if relative:
        for split_records in records.values():
            for row in split_records.values():
                row["elapsed_seconds"] = row.pop("recorded_at")
    return records

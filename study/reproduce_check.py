"""Replay the frozen evaluation without overwriting either archived results directory."""

import argparse
import csv
import json
from math import isclose
from pathlib import Path
from shutil import copyfile
import subprocess
import sys
from tempfile import TemporaryDirectory

from choice_archive import evaluator_input
import protocol

ROOT = Path(__file__).resolve().parent
REFERENCE = ROOT / "results" / "reference"
PAPER_OUTPUT = ROOT.parent / "final-report" / "generated"


def read_summary(path):
    """Load a UTF-8 JSON evaluation summary."""
    return json.loads(path.read_text(encoding="utf-8"))


def compare_summaries(reference, replay):
    """Return discrepancies, allowing platform-dependent query ties in sensitivity contrasts."""
    failures = []

    def check(path, expected, observed, tolerance=0):
        if isinstance(expected, dict):
            if expected.keys() != observed.keys():
                failures.append(f"{path}: fields differ")
            else:
                for key in expected:
                    check(f"{path}.{key}", expected[key], observed[key], tolerance)
        elif isinstance(expected, list):
            if len(expected) != len(observed):
                failures.append(f"{path}: lengths differ")
            else:
                for index, (old, new) in enumerate(zip(expected, observed)):
                    check(f"{path}[{index}]", old, new, tolerance)
        elif isinstance(expected, float):
            if not isclose(expected, observed, abs_tol=tolerance, rel_tol=0.0):
                failures.append(f"{path}: expected {expected}, observed {observed}, tolerance {tolerance}")
        elif expected != observed:
            failures.append(f"{path}: expected {expected}, observed {observed}")

    for key in reference.keys() - {"runtime_s", "sensitivity"}:
        check(key, reference[key], replay[key])
    by_precision = {row["precision"]: row for row in replay["sensitivity"]}
    if {r["precision"] for r in reference["sensitivity"]} != by_precision.keys():
        return failures + ["The set of prior precisions differs."]
    for archived in reference["sensitivity"]:
        precision = archived["precision"]
        current = by_precision[precision]
        name = f"precision {precision:g}"
        if precision == 1:
            check(name, archived, current, 1e-6)
        else:
            check(name + " contrast", archived["random_minus_d_optimal"], current["random_minus_d_optimal"], 5e-3)
            for key in ("full_log_loss", "full_accuracy", "weights"):
                check(name + " " + key, archived[key], current[key], 1e-6)
        print(f"{name} contrast: reference {archived['random_minus_d_optimal']:.6f}, "
              f"replay {current['random_minus_d_optimal']:.6f}", flush=True)
    return failures


def compare_choices(reference, replay):
    """Compare every field by trial ID, including the exact time string the evaluator received."""
    def indexed(path):
        with path.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream))
        result = {row["trial_id"]: row for row in rows}
        if len(result) != len(rows):
            raise ValueError(f"Duplicate trial ID in {path}")
        return result

    if indexed(reference) != indexed(replay):
        raise ValueError("The replay changed the archived choice records.")


def reproduce(rebuild_assets):
    """Run the original evaluate entry point in a temporary checkout of the sealed sources."""
    archive = REFERENCE / "judgments.csv"
    reference_summary = read_summary(REFERENCE / "summary.json")
    with TemporaryDirectory(prefix="cs329h-replay-") as tmp:
        checkout = Path(tmp)
        (checkout / "protocol").mkdir()
        for filename in ("analysis.py", "judgments.py", "protocol.py", "protocol/study.json",
                         "protocol/evaluation-freeze.json"):
            copyfile(ROOT / filename, checkout / filename)
        fresh = checkout / "results" / "study"
        with evaluator_input(archive, protocol.load_protocol("main")) as (native, _):
            subprocess.run([sys.executable, "-B", "analysis.py", "evaluate", "--judgments", str(native)],
                           cwd=checkout, check=True)
            compare_choices(native, fresh / "judgments.csv")
        failures = compare_summaries(reference_summary, read_summary(fresh / "summary.json"))
        if failures:
            raise ValueError("\n".join(failures))
        if rebuild_assets:
            import exploratory
            import paper_assets

            # Build everything in isolation so a failed diagnostic cannot replace a paper asset.
            output = checkout / "generated"
            paper_assets.generate(fresh, output, reference_summary=reference_summary, judgments_path=archive)
            exploratory.generate(archive, output)
            PAPER_OUTPUT.mkdir(parents=True, exist_ok=True)
            for asset in output.iterdir():
                # Stage beside each destination to permit atomic replacement across local drives.
                with TemporaryDirectory(dir=PAPER_OUTPUT) as staging:
                    copied = Path(staging) / asset.name
                    copyfile(asset, copied)
                    copied.replace(PAPER_OUTPUT / asset.name)
    print("Archived choices and evaluation results verified." +
          (" Manuscript assets rebuilt." if rebuild_assets else ""), flush=True)


def main():
    """Select replay-only or full manuscript reproduction and propagate validation failures."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-assets", action="store_true", help="verify the replay without rebuilding figures and tables")
    args = parser.parse_args()
    try:
        reproduce(not args.no_assets)
    except (KeyError, OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Reproduction failed: {error}\n")


if __name__ == "__main__":
    main()

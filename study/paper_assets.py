"""Regenerate the manuscript's curve, summary table inputs, and diagnostics."""

import argparse
import csv
from collections import Counter, defaultdict
from math import isclose, log
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory

import analysis
import choice_archive
from matplotlib import pyplot as plt
import numpy as np
import protocol
from scipy.special import expit


RESULTS = analysis.OUTPUT / "study"
OUTPUT = protocol.ROOT.parent / "final-report" / "generated"
EARLY_BUDGETS = (6, 12, 24)
PRIMARY_PRECISION = 1.0
PACING_BIT = 4
MUSIC_BIT = 1
MODEL_FEATURES = ("Editing recipe", "Saturation", "Soundtrack")
CONFIDENT_ERROR_CUTOFF = 0.20
AUDIT_DIRECTORIES = {"synthetic", "main-readiness-audit"}
DIAGNOSTIC_COLUMNS = ("section", "policy", "budget", "subset", "metric", "value", "denominator")


def primary_rows(path):
    """Read rows for the prespecified prior precision from an evaluation CSV."""
    with path.open(newline="", encoding="utf-8") as stream:
        return [row for row in csv.DictReader(stream) if float(row["precision"]) == PRIMARY_PRECISION]


def load_results(directory, design, judgments_path=None):
    """Check provenance markers and validate the choice archive against the frozen design."""
    if AUDIT_DIRECTORIES.intersection(part.casefold() for part in directory.resolve().parts):
        raise ValueError("Use the completed participant evaluation directory. Synthetic and audit outputs are excluded.")
    path = directory / "summary.json"
    if not path.is_file():
        raise ValueError(f"No completed study summary at {path}. Run analysis.py evaluate on the participant choices first.")
    summary = protocol.read_json(path)
    if summary.get("synthetic") is not False or summary.get("study_design") != design["design_id"]:
        raise ValueError("These outputs do not identify the frozen participant study.")
    records = choice_archive.validated_records(design, judgments_path or directory / "judgments.csv")
    repeats = analysis.repeat_summary(design, records)
    trial_counts = Counter(trial["split"] for trial in design["trials"])
    if (summary["repeats"] != repeats or summary["pool_n"] != trial_counts["pool"]
            or summary["test_n"] != trial_counts["test"] or summary["seeds"] != len(analysis.SEEDS)
            or tuple(summary["budgets"]) != analysis.BUDGETS or summary["full_budget_equal"] is not True):
        raise ValueError("The evaluation summary does not match the archived choices or replay settings.")
    primary = [row for row in summary["sensitivity"] if row["precision"] == PRIMARY_PRECISION]
    if len(primary) != 1:
        raise ValueError("The evaluation must include exactly one primary prior-precision summary.")
    return summary, primary[0], records


def learning_data(directory, primary):
    """Check the full replay grid and return seedwise held-out losses per policy and budget."""
    rows = primary_rows(directory / "learning.csv")
    indexed = {(row["policy"], int(row["budget"]), int(row["seed"])): row for row in rows}
    expected = {(policy, budget, seed) for policy in analysis.POLICIES
                for budget in analysis.BUDGETS for seed in analysis.SEEDS}
    if len(rows) != len(indexed) or indexed.keys() != expected:
        raise ValueError("The learning curve is missing replay entries or contains duplicates.")
    losses = {policy: np.array([[float(indexed[policy, budget, seed]["log_loss"])
                                for seed in analysis.SEEDS] for budget in analysis.BUDGETS])
              for policy in analysis.POLICIES}
    differences = losses["Random"] - losses["D-optimal"]
    full_budget = analysis.BUDGETS[-1]
    final_accuracy = [float(indexed[policy, full_budget, seed]["accuracy"])
                      for policy in analysis.POLICIES for seed in analysis.SEEDS]
    if (not np.isfinite(list(losses.values())).all() or not np.allclose(differences[-1], 0.0)
            or not isclose(float(losses["Random"][-1].mean()), primary["full_log_loss"], abs_tol=1e-10)
            or not np.allclose(final_accuracy, primary["full_accuracy"])
            or not isclose(float(differences[:-1].mean()), primary["random_minus_d_optimal"], abs_tol=1e-10)):
        raise ValueError("The learning curve does not reproduce the primary summary values.")
    return losses


def write_curve(path, losses):
    """Draw the primary learning curve as a vector PDF at manuscript text width."""
    with plt.rc_context({"font.family": "DejaVu Sans", "font.size": 8.5, "pdf.fonttype": 42}):
        figure, axes = plt.subplots(figsize=(5.5, 2.45), layout="constrained")
        for policy, color, marker in (("Random", "#415c8b", "s"), ("D-optimal", "#007a68", "o")):
            values = losses[policy]
            lower, upper = np.quantile(values, [0.10, 0.90], axis=1)
            axes.fill_between(analysis.BUDGETS, lower, upper, color=color, alpha=0.15, linewidth=0)
            axes.plot(analysis.BUDGETS, values.mean(axis=1), color=color, marker=marker, markersize=3.5,
                      linewidth=1.4, label=policy)
        axes.axhline(log(2), color="#666666", linestyle="--", linewidth=1.0, label="50/50 baseline")
        axes.set(xlabel="Learning judgments revealed", ylabel="Held-out log loss", xticks=analysis.BUDGETS)
        axes.spines[["top", "right"]].set_visible(False)
        axes.grid(axis="y", linewidth=0.5, color="#dedede")
        axes.set_axisbelow(True)
        figure.legend(loc="outside lower center", ncol=3, frameon=False)
        figure.savefig(path, metadata={"Title": "Primary learning curve", "CreationDate": None, "ModDate": None})
        plt.close(figure)


def write_stat_lookup(path, macro, values, mode="w"):
    """Write a LaTeX numeric lookup table; a misspelled statistic fails compilation."""
    with path.open(mode, encoding="utf-8") as stream:
        stream.write(rf"\newcommand{{\{macro}}}[1]{{\ifcsname {macro}@#1\endcsname" + "%\n")
        stream.write(rf"\csname {macro}@#1\endcsname\else\PackageError{{study}}{{Unknown {macro} key #1}}{{Rebuild the manuscript assets.}}\fi}}" + "\n")
        for name, value in values.items():
            stream.write(rf"\expandafter\def\csname {macro}@{name}\endcsname{{{value}}}" + "\n")


def write_summary(path, summary, primary, losses, diagnostics, reference_summary):
    """Supply table entries, seed contrasts, coverage, scene losses and fitted coefficients."""
    repeat = summary["repeats"]
    repeat_text = f"{repeat['agreements']} / {repeat['observed']}" if repeat["observed"] else "Pending"
    values = {
        "PaperContrast": f"{primary['random_minus_d_optimal']:+.4f}",
        "PaperFullLoss": f"{primary['full_log_loss']:.4f}",
        "PaperFullAccuracy": f"{100 * primary['full_accuracy']:.1f}\\%",
        "PaperPoolN": str(summary["pool_n"]),
        "PaperTestN": str(summary["test_n"]),
        "PaperRepeatAgreement": repeat_text,
    }
    lines = ["% Generated from the completed evaluation and frozen participant-choice archive."]
    lines.extend(rf"\renewcommand{{\{name}}}{{{value}}}" for name, value in values.items())
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    # Sensitivity values in the manuscript refer to the archived reference platform.
    sensitivities = {entry["precision"]: entry for entry in reference_summary["sensitivity"]}
    seed_low, seed_high = primary["seed_contrast_10th_90th"]
    diagnostics_by_key = {tuple(row[:5]): row[5] for row in diagnostics}
    differences = (losses["Random"] - losses["D-optimal"]).mean(axis=1)
    failure = primary["illustrative_failures"][0]
    observed_probability = failure["probability_a_96"] if failure["choice_a"] else 1 - failure["probability_a_96"]
    stats = {
        "seedLow": f"{seed_low:.4f}", "seedHigh": f"{seed_high:.4f}",
        "contrastWeak": f"{sensitivities[0.1]['random_minus_d_optimal']:.4f}",
        "contrastStrong": f"{sensitivities[10]['random_minus_d_optimal']:.4f}",
        "fullLossStrong": f"{sensitivities[10]['full_log_loss']:.4f}",
        "errorProb": f"{observed_probability:.3f}",
        "weights": ", ".join(f"{primary['weights'][f]['weight']:.3f}" for f in MODEL_FEATURES),
        "sds": ", ".join(f"{primary['weights'][f]['laplace_sd']:.3f}" for f in MODEL_FEATURES),
    }
    for budget, difference in zip(analysis.BUDGETS[:-1], differences):
        stats[f"budget{budget}"] = f"{difference:.4f}"
    for policy, initial in (("D-optimal", "D"), ("Random", "R")):
        for budget in EARLY_BUDGETS:
            key = "early_query", policy, budget, "all_seeds", "distinct_signed_contrasts"
            stats[f"directions{initial}{budget}"] = f"{diagnostics_by_key[key]:.2f}"
    for short_name, scene in (("Flow", "prairie-creek-flow"), ("Canopy", "prairie-creek-to-canopy"),
                              ("Logjams", "prairie-logjams"), ("Trail", "revelation-trail-canopy")):
        key = "held_out_scene", "Random", analysis.BUDGETS[-1], f"redwood-{scene}", "log_loss"
        stats[f"scene{short_name}"] = f"{diagnostics_by_key[key]:.3f}"
    write_stat_lookup(path, "PaperStat", stats, mode="a")


def difference(trial):
    """Get the frozen signed feature difference for a canonical trial."""
    return tuple(protocol.feature_difference(trial["a"], trial["b"]))


def query_diagnostics(directory, trials):
    """Summarize early contrast and scene coverage over the 50 replay seeds."""
    sequences = defaultdict(dict)
    for row in primary_rows(directory / "queries.csv"):
        policy, seed, query = row["policy"], int(row["seed"]), int(row["query"])
        if query > EARLY_BUDGETS[-1]:
            continue
        trial = trials[row["trial_id"]]
        if query in sequences[policy, seed] or trial["split"] != "pool":
            raise ValueError("The early-query log contains a duplicate entry or a held-out choice.")
        sequences[policy, seed][query] = trial

    for policy in analysis.POLICIES:
        for budget in EARLY_BUDGETS:
            values = defaultdict(list)
            for seed in analysis.SEEDS:
                prefix = [sequences[policy, seed][query] for query in range(1, budget + 1)]
                contrasts = [difference(trial) for trial in prefix]
                factor_counts = Counter(sum(bool(change) for change in contrast) for contrast in contrasts)
                values["distinct_signed_contrasts"].append(len(set(contrasts)))
                values["distinct_scenes"].append(len({trial["scene"] for trial in prefix}))
                for factors in (1, 2):
                    values[f"pairs_changing_{factors}_factors"].append(factor_counts[factors])
                for index, feature in enumerate(MODEL_FEATURES):
                    values[f"pairs_changing_{feature}"].append(sum(bool(contrast[index]) for contrast in contrasts))
            for metric, counts in values.items():
                yield "early_query", policy, budget, "all_seeds", metric, mean(counts), len(counts)


def scene_diagnostics(directory, trials):
    """Aggregate held-out loss and accuracy by scene at each recorded budget."""
    values = defaultdict(dict)
    for row in primary_rows(directory / "scenes.csv"):
        key = row["policy"], int(row["budget"]), row["scene"]
        seed = int(row["seed"])
        if seed in values[key]:
            raise ValueError("The scene-level replay contains a duplicate seed.")
        values[key][seed] = row
    scenes = {trial["scene"] for trial in trials.values() if trial["split"] == "test"}
    expected = {(policy, budget, scene) for policy in analysis.POLICIES
                for budget in analysis.BUDGETS for scene in scenes}
    if values.keys() != expected:
        raise ValueError("The scene-level replay does not match the frozen holdout or replay settings.")
    seeds = set(analysis.SEEDS)
    for (policy, budget, scene), by_seed in sorted(values.items()):
        if by_seed.keys() != seeds:
            raise ValueError(f"Incomplete scene-level replay for {scene}, {policy}, budget {budget}.")
        for metric in ("log_loss", "accuracy"):
            scores = [float(row[metric]) for row in by_seed.values()]
            yield "held_out_scene", policy, budget, scene, metric, mean(scores), len(scores)


def failure_diagnostics(primary, trials):
    """Expose the full-fit worst cases and each policy's mean probabilities at budget 24."""
    for row in primary["illustrative_failures"]:
        trial = trials[row["trial_id"]]
        subset = f"{row['scene']} / {trial['id']} / variants {trial['a']} and {trial['b']}"
        for policy, budget, metric in (("Full fit", analysis.BUDGETS[-1], "probability_a_96"),
                                       ("Random", 24, "random_probability_a_24"),
                                       ("D-optimal", 24, "d_optimal_probability_a_24")):
            probability = row[metric] if row["choice_a"] else 1 - row[metric]
            yield "worst_full_fit_trials", policy, budget, subset, "probability_of_observed_choice", probability, ""
        yield "worst_full_fit_trials", "", "", subset, "observed_choice_a", row["choice_a"], ""


def prediction_diagnostics(directory, design, records):
    """Use archived weights to check confident errors and uncertainty across budgets."""
    fits = defaultdict(dict)
    for row in primary_rows(directory / "weights.csv"):
        key = row["policy"], int(row["budget"]), int(row["seed"])
        feature = row["feature"]
        if feature in fits[key]:
            raise ValueError("The weight archive contains a duplicate fit.")
        fits[key][feature] = row

    held_out = analysis.choose_rows(design["trials"], "test")
    differences = analysis.trial_features(held_out)
    choices = analysis.choice_values(held_out, records["test"])
    observed_choice_sign = 2 * choices - 1  # Positive for canonical A, negative for B.
    for policy in analysis.POLICIES:
        for budget in analysis.BUDGETS:
            coefficients = [[fits[policy, budget, seed][feature] for feature in MODEL_FEATURES]
                            for seed in analysis.SEEDS]
            weights = np.array([[float(row["weight"]) for row in fit] for fit in coefficients])
            standard_deviations = np.array([[float(row["laplace_sd"]) for row in fit] for fit in coefficients])
            observed_probabilities = expit((weights @ differences.T) * observed_choice_sign)
            proportion = float((observed_probabilities <= CONFIDENT_ERROR_CUTOFF).mean())
            threshold = f"observed_choice_probability_at_most_{CONFIDENT_ERROR_CUTOFF:.2f}"
            yield "confident_errors", policy, budget, "held_out", threshold, proportion, observed_probabilities.size
            for feature, standard_deviation in zip(MODEL_FEATURES, standard_deviations.mean(axis=0)):
                yield "weight_uncertainty", policy, budget, feature, "mean_laplace_sd", standard_deviation, len(coefficients)


def choice_diagnostics(design, records):
    """Count first-pass low confidence, pacing choices by soundtrack, and repeat agreement."""
    trials = design["trials"]
    def submitted_at(trial):
        response = records[trial["split"]][trial["id"]]
        return choice_archive.saved_time(response)

    ordered = sorted(trials, key=submitted_at)
    confidence = defaultdict(list)
    pacing = defaultdict(list)
    for index, trial in enumerate(ordered):
        response = records[trial["split"]][trial["id"]]
        block = index // design["block_size"] + 1
        factors = sum(bool(change) for change in difference(trial))
        confidence[block, "all_pairs"].append(response["low_confidence"])
        confidence[block, f"{factors}_factor_pairs"].append(response["low_confidence"])
        if (trial["a"] ^ trial["b"]) == PACING_BIT:
            soundtrack = "Bach" if trial["a"] & MUSIC_BIT else "Ambience"
            winner = trial["a"] if response["choice_a"] else trial["b"]
            pacing[trial["split"], trial["scene"], soundtrack].append(bool(winner & PACING_BIT))
    for (block, subset), flags in sorted(confidence.items()):
        yield "low_confidence", "", "", f"block {block} / {subset}", "choices_flagged", sum(flags), len(flags)
    for (split, scene, soundtrack), choices in sorted(pacing.items()):
        subset = f"{split} / {scene} / {soundtrack}"
        yield "pacing_by_soundtrack", "", "", subset, "fast_selected", sum(choices), len(choices)
    for split in ("pool", "test"):
        matches = [records[split][trial["id"]]["choice_a"] == records[split][trial["original"]]["choice_a"]
                   for trial in design["repeats"] if trial["split"] == split and trial["id"] in records[split]]
        yield "delayed_repeats", "", "", split, "agreement", sum(matches), len(matches)


def generate(directory, output, reference_summary=None, judgments_path=None):
    """Validate inputs and publish the three manuscript assets after all render successfully."""
    design = protocol.load_protocol("main")
    summary, primary, records = load_results(directory, design, judgments_path)
    trials = {trial["id"]: trial for trial in design["trials"]}
    losses = learning_data(directory, primary)
    diagnostics = [*query_diagnostics(directory, trials), *scene_diagnostics(directory, trials),
                   *failure_diagnostics(primary, trials), *prediction_diagnostics(directory, design, records),
                   *choice_diagnostics(design, records)]
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".paper-assets-", dir=output) as temporary:
        staging = Path(temporary)
        write_summary(staging / "summary.tex", summary, primary, losses, diagnostics, reference_summary or summary)
        write_curve(staging / "learning-curves.pdf", losses)
        with (staging / "diagnostics.csv").open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(DIAGNOSTIC_COLUMNS)
            writer.writerows(diagnostics)
        # Write the result macros last so an interrupted first build leaves the draft placeholders active.
        for name in ("diagnostics.csv", "learning-curves.pdf", "summary.tex"):
            (staging / name).replace(output / name)


def main():
    """Handle the command line and report input errors without a traceback."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=RESULTS, help="Completed analysis.py evaluate output directory")
    parser.add_argument("--output", type=Path, default=OUTPUT, help="Destination for the manuscript assets")
    args = parser.parse_args()
    try:
        generate(args.results, args.output)
    except (KeyError, OSError, TypeError, ValueError) as error:
        parser.exit(1, f"Paper assets could not be generated: {error}\n")
    print(f"Wrote the paper figure, table inputs, and diagnostics to {args.output.resolve()}.")


if __name__ == "__main__":
    main()

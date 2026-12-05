"""Exploratory diagnostics for the manuscript (not part of the frozen evaluation).

Run from ``study/`` using the archived choices:

    python exploratory.py
    python exploratory.py --judgments results/reference/judgments.csv --output ../final-report/generated

Writes manuscript macros, both diagnostic CSVs and the factor-choice figure to the output folder.
Everything here is exploratory except the pacing-by-soundtrack interaction model, which the
pre-analysis plan specified as an optional secondary analysis. Analyses that read held-out
labels are diagnostics only; none of them feed back into the frozen primary analysis.
"""

import argparse
import csv
from pathlib import Path
from tempfile import TemporaryDirectory

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

import analysis
import choice_archive
from paper_assets import write_stat_lookup
import protocol
from scipy.special import expit

PRIMARY_PRECISION = 1.0
CLIP_SECONDS = 12
FACTOR_BITS = (("Faster recipe", 4), ("Higher saturation", 2), ("Bach soundtrack", 1))
SERIES_COLORS = {"Learning scenes": "#415c8b", "Held-out scenes": "#b85d27"}
REFERENCE = analysis.OUTPUT / "reference"
ASSETS = protocol.ROOT.parent / "final-report" / "generated"


def features(trials, interaction=False):
    """Return canonical A-minus-B feature differences, optionally with a pacing x soundtrack column."""
    x = analysis.trial_features(trials)
    if not interaction:
        return x
    def signed(variant):
        return (1 if variant & 4 else -1) * (1 if variant & 1 else -1)
    return np.column_stack([x, [signed(t["a"]) - signed(t["b"]) for t in trials]])


def labels(trials, choices):
    """Return 1 when the canonical first edit was chosen, else 0."""
    return np.array([choices[t["id"]] for t in trials])


def scores(x, y, weight):
    """Mean log loss and accuracy (0.5 predictions earn half credit) for one weight vector."""
    logits = x @ weight
    return float(analysis.loss_by_trial(logits, y).mean()), float(analysis.accuracy_by_trial(logits, y).mean())


def leave_one_scene_out(pool, choices):
    """Refit on seven learning scenes and score the eighth; return pooled and per-scene losses."""
    losses, hits, per_scene = [], [], {}
    for scene in sorted({t["scene"] for t in pool}):
        train = [t for t in pool if t["scene"] != scene]
        held = [t for t in pool if t["scene"] == scene]
        weight, _ = analysis.fit(features(train), labels(train, choices), PRIMARY_PRECISION)
        logits = features(held) @ weight
        loss = analysis.loss_by_trial(logits, labels(held, choices))
        losses.extend(loss)
        hits.extend(analysis.accuracy_by_trial(logits, labels(held, choices)))
        per_scene[scene] = float(loss.mean())
    return float(np.mean(losses)), float(np.mean(hits)), per_scene


def factor_rates(trials, choices):
    """For each factor, count comparisons where it differs and how often its +1 level was chosen."""
    rates = {}
    for name, bit in FACTOR_BITS:
        differing = [t for t in trials if (t["a"] ^ t["b"]) & bit]
        chose_plus = sum((choices[t["id"]] == 1) == bool(t["a"] & bit) for t in differing)
        rates[name] = (chose_plus, len(differing))
    return rates


def viewing_gaps(design, archive_rows):
    """Seconds between consecutive first-pass submissions; includes intervening breaks."""
    first_pass = {t["id"] for t in design["trials"]}
    stamps = sorted(choice_archive.saved_time(r) for r in archive_rows if r["trial_id"] in first_pass)
    return np.array([(later - earlier).total_seconds() for earlier, later in zip(stamps, stamps[1:])])


def plot_choice_shift(rates_by_split, path):
    """Grouped bars: share of comparisons in which each factor's +1 level was chosen, by split."""
    names = [name for name, _ in FACTOR_BITS]
    positions = np.arange(len(names))
    width = 0.36
    fig, ax = plt.subplots(figsize=(5.5, 2.3), layout="constrained")
    for offset, (split, rates) in zip((-width / 2 - 0.01, width / 2 + 0.01), rates_by_split.items()):
        shares = [rates[name][0] / rates[name][1] for name in names]
        bars = ax.bar(positions + offset, shares, width, color=SERIES_COLORS[split], label=split, zorder=2)
        for bar, name in zip(bars, names):
            ax.annotate(f"{rates[name][0]}/{rates[name][1]}", (bar.get_x() + bar.get_width() / 2, bar.get_height()),
                        xytext=(0, 2), textcoords="offset points", ha="center", va="bottom", fontsize=7.5, color="#191919")
    ax.axhline(0.5, color="#666666", linestyle="--", linewidth=0.8, zorder=1)
    labels = ["Instrumental music" if bit == 1 else name for name, bit in FACTOR_BITS]
    ax.set_xticks(positions, labels, fontsize=8.5)
    ax.set_ylim(0, 1.08)
    ax.set_yticks([0, 0.25, 0.5, 0.75, 1.0], ["0%", "25%", "50%", "75%", "100%"], fontsize=8)
    ax.set_ylabel("Chose the +1 level", fontsize=8.5)
    ax.grid(axis="y", color="#dddddd", linewidth=0.5, zorder=0)
    ax.spines[["top", "right"]].set_visible(False)
    fig.legend(frameon=False, fontsize=8, loc="outside upper center", ncol=2)
    fig.savefig(path, metadata={"CreationDate": None, "ModDate": None})
    plt.close(fig)


def interaction_replay(pool, test, choices, destination):
    """Replay the four-weight secondary model at every frozen budget, prior and matched seed."""
    base_pool = features(pool)
    x_pool, x_test = features(pool, True), features(test, True)
    y_pool, y_test = labels(pool, choices), labels(test, choices)
    scene_masks = {scene: np.array([t["scene"] == scene for t in test])
                   for scene in sorted({t["scene"] for t in test})}
    rows, summaries = [], {}
    for precision in analysis.PRECISIONS:
        final_fit = analysis.fit(x_pool, y_pool, precision)
        def fit_full(x, y):
            # Both policies must reveal all original labels at budget 96 in canonical order.
            if not np.array_equal(x, x_pool) or not np.array_equal(y, y_pool):
                raise ValueError("Secondary replay did not reveal the full canonical learning set.")
            return final_fit

        seed_contrasts = []
        budget24_probs = {policy: [] for policy in analysis.POLICIES}
        for seed in analysis.SEEDS:
            # The three shared warm-start queries isolate the original treatment factors.
            starts = analysis.shared_starts(base_pool, seed)
            losses = {}
            for policy in analysis.POLICIES:
                fits, _ = analysis.replay_once(x_pool, y_pool.__getitem__, precision, seed, policy, starts, fit_full)
                losses[policy] = []
                for budget in analysis.BUDGETS:
                    weight, hessian = fits[budget]
                    logits = x_test @ weight
                    loss = analysis.loss_by_trial(logits, y_test)
                    hits = analysis.accuracy_by_trial(logits, y_test)
                    row = {"precision": precision, "seed": seed, "policy": policy, "budget": budget,
                           "log_loss": float(loss.mean()), "accuracy": float(hits.mean())}
                    for scene, mask in scene_masks.items():
                        row[f"log_loss:{scene}"] = float(loss[mask].mean())
                        row[f"accuracy:{scene}"] = float(hits[mask].mean())
                    sd = np.sqrt(np.diag(np.linalg.solve(hessian, np.eye(len(weight)))))
                    for name, w, s in zip(("recipe", "saturation", "soundtrack", "recipe_x_soundtrack"), weight, sd):
                        row[f"weight:{name}"] = float(w)
                        row[f"laplace_sd:{name}"] = float(s)
                    rows.append(row)
                    losses[policy].append(row["log_loss"])
                    if budget == 24:
                        budget24_probs[policy].append(expit(logits))
            seed_contrasts.append(np.mean(np.subtract(losses["Random"][:-1], losses["D-optimal"][:-1])))
        weight = final_fit[0]
        final_logits = x_test @ weight
        loss, accuracy = scores(x_test, y_test, weight)
        summary = {"random_minus_d_optimal": float(np.mean(seed_contrasts)), "full_log_loss": loss,
                   "full_accuracy": accuracy, "pacing_x_soundtrack_weight": float(weight[-1])}
        for index in np.argsort(-analysis.loss_by_trial(final_logits, y_test))[:3]:
            key = "worst:" + test[index]["id"]
            summary[f"{key}:choice_a"] = int(y_test[index])
            summary[f"{key}:full_probability_a"] = float(expit(final_logits[index]))
            for policy, probabilities in budget24_probs.items():
                summary[f"{key}:{policy}_probability_a_at_24"] = float(np.mean(np.asarray(probabilities)[:, index]))
        summaries[precision] = summary
    analysis.write_table(destination, rows)
    return summaries


def generate(judgments, output):
    """Build the post-study diagnostics and prespecified interaction analysis in isolation."""
    design = protocol.load_protocol("main")
    records = choice_archive.validated_records(design, judgments)
    choices = {key: row["choice_a"] for split in records.values() for key, row in split.items()}
    with judgments.open(newline="", encoding="utf-8") as stream:
        archive_rows = list(csv.DictReader(stream))
    pool = analysis.choose_rows(design["trials"], "pool")
    test = analysis.choose_rows(design["trials"], "test")
    x_pool, y_pool, x_test, y_test = features(pool), labels(pool, choices), features(test), labels(test, choices)

    weight, _ = analysis.fit(x_pool, y_pool, PRIMARY_PRECISION)
    test_only, _ = analysis.fit(x_test, y_test, PRIMARY_PRECISION)  # diagnostic only: reads held-out labels
    loso_loss, loso_acc, per_scene = leave_one_scene_out(pool, choices)
    rates = {"Learning scenes": factor_rates(pool, choices), "Held-out scenes": factor_rates(test, choices)}
    gaps = viewing_gaps(design, archive_rows)
    repeat = analysis.repeat_summary(design, records)
    rows = []
    def add(section, metric, value, note=""):
        rows.append({"section": section, "metric": metric, "value": value, "note": note})

    for name, (x, y, w) in {"in_sample": (x_pool, y_pool, weight), "held_out": (x_test, y_test, weight)}.items():
        loss, acc = scores(x, y, w)
        add(name, "log_loss", loss)
        add(name, "accuracy", acc)
    add("leave_one_scene_out", "log_loss", loso_loss, "8 learning scenes")
    add("leave_one_scene_out", "accuracy", loso_acc, "8 learning scenes")
    for scene, loss in per_scene.items():
        add("leave_one_scene_out", f"log_loss:{scene}", loss)
    for split, split_rates in rates.items():
        for name, (k, n) in split_rates.items():
            add("choice_rate", f"{split}:{name}", k / n, f"{k}/{n}")
    for name, learn, held in zip((n for n, _ in FACTOR_BITS), weight, test_only):
        add("weights", f"learning:{name}", float(learn))
        add("weights", f"held_out_only:{name}", float(held), "exploratory; uses held-out labels")
    add("viewing", "first_pass_gaps", len(gaps))
    add("viewing", "min_gap_s", float(gaps.min()))
    add("viewing", "median_gap_s", float(np.median(gaps)), f"{len(gaps)} first-pass gaps")
    add("viewing", "gaps_below_two_clips", int((gaps < 2 * CLIP_SECONDS).sum()), f"< {2 * CLIP_SECONDS} s")
    add("viewing", "gaps_below_15s", int((gaps < 15).sum()))
    if repeat["observed"]:
        agreement = repeat["agreements"] / repeat["observed"]
        add("repeats", "observed_agreement", agreement, f"{repeat['agreements']}/{repeat['observed']}")
        if agreement >= 0.5:
            # For homogeneous independent symmetric flips of a stable binary preference, a=p²+(1-p)².
            latent_agreement = (1 + np.sqrt(2 * agreement - 1)) / 2
            add("repeats", "latent_preference_agreement_under_symmetric_flips", float(latent_agreement),
                "Illustrative assumption-dependent transformation; no empirical upper bound.")

    simulated = protocol.read_json(REFERENCE / "synthetic-summary.json")
    if simulated["synthetic"] is not True or (simulated["pool_n"], simulated["test_n"]) != (len(pool), len(test)):
        raise ValueError("The synthetic verification must identify a simulation using the study-sized pool.")
    simulation = {row["precision"]: row for row in simulated["sensitivity"]}
    for precision, summary in simulation.items():
        for key in ("random_minus_d_optimal", "full_log_loss", "full_accuracy"):
            add("synthetic", f"{precision:g}:{key}", summary[key], "One synthetic label draw, seed 7482")

    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output) as temporary:
        staging = Path(temporary)
        interactions = interaction_replay(pool, test, choices, staging / "interaction-replay.csv")
        interaction = interactions[PRIMARY_PRECISION]
        for precision, summary in interactions.items():
            for metric, value in summary.items():
                add("interaction_model", f"{precision:g}:{metric}", value, "PAP secondary model")
        train_loss, train_acc = scores(x_pool, y_pool, weight)
        stats = {
            "trainLoss": f"{train_loss:.3f}", "trainAcc": f"{100 * train_acc:.1f}",
            "losoLoss": f"{loso_loss:.3f}", "losoAcc": f"{100 * loso_acc:.1f}",
            "losoAbove": sum(loss > np.log(2) for loss in per_scene.values()),
            "holdWeights": ", ".join(f"{value:.2f}" for value in test_only),
            "interactionWeight": f"{interaction['pacing_x_soundtrack_weight']:.2f}",
            "interactionLoss": f"{interaction['full_log_loss']:.3f}",
            "interactionContrast": f"{interaction['random_minus_d_optimal']:.4f}",
            "gapCount": len(gaps), "gapMedian": f"{np.median(gaps):g}",
            "gapUnder24": int((gaps < 2 * CLIP_SECONDS).sum()), "gapUnder15": int((gaps < 15).sum()),
            "gapMin": f"{gaps.min():g}", "simLoss": f"{simulation[1]['full_log_loss']:.3f}",
            "simAcc": f"{100 * simulation[1]['full_accuracy']:.1f}",
        }
        for precision, key in ((1, "simPrimary"), (0.1, "simWeak"), (10, "simStrong")):
            stats[key] = f"{simulation[precision]['random_minus_d_optimal']:.3f}"
        analysis.write_table(staging / "exploratory.csv", rows)
        with plt.rc_context({"pdf.fonttype": 42}):
            plot_choice_shift(rates, staging / "choice-shift.pdf")
        write_stat_lookup(staging / "exploratory.tex", "ExploreStat", stats)
        for asset in staging.iterdir():
            asset.replace(output / asset.name)


def main():
    """Generate all secondary outputs from the validated reference choices or an explicit archive."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--judgments", type=Path, default=REFERENCE / "judgments.csv")
    parser.add_argument("--output", type=Path, default=ASSETS)
    args = parser.parse_args()
    generate(args.judgments, args.output)
    print(f"Wrote diagnostic tables, LaTeX values and factor-choice figure to {args.output.resolve()}.")


if __name__ == "__main__":
    main()

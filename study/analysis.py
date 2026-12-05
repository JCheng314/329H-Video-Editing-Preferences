"""Replay learning policies on synthetic or frozen, completed preference data."""

import argparse
import csv
import hashlib
import json
from pathlib import Path
from time import perf_counter

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy.linalg import cho_factor, cho_solve
from scipy.optimize import minimize
from scipy.special import expit

import judgments
import protocol

ROOT = protocol.ROOT
OUTPUT = ROOT / "results"
SEAL = protocol.PROTOCOL_DIR / "evaluation-freeze.json"
BUDGETS = (6, 12, 24, 48, 72, 96)
PRECISIONS = (1.0, 0.1, 10.0)
SEEDS = range(50)
FEATURES = ("Pacing", "Saturation", "Music")
POLICIES = ("Random", "D-optimal")
BEST_BREAKDOWN_BUDGET = 24
SOLVER_TOLERANCE = 1e-6


def model_terms(x, y, precision):
    def loss(w):
        score = x @ w
        return np.logaddexp(0.0, np.where(y == 1, -score, score)).sum() + 0.5 * precision * (w @ w)

    def gradient(w):
        return x.T @ (expit(x @ w) - y) + precision * w

    def hessian(w):
        score = x @ w
        variance = expit(score) * expit(-score)
        return precision * np.eye(x.shape[1]) + (x.T * variance) @ x

    return loss, gradient, hessian


def refine_fit(loss, gradient, hessian, weight):
    """Polish a trust-region result when the objective change hits floating-point precision."""
    for _ in range(50):
        g = gradient(weight)
        residual = np.linalg.norm(g, ord=np.inf)
        if residual <= SOLVER_TOLERANCE:
            break
        step = cho_solve(cho_factor(hessian(weight), lower=True), g)
        decrease = float(g @ step)
        base = loss(weight)
        rounding = 8 * np.spacing(max(1.0, abs(base)))
        for backtracks in range(25):
            scale = 0.5 ** backtracks
            candidate = weight - scale * step
            candidate_loss = loss(candidate)
            if (candidate_loss <= base - 1e-4 * scale * decrease
                    or (abs(candidate_loss - base) <= rounding
                        and np.linalg.norm(gradient(candidate), ord=np.inf) < residual)):
                weight = candidate
                break
        else:
            break
    return weight


def fit(x, y, precision, start=None):
    loss, gradient, hessian = model_terms(x, y, precision)
    start = np.zeros(x.shape[1]) if start is None else start
    result = minimize(loss, start, method="trust-exact", jac=gradient, hess=hessian, options={"gtol": 1e-9})
    w = result.x if np.all(np.isfinite(result.x)) else start
    if np.linalg.norm(gradient(w), ord=np.inf) > SOLVER_TOLERANCE:
        w = refine_fit(loss, gradient, hessian, w)
    if not np.all(np.isfinite(w)) or np.linalg.norm(gradient(w), ord=np.inf) > SOLVER_TOLERANCE:
        raise RuntimeError(f"Preference fit did not converge: {result.message}")
    return w, hessian(w)


def acquisition(candidate_x, weight, precision_matrix):
    score = candidate_x @ weight
    variance = expit(score) * expit(-score)
    solved = cho_solve(cho_factor(precision_matrix, lower=True), candidate_x.T).T
    return np.log1p(variance * np.sum(candidate_x * solved, axis=1))


def loss_by_trial(logits, y):
    return np.logaddexp(0.0, np.where(y == 1, -logits, logits))


def accuracy_by_trial(logits, y):
    probabilities = expit(logits)
    return np.where(probabilities == 0.5, 0.5, ((probabilities > 0.5) == (y == 1)).astype(float))


def trial_features(trials):
    return np.asarray([protocol.feature_difference(trial["a"], trial["b"]) for trial in trials], dtype=float)


def replay_once(x, label, precision, seed, policy, starts, final_fit):
    rng = np.random.default_rng(np.random.SeedSequence([protocol.DESIGN_SEED, seed, POLICIES.index(policy) + 1]))
    acquired, revealed, checkpoints = [], [], {}
    available = np.ones(len(x), dtype=bool)
    weight, precision_matrix = None, None
    for budget in range(1, len(x) + 1):
        if budget <= len(starts):
            next_index = starts[budget - 1]
        else:
            candidates = np.flatnonzero(available)
            if policy == "Random":
                next_index = int(rng.choice(candidates))
            else:
                scores = acquisition(x[candidates], weight, precision_matrix)
                ties = candidates[np.isclose(scores, scores.max(), atol=1e-12, rtol=1e-10)]
                next_index = int(rng.choice(ties))
        if not available[next_index]:
            raise AssertionError("A comparison was queried twice.")
        available[next_index] = False
        acquired.append(next_index)
        revealed.append(label(next_index))
        order = np.argsort(acquired)
        known_x = x[np.asarray(acquired)[order]]
        known_y = np.asarray(revealed)[order]
        if budget == len(x):
            # Canonical row order and a common zero start make this a deterministic fit.
            weight, precision_matrix = final_fit(known_x, known_y)
        else:
            weight, precision_matrix = fit(known_x, known_y, precision, weight)
        if budget in BUDGETS:
            checkpoints[budget] = (weight, precision_matrix)
    return checkpoints, acquired


def shared_starts(x, seed):
    rng = np.random.default_rng(np.random.SeedSequence([protocol.DESIGN_SEED, seed, 0]))
    singleton = np.count_nonzero(x, axis=1) == 1
    return [int(rng.choice(np.flatnonzero(singleton & (x[:, dim] != 0)))) for dim in range(x.shape[1])]


def choose_rows(trials, split):
    return sorted((trial for trial in trials if trial["split"] == split), key=lambda trial: trial["id"])


def choice_values(trials, records):
    return np.asarray([records[trial["id"]]["choice_a"] for trial in trials], dtype=int)


def write_table(path, entries):
    if not entries:
        return
    with path.open("w", newline="", encoding="utf-8") as stream:
        output = csv.DictWriter(stream, fieldnames=list(entries[0]))
        output.writeheader()
        output.writerows(entries)


def compare(design, pool_records, test_records, out, *, synthetic):
    start = perf_counter()
    treatment = design.get("audio_treatment")
    features = ("Editing recipe", "Saturation", "Soundtrack") if treatment == protocol.AMBIENCE_VS_MUSIC else (
        (*FEATURES[:2], "Soundtrack") if treatment == protocol.ORIGINAL_VS_MUSIC else FEATURES)
    pool = choose_rows(design["trials"], "pool")
    test = choose_rows(design["trials"], "test")
    if (len(pool), len(test)) != (96, 48):
        raise ValueError("Evaluation requires all 96 pool and 48 test comparisons.")
    x_pool = trial_features(pool)
    x_test = trial_features(test)
    y_test = choice_values(test, test_records)
    scene_names = sorted({trial["scene"] for trial in test})
    scene_masks = {scene: np.array([trial["scene"] == scene for trial in test]) for scene in scene_names}

    out.mkdir(parents=True, exist_ok=True)
    learning_rows, scene_rows, query_rows, weight_rows, contrast_rows = [], [], [], [], []
    summaries = []
    for precision in PRECISIONS:
        effects = []
        final_cache = {}

        def fit_final(x, y):
            solved = fit(x, y, precision)
            if "fit" not in final_cache:
                final_cache.update(fit=solved, y=y.copy())
            elif not np.array_equal(y, final_cache["y"]):
                raise AssertionError("The all-label fits had different revealed choices.")
            return solved

        def reveal(index):
            return pool_records[pool[index]["id"]]["choice_a"]

        predicted = {policy: [] for policy in POLICIES}
        for seed in SEEDS:
            starts = shared_starts(x_pool, seed)
            seed_losses = {}
            final_predictions = []
            for policy in POLICIES:
                checkpoints, order = replay_once(x_pool, reveal, precision, seed, policy, starts, fit_final)
                query_rows.extend({"precision": precision, "seed": seed, "policy": policy, "query": query + 1,
                                   "trial_id": pool[index]["id"]} for query, index in enumerate(order))
                losses = []
                for budget in BUDGETS:
                    w, h = checkpoints[budget]
                    logits = x_test @ w
                    per_loss = loss_by_trial(logits, y_test)
                    per_accuracy = accuracy_by_trial(logits, y_test)
                    losses.append(float(per_loss.mean()))
                    learning_rows.append({"precision": precision, "seed": seed, "policy": policy, "budget": budget,
                                          "log_loss": losses[-1], "accuracy": float(per_accuracy.mean())})
                    for scene, mask in scene_masks.items():
                        scene_rows.append({"precision": precision, "seed": seed, "policy": policy, "budget": budget,
                                           "scene": scene, "log_loss": float(per_loss[mask].mean()),
                                           "accuracy": float(per_accuracy[mask].mean())})
                    sd = np.sqrt(np.diag(cho_solve(cho_factor(h, lower=True), np.eye(len(w)))))
                    for name, coefficient, uncertainty in zip(features, w, sd):
                        weight_rows.append({"precision": precision, "seed": seed, "policy": policy, "budget": budget,
                                            "feature": name, "weight": float(coefficient), "laplace_sd": float(uncertainty)})
                    if budget == 96:
                        final_predictions.append(expit(logits))
                    if budget == BEST_BREAKDOWN_BUDGET:
                        predicted[policy].append(expit(logits))
                seed_losses[policy] = losses
            if not np.array_equal(*final_predictions):
                raise AssertionError("Both policies must predict identically at the full budget.")
            differences = np.asarray(seed_losses["Random"]) - np.asarray(seed_losses["D-optimal"])
            mean_contrast = float(differences[:-1].mean())
            effects.append(mean_contrast)
            contrast_rows.extend({"precision": precision, "seed": seed, "budget": budget, "random_minus_d_optimal": float(effect)}
                                 for budget, effect in zip(BUDGETS, differences))
        weight, hessian = final_cache["fit"]
        final_sd = np.sqrt(np.diag(cho_solve(cho_factor(hessian, lower=True), np.eye(len(weight)))))
        mean_predictions = {policy: np.mean(probs, axis=0) for policy, probs in predicted.items()}
        final_logits = x_test @ weight
        worst = np.argsort(-loss_by_trial(final_logits, y_test))[:3]
        failures = [{"trial_id": test[index]["id"], "scene": test[index]["scene"], "choice_a": int(y_test[index]),
                     "probability_a_96": float(expit(final_logits[index])),
                     "random_probability_a_24": float(mean_predictions["Random"][index]),
                     "d_optimal_probability_a_24": float(mean_predictions["D-optimal"][index])} for index in worst]
        summaries.append({"precision": precision, "random_minus_d_optimal": float(np.mean(effects)),
                          "seed_contrast_10th_90th": list(np.quantile(effects, [0.10, 0.90])),
                          "full_log_loss": float(loss_by_trial(final_logits, y_test).mean()),
                          "full_accuracy": float(accuracy_by_trial(final_logits, y_test).mean()),
                          "weights": {name: {"weight": float(value), "laplace_sd": float(sd)}
                                      for name, value, sd in zip(features, weight, final_sd)},
                          "illustrative_failures": failures})
        print(f"Completed precision {precision:g} for {len(SEEDS)} matched seeds.", flush=True)

    write_table(out / "learning.csv", learning_rows)
    write_table(out / "scenes.csv", scene_rows)
    write_table(out / "queries.csv", query_rows)
    write_table(out / "weights.csv", weight_rows)
    write_table(out / "contrasts.csv", contrast_rows)
    plot_learning(learning_rows, out / "learning-curves.pdf", synthetic)
    result = {"study_design": design["design_id"], "synthetic": synthetic,
              "audio_treatment": design.get("audio_treatment", protocol.SILENCE_VS_MUSIC),
              "pool_n": len(pool), "test_n": len(test),
              "test_scene_n": len(scene_names), "seeds": len(SEEDS), "budgets": BUDGETS,
              "baseline_log_loss": float(np.log(2.0)), "baseline_accuracy": 0.5,
              "full_budget_equal": True, "runtime_s": perf_counter() - start, "sensitivity": summaries}
    return result


def plot_learning(rows, output, synthetic):
    fig, axes = plt.subplots(1, 3, figsize=(11.2, 3.35), sharey=True, layout="constrained")
    for ax, precision in zip(axes, PRECISIONS):
        for policy, color in zip(POLICIES, ("#5b5972", "#00665c")):
            samples = np.array([[row["log_loss"] for row in rows if row["precision"] == precision
                                 and row["policy"] == policy and row["budget"] == budget] for budget in BUDGETS])
            lower, upper = np.quantile(samples, [0.10, 0.90], axis=1)
            ax.fill_between(BUDGETS, lower, upper, color=color, alpha=0.18, edgecolor="none")
            ax.plot(BUDGETS, samples.mean(axis=1), "o-", color=color, label=policy, markersize=4)
        ax.axhline(np.log(2.0), color="#777777", linestyle="--", linewidth=1, label="50/50 baseline")
        ax.set_title(f"Prior precision {precision:g}")
        ax.set_xlabel("Learning judgments")
        ax.set_xticks(BUDGETS)
        ax.grid(axis="y", color="#dddddd", linewidth=0.5)
    axes[0].set_ylabel("Held-out log loss (lower is better)")
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="outside lower center", ncol=3, frameon=False)
    if synthetic:
        fig.suptitle("Synthetic verification only")
    fig.savefig(output, metadata={"CreationDate": None, "ModDate": None})
    fig.savefig(output.with_suffix(".png"), dpi=230)
    plt.close(fig)


def source_hashes():
    names = ("analysis.py", "judgments.py", "protocol.py")
    return {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in names}


def freeze_evaluation():
    design = protocol.load_protocol("main")
    record = {"design_id": design["design_id"], "source_sha256": source_hashes()}
    if SEAL.is_file():
        if any(protocol.read_json(SEAL)[key] != value for key, value in record.items()):
            raise ValueError("The evaluation freeze already exists for different source files or a different design.")
    else:
        protocol.write_json(SEAL, {**record, "frozen_at": judgments.now_iso()})
    return design


def require_evaluation_freeze(design):
    if not SEAL.is_file():
        raise ValueError("Freeze the evaluation code before opening the test labels.")
    seal = protocol.read_json(SEAL)
    if seal["design_id"] != design["design_id"] or seal["source_sha256"] != source_hashes():
        raise ValueError("The evaluation code or protocol differs from its frozen record.")


def study_records(design):
    require_evaluation_freeze(design)
    records = {}
    for split, expected in (("pool", 96), ("test", 48)):
        picked = {trial["id"] for trial in choose_rows(design["trials"], split)}
        saved = judgments.completed(split, design["design_id"])
        if len(picked & set(saved)) != expected:
            raise ValueError(f"Collection is incomplete. Need all {expected} {split} choices.")
    for split in ("pool", "test"):
        records[split] = judgments.choices(split, design["design_id"])
    return records


def archived_records(design, path):
    require_evaluation_freeze(design)
    valid = {trial["id"]: trial for trial in design["trials"] + design["repeats"]}
    records = {"pool": {}, "test": {}}
    with path.open(newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            identifier = row["trial_id"]
            split = row["split"]
            if (row["design_id"] != design["design_id"] or identifier not in valid
                    or valid[identifier]["split"] != split or identifier in records[split]):
                raise ValueError("The judgment archive does not match the frozen trial manifest.")
            choice, confidence = int(row["choice_a"]), int(row["low_confidence"])
            if choice not in (0, 1) or confidence not in (0, 1):
                raise ValueError("The judgment archive has an invalid choice or confidence flag.")
            records[split][identifier] = {"trial_id": identifier, "choice_a": choice, "low_confidence": confidence,
                                          "recorded_at": row["recorded_at"]}
    if any(trial["id"] not in records[trial["split"]] for trial in design["trials"]):
        raise ValueError("The archive must include every first-pass choice.")
    return records


def repeat_summary(design, records):
    trials = design["repeats"]
    matches = []
    for trial in trials:
        rows = records[trial["split"]]
        if trial["id"] in rows:
            matches.append(rows[trial["id"]]["choice_a"] == rows[trial["original"]]["choice_a"])
    return {"planned": len(trials), "observed": len(matches), "agreements": sum(matches),
            "fraction": float(np.mean(matches)) if matches else None}


def synthetic_example():
    # Source paths are inert placeholders for building the same trial structure.
    source = {"file": "analysis.py", "start": 0}
    scenes = [{"id": f"synthetic-{i:02}", "group": f"synthetic-{i:02}", "pilot": i >= 12,
               "shots": [source, source]} for i in range(14)]
    design = protocol.build_study({"music": source, "scenes": scenes}, "synthetic")
    rng = np.random.default_rng(7482)
    weights = np.array([0.55, -0.4, 0.3])
    records = {}
    out = OUTPUT / "synthetic"
    out.mkdir(parents=True, exist_ok=True)
    for split in ("pool", "test"):
        trials = choose_rows(design["trials"], split)
        probabilities = expit(trial_features(trials) @ weights)
        values = (rng.uniform(size=len(trials)) < probabilities).astype(int)
        records[split] = {trial["id"]: {"choice_a": int(y)} for trial, y in zip(trials, values)}
    return design, records["pool"], records["test"], out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("synthetic", "freeze", "evaluate"))
    parser.add_argument("--judgments", type=Path, help="A versioned choice CSV from a completed study")
    args = parser.parse_args()
    if args.judgments and args.action != "evaluate":
        parser.error("--judgments is only available for evaluation")
    try:
        if args.action == "freeze":
            design = freeze_evaluation()
            print(f"Evaluation for study {design['design_id'][:12]} is frozen.")
        elif args.action == "synthetic":
            design, pool, test, out = synthetic_example()
            result = compare(design, pool, test, out, synthetic=True)
            protocol.write_json(out / "summary.json", result)
            print(f"Synthetic replay verified in {result['runtime_s']:.1f} seconds.")
        else:
            design = protocol.load_protocol("main")
            records = archived_records(design, args.judgments) if args.judgments else study_records(design)
            out = OUTPUT / "study"
            result = compare(design, records["pool"], records["test"], out, synthetic=False)
            result["repeats"] = repeat_summary(design, records)
            result["low_confidence"] = {split: sum(split_records[trial["id"]]["low_confidence"] for trial in
                                                    choose_rows(design["trials"], split))
                                        for split, split_records in records.items()}
            protocol.write_json(out / "summary.json", result)
            rows = [{"design_id": design["design_id"], "split": split, **row} for split, split_records in records.items()
                    for row in split_records.values()]
            write_table(out / "judgments.csv", rows)
            print(f"Study replay complete in {result['runtime_s']:.1f} seconds.")
    except (KeyError, OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()

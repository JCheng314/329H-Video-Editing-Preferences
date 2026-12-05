# Guide to the frozen study code

The three files below connect an edit's displayed side to its recorded choice and to the paper's held-out score. Their source bytes are part of the evaluation record. Even a docstring edit changes the SHA-256 digest. This external guide describes the functions in the sealed versions. For the single-command manuscript replay, see the [study README](README.md).

## Verify the two seals

From `study/`, save the following as a Python snippet or paste it into a Python session. It reads local files with the standard library. The earlier record uses the archived copy of `analysis.py`. The two records identify the same trial design and the same judgment and protocol modules. The [readiness record](protocol/evaluation-readiness.md) documents when the optimizer refinement entered the analysis.

```python
import hashlib
import json
from pathlib import Path

records = (
    ("protocol/evaluation-freeze-pre-optimizer-fix.json", "protocol/archive/analysis-pre-optimizer-fix.py"),
    ("protocol/evaluation-freeze.json", "analysis.py"),
)
for record_name, analysis_source in records:
    record = json.loads(Path(record_name).read_text(encoding="utf-8"))
    for name, expected in record["source_sha256"].items():
        source = Path(analysis_source if name == "analysis.py" else name)
        actual = hashlib.sha256(source.read_bytes()).hexdigest()
        if actual != expected:
            raise ValueError(f"{source} differs from {record_name}")
        print(record_name, source, actual)
```

The replay also validates the contents of `protocol/study.json` against its design identifier. The hashes establish source identity. The public seal records express event time in elapsed seconds relative to the first saved first-pass choice. The [readiness timeline](protocol/evaluation-readiness.md) uses that same clock.

In the public choice tables, `elapsed_seconds` preserves submission order and all between-choice intervals. The native collection files store timezone-qualified `recorded_at` values. The [archive reader](choice_archive.py) supports both forms. For a public table it briefly passes the exact duration string through the sealed evaluator's required time field. That evaluator treats the field as opaque. The archive reader restores its elapsed-time meaning for analyses that sort or subtract times. The [reproduction check](reproduce_check.py) compares every evaluator-exported field with its input, including the complete time string.

## Design and trial preparation

[protocol.py](protocol.py) defines the scene splits, comparison templates, displayed sides, and repeat links. Each variant is an integer from 0 through 7. Bits 4, 2 and 1 select fast pacing, vivid saturation and music, respectively. In each template, the lower variant ID is canonical A. Display orientation is stored separately in `left_is_a`.

| Function | Inputs, result and relevant checks |
| --- | --- |
| `read_json(path)` | Read a UTF-8 JSON file and return the decoded Python value. |
| `write_json(path, value)` | Create missing parents, serialize to a neighboring temporary file, and replace the target after writing completes. |
| `fingerprint(value)` | Return the SHA-256 hex digest of the compact, key-sorted UTF-8 JSON representation. This is how structured trial designs receive stable IDs. |
| `feature_difference(a, b)` | Return the three signed feature differences in recipe, saturation and soundtrack order. An attribute present in B alone yields −2. One present in A alone yields +2. |
| `rendered_path(scene, variant)` | Build the expected path to the scene's numbered MP4 under `rendered/`. |
| `make_trial(scene, variants, split, rng, *, original=None)` | Use a canonical variant pair to construct one trial. Hash the scene/pair key into its ID and draw which side shows A. A repeat uses a distinct key and links to the original ID. |
| `validate_sources(manifest, require_main)` | Validate the audio treatment, scene names, groups, shot counts, phase counts and pilot separation. Check selected source paths are nonempty files under the study root with finite, nonnegative start times. Return the sorted pilot and main scene lists. |
| `held_out_scene_ids(main, seed)` | Enumerate possible four-scene holdouts that preserve every source group. Choose one using the design seed's split-specific random stream. Raise an error if there are no candidates. |
| `build_pilot(manifest, seed)` | Build three comparisons in each of two pilot scenes, randomize display sides and order, and return the checksummed pilot design. The default seed is 329. |
| `build_study(manifest, pilot_id, seed)` | Construct 12 comparisons in each of 12 main scenes, including four held-out scenes. Select one linked repeat per scene. Use separate random streams for orientation, repeat selection and first-pass order. Return the trial manifest with its design ID, pilot ID and default scheduling settings. |
| `load_protocol(phase)` | Read the pilot or main manifest, recompute its fingerprint with the ID field omitted, and return the design if its stored ID agrees. |
| `prepare_pilot()` | Read the source manifest, build the pilot, require all eight rendered versions for each pilot scene, and save `protocol/pilot.json`. |
| `freeze_study(pilot_id)` | Build the main design and save `protocol/study.json` on first freeze. A repeat call accepts the same design ID and raises on a different existing design. |

## Response storage

[judgments.py](judgments.py) uses separate SQLite files for the pilot, learning pool and test. A choice has a compound key consisting of design ID and trial ID. `choice_a` records the canonical result. The interface may have shown that edit on either side.

| Function | Inputs, result and relevant checks |
| --- | --- |
| `now_iso()` | Return the current time as a UTC ISO-8601 string at second resolution. |
| `database_path(split)` | Map `pilot`, `pool` or `test` to its file in `judgments/`. Reject unknown split names. |
| `read_rows(split, query, parameters)` | Open an existing database read-only, execute the parameterized query and return rows as dictionaries. Return an empty list when no database exists. |
| `write(split, query, parameters)` | Create the directory and tables as needed, execute a parameterized write in a transaction and return the affected-row count. |
| `completed(split, design_id)` | Retrieve trial IDs and their recorded timestamps for progress checks. |
| `issues(split, design_id)` | Count recorded issue reports per trial for the given split and design. |
| `choices(split, design_id)` | Return a trial-ID lookup with each canonical choice, confidence flag and timestamp. |
| `record_choice(design_id, trial, side, low_confidence)` | Validate the display side and Boolean confidence flag. A left choice selects A exactly when `left_is_a` is true. Insert the canonical choice once. A duplicate retains the first saved record. |
| `record_issue(design_id, trial, detail)` | Append a timestamped playback or trial issue. Multiple reports for the same trial are allowed. |
| `pilot_feedback(design_id)` | Return the stored pilot checklist record, or `None` when it is absent. |
| `record_pilot_feedback(design_id, checks, note)` | Save the first checklist for this pilot design, with the note and the approval flag obtained from all check values. |

## Fitting, acquisition and scoring

[analysis.py](analysis.py) uses a fixed feature matrix `x` with one row per comparison and one column per modeled attribute. The primary model has three columns. The matching binary vector `y` is 1 for canonical A and 0 for B. The fitted vector `w` has one weight per column. `precision` is the positive scalar Gaussian prior precision. A `logit` is the fitted log odds of choosing A for one comparison.

| Function | Inputs, result and relevant checks |
| --- | --- |
| `model_terms(x, y, precision)` | Bind the data and prior and return three functions for the penalized logistic objective, its gradient and its Hessian. |
| `model_terms.loss(w)` | Sum the negative log probabilities of the observed choices and add half the prior precision times the sum of squared weights. Uses a stable log-sum-exp evaluation. |
| `model_terms.gradient(w)` | Return a vector with one derivative per weight. Each comparison contributes its signed feature vector times the fitted probability of A minus the observed indicator. The prior adds `precision * w`. |
| `model_terms.hessian(w)` | Return the square weight-curvature matrix. Each comparison contributes its feature-vector outer product weighted by the fitted Bernoulli variance. The prior adds positive precision along the diagonal. |
| `refine_fit(loss, gradient, hessian, weight)` | Polish a candidate weight vector with Newton steps. Backtracking accepts sufficient objective improvement or an improvement in gradient magnitude when objective values are indistinguishable at machine precision. Return the final candidate for validation. |
| `fit(x, y, precision, start=None)` | Fit weights with SciPy's `trust-exact` solver targeting gradient tolerance `1e-9`. Use zero weights or the supplied warm start. Invoke refinement if needed, require finite weights and maximum absolute gradient at most `1e-6`, and return the weights and Hessian. |
| `acquisition(candidate_x, weight, precision_matrix)` | Return each candidate's local gain in log determinant. It combines fitted Bernoulli variance with directional uncertainty computed by a Cholesky solve using the positive-definite current precision matrix. |
| `loss_by_trial(logits, y)` | Return the negative natural logarithm of each observed choice probability using a numerically stable expression. Lower loss means more probability was assigned to that choice. |
| `accuracy_by_trial(logits, y)` | Return a score per trial. Correct predictions earn 1, incorrect predictions earn 0, and probabilities exactly equal to one half earn half credit. |
| `trial_features(trials)` | Stack the frozen canonical feature difference from each trial into a floating-point matrix in the supplied row order. |
| `replay_once(x, label, precision, seed, policy, starts, final_fit)` | Reveal learning labels through the callback `label` one comparison at a time. After shared starts, select uniformly or from the candidates tied for the largest D-optimal score. Refit in canonical row order and use `final_fit` at the full pool. Return budget-indexed fits and the query order. |
| `shared_starts(x, seed)` | Use a seed-specific common random stream to select one single-factor comparison per feature. The learning design must contain an eligible row for each column. |
| `choose_rows(trials, split)` | Select trials with the requested split and sort them by trial ID so policies and seeds use the same row numbering. |
| `choice_values(trials, records)` | Look up `choice_a` for each supplied trial and return an integer vector aligned to the input order. |
| `write_table(path, entries)` | Write a UTF-8 CSV with columns taken from the first row. An empty row list leaves the destination untouched. |
| `compare(design, pool_records, test_records, out, *, synthetic)` | Replay each policy for all 50 matched seeds, three prior precisions and six budgets. Check the 96/48 split and exact equality of full-budget predictions. Write learning, scene, query, weight and contrast tables and curves. Return summary metrics including the contrast across the five partial budgets. |
| `compare.fit_final(x, y)` | Refit from zero on the full, canonically ordered learning set at the current prior precision. Save the first fit for reporting and assert identical full-pool labels on later replays. |
| `compare.reveal(index)` | Look up the selected learning trial by row index and return its archived canonical label. Held-out labels are used separately for scoring. |
| `plot_learning(rows, output, synthetic)` | Draw the two policies' mean held-out losses and their 10th–90th seed percentiles at each recorded budget, with one panel per prior precision. Save vector PDF and PNG versions. |

## Evaluation entry points and records

| Function in `analysis.py` | Inputs, result and relevant checks |
| --- | --- |
| `source_hashes()` | Read the three frozen modules as bytes and return a filename-to-SHA-256 mapping. |
| `freeze_evaluation()` | Load the checksummed design and write its ID, source hashes and current timestamp on first seal. Validate existing design and source hashes on later calls. |
| `require_evaluation_freeze(design)` | Require the recorded seal, a matching design ID and three matching source hashes before evaluation can load choices. |
| `study_records(design)` | Validate the seal, then verify that the SQLite files contain all required first-pass trial IDs. Return learning and held-out record dictionaries, including any saved repeats. |
| `archived_records(design, path)` | Validate the seal and native-format CSV. Check design ID, split, trial identity, unique IDs, binary choice/confidence flags and coverage of all required first passes. Return records by split, preserving the supplied time strings. |
| `repeat_summary(design, records)` | Compare each recorded repeat's canonical choice with its linked first pass. Return planned, observed and agreeing counts, plus a fraction or `None` if no repeats were observed. |
| `synthetic_example()` | Build a synthetic design with the same comparison templates and counts. Generate one independent Bernoulli choice per trial from fixed additive weights and label seed 7482. Return the design, both choice mappings and a separate synthetic output directory. |
| `main()` | Dispatch `freeze`, `synthetic` and `evaluate`. Real evaluation accepts an explicit judgments CSV or reads the local databases and writes into `results/study/`. For an isolated replay of the paper, use `python reproduce_check.py`. |

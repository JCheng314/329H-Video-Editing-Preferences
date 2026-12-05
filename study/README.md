# Learning personal video-editing preferences

A one-participant CS329H study of pairwise video-editing preferences. Run the study commands below from this `study/` directory. The editable NeurIPS manuscript is in [`../final-report/`](../final-report/).

## Environment and quickstart

Use 64-bit Python 3.11. The [environment lock](requirements-lock.txt) pins the direct and transitive dependencies used for verification. The four direct dependencies are also listed in [requirements.txt](requirements.txt). Create and activate a virtual environment before running the study commands.

```text
python -m venv .venv
```

Activate with `.venv\Scripts\Activate.ps1` in PowerShell, `.venv\Scripts\activate.bat` in Command Prompt, or `source .venv/bin/activate` on macOS/Linux. Install the requirements and run the checks from the activated environment.

```text
python -m pip install -r requirements-lock.txt
python smoke_test.py
python reproduce_check.py
```

The smoke tests use isolated storage. The reproduction check runs the participant evaluation in a temporary directory, compares the outputs with the archived run, then rebuilds both figures, the table values and the secondary analyses. Use `python reproduce_check.py --no-assets` for the participant replay alone. A separate `python analysis.py synthetic` runs both policies on simulated choices, writing to `results/synthetic/`. The reviewer's CPU timings were approximately 3 seconds for the original smoke tests, 20 seconds for the participant replay, and 20 seconds for the synthetic replay. Rebuilding the secondary analyses adds another replay. Media and a GPU are unnecessary for these commands.

### Project layout

| Path | Contents |
| --- | --- |
| `media_sources.json`, `render.py`, `montage_pipeline.py`, `verify_media.py` | Source links, edit generation, and media verification |
| `protocol/`, `protocol.py` | Frozen scene assignments, comparison manifest, randomization, and evaluation checksum record |
| `label_app.py`, `main_offline.py`, `pilot_offline.py`, `judgments.py`, `web/` | Labeling interfaces, response import, and local storage |
| `analysis.py`, `reproduce_check.py`, `smoke_test.py` | Sealed evaluation, isolated replay and checks |
| `results/reference/`, `results/study/` | Public choice tables with elapsed seconds, reference summaries and archived participant replay tables |
| `paper_assets.py`, `exploratory.py`, `../final-report/` | Manuscript figures, generated numerical results, secondary analyses and LaTeX source |
| [CODE_GUIDE.md](CODE_GUIDE.md) | Function-level documentation for the three byte-sealed Python modules, kept outside their source so both seals remain verifiable |

## Reproduce the manuscript results

1. Run `python reproduce_check.py`. Its inputs are [judgments.csv](results/reference/judgments.csv), the [Windows reference summary](results/reference/summary.json), the [synthetic verification summary](results/reference/synthetic-summary.json) and the sealed code/design. The public archive stores `elapsed_seconds` for all 144 first-pass choices and 12 repeats. Zero marks the first saved first-pass choice. The replay checks every exported choice field by trial ID, including each exact elapsed value. The [function guide](CODE_GUIDE.md) also gives a way to verify both code seals.
2. To rebuild individual outputs, use `python paper_assets.py` for Figure 1 and Table 1, or `python exploratory.py` for Figure 2 and the secondary analyses. Both write to `../final-report/generated/`. These entry points and the reproduction check accept both the public elapsed-time tables and the collection system's native timestamped tables. The original evaluator's direct `evaluate` command expects the native format and writes to `results/study/`. Without `--judgments` it requires populated per-split SQLite databases. Use the reproduction command for an isolated run from the public archive.
3. From `../final-report/`, run `tectonic final-report.tex` with a configured TeX bundle. A first-time Tectonic installation may download its fonts and packages. For a local installation with those resources cached, `tectonic --only-cached final-report.tex` compiles offline. For Overleaf, upload the contents of `final-report/`, including `generated/` and the original plan PDF, and select `final-report.tex` as the main document.

### Reading the study clock

Each public choice records the whole seconds since the earliest first-pass response. Subtract two values to obtain the original interval in seconds. The release's code-seal and session-opening records use this same origin, so a negative event time precedes the first response. The [readiness timeline](protocol/evaluation-readiness.md) locates both evaluation seals and the repeat-window change on this clock. Native timestamped choice tables and protocol records are retained separately in the collection workspace. The release carries elapsed durations together with the original trial IDs, choices, flags, design ID and source hashes.

| Manuscript item | Regeneration |
| --- | --- |
| Held-out learning curves | `analysis.py evaluate` creates `learning.csv`, then `paper_assets.py` plots the primary prior precision of 1, including the 50/50 baseline and 10th–90th percentiles across query-order seeds. |
| Primary result, full-budget metrics, choice counts, and repeat agreement | `analysis.py evaluate` creates `summary.json`, then `paper_assets.py` formats the manuscript values in `summary.tex`. |
| Figure 2, observed choice shares | `exploratory.py` counts eligible comparisons and choices of each higher-coded level in each split and plots `choice-shift.pdf`. |
| Prespecified optional recipe × soundtrack model | `exploratory.py` writes `interaction-replay.csv` for matched budgets, seeds, priors and policies. |
| Discussion diagnostics | `paper_assets.py` writes query coverage, difficult predictions and per-scene losses to `diagnostics.csv`. `exploratory.py` writes the in-sample fit, leave-one-learning-scene-out scores, factor counts, timing and descriptive held-out-only fit to `exploratory.csv`; `exploratory.tex` supplies the manuscript values. |

The design seed is 329. Both strategies share the three starting comparisons in each of 50 paired replay seeds. The primary comparison averages the random-minus-D-optimal held-out log loss across budgets of 6, 12, 24, 48, and 72 labels. The 96-label predictions should agree across policies. When checking an archived run, the choice counts and budget schedule should match exactly. Compare the reported metrics at their displayed precision. The replay time varies across machines.

If the evaluation reports a checksum mismatch after checkout, restore the frozen files from the study archive. The checksums cover the exact source bytes, including line endings.

The reference platform was Windows 11 with Python 3.11 and NumPy 1.24.3. Candidate information gains can differ at floating-point tie thresholds. The Linux review reproduced the primary contrast and found a precision-10 contrast of 0.0153 versus 0.0142 on Windows. At precisions 0.1 and 10, a few query orders can differ. The comparison uses an absolute tolerance of 0.005 for those two mean contrasts and 0.000001 for the primary numerical summary and full-budget metrics. Seed quantiles describe variation in query order for this fixed set of judgments.

`paper_assets.py` reads the replay tables in `results/study/` by default. The one-command check builds the same assets from a fresh replay and uses the archived reference-platform sensitivity contrasts in the paper. Some intermediate, per-scene accuracy summaries may differ between fresh and historical fits. The frozen scoring rule gives half credit to a probability exactly equal to 0.5.

## Start a comparison session

Run `python label_app.py serve --open-browser` and use the page at http://127.0.0.1:8329/ in your regular browser. Leave the process running while you label. The server listens on this computer only. Pilot, learning, and test choices are in distinct SQLite files in the `judgments` folder. Keep that folder to resume. Pilot feedback and changes determine when the main session opens. The frozen schedule specified a one-hour wait for repeats. At the participant's request, repeats opened early after the first pass. The release change is recorded in `protocol/main-ready.json`.

After main collection opens, run `python main_offline.py` to generate `Open Main Study.html`. Open the file in its study folder with a regular browser and keep using that browser to resume. The page reads videos under `rendered/` and can select that folder manually if playback is blocked. The response download contains all choices saved so far. Use `python main_offline.py --import-responses PATH` to import a returned export with the original timestamps and split routing.

For future sessions the updated player requires complete normal-speed playback of both edits before enabling a choice. It logs active playback milliseconds per displayed side, including replays and partial attempts, and excludes pauses and buffering. Older responses can be imported with their original fields. The historical data record choice timestamps only, so the manuscript reports intervals between saved choices. To run the playback-event tests with Node installed, use `node --test playback_test.js`.

### If the pilot link is unavailable

In Windows File Explorer, double-click `Start Study.cmd` from this folder and leave its window open while labeling. For offline collection, run `python pilot_offline.py` after preparing the pilot media, then open `Open Pilot Offline.html`. The page embeds the pilot videos and offers a response download after the checklist. Keep the exported JSON and use `python pilot_offline.py --import-responses PATH` to import it.

## Reproduce the media

[`media_sources.json`](media_sources.json) lists source URLs, credits, rights notes, exact input files, and start times. For each entry in `downloads`, save the file from the given URL to the specified path relative to `study/`. The paths are under `assets/` and `montage/`. Use the credited source pages if a download address changes. Use FFmpeg 9.1, with both `ffmpeg` and `ffprobe` in `tools/ffmpeg-9.1-essentials_build/bin/` on Windows or on `PATH`. The renderer requires `libx264`. Rendering and verification use the CPU. The 36 required inputs and current rendered clips occupy about 2.1 GB together. Allow additional space for temporary renders. [Windows Essentials builds](https://www.gyan.dev/ffmpeg/builds/#release-builds) · [FFmpeg downloads for other platforms](https://ffmpeg.org/download.html)

Run the renderer for both phases and verify the outputs against the frozen study manifest.

```text
python render.py --phase pilot
python render.py --phase main
python verify_media.py
```

For a new collection, follow the release sequence below.

1. Run `python render.py --phase pilot`, then `python verify_media.py --pilot-only` and `python protocol.py prepare-pilot`.
2. Collect the pilot and its checklist in the page. Document any media changes before repeating the pilot or freezing the study. Set a new `recipe_revision` field in the media manifest when the render recipe changes. This opens a fresh pilot while preserving earlier records.
3. Run `python label_app.py freeze-study` after pilot approval, then `python render.py --phase main`.
   When this workspace already has a matching verified draft, skip the main render and use `python label_app.py open-main --promote-draft` after freezing. It rechecks the media and manifest hashes before release.
4. Run `python verify_media.py` and save the verification result. Run `python label_app.py open-main` to release the 144 first-pass trials. The page refreshes while waiting.

The eight variant IDs are integers from 0 through 7. Bits with values 4, 2, and 1 indicate fast pacing, vivid saturation, and music. The fixed comparison order uses the smaller variant as the canonical first edit. The browser uses randomized display names Edit A and Edit B. The server records which canonical edit won.

The montage manifest uses `shared-ambience-vs-music`. The slow sequence holds two or three native shots. The fast montage uses five or six distinct highlights. Both editing recipes use the same continuous location recording per scene for the original-sound level. The other level uses the fixed Bach excerpt alone. Source timings, shot lengths, and source credits are in the media manifest. Earlier pilot versions have separate design IDs.

For a new study, run `python analysis.py freeze` once the main protocol and analysis code are final, before opening the held-out labels.

## Media acknowledgments

The manifest identifies National Park Service and other footage with per-asset rights, credits, and source links. Music is Johann Sebastian Bach's Prelude in C major, BWV 846, performed by Kimiko Ishizaka and released under CC0 1.0. The two pilot scenes are outside the learning and test splits.

The original project software is distributed under the [MIT license](../LICENSE). Footage permissions and attribution apply per asset, including the credited CC BY 3.0 and 4.0 Yosemite clips. The Bach recording is CC0. The release links to FFmpeg separately. The Windows Essentials distribution carries the GNU GPL version 3. The community FFmpeg Video Editor skill informed the editing recipes. The official NeurIPS style retains its own notice. The manuscript identifies the AI assistance used for this revision.

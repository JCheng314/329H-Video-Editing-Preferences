# Learning Personal Video-Editing Preferences from Pairwise Feedback

This CS329H project tests how efficiently a model learns one viewer's editing preferences and how well those preferences predict choices on new footage. The author supplied 96 learning choices, 48 held-out choices and 12 repeats. At the primary prior precision, the mean random-minus-D-optimal log-loss difference was −0.0168. Training on all 96 learning choices gave a held-out log loss of 0.8393 against 0.6931 for the constant predictor. Four held-out scenes came from a single source group.

- [Final paper with the original pre-analysis plan](cs329h-final-report.pdf) · [Editable manuscript and figures](final-report/)
- [Setup and one-command reproduction](study/README.md) · [Frozen function guide](study/CODE_GUIDE.md)
- [Archived choices and elapsed seconds](study/results/reference/judgments.csv) · [Reference results](study/results/reference/summary.json)
- [Frozen study design and evaluation record](study/protocol/evaluation-readiness.md)

With Python 3.11 installed, open a clean virtual environment, run `python -m pip install -r study/requirements-lock.txt`, then `python study/reproduce_check.py`. The study README lists the outputs for each figure and table. In the release, elapsed time is measured in seconds from the first saved first-pass choice. The response table and protocol events use the same origin.

The [MIT license](LICENSE) covers the original project software. The manuscript, response data, third-party footage, audio and NeurIPS style are outside that software license. Credits and source-specific reuse terms are in the [media manifest](study/media_sources.json).

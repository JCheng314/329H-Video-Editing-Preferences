# Pre-analysis readiness audit

The frozen comparison schedule contains 96 learning-pool choices and 48 held-out choices. Every scene has 12 distinct comparisons. Each edit appears three times per scene, and each of the three editing factors has two within-scene comparisons in which it is the sole changed setting. The schedule includes 12 linked repeats. Source groups and identical media files are disjoint across the pilot, pool, and test partitions.

The primary test partition contains four unseen scenes from one source group. Interpret these results as a case study on the frozen holdout. The shadow replay uses the same judgments for both policies at matched budgets. Source variety in the held-out partition and the number of participants limit generalization.

The original audit records that a simulated replay exposed a convergence failure at prior precision 10 before real test outcomes were inspected. A safeguarded Newton step now finishes the same regularized objective when the trust-region solver stops above the existing gradient tolerance. An isolated simulated import and replay completed all 50 paired seeds at each prior precision.

## Collection and code seals

The first saved first-pass choice sets the clock to zero. Each number below is an elapsed time in seconds. Negative values indicate events before that choice. The public [choice archive](../results/reference/judgments.csv) and both public code-seal records use this clock.

| Elapsed seconds | Recorded event |
| --- | --- |
| −24,094 | First evaluation seal. [Original source hashes](evaluation-freeze-pre-optimizer-fix.json) · [matching source bytes](archive/analysis-pre-optimizer-fix.py) |
| −24,092 | Main collection opened. [Release record](main-ready.json) |
| 0 | First choice saved. |
| 3,440 | Revised evaluation seal. At this point, the choice archive contains 18 first-pass responses, 12 learning and six held-out. [Revised source hashes](evaluation-freeze.json) |
| 66,949 | Last of 144 first-pass choices saved. |
| 67,145 | Repeat delay reduced from one hour to zero. |
| 68,772–68,953 | Twelve linked repeats saved. |

Only the optimizer implementation changed between the two seals. Both records identify the same design and byte-identical judgment and protocol code. The objective, estimand, priors, budgets, seeds and trial assignments are the same.

# Pre-analysis plan: first draft

This is a proposed CS329H solo project, written before preference-data collection.

## Files
- pre-analysis-plan.tex: editable manuscript and self-contained mathematical appendix.
- references.bib: four research references.
- neurips_2025.sty: unmodified official NeurIPS 2025 style file.

The manuscript uses the official preprint option. This preserves the NeurIPS layout without claiming conference submission or acceptance. The original template was downloaded from https://media.neurips.cc/Conferences/NeurIPS2025/Styles.zip on November 6, 2026 (America/Los_Angeles).

## Build
From this directory, with Tectonic installed:

    tectonic pre-analysis-plan.tex

Or use a standard LaTeX installation:

    pdflatex pre-analysis-plan.tex
    bibtex pre-analysis-plan
    pdflatex pre-analysis-plan.tex
    pdflatex pre-analysis-plan.tex

To use Overleaf, upload all three source files and compile pre-analysis-plan.tex as the main document.

## Before submission
Replace the visible Author name field. Confirm the available footage and music, then review the proposed editing treatments, sample size, and dates. The pilot can change editing details before the main protocol is frozen; document those changes. No experimental results are claimed.

## Scope
The required study compares random and D-optimal acquisition using a three-feature Bradley-Terry model, MAP estimation, and Laplace uncertainty. The pacing-music interaction is optional. The project code described in the manuscript is planned work, not included as an implemented experiment in this source package.

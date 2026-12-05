"""Build the CS329H release ZIPs from the same explicit repository file list."""

from pathlib import Path
from shutil import copyfile, copyfileobj
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo
from release_timing import make_public_timing


ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / "output"

# Keep source, figures and observed data on the same revision in every distribution.
# Media downloads, working databases and personal backups have separate lifecycles.
RELEASE_FILES = {
    ".": (
        ".gitattributes", ".gitignore", "LICENSE", "README.md",
        "cs329h-final-report.pdf", "package_submission.py", "release_timing.py",
    ),
    "final-report": (
        "final-report.tex", "references.bib", "neurips_2025.sty", "pre-analysis-plan.pdf",
    ),
    "final-report/generated": (
        "summary.tex", "exploratory.tex", "diagnostics.csv", "exploratory.csv",
        "interaction-replay.csv", "learning-curves.pdf", "choice-shift.pdf",
    ),
    "pre-analysis-plan": (
        "README.md", "pre-analysis-plan.tex", "neurips_2025.sty", "references.bib",
    ),
    "study": (
        "README.md", "CODE_GUIDE.md", "requirements.txt", "requirements-lock.txt", "media_sources.json",
        "analysis.py", "judgments.py", "protocol.py", "render.py", "verify_media.py", "montage_pipeline.py",
        "label_app.py", "pilot_offline.py", "main_offline.py", "smoke_test.py", "playback_test.js",
        "paper_assets.py", "exploratory.py", "choice_archive.py", "reproduce_check.py", "report.py", "Start Study.cmd",
    ),
    "study/protocol": (
        "study.json", "pilot.json", "main-ready.json", "evaluation-freeze.json",
        "evaluation-freeze-pre-optimizer-fix.json", "evaluation-readiness.md", "audio-revision.md",
    ),
    "study/protocol/archive": ("analysis-pre-optimizer-fix.py",),
    "study/prototypes": ("render_prototypes.py", "prototype_manifest.json"),
    "study/web": ("index.html", "app.css", "app.js", "main-offline.js", "pilot-offline.js"),
    "study/results/reference": ("judgments.csv", "summary.json", "synthetic-summary.json"),
    "study/results/study": (
        "contrasts.csv", "judgments.csv", "learning-curves.pdf", "learning-curves.png",
        "learning.csv", "queries.csv", "scenes.csv", "summary.json", "weights.csv",
    ),
    "study/media_qa": ("pilot.json", "main-draft.json", "main-draft-ready.json"),
    "study/render_logs": ("pilot.json", "main.json"),
}


def release_paths():
    """Return sorted repository-relative Paths shared by the repository and submission."""
    return tuple(sorted(Path(folder) / name for folder, names in RELEASE_FILES.items() for name in names))


def write_zip(destination):
    """Archive the public manuscript, original code, and elapsed-time version of the study."""
    files = {path.as_posix(): ROOT / path for path in release_paths()}
    timing = make_public_timing(ROOT)
    final_pdf = files["cs329h-final-report.pdf"]
    mirror = OUTPUT / "pdf" / final_pdf.name
    if mirror.exists() and mirror.read_bytes() != final_pdf.read_bytes():
        raise ValueError("The two copies of the final manuscript disagree. Build the final PDF before packaging.")
    with ZipFile(destination, "w", compression=ZIP_DEFLATED) as archive:
        for name, path in files.items():
            # ZipInfo's fixed default timestamp also keeps local file modification times private.
            info = ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            info.compress_type = ZIP_DEFLATED
            with archive.open(info, "w") as target:
                if name in timing:
                    target.write(timing[name])
                else:
                    with path.open("rb") as source:
                        copyfileobj(source, target)


def write_study_archive(study_report=None):
    """Write the public study ZIP; the reporting CLI's optional status PDF stays local."""
    OUTPUT.mkdir(parents=True, exist_ok=True)
    destination = OUTPUT / "cs329h-study-code.zip"
    with TemporaryDirectory(dir=OUTPUT) as directory:
        staging = Path(directory) / destination.name
        write_zip(staging)
        staging.replace(destination)
    return destination


def main():
    """Rebuild the three release ZIPs from a single snapshot of the manuscript and code."""
    names = ("cs329h-final-submission.zip", "cs329h-manuscript-and-code.zip", "cs329h-study-code.zip")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=OUTPUT) as directory:
        staging = Path(directory)
        primary = staging / names[0]
        write_zip(primary)
        for name in names[1:]:
            copyfile(primary, staging / name)
        for name in names:
            (staging / name).replace(OUTPUT / name)
            print(OUTPUT / name)


if __name__ == "__main__":
    main()

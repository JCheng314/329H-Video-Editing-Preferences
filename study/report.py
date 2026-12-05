"""Build the report and the reproducible code archive from verified study files."""

import argparse
import csv
from pathlib import Path
import sys
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

import judgments
import protocol

ROOT = protocol.ROOT
OUTPUT = ROOT.parent / "output"
STUDY_RESULTS = ROOT / "results" / "study"
ACCENT = colors.HexColor("#165445")
INK = colors.HexColor("#172A26")
MUTED = colors.HexColor("#41564F")
LIGHT = colors.HexColor("#EAF1EA")

STYLES = {
    "eyebrow": ParagraphStyle("eyebrow", fontName="Helvetica-Bold", fontSize=9, textColor=ACCENT, leading=12),
    "title": ParagraphStyle("title", fontName="Helvetica-Bold", fontSize=29, textColor=INK, leading=32, spaceAfter=12),
    "deck": ParagraphStyle("deck", fontName="Helvetica", fontSize=11, textColor=MUTED, leading=16, spaceAfter=14),
    "heading": ParagraphStyle("heading", fontName="Helvetica-Bold", fontSize=14, textColor=ACCENT, leading=19, spaceBefore=9, spaceAfter=5),
    "body": ParagraphStyle("body", fontName="Helvetica", fontSize=10, textColor=INK, leading=14.8, spaceAfter=8, alignment=TA_LEFT),
    "small": ParagraphStyle("small", fontName="Helvetica", fontSize=8.5, textColor=MUTED, leading=11.8, spaceAfter=8),
}


def text(value, style="body"):
    """Make a report paragraph using a named type style."""
    return Paragraph(value, STYLES[style])


def grid(rows, widths):
    """Build a left-aligned report table with escaped cell text and a repeated header."""
    cells = [[text(escape(str(value)), "small") for value in row] for row in rows]
    table = Table(cells, colWidths=widths, hAlign="LEFT", repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), LIGHT),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, colors.HexColor("#D2E2D5")),
    ]))
    return table


def counts():
    """Count available renders and recorded judgments by collection phase."""
    catalog = protocol.read_json(protocol.SOURCE_MANIFEST)
    counts = {"sources": len(catalog["scenes"]), "pilot_clips": 0, "main_clips": 0,
              "draft_clips": 0, "pilot_choices": 0, "pool": 0, "test": 0, "repeats": 0}
    for scene in catalog["scenes"]:
        key = "pilot_clips" if scene["pilot"] else "main_clips"
        counts[key] += sum(protocol.rendered_path(scene["id"], index).is_file() for index in range(8))
    if (ROOT / "media_qa" / "main-draft-ready.json").is_file():
        counts["draft_clips"] = sum((ROOT / "rendered-draft" / scene["id"] / f"{variant}.mp4").is_file()
                                    for scene in catalog["scenes"] if not scene["pilot"] for variant in range(8))
    if (protocol.PROTOCOL_DIR / "pilot.json").is_file():
        pilot = protocol.load_protocol("pilot")
        counts["pilot_choices"] = len(judgments.completed("pilot", pilot["design_id"]))
    if (protocol.PROTOCOL_DIR / "study.json").is_file():
        design = protocol.load_protocol("main")
        saved = {split: judgments.completed(split, design["design_id"]) for split in ("pool", "test")}
        for row in design["trials"]:
            counts[row["split"]] += row["id"] in saved[row["split"]]
        counts["repeats"] = sum(row["id"] in saved[row["split"]] for row in design["repeats"])
    return counts


def results():
    """Load a real study summary only if its design matches the frozen protocol."""
    path = STUDY_RESULTS / "summary.json"
    if not path.is_file():
        return None
    result = protocol.read_json(path)
    if result.get("synthetic") or result["study_design"] != protocol.load_protocol("main")["design_id"]:
        raise ValueError("The result file must match the real, frozen study.")
    return result


def method_sections(audio_treatment):
    """Describe the editing treatment and replay procedure for the selected study version."""
    original = audio_treatment == protocol.ORIGINAL_VS_MUSIC
    montage = audio_treatment == protocol.AMBIENCE_VS_MUSIC
    soundtrack = (
        "One condition retained the original location sound in sync with each shot. "
        "The other replaced it with a fixed 12-second excerpt from Bach's Prelude in C major, "
        "performed by Kimiko Ishizaka. Both were normalized to the same loudness target."
        if original else
        "Source audio was removed. The music condition used one normalized 12-second excerpt "
        "from Bach's Prelude in C major, performed by Kimiko Ishizaka. The other condition used silence."
    )
    picture = ("The 12-second slow sequence held on two or three shots. The 12-second fast montage selected five or "
               "six native highlights around the same scene. The scene's continuous location recording was identical "
               "across these edits. The music condition used the same excerpt from Bach by itself across scenes. "
               "Muted and vivid versions used saturation multipliers of 0.75 and 1.25."
               if montage else
               "Two related six-second shots formed each 12-second edit. The slower cut joined the shots. "
               "The faster cut alternated their two-second sections. Muted and vivid saturation started at "
               "multipliers of 0.75 and 1.25. " + soundtrack)
    return [
        text("Stimuli and judgments", "heading"),
        text(picture),
        text("The intended split uses eight learning scenes and four test scenes, with no source group crossing the split. Each scene contributes 12 fixed pairs. The participant chooses the edit they would use as the final version, with an optional low-confidence flag. The first pass includes all valid choices. Twelve later comparisons measure repeat agreement. The two pilot scenes provide feedback on playback and treatments."),
        text("Preference model and evaluation", "heading"),
        text("Three signed features encode pacing, saturation, and soundtrack. The Bradley-Terry model applies a logistic function to the difference in weighted features. A zero-centered Gaussian prior regularizes the fit. A Laplace approximation uses the curvature around the fitted weights to estimate uncertainty. The primary prior precision is 1, with sensitivity runs at 0.1 and 10."),
        text("The two policies reveal choices from one fixed learning pool. Their three starting comparisons are shared for each seed, one per feature. The random policy then samples from unused comparisons. D-optimal selection chooses the unused comparison with the largest estimated increase in information about the weights. Both policies refit after every label. Held-out log loss uses the same test scenes for both."),
    ]


def result_sections(result, audio_treatment):
    """Format model, seed, scene, and repeat metrics for the generated study report."""
    primary = result["sensitivity"][0]
    effect = primary["random_minus_d_optimal"]
    a, b = primary["seed_contrast_10th_90th"]
    repeat = result["repeats"]
    repeat_detail = (f"{repeat['agreements']} of {repeat['observed']} recorded repeats agreed "
                     f"({repeat['fraction']:.1%})." if repeat["observed"] else
                     "Repeat agreement is pending.")
    accuracy = primary["full_accuracy"]
    rows = [["Prior precision", "Mean loss difference", "Full-budget loss", "Full-budget accuracy"]]
    rows += [[f"{item['precision']:g}", f"{item['random_minus_d_optimal']:+.4f}",
              f"{item['full_log_loss']:.4f}", f"{item['full_accuracy']:.1%}"] for item in result["sensitivity"]]
    weight_rows = [["Feature", "Weight at 96 labels", "Laplace standard deviation"]]
    weight_rows += [[name, f"{row['weight']:+.4f}", f"{row['laplace_sd']:.4f}"] for name, row in primary["weights"].items()]
    scene_values = {}
    with (STUDY_RESULTS / "scenes.csv").open(newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            if row["precision"] == "1.0" and row["budget"] == "96":
                scene_values.setdefault(row["scene"], float(row["log_loss"]))
    scene_table = [["Test scene", "Full-budget log loss"]] + [
        [key.replace("-", " ").title(), f"{value:.4f}"] for key, value in sorted(scene_values.items())
    ]
    figure = STUDY_RESULTS / "learning-curves.png"
    parts = [
        PageBreak(), text("Results", "eyebrow"),
        text("Performance on unseen footage", "title"),
        text(f"Mean random minus D-optimal log loss was <b>{effect:+.4f}</b> across the five primary budgets. "
             f"Positive values favor D-optimal selection. The middle 80% of paired seed effects ran from "
             f"{a:+.4f} to {b:+.4f}. The seeds describe query-order variation.", "deck"),
    ]
    if figure.is_file():
        parts.extend([Image(str(figure), width=492, height=147), Spacer(1, 6)])
    parts.extend([
        grid(rows, [105, 139, 128, 120]),
        text(f"At 96 learning judgments both policies produced identical predictions. Primary accuracy was {accuracy:.1%}. "
             f"The 50/50 baseline has loss {result['baseline_log_loss']:.4f} and accuracy 50%. "
             f"{repeat_detail} Replay took {result['runtime_s']:.1f} seconds.", "small"),
        text("Full-budget model", "heading"), grid(weight_rows, [120, 150, 222]),
        text("A positive soundtrack weight favors replacing original sound with Bach."
             if audio_treatment in (protocol.ORIGINAL_VS_MUSIC, protocol.AMBIENCE_VS_MUSIC) else
             "The sign of a weight indicates which of the two settings the fitted model tends to favor.", "small"),
        PageBreak(), text("Scene-level checks", "title"), grid(scene_table, [315, 177]),
        text("Largest full-budget errors", "heading"),
    ])
    for case in primary["illustrative_failures"]:
        scene = case["scene"].replace("-", " ").title()
        choice = "the canonical first edit" if case["choice_a"] else "the canonical second edit"
        parts.append(text(f"{escape(scene)}, {escape(case['trial_id'])}. The participant chose {choice}. "
                          f"The full model assigned probability {case['probability_a_96']:.2f} to the first edit."))
    parts.extend([
        text("Interpretation", "heading"),
        text("This is one participant's performance on a small sample of scenes with one music excerpt. "
             "Learning curves describe replay on the fixed set of collected outcomes. "
             "Actual annotation took place before replay."),
    ])
    if audio_treatment == protocol.ORIGINAL_VS_MUSIC:
        parts.append(text("The soundtrack comparison measures preference for replacing original location sound with the "
                          "Bach excerpt. In the original-sound condition, pacing also reorders the synchronized audio."))
    elif audio_treatment == protocol.AMBIENCE_VS_MUSIC:
        parts.append(text("The editing-recipe coefficient compares a slow sequence with a curated highlight montage. "
                          "It reflects both shot selection and the rate of cuts. The soundtrack coefficient compares "
                          "the scene's continuous location sound with the fixed Bach excerpt."))
    return parts


def layout(path, author, result, progress):
    """Assemble and write the status or study PDF from the supplied progress and results."""
    path.parent.mkdir(parents=True, exist_ok=True)
    name = escape(author.strip() or "CS329H solo project")
    status_header = "Study report" if result else "Implementation and collection status"
    intro = (
        "How well do three editing preferences transfer to unseen scenes, and how much does comparison selection matter?"
        if result else
        "The footage and software are prepared for collection. Participant judgments are required before the preference models can be evaluated."
    )
    story = [text(status_header, "eyebrow"), Spacer(1, 5),
             text("Learning personal video-editing preferences", "title"),
             text(f"{name} &nbsp; | &nbsp; Stanford CS329H &nbsp; | &nbsp; December 2026", "small"),
             text(intro, "deck")]
    if not result:
        rendered_count = str(progress["main_clips"])
        if progress["draft_clips"]:
            rendered_count = f"{progress['draft_clips']} draft"
        study_rows = [["Collection or preparation step", "Recorded", "Planned"],
                      ["Source scenes verified", progress["sources"], 14],
                      ["Pilot clips rendered", progress["pilot_clips"], 16],
                      ["Study clips rendered", rendered_count, 96],
                      ["Pilot choices", progress["pilot_choices"], 6],
                      ["Learning/test choices", f"{progress['pool']} / {progress['test']}", "96 / 48"],
                      ["Repeat choices", progress["repeats"], 12]]
        story.extend([grid(study_rows, [300, 96, 96]), Spacer(1, 9),
                      text("The replay engine completed a full synthetic verification. "
                           "The collection page records real choices locally.", "body")])
    audio_treatment = protocol.read_json(protocol.SOURCE_MANIFEST).get("audio_treatment", protocol.SILENCE_VS_MUSIC)
    story.extend(method_sections(audio_treatment))
    if (protocol.PROTOCOL_DIR / "study.json").is_file():
        frozen = protocol.load_protocol("main")
        test_ids = {row["scene"] for row in frozen["trials"] if row["split"] == "test"}
        test_groups = {scene["group"] for scene in frozen["studied_sources"]["scenes"] if scene["id"] in test_ids}
        if len(test_groups) == 1:
            story.append(text("The four held-out scenes come from one source group. The primary comparison measures "
                              "transfer to this group and describes the participant's choices on this fixed holdout."))
    story.append(text("Source credits and exact edit timecodes are recorded in the media manifest accompanying this report.", "small"))
    if result:
        story.extend(result_sections(result, audio_treatment))
    doc = SimpleDocTemplate(str(path), pagesize=letter, leftMargin=60, rightMargin=60,
                            topMargin=45, bottomMargin=44, title="Learning personal video-editing preferences",
                            author=author or "CS329H solo project")
    doc.build(story, onFirstPage=footer, onLaterPages=footer)


def footer(canvas, doc):
    """Draw the course label and page number on each report page."""
    canvas.setFillColor(MUTED)
    canvas.setFont("Helvetica", 8)
    canvas.drawString(60, 28, "CS329H   /   Stanford University")
    canvas.drawRightString(letter[0] - 60, 28, str(doc.page))


def package(pdf, result):
    """Bundle the report with the release inputs selected by the project packager."""
    sys.path.insert(0, str(ROOT.parent))
    try:
        from package_submission import write_study_archive
    finally:
        sys.path.pop(0)
    return write_study_archive(study_report=pdf)


def main():
    """Generate the study or status PDF and package its reproducibility materials."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--author", default="")
    args = parser.parse_args()
    result = results()
    pdf = OUTPUT / "pdf" / ("cs329h-study-report.pdf" if result else "cs329h-study-status.pdf")
    layout(pdf, args.author, result, counts())
    archive = package(pdf, result)
    print(pdf)
    print(archive)


if __name__ == "__main__":
    main()

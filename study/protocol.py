"""Freeze the comparison design before collecting study judgments."""

import argparse
import hashlib
import itertools
import json
import os
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SOURCE_MANIFEST = ROOT / "media_sources.json"
PROTOCOL_DIR = ROOT / "protocol"
DESIGN_SEED = 329
BLOCK_SIZE = 24
REPEAT_DELAY_SECONDS = 3600
SILENCE_VS_MUSIC = "silence-vs-music"
ORIGINAL_VS_MUSIC = "original-vs-music"
AMBIENCE_VS_MUSIC = "shared-ambience-vs-music"

# Bit 4 codes fast, bit 2 vivid, and bit 1 music. Lower variant ID is canonical A.
PAIRS = ((0, 4), (1, 5), (0, 2), (1, 3), (2, 3), (6, 7),
         (0, 6), (3, 5), (1, 4), (2, 7), (4, 7), (5, 6))
PILOT_PAIRS = ((0, 4), (0, 2), (6, 7))


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def fingerprint(value):
    packed = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(packed.encode()).hexdigest()


def feature_difference(a, b):
    """Return canonical A minus B for ±1-coded pacing, saturation, and music."""
    return [2 * (bool(a & bit) - bool(b & bit)) for bit in (4, 2, 1)]


def rendered_path(scene, variant):
    return ROOT / "rendered" / scene / f"{variant}.mp4"


def make_trial(scene, variants, split, rng, *, original=None):
    a, b = variants
    key = f"{scene}:{a}:{b}"
    if original:
        key += ":repeat"
    return {
        "id": "trial-" + fingerprint(key)[:16],
        "scene": scene,
        "a": a,
        "b": b,
        "left_is_a": bool(rng.randrange(2)),
        "split": split,
        "kind": "repeat" if original else ("pilot" if split == "pilot" else "first"),
        "original": original,
    }


def validate_sources(manifest, require_main):
    treatment = manifest.get("audio_treatment", SILENCE_VS_MUSIC)
    if treatment not in (SILENCE_VS_MUSIC, ORIGINAL_VS_MUSIC, AMBIENCE_VS_MUSIC):
        raise ValueError("Unknown audio treatment.")
    scenes = manifest["scenes"]
    if not isinstance(scenes, list):
        raise ValueError("The source manifest must contain a list of scenes.")
    ids = set()
    for scene in scenes:
        name = scene["id"]
        safe = isinstance(name, str) and name and name.isascii() and all(
            char.isalnum() or char in "_-" for char in name
        )
        if not safe or name in ids or not scene["group"]:
            raise ValueError(f"Invalid or duplicate scene ID or missing group: {name}")
        ids.add(name)
        if not isinstance(scene["pilot"], bool):
            raise ValueError(f"{name} must specify a pilot flag.")
        if treatment == AMBIENCE_VS_MUSIC:
            if len(scene["slow"]) not in (2, 3) or len(scene["fast"]) not in (5, 6):
                raise ValueError(f"{name} must have a slow sequence and a highlight montage.")
        elif len(scene["shots"]) != 2:
            raise ValueError(f"{name} must list exactly two shots.")
    pilots = [item for item in scenes if item["pilot"]]
    main = [item for item in scenes if not item["pilot"]]
    if len(pilots) != 2 or (require_main and len(main) != 12):
        raise ValueError(f"Need two pilots and twelve main scenes. Found {len(pilots)} and {len(main)}.")
    pilot_groups = {item["group"] for item in pilots}
    if len(pilot_groups) != 2 or pilot_groups & {item["group"] for item in main}:
        raise ValueError("Pilot groups must be distinct from one another and from main footage.")
    selected = scenes if require_main else pilots
    inputs = [manifest["music"]]
    for scene in selected:
        inputs.extend(scene["slow"] + scene["fast"] + [scene["audio"]]
                      if treatment == AMBIENCE_VS_MUSIC else scene["shots"])
    for source in inputs:
        asset = (ROOT / source["file"]).resolve()
        if not asset.is_relative_to(ROOT) or not asset.is_file() or asset.stat().st_size == 0:
            raise ValueError(f"Missing or invalid media input: {source['file']}")
        if type(source["start"]) not in (int, float) or not 0 <= source["start"] < float("inf"):
            raise ValueError(f"Invalid source start time: {source['start']!r}")
    return sorted(pilots, key=lambda item: item["id"]), sorted(main, key=lambda item: item["id"])


def held_out_scene_ids(main, seed):
    options = []
    for candidate in itertools.combinations(main, 4):
        candidate_ids = {scene["id"] for scene in candidate}
        candidate_groups = {scene["group"] for scene in candidate}
        if candidate_groups.isdisjoint(scene["group"] for scene in main if scene["id"] not in candidate_ids):
            options.append(candidate_ids)
    if not options:
        raise ValueError("The footage groups cannot form an intact eight-scene/four-scene split.")
    return random.Random(f"{seed}:split").choice(options)


def build_pilot(manifest, seed=DESIGN_SEED):
    pilots, _ = validate_sources(manifest, require_main=False)
    rng = random.Random(f"{seed}:pilot")
    trials = [make_trial(scene["id"], pair, "pilot", rng) for scene in pilots for pair in PILOT_PAIRS]
    rng.shuffle(trials)
    design = {"phase": "pilot", "seed": seed, "studied_sources": {"music": manifest["music"], "scenes": pilots},
              "trials": trials}
    for key in ("recipe_revision", "audio_treatment"):
        if key in manifest:
            design[key] = manifest[key]
    return {**design, "design_id": fingerprint(design)}


def build_study(manifest, pilot_id, seed=DESIGN_SEED):
    _, main = validate_sources(manifest, require_main=True)
    holdout = held_out_scene_ids(main, seed)
    rng = random.Random(f"{seed}:orientation")
    repeat_rng = random.Random(f"{seed}:repeat")
    trials, repeats = [], []
    for scene in main:
        scene_id = scene["id"]
        split = "test" if scene_id in holdout else "pool"
        rows = [make_trial(scene_id, pair, split, rng) for pair in PAIRS]
        trials.extend(rows)
        original = repeat_rng.choice(rows)
        repeats.append(make_trial(scene_id, (original["a"], original["b"]), split,
                                  repeat_rng, original=original["id"]))
    random.Random(f"{seed}:order").shuffle(trials)
    repeat_rng.shuffle(repeats)
    design = {"phase": "main", "seed": seed, "pilot_design_id": pilot_id,
              "block_size": BLOCK_SIZE, "repeat_delay_seconds": REPEAT_DELAY_SECONDS,
              "studied_sources": {"music": manifest["music"], "scenes": main},
              "trials": trials, "repeats": repeats}
    for key in ("recipe_revision", "audio_treatment"):
        if key in manifest:
            design[key] = manifest[key]
    return {**design, "design_id": fingerprint(design)}


def load_protocol(phase):
    path = PROTOCOL_DIR / ("pilot.json" if phase == "pilot" else "study.json")
    if not path.is_file():
        raise ValueError(f"{path.name} is unavailable. Prepare that phase first.")
    value = read_json(path)
    if value["design_id"] != fingerprint({key: item for key, item in value.items() if key != "design_id"}):
        raise ValueError(f"{path.name} failed the design checksum.")
    return value


def prepare_pilot():
    result = build_pilot(read_json(SOURCE_MANIFEST))
    for scene in result["studied_sources"]["scenes"]:
        if any(not rendered_path(scene["id"], variant).is_file() for variant in range(8)):
            raise ValueError(f"The eight rendered pilot versions for {scene['id']} are required.")
    write_json(PROTOCOL_DIR / "pilot.json", result)
    return result


def freeze_study(pilot_id):
    result = build_study(read_json(SOURCE_MANIFEST), pilot_id)
    path = PROTOCOL_DIR / "study.json"
    if path.exists() and load_protocol("main")["design_id"] != result["design_id"]:
        raise ValueError("A different main protocol is already frozen. Preserve it and investigate the input change.")
    if not path.exists():
        write_json(path, result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare-pilot"])
    parser.parse_args()
    try:
        result = prepare_pilot()
        print(f"Pilot {result['design_id'][:12]} contains {len(result['trials'])} trials.")
    except (KeyError, OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")

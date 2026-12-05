"""Build the review-only montage prototypes with one uncut audio track per pair."""

import argparse
from decimal import Decimal
import hashlib
import re
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
STUDY = HERE.parent
sys.path.insert(0, str(STUDY))

from protocol import read_json, write_json
from render import DURATION, FPS, HEIGHT, PCM_FRAME_BYTES, Renderer, SAMPLE_RATE, WIDTH
from verify_media import loudness


def asset_entry(item):
    """Resolve a source entry to an existing file contained within the study directory."""
    path = (STUDY / item["file"]).resolve()
    if not path.is_relative_to(STUDY) or not path.is_file():
        raise ValueError(f"Source is missing or outside the study folder: {item['file']}")
    return {**item, "file": str(path.relative_to(STUDY))}


def checked_sequence(shots, allowed_count):
    """Validate shot counts and convert cumulative cut times to an exact frame schedule."""
    if len(shots) not in allowed_count:
        raise ValueError(f"Unexpected number of selected shots: {len(shots)}")
    total = Decimal(0)
    last_boundary = 0
    shots = [asset_entry(shot) for shot in shots]
    for shot in shots:
        duration = Decimal(str(shot["duration"]))
        if not duration.is_finite() or duration <= 0:
            raise ValueError("A cut duration must be positive and finite.")
        total += duration
        # Snap accumulated cut points to frame boundaries so rounding cannot stretch a recipe.
        boundary = round(total * FPS)
        shot["frames"] = boundary - last_boundary
        if shot["frames"] <= 0:
            raise ValueError("Every shot must contain at least one output frame.")
        last_boundary = boundary
    if total != DURATION:
        raise ValueError(f"Each edit must last exactly {DURATION} seconds.")
    return shots


def prepare_ambience(renderer, entry, scratch):
    """Extract and normalize 12 continuous seconds of source ambience after checking samples."""
    src, start = renderer.source(asset_entry(entry), "audio", DURATION)
    raw = scratch / "location.f32le"
    expected_samples = SAMPLE_RATE * DURATION
    signals = renderer.encode(
        "-ss", start, "-i", src, "-map", "0:a:0", "-vn", "-af",
        f"aformat=sample_rates={SAMPLE_RATE}:channel_layouts=stereo,"
        f"asettb=1/{SAMPLE_RATE},atrim=end_sample={expected_samples},ashowinfo",
        "-c:a", "pcm_f32le", "-f", "f32le", raw, loglevel="info", capture_stderr=True,
    )
    expected_pts = 0
    for pts, count in re.findall(r"pts:(-?\d+)\s+pts_time:[^\n]*?nb_samples:(\d+)", signals):
        if abs(int(pts) - expected_pts) > 1:
            raise ValueError("The source audio has a timestamp discontinuity.")
        expected_pts += int(count)
    if expected_pts != expected_samples or raw.stat().st_size != expected_samples * PCM_FRAME_BYTES:
        raise ValueError("The source audio does not supply a complete 12-second interval.")
    sound = scratch / "location.m4a"
    renderer.normalize_audio(renderer.pcm_input(raw), "anull", "Continuous location sound", sound)
    return sound


def assemble_video(renderer, selected, output, *, saturation=None):
    """Build a frame-accurate montage with uniform geometry and optional saturation."""
    inputs, filters = [], []
    for index, shot in enumerate(selected):
        path, start = renderer.source(shot, "video", shot["frames"] / FPS)
        rotation = {0: "", 90: "transpose=clock,", 270: "transpose=cclock,"}.get(shot.get("rotation", 0))
        if rotation is None:
            raise ValueError("Source rotation must be 0, 90, or 270 degrees.")
        inputs.extend(("-threads", "2", "-ss", start, "-t", shot["frames"] / FPS + 0.15, "-i", path))
        # The montage recipes keep the whole shot by padding each source to the same canvas.
        filters.append(
            f"[{index}:v:0]setpts=PTS-STARTPTS,fps={FPS},trim=end_frame={shot['frames']},{rotation}"
            f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos:out_range=tv,"
            f"pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p,setparams=range=limited"
            + (f",eq=saturation={saturation}" if saturation is not None else "")
            + f"[v{index}]"
        )
    signals = "".join(f"[v{index}]" for index in range(len(selected)))
    filters.append(f"{signals}concat=n={len(selected)}:v=1:a=0[edit]")
    renderer.encode(
        *inputs, "-filter_complex_threads", "2", "-filter_complex", ";".join(filters),
        "-map", "[edit]", "-an", "-c:v", "libx264", "-preset", "veryfast",
        "-crf", "19", "-threads", "4", "-bf", "0", "-map_metadata", "-1", output,
    )
    renderer.verify_video(renderer.probe(output)["streams"][0], DURATION)


def mux_audio(renderer, video, track, output):
    """Combine the verified picture with a complete AAC track and return audio packet hashes."""
    renderer.encode("-i", video, "-i", track, "-map", "0:v:0", "-map", "1:a:0",
                    "-c", "copy", "-map_metadata", "-1", "-movflags", "+faststart", output)
    streams = renderer.probe(output)["streams"]
    video, sound = streams
    renderer.verify_video(video, DURATION)
    if (sound["codec_name"], int(sound["sample_rate"]), sound["channels"], float(sound["duration"])) != (
        "aac", SAMPLE_RATE, 2, float(DURATION)
    ):
        raise ValueError(f"{output.name} audio has incorrect properties.")
    return renderer.stream_packets(output, "a:0")


def render_edit(renderer, selected, track, output):
    """Render a silent picture and mux the supplied uncut soundtrack into the output."""
    picture = output.with_name(output.stem + "-picture.mp4")
    assemble_video(renderer, selected, picture)
    return mux_audio(renderer, picture, track, output)


def render_scene(renderer, scene, scratch, output):
    """Verify slow and fast prototypes share their soundtrack and publish both edits."""
    if not re.fullmatch(r"[a-z0-9-]+", scene["id"]):
        raise ValueError("Invalid scene ID.")
    scratch.mkdir()
    output.mkdir(parents=True, exist_ok=True)
    seq = {"slow": checked_sequence(scene["slow"], (2, 3)), "fast": checked_sequence(scene["fast"], (5, 6))}
    track = prepare_ambience(renderer, scene["audio"], scratch)
    expected_audio = renderer.stream_packets(track, "a:0")
    outputs = {}
    for name, shots in seq.items():
        staging = scratch / (name + ".mp4")
        if not expected_audio or render_edit(renderer, shots, track, staging) != expected_audio:
            raise ValueError(f"{scene['id']}/{name} audio differs from the common track.")
        outputs[name] = staging
    beds = [loudness(renderer.ffmpeg, path) for path in outputs.values()]
    if beds[0] != beds[1] or abs(beds[0][0] + 18) > 2.1 or beds[0][1] > -1:
        raise ValueError(f"{scene['id']} has inconsistent or unexpected loudness: {beds}")
    if renderer.stream_packets(outputs["slow"], "v:0") == renderer.stream_packets(outputs["fast"], "v:0"):
        raise ValueError(f"{scene['id']} slow and fast have the same images.")
    proof = {"scene": scene["id"], "slow_shots": len(seq["slow"]), "fast_shots": len(seq["fast"]),
             "shared_audio_seconds": DURATION, "audio_packets": len(expected_audio),
             "lufs": beds[0][0], "dbtp": beds[0][1], "files": {}}
    for cut, staging in outputs.items():
        with staging.open("rb") as file:
            proof["files"][staging.name] = hashlib.file_digest(file, "sha256").hexdigest()
        staging.replace(output / staging.name)
    return proof


def main():
    """Render all named prototype scenes and record the verified output checksums."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=HERE / "prototype_manifest.json")
    args = parser.parse_args()
    try:
        scenes = read_json(args.manifest)["scenes"]
        if not scenes or len({scene["id"] for scene in scenes}) != len(scenes):
            raise ValueError("The selection must contain distinct scene IDs.")
        out = HERE / "rendered"
        out.mkdir(parents=True, exist_ok=True)
        with (
            (HERE / "render.log").open("w", encoding="utf-8") as log,
            tempfile.TemporaryDirectory(dir=out) as temporary,
        ):
            renderer = Renderer(log)
            report = []
            for scene in scenes:
                report.append(render_scene(renderer, scene, Path(temporary) / scene["id"], out / scene["id"]))
                print(f"Verified {scene['id']}: same continuous audio in both edits")
        write_json(HERE / "render-verification.json", {"scenes": report})
    except (KeyError, OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()

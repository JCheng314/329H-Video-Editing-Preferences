"""Render and verify the curated editing recipes and their two soundtracks."""

import hashlib
from pathlib import Path
import tempfile

from prototypes.render_prototypes import assemble_video, checked_sequence, mux_audio, prepare_ambience


def render_montage_batch(renderer, manifest, scenes, out):
    """Render eight edits per scene, verify unchanged soundtrack packets, and return checksums."""
    from render import ORIGINAL_AUDIO

    receipts = []
    with tempfile.TemporaryDirectory(dir=out) as directory:
        scratch = Path(directory)
        renderer.prepare_audio(manifest["music"], scratch, ORIGINAL_AUDIO)
        bach = scratch / "music.m4a"
        bach_packets = renderer.stream_packets(bach, "a:0")
        for scene in scenes:
            work = scratch / scene["id"]
            work.mkdir()
            destination = out / scene["id"]
            destination.mkdir(parents=True, exist_ok=True)
            natural = prepare_ambience(renderer, scene["audio"], work)
            location_packets = renderer.stream_packets(natural, "a:0")
            if not location_packets or not bach_packets or location_packets == bach_packets:
                raise ValueError(f"{scene['id']} must have two distinct complete audio tracks.")
            variants = []
            for fast, (label, shot_count) in enumerate((("slow", (2, 3)), ("fast", (5, 6)))):
                shots = checked_sequence(scene[label], shot_count)
                for vivid, saturation in enumerate((0.75, 1.25)):
                    picture = work / f"picture-{fast}-{vivid}.mp4"
                    assemble_video(renderer, shots, picture, saturation=saturation)
                    for music, (track, packets) in enumerate(((natural, location_packets), (bach, bach_packets))):
                        variant = 4 * fast + 2 * vivid + music
                        clip = work / f"{variant}.mp4"
                        if mux_audio(renderer, picture, track, clip) != packets:
                            raise ValueError(f"{scene['id']}/{variant} changed audio during the merge.")
                        with clip.open("rb") as stream:
                            digest = hashlib.file_digest(stream, "sha256").hexdigest()
                        variants.append({"variant": variant, "bytes": clip.stat().st_size, "sha256": digest})
            for item in variants:
                name = f"{item['variant']}.mp4"
                (work / name).replace(destination / name)
            receipts.append({"id": scene["id"], "variants": variants})
            print(f"Verified {scene['id']}: {len(variants)} variants", flush=True)
    return receipts


def verify_montage_scene(root, rendered, scene, music, ffmpeg, ffprobe):
    """Verify the rendered audio sources, level, duration, and picture invariants of one scene."""
    from verify_media import (audio_correlation, check_variant, loudness, require, samples, source_file,
                              video_packets)
    from render import SAMPLE_RATE

    base = rendered / scene["id"]
    files = [base / f"{variant}.mp4" for variant in range(8)]
    for file in files:
        check_variant(ffprobe, file)
    natural = samples(ffmpeg, files[0], channels=2, rate=SAMPLE_RATE)
    bach = samples(ffmpeg, files[1], channels=2, rate=SAMPLE_RATE)
    require(natural != bach and any(natural) and any(bach), f"{scene['id']} needs two distinct audio tracks")
    for index, file in enumerate(files):
        reference = bach if index & 1 else natural
        actual = samples(ffmpeg, file, channels=2, rate=SAMPLE_RATE)
        require(actual == reference, f"{file}'s audio changes within a soundtrack condition")
    path, start = source_file(root, scene["audio"], 12, "audio", ffprobe)
    source = samples(ffmpeg, path, start)
    natural_correlation = audio_correlation(source, samples(ffmpeg, files[0]))
    bach_correlation = audio_correlation(music, samples(ffmpeg, files[1]))
    require(natural_correlation >= 0.85 and bach_correlation >= 0.95,
            f"{scene['id']} audio differs from expected sources ({natural_correlation:.3f}, {bach_correlation:.3f})")
    for file in files[:2]:
        integrated, peak = loudness(ffmpeg, file)
        require(abs(round(integrated, 1) + 18) <= 2 and peak <= -1,
                f"{file} is outside the loudness range ({integrated:.2f} LUFS / {peak:.2f} dBTP)")
    packets = [video_packets(ffprobe, file) for file in files]
    require(all(packets[index] == packets[index + 1] for index in (0, 2, 4, 6)),
            f"{scene['id']} picture changed between the audio conditions")
    require(all(packets[first] != packets[second] for first, second in ((0, 2), (4, 6), (0, 4), (2, 6))),
            f"{scene['id']} pictures did not change as expected across editing conditions")
    return {"scene": scene["id"], "variants": len(files), "slow_shots": len(scene["slow"]),
            "fast_shots": len(scene["fast"]), "location_pcm_digest": hashlib.sha256(natural.tobytes()).hexdigest(),
            "location_source_correlation": round(natural_correlation, 4),
            "music_pcm_digest": hashlib.sha256(bach.tobytes()).hexdigest(),
            "music_source_correlation": round(bach_correlation, 4)}

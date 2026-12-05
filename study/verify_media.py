"""Check the source manifest and the eight rendered variants for each scene."""

import argparse
from array import array
from fractions import Fraction
import hashlib
import json
from math import isfinite, sqrt
from pathlib import Path
import re
import shutil
import subprocess
import sys

import protocol


STUDY = Path(__file__).resolve().parent
FPS = 24
FRAME_COUNT = 12 * FPS
BLOCK_SIZE = 2 * FPS
THUMBNAIL_WIDTH = 40
THUMBNAIL_HEIGHT = 24
LUMA_SIZE = THUMBNAIL_WIDTH * THUMBNAIL_HEIGHT
FRAME_SIZE = LUMA_SIZE * 3 // 2
AUDIO_RATE = 8_000
RENDER_AUDIO_RATE = 48_000
SLOW_ORDER = (0, 1, 2, 3, 4, 5)
FAST_ORDER = (0, 3, 1, 4, 2, 5)


class VerificationError(ValueError):
    """A required source or render failed a media check."""


def require(condition, message):
    """Raise VerificationError with the supplied diagnostic when an invariant fails."""
    if not condition:
        raise VerificationError(message)


def run(executable, *arguments, use_stderr=False):
    """Execute a media tool and return its raw output bytes, raising on failure."""
    result = subprocess.run(
        [str(executable), *map(str, arguments)], capture_output=True, check=False
    )
    require(
        result.returncode == 0,
        f"{Path(executable).name} failed: {result.stderr.decode(errors='replace').strip()}",
    )
    return result.stderr if use_stderr else result.stdout


def probe(executable, file):
    """Read stream and container metadata for an existing media file."""
    require(file.is_file(), f"Missing media: {file}")
    return json.loads(run(
        executable, "-v", "error", "-show_streams", "-show_format",
        "-of", "json", file,
    ))


def streams(metadata, kind):
    """Select all streams of the requested codec type from FFprobe metadata."""
    return [stream for stream in metadata["streams"] if stream["codec_type"] == kind]


def source_file(root, entry, seconds, kind, ffprobe):
    """Check source stream type and excerpt boundaries and return the file and start time."""
    file = root / entry["file"]
    start = float(entry["start"])
    require(isfinite(start) and start >= 0, f"Invalid start time for {file}: {start}")
    metadata = probe(ffprobe, file)
    candidates = streams(metadata, kind)
    require(candidates, f"No {kind} stream: {file}")
    duration = float(candidates[0].get("duration", metadata["format"]["duration"]))
    require(
        duration + 0.001 >= start + seconds,
        f"{file} ends at {duration:.3f}s; needs to cover {start + seconds:.3f}s",
    )
    return file, start


def thumbnails(ffmpeg, file, start=0, *, source=False):
    """Decode frames into small YUV images, matching the render geometry for source shots."""
    filters = f"scale={THUMBNAIL_WIDTH}:{THUMBNAIL_HEIGHT}:flags=area,format=yuv420p"
    duration = 12
    if source:
        filters = (
            f"setpts=PTS-STARTPTS,fps={FPS},"
            "scale=w='max(1280,ceil(720*dar/2)*2)':"
            "h='max(720,ceil(1280/dar/2)*2)':flags=lanczos,"
            f"crop=1280:720,setsar=1,format=yuv420p,{filters}"
        )
        duration = 6
    data = run(
        ffmpeg, "-v", "error", "-filter_threads", "1", "-ss", start,
        "-i", file, "-t", duration, "-map", "0:v:0", "-an",
        "-vf", filters, "-c:v", "rawvideo", "-threads", "1", "-f", "rawvideo", "pipe:1",
    )
    expected = duration * FPS * FRAME_SIZE
    require(len(data) == expected, f"Expected {expected // FRAME_SIZE} decoded frames: {file}")
    return [memoryview(data)[i:i + FRAME_SIZE] for i in range(0, expected, FRAME_SIZE)]


def ordered_frames(frames, order):
    """Reassemble two-second frame blocks in the requested pacing order."""
    return [
        frame
        for block in order
        for frame in frames[block * BLOCK_SIZE:(block + 1) * BLOCK_SIZE]
    ]


def luma_error(left, right):
    """Return mean and worst per-frame absolute luma differences between two clips."""
    differences = [
        sum(abs(a - b) for a, b in zip(first[:LUMA_SIZE], second[:LUMA_SIZE])) / LUMA_SIZE
        for first, second in zip(left, right)
    ]
    return sum(differences) / len(differences), max(differences)


def chroma_strength(frames):
    """Measure mean squared chroma distance from neutral over all thumbnail frames."""
    return sum(
        (u - 128) ** 2 + (v - 128) ** 2
        for frame in frames
        for u, v in zip(frame[LUMA_SIZE:LUMA_SIZE * 5 // 4], frame[LUMA_SIZE * 5 // 4:])
    ) / (len(frames) * LUMA_SIZE // 4)


def video_packets(ffprobe, file):
    """Verify 24-fps packet timestamps and return video payload hashes in playback order."""
    packets = json.loads(run(
        ffprobe, "-v", "error", "-select_streams", "v:0",
        "-show_packets", "-show_entries", "packet=pts_time,data_hash",
        "-show_data_hash", "sha256", "-of", "json", file,
    ))["packets"]
    require(len(packets) == FRAME_COUNT, f"Expected 288 video packets: {file}")
    require(
        all(abs(float(packet["pts_time"]) - i / FPS) <= 0.000001 for i, packet in enumerate(packets)),
        f"Uneven video frame timing: {file}",
    )
    return [packet["data_hash"] for packet in packets]


def samples(ffmpeg, file, start=0, *, channels=1, rate=AUDIO_RATE, duration=12):
    """Decode a timed excerpt to signed 16-bit PCM and check the expected sample count."""
    data = run(
        ffmpeg, "-v", "error", "-ss", start, "-i", file, "-t", duration,
        "-map", "0:a:0", "-ac", channels, "-ar", rate,
        "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1",
    )
    pcm = array("h")
    pcm.frombytes(data)
    if sys.byteorder == "big":
        pcm.byteswap()
    require(
        abs(len(pcm) - duration * rate * channels) <= rate * channels // 16,
        f"Incomplete audio: {file}",
    )
    return pcm


def audio_correlation(source, rendered, start=2 * AUDIO_RATE, end=10 * AUDIO_RATE, *, max_offset=80):
    """Find the highest normalized correlation across small allowed audio timing offsets."""
    # Exclude audio boundaries and allow a small decoder/resampler timing difference.
    expected = source[start:end:8]
    expected_energy = sum(value ** 2 for value in expected)
    correlations = []
    for offset in range(-max_offset, max_offset + 1):
        observed = rendered[start + offset:end + offset:8]
        observed_energy = sum(value ** 2 for value in observed)
        denominator = sqrt(expected_energy * observed_energy)
        if denominator:
            correlations.append(
                sum(a * b for a, b in zip(expected, observed)) / denominator
            )
    return max(correlations, default=0)


def loudness(ffmpeg, file):
    """Read integrated loudness in LUFS and true peak in dBTP from the decoded track."""
    diagnostic = run(
        ffmpeg, "-hide_banner", "-nostats", "-i", file, "-map", "0:a:0",
        "-af", "loudnorm=print_format=json", "-f", "null", "-",
        use_stderr=True,
    ).decode(errors="replace")
    match = re.search(r'{\s*"input_i".*?}', diagnostic, re.DOTALL)
    require(match, f"Could not measure loudness: {file}")
    result = json.loads(match[0])
    return float(result["input_i"]), float(result["input_tp"])


def check_variant(ffprobe, file):
    """Verify one 12-second edit's streams, frame count, geometry, and audio format."""
    metadata = probe(ffprobe, file)
    video = streams(metadata, "video")
    audio = streams(metadata, "audio")
    require(len(video) == 1, f"{file} should have one video stream")
    info = video[0]
    require((info["width"], info["height"]) == (1280, 720), f"Expected 1280×720: {file}")
    require(Fraction(info["avg_frame_rate"]) == FPS, f"Expected 24 fps: {file}")
    require(int(info["nb_frames"]) == FRAME_COUNT, f"Expected 288 video frames: {file}")
    require(abs(float(info["duration"]) - 12) <= 0.001, f"Expected 12s video: {file}")
    require(abs(float(metadata["format"]["duration"]) - 12) <= 0.05, f"Expected 12s MP4: {file}")
    require(len(audio) == 1, f"{file} should have one audio stream")
    sound = audio[0]
    require(
        (sound["codec_name"], int(sound["sample_rate"]), sound["channels"])
        == ("aac", RENDER_AUDIO_RATE, 2),
        f"Expected 48 kHz stereo AAC: {file}",
    )
    require(abs(float(sound["duration"]) - 12) <= 0.05, f"Expected 12s audio: {file}")


def check_original_track(ffmpeg, file, source_audio, order, scene_id):
    """Check original audio against the expected ordered source segments and level limits."""
    short_output = samples(ffmpeg, file)
    block = 2 * AUDIO_RATE
    margin = AUDIO_RATE // 5
    correlations = []
    for target, source in enumerate(order):
        expected = source_audio[source * block:(source + 1) * block]
        actual = short_output[target * block:(target + 1) * block]
        correlations.append(audio_correlation(expected, actual, margin, block - margin, max_offset=360))
    require(
        min(correlations) >= 0.45,
        f"{scene_id} original audio does not match its source order ({min(correlations):.3f})",
    )
    integrated, peak = loudness(ffmpeg, file)
    require(
        # Apply the tolerance at tenth-LU precision and preserve the measured value in the report.
        abs(round(integrated, 1) - (-18)) <= 2 and peak <= -1,
        f"{scene_id} original audio loudness/peak out of range ({integrated:.2f} LUFS / {peak:.2f} dBTP)",
    )
    return {"source_correlations": [round(value, 3) for value in correlations],
            "integrated_loudness_lufs": integrated, "true_peak_dbtp": peak}


def check_scene(root, rendered, scene, music, ffmpeg, ffprobe, *, original=False):
    """Validate the images and sounds of all eight legacy edits against their sources."""
    scene_id = scene["id"]
    require(len(scene["shots"]) == 2, f"{scene_id} should use two shots")
    source_frames = []
    source_audio = array("h")
    for shot in scene["shots"]:
        file, start = source_file(root, shot, 6, "video", ffprobe)
        source_frames.extend(thumbnails(ffmpeg, file, start, source=True))
        if original:
            source_file(root, shot, 6, "audio", ffprobe)
            sound = samples(ffmpeg, file, start, duration=6)
            require(len(sound) >= 6 * AUDIO_RATE, f"Original audio cuts off before the shot ends: {file}")
            require(sqrt(sum(value ** 2 for value in sound) / len(sound)) >= 16,
                    f"Original audio is effectively silent: {file}")
            source_audio.extend(sound[:6 * AUDIO_RATE])
    files = [rendered / scene_id / f"{variant}.mp4" for variant in range(8)]
    for file in files:
        check_variant(ffprobe, file)

    baseline_audio = samples(ffmpeg, files[1])
    stereo_music = samples(ffmpeg, files[1], channels=2, rate=RENDER_AUDIO_RATE)
    rms = sqrt(sum(value ** 2 for value in baseline_audio) / len(baseline_audio))
    require(rms >= 30, f"{scene_id} music audio is effectively silent")
    require(max(abs(value) for value in stereo_music) < 32767, f"{scene_id} music clips")
    correlation = audio_correlation(music, baseline_audio)
    require(correlation >= 0.95, f"{scene_id} audio differs from source music ({correlation:.3f})")
    integrated_loudness, true_peak = loudness(ffmpeg, files[1])
    require(
        abs(integrated_loudness - (-18)) <= 1 and true_peak <= -1,
        f"{scene_id} music loudness/peak out of range "
        f"({integrated_loudness:.2f} LUFS / {true_peak:.2f} dBTP)",
    )

    frames = {}
    packets = {}
    source_errors = []
    original_checks = {}
    original_pcm = {}
    for variant in (0, 2, 4, 6):
        without_music, with_music = files[variant:variant + 2]
        packets[variant] = video_packets(ffprobe, without_music)
        require(
            packets[variant] == video_packets(ffprobe, with_music),
            f"{scene_id} variants {variant} and {variant + 1} have different video",
        )
        audio = samples(ffmpeg, without_music, channels=2, rate=RENDER_AUDIO_RATE)
        order = FAST_ORDER if variant & 4 else SLOW_ORDER
        if original:
            pace = "fast" if variant & 4 else "slow"
            require(audio != stereo_music and any(audio), f"{without_music} lacks distinct original sound")
            if pace not in original_pcm:
                original_checks[pace] = check_original_track(ffmpeg, without_music, source_audio, order, scene_id)
                original_pcm[pace] = audio
            else:
                require(audio == original_pcm[pace], f"{without_music} changes the original track across color levels")
        else:
            require(not any(audio), f"{without_music} contains sound")
        if variant:
            require(
                samples(ffmpeg, with_music, channels=2, rate=RENDER_AUDIO_RATE) == stereo_music,
                f"{scene_id} variant {variant + 1} changes the music track",
            )
        frames[variant] = thumbnails(ffmpeg, without_music)
        mean, worst = luma_error(ordered_frames(source_frames, order), frames[variant])
        require(
            mean <= 3 and worst <= 11,
            f"{scene_id} variant {variant} does not match source order "
            f"(mean/worst luma deviation {mean:.2f}/{worst:.2f})",
        )
        source_errors.append(mean)

    wrong_order_error, _ = luma_error(frames[0], frames[4])
    require(wrong_order_error >= 2, f"{scene_id} pacing conditions lack distinct cut patterns")
    for slow in (0, 2):
        require(
            ordered_frames(packets[slow], FAST_ORDER) == packets[slow + 4],
            f"{scene_id} pacing changes the video packets or order at variants {slow}/{slow + 4}",
        )

    saturation_ratios = []
    for dull in (0, 4):
        mean, worst = luma_error(frames[dull], frames[dull + 2])
        require(
            mean <= 1.5 and worst <= 5,
            f"{scene_id} color manipulation changes luma "
            f"(mean/worst deviation {mean:.2f}/{worst:.2f})",
        )
        muted_strength = chroma_strength(frames[dull])
        vivid_strength = chroma_strength(frames[dull + 2])
        require(vivid_strength >= 1, f"{scene_id} has insufficient vivid chroma")
        ratio = sqrt(vivid_strength / max(muted_strength, 0.01))
        require(ratio >= 1.15, f"{scene_id} chroma separation is too small ({ratio:.2f}×)")
        saturation_ratios.append(ratio)

    result = {
        "scene": scene_id,
        "variants": len(files),
        "maximum_mean_source_luma_error": round(max(source_errors), 3),
        "vivid_to_muted_chroma_ratios": [round(ratio, 3) for ratio in saturation_ratios],
        "music_source_correlation": round(correlation, 4),
        "music_integrated_loudness_lufs": integrated_loudness,
        "music_true_peak_dbtp": true_peak,
        "music_pcm_digest": hashlib.sha256(stereo_music.tobytes()).hexdigest(),
    }
    if original:
        result["original_sound"] = original_checks
    return result


def require_credits(entry, name):
    """Require source, license, and credit text on a media manifest entry."""
    for key in ("source", "license", "credit"):
        require(isinstance(entry.get(key), str) and entry[key].strip(), f"{name} lacks {key}")


def verify(root, ffmpeg, ffprobe, pilot_only, *, rendered=None, main_only=False, manifest_path=None):
    """Check the selected study scenes and verify that their Bach tracks match exactly."""
    manifest = json.loads((manifest_path or root / "media_sources.json").read_text(encoding="utf-8-sig"))
    treatment = manifest.get("audio_treatment", protocol.SILENCE_VS_MUSIC)
    require(treatment in (protocol.SILENCE_VS_MUSIC, protocol.ORIGINAL_VS_MUSIC,
                          protocol.AMBIENCE_VS_MUSIC), "Unknown audio treatment")
    music_entry = manifest["music"]
    require_credits(music_entry, "Music")
    music_file, music_start = source_file(root, music_entry, 12, "audio", ffprobe)
    music = samples(ffmpeg, music_file, music_start)
    scenes = manifest["scenes"]
    ids = set()
    for scene in scenes:
        scene_id = scene["id"]
        require(re.fullmatch(r"[A-Za-z0-9_-]+", scene_id), f"Invalid scene id: {scene_id}")
        require(scene_id not in ids, f"Duplicate scene id: {scene_id}")
        ids.add(scene_id)
        require_credits(scene, scene_id)
        require(isinstance(scene["pilot"], bool), f"Invalid pilot flag: {scene_id}")
        require(isinstance(scene["group"], str) and scene["group"].strip(), f"Missing group: {scene_id}")
    selected = [
        scene for scene in scenes
        if not (pilot_only and not scene["pilot"]) and not (main_only and scene["pilot"])
    ]
    require(selected, "No scenes selected")
    rendered = rendered or root / "rendered"
    if treatment == protocol.AMBIENCE_VS_MUSIC:
        from montage_pipeline import verify_montage_scene

        report = [verify_montage_scene(root, rendered, scene, music, ffmpeg, ffprobe) for scene in selected]
    else:
        report = [check_scene(root, rendered, scene, music, ffmpeg, ffprobe,
                              original=treatment == protocol.ORIGINAL_VS_MUSIC) for scene in selected]
    require(len({row["music_pcm_digest"] for row in report}) == 1, "Music differs between scenes")
    return report


def find_binary(root, name):
    """Locate an FFmpeg tool in project tools or on PATH, returning None if unavailable."""
    tools = root / "tools"
    portable = sorted(tools.glob(f"*/bin/{name}.exe"), reverse=True)
    local = tools / f"{name}.exe"
    if portable:
        return portable[0]
    if local.is_file():
        return local
    return shutil.which(name)


def main():
    """Run media verification and print the scene-level JSON report or a failure message."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study", type=Path, default=STUDY)
    parser.add_argument("--ffmpeg")
    parser.add_argument("--ffprobe")
    parser.add_argument("--rendered", type=Path, help="Override the rendered video directory")
    parser.add_argument("--manifest", type=Path, help="Override the source manifest")
    phase = parser.add_mutually_exclusive_group()
    phase.add_argument("--pilot-only", action="store_true")
    phase.add_argument("--main-only", action="store_true")
    args = parser.parse_args()
    try:
        root = args.study.resolve()
        ffmpeg = args.ffmpeg or find_binary(root, "ffmpeg")
        ffprobe = args.ffprobe or find_binary(root, "ffprobe")
        require(ffmpeg and ffprobe, "Provide both --ffmpeg and --ffprobe")
        report = verify(
            root, ffmpeg, ffprobe, args.pilot_only,
            rendered=args.rendered, main_only=args.main_only, manifest_path=args.manifest,
        )
    except (VerificationError, KeyError, OSError, ValueError, TypeError) as error:
        print(f"Media verification failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps({"scenes": report, "variants_checked": 8 * len(report)}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

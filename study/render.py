"""Render and verify the eight factorial variants of each selected scene."""

import argparse
import hashlib
import json
import math
import re
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parent
FPS = 24
WIDTH, HEIGHT = 1280, 720
SAMPLE_RATE = 48000
SEGMENT_SECONDS = 2
SHOT_SECONDS = 6
DURATION = 12
SLOW = (0, 1, 2, 3, 4, 5)
FAST = (0, 3, 1, 4, 2, 5)
ORIGINAL_AUDIO = 'original-vs-music'
SILENT_AUDIO = 'silence-vs-music'
# Packed float32 PCM has four bytes per sample in each of two channels.
PCM_FRAME_BYTES = 4 * 2


def binary(name):
    """Locate the requested FFmpeg executable in the portable tools directory or on PATH."""
    portable = sorted((ROOT / 'tools').glob(f'*/bin/{name}.exe'), reverse=True)
    local = ROOT / 'tools' / f'{name}.exe'
    executable = str(portable[0]) if portable else str(local) if local.is_file() else shutil.which(name)
    if executable is None:
        raise ValueError(f'{name} was not found in study/tools or on PATH')
    return executable


class Renderer:
    """Run FFmpeg tools with a persistent command log and cached source metadata."""
    def __init__(self, log):
        """Locate compatible FFmpeg and FFprobe executables and initialize the probe cache."""
        self.log = log
        self.ffmpeg = binary('ffmpeg')
        self.ffprobe = binary('ffprobe')
        for program in (self.ffmpeg, self.ffprobe):
            version = self.run(program, '-version').splitlines()[0]
            match = re.search(r' version n?(\d+)[.-]', version)
            if not match or int(match[1]) < 6:
                raise ValueError(f'FFmpeg and FFprobe 6+ are required. Found {version}')
        self.probed = {}

    def run(self, program, *args, cwd=None, capture_stderr=False):
        """Run and log a media command, raising on failure and returning the requested output."""
        command = [str(arg) for arg in (program, *args)]
        print(shlex.join(command), file=self.log, flush=True)
        result = subprocess.run(command, cwd=cwd, capture_output=True, text=True,
                                encoding='utf-8', errors='replace', check=False)
        if result.stderr:
            print(result.stderr, file=self.log, flush=True)
        if result.returncode:
            raise RuntimeError(f'{Path(program).name} exited with status {result.returncode}: '
                               f'{result.stderr.strip()}')
        return result.stderr if capture_stderr else result.stdout

    def encode(self, *args, cwd=None, loglevel='error', capture_stderr=False):
        """Invoke FFmpeg in noninteractive mode with the requested logging and output options."""
        return self.run(self.ffmpeg, '-hide_banner', '-nostdin', '-loglevel', loglevel,
                        '-y', *args, cwd=cwd, capture_stderr=capture_stderr)

    def probe(self, path):
        """Return FFprobe stream and container metadata for a media file."""
        return json.loads(self.run(self.ffprobe, '-v', 'error', '-show_streams',
                                   '-show_format', '-of', 'json', path))

    def source(self, entry, kind, duration):
        """Resolve a manifest entry and validate that the requested stream covers the excerpt."""
        path, start = ROOT / entry['file'], float(entry['start'])
        if not math.isfinite(start) or start < 0 or not path.is_file():
            raise ValueError(f'Invalid media file or start time: {path}, {start}')
        if path not in self.probed:
            self.probed[path] = self.probe(path)
            print(json.dumps(self.probed[path], indent=2), file=self.log, flush=True)
        info = self.probed[path]
        stream = next((s for s in info['streams'] if s['codec_type'] == kind), None)
        if stream is None:
            raise ValueError(f'{path} has no {kind} stream')
        length = stream.get('duration', info['format'].get('duration'))
        if length not in (None, 'N/A') and start + duration > float(length) + 0.001:
            raise ValueError(f'{path} does not cover seconds {start:g} through {start + duration:g}')
        return path, start

    def measure_audio(self, input_args, filters, description):
        """Measure the first loudness pass and build the filter for the normalization pass."""
        target = 'I=-18:TP=-1.5:LRA=11'
        diagnostics = self.encode(*input_args, '-map', '0:a:0', '-af',
                                  f'{filters},loudnorm={target}:print_format=json', '-f', 'null',
                                  '-', loglevel='info', capture_stderr=True)
        measurement = re.findall(r'\{\s*"input_i".*?\}', diagnostics, re.S)
        if not measurement:
            raise RuntimeError('FFmpeg did not emit loudness measurements')
        stats = json.loads(measurement[-1])
        measured = {'I': 'input_i', 'TP': 'input_tp', 'LRA': 'input_lra', 'thresh': 'input_thresh'}
        if not all(math.isfinite(float(stats[field])) for field in (*measured.values(), 'target_offset')):
            raise ValueError(f'{description} has no measurable loudness')
        options = ':'.join(f'measured_{name}={stats[field]}' for name, field in measured.items())
        return f'loudnorm={target}:{options}:offset={stats["target_offset"]}:linear=true'

    @staticmethod
    def audio_encode_options():
        """Return the common 12-second stereo AAC encoding settings."""
        return ('-t', DURATION, '-c:a', 'aac', '-b:a', '128k', '-ar', SAMPLE_RATE,
                '-ac', '2', '-map_metadata', '-1')

    def normalize_audio(self, input_args, filters, description, output):
        """Measure a track, normalize its loudness, and encode it to the given output file."""
        normalization = self.measure_audio(input_args, filters, description)
        self.encode(*input_args, '-map', '0:a:0', '-af', f'{filters},{normalization}',
                    *self.audio_encode_options(), output)

    def prepare_audio(self, music, work, audio_treatment):
        """Create the common normalized music track and the silent track when required."""
        source, start = self.source(music, 'audio', DURATION)
        trim = f'atrim=duration={DURATION},asetpts=PTS-STARTPTS,aformat=channel_layouts=stereo'
        self.normalize_audio(('-ss', start, '-i', source), trim, 'Music excerpt', work / 'music.m4a')
        if audio_treatment == SILENT_AUDIO:
            self.encode('-f', 'lavfi', '-i', f'anullsrc=channel_layout=stereo:sample_rate={SAMPLE_RATE}',
                        *self.audio_encode_options(), work / 'silent.m4a')

    @staticmethod
    def pcm_input(path):
        """Describe a raw interleaved stereo float32 input for FFmpeg."""
        return ('-f', 'f32le', '-ar', SAMPLE_RATE, '-ch_layout', 'stereo', '-i', path)

    def video_start_offset(self, source, start):
        """Measure the first decoded video frame's time relative to the requested seek."""
        # Video starts at the first decoded frame FFmpeg keeps after the seek.
        diagnostics = self.encode('-ss', start, '-i', source, '-map', '0:v:0', '-vf',
                                  'showinfo', '-frames:v', 1, '-f', 'null', '-',
                                  loglevel='info', capture_stderr=True)
        first = re.search(r'n:\s*0\s+pts:\s*-?\d+\s+pts_time:(\S+)', diagnostics)
        if not first:
            raise ValueError(f'{source} has no timestamped video frame at {start:g}s')
        return float(first[1])

    def prepare_original_audio(self, scene, work):
        """Check, align, and reorder the source audio to follow each legacy pacing recipe."""
        segment_bytes = SEGMENT_SECONDS * SAMPLE_RATE * PCM_FRAME_BYTES
        shot_samples = SHOT_SECONDS * SAMPLE_RATE
        segments = []
        for index, shot in enumerate(scene['shots']):
            source, start = self.source(shot, 'audio', SHOT_SECONDS)
            aligned_start = start + self.video_start_offset(source, start)
            raw_shot = work / f'shot{index}.f32le'
            filters = (f'aformat=sample_rates={SAMPLE_RATE}:channel_layouts=stereo,'
                       f'asettb=1/{SAMPLE_RATE},atrim=start=0:end_sample={shot_samples},ashowinfo')
            diagnostics = self.encode('-ss', f'{aligned_start:.6f}', '-i', source, '-map', '0:a:0',
                                      '-af', filters, '-f', 'f32le', '-c:a', 'pcm_f32le', raw_shot,
                                      loglevel='info', capture_stderr=True)
            samples = raw_shot.read_bytes()
            description = f'{scene["id"]} shot {index + 1} original audio at {aligned_start:.6f}s'
            if len(samples) != shot_samples * PCM_FRAME_BYTES:
                raise ValueError(f'{description} does not cover all {SHOT_SECONDS} seconds')
            expected_pts = 0
            for pts, count in re.findall(r'pts:(-?\d+)\s+pts_time:[^\n]*?nb_samples:(\d+)', diagnostics):
                if abs(int(pts) - expected_pts) > 1:
                    raise ValueError(f'{description} has missing or discontinuous audio samples')
                expected_pts += int(count)
            if expected_pts != shot_samples:
                raise ValueError(f'{description} does not have timestamps for all audio samples')
            self.measure_audio(self.pcm_input(raw_shot), 'anull', description)
            segments.extend(samples[offset:offset + segment_bytes]
                            for offset in range(0, len(samples), segment_bytes))

        for fast, order in enumerate((SLOW, FAST)):
            raw_track = work / f'original{fast}.f32le'
            raw_track.write_bytes(b''.join(segments[index] for index in order))
            self.normalize_audio(self.pcm_input(raw_track), 'anull', f'{scene["id"]} original audio',
                                 work / f'original{fast}.m4a')

    def encode_shot(self, shot, work, first_segment, saturation):
        """Encode a six-second source shot into three two-second color-treated segments."""
        path, start = self.source(shot, 'video', SHOT_SECONDS)
        # Scale to fill before cropping so sources with different aspect ratios share a frame.
        filters = (f'setpts=PTS-STARTPTS,fps={FPS},trim=end_frame={FPS * SHOT_SECONDS},'
                   f"scale=w='max({WIDTH},ceil({HEIGHT}*dar/2)*2)':"
                   f"h='max({HEIGHT},ceil({WIDTH}/dar/2)*2)':flags=lanczos,"
                   f'crop={WIDTH}:{HEIGHT},setsar=1,format=yuv420p,eq=saturation={saturation}')
        self.encode('-ss', start, '-i', path, '-map', '0:v:0', '-an', '-vf', filters,
                    '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '19', '-threads', '4',
                    '-g', FPS * SEGMENT_SECONDS, '-sc_threshold', '0', '-bf', '0',
                    '-x264-params', 'open-gop=0', '-map_metadata', '-1',
                    '-f', 'segment', '-segment_time', SEGMENT_SECONDS, '-reset_timestamps', '1',
                    '-segment_start_number', first_segment, work / 'part%02d.mp4')
        for index in range(first_segment, first_segment + 3):
            self.verify_video(self.probe(work / f'part{index:02d}.mp4')['streams'][0], SEGMENT_SECONDS)

    @staticmethod
    def verify_video(stream, seconds):
        """Check that a video stream exactly matches the requested duration and render format."""
        properties = (stream['codec_name'], stream['width'], stream['height'], stream['pix_fmt'],
                      stream['avg_frame_rate'], int(stream['nb_frames']), float(stream['duration']))
        expected = ('h264', WIDTH, HEIGHT, 'yuv420p', f'{FPS}/1', FPS * seconds, float(seconds))
        if properties != expected:
            raise RuntimeError(f'Unexpected video stream format {properties}, expected {expected}')

    def stream_packets(self, file, stream, cwd=None):
        """Return ordered SHA-256 packet hashes for the selected media stream."""
        output = self.run(self.ffprobe, '-v', 'error', '-select_streams', stream,
                          '-show_packets', '-show_entries', 'packet=data_hash', '-show_data_hash',
                          'sha256', '-of', 'csv=p=0', file, cwd=cwd)
        return [line.split(',')[-1] for line in output.splitlines() if 'SHA256:' in line]

    def render_scene(self, scene, work, destination, audio, audio_treatment):
        """Create and verify eight legacy edits of one scene, then return their checksums."""
        if len(scene['shots']) != 2:
            raise ValueError(f'{scene["id"]} must have exactly two shots')
        work.mkdir()
        destination.mkdir(parents=True, exist_ok=True)
        music_track = work.parent / 'music.m4a'
        if audio_treatment == ORIGINAL_AUDIO:
            self.prepare_original_audio(scene, work)
            untreated_tracks = [work / f'original{fast}.m4a' for fast in range(2)]
        else:
            untreated_tracks = [work.parent / 'silent.m4a'] * 2
        scene_audio = {**audio}
        for track in set(untreated_tracks) - scene_audio.keys():
            scene_audio[track] = self.stream_packets(track, 'a:0')
        for vivid, saturation in enumerate((0.75, 1.25)):
            for index, shot in enumerate(scene['shots']):
                self.encode_shot(shot, work, 3 * index, saturation)
            segments = [self.stream_packets(f'part{index:02d}.mp4', 'v:0', work) for index in SLOW]
            for fast, order in enumerate((SLOW, FAST)):
                (work / 'parts.txt').write_text(''.join(f"file 'part{i:02d}.mp4'\n" for i in order),
                                                encoding='ascii')
                expected_packets = [packet for index in order for packet in segments[index]]
                for music, track in enumerate((untreated_tracks[fast], music_track)):
                    variant = 4 * fast + 2 * vivid + music
                    target = work / f'{variant}.mp4'
                    self.encode('-f', 'concat', '-safe', '1', '-auto_convert', '0', '-i', 'parts.txt',
                                '-i', track, '-map', '0:v:0', '-map', '1:a:0',
                                '-c', 'copy', '-map_metadata', '-1', '-movflags', '+faststart', target, cwd=work)
                    streams = self.probe(target)['streams']
                    if len(streams) != 2:
                        raise RuntimeError(f'{target} does not have exactly two streams')
                    self.verify_video(streams[0], DURATION)
                    sound = streams[1]
                    properties = (sound['codec_name'], int(sound['sample_rate']), sound['channels'],
                                  float(sound['duration']))
                    if properties != ('aac', SAMPLE_RATE, 2, float(DURATION)):
                        raise RuntimeError(f'{target} has unexpected audio properties: {properties}')
                    if self.stream_packets(target, 'v:0') != expected_packets:
                        raise RuntimeError(f'{target} changed the video packets or their order')
                    if self.stream_packets(target, 'a:0') != scene_audio[track]:
                        raise RuntimeError(f'{target} changed the {track.stem} audio packets')
        results = []
        for variant in range(8):
            output = destination / f'{variant}.mp4'
            (work / output.name).replace(output)
            digest = hashlib.sha256()
            with output.open('rb') as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                    digest.update(chunk)
            results.append({'variant': variant, 'bytes': output.stat().st_size,
                            'sha256': digest.hexdigest()})
        return results


def main():
    """Render the requested phase and write per-variant verification receipts."""
    from protocol import AMBIENCE_VS_MUSIC

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--phase', required=True, choices=('pilot', 'main'))
    parser.add_argument('--manifest', type=Path, default=ROOT / 'media_sources.json')
    parser.add_argument('--output', type=Path, default=ROOT / 'rendered')
    parser.add_argument('--logs', type=Path, default=ROOT / 'render_logs')
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding='utf-8-sig'))
    audio_treatment = manifest.get('audio_treatment', SILENT_AUDIO)
    if audio_treatment not in (SILENT_AUDIO, ORIGINAL_AUDIO, AMBIENCE_VS_MUSIC):
        parser.error(f'Unsupported audio treatment: {audio_treatment}')
    scenes = [scene for scene in manifest['scenes'] if scene['pilot'] is (args.phase == 'pilot')]
    ids = [scene['id'] for scene in scenes]
    if not ids or len(set(ids)) != len(ids) or any(not re.fullmatch(r'[A-Za-z0-9_-]+', s) for s in ids):
        parser.error(f'{args.phase} must have scenes with unique, safe IDs')
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    args.logs.mkdir(parents=True, exist_ok=True)
    with (args.logs / f'{args.phase}.log').open('w', encoding='utf-8') as log:
        renderer = Renderer(log)
        if audio_treatment == AMBIENCE_VS_MUSIC:
            from montage_pipeline import render_montage_batch

            results = render_montage_batch(renderer, manifest, scenes, out)
            (args.logs / f'{args.phase}.json').write_text(json.dumps(results, indent=2) + '\n', encoding='utf-8')
            return
        results = []
        with tempfile.TemporaryDirectory(dir=out) as temp:
            work = Path(temp)
            renderer.prepare_audio(manifest['music'], work, audio_treatment)
            audio = {track: renderer.stream_packets(track, 'a:0') for track in work.glob('*.m4a')}
            for scene in scenes:
                scene_id = scene['id']
                variants = renderer.render_scene(scene, work / scene_id, out / scene_id, audio,
                                                 audio_treatment)
                shutil.rmtree(work / scene_id)
                results.append({'id': scene_id, 'variants': variants})
                print(f'Verified {scene_id}: {len(variants)} variants', flush=True)
        (args.logs / f'{args.phase}.json').write_text(json.dumps(results, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()

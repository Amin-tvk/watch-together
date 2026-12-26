#!/usr/bin/env python3
"""Isolated FFmpeg worker. Jobs arrive through a private shared directory."""

import json
import math
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(os.environ.get("WATCH_UPLOAD_ROOT", "/data"))
INCOMING = ROOT / "incoming"
JOBS = ROOT / "jobs"
PROCESSED = ROOT / "processed"
WORKER = ROOT / "worker"
ID_RE = re.compile(r"^[a-f0-9]{32}$")
DEMUXERS = {
    ".mp4": "mov",
    ".mov": "mov",
    ".mkv": "matroska",
    ".webm": "matroska",
    ".avi": "avi",
}
TEXT_SUBTITLES = {"subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text"}
MIN_FREE = int(os.environ.get("WATCH_UPLOAD_MIN_FREE_BYTES", str(2 * 1024**3)))
QUOTA = int(os.environ.get("WATCH_UPLOAD_QUOTA_BYTES", str(15 * 1024**3)))
MAX_DURATION = int(os.environ.get("WATCH_MEDIA_MAX_DURATION", str(12 * 3600)))
JOB_TIMEOUT = int(os.environ.get("WATCH_MEDIA_JOB_TIMEOUT", str(6 * 3600)))
THREADS = max(1, int(os.environ.get("WATCH_MEDIA_THREADS", "2")))

stopping = threading.Event()
state_lock = threading.Lock()
active_id = None


class Cancelled(Exception):
    pass


class ProcessingError(Exception):
    pass


def atomic_json(path, value):
    path = Path(path)
    temp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(value, output, ensure_ascii=False)
        os.replace(temp, path)
    finally:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass


def read_json(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > 1_000_000:
            raise ValueError("Invalid metadata")
        return json.loads(source.read().decode("utf-8"))


def remove_tree(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISDIR(info.st_mode):
        shutil.rmtree(path, ignore_errors=True)
    else:
        path.unlink(missing_ok=True)


def size_of(path):
    total = 0
    for base, _, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                info = os.lstat(os.path.join(base, name))
                if stat.S_ISREG(info.st_mode):
                    total += info.st_size
            except FileNotFoundError:
                pass
    return total


def number(value, default=0.0):
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (TypeError, ValueError):
        return default


def input_args(path, ext):
    demuxer = DEMUXERS[ext]
    args = [
        "-protocol_whitelist", "file",
        "-format_whitelist", "mov,matroska,webm,avi",
    ]
    if demuxer == "mov":
        args += ["-enable_drefs", "0", "-use_absolute_path", "0"]
    return args + ["-f", demuxer, "-i", str(path)]


def heartbeat():
    while True:
        with state_lock:
            current = active_id
        try:
            atomic_json(WORKER / "heartbeat.json", {"at": time.time(), "active": current})
        except OSError as error:
            print(f"Heartbeat error: {error.errno}", flush=True)
        if stopping.wait(2):
            return


def set_active(value):
    global active_id
    with state_lock:
        active_id = value
    atomic_json(WORKER / "heartbeat.json", {"at": time.time(), "active": value})


class Job:
    def __init__(self, data):
        self.id = str(data.get("id") or "")
        self.ext = str(data.get("ext") or "")
        if not ID_RE.fullmatch(self.id) or self.ext not in DEMUXERS:
            raise ProcessingError("Invalid processing job.")
        self.input = INCOMING / self.id / f"{self.id}{self.ext}"
        self.output = PROCESSED / self.id
        self.started = time.monotonic()
        self.status = {"status": "processing", "progress": 0}
        self.last_disk_check = 0

    def check(self):
        if stopping.is_set():
            raise Cancelled()
        if not (JOBS / f"{self.id}.json").is_file():
            raise Cancelled()
        if time.monotonic() - self.started > JOB_TIMEOUT:
            raise ProcessingError("Video processing took too long.")
        now = time.monotonic()
        if now - self.last_disk_check >= 2:
            self.last_disk_check = now
            if shutil.disk_usage(ROOT).free < MIN_FREE:
                raise ProcessingError("The server ran out of disk space while processing this video.")
            if size_of(INCOMING) + size_of(PROCESSED) > QUOTA:
                raise ProcessingError("The upload storage limit has been reached.")

    def update(self, **values):
        self.status.update(values)
        if (JOBS / f"{self.id}.json").is_file():
            atomic_json(self.output / "status.json", self.status)

    def run(self, args, timeout=None, progress=None, capture=False):
        self.check()
        started = time.monotonic()
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            proc = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE if progress else out,
                stderr=err,
                start_new_session=True,
                close_fds=True,
            )
            reader = None
            if progress:
                def consume():
                    try:
                        for line in iter(proc.stdout.readline, b""):
                            key, _, value = line.decode("ascii", "replace").strip().partition("=")
                            if key in ("out_time_us", "out_time_ms"):
                                progress(number(value) / 1_000_000)
                    except Exception:
                        pass
                reader = threading.Thread(target=consume, daemon=True)
                reader.start()
            try:
                while proc.poll() is None:
                    self.check()
                    if timeout and time.monotonic() - started > timeout:
                        raise ProcessingError("Video inspection or processing timed out.")
                    if progress:
                        progress(None)
                    time.sleep(0.25)
                self.check()
            finally:
                if proc.poll() is None:
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        os.killpg(proc.pid, signal.SIGKILL)
                        proc.wait()
                    except ProcessLookupError:
                        proc.wait()
                if reader:
                    reader.join(timeout=2)
                    proc.stdout.close()
            out.seek(0)
            data = out.read(4_000_000) if capture else b""
            return proc.returncode, data


def probe(job):
    info = job.input.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ProcessingError("The uploaded video is unavailable.")
    args = [
        "ffprobe", "-v", "error",
        *input_args(job.input, job.ext),
        "-show_entries",
        "format=format_name,duration,start_time:format_tags=major_brand:"
        "stream=index,codec_type,codec_name,profile,width,height,pix_fmt,channels,duration,sample_rate:"
        "stream_disposition=attached_pic,default,forced:stream_tags=language,title",
        "-of", "json",
    ]
    code, data = job.run(args, timeout=60, capture=True)
    if code != 0:
        raise ProcessingError("The uploaded file is not a readable video.")
    try:
        result = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ProcessingError("The uploaded file is not a readable video.")
    fmt = result.get("format") or {}
    formats = set(str(fmt.get("format_name") or "").split(","))
    expected = DEMUXERS[job.ext]
    if expected not in formats:
        raise ProcessingError("The file content does not match its video format.")
    streams = result.get("streams") or []
    if len(streams) > 64:
        raise ProcessingError("The video contains too many media streams.")
    videos = [
        s for s in streams
        if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")
    ]
    if not videos:
        raise ProcessingError("The uploaded file does not contain a video stream.")
    video = next((s for s in videos if (s.get("disposition") or {}).get("default")), videos[0])
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    audio = next((s for s in audios if (s.get("disposition") or {}).get("default")), audios[0] if audios else None)
    subtitles = [s for s in streams if s.get("codec_type") == "subtitle"]
    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)
    if width <= 0 or height <= 0 or width > 8192 or height > 8192:
        raise ProcessingError("The video dimensions are not supported.")
    duration = number(fmt.get("duration")) or number(video.get("duration"))
    if duration > MAX_DURATION:
        raise ProcessingError("The video is longer than the allowed duration.")
    return {
        "video": video,
        "audio": audio,
        "subtitles": subtitles,
        "duration": max(0.0, duration),
        "width": width,
        "height": height,
    }


def browser_h264(video):
    return (
        video.get("codec_name") == "h264"
        and video.get("pix_fmt") in ("yuv420p", "yuvj420p")
        and int(video.get("width") or 0) % 2 == 0
        and int(video.get("height") or 0) % 2 == 0
    )


def choose_plan(ext, media):
    video = media["video"]
    audio = media["audio"]
    acodec = audio.get("codec_name") if audio else None
    channels = int(audio.get("channels") or 0) if audio else 0
    vcodec = video.get("codec_name")
    h264 = browser_h264(video)

    if ext == ".mp4" and h264 and (audio is None or acodec in ("aac", "mp3")):
        return {"playback": "file", "mode": "direct", "video": "copy", "audio": "copy"}
    if (
        ext == ".webm"
        and vcodec in ("vp8", "vp9")
        and video.get("pix_fmt") in ("yuv420p", "yuvj420p")
        and (audio is None or acodec in ("opus", "vorbis"))
    ):
        return {"playback": "file", "mode": "direct", "video": "copy", "audio": "copy"}

    video_action = "copy" if h264 else "h264"
    if audio is None:
        audio_action = "none"
    elif acodec == "aac" and channels <= 2:
        audio_action = "copy"
    else:
        audio_action = "aac"
    if video_action == "h264":
        mode = "transcode"
    elif audio_action == "aac":
        mode = "audio"
    else:
        mode = "remux"
    return {"playback": "hls", "mode": mode, "video": video_action, "audio": audio_action}


def ffmpeg_base(job):
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-threads", str(THREADS),
        *input_args(job.input, job.ext),
    ]


def extract_subtitles(job, media):
    result = []
    supported = [
        s for s in media["subtitles"] if s.get("codec_name") in TEXT_SUBTITLES
    ][:10]
    if not supported:
        return result

    def command(streams):
        args = ffmpeg_base(job)
        for stream in streams:
            index = int(stream["index"])
            args += [
                "-map", f"0:{index}", "-c:s", "webvtt",
                "-fs", str(20 * 1024 * 1024),
                "-f", "webvtt", str(job.output / f"sub-{index}.vtt"),
            ]
        return args

    code, _ = job.run(command(supported), timeout=600)
    if code != 0 and len(supported) > 1:
        for stream in supported:
            path = job.output / f"sub-{int(stream['index'])}.vtt"
            path.unlink(missing_ok=True)
            single, _ = job.run(command([stream]), timeout=600)
            if single != 0:
                path.unlink(missing_ok=True)
    elif code != 0:
        (job.output / f"sub-{int(supported[0]['index'])}.vtt").unlink(missing_ok=True)

    for position, stream in enumerate(supported):
        index = int(stream["index"])
        path = job.output / f"sub-{index}.vtt"
        if not path.is_file() or path.stat().st_size < 6:
            continue
        with path.open("rb") as source:
            if not source.read(10).lstrip(b"\xef\xbb\xbf").startswith(b"WEBVTT"):
                continue
        tags = stream.get("tags") or {}
        disposition = stream.get("disposition") or {}
        language = str(tags.get("language") or "")[:16]
        label = str(tags.get("title") or language or f"Subtitle {position + 1}")[:80]
        result.append({
            "file": path.name,
            "label": label,
            "language": language,
            "preferred": bool(disposition.get("default") or disposition.get("forced")),
        })
    return result


def hls_command(job, media, plan):
    args = ffmpeg_base(job)
    args += ["-map", f"0:{int(media['video']['index'])}"]
    if media["audio"] is not None:
        args += ["-map", f"0:{int(media['audio']['index'])}"]
    args += ["-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1"]
    if plan["video"] == "copy":
        args += ["-c:v", "copy"]
    else:
        # Preserve the original size where possible, using even dimensions for H.264.
        video_filter = "scale=w='min(iw,3840)':h='min(ih,2160)':force_original_aspect_ratio=decrease:force_divisible_by=2,format=yuv420p"
        args += [
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-pix_fmt", "yuv420p", "-vf", video_filter,
            "-threads", str(THREADS),
            "-force_key_frames", "expr:gte(t,n_forced*6)",
            "-sc_threshold", "0",
        ]
    if plan["audio"] == "copy":
        args += ["-c:a", "copy"]
    elif plan["audio"] == "aac":
        args += ["-c:a", "aac", "-ac", "2", "-b:a", "160k"]
    else:
        args += ["-an"]
    args += [
        "-max_muxing_queue_size", "2048",
        "-avoid_negative_ts", "make_zero",
        "-f", "hls",
        "-hls_time", "6",
        "-hls_list_size", "0",
        "-hls_playlist_type", "event",
        "-hls_segment_type", "mpegts",
        "-hls_flags", "independent_segments+temp_file",
        "-hls_segment_filename", str(job.output / "seg%05d.ts"),
        "-progress", "pipe:1", "-nostats",
        str(job.output / "index.m3u8"),
    ]
    return args


def clear_hls(job):
    for path in job.output.iterdir():
        if path.name == "index.m3u8" or path.name.startswith("seg") or path.name.startswith("index.m3u8"):
            if path.is_file() or path.is_symlink():
                path.unlink(missing_ok=True)


def process(job):
    job.output.mkdir(mode=0o750, exist_ok=True)
    job.update(status="processing", progress=0)
    media = probe(job)
    plan = choose_plan(job.ext, media)
    subtitles = extract_subtitles(job, media)
    common = {
        "playback": plan["playback"],
        "mode": plan["mode"],
        "duration": media["duration"],
        "width": media["width"],
        "height": media["height"],
        "subtitles": subtitles,
    }
    if plan["playback"] == "file":
        # Decode a short sample to reject files whose headers hide unreadable content.
        code, _ = job.run(
            ffmpeg_base(job) + [
                "-map", f"0:{int(media['video']['index'])}",
                "-frames:v", "1", "-an", "-sn", "-f", "null", "-",
            ],
            timeout=60,
        )
        if code != 0:
            raise ProcessingError("The uploaded file is not a readable video.")
        job.update(status="ready", progress=100, complete=True, **common)
        return

    def generate(current_plan):
        last_write = [0.0]
        published = [False]

        def progress(seconds):
            now = time.monotonic()
            if now - last_write[0] < 1:
                return
            last_write[0] = now
            values = {}
            if seconds is not None and media["duration"]:
                values["progress"] = max(0, min(99, int(seconds / media["duration"] * 100)))
            playlist = job.output / "index.m3u8"
            if not published[0] and playlist.is_file():
                try:
                    text = playlist.read_text(encoding="utf-8")
                except OSError:
                    text = ""
                if text.count("#EXTINF:") >= 3:
                    published[0] = True
                    values.update(status="ready", complete=False, **{
                        **common,
                        "mode": current_plan["mode"],
                    })
            if values:
                job.update(**values)

        return job.run(hls_command(job, media, current_plan), progress=progress)[0]

    code = generate(plan)
    if code != 0:
        if job.status.get("status") == "ready":
            raise ProcessingError("Could not finish processing this video.")
        if plan["video"] == "copy" or plan["audio"] == "copy":
            clear_hls(job)
            fallback = {
                "playback": "hls",
                "mode": "transcode",
                "video": "h264",
                "audio": "aac" if media["audio"] is not None else "none",
            }
            plan = fallback
            common["mode"] = "transcode"
            job.update(status="processing", progress=0)
            code = generate(fallback)
    playlist = job.output / "index.m3u8"
    if code != 0 or not playlist.is_file():
        raise ProcessingError("Could not convert this video for playback.")
    text = playlist.read_text(encoding="utf-8")
    if "#EXTINF:" not in text or "#EXT-X-ENDLIST" not in text:
        raise ProcessingError("Could not convert this video for playback.")
    # The completed playlist is a finite recording that supports seeking.
    text = text.replace("#EXT-X-PLAYLIST-TYPE:EVENT", "#EXT-X-PLAYLIST-TYPE:VOD")
    temp = job.output / ".index.m3u8.tmp"
    temp.write_text(text, encoding="utf-8")
    os.replace(temp, playlist)
    if not common["duration"]:
        common["duration"] = sum(
            number(line.split(":", 1)[1].split(",", 1)[0])
            for line in text.splitlines() if line.startswith("#EXTINF:")
        )
    job.update(status="ready", progress=100, complete=True, **common)


def pending_jobs():
    jobs = []
    for path in JOBS.glob("*.json"):
        if not ID_RE.fullmatch(path.stem):
            continue
        try:
            data = read_json(path)
            if data.get("id") != path.stem:
                continue
            status_path = PROCESSED / path.stem / "status.json"
            if status_path.exists():
                continue
            jobs.append(data)
        except (OSError, ValueError, AttributeError):
            continue
    return sorted(jobs, key=lambda item: number(item.get("created")))


def recover_interrupted():
    for directory in PROCESSED.iterdir():
        if not ID_RE.fullmatch(directory.name) or not directory.is_dir():
            continue
        try:
            status = read_json(directory / "status.json")
        except (OSError, ValueError):
            status = {}
        if status.get("status") == "failed":
            continue
        if status.get("status") == "ready" and status.get("complete"):
            continue
        if status.get("status") == "ready":
            atomic_json(directory / "status.json", {
                "status": "failed",
                "error": "Video processing was interrupted. Upload the video again.",
            })
        else:
            remove_tree(directory)


def healthcheck():
    try:
        beat = read_json(WORKER / "heartbeat.json")
        if time.time() - float(beat["at"]) > 15:
            return 1
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            return 1
        return 0
    except (OSError, ValueError, KeyError, TypeError):
        return 1


def main():
    os.umask(0o027)
    if len(sys.argv) > 1 and sys.argv[1] == "healthcheck":
        return healthcheck()

    def stop(_signum, _frame):
        stopping.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    for directory in (INCOMING, JOBS, PROCESSED, WORKER):
        if not directory.is_dir():
            raise SystemExit(f"Missing storage directory: {directory.name}")
    recover_interrupted()
    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    print("Media worker started", flush=True)
    while not stopping.is_set():
        jobs = pending_jobs()
        if not jobs:
            stopping.wait(0.5)
            continue
        data = jobs[0]
        job = None
        try:
            job = Job(data)
            set_active(job.id)
            process(job)
        except Cancelled:
            if job:
                remove_tree(job.output)
        except Exception as error:
            if job:
                message = str(error) if isinstance(error, ProcessingError) else "Could not process this video."
                print(f"Job {job.id} failed: {type(error).__name__}: {message}", flush=True)
                try:
                    # Remove generated media while retaining the failure status.
                    if job.output.is_dir():
                        for child in job.output.iterdir():
                            if child.name != "status.json":
                                remove_tree(child)
                    job.update(status="failed", error=message, complete=True)
                except OSError:
                    pass
        finally:
            set_active(None)
    return 0


if __name__ == "__main__":
    sys.exit(main())

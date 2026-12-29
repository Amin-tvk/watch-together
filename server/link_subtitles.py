"""Token-free subtitle discovery and extraction for direct video links.

Containers are read with HTTP byte ranges. Only metadata and the subtitle
samples needed for the current playback window are transferred.
"""

import asyncio
import base64
import collections
import concurrent.futures
import html
import http.client
import ipaddress
import json
import os
import re
import secrets
import socket
import ssl
import struct
import threading
import time
import urllib.parse
import zlib

WINDOW = 120
MAX_SUBTITLE = 2 * 1024 * 1024
MAX_METADATA = 16 * 1024 * 1024
WORKERS = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="subtitle-jobs")
READERS = concurrent.futures.ThreadPoolExecutor(max_workers=12, thread_name_prefix="subtitle-read")
SSL_CONTEXT = ssl.create_default_context()

LANGUAGES = {
    "fa": "Persian", "fas": "Persian", "per": "Persian", "persian": "Persian", "farsi": "Persian",
    "en": "English", "eng": "English", "english": "English",
    "ar": "Arabic", "ara": "Arabic", "fr": "French", "fra": "French", "fre": "French",
    "de": "German", "deu": "German", "ger": "German", "es": "Spanish", "spa": "Spanish",
    "tr": "Turkish", "tur": "Turkish", "ru": "Russian", "rus": "Russian",
    "ja": "Japanese", "jpn": "Japanese", "ko": "Korean", "kor": "Korean",
    "zh": "Chinese", "zho": "Chinese", "chi": "Chinese", "it": "Italian", "ita": "Italian",
    "pt": "Portuguese", "por": "Portuguese", "ku": "Kurdish", "kur": "Kurdish",
}


class SubtitleError(Exception):
    pass


def resolve_public(hostname, port):
    infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    if not infos:
        raise SubtitleError("Could not resolve the media address.")
    for info in infos:
        if not ipaddress.ip_address(info[4][0]).is_global:
            raise SubtitleError("That link is not a public address.")
    return infos


class Remote:
    """Bounded, connection-reusing reader for one remote resource."""

    def __init__(self, url, timeout=10):
        self.url = url
        self.final_url = url
        self.timeout = timeout
        self.size = None
        self.blocks = collections.OrderedDict()
        self.cached_bytes = 0
        self.lock = threading.RLock()
        self.pool = collections.defaultdict(list)
        self.dns = {}
        self.transferred = 0
        self.requests = 0
        self.deadline = time.monotonic() + 45
        self.budget = 48 * 1024 * 1024
        self.operation_bytes = 0
        self.range_supported = True

    def begin(self, seconds=40, budget=48 * 1024 * 1024):
        self.deadline = time.monotonic() + seconds
        self.budget = budget
        self.operation_bytes = 0

    def check(self):
        if time.monotonic() > self.deadline:
            raise SubtitleError("Reading subtitles timed out.")
        if self.operation_bytes > self.budget:
            raise SubtitleError("Subtitle reading limit reached.")

    def connect(self, parsed):
        scheme = parsed.scheme.lower()
        if scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
            raise SubtitleError("Use a public http or https link.")
        host = parsed.hostname
        port = parsed.port or (443 if scheme == "https" else 80)
        key = (scheme, host, port)
        with self.lock:
            if self.pool[key]:
                return key, self.pool[key].pop()
            infos = self.dns.get((host, port))
        if infos is None:
            infos = resolve_public(host, port)
            with self.lock:
                self.dns[(host, port)] = infos
        remaining = max(0.5, min(self.timeout, self.deadline - time.monotonic()))
        last_error = None
        sock = None
        for family, socktype, proto, _, address in infos:
            candidate = socket.socket(family, socktype, proto)
            candidate.settimeout(remaining)
            try:
                candidate.connect(address)
                sock = candidate
                break
            except OSError as error:
                last_error = error
                candidate.close()
        if sock is None:
            raise last_error or SubtitleError("Could not connect.")
        try:
            if scheme == "https":
                sock = SSL_CONTEXT.wrap_socket(sock, server_hostname=host)
                conn = http.client.HTTPSConnection(host, port, timeout=remaining, context=SSL_CONTEXT)
            else:
                conn = http.client.HTTPConnection(host, port, timeout=remaining)
            conn.sock = sock
            return key, conn
        except Exception:
            sock.close()
            raise

    def release(self, key, conn, reusable):
        if reusable:
            with self.lock:
                if len(self.pool[key]) < 6:
                    self.pool[key].append(conn)
                    return
        conn.close()

    def close(self):
        with self.lock:
            for connections in self.pool.values():
                for conn in connections:
                    conn.close()
            self.pool.clear()

    def request(self, url, start=None, length=None, limit=MAX_SUBTITLE):
        """Fetch a byte range, or a complete small resource when start is None."""
        for _ in range(6):
            self.check()
            parsed = urllib.parse.urlsplit(url)
            target = urllib.parse.urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
            target = urllib.parse.quote(target, safe="/%?=&:+,;@!$'()*[]~-._")
            headers = {
                "User-Agent": "WatchRoom/1.0",
                "Accept-Encoding": "identity",
            }
            if start is not None:
                headers["Range"] = f"bytes={start}-{start + length - 1}"
            last_error = None
            for attempt in range(2):
                key, conn = self.connect(parsed)
                reusable = False
                try:
                    conn.request("GET", target, headers=headers)
                    response = conn.getresponse()
                    status = response.status
                    with self.lock:
                        self.requests += 1
                    if status in (301, 302, 303, 307, 308):
                        location = response.getheader("Location")
                        if not location:
                            raise SubtitleError("Invalid redirect.")
                        url = urllib.parse.urljoin(url, location)
                        redirect = True
                        break
                    redirect = False
                    if status == 416 and start is not None:
                        match = re.search(r"/(\d+)$", response.getheader("Content-Range") or "")
                        if match and int(match.group(1)) == start:
                            self.size = start
                            return b"", url, response.headers
                    if status not in (200, 206):
                        raise SubtitleError(f"Media server returned {status}.")
                    if start is not None:
                        if status == 206:
                            match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+|\*)", (response.getheader("Content-Range") or "").strip())
                            if not match or int(match.group(1)) != start:
                                raise SubtitleError("Invalid byte range response.")
                            if match.group(3) != "*":
                                self.size = int(match.group(3))
                            wanted = int(match.group(2)) - start + 1
                            if wanted <= 0 or wanted > length:
                                raise SubtitleError("Invalid byte range length.")
                        else:
                            self.range_supported = False
                            if start != 0:
                                raise SubtitleError("This media server does not support partial reads.")
                            wanted = length
                            content_length = response.getheader("Content-Length")
                            if content_length and content_length.isdigit():
                                self.size = int(content_length)
                    else:
                        wanted = limit + 1
                    chunks = []
                    received = 0
                    while received < wanted:
                        self.check()
                        chunk = response.read1(min(65536, wanted - received)) if hasattr(response, "read1") else response.read(min(65536, wanted - received))
                        if not chunk:
                            break
                        chunks.append(chunk)
                        received += len(chunk)
                        with self.lock:
                            self.transferred += len(chunk)
                            self.operation_bytes += len(chunk)
                    data = b"".join(chunks)
                    if start is None and len(data) > limit:
                        raise SubtitleError("Subtitle file is too large.")
                    if start is not None and status == 206 and len(data) != wanted:
                        raise SubtitleError("Incomplete media response.")
                    reusable = response.isclosed() and not response.will_close
                    return data, url, response.headers
                except (http.client.HTTPException, ConnectionError, OSError) as error:
                    last_error = error
                    if attempt == 1:
                        raise
                finally:
                    self.release(key, conn, reusable)
            else:
                if last_error:
                    raise last_error
            if not redirect:
                break
        raise SubtitleError("Too many redirects.")

    def full(self, limit=MAX_SUBTITLE):
        data, final, _ = self.request(self.final_url, limit=limit)
        self.final_url = final
        return data

    def _cached(self, start, length):
        end = start + length
        position = start
        pieces = []
        while position < end:
            found = None
            for block_start, data in reversed(self.blocks.items()):
                if block_start <= position < block_start + len(data):
                    found = (block_start, data)
                    break
            if found is None:
                return None
            block_start, data = found
            take = min(end, block_start + len(data))
            pieces.append(data[position - block_start:take - block_start])
            position = take
        return b"".join(pieces)

    def read(self, start, length, partial=False, ahead=0):
        if start < 0 or length < 0:
            raise SubtitleError("Invalid media offset.")
        if self.size is not None:
            if start >= self.size:
                if length == 0 or partial:
                    return b""
                raise SubtitleError("Unexpected end of media.")
            length = min(length, self.size - start) if partial or start + length > self.size and partial else length
            if start + length > self.size:
                raise SubtitleError("Unexpected end of media.")
        if length == 0:
            return b""
        if length > MAX_METADATA:
            raise SubtitleError("Media metadata is too large.")
        with self.lock:
            cached = self._cached(start, length)
        if cached is not None:
            return cached
        fetch_length = max(length, ahead)
        if self.size is not None:
            fetch_length = min(fetch_length, self.size - start)
        data, final, _ = self.request(self.final_url, start, fetch_length)
        with self.lock:
            self.final_url = final
            if data:
                old = self.blocks.pop(start, None)
                if old is not None:
                    self.cached_bytes -= len(old)
                self.blocks[start] = data
                self.cached_bytes += len(data)
                while (self.cached_bytes > 4 * 1024 * 1024 or len(self.blocks) > 1500) and len(self.blocks) > 1:
                    _, removed = self.blocks.popitem(last=False)
                    self.cached_bytes -= len(removed)
        if len(data) < length and not partial:
            raise SubtitleError("Unexpected end of media.")
        return data[:length]

    def prefetch(self, ranges, gap=1024):
        """Fetch nearby ranges together and independent ranges concurrently."""
        merged = []
        for start, length in sorted(set(ranges)):
            if length <= 0:
                continue
            if self.size is not None:
                length = min(length, self.size - start)
                if length <= 0:
                    continue
            with self.lock:
                if self._cached(start, length) is not None:
                    continue
            end = start + length
            if merged and start <= merged[-1][1] + gap and end - merged[-1][0] <= 256 * 1024:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        if not merged:
            return
        if len(merged) == 1:
            start, end = merged[0]
            self.read(start, end - start)
            return
        futures = [READERS.submit(self.read, start, end - start) for start, end in merged]
        error = None
        for future in futures:
            try:
                future.result()
            except Exception as exc:
                error = error or exc
        if error:
            raise error


def decode_text(data):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", "replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1256", "replace")


def clean_text(text):
    text = text.replace("\x00", "")
    text = re.sub(r"\{\\[^}]*\}", "", text)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</?(?:i|b|u|s|font|c|v|c\.[^ >]+|v\.[^ >]+|lang|ruby|rt|span)(?:[ .][^>]*)?>", "", text, flags=re.I)
    text = re.sub(r"<\d{2}:\d{2}(?::\d{2})?[.,]\d{3}>", "", text)
    return html.unescape(text).strip()


TIME = r"(?:(\d+):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?"
TIMING = re.compile(r"^\s*" + TIME + r"\s*-->\s*" + TIME)


def stamp(match, offset=1):
    hours, minutes, seconds, fraction = match.groups()[offset - 1:offset + 3]
    return int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds) + int((fraction or "0").ljust(3, "0")) / 1000


def ass_text(text):
    if re.search(r"\{\\[^}]*\\p[1-9]", text):
        return ""
    return clean_text(text.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " "))


def parse_subtitles(data):
    text = decode_text(data).replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    cues = []
    if "[script info]" in text[:2000].lower() or re.search(r"^\[Events\]", text, re.M | re.I):
        fields = ["layer", "start", "end", "style", "name", "marginl", "marginr", "marginv", "effect", "text"]
        for line in text.split("\n"):
            if line.lower().startswith("format:"):
                candidate = [part.strip().lower() for part in line.split(":", 1)[1].split(",")]
                if "start" in candidate and "text" in candidate:
                    fields = candidate
            elif line.lower().startswith("dialogue:"):
                parts = line.split(":", 1)[1].lstrip().split(",", len(fields) - 1)
                if len(parts) != len(fields):
                    continue
                values = dict(zip(fields, parts))
                timing = TIMING.match(values.get("start", "") + " --> " + values.get("end", ""))
                if timing:
                    body = ass_text(values.get("text", ""))
                    if body:
                        cues.append({"start": stamp(timing, 1), "end": stamp(timing, 5), "text": body})
    else:
        for block in re.split(r"\n\s*\n", text):
            lines = block.split("\n")
            if lines and (lines[0].startswith("NOTE") or lines[0].strip() in ("STYLE", "REGION")):
                continue
            for index, line in enumerate(lines):
                timing = TIMING.match(line)
                if timing:
                    body = clean_text("\n".join(lines[index + 1:]))
                    if body:
                        cues.append({"start": stamp(timing, 1), "end": stamp(timing, 5), "text": body})
                    break
            if len(cues) > 30000:
                raise SubtitleError("Too many subtitle cues.")
    return sorted(cues, key=lambda cue: cue["start"])


def language_name(language):
    language = (language or "").strip()
    if language.lower() in ("", "und", "zxx"):
        return ""
    return LANGUAGES.get(language.lower(), LANGUAGES.get(language.lower().split("-")[0], language))


def track_label(language, title, position):
    lang = language_name(language)
    title = (title or "").strip()
    if title and lang and title.lower() not in (lang.lower(), (language or "").lower()):
        return f"{lang} · {title}"[:100]
    return (title or lang or f"Subtitle {position}")[:100]


def u(data):
    return int.from_bytes(data, "big")


# Matroska / WebM

EBML = 0x1A45DFA3
SEGMENT = 0x18538067
SEEKHEAD = 0x114D9B74
INFO = 0x1549A966
TRACKS = 0x1654AE6B
CUES = 0x1C53BB6B
CLUSTER = 0x1F43B675
TOP_LEVEL = {EBML, SEGMENT, SEEKHEAD, INFO, TRACKS, CUES, CLUSTER, 0x114D9B74, 0x1254C367, 0x1941A469, 0x1043A770}

MKV_CODECS = {
    "S_TEXT/UTF8": "srt",
    "S_TEXT/ASCII": "srt",
    "S_TEXT/ASS": "ass",
    "S_TEXT/SSA": "ass",
    "S_ASS": "ass",
    "S_SSA": "ass",
    "S_TEXT/WEBVTT": "vtt",
    "D_WEBVTT/SUBTITLES": "dvtt",
    "D_WEBVTT/CAPTIONS": "dvtt",
}


def vint(data, pos, identifier=False):
    if pos >= len(data):
        raise SubtitleError("Truncated Matroska data.")
    first = data[pos]
    if first == 0:
        raise SubtitleError("Invalid Matroska data.")
    length = 9 - first.bit_length()
    if length > (4 if identifier else 8) or pos + length > len(data):
        raise SubtitleError("Invalid Matroska element.")
    value = first if identifier else first & ((1 << (8 - length)) - 1)
    for byte in data[pos + 1:pos + length]:
        value = (value << 8) | byte
    if not identifier and value == (1 << (7 * length)) - 1:
        value = None
    return value, pos + length


def ebml_header(data, pos=0):
    identifier, pos = vint(data, pos, True)
    size, pos = vint(data, pos)
    return identifier, pos, size


def children(data):
    pos = 0
    while pos < len(data):
        identifier, start, size = ebml_header(data, pos)
        if size is None or start + size > len(data):
            raise SubtitleError("Invalid Matroska metadata.")
        yield identifier, data[start:start + size]
        pos = start + size


def child(data, identifier, default=b""):
    for key, value in children(data):
        if key == identifier:
            return value
    return default


def string(data):
    return data.decode("utf-8", "replace").rstrip("\x00")


def unlace(payload, flags):
    lacing = (flags >> 1) & 3
    if not lacing:
        return [payload]
    if not payload:
        return []
    count = payload[0] + 1
    pos = 1
    sizes = []
    if lacing == 1:
        for _ in range(count - 1):
            size = 0
            while True:
                if pos >= len(payload):
                    raise SubtitleError("Invalid subtitle lacing.")
                value = payload[pos]
                pos += 1
                size += value
                if value != 255:
                    break
            sizes.append(size)
    elif lacing == 3:
        first, pos = vint(payload, pos)
        if first is None:
            raise SubtitleError("Invalid subtitle lacing.")
        sizes.append(first)
        for _ in range(count - 2):
            before = pos
            value, pos = vint(payload, pos)
            if value is None:
                raise SubtitleError("Invalid subtitle lacing.")
            length = pos - before
            sizes.append(sizes[-1] + value - ((1 << (7 * length - 1)) - 1))
    else:
        remaining = len(payload) - pos
        if remaining % count:
            raise SubtitleError("Invalid subtitle lacing.")
        sizes = [remaining // count] * (count - 1)
    frames = []
    for size in sizes:
        if size < 0 or pos + size > len(payload):
            raise SubtitleError("Invalid subtitle lacing.")
        frames.append(payload[pos:pos + size])
        pos += size
    frames.append(payload[pos:])
    return frames


class Matroska:
    def __init__(self, remote):
        self.r = remote
        self.tracks = {}
        self.scale = 1_000_000
        self.cues = collections.defaultdict(list)
        self.clusters = {}
        self.scanned = {}
        identifier, start, size = self.header(0, 65536)
        if identifier != EBML or size is None:
            raise SubtitleError("Invalid Matroska file.")
        pos = start + size
        identifier, start, size = self.header(pos, 65536)
        if identifier != SEGMENT:
            raise SubtitleError("Matroska segment not found.")
        self.segment = start
        self.end = start + size if size is not None else remote.size
        if self.end is None:
            raise SubtitleError("Unknown media size.")
        self.seeks = collections.defaultdict(list)
        found = {}
        pos = self.segment
        for _ in range(100):
            if pos >= self.end:
                break
            identifier, start, size = self.header(pos, 16384)
            if identifier == CLUSTER:
                break
            if size is None:
                raise SubtitleError("Invalid Matroska metadata.")
            if identifier in (SEEKHEAD, INFO, TRACKS, CUES):
                data = remote.read(start, size)
                found[identifier] = data
                if identifier == SEEKHEAD:
                    self.read_seekhead(data)
            pos = start + size
        visited = set()
        for _ in range(4):
            pending = [p for p in self.seeks.get(SEEKHEAD, []) if p not in visited]
            if not pending:
                break
            for p in pending:
                visited.add(p)
                if p < self.segment or p >= self.end:
                    continue
                identifier, start, size = self.header(p, 4096)
                if identifier == SEEKHEAD and size is not None:
                    self.read_seekhead(remote.read(start, size))
        for wanted in (INFO, TRACKS, CUES):
            if wanted not in found:
                for p in self.seeks.get(wanted, []):
                    if self.segment <= p < self.end:
                        identifier, start, size = self.header(p, 4096)
                        if identifier == wanted and size is not None:
                            found[wanted] = remote.read(start, size)
                            break
        if TRACKS not in found:
            raise SubtitleError("Matroska tracks not found.")
        if INFO in found:
            self.scale = u(child(found[INFO], 0x2AD7B1, b"\x0f\x42\x40")) or 1_000_000
        for identifier, entry in children(found[TRACKS]):
            if identifier != 0xAE:
                continue
            values = dict(children(entry))
            if u(values.get(0x83, b"")) != 17:
                continue
            codec = string(values.get(0x86, b""))
            if codec not in MKV_CODECS:
                continue
            number = u(values.get(0xD7, b""))
            encodings = []
            supported = True
            for key, encoding in children(values.get(0x6D80, b"")):
                if key != 0x6240:
                    continue
                fields = dict(children(encoding))
                scope = u(fields.get(0x5032, b"\x01"))
                if not scope & 1:
                    continue
                if u(fields.get(0x5033, b"\x00")) != 0:
                    supported = False
                    continue
                compression = dict(children(fields.get(0x5034, b"")))
                algorithm = u(compression.get(0x4254, b"\x00"))
                if algorithm not in (0, 3):
                    supported = False
                encodings.append((u(fields.get(0x5031, b"\x00")), algorithm, compression.get(0x4255, b"")))
            if not supported:
                continue
            language = string(values.get(0x22B59D, b"")) or string(values.get(0x22B59C, b""))
            self.tracks[f"m{number}"] = {
                "number": number,
                "codec": MKV_CODECS[codec],
                "language": language,
                "title": string(values.get(0x536E, b"")),
                "preferred": bool(u(values.get(0x88, b"\x00")) or u(values.get(0x55AA, b"\x00"))),
                "encodings": sorted(encodings, reverse=True),
                "defaultDuration": u(values.get(0x23E383, b"")) / 1e9,
            }
        if not self.tracks:
            return
        if CUES not in found:
            # Look near the end before walking every cluster.
            tail_size = min(65536, max(0, self.end - self.segment))
            if tail_size and remote.range_supported:
                tail_start = self.end - tail_size
                tail = remote.read(tail_start, tail_size)
                marker = tail.rfind(b"\x1c\x53\xbb\x6b")
                if marker >= 0:
                    try:
                        identifier, start, size = ebml_header(tail, marker)
                        if identifier == CUES and size is not None and start + size <= len(tail):
                            found[CUES] = tail[start:start + size]
                    except SubtitleError:
                        pass
        if CUES in found:
            for identifier, point in children(found[CUES]):
                if identifier != 0xBB:
                    continue
                cue_time = u(child(point, 0xB3)) * self.scale / 1e9
                for key, position in children(point):
                    if key != 0xB7:
                        continue
                    fields = dict(children(position))
                    track = u(fields.get(0xF7, b""))
                    if 0xF1 not in fields:
                        continue
                    duration = u(fields[0xB2]) * self.scale / 1e9 if 0xB2 in fields else None
                    self.cues[track].append({
                        "time": cue_time,
                        "cluster": self.segment + u(fields[0xF1]),
                        "relative": u(fields[0xF0]) if 0xF0 in fields else None,
                        "duration": duration,
                    })
            for entries in self.cues.values():
                entries.sort(key=lambda entry: entry["time"])

    def header(self, pos, ahead=0):
        data = self.r.read(pos, 12, partial=True, ahead=ahead)
        identifier, start, size = ebml_header(data)
        return identifier, pos + start, size

    def read_seekhead(self, data):
        for identifier, seek in children(data):
            if identifier == 0x4DBB:
                fields = dict(children(seek))
                if 0x53AB in fields and 0x53AC in fields:
                    position = self.segment + u(fields[0x53AC])
                    target = u(fields[0x53AB])
                    if position not in self.seeks[target]:
                        self.seeks[target].append(position)

    def cluster(self, pos):
        if pos in self.clusters:
            return self.clusters[pos]
        identifier, start, size = self.header(pos, 256)
        if identifier != CLUSTER:
            raise SubtitleError("Invalid Matroska cluster.")
        end = start + size if size is not None else self.end
        cursor = start
        timestamp = 0
        for _ in range(100):
            if cursor >= end:
                break
            key, data_start, length = self.header(cursor, 256)
            if key == 0xE7 and length is not None:
                timestamp = u(self.r.read(data_start, length))
                break
            if length is None or key in TOP_LEVEL:
                break
            cursor = data_start + length
        result = (start, end, timestamp)
        if len(self.clusters) > 2000:
            self.clusters.clear()
        self.clusters[pos] = result
        return result

    def decode(self, track, payload):
        for _, algorithm, settings in track["encodings"]:
            if algorithm == 3:
                payload = settings + payload
            elif algorithm == 0:
                decompressor = zlib.decompressobj()
                payload = decompressor.decompress(payload, 1024 * 1024)
                if decompressor.unconsumed_tail:
                    raise SubtitleError("Subtitle cue is too large.")
        return payload

    def block_cues(self, track, identifier, data, cluster_time):
        duration = None
        if identifier == 0xA0:
            fields = dict(children(data))
            block = fields.get(0xA1, b"")
            if 0x9B in fields:
                duration = u(fields[0x9B]) * self.scale / 1e9
        elif identifier == 0xA3:
            block = data
        else:
            return []
        if not block:
            return []
        number, pos = vint(block, 0)
        if number != track["number"]:
            return []
        if pos + 3 > len(block):
            raise SubtitleError("Invalid subtitle block.")
        relative = int.from_bytes(block[pos:pos + 2], "big", signed=True)
        flags = block[pos + 2]
        start = (cluster_time + relative) * self.scale / 1e9
        result = []
        for frame in unlace(block[pos + 3:], flags):
            text = decode_text(self.decode(track, frame))
            codec = track["codec"]
            if codec == "ass":
                parts = text.split(",", 8)
                text = ass_text(parts[8] if len(parts) == 9 else text)
            elif codec == "dvtt":
                parts = text.split("\n", 2)
                text = clean_text(parts[2] if len(parts) == 3 else text)
            else:
                text = clean_text(text)
            if text:
                length = duration if duration is not None else (track["defaultDuration"] or 5)
                result.append({"start": start, "end": start + length, "text": text})
        return result

    def scan_cluster(self, cluster_pos, track):
        cache_key = (cluster_pos, track["number"])
        if cache_key in self.scanned:
            return self.scanned[cache_key]
        start, end, timestamp = self.cluster(cluster_pos)
        pos = start
        tracks = {entry["number"]: entry for entry in self.tracks.values()}
        collected = {number: [] for number in tracks}
        while pos < end:
            self.r.check()
            data = self.r.read(pos, min(12, end - pos), partial=True, ahead=128 * 1024)
            identifier, header_end, size = ebml_header(data)
            if identifier in TOP_LEVEL:
                break
            if size is None:
                raise SubtitleError("Unsupported Matroska cluster.")
            data_start = pos + header_end
            if data_start + size > end:
                raise SubtitleError("Invalid Matroska block.")
            if identifier in (0xA0, 0xA3) and size:
                prefix = self.r.read(data_start, min(size, 32), ahead=128 * 1024)
                number = None
                try:
                    if identifier == 0xA3:
                        number, _ = vint(prefix, 0)
                    else:
                        inner, inner_start, _ = ebml_header(prefix)
                        if inner == 0xA1:
                            number, _ = vint(prefix, inner_start)
                except SubtitleError:
                    pass
                if number in tracks or (identifier == 0xA0 and number is None):
                    if size <= MAX_SUBTITLE:
                        block = self.r.read(data_start, size)
                        if number in tracks:
                            collected[number].extend(self.block_cues(tracks[number], identifier, block, timestamp))
                        else:
                            inner = child(block, 0xA1)
                            if inner:
                                actual, _ = vint(inner, 0)
                                if actual in tracks:
                                    collected[actual].extend(self.block_cues(tracks[actual], identifier, block, timestamp))
                    elif number in tracks:
                        raise SubtitleError("Subtitle block is too large.")
            pos = data_start + size
        if len(self.scanned) > 300:
            self.scanned.clear()
        for number, cues in collected.items():
            self.scanned[(cluster_pos, number)] = cues
        return collected[track["number"]]

    def extract(self, track_id, begin, end):
        track = self.tracks[track_id]
        entries = self.cues.get(track["number"], [])
        if entries:
            selected = []
            for entry in entries:
                duration = entry["duration"]
                earliest = entry["time"] + duration if duration is not None else entry["time"] + 30
                if entry["time"] < end and earliest >= begin:
                    selected.append(entry)
            self.r.prefetch([(entry["cluster"], 256) for entry in selected], gap=0)
            ranges = []
            for entry in selected:
                cluster_start, _, _ = self.cluster(entry["cluster"])
                if entry["relative"] is not None:
                    ranges.append((cluster_start + entry["relative"], 512))
            self.r.prefetch(ranges, gap=512)
            result = []
            scanned = set()
            for entry in selected:
                cluster_start, cluster_end, timestamp = self.cluster(entry["cluster"])
                if entry["relative"] is None:
                    if entry["cluster"] not in scanned:
                        scanned.add(entry["cluster"])
                        result.extend(self.scan_cluster(entry["cluster"], track))
                    continue
                pos = cluster_start + entry["relative"]
                data = self.r.read(pos, min(512, cluster_end - pos))
                identifier, header_end, size = ebml_header(data)
                if identifier not in (0xA0, 0xA3) or size is None or size > MAX_SUBTITLE:
                    raise SubtitleError("Invalid subtitle index.")
                if header_end + size > len(data):
                    data = self.r.read(pos, header_end + size)
                result.extend(self.block_cues(track, identifier, data[header_end:header_end + size], timestamp))
            return overlapping(result, begin, end)

        # Files without a subtitle index: use the video index to locate the
        # relevant clusters, then inspect only the requested time window.
        anchors = sorted(
            (entry for entries in self.cues.values() for entry in entries),
            key=lambda entry: entry["time"],
        )
        pos = self.segment
        lookback = max(0, begin - 10)
        previous = [entry for entry in anchors if entry["time"] <= lookback]
        if previous:
            pos = previous[-1]["cluster"]
        result = []
        while pos < self.end:
            self.r.check()
            identifier, start, size = self.header(pos, 4096)
            if identifier == CLUSTER:
                _, cluster_end, timestamp = self.cluster(pos)
                if timestamp * self.scale / 1e9 >= end:
                    break
                result.extend(self.scan_cluster(pos, track))
                pos = cluster_end
            else:
                if size is None:
                    break
                pos = start + size
        return overlapping(result, begin, end)


def overlapping(cues, begin, end):
    unique = {}
    for cue in cues:
        if cue["end"] > begin and cue["start"] < end and cue["end"] > cue["start"]:
            unique[(cue["start"], cue["end"], cue["text"])] = cue
    return sorted(unique.values(), key=lambda cue: cue["start"])


# MP4 / QuickTime

def boxes(data, start=0, end=None):
    end = len(data) if end is None else end
    pos = start
    while pos + 8 <= end:
        size, kind = struct.unpack_from(">I4s", data, pos)
        header = 8
        if size == 1:
            if pos + 16 > end:
                raise SubtitleError("Invalid MP4 metadata.")
            size = struct.unpack_from(">Q", data, pos + 8)[0]
            header = 16
        elif size == 0:
            size = end - pos
        if size < header or pos + size > end:
            raise SubtitleError("Invalid MP4 metadata.")
        yield kind, data[pos + header:pos + size]
        pos += size


def box(data, *path):
    for wanted in path:
        data = next((value for kind, value in boxes(data) if kind == wanted), b"")
        if not data:
            return b""
    return data


def table(data, fmt, offset=8):
    if not data:
        return []
    count = struct.unpack_from(">I", data, offset - 4)[0]
    size = struct.calcsize(fmt)
    if count > 500000 or offset + count * size > len(data):
        raise SubtitleError("Invalid MP4 sample table.")
    return list(struct.iter_unpack(fmt, data[offset:offset + count * size]))


class MP4:
    def __init__(self, remote):
        self.r = remote
        self.tracks = {}
        self.movie_scale = 1000
        pos = 0
        moov = b""
        for _ in range(1000):
            if remote.size is not None and pos + 8 > remote.size:
                break
            header = remote.read(pos, 8, partial=True, ahead=65536 if pos == 0 else 0)
            if len(header) < 8:
                break
            size, kind = struct.unpack(">I4s", header)
            head = 8
            if size == 1:
                size = u(remote.read(pos + 8, 8))
                head = 16
            elif size == 0:
                if remote.size is None:
                    raise SubtitleError("Unknown MP4 size.")
                size = remote.size - pos
            if size < head:
                raise SubtitleError("Invalid MP4 file.")
            if kind == b"moov":
                moov = remote.read(pos + head, size - head)
                break
            pos += size
        if not moov:
            raise SubtitleError("MP4 metadata not found.")
        mvhd = box(moov, b"mvhd")
        if mvhd:
            self.movie_scale = struct.unpack_from(">I", mvhd, 20 if mvhd[0] == 1 else 12)[0] or 1000
        fragmented = bool(box(moov, b"mvex"))
        self.defaults = {}
        for kind, value in boxes(box(moov, b"mvex")):
            if kind == b"trex" and len(value) >= 24:
                track_id, _, duration, size, _ = struct.unpack_from(">IIIII", value, 4)
                self.defaults[track_id] = (duration, size)
        for index, (kind, trak) in enumerate(boxes(moov)):
            if kind != b"trak":
                continue
            mdia = box(trak, b"mdia")
            stbl = box(mdia, b"minf", b"stbl")
            stsd = box(stbl, b"stsd")
            if len(stsd) < 16:
                continue
            codec = stsd[12:16]
            if codec not in (b"tx3g", b"text", b"wvtt", b"stpp"):
                continue
            mdhd = box(mdia, b"mdhd")
            if not mdhd:
                continue
            if mdhd[0] == 1:
                timescale = struct.unpack_from(">I", mdhd, 20)[0]
                language_code = struct.unpack_from(">H", mdhd, 32)[0]
            else:
                timescale = struct.unpack_from(">I", mdhd, 12)[0]
                language_code = struct.unpack_from(">H", mdhd, 20)[0]
            if not timescale:
                continue
            chars = [(language_code >> shift) & 31 for shift in (10, 5, 0)]
            language = "".join(chr(c + 96) for c in chars) if all(1 <= c <= 26 for c in chars) else ""
            tkhd = box(trak, b"tkhd")
            track_number = 0
            enabled = False
            if tkhd:
                enabled = bool(u(tkhd[1:4]) & 1)
                track_number = struct.unpack_from(">I", tkhd, 20 if tkhd[0] == 1 else 12)[0]
            offset = 0.0
            elst = box(trak, b"edts", b"elst")
            if elst:
                fmt = ">Qqhh" if elst[0] == 1 else ">Iihh"
                delay = 0.0
                for duration, media_time, _, _ in table(elst, fmt):
                    if media_time == -1:
                        delay += duration / self.movie_scale
                    else:
                        offset = delay - media_time / timescale
                        break
            hdlr = box(mdia, b"hdlr")
            title = decode_text(hdlr[24:]).strip("\x00 ") if len(hdlr) > 24 else ""
            if title.lower() in ("subtitlehandler", "subtitle handler", "texthandler", "text handler", "core media text", "core media subtitle"):
                title = ""
            self.tracks[f"p{index}"] = {
                "codec": codec.decode("ascii"),
                "language": language,
                "title": title,
                "preferred": enabled,
                "scale": timescale,
                "offset": offset,
                "stbl": stbl,
                "number": track_number,
                "samples": None,
                "fragmented": fragmented and not self.has_samples(stbl),
            }
        self.fragments = {}
        self.fragment_scanned = False

    @staticmethod
    def has_samples(stbl):
        stsz = box(stbl, b"stsz")
        return len(stsz) >= 12 and struct.unpack_from(">I", stsz, 8)[0] > 0

    def samples(self, track):
        if track["samples"] is not None:
            return track["samples"]
        stbl = track["stbl"]
        stsz = box(stbl, b"stsz")
        if stsz:
            fixed, count = struct.unpack_from(">II", stsz, 4)
            if count > 500000:
                raise SubtitleError("Too many subtitle samples.")
            if fixed:
                sizes = [fixed] * count
            else:
                if 12 + count * 4 > len(stsz):
                    raise SubtitleError("Invalid MP4 sample sizes.")
                sizes = list(struct.unpack_from(f">{count}I", stsz, 12))
        else:
            stz2 = box(stbl, b"stz2")
            if not stz2:
                track["samples"] = []
                return []
            field = stz2[7]
            count = struct.unpack_from(">I", stz2, 8)[0]
            if field not in (4, 8, 16) or count > 500000:
                raise SubtitleError("Invalid MP4 sample sizes.")
            packed = stz2[12:]
            sizes = []
            for i in range(count):
                if field == 4:
                    value = packed[i // 2]
                    sizes.append(value >> 4 if i % 2 == 0 else value & 15)
                elif field == 8:
                    sizes.append(packed[i])
                else:
                    sizes.append(u(packed[i * 2:i * 2 + 2]))
        chunks = [entry[0] for entry in table(box(stbl, b"stco"), ">I")]
        if not chunks:
            chunks = [entry[0] for entry in table(box(stbl, b"co64"), ">Q")]
        mapping = table(box(stbl, b"stsc"), ">III")
        offsets = []
        sample_index = 0
        map_index = 0
        for chunk_index, chunk_offset in enumerate(chunks, 1):
            while map_index + 1 < len(mapping) and mapping[map_index + 1][0] <= chunk_index:
                map_index += 1
            if not mapping:
                break
            for _ in range(mapping[map_index][1]):
                if sample_index >= len(sizes):
                    break
                offsets.append(chunk_offset)
                chunk_offset += sizes[sample_index]
                sample_index += 1
            if sample_index >= len(sizes):
                break
        result = []
        timestamp = 0
        sample_index = 0
        scale = track["scale"]
        for count, delta in table(box(stbl, b"stts"), ">II"):
            for _ in range(count):
                if sample_index >= len(offsets):
                    break
                size = sizes[sample_index]
                if size > 2:
                    result.append({
                        "start": timestamp / scale + track["offset"],
                        "end": (timestamp + delta) / scale + track["offset"],
                        "offset": offsets[sample_index],
                        "size": size,
                    })
                timestamp += delta
                sample_index += 1
            if sample_index >= len(offsets):
                break
        ctts = box(stbl, b"ctts")
        if ctts:
            # Composition offsets are uncommon for text, but preserve them.
            expanded = []
            for count, delta in table(ctts, ">Ii"):
                if len(expanded) + count > 500000:
                    raise SubtitleError("Too many subtitle samples.")
                expanded.extend([delta] * count)
            # Rebuild timing only when composition offsets exist.
            if any(expanded):
                result = self.apply_composition(track, result, sizes, offsets, expanded)
        track["samples"] = result
        return result

    def apply_composition(self, track, result, sizes, offsets, expanded):
        output = []
        timestamp = 0
        index = 0
        for count, delta in table(box(track["stbl"], b"stts"), ">II"):
            for _ in range(count):
                if index >= len(offsets):
                    return output
                if sizes[index] > 2:
                    shift = expanded[index] if index < len(expanded) else 0
                    start = (timestamp + shift) / track["scale"] + track["offset"]
                    output.append({"start": start, "end": start + delta / track["scale"], "offset": offsets[index], "size": sizes[index]})
                timestamp += delta
                index += 1
        return output

    def fragment_samples(self, track):
        if not self.fragment_scanned:
            pos = 0
            collected = collections.defaultdict(list)
            clocks = collections.defaultdict(int)
            tracks = {entry["number"]: (key, entry) for key, entry in self.tracks.items() if entry["fragmented"]}
            for _ in range(20000):
                if self.r.size is not None and pos + 8 > self.r.size:
                    break
                header = self.r.read(pos, 8, partial=True, ahead=4096)
                if len(header) < 8:
                    break
                size, kind = struct.unpack(">I4s", header)
                head = 8
                if size == 1:
                    size = u(self.r.read(pos + 8, 8))
                    head = 16
                elif size == 0:
                    break
                if size < head:
                    raise SubtitleError("Invalid fragmented MP4.")
                if kind == b"moof":
                    moof = self.r.read(pos + head, size - head)
                    for child_kind, traf in boxes(moof):
                        if child_kind != b"traf":
                            continue
                        tfhd = box(traf, b"tfhd")
                        if len(tfhd) < 8:
                            continue
                        flags = u(tfhd[1:4])
                        number = struct.unpack_from(">I", tfhd, 4)[0]
                        if number not in tracks:
                            continue
                        key, entry = tracks[number]
                        cursor = 8
                        base = pos
                        default_duration, default_size = self.defaults.get(number, (0, 0))
                        if flags & 0x01:
                            base = struct.unpack_from(">Q", tfhd, cursor)[0]
                            cursor += 8
                        if flags & 0x02:
                            cursor += 4
                        if flags & 0x08:
                            default_duration = struct.unpack_from(">I", tfhd, cursor)[0]
                            cursor += 4
                        if flags & 0x10:
                            default_size = struct.unpack_from(">I", tfhd, cursor)[0]
                            cursor += 4
                        tfdt = box(traf, b"tfdt")
                        clock = u(tfdt[4:12] if tfdt and tfdt[0] == 1 else tfdt[4:8]) if tfdt else clocks[number]
                        data_pos = base
                        for run_kind, trun in boxes(traf):
                            if run_kind != b"trun":
                                continue
                            run_flags = u(trun[1:4])
                            count = struct.unpack_from(">I", trun, 4)[0]
                            cursor = 8
                            if run_flags & 1:
                                data_pos = base + struct.unpack_from(">i", trun, cursor)[0]
                                cursor += 4
                            if run_flags & 4:
                                cursor += 4
                            if count > 100000:
                                raise SubtitleError("Too many fragmented samples.")
                            for _ in range(count):
                                duration, sample_size, composition = default_duration, default_size, 0
                                if run_flags & 0x100:
                                    duration = struct.unpack_from(">I", trun, cursor)[0]
                                    cursor += 4
                                if run_flags & 0x200:
                                    sample_size = struct.unpack_from(">I", trun, cursor)[0]
                                    cursor += 4
                                if run_flags & 0x400:
                                    cursor += 4
                                if run_flags & 0x800:
                                    composition = struct.unpack_from(">i", trun, cursor)[0]
                                    cursor += 4
                                if sample_size > 2:
                                    start = (clock + composition) / entry["scale"] + entry["offset"]
                                    collected[key].append({"start": start, "end": start + duration / entry["scale"], "offset": data_pos, "size": sample_size})
                                data_pos += sample_size
                                clock += duration
                        clocks[number] = clock
                pos += size
            self.fragments = collected
            self.fragment_scanned = True
        return self.fragments.get(next(key for key, value in self.tracks.items() if value is track), [])

    def extract(self, track_id, begin, end):
        track = self.tracks[track_id]
        samples = self.fragment_samples(track) if track["fragmented"] else self.samples(track)
        selected = [sample for sample in samples if sample["start"] < end and sample["end"] > begin]
        if any(sample["size"] > MAX_SUBTITLE for sample in selected):
            raise SubtitleError("Subtitle sample is too large.")
        self.r.prefetch([(sample["offset"], sample["size"]) for sample in selected], gap=1024)
        result = []
        for sample in selected:
            data = self.r.read(sample["offset"], sample["size"])
            texts = []
            if track["codec"] in ("tx3g", "text"):
                length = u(data[:2])
                texts.append(clean_text(decode_text(data[2:2 + length])))
            elif track["codec"] == "wvtt":
                for kind, value in boxes(data):
                    if kind == b"vttc":
                        texts.append(clean_text(decode_text(box(value, b"payl"))))
            elif track["codec"] == "stpp":
                texts.extend(parse_ttml(data, sample["start"]))
            for text in texts:
                if isinstance(text, dict):
                    result.append(text)
                elif text:
                    result.append({"start": sample["start"], "end": sample["end"], "text": text})
        return overlapping(result, begin, end)


def ttml_time(value):
    value = (value or "").strip()
    if not value:
        return 0.0
    match = re.fullmatch(r"([\d.]+)(ms|s|m|h)", value)
    if match:
        return float(match.group(1)) * {"ms": .001, "s": 1, "m": 60, "h": 3600}[match.group(2)]
    parts = value.split(":")
    if len(parts) == 3:
        return float(parts[0]) * 3600 + float(parts[1]) * 60 + float(parts[2])
    raise SubtitleError("Unsupported subtitle timestamp.")


def parse_ttml(data, fallback=0):
    import xml.etree.ElementTree as ET
    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise SubtitleError("Unsupported subtitle document.")
    root = ET.fromstring(data)
    result = []

    def content(node):
        text = node.text or ""
        for item in node:
            if item.tag.split("}")[-1] == "br":
                text += "\n"
            else:
                text += content(item)
            text += item.tail or ""
        return text

    def visit(node, inherited_begin=None, inherited_end=None):
        begin = ttml_time(node.attrib["begin"]) if "begin" in node.attrib else inherited_begin
        end = ttml_time(node.attrib["end"]) if "end" in node.attrib else inherited_end
        if node.tag.split("}")[-1] == "p":
            text = content(node).strip()
            if text and end is not None:
                result.append({"start": fallback if begin is None else begin, "end": end, "text": text})
            return
        for item in node:
            visit(item, begin, end)

    visit(root)
    return result


# HLS

ATTR = re.compile(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)')


def attributes(line):
    value = line.split(":", 1)[1] if ":" in line else ""
    return {key: val[1:-1] if val.startswith('"') and val.endswith('"') else val for key, val in ATTR.findall(value)}


def fetch_small(url, limit=MAX_SUBTITLE, timeout=10):
    remote = Remote(url, timeout=timeout)
    remote.begin(seconds=max(timeout, 5))
    try:
        data = remote.full(limit)
        return data, remote.final_url
    finally:
        remote.close()


def fetch_range(url, start, length):
    remote = Remote(url)
    try:
        return remote.read(start, length)
    finally:
        remote.close()


def parse_byte_range(value, previous=0):
    parts = value.split("@", 1)
    length = int(parts[0])
    start = int(parts[1]) if len(parts) == 2 else previous
    return start, length


def media_playlist(text, base):
    segments = []
    duration = 0.0
    clock = 0.0
    byte_range = None
    previous_end = 0
    key = None
    init = None
    sequence = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            sequence = int(line.split(":", 1)[1])
        elif line.startswith("#EXTINF:"):
            duration = float(line.split(":", 1)[1].split(",", 1)[0])
        elif line.startswith("#EXT-X-BYTERANGE:"):
            byte_range = parse_byte_range(line.split(":", 1)[1], previous_end)
            previous_end = sum(byte_range)
        elif line.startswith("#EXT-X-KEY:"):
            attrs = attributes(line)
            key = None if attrs.get("METHOD") == "NONE" else attrs
        elif line.startswith("#EXT-X-MAP:"):
            attrs = attributes(line)
            init = {
                "url": urllib.parse.urljoin(base, attrs.get("URI", "")),
                "range": parse_byte_range(attrs["BYTERANGE"]) if attrs.get("BYTERANGE") else None,
            }
        elif not line.startswith("#"):
            segments.append({
                "url": urllib.parse.urljoin(base, line),
                "start": clock,
                "end": clock + duration,
                "range": byte_range,
                "key": key,
                "init": init,
                "sequence": sequence,
            })
            sequence += 1
            clock += duration
            duration = 0
            byte_range = None
    return segments


def segment_data(segment):
    def load(url, byte_range):
        if byte_range:
            if byte_range[1] > MAX_METADATA:
                raise SubtitleError("Subtitle segment is too large.")
            return fetch_range(url, *byte_range)
        return fetch_small(url)[0]

    data = load(segment["url"], segment["range"])
    key = segment.get("key")
    if key:
        if key.get("METHOD") != "AES-128" or key.get("KEYFORMAT", "identity") != "identity":
            raise SubtitleError("This HLS subtitle encryption is not supported.")
        try:
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        except ImportError:
            raise SubtitleError("Encrypted HLS subtitles are not supported on this server.")
        key_data = fetch_small(urllib.parse.urljoin(segment["url"], key.get("URI", "")), limit=64)[0]
        iv_text = key.get("IV")
        iv = int(iv_text, 16).to_bytes(16, "big") if iv_text else segment["sequence"].to_bytes(16, "big")
        decryptor = Cipher(algorithms.AES(key_data), modes.CBC(iv)).decryptor()
        data = decryptor.update(data) + decryptor.finalize()
        if data:
            padding = data[-1]
            if 1 <= padding <= 16:
                data = data[:-padding]
    return data


def transport_start(data):
    audio = None
    video = None
    for pos in range(0, len(data) - 187, 188):
        packet = data[pos:pos + 188]
        if packet[0] != 0x47 or not packet[1] & 0x40:
            continue
        control = (packet[3] >> 4) & 3
        offset = 4
        if control in (2, 3):
            offset += 1 + packet[4]
        if control not in (1, 3) or offset + 14 > 188:
            continue
        pes = packet[offset:]
        if pes[:3] != b"\x00\x00\x01" or not pes[7] & 0x80:
            continue
        stream = pes[3]
        if not (0xC0 <= stream <= 0xEF):
            continue
        b = pes[9:14]
        pts = ((b[0] & 14) << 29) | (b[1] << 22) | ((b[2] & 254) << 14) | (b[3] << 7) | (b[4] >> 1)
        if 0xE0 <= stream <= 0xEF:
            if video is None:
                video = pts / 90000
        elif audio is None:
            audio = pts / 90000
        if video is not None and audio is not None:
            return min(video, audio)
    return video if video is not None else audio


class HLS:
    def __init__(self, remote, data):
        self.r = remote
        self.tracks = {}
        text = decode_text(data)
        base = remote.final_url
        variant = None
        lines = text.splitlines()
        for index, line in enumerate(lines):
            line = line.strip()
            if line.startswith("#EXT-X-MEDIA:"):
                attrs = attributes(line)
                if attrs.get("TYPE") == "SUBTITLES" and attrs.get("URI"):
                    url = urllib.parse.urljoin(base, attrs["URI"])
                    if any(track["url"] == url for track in self.tracks.values()):
                        continue
                    self.tracks[f"h{len(self.tracks)}"] = {
                        "url": url,
                        "language": attrs.get("LANGUAGE", ""),
                        "title": attrs.get("NAME", ""),
                        "preferred": attrs.get("DEFAULT") == "YES" or attrs.get("FORCED") == "YES",
                    }
            elif line.startswith("#EXT-X-STREAM-INF:") and variant is None:
                for following in lines[index + 1:]:
                    if following.strip() and not following.startswith("#"):
                        variant = urllib.parse.urljoin(base, following.strip())
                        break
        self.variant = variant
        self.base_time = None

    def playlist(self, url):
        data, final = fetch_small(url)
        text = decode_text(data)
        if not text.lstrip("\ufeff").startswith("#EXTM3U"):
            raise SubtitleError("Invalid HLS playlist.")
        return media_playlist(text, final), "#EXT-X-ENDLIST" in text

    def initial_time(self):
        if self.base_time is not None:
            return self.base_time
        self.base_time = 0.0
        if not self.variant:
            return self.base_time
        try:
            segments, _ = self.playlist(self.variant)
            if not segments:
                return self.base_time
            first = segments[0]
            if first["init"]:
                init = first["init"]
                init_data = fetch_range(init["url"], *init["range"]) if init["range"] else fetch_small(init["url"])[0]
                segment = segment_data(first) if first["key"] else self.prefix(first)
                moov = box(init_data, b"moov")
                scales = {}
                for kind, trak in boxes(moov):
                    if kind == b"trak":
                        tkhd = box(trak, b"tkhd")
                        mdhd = box(box(trak, b"mdia"), b"mdhd")
                        if tkhd and mdhd:
                            number = struct.unpack_from(">I", tkhd, 20 if tkhd[0] else 12)[0]
                            scales[number] = struct.unpack_from(">I", mdhd, 20 if mdhd[0] else 12)[0]
                # A prefix may end in the middle of mdat; iterate only complete boxes.
                pos = 0
                while pos + 8 <= len(segment):
                    size, kind = struct.unpack_from(">I4s", segment, pos)
                    if size < 8 or pos + size > len(segment):
                        break
                    if kind == b"moof":
                        traf = box(segment[pos + 8:pos + size], b"traf")
                        tfhd = box(traf, b"tfhd")
                        tfdt = box(traf, b"tfdt")
                        if tfhd and tfdt:
                            number = struct.unpack_from(">I", tfhd, 4)[0]
                            scale = scales.get(number)
                            if scale:
                                self.base_time = u(tfdt[4:12] if tfdt[0] else tfdt[4:8]) / scale
                                break
                    pos += size
            else:
                data = segment_data(first) if first["key"] else self.prefix(first)
                value = transport_start(data)
                if value is not None:
                    self.base_time = value
        except Exception:
            self.base_time = 0.0
        return self.base_time

    @staticmethod
    def prefix(segment):
        start = segment["range"][0] if segment["range"] else 0
        length = min(65536, segment["range"][1]) if segment["range"] else 65536
        remote = Remote(segment["url"])
        try:
            return remote.read(start, length, partial=True)
        finally:
            remote.close()

    def load_segment(self, track, index, segment):
        cache = track.setdefault("cache", collections.OrderedDict())
        key = (segment["url"], segment["range"], segment["start"])
        if key in cache:
            cache.move_to_end(key)
            return cache[key]
        data = segment_data(segment)
        if segment["init"]:
            # Fragmented MP4 subtitle segments are reconstructed only in memory.
            init = segment["init"]
            init_data = fetch_range(init["url"], *init["range"]) if init["range"] else fetch_small(init["url"])[0]
            memory = MemoryRemote(init_data + data)
            parser = MP4(memory)
            cues = []
            for track_id in parser.tracks:
                cues.extend(parser.extract(track_id, -1e9, 1e9))
            base = self.initial_time()
            cues = [{**cue, "start": cue["start"] - base, "end": cue["end"] - base} for cue in cues]
        else:
            cues = parse_subtitles(data)
            text = decode_text(data[:2048])
            mapping = re.search(r"^X-TIMESTAMP-MAP=(.+)$", text, re.M)
            if mapping:
                values = dict(part.strip().split(":", 1) for part in mapping.group(1).strip().split(",") if ":" in part)
                if "MPEGTS" in values and "LOCAL" in values:
                    local_match = TIMING.match(values["LOCAL"] + " --> " + values["LOCAL"])
                    if local_match:
                        local = stamp(local_match, 1)
                        shift = int(values["MPEGTS"]) / 90000 - local - self.initial_time()
                        cues = [{**cue, "start": cue["start"] + shift, "end": cue["end"] + shift} for cue in cues]
        cache[key] = cues
        while len(cache) > 100:
            cache.popitem(last=False)
        return cues

    def extract(self, track_id, begin, end):
        track = self.tracks[track_id]
        now = time.monotonic()
        if "segments" not in track or (not track.get("complete") and now - track.get("loaded", 0) > 10):
            track["segments"], track["complete"] = self.playlist(track["url"])
            track["loaded"] = now
        result = []
        for index, segment in enumerate(track["segments"]):
            if segment["end"] > begin and segment["start"] < end:
                result.extend(self.load_segment(track, index, segment))
        return overlapping(result, begin, end)


class MemoryRemote:
    def __init__(self, data):
        self.data = data
        self.size = len(data)

    def read(self, start, length, partial=False, ahead=0):
        if start < 0 or (start + length > self.size and not partial):
            raise SubtitleError("Unexpected end of subtitle segment.")
        return self.data[start:start + length]

    def prefetch(self, ranges, gap=0):
        pass


class LocalFile(Remote):
    """Reads a file already stored on this server with the same interface."""

    def __init__(self, opener, size):
        super().__init__("")
        self.opener = opener
        self.size = size
        self.file = None

    def begin(self, seconds=40, budget=512 * 1024 * 1024):
        super().begin(seconds, budget)

    def request(self, url, start=None, length=None, limit=MAX_SUBTITLE):
        self.check()
        if start is None:
            raise SubtitleError("Unsupported local media.")
        with self.lock:
            if self.file is None:
                self.file = self.opener()
            data = os.pread(self.file.fileno(), length, start)
            self.operation_bytes += len(data)
        return data, url, {}

    def prefetch(self, ranges, gap=0):
        pass

    def close(self):
        with self.lock:
            if self.file is not None:
                self.file.close()
                self.file = None


class Document:
    def __init__(self, url, playback, remote=None):
        self.url = url
        self.playback = playback
        self.remote = remote or Remote(url)
        self.lock = threading.RLock()
        self.tracks = {}
        self.parser = None
        self.windows = collections.OrderedDict()
        self.created = time.monotonic()
        self.users = 0
        self.failed = False

    def discover(self):
        self.remote.begin()
        sidecars = []
        # Sidecar discovery runs independently of embedded-track discovery.
        sidecar_future = SIDECARS.submit(self.find_sidecars)
        embedded_error = None
        try:
            if self.playback == "hls":
                data = self.remote.full(MAX_SUBTITLE)
                self.parser = HLS(self.remote, data)
            else:
                magic = self.remote.read(0, 12, partial=True, ahead=65536)
                if magic.startswith(b"\x1a\x45\xdf\xa3"):
                    self.parser = Matroska(self.remote)
                elif len(magic) >= 8 and magic[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip"):
                    self.parser = MP4(self.remote)
                elif magic.lstrip().startswith(b"#EXTM3U"):
                    self.parser = HLS(self.remote, self.remote.full(MAX_SUBTITLE))
            if self.parser:
                for index, (key, track) in enumerate(self.parser.tracks.items(), 1):
                    self.tracks[key] = {
                        **track,
                        "type": "embedded",
                        "label": track_label(track.get("language"), track.get("title"), index),
                    }
        except Exception as error:
            embedded_error = error
        try:
            sidecars = sidecar_future.result(timeout=12)
        except Exception:
            sidecars = []
        for index, track in enumerate(sidecars):
            self.tracks[f"e{index}"] = track
        if embedded_error and not self.tracks:
            self.failed = True
        self.remote.close()

    def find_sidecars(self):
        if isinstance(self.remote, LocalFile):
            return []
        parsed = urllib.parse.urlsplit(self.url)
        path = parsed.path
        name = path.rsplit("/", 1)[-1]
        if not name:
            return []
        stem = path.rsplit(".", 1)[0] if "." in name else path
        candidates = [
            ("", ".srt"), ("", ".vtt"),
            (".fa", ".srt"), (".per", ".srt"), (".fas", ".srt"),
            (".en", ".srt"), (".eng", ".srt"),
            (".fa", ".vtt"), (".en", ".vtt"),
            ("", ".ass"),
        ]

        def check(candidate):
            suffix, extension = candidate
            url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, stem + suffix + extension, "", ""))
            try:
                data, final = fetch_small(url, timeout=4)
                cues = parse_subtitles(data)
                if not cues:
                    return None
                language = suffix.lstrip(".")
                label = language_name(language) if language else "External subtitles"
                return {
                    "type": "full",
                    "cues": cues,
                    "language": language,
                    "label": f"{label} ({extension[1:].upper()})" if language else f"{label} ({extension[1:].upper()})",
                    "preferred": False,
                }
            except Exception:
                return None

        # Use a separate pool: reader threads must never wait for other reader tasks.
        futures = [SIDECAR_READS.submit(check, candidate) for candidate in candidates]
        result = []
        deadline = time.monotonic() + 8
        for future in futures:
            try:
                value = future.result(timeout=max(0, deadline - time.monotonic()))
                if value:
                    result.append(value)
            except Exception:
                future.cancel()
        return result

    def public_tracks(self):
        return [
            {"id": key, "label": track["label"], "preferred": bool(track.get("preferred")), "language": track.get("language", "")}
            for key, track in self.tracks.items()
        ]

    def extract(self, track_id, window):
        track = self.tracks.get(track_id)
        if track is None:
            raise KeyError(track_id)
        if track["type"] == "full":
            return {"cues": track["cues"], "full": True}
        key = (track_id, window)
        if key in self.windows:
            self.windows.move_to_end(key)
            return self.windows[key]
        self.remote.begin()
        try:
            cues = self.parser.extract(track_id, window * WINDOW, (window + 1) * WINDOW)
        finally:
            self.remote.close()
        result = {"cues": cues, "full": False, "window": window, "windowSize": WINDOW}
        self.windows[key] = result
        while len(self.windows) > 30:
            self.windows.popitem(last=False)
        return result


SIDECARS = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="subtitle-discovery")
SIDECAR_READS = concurrent.futures.ThreadPoolExecutor(max_workers=10, thread_name_prefix="subtitle-sidecar")
documents = collections.OrderedDict()
documents_lock = threading.Lock()


def acquire(url, playback, remote=None):
    key = (url, playback)
    with documents_lock:
        document = documents.get(key)
        if document and not document.users and (
            time.monotonic() - document.created > (30 if document.failed else 1800)
        ):
            documents.pop(key, None)
            document = None
        created = document is None
        if created:
            document = Document(url, playback, remote)
            documents[key] = document
        documents.move_to_end(key)
        document.users += 1
        for old_key in list(documents):
            if len(documents) <= 12:
                break
            old = documents[old_key]
            if old is not document and not old.users:
                documents.pop(old_key)
                old.remote.close()
    document.lock.acquire()
    try:
        if created:
            document.discover()
        return document
    except Exception:
        release(document)
        raise


def release(document):
    document.lock.release()
    with documents_lock:
        document.users -= 1


def manual_tracks(room):
    stored = room.get("_manual_subtitles")
    if not stored or stored["version"] != room.get("sourceVersion", 0):
        stored = {"version": room.get("sourceVersion", 0), "tracks": {}}
        room["_manual_subtitles"] = stored
    return stored["tracks"]


def public_manual(track_id, track):
    return {"id": track_id, "label": track["label"], "preferred": False, "language": ""}


async def handle(social, method, path, body, user, query=""):
    match = re.fullmatch(r"/rooms/([A-Za-z0-9]+)/subtitles", path)
    room = social.rooms.get(match.group(1)) if match else None
    if not room:
        return social.json_response(404, {"error": "That room is gone"})
    if user["id"] not in room["members"]:
        return social.json_response(403, {"error": "Join the room first"})
    source = room.get("source") or {}
    downloaded = None
    if source.get("kind") == "downloaded" and hasattr(social, "get_downloaded_media"):
        downloaded = social.get_downloaded_media()
        if not downloaded.enabled or not (downloaded.can_view(user) or user.get("guest")):
            return social.json_response(403, {"error": "You do not have permission to access downloaded media."})
    elif source.get("kind") != "link" or not source.get("url"):
        return social.json_response(404, {"error": "This room has no video link"})
    version = room.get("sourceVersion", 0)
    membership = room.get("_membershipVersions", {}).get(user["id"], 0)
    params = urllib.parse.parse_qs(query)
    requested = params.get("version", [str(version)])[0]
    data = {}
    if method == "POST":
        if not social.room_allows(room, user["id"], "media"):
            return social.json_response(403, {"error": "The host has restricted adding shared subtitles."})
        try:
            data = json.loads(body.decode("utf-8") or "{}")
            if not isinstance(data, dict):
                raise ValueError()
        except (ValueError, UnicodeDecodeError):
            return social.json_response(400, {"error": "Invalid request"})
        requested = str(data.get("version", version))
    elif method != "GET":
        return social.json_response(405, {"error": "Method not allowed"})
    if requested != str(version):
        return social.json_response(409, {"error": "The video changed."})

    def unchanged():
        return (
            social.rooms.get(room["id"]) is room
            and room.get("sourceVersion", 0) == version
            and user["id"] in room["members"]
        )

    loop = asyncio.get_running_loop()
    if method == "POST":
        try:
            if data.get("url"):
                url = str(data["url"]).strip()
                raw, final = await loop.run_in_executor(WORKERS, fetch_small, url)
                name = urllib.parse.unquote(urllib.parse.urlsplit(final).path.rsplit("/", 1)[-1]) or "Subtitles"
            else:
                raw = base64.b64decode(str(data.get("content") or ""), validate=True)
                name = str(data.get("name") or "Subtitles")
            if not raw or len(raw) > 1024 * 1024:
                raise SubtitleError("Choose a subtitle file smaller than 1 MB.")
            cues = parse_subtitles(raw)
            if not cues:
                raise SubtitleError("No readable subtitles found. Use an SRT, VTT, or ASS file.")
        except Exception as error:
            message = str(error) if isinstance(error, SubtitleError) else "Could not read that subtitle file or link."
            return social.json_response(400, {"error": message})
        if not social.room_allows(room, user["id"], "media") or (
            room.get("_membershipVersions", {}).get(user["id"], 0) != membership
        ):
            return social.json_response(403, {"error": "You can no longer add shared subtitles."})
        if not unchanged():
            return social.json_response(409, {"error": "The video changed."})
        tracks = manual_tracks(room)
        if len(tracks) >= 10:
            tracks.pop(next(iter(tracks)))
        track_id = "u" + secrets.token_hex(6)
        track = {"label": name[:100], "cues": cues}
        tracks[track_id] = track
        public = public_manual(track_id, track)
        await social.broadcast_room(room, {
            "type": "subtitle-added",
            "roomId": room["id"],
            "sourceVersion": version,
            "track": public,
        })
        return social.json_response(200, {"track": public, "cues": cues, "full": True})

    track_id = params.get("track", [""])[0]
    if track_id.startswith("u"):
        track = manual_tracks(room).get(track_id)
        if not track:
            return social.json_response(404, {"error": "Subtitle track not found."})
        return social.json_response(200, {"cues": track["cues"], "full": True})
    try:
        window = int(params.get("window", ["0"])[0])
        if window < 0 or window > 10000:
            raise ValueError()
    except ValueError:
        return social.json_response(400, {"error": "Invalid subtitle position."})

    reader = None
    url = source.get("url")
    if downloaded:
        try:
            item = downloaded.items.get(source.get("mediaId")) or await downloaded.resolve(source.get("mediaId") or "")
            if not item["available"]:
                raise ValueError()
        except Exception:
            return social.json_response(404, {"error": "This media is no longer available."})
        url = f"downloaded:{item['mediaId']}:{item['size']}"
        reader = LocalFile(lambda: downloaded.open_file(item)[0], item["size"])

    def work():
        if not track_id and params.get("retry", [""])[0] == "1":
            with documents_lock:
                key = (url, source.get("playback", "file"))
                previous = documents.get(key)
                if previous and previous.failed and not previous.users:
                    documents.pop(key)
        document = acquire(url, source.get("playback", "file"), reader)
        try:
            if track_id:
                return document.extract(track_id, window)
            return {"tracks": document.public_tracks(), "failed": document.failed}
        finally:
            release(document)

    try:
        result = await loop.run_in_executor(WORKERS, work)
    except KeyError:
        return social.json_response(404, {"error": "Subtitle track not found."})
    except Exception:
        return social.json_response(502, {"error": "Could not load subtitles for this link."})
    if not unchanged():
        return social.json_response(409, {"error": "The video changed."})
    if not track_id:
        result = {
            **result,
            "tracks": result["tracks"] + [public_manual(key, track) for key, track in manual_tracks(room).items()],
            "sourceVersion": version,
        }
    return social.json_response(200, result)

"""Private, room-scoped uploads and playback for the Watch social service."""

import asyncio
import errno
import json
import os
import re
import secrets
import shutil
import stat
import time
import urllib.parse
from pathlib import Path

CHUNK = 256 * 1024
ID_RE = re.compile(r"^[a-f0-9]{32}$")
EXTENSIONS = {".mp4", ".mkv", ".avi", ".mov", ".webm"}
ASSET_TYPES = {
    "video.mp4": "video/mp4",
    "video.webm": "video/webm",
    "index.m3u8": "application/vnd.apple.mpegurl",
}
SEGMENT_RE = re.compile(r"^seg[0-9]{5,8}\.ts$")
SUBTITLE_RE = re.compile(r"^sub-[0-9]{1,3}\.vtt$")
REASONS = {
    200: "OK", 201: "Created", 202: "Accepted", 204: "No Content",
    206: "Partial Content", 400: "Bad Request", 401: "Unauthorized",
    403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed",
    408: "Request Timeout", 409: "Conflict", 411: "Length Required",
    413: "Content Too Large", 415: "Unsupported Media Type",
    416: "Range Not Satisfiable", 429: "Too Many Requests",
    500: "Internal Server Error", 503: "Service Unavailable",
    507: "Insufficient Storage",
}


def env_int(name, default, minimum=1):
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    value = int(raw)
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return value


class MediaError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def response(status, payload):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    header = (
        f"HTTP/1.1 {status} {REASONS.get(status, 'Error')}\r\n"
        "Content-Type: application/json; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Cache-Control: no-store\r\n"
        "X-Content-Type-Options: nosniff\r\n"
        "Connection: close\r\n\r\n"
    )
    return header.encode("utf-8") + body


def atomic_json(path, value):
    path = Path(path)
    temp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(json.dumps(value, ensure_ascii=False).encode("utf-8"))
            os.fchmod(output.fileno(), 0o640)
        os.replace(temp, path)
    finally:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass


def read_json(path, limit=1_000_000):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("Invalid metadata file")
        return json.loads(source.read(limit + 1).decode("utf-8"))


def remove_tree(path):
    path = Path(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISDIR(info.st_mode):
        shutil.rmtree(path)
    else:
        path.unlink()


def tree_size(path):
    total = 0
    try:
        for base, dirs, files in os.walk(path, followlinks=False):
            for name in files:
                try:
                    info = os.lstat(os.path.join(base, name))
                    if stat.S_ISREG(info.st_mode):
                        total += info.st_size
                except FileNotFoundError:
                    pass
    except FileNotFoundError:
        pass
    return total


def valid_signature(ext, head):
    if ext in (".mp4", ".mov"):
        return len(head) >= 12 and head[4:8] in (
            b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot"
        )
    if ext == ".avi":
        return len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"AVI "
    if ext in (".mkv", ".webm"):
        if len(head) < 8 or head[:4] != b"\x1a\x45\xdf\xa3":
            return False
        # EBML DocType element: 0x4282, followed by a one-byte size in normal files.
        match = re.search(rb"\x42\x82([\x81-\x88])", head[:4096])
        if not match:
            return False
        size = match.group(1)[0] & 0x7F
        doc = head[match.end():match.end() + size]
        return doc == (b"webm" if ext == ".webm" else b"matroska")
    return False


def parse_range(value, size):
    """Return an inclusive byte range, None for the full file, or raise 416."""
    if not value:
        return None
    value = value.strip()
    if not value.lower().startswith("bytes="):
        return None
    spec = value[6:].strip()
    if "," in spec:
        # Multipart ranges are optional; serve the complete representation.
        return None
    match = re.fullmatch(r"([0-9]{0,20})-([0-9]{0,20})", spec)
    if not match or (not match.group(1) and not match.group(2)):
        raise MediaError(416, "Requested range is not satisfiable")
    first, last = match.groups()
    if size <= 0:
        raise MediaError(416, "Requested range is not satisfiable")
    if not first:
        suffix = int(last)
        if suffix <= 0:
            raise MediaError(416, "Requested range is not satisfiable")
        return max(0, size - suffix), size - 1
    start = int(first)
    end = int(last) if last else size - 1
    if start >= size or end < start:
        raise MediaError(416, "Requested range is not satisfiable")
    return start, min(end, size - 1)


def matches(path):
    return bool(re.match(r"^/rooms/[^/]+/(upload|uploads)(/|$)", path))


class LocalMedia:
    def __init__(self, social):
        self.s = social
        self.root = Path(os.environ.get("WATCH_UPLOAD_ROOT", "/opt/watch/uploads"))
        self.incoming = self.root / "incoming"
        self.queue = self.root / "jobs"
        self.processed = self.root / "processed"
        self.worker_dir = self.root / "worker"
        self.max_bytes = env_int("WATCH_UPLOAD_MAX_BYTES", 2 * 1024**3)
        self.min_free = env_int("WATCH_UPLOAD_MIN_FREE_BYTES", 2 * 1024**3, 0)
        self.quota = env_int("WATCH_UPLOAD_QUOTA_BYTES", 15 * 1024**3)
        self.ttl = env_int("WATCH_UPLOAD_TTL_SECONDS", 24 * 3600)
        self.upload_timeout = env_int("WATCH_UPLOAD_IDLE_TIMEOUT", 60)
        self.max_concurrent = env_int("WATCH_UPLOAD_MAX_CONCURRENT", 2)
        self.cleanup_interval = env_int("WATCH_UPLOAD_CLEANUP_SECONDS", 15)
        self.gid = env_int("WATCH_MEDIA_GID", 10001, 0)
        self.uid = env_int("WATCH_MEDIA_UID", 10001, 0)
        self.items = {}
        self.room_uploads = {}
        self.terminal_status = {}
        self.auth_cache = {}
        self.task = None
        self.initialized = False

    def _permissions(self, path, mode, worker_owned=False):
        if os.geteuid() == 0:
            os.chown(path, self.uid if worker_owned else 0, self.gid)
        os.chmod(path, mode)

    def _mkdir(self, path, worker_owned=False):
        path.mkdir(mode=0o750, exist_ok=True)
        if path.is_symlink():
            raise RuntimeError("Upload storage must not contain symbolic links")
        self._permissions(path, 0o750, worker_owned)

    def initialize(self):
        if self.initialized:
            return
        self.root.mkdir(parents=True, mode=0o750, exist_ok=True)
        self._permissions(self.root, 0o750)
        self._mkdir(self.incoming)
        self._mkdir(self.queue)
        self._mkdir(self.processed, worker_owned=True)
        self._mkdir(self.worker_dir, worker_owned=True)
        # Rooms exist only in memory, so files left by a previous process are unused.
        for directory in (self.queue, self.incoming, self.processed):
            for child in list(directory.iterdir()):
                remove_tree(child)
        self.initialized = True

    def start(self):
        self.initialize()
        if not self.task:
            self.task = asyncio.create_task(self.run())

    def worker_healthy(self):
        try:
            beat = read_json(self.worker_dir / "heartbeat.json", 4096)
            return time.time() - float(beat["at"]) < 20
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def disk(self):
        usage = shutil.disk_usage(self.root)
        return {"total": usage.total, "used": usage.used, "free": usage.free}

    def stored_bytes(self):
        return tree_size(self.incoming) + tree_size(self.processed)

    def reserved_bytes(self, exclude=None):
        total = 0
        for item in self.items.values():
            if item is exclude:
                continue
            if item["state"] == "uploading":
                total += max(0, item.get("expected", 0) - item.get("received", 0))
        return total

    def check_space(self, needed=0, item=None, scan=True):
        free = shutil.disk_usage(self.root).free
        reserved = self.reserved_bytes(exclude=item)
        if free - reserved - needed < self.min_free:
            raise MediaError(507, "The server does not have enough free disk space.")
        if scan and self.stored_bytes() + reserved + needed > self.quota:
            raise MediaError(507, "The upload storage limit has been reached.")

    async def authenticate(self, headers, query="", allow_query=False):
        token = self.s.bearer(headers)
        if not token and allow_query:
            token = self.s.query_value(query, "token")
        if not token:
            raise MediaError(401, "Sign in first")
        now = time.monotonic()
        cached = self.auth_cache.get(token) if allow_query else None
        if cached and cached[0] > now:
            return cached[1], token
        try:
            user = await asyncio.to_thread(self.s.user_from_token, token)
        except Exception:
            raise MediaError(503, "Could not verify your session. Try again.")
        if not user:
            self.auth_cache.pop(token, None)
            raise MediaError(401, "Sign in first")
        if allow_query:
            if len(self.auth_cache) > 256:
                self.auth_cache = {
                    key: value for key, value in self.auth_cache.items() if value[0] > now
                }
                if len(self.auth_cache) > 256:
                    self.auth_cache.clear()
            self.auth_cache[token] = (now + 10, user)
        return user, token

    def member_room(self, room_id, user):
        room = self.s.rooms.get(room_id)
        if not room:
            raise MediaError(404, "That room is gone")
        if user["id"] not in room["members"]:
            raise MediaError(403, "Join the room first")
        return room

    def public(self, item):
        result = {
            "uploadId": item["id"],
            "title": item["title"],
            "status": item["state"],
            "progress": item.get("progress", 0),
            "size": item.get("received", 0),
            "uploadedBy": item["owner"],
        }
        for key in ("playback", "mode", "duration", "error", "complete"):
            if key in item:
                result[key] = item[key]
        return result

    def room_status(self, room):
        item = self.items.get(self.room_uploads.get(room["id"]))
        if item and item["room"] == room["id"] and not item.get("retired"):
            return self.public(item)
        terminal = self.terminal_status.get(room["id"])
        if terminal and terminal.get("uploadId") == self.room_uploads.get(room["id"]):
            return dict(terminal)
        return None

    async def notify(self, item):
        room = self.s.rooms.get(item["room"])
        if not room:
            return
        if self.room_uploads.get(room["id"]) != item["id"]:
            return
        if item["state"] in ("failed", "cancelled"):
            self.terminal_status[room["id"]] = self.public(item)
        await self.s.broadcast_room(room, {
            "type": "upload",
            "roomId": room["id"],
            "upload": self.public(item),
        })
        publish = getattr(self.s, "publish_activity", None)
        if publish:
            await publish()

    async def handle(self, reader, writer, method, path, headers, query, raw_headers=b""):
        try:
            self.initialize()
            if not self.task:
                self.task = asyncio.create_task(self.run())
            upload = re.fullmatch(r"/rooms/([A-Za-z0-9]+)/upload", path)
            cancel = re.fullmatch(r"/rooms/([A-Za-z0-9]+)/upload/cancel", path)
            asset = re.fullmatch(r"/rooms/([A-Za-z0-9]+)/uploads/([a-f0-9]{32})/([A-Za-z0-9._-]+)", path)
            if upload and method == "POST":
                await self.upload(reader, writer, upload.group(1), headers, query, raw_headers)
            elif upload and method == "GET":
                user, _ = await self.authenticate(headers)
                room = self.member_room(upload.group(1), user)
                writer.write(response(200, {
                    "upload": self.room_status(room),
                    "maxBytes": self.max_bytes,
                    "extensions": sorted(EXTENSIONS),
                    "workerHealthy": self.worker_healthy(),
                    "diskFree": self.disk()["free"],
                }))
            elif cancel and method == "POST":
                user, _ = await self.authenticate(headers)
                room = self.member_room(cancel.group(1), user)
                if not self.s.room_allows(room, user["id"], "media"):
                    raise MediaError(403, "The host has restricted media changes.")
                item = self.items.get(self.room_uploads.get(room["id"]))
                if not item or item.get("retired"):
                    raise MediaError(404, "There is no upload to cancel")
                if user["id"] not in (item["owner"], room["hostId"]):
                    raise MediaError(403, "Only the uploader or the host can cancel this upload")
                if item["state"] not in ("uploading", "queued", "processing") and not (
                    item["state"] == "ready" and not item.get("complete", True)
                ):
                    raise MediaError(409, "This upload has already finished")
                self.retire(item, cancel=True)
                item["state"] = "cancelled"
                self.terminal_status[room["id"]] = self.public(item)
                await self.s.broadcast_room(room, {
                    "type": "upload", "roomId": room["id"], "upload": self.public(item)
                })
                publish = getattr(self.s, "publish_activity", None)
                if publish:
                    await publish()
                await self.clear_source_if_needed(item)
                self.cleanup()
                writer.write(response(200, {"ok": True}))
            elif asset and method in ("GET", "HEAD"):
                await self.serve(writer, method, asset.group(1), asset.group(2), asset.group(3), headers, query)
            else:
                raise MediaError(404, "Not found")
        except MediaError as error:
            writer.write(response(error.status, {"error": error.message}))
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        except OSError as error:
            print(f"Upload storage error: {error.errno}", flush=True)
            status = 507 if error.errno in (errno.ENOSPC, errno.EDQUOT) else 500
            writer.write(response(status, {"error": "Could not store or read the uploaded video."}))
        except asyncio.CancelledError:
            raise
        except Exception as error:
            print(f"Upload request error: {type(error).__name__}", flush=True)
            writer.write(response(500, {"error": "Could not process the upload request."}))
        try:
            await writer.drain()
        except (ConnectionError, OSError):
            pass

    async def read_exact(self, reader, count):
        try:
            return await asyncio.wait_for(reader.readexactly(count), self.upload_timeout)
        except asyncio.TimeoutError:
            raise MediaError(408, "The upload timed out.")
        except asyncio.IncompleteReadError:
            raise MediaError(400, "The upload was interrupted.")

    async def body_chunks(self, reader, headers, raw_headers):
        lengths = []
        transfers = []
        for line in raw_headers.decode("iso-8859-1").split("\r\n")[1:]:
            if ":" in line:
                key, value = line.split(":", 1)
                if key.strip().lower() == "content-length":
                    lengths.append(value.strip())
                elif key.strip().lower() == "transfer-encoding":
                    transfers.append(value.strip().lower())
        if len(lengths) > 1 or len(transfers) > 1 or (lengths and transfers):
            raise MediaError(400, "Invalid upload length.")
        if transfers:
            if transfers[0] != "chunked":
                raise MediaError(400, "Unsupported transfer encoding.")
            while True:
                try:
                    line = await asyncio.wait_for(reader.readuntil(b"\r\n"), self.upload_timeout)
                except asyncio.TimeoutError:
                    raise MediaError(408, "The upload timed out.")
                except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError):
                    raise MediaError(400, "The upload was interrupted.")
                size_text = line.split(b";", 1)[0].strip()
                if not re.fullmatch(rb"[0-9a-fA-F]{1,16}", size_text):
                    raise MediaError(400, "Invalid upload chunk.")
                remaining = int(size_text, 16)
                if remaining == 0:
                    trailer_bytes = 0
                    while True:
                        try:
                            trailer = await asyncio.wait_for(reader.readuntil(b"\r\n"), self.upload_timeout)
                        except asyncio.TimeoutError:
                            raise MediaError(408, "The upload timed out.")
                        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError):
                            raise MediaError(400, "The upload was interrupted.")
                        trailer_bytes += len(trailer)
                        if trailer_bytes > 16384:
                            raise MediaError(400, "Invalid upload trailer.")
                        if trailer == b"\r\n":
                            return
                while remaining:
                    data = await self.read_some(reader, min(CHUNK, remaining))
                    remaining -= len(data)
                    yield data
                if await self.read_exact(reader, 2) != b"\r\n":
                    raise MediaError(400, "Invalid upload chunk.")
        else:
            if not lengths:
                raise MediaError(411, "Content-Length is required.")
            remaining = self.content_length(headers)
            while remaining:
                data = await self.read_some(reader, min(CHUNK, remaining))
                remaining -= len(data)
                yield data

    async def read_some(self, reader, count):
        try:
            data = await asyncio.wait_for(reader.read(count), self.upload_timeout)
        except asyncio.TimeoutError:
            raise MediaError(408, "The upload timed out.")
        if not data:
            raise MediaError(400, "The upload was interrupted.")
        return data

    def content_length(self, headers):
        value = headers.get("content-length", "")
        if not re.fullmatch(r"[0-9]{1,20}", value):
            raise MediaError(400, "Invalid upload length.")
        return int(value)

    async def upload(self, reader, writer, room_id, headers, query, raw_headers):
        user, _ = await self.authenticate(headers)
        room = self.member_room(room_id, user)
        if not self.s.room_allows(room, user["id"], "media"):
            raise MediaError(403, "The host has restricted media changes.")
        filename = self.s.query_value(query, "filename")
        if not filename or len(filename) > 255 or "\x00" in filename:
            raise MediaError(400, "Choose a video file to upload.")
        filename = filename.replace("\\", "/").split("/")[-1]
        ext = Path(filename).suffix.lower()
        if ext not in EXTENSIONS:
            raise MediaError(415, "Upload an MP4, MKV, AVI, MOV, or WebM video.")
        content_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type and content_type != "application/octet-stream" and not content_type.startswith("video/"):
            raise MediaError(415, "Send the video as a raw file.")
        expected = 0
        if "content-length" in headers:
            expected = self.content_length(headers)
            if expected > self.max_bytes:
                raise MediaError(413, f"The video exceeds the upload limit of {self.max_bytes // (1024 * 1024)} MB.")
            if expected == 0:
                raise MediaError(400, "The video file is empty.")
        elif "transfer-encoding" not in headers:
            raise MediaError(411, "Content-Length is required.")

        current = self.items.get(self.room_uploads.get(room_id))
        if current and not current.get("retired") and (
            current["state"] in ("uploading", "queued", "processing")
            or (current["state"] == "ready" and not current.get("complete", True))
        ):
            raise MediaError(409, "This room is already uploading or processing a video.")
        active_uploads = sum(1 for item in self.items.values() if item["state"] == "uploading")
        if active_uploads >= self.max_concurrent:
            raise MediaError(429, "Too many uploads are in progress. Try again shortly.")
        if not self.worker_healthy():
            raise MediaError(503, "Video processing is unavailable right now.")
        self.check_space(expected)

        upload_id = secrets.token_hex(16)
        title = "".join(ch for ch in filename if ch.isprintable()).strip()[:80] or f"Video{ext}"
        item = {
            "id": upload_id,
            "room": room_id,
            "owner": user["id"],
            "membership": room.get("_membershipVersions", {}).get(user["id"], 0),
            "title": title,
            "ext": ext,
            "state": "uploading",
            "progress": 0,
            "expected": expected,
            "received": 0,
            "created": time.time(),
            "updated": time.time(),
            "readers": 0,
            "retired": False,
            "task": asyncio.current_task(),
            "source_before": room.get("source"),
        }
        directory = self.incoming / upload_id
        self._mkdir(directory)
        self.items[upload_id] = item
        self.room_uploads[room_id] = upload_id
        partial = directory / f"{upload_id}.part"
        final = directory / f"{upload_id}{ext}"
        success = False
        try:
            await self.notify(item)
            if headers.get("expect", "").lower() == "100-continue":
                writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
                await writer.drain()
            fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
            head = bytearray()
            last_check = 0
            with os.fdopen(fd, "wb") as output:
                os.fchmod(output.fileno(), 0o640)
                if os.geteuid() == 0:
                    os.fchown(output.fileno(), 0, self.gid)
                async for chunk in self.body_chunks(reader, headers, raw_headers):
                    self.ensure_upload_active(item)
                    item["received"] += len(chunk)
                    if item["received"] > self.max_bytes:
                        raise MediaError(413, "The video exceeds the upload limit.")
                    if len(head) < 4096:
                        head.extend(chunk[:4096 - len(head)])
                        if len(head) >= 4096 and not valid_signature(ext, bytes(head)):
                            raise MediaError(415, "The file content does not match its video format.")
                    await asyncio.to_thread(output.write, chunk)
                    item["updated"] = time.time()
                    if expected:
                        item["progress"] = max(0, min(99, int(item["received"] * 100 / expected)))
                    if time.time() - item.get("notified", 0) >= 1:
                        item["notified"] = time.time()
                        await self.notify(item)
                    if item["received"] - last_check >= 16 * 1024 * 1024:
                        last_check = item["received"]
                        await asyncio.to_thread(self.check_space, 0, None, True)
            self.ensure_upload_active(item)
            if not item["received"]:
                raise MediaError(400, "The video file is empty.")
            if not valid_signature(ext, bytes(head)):
                raise MediaError(415, "The file content does not match its video format.")
            os.replace(partial, final)
            item["state"] = "queued"
            item["task"] = None
            item["updated"] = time.time()
            job_path = self.queue / f"{upload_id}.json"
            atomic_json(job_path, {
                "id": upload_id,
                "ext": ext,
                "created": item["created"],
            })
            if os.geteuid() == 0:
                os.chown(job_path, 0, self.gid)
            success = True
            await self.notify(item)
            writer.write(response(202, {"upload": self.public(item)}))
        except asyncio.CancelledError:
            if item.get("retired"):
                writer.write(response(409, {"error": "The upload was cancelled."}))
                task = asyncio.current_task()
                if hasattr(task, "uncancel"):
                    task.uncancel()
                return
            raise
        finally:
            item["task"] = None
            if not success:
                remove_tree(directory)
                if item.get("retired") or item["state"] == "cancelled":
                    item["state"] = "cancelled"
                else:
                    item["state"] = "failed"
                    item["error"] = "The upload did not complete."
                item["retired"] = True
                item["deleted"] = True
                try:
                    await self.notify(item)
                except Exception:
                    pass
                self.items.pop(upload_id, None)

    def can_publish(self, room, item):
        return (self.s.room_allows(room, item["owner"], "media")
                and room.get("_membershipVersions", {}).get(item["owner"], 0) == item.get("membership", 0))

    def revoke_pending(self, room_id, user_ids):
        for item in list(self.items.values()):
            if (item["room"] == room_id and item["owner"] in user_ids
                    and not item.get("published") and not item.get("retired")
                    and item["state"] in ("uploading", "queued", "processing")):
                self.retire(item, cancel=True)

    def ensure_upload_active(self, item):
        room = self.s.rooms.get(item["room"])
        if item.get("retired") or not room:
            raise MediaError(409, "The upload was cancelled.")
        if not self.can_publish(room, item):
            raise MediaError(403, "You can no longer upload to this room.")

    def references(self, item):
        for room in self.s.rooms.values():
            source = room.get("source") or {}
            if source.get("kind") == "upload" and source.get("uploadId") == item["id"]:
                if room.get("members") or room.get("schedule"):
                    return True
        return False

    def retire(self, item, cancel=False):
        if item.get("deleted"):
            return
        item["retired"] = True
        item.setdefault("retired_at", time.time())
        processing = item["state"] in ("uploading", "queued", "processing") or (
            item["state"] == "ready" and not item.get("complete", True)
        )
        if processing or cancel:
            # Removing the job tells the worker to stop its subprocess.
            try:
                (self.queue / f"{item['id']}.json").unlink()
            except FileNotFoundError:
                pass
            item["cancelled"] = True
        task = item.get("task")
        if item["state"] == "uploading" and task and task is not asyncio.current_task():
            if not item.get("cancel_sent"):
                item["cancel_sent"] = True
                task.cancel()

    async def clear_source_if_needed(self, item):
        changed = []
        for room in list(self.s.rooms.values()):
            source = room.get("source") or {}
            if source.get("kind") == "upload" and source.get("uploadId") == item["id"]:
                self.s.set_room_source(room, None, room["hostId"])
                changed.append(room)
        for room in changed:
            await self.s.broadcast_room(room, {"type": "room", "room": self.s.room_state(room)})
        if changed:
            await self.s.publish_rooms()

    def room_assets(self, room):
        return [
            self.public(item)
            for item in self.items.values()
            if item["room"] == room["id"] and not item.get("retired")
            and item.get("published") and item.get("source")
            and item["state"] == "ready"
        ]

    def poster_path(self, room, upload_id):
        item = self.items.get(upload_id)
        if (
            not item or item["room"] != room["id"] or item.get("retired")
            or item["state"] != "ready" or not item.get("ext")
        ):
            return None
        incoming = self.incoming / upload_id / f"{upload_id}{item['ext']}"
        if incoming.is_file() and not incoming.is_symlink():
            return incoming
        playlist = self.processed / upload_id / "index.m3u8"
        if playlist.is_file() and not playlist.is_symlink():
            return playlist
        return None

    def asset_source(self, room, upload_id):
        item = self.items.get(upload_id)
        if (
            not item or item["room"] != room["id"] or item.get("retired")
            or not item.get("published") or item["state"] != "ready"
            or not item.get("source")
        ):
            return None
        return dict(item["source"])

    def source_changed(self, room, new_source):
        """Keep published uploads available for later selection in the same room."""
        self.terminal_status.pop(room["id"], None)
        for item in list(self.items.values()):
            if item["room"] != room["id"] or item.get("retired"):
                continue
            if new_source and new_source.get("kind") == "upload" and new_source.get("uploadId") == item["id"]:
                continue
            if item.get("published") and item["state"] == "ready":
                continue
            self.retire(item)

    def room_closed(self, room_id):
        self.terminal_status.pop(room_id, None)
        self.room_uploads.pop(room_id, None)
        for item in list(self.items.values()):
            if item["room"] == room_id:
                self.retire(item)

    def worker_active(self, upload_id):
        try:
            beat = read_json(self.worker_dir / "heartbeat.json", 4096)
            return beat.get("active") == upload_id and time.time() - float(beat.get("at", 0)) < 20
        except (OSError, ValueError, TypeError):
            return False

    def delete_item(self, item):
        upload_id = item["id"]
        try:
            (self.queue / f"{upload_id}.json").unlink()
        except FileNotFoundError:
            pass
        remove_tree(self.incoming / upload_id)
        remove_tree(self.processed / upload_id)
        item["deleted"] = True
        self.items.pop(upload_id, None)

    def cleanup(self):
        now = time.time()
        for item in list(self.items.values()):
            room = self.s.rooms.get(item["room"])
            if not room:
                self.retire(item)
            elif item["state"] == "uploading":
                if not self.can_publish(room, item):
                    self.retire(item, cancel=True)
                elif now - item["updated"] > self.upload_timeout + 30:
                    self.retire(item, cancel=True)

            if not item.get("retired") and now - item["created"] > self.ttl:
                # Keep media while any participant is still using it.
                if not self.references(item) and not item["readers"]:
                    self.retire(item)

            if not item.get("retired"):
                continue
            if self.references(item) or item["readers"]:
                continue
            if item["state"] == "uploading" and item.get("task"):
                continue
            if self.worker_active(item["id"]):
                continue
            try:
                self.delete_item(item)
            except OSError as error:
                print(f"Upload cleanup error: {error.errno}", flush=True)

        # Remove orphaned files, allowing a grace period for newly created files.
        for directory in (self.incoming, self.processed, self.queue):
            try:
                children = list(directory.iterdir())
            except FileNotFoundError:
                continue
            for child in children:
                key = child.name.split(".", 1)[0]
                if key in self.items:
                    continue
                try:
                    if now - child.lstat().st_mtime < 120:
                        continue
                    if self.worker_active(key):
                        continue
                    remove_tree(child)
                except OSError:
                    pass

    async def poll(self):
        for item in list(self.items.values()):
            if item.get("retired") or item.get("deleted"):
                continue
            if item["state"] not in ("queued", "processing", "ready"):
                continue
            if item["state"] == "ready" and item.get("complete", True):
                continue
            room = self.s.rooms.get(item["room"])
            if not room:
                self.retire(item)
                continue
            try:
                status = read_json(self.processed / item["id"] / "status.json")
            except FileNotFoundError:
                if not self.worker_healthy() and time.time() - item["updated"] > 120:
                    await self.fail(item, "Video processing is unavailable. Upload the video again.")
                continue
            except (OSError, ValueError):
                continue
            if not isinstance(status, dict):
                continue
            state = status.get("status")
            if state == "failed":
                await self.fail(item, str(status.get("error") or "Could not process this video.")[:200])
                continue
            if state not in ("processing", "ready"):
                continue

            previous = (item["state"], item.get("progress"), item.get("complete"))
            if state == "processing":
                item["state"] = "processing"
            try:
                item["progress"] = max(0, min(100, int(status.get("progress") or 0)))
            except (TypeError, ValueError):
                item["progress"] = 0
            if state == "ready":
                playback = status.get("playback")
                if playback not in ("file", "hls"):
                    await self.fail(item, "Could not process this video.")
                    continue
                item.update({
                    "state": "ready",
                    "playback": playback,
                    "mode": status.get("mode") if status.get("mode") in ("direct", "remux", "audio", "transcode") else "",
                    "complete": bool(status.get("complete")),
                })
                try:
                    item["duration"] = max(0.0, float(status.get("duration") or 0))
                except (TypeError, ValueError):
                    item["duration"] = 0.0
                subtitles = []
                for sub in status.get("subtitles") or []:
                    if not isinstance(sub, dict):
                        continue
                    name = str(sub.get("file") or "")
                    if SUBTITLE_RE.fullmatch(name):
                        subtitles.append({
                            "file": name,
                            "label": str(sub.get("label") or "Subtitles")[:80],
                            "language": str(sub.get("language") or "")[:16],
                            "preferred": bool(sub.get("preferred")),
                        })
                item["subtitles"] = subtitles
                if not item.get("published"):
                    if self.s.rooms.get(item["room"]) is not room or not self.can_publish(room, item):
                        self.retire(item, cancel=True)
                        continue
                    item["published"] = True
                    source = {
                        "kind": "upload",
                        "uploadId": item["id"],
                        "title": item["title"],
                        "playback": playback,
                        "file": "index.m3u8" if playback == "hls" else f"video{item['ext']}",
                        "duration": item["duration"],
                        "height": int(status.get("height") or 0),
                        "subtitles": subtitles,
                    }
                    item["source"] = dict(source)
                    self.s.set_room_source(room, source, item["owner"])
                    room["_sourceRequest"] = room.get("_sourceRequest", 0) + 1
                    for other in list(self.items.values()):
                        if other is not item and other["room"] == room["id"] and not other.get("retired"):
                            if other.get("published") and other["state"] == "ready":
                                continue
                            self.retire(other)
                    for member in room["members"]:
                        self.s.set_client_room(member, room["id"], source["title"])
                    await self.s.broadcast_room(room, {"type": "room", "room": self.s.room_state(room)})
                    await self.s.publish_rooms()
                if item["complete"] and playback == "hls":
                    # The processed HLS output is sufficient for playback.
                    try:
                        remove_tree(self.incoming / item["id"])
                    except OSError:
                        pass
            current = (item["state"], item.get("progress"), item.get("complete"))
            if current != previous:
                item["updated"] = time.time()
                if (
                    current[0] != previous[0]
                    or current[2] != previous[2]
                    or time.time() - item.get("notified", 0) >= 2
                ):
                    item["notified"] = time.time()
                    await self.notify(item)
            elif not self.worker_healthy() and time.time() - item["updated"] > 120:
                await self.fail(item, "Video processing stopped. Upload the video again.")

    async def fail(self, item, message):
        item["state"] = "failed"
        item["error"] = message
        item["complete"] = True
        await self.notify(item)
        await self.clear_source_if_needed(item)
        self.retire(item)

    async def run(self):
        last_cleanup = 0
        while True:
            try:
                await self.poll()
                now = time.time()
                pending = any(item.get("retired") for item in self.items.values())
                closed = any(item["room"] not in self.s.rooms for item in self.items.values())
                if closed or pending or now - last_cleanup >= self.cleanup_interval:
                    self.cleanup()
                    last_cleanup = now
            except asyncio.CancelledError:
                raise
            except Exception as error:
                print(f"Upload monitor error: {type(error).__name__}: {error}", flush=True)
            await asyncio.sleep(1)

    def open_asset(self, item, name):
        upload_id = item["id"]
        if not ID_RE.fullmatch(upload_id):
            raise MediaError(404, "Media not found")
        if name in ("video.mp4", "video.webm"):
            if item.get("playback") != "file" or name != f"video{item['ext']}":
                raise MediaError(404, "Media not found")
            directory = self.incoming / upload_id
            filename = f"{upload_id}{item['ext']}"
            content_type = ASSET_TYPES[name]
        else:
            if name == "index.m3u8":
                content_type = ASSET_TYPES[name]
            elif SEGMENT_RE.fullmatch(name):
                content_type = "video/mp2t"
            elif SUBTITLE_RE.fullmatch(name):
                content_type = "text/vtt; charset=utf-8"
            else:
                raise MediaError(404, "Media not found")
            directory = self.processed / upload_id
            filename = name
        dir_fd = None
        try:
            dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
        except OSError:
            raise MediaError(404, "Media not found")
        finally:
            if dir_fd is not None:
                os.close(dir_fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            os.close(fd)
            raise MediaError(404, "Media not found")
        return os.fdopen(fd, "rb"), info, content_type

    async def serve(self, writer, method, room_id, upload_id, name, headers, query):
        user, token = await self.authenticate(headers, query, allow_query=True)
        room = self.member_room(room_id, user)
        item = self.items.get(upload_id)
        source = room.get("source") or {}
        if (
            not item or item["room"] != room_id or item.get("retired")
            or item["state"] != "ready"
            or source.get("kind") != "upload"
            or source.get("uploadId") != upload_id
        ):
            raise MediaError(404, "Media not found")
        source_file, info, content_type = self.open_asset(item, name)
        item["readers"] += 1
        started = False
        try:
            size = info.st_size
            playlist = None
            if name == "index.m3u8":
                if size > 8 * 1024 * 1024:
                    raise MediaError(500, "Could not read the playlist.")
                raw = await asyncio.to_thread(source_file.read)
                lines = []
                for line in raw.decode("utf-8").splitlines():
                    stripped = line.strip()
                    if stripped and not stripped.startswith("#"):
                        if not SEGMENT_RE.fullmatch(stripped):
                            raise MediaError(500, "Could not read the playlist.")
                        line = f"{stripped}?token={urllib.parse.quote(token, safe='')}"
                    elif "URI=" in stripped:
                        raise MediaError(500, "Could not read the playlist.")
                    lines.append(line)
                playlist = ("\n".join(lines) + "\n").encode("utf-8")
                size = len(playlist)

            etag = f'"{info.st_size:x}-{info.st_mtime_ns:x}"'
            range_header = headers.get("range") if method == "GET" else None
            if headers.get("if-range") and headers.get("if-range") != etag:
                range_header = None
            try:
                selected = parse_range(range_header, size)
            except MediaError:
                writer.write((
                    "HTTP/1.1 416 Range Not Satisfiable\r\n"
                    f"Content-Range: bytes */{size}\r\n"
                    "Content-Length: 0\r\n"
                    "Cache-Control: no-store\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii"))
                started = True
                await writer.drain()
                return
            start, end = selected if selected else (0, size - 1)
            length = max(0, end - start + 1)
            status = 206 if selected else 200
            parts = [
                f"HTTP/1.1 {status} {REASONS[status]}",
                f"Content-Type: {content_type}",
                f"Content-Length: {length}",
                "Accept-Ranges: bytes",
                "Cache-Control: private, no-store",
                "X-Content-Type-Options: nosniff",
                "Referrer-Policy: no-referrer",
                "Content-Security-Policy: default-src 'none'; sandbox",
                f"ETag: {etag}",
                "Connection: close",
            ]
            if selected:
                parts.append(f"Content-Range: bytes {start}-{end}/{size}")
            writer.write(("\r\n".join(parts) + "\r\n\r\n").encode("ascii"))
            started = True
            await writer.drain()
            if method == "HEAD":
                return
            if playlist is not None:
                writer.write(playlist[start:start + length])
                await writer.drain()
                return
            source_file.seek(start)
            remaining = length
            while remaining:
                # Stop serving if the viewer leaves or the room closes.
                current_room = self.s.rooms.get(room_id)
                if not current_room or user["id"] not in current_room["members"]:
                    break
                chunk = await asyncio.to_thread(source_file.read, min(CHUNK, remaining))
                if not chunk:
                    break
                writer.write(chunk)
                await asyncio.wait_for(writer.drain(), 60)
                remaining -= len(chunk)
        except (ConnectionError, asyncio.TimeoutError):
            if not started:
                raise
        finally:
            source_file.close()
            item["readers"] -= 1

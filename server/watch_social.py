#!/usr/bin/env python3
"""Profile, chat, presence, rooms, and voice signaling for the private Watch app."""

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import math
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import local_media
import media_library

HOST = os.environ.get("WATCH_SOCIAL_HOST", "127.0.0.1")
PORT = int(os.environ.get("WATCH_SOCIAL_PORT", "8098"))
JELLYFIN = os.environ.get("WATCH_JELLYFIN", "http://127.0.0.1:8096").rstrip("/")
DATA = Path("/opt/watch/social/data")
if os.environ.get("WATCH_DATA"):
    DATA = Path(os.environ["WATCH_DATA"])
CREDENTIALS = Path(os.environ.get("WATCH_CREDENTIALS", "/opt/watch/credentials.txt"))
MAX_BODY = 1_800_000
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,24}$")
WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MEDIA_EXT = (".mp4", ".mkv", ".webm", ".ogg", ".ogv", ".mov", ".m4v", ".m3u8")
MEDIA_TYPES = (
    "video/",
    "audio/",
    "application/vnd.apple.mpegurl",
    "application/x-mpegurl",
    "application/octet-stream",
)
URI_ATTR = re.compile(r'URI="([^"]+)"')
LINK_QUALITIES = {
    "1080": (1080, "4000k"),
    "720": (720, "2500k"),
    "480": (480, "1200k"),
    "360": (360, "700k"),
}

DATA.mkdir(parents=True, exist_ok=True)
AVATARS = DATA / "avatars"
AVATARS.mkdir(exist_ok=True)
PROFILES_PATH = DATA / "profiles.json"
MESSAGES_PATH = DATA / "messages.json"
FRIENDS_PATH = DATA / "friends.json"

clients = {}
rooms = {}
pending_leaves = {}
playback_sessions = {}
lock = asyncio.Lock()
uploads = None
library = None
download_jobs = []
activity_task = None
DOWNLOAD_ACTIVE = {"queued", "validating", "downloading", "verifying"}
DOWNLOAD_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def get_library():
    global library
    if library is None:
        library = media_library.MediaLibrary(sys.modules[__name__])
    return library


def get_uploads():
    global uploads
    if uploads is None:
        uploads = local_media.LocalMedia(sys.modules[__name__])
    return uploads


def load_json(path, fallback):
    if not path.exists():
        return fallback
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return fallback


def save_json(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def credentials():
    user = os.environ.get("WATCH_ADMIN_USER", "").strip()
    password = os.environ.get("WATCH_ADMIN_PASSWORD", "")
    if user and password:
        return {"admin_user": user, "admin_password": password}
    values = {}
    for line in CREDENTIALS.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


def jellyfin(path, method="GET", body=None, token=None):
    headers = {
        "Content-Type": "application/json",
        "Authorization": 'MediaBrowser Client="WatchSocial", Device="server", DeviceId="watch-social", Version="1.0.0"'
        + (f', Token="{token}"' if token else ""),
    }
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(JELLYFIN + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            raw = response.read()
            return response.status, json.loads(raw.decode("utf-8")) if raw else None
    except urllib.error.HTTPError as error:
        raw = error.read()
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else None
        except json.JSONDecodeError:
            payload = None
        return error.code, payload


def cached_admin_token():
    if ADMIN_SESSION["token"] and time.time() - ADMIN_SESSION["at"] < 1800:
        return ADMIN_SESSION["token"]
    token = admin_token()
    ADMIN_SESSION["token"] = token
    ADMIN_SESSION["at"] = time.time()
    return token


def admin_token():
    creds = credentials()
    status, payload = jellyfin(
        "/Users/AuthenticateByName",
        "POST",
        {"Username": creds["admin_user"], "Pw": creds["admin_password"]},
    )
    if status != 200 or not payload:
        raise RuntimeError("admin login failed")
    return payload["AccessToken"]


def user_from_token(token):
    if not token:
        return None
    guest = GUESTS.get(token)
    if guest:
        return {
            "id": guest["id"],
            "username": guest["name"],
            "guest": True,
            "roomId": guest["roomId"],
            "status": guest.get("status") or "accepted",
        }
    now = time.monotonic()
    cached = TOKEN_CACHE.get(token)
    if cached and cached[0] > now:
        return cached[1]
    status, payload = jellyfin("/Users/Me", token=token)
    if status != 200 or not payload:
        TOKEN_CACHE.pop(token, None)
        return None
    user = {"id": payload["Id"], "username": payload["Name"]}
    if len(TOKEN_CACHE) > 256:
        TOKEN_CACHE.clear()
    # Range requests recheck the same login many times a minute.
    TOKEN_CACHE[token] = (now + 15, user)
    return user


def guest_name(user_id):
    for guest in GUESTS.values():
        if guest["id"] == user_id:
            return guest["name"]
    return "Guest"


def guest_record(user_id):
    for guest in GUESTS.values():
        if guest["id"] == user_id:
            return guest
    return None


def pending_guests(room_id):
    return [
        {"userId": guest["id"], "name": guest["name"]}
        for guest in GUESTS.values()
        if guest.get("roomId") == room_id and guest.get("status") == "pending"
    ]


def profiles():
    return load_json(PROFILES_PATH, {})


def public_profile(user_id, username=None):
    if str(user_id).startswith("guest-"):
        name = guest_name(user_id)
        return {
            "userId": user_id,
            "username": name,
            "displayName": name,
            "bio": "",
            "emojis": [],
            "complete": True,
            "avatar": "",
            "guest": True,
        }
    stored = profiles().get(user_id, {})
    avatar = AVATARS / f"{user_id}.jpg"
    return {
        "userId": user_id,
        "username": stored.get("username") or username or "",
        "displayName": stored.get("displayName") or "",
        "bio": stored.get("bio") or "",
        "emojis": clean_emojis(stored.get("emojis")),
        "complete": bool(stored.get("displayName")),
        "avatar": f"/avatar/{user_id}" if avatar.exists() else "",
    }


CUSTOM_EMOJIS = {"kitty", "melody"}


def clean_emojis(value):
    if not isinstance(value, list):
        return []
    cleaned = []
    for item in value:
        text = str(item).strip()
        if not text or text in cleaned:
            continue
        if text in CUSTOM_EMOJIS or (1 <= len(text) <= 16 and not any(ch.isalnum() for ch in text)):
            cleaned.append(text)
        if len(cleaned) == 6:
            break
    return cleaned


def messages():
    return load_json(MESSAGES_PATH, [])


def friends_data():
    data = load_json(FRIENDS_PATH, {"requests": [], "pairs": []})
    data.setdefault("requests", [])
    data.setdefault("pairs", [])
    data["pairs"] = [sorted(pair) for pair in data["pairs"] if isinstance(pair, list) and len(pair) == 2]
    return data


def pair_key(left, right):
    return sorted([left, right])


def relation(me, other):
    if me == other:
        return "self"
    data = friends_data()
    if pair_key(me, other) in data["pairs"]:
        return "friends"
    for request in data["requests"]:
        if request.get("from") == me and request.get("to") == other:
            return "outgoing"
        if request.get("from") == other and request.get("to") == me:
            return "incoming"
    return "none"


def find_profile_by_username(username):
    needle = username.strip().lower()
    for user_id, stored in profiles().items():
        if (stored.get("username") or "").lower() == needle and stored.get("displayName"):
            return user_id
    return ""


def online_map():
    return {person["userId"]: person for person in presence_list()}


def touch_last_seen(user_id):
    if not user_id or str(user_id).startswith("guest-"):
        return
    stored = profiles()
    current = stored.get(user_id)
    if not current:
        return
    current["lastSeen"] = time.time()
    stored[user_id] = current
    save_json(PROFILES_PATH, stored)


def decorate_person(user_id, viewer_id, online=None):
    online = online if online is not None else online_map()
    profile = public_profile(user_id)
    live = online.get(user_id) or {}
    person = {
        **profile,
        "online": user_id in online,
        "watching": live.get("watching") or "",
        "roomId": live.get("roomId") or "",
        "roomName": live.get("roomName") or "",
        "voice": bool(live.get("voice")),
        "relation": relation(viewer_id, user_id),
    }
    if id_is_admin(viewer_id):
        seen = (profiles().get(user_id) or {}).get("lastSeen")
        if isinstance(seen, (int, float)) and not isinstance(seen, bool):
            person["lastSeen"] = float(seen)
    return person


def friends_payload(user_id):
    data = friends_data()
    online = online_map()
    friends = []
    for pair in data["pairs"]:
        if user_id not in pair:
            continue
        other = pair[0] if pair[1] == user_id else pair[1]
        friends.append(decorate_person(other, user_id, online))
    friends.sort(key=lambda item: (not item["online"], (item["displayName"] or item["username"]).lower()))
    incoming = []
    outgoing = []
    for request in data["requests"]:
        if request.get("to") == user_id:
            incoming.append({
                "id": request.get("id"),
                "person": decorate_person(request.get("from"), user_id, online),
            })
        elif request.get("from") == user_id:
            outgoing.append({
                "id": request.get("id"),
                "person": decorate_person(request.get("to"), user_id, online),
            })
    return {"friends": friends, "incoming": incoming, "outgoing": outgoing}


def directory_for(viewer_id):
    online = online_map()
    people = []
    for user_id, stored in profiles().items():
        if not stored.get("displayName"):
            continue
        people.append(decorate_person(user_id, viewer_id, online))
    people.sort(key=lambda item: (item["relation"] != "friends", not item["online"], (item["displayName"] or "").lower()))
    return people


def json_response(status, payload):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    reason = {
        200: "OK",
        201: "Created",
        400: "Bad Request",
        401: "Unauthorized",
        403: "Forbidden",
        404: "Not Found",
        409: "Conflict",
        405: "Method Not Allowed",
        502: "Bad Gateway",
        503: "Service Unavailable",
    }.get(status, "OK")
    header = (
        f"HTTP/1.1 {status} {reason}\r\n"
        "Content-Type: application/json; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Access-Control-Allow-Origin: *\r\n"
        "Access-Control-Allow-Headers: Authorization, Content-Type, Range\r\n"
        "Access-Control-Allow-Methods: GET, POST, PUT, OPTIONS\r\n"
        "Connection: close\r\n\r\n"
    )
    return header.encode("utf-8") + body


def bytes_response(status, body, content_type):
    reason = "OK" if status == 200 else "Not Found"
    header = (
        f"HTTP/1.1 {status} {reason}\r\n"
        f"Content-Type: {content_type}\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Cache-Control: no-cache\r\n"
        "Connection: close\r\n\r\n"
    )
    return header.encode("utf-8") + body


def bearer(headers):
    auth = headers.get("authorization", "")
    match = re.search(r'Token="([^"]+)"', auth)
    if match:
        return match.group(1)
    if auth.lower().startswith("bearer "):
        return auth.split(" ", 1)[1].strip()
    return ""


def query_value(query, key):
    for part in query.split("&"):
        if part.startswith(key + "="):
            return urllib.parse.unquote(part.split("=", 1)[1])
    return ""


def host_is_public(hostname):
    try:
        infos = socket.getaddrinfo(hostname, None)
    except socket.gaierror:
        return False
    if not infos:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            return False
    return True


def parse_public_url(url):
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Use a direct http or https video link.")
    if parsed.username or parsed.password:
        raise ValueError("Use a direct http or https video link.")
    if not host_is_public(parsed.hostname):
        raise ValueError("That link is not a public video address.")
    return parsed


def media_kind(url, content_type=""):
    path = urllib.parse.urlparse(url).path.lower()
    lowered = (content_type or "").split(";", 1)[0].strip().lower()
    if path.endswith(".m3u8") or "mpegurl" in lowered:
        return "hls"
    if path.endswith(MEDIA_EXT) or lowered.startswith("video/") or lowered.startswith("audio/"):
        return "file"
    if lowered == "application/octet-stream" and path.endswith(MEDIA_EXT):
        return "file"
    return ""


def probe_link(url):
    parsed = parse_public_url(url)
    kind = media_kind(url)
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "WatchRoom/1.0"})
    content_type = ""
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            final = response.geturl()
            parse_public_url(final)
            content_type = response.headers.get("Content-Type", "")
            url = final
    except Exception:
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "WatchRoom/1.0", "Range": "bytes=0-0"},
        )
        with urllib.request.urlopen(request, timeout=12) as response:
            final = response.geturl()
            parse_public_url(final)
            content_type = response.headers.get("Content-Type", "")
            url = final
            response.read(64)
    kind = media_kind(url, content_type) or kind
    if not kind:
        raise ValueError("Paste a direct video link, such as an .mp4 or .m3u8 file.")
    title = Path(urllib.parse.urlparse(url).path).name or parsed.hostname
    return {"kind": "link", "url": url, "title": title[:80], "playback": kind}


def room_summary(room, hosts=None):
    source = room.get("source") or {}
    if hosts is None:
        hosts = profiles()
    host = hosts.get(room["hostId"], {})

    def person(user_id):
        if str(user_id).startswith("guest-"):
            name = guest_name(user_id)
            return {"userId": user_id, "username": name, "displayName": name, "avatar": "", "guest": True}
        stored = hosts.get(user_id, {})
        return {
            "userId": user_id,
            "username": stored.get("username") or "",
            "displayName": stored.get("displayName") or stored.get("username") or "",
            "avatar": f"/avatar/{user_id}" if (AVATARS / f"{user_id}.jpg").exists() else "",
        }

    playback = room["playback"]
    schedule = room.get("schedule")
    duration = source.get("duration") or source.get("libraryDuration") or 0
    if not duration and source and library is not None:
        duration = library.schedule_duration(room)
    return {
        "id": room["id"],
        "name": room["name"],
        "hostId": room["hostId"],
        "hostName": host.get("displayName") or host.get("username") or "Host",
        "hostAvatar": person(room["hostId"])["avatar"],
        "memberCount": len(room["members"]),
        "participants": [person(uid) for uid in room["members"][:4]],
        "hostPresent": room["hostId"] in room["members"],
        "title": source.get("title") or "",
        "itemId": source.get("itemId") if source.get("kind") == "library" else "",
        "poster": room_poster_key(room),
        "paused": bool(playback["paused"]),
        "position": float(playback.get("position") or 0),
        "positionAt": float(playback.get("at") or 0),
        "serverTime": time.time(),
        "duration": float(duration or 0),
        "schedule": {
            "startAt": schedule["startAt"], "state": schedule["state"],
            "repeat": schedule.get("repeat", "none"), "fromStart": not schedule.get("offset"),
        } if schedule else None,
        "private": bool(room.get("private")),
    }


def activity_text(value, limit=120):
    return "".join(char for char in str(value or "") if char.isprintable()).strip()[:limit]


def person_label(user_id):
    if str(user_id).startswith("guest-"):
        return guest_name(user_id) or "Guest"
    stored = profiles().get(user_id, {})
    return stored.get("displayName") or stored.get("username") or "Someone"


def clean_download_job(job):
    if not isinstance(job, dict):
        return None
    job_id = job.get("id")
    status = job.get("status")
    if not isinstance(job_id, str) or not DOWNLOAD_ID.fullmatch(job_id) or status not in DOWNLOAD_ACTIVE:
        return None
    if job.get("deleted") or job.get("deletion_pending"):
        return None
    progress = job.get("progress_percent")
    try:
        progress = max(0, min(100, int(float(progress))))
    except (TypeError, ValueError):
        progress = 0
    title = activity_text(job.get("filename") or job.get("title") or "Media")
    return {
        "kind": "download",
        "id": job_id,
        "title": title or "Media",
        "status": status,
        "progress": progress,
    }


def fetch_download_jobs():
    if os.environ.get("WATCH_DOWNLOADER_ENABLED", "false").lower() not in {"1", "true", "yes"}:
        return []
    base = os.environ.get("WATCH_DOWNLOADER_URL", "http://127.0.0.1:18100").rstrip("/")
    token_file = os.environ.get("WATCH_DOWNLOADER_TOKEN_FILE", "/etc/watch-downloader/token")
    parsed = urllib.parse.urlsplit(base)
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        return []
    try:
        token = Path(token_file).read_text(encoding="utf-8").strip()
        if not token:
            return []
        request = urllib.request.Request(
            base + "/api/v1/downloads?limit=20",
            headers={"Authorization": "Bearer " + token, "Accept": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            payload = json.loads(response.read(512 * 1024))
    except (OSError, ValueError, urllib.error.URLError, urllib.error.HTTPError):
        return []
    items = []
    for raw in payload.get("items", []) if isinstance(payload, dict) else []:
        job = clean_download_job(raw)
        if job:
            items.append(job)
    return items


def activity_for(user):
    items = []
    media = uploads
    if media is not None:
        for item in media.items.values():
            if item.get("retired"):
                continue
            busy = item["state"] in ("uploading", "queued", "processing") or (
                item["state"] == "ready" and not item.get("complete", True)
            )
            if not busy:
                continue
            room = rooms.get(item["room"])
            if not room or not can_see_room(room, user["id"]):
                continue
            if user.get("guest") and user.get("roomId") != room["id"]:
                continue
            status = "processing" if item["state"] == "ready" else item["state"]
            items.append({
                "kind": "upload",
                "roomId": room["id"],
                "roomName": activity_text(room.get("name"), 80),
                "title": activity_text(item.get("title"), 80) or "Video",
                "status": status,
                "progress": max(0, min(100, int(item.get("progress") or 0))),
                "by": person_label(item.get("owner")),
            })
    if not user.get("guest") or user.get("roomId"):
        items.extend(download_jobs)
    return items[:8]


async def publish_activity():
    sent = set()
    for client in list(clients.values()):
        user = client["user"]
        if user["id"] in sent:
            continue
        sent.add(user["id"])
        await send_to_user(user["id"], {"type": "activity", "items": activity_for(user)})


async def refresh_downloads():
    global download_jobs
    download_jobs = await asyncio.to_thread(fetch_download_jobs)


async def activity_loop():
    previous = None
    while True:
        try:
            await refresh_downloads()
            media = uploads.items.values() if uploads is not None else []
            signature = json.dumps([
                download_jobs,
                [
                    [item.get("id"), item.get("state"), item.get("progress"), item.get("complete"), item.get("retired")]
                    for item in media
                ],
            ], sort_keys=True)
            if signature != previous:
                previous = signature
                await publish_activity()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            print(f"Activity update error: {type(error).__name__}", flush=True)
        await asyncio.sleep(2)


def turn_secret():
    path = Path(os.environ.get("WATCH_TURN_CONF", "/opt/matrix/coturn/turnserver.conf"))
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("static-auth-secret"):
            return stripped.split("=", 1)[-1].strip()
    return ""


def ice_servers(user):
    host = os.environ.get("WATCH_TURN_HOST", "watch.amintvk.ir")
    servers = [{"urls": f"stun:{host}:3478"}]
    secret = turn_secret()
    if not secret or not user:
        return servers
    username = f"{int(time.time()) + 6 * 3600}:{user['id']}"
    password = base64.b64encode(hmac.new(secret.encode(), username.encode(), hashlib.sha1).digest()).decode()
    servers.append({
        "urls": [f"turn:{host}:3478?transport=udp", f"turn:{host}:3478?transport=tcp"],
        "username": username,
        "credential": password,
    })
    return servers


def start_activity():
    global activity_task
    if activity_task is None:
        activity_task = asyncio.create_task(activity_loop())


def room_poster_key(room):
    source = room.get("source") or {}
    if source.get("kind") == "upload" and source.get("uploadId"):
        return str(source["uploadId"])
    if source.get("kind") == "downloaded" and source.get("mediaId"):
        return str(source["mediaId"])
    # shortcut: HLS playlists can name local files, so link posters stay on direct video files.
    if source.get("kind") == "link" and source.get("url") and source.get("playback") != "hls":
        return hashlib.sha256(str(source["url"]).encode()).hexdigest()[:16]
    return ""


def downloaded_media_path(media_id):
    getter = globals().get("get_downloaded_media")
    if not getter or not re.fullmatch(r"[a-f0-9-]{36}", str(media_id or "")):
        return None
    media = getter()
    item = media.items.get(media_id)
    if not item or not item.get("available") or not item.get("format"):
        return None
    path = Path(media.root) / f"{media_id}.{item['format']}"
    if path.is_symlink() or not path.is_file():
        return None
    return path


def poster_source_path(room, media_id=""):
    source = room.get("source") or {}
    if media_id:
        return downloaded_media_path(media_id)
    if source.get("kind") == "upload" and source.get("uploadId"):
        return get_uploads().poster_path(room, source["uploadId"])
    if source.get("kind") == "downloaded" and source.get("mediaId"):
        return downloaded_media_path(source["mediaId"])
    if source.get("kind") == "link" and source.get("url") and source.get("playback") != "hls":
        try:
            parse_public_url(source["url"])
        except ValueError:
            return None
        return source["url"]
    return None


def poster_container_path(path):
    resolved = Path(path).resolve()
    mounts = (
        (Path("/opt/watch/media"), Path("/media")),
        (Path("/opt/watch/cache"), Path("/cache")),
        (Path("/opt/watch/config"), Path("/config")),
    )
    for host, guest in mounts:
        try:
            return str(guest / resolved.relative_to(host.resolve()))
        except (ValueError, OSError):
            continue
    return ""


def write_poster(source_path, dest):
    command = ffmpeg_command()
    if not command:
        raise OSError("ffmpeg missing")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp.jpg")
    source = str(source_path)
    remote = source.startswith(("http://", "https://"))
    if remote:
        try:
            parse_public_url(source)
        except ValueError as error:
            raise OSError("poster source rejected") from error
    last_error = None
    best = b""
    # Start past studio logos and black openings. A tiny JPEG is usually a blank frame.
    for seek in ("90", "150", "45", "20", "8", "1", "0"):
        args = list(command)
        input_arg = source
        if command[0] == "docker" and not remote:
            mapped = poster_container_path(source)
            if mapped:
                input_arg = mapped
            else:
                host_file = str(Path(source).resolve())
                image = subprocess.check_output(
                    ["docker", "inspect", "-f", "{{.Config.Image}}", "watch-jellyfin"],
                    text=True, timeout=10,
                ).strip()
                if not image:
                    raise OSError("ffmpeg missing")
                args = [
                    "docker", "run", "--rm", "--network", "none", "--user", "0",
                    "-v", f"{host_file}:{host_file}:ro",
                    image, "/usr/lib/jellyfin-ffmpeg/ffmpeg",
                ]
                input_arg = host_file
        args += ["-hide_banner", "-loglevel", "error"]
        if remote:
            args += [
                "-user_agent", "WatchRoom/1.0",
                "-protocol_whitelist", "http,https,tcp,tls,crypto",
            ]
        args += [
            "-ss", seek, "-i", input_arg, "-frames:v", "1",
            "-vf", "scale=640:-2", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1",
        ]
        try:
            result = subprocess.run(
                args, check=True, timeout=25,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
        except (subprocess.SubprocessError, OSError) as error:
            last_error = error
            continue
        if result.stdout.startswith(b"\xff\xd8") and len(result.stdout) >= 32:
            if len(result.stdout) > len(best):
                best = result.stdout
            if len(result.stdout) >= 3000:
                tmp.write_bytes(result.stdout)
                tmp.replace(dest)
                return
    if best:
        tmp.write_bytes(best)
        tmp.replace(dest)
        return
    raise OSError("poster missing") from last_error


async def handle_poster(writer, method, path, headers, query):
    room_poster = re.fullmatch(r"/rooms/([A-Za-z0-9]+)/poster", path)
    item_poster = re.fullmatch(r"/rooms/([A-Za-z0-9]+)/downloaded/([a-f0-9-]{36})/poster", path)
    if method not in ("GET", "HEAD") or not (room_poster or item_poster):
        writer.write(json_response(404, {"error": "Not found"}))
        await writer.drain()
        return
    token = bearer(headers) or query_value(query, "token")
    user = await asyncio.to_thread(user_from_token, token)
    room_id = (room_poster or item_poster).group(1)
    room = rooms.get(room_id)
    if not user or not room or not can_see_room(room, user["id"]):
        writer.write(json_response(401, {"error": "Sign in first"}))
        await writer.drain()
        return
    media_id = item_poster.group(2) if item_poster else ""
    if media_id:
        getter = globals().get("get_downloaded_media")
        media = getter() if getter else None
        if not media or not (media.can_view(user) or user.get("guest")):
            writer.write(json_response(403, {"error": "You do not have permission to access downloaded media."}))
            await writer.drain()
            return
    source_path = poster_source_path(room, media_id)
    if source_path is None:
        writer.write(json_response(404, {"error": "No picture for this video yet"}))
        await writer.drain()
        return
    key = media_id or room_poster_key(room) or "poster"
    if isinstance(source_path, Path):
        stamp = str(int(source_path.stat().st_mtime))
    else:
        stamp = key
    dest = DATA / "posters" / f"{key}-{stamp}.jpg"
    try:
        if not dest.is_file():
            await asyncio.to_thread(write_poster, source_path, dest)
        body = b"" if method == "HEAD" else dest.read_bytes()
    except (OSError, subprocess.SubprocessError):
        writer.write(json_response(404, {"error": "No picture for this video yet"}))
        await writer.drain()
        return
    header = (
        "HTTP/1.1 200 OK\r\n"
        "Content-Type: image/jpeg\r\n"
        f"Content-Length: {0 if method == 'HEAD' else len(body)}\r\n"
        "Cache-Control: private, max-age=3600\r\n"
        "Connection: close\r\n\r\n"
    )
    writer.write(header.encode("utf-8") + body)
    await writer.drain()


def admin_username():
    try:
        return credentials()["admin_user"].strip().lower()
    except Exception:
        return ""


def id_is_admin(user_id):
    admin = admin_username()
    if not admin or not user_id or str(user_id).startswith("guest-"):
        return False
    names = [(profiles().get(user_id) or {}).get("username")]
    for _expires, cached in TOKEN_CACHE.values():
        if cached and cached.get("id") == user_id:
            names.append(cached.get("username"))
    for client in clients.values():
        if client["user"]["id"] == user_id:
            names.append(client["user"].get("username"))
    return any(str(name or "").strip().lower() == admin for name in names)


def room_controls(room, user_id):
    return bool(room and (user_id == room["hostId"] or id_is_admin(user_id)))


def can_see_room(room, user_id):
    if id_is_admin(user_id) or not room.get("private"):
        return True
    if user_id == room["hostId"] or user_id in room["members"]:
        return True
    return user_id in (room.get("allowed") or [])


def parse_allowed(data, host_id):
    names = data.get("allowed") or []
    if not isinstance(names, list) or len(names) > 40:
        raise ValueError("Choose who can join this room.")
    allowed = [host_id]
    for item in names:
        text = str(item or "").strip()
        if not text:
            continue
        user_id = find_profile_by_username(text)
        if not user_id and text in profiles():
            user_id = text
        if not user_id:
            raise ValueError(f"No account named {text}.")
        if user_id not in allowed:
            allowed.append(user_id)
    return allowed


def room_views(room):
    views = room.get("_views") or {}
    shown = []
    for user_id in room["members"]:
        profile = public_profile(user_id)
        item = views.get(user_id) or {}
        shown.append({
            "userId": user_id,
            "name": profile.get("displayName") or profile.get("username") or "Viewer",
            "position": item.get("position"),
            "paused": item.get("paused"),
            "at": item.get("at"),
        })
    return shown


async def publish_views(room):
    payload = json.dumps({"type": "views", "roomId": room["id"], "views": room_views(room)}, ensure_ascii=False)
    await fanout([
        (key, client["writer"])
        for key, client in list(clients.items())
        if client["user"]["id"] == room["hostId"]
    ], payload)


def current_playback(room):
    playback = dict(room["playback"])
    now = time.time()
    if not playback.get("paused"):
        elapsed = max(0.0, now - float(playback.get("at") or now))
        position = float(playback.get("position") or 0) + elapsed
        source = room.get("source") or {}
        duration = source.get("duration") if source.get("kind") == "upload" else None
        if duration and duration > 0:
            position = min(position, float(duration))
        playback["position"] = position
    playback["at"] = now
    playback["sourceVersion"] = room.get("sourceVersion", 0)
    playback["version"] = room.get("playbackVersion", 0)
    return playback


def set_room_source(room, source, user_id):
    room["source"] = source
    room["sourceVersion"] = room.get("sourceVersion", 0) + 1
    room["playbackVersion"] = room.get("playbackVersion", 0) + 1
    room["playback"] = {"paused": True, "position": 0, "at": time.time(), "by": user_id}
    if library is not None and not room.get("_queue_transition"):
        library.external_source_changed(room, source, user_id)


def change_membership_version(room, user_id):
    versions = room.setdefault("_membershipVersions", {})
    versions[user_id] = versions.get(user_id, 0) + 1


# Guests follow the room clock. Play, pause, and seek stay with the host
# until the host turns Control playback on for that person.
CHAT_REACTIONS = ("👍", "❤️", "😂", "😮", "😢", "🔥")
HOST_GRANTS = {"playback": True, "media": True, "chat": True, "voice": True}
ROOM_GRANTS = {"playback": False, "media": True, "chat": True, "voice": True}
# A shared link lets someone watch. Chat, voice, and room control stay off.
GUEST_GRANTS = {"playback": False, "media": False, "chat": False, "voice": False}
GUESTS = {}
ADMIN_SESSION = {"token": "", "at": 0.0}
TOKEN_CACHE = {}


def room_grants(room, user_id):
    if str(user_id).startswith("guest-"):
        return GUEST_GRANTS
    if user_id == room["hostId"] or id_is_admin(user_id):
        return HOST_GRANTS
    rules = room.get("_permissions", {})
    return rules.get(user_id, rules.get("", ROOM_GRANTS))


def room_allows(room, user_id, action):
    return bool(room and user_id in room["members"] and room_grants(room, user_id).get(action, False))


async def update_permissions(room, actor, data):
    if not room_controls(room, actor):
        return json_response(403, {"error": "Only the room creator can change permissions."})
    if "userId" not in data or "permissions" not in data:
        return json_response(400, {"error": "Choose a participant or room defaults."})
    target = data["userId"]
    if target is None:
        target = ""
    elif not isinstance(target, str) or not target or target == actor or target not in room["members"]:
        return json_response(400, {"error": "Choose another participant in this room."})
    grants = data["permissions"]
    if not (target and grants is None) and not (
        isinstance(grants, dict) and grants.keys() == ROOM_GRANTS.keys()
        and all(isinstance(value, bool) for value in grants.values())
    ):
        return json_response(400, {"error": "Invalid room permissions."})
    revision = room.get("permissionsVersion", 0)
    if data.get("version", revision) != revision:
        return json_response(409, {"error": "Permissions changed. Reopen this panel to review them."})

    before = {uid: room_grants(room, uid) for uid in room["members"]}
    get_library().save_permissions(room, target, grants)
    rules = room.setdefault("_permissions", {})
    if grants is None:
        rules.pop(target, None)
    else:
        rules[target] = grants
    room["permissionsVersion"] = revision + 1
    revoked_media = set()
    revoked_voice = set()
    for uid, old in before.items():
        current = room_grants(room, uid)
        if old["media"] and not current["media"]:
            # Invalidate pending link lookups even if access is granted again.
            change_membership_version(room, uid)
            revoked_media.add(uid)
        if old["voice"] and not current["voice"]:
            revoked_voice.add(uid)
    if uploads is not None and revoked_media:
        uploads.revoke_pending(room["id"], revoked_media)
    disconnected = set()
    for client in clients.values():
        uid = client["user"]["id"]
        if uid in revoked_voice and client.get("roomId") == room["id"] and client.get("voice"):
            client["voice"] = False
            disconnected.add(uid)
    state = room_state(room)
    await broadcast_room(room, {"type": "room", "room": state})
    if disconnected:
        people = presence_list()
        for uid in disconnected:
            await broadcast({"type": "voice", "roomId": room["id"], "userId": uid,
                             "joined": False, "people": people})
    return json_response(200, {"room": state})


def parse_schedule(data):
    start = data.get("startAt")
    if isinstance(start, bool) or not isinstance(start, (int, float)) or not math.isfinite(start):
        raise ValueError("Choose a start time.")
    now = time.time()
    if start < now + 5:
        raise ValueError("Choose a start time in the future.")
    if start > now + 366 * 86400:
        raise ValueError("Choose a start time within the next year.")
    repeat = data.get("repeat", "none")
    if repeat not in ("none", "daily", "weekly"):
        raise ValueError("Choose a valid repeat option.")
    from_start = data.get("fromStart", True)
    if not isinstance(from_start, bool):
        raise ValueError("Invalid schedule.")
    return {"startAt": float(start), "state": "pending", "repeat": repeat,
            "offset": 0.0, "offsetVersion": 0}, from_start


def apply_schedule(room, schedule, from_start):
    lib = get_library()
    position = 0.0 if from_start else float(current_playback(room)["position"] or 0)
    schedule = {**schedule, "offset": position, "offsetVersion": room.get("sourceVersion", 0)}
    previous = room.get("schedule") or {}
    if previous.get("durationVersion") == room.get("sourceVersion", 0):
        schedule.update(duration=previous.get("duration", 0), durationVersion=previous["durationVersion"])
    room["playbackVersion"] = room.get("playbackVersion", 0) + 1
    room["playback"] = {"paused": True, "position": position, "at": time.time(),
                        "by": room["hostId"], "action": "seek"}
    with lib.tx():
        lib.save_schedule(room, schedule)
        lib.save_room(room, bump=False)


async def update_schedule(room, actor, data):
    if not room_controls(room, actor):
        return json_response(403, {"error": "Only the room creator can schedule playback."})
    if not isinstance(data, dict) or "startAt" not in data:
        return json_response(400, {"error": "Choose a start time."})
    lib = get_library()
    if data["startAt"] is None:
        schedule = room.get("schedule")
        if schedule and schedule["state"] == "running" and not room["members"]:
            room["playbackVersion"] = room.get("playbackVersion", 0) + 1
            room["playback"] = {"paused": True, "position": current_playback(room)["position"],
                                "at": time.time(), "by": actor}
        with lib.tx():
            lib.save_schedule(room, None)
            lib.save_room(room, bump=False)
    else:
        try:
            schedule, from_start = parse_schedule(data)
        except ValueError as error:
            return json_response(400, {"error": str(error)})
        if not room.get("source") and not lib.queue_items(room["id"]):
            return json_response(400, {"error": "Add a video to this room before scheduling it."})
        apply_schedule(room, schedule, from_start)
        duration = data.get("duration")
        if isinstance(duration, (int, float)) and not isinstance(duration, bool) and math.isfinite(duration):
            lib.remember_duration(room, float(duration))
    state = room_state(room)
    await broadcast_room(room, {"type": "room", "room": state})
    await publish_rooms()
    return json_response(200, {"room": state})


def room_state(room):
    members = []
    for user_id in room["members"]:
        profile = public_profile(user_id)
        profile["permissions"] = room_grants(room, user_id)
        profile["customPermissions"] = user_id in room.get("_permissions", {})
        members.append(profile)
    state = {
        **room_summary(room),
        "members": members,
        "allowed": [public_profile(user_id) for user_id in room.get("allowed") or []],
        "pendingGuests": pending_guests(room["id"]),
        "defaultPermissions": room_grants(room, ""),
        "permissionsVersion": room.get("permissionsVersion", 0),
        "source": room.get("source"),
        "sourceVersion": room.get("sourceVersion", 0),
        "playback": current_playback(room),
        "views": room_views(room),
        "messages": room["messages"][-40:],
    }
    if library is not None:
        queue = library.queue_state(room)
        if queue is not None:
            state["queue"] = queue
    if uploads is not None:
        upload = uploads.room_status(room)
        if upload:
            state["upload"] = upload
        state["uploads"] = uploads.room_assets(room)
    return state


def room_list(user_id=None):
    hosts = profiles()
    if user_id and str(user_id).startswith("guest-"):
        room = user_room(user_id)
        return [room_summary(room, hosts)] if room else []
    return [
        room_summary(room, hosts)
        for room in reversed(rooms.values())
        if user_id is None or can_see_room(room, user_id)
    ]


def user_room(user_id):
    for room in rooms.values():
        if user_id in room["members"]:
            return room
    return None


def presence_list():
    people = []
    seen = set()
    for client in clients.values():
        if client["user"]["id"] in seen:
            continue
        seen.add(client["user"]["id"])
        profile = public_profile(client["user"]["id"], client["user"]["username"])
        room = user_room(client["user"]["id"])
        people.append({
            **profile,
            "watching": client.get("watching") or "",
            "voice": bool(client.get("voice")),
            "roomId": room["id"] if room else "",
            "roomName": room["name"] if room else "",
        })
    return people


async def send_to_user(user_id, payload):
    raw = json.dumps(payload, ensure_ascii=False)
    await fanout([
        (key, client["writer"])
        for key, client in list(clients.items())
        if client["user"]["id"] == user_id
    ], raw)


async def notify_friend_change(*user_ids):
    for user_id in user_ids:
        await send_to_user(user_id, {"type": "friends", **friends_payload(user_id)})


async def broadcast(payload, skip=None):
    raw = json.dumps(payload, ensure_ascii=False)
    await fanout([
        (key, client["writer"])
        for key, client in list(clients.items())
        if not (skip and key == skip)
    ], raw)


async def broadcast_room(room, payload):
    raw = json.dumps(payload, ensure_ascii=False)
    members = set(room["members"])
    await fanout([
        (key, client["writer"])
        for key, client in list(clients.items())
        if client["user"]["id"] in members
    ], raw)


async def publish_rooms():
    seen = set()
    for client in list(clients.values()):
        user_id = client["user"]["id"]
        if user_id in seen:
            continue
        seen.add(user_id)
        await send_to_user(user_id, {"type": "rooms", "rooms": room_list(user_id)})
    await broadcast({"type": "presence", "people": presence_list()})


def set_client_room(user_id, room_id, title=""):
    for client in clients.values():
        if client["user"]["id"] == user_id:
            client["roomId"] = room_id or ""
            client["watching"] = title
            if not room_id:
                client["voice"] = False


def leave_room(user_id, room_id=None):
    room = rooms.get(room_id) if room_id else user_room(user_id)
    if not room or user_id not in room["members"]:
        return None
    room["members"] = [member for member in room["members"] if member != user_id]
    (room.get("_views") or {}).pop(user_id, None)
    change_membership_version(room, user_id)
    set_client_room(user_id, "", "")
    scheduled = (room.get("schedule") or {}).get("state") == "running"
    if not room["members"] and not scheduled:
        position = current_playback(room)["position"]
        room["playbackVersion"] = room.get("playbackVersion", 0) + 1
        room["playback"] = {"paused": True, "position": position, "at": time.time(), "by": user_id}
    if library is not None:
        with library.tx():
            library.save_room(room, bump=False)
    return room if room["members"] else None


async def delayed_leave(user_id):
    try:
        await asyncio.sleep(8)
        if any(client["user"]["id"] == user_id for client in clients.values()):
            return
        room = leave_room(user_id)
        if room:
            await broadcast_room(room, {"type": "room", "room": room_state(room)})
        await publish_rooms()
    except asyncio.CancelledError:
        return
    finally:
        pending_leaves.pop(user_id, None)


def cancel_leave(user_id):
    task = pending_leaves.pop(user_id, None)
    if task:
        task.cancel()


async def handle_api(method, path, headers, body):
    if method == "OPTIONS":
        return json_response(200, {"ok": True})
    if path == "/health":
        return json_response(200, {"ok": True})

    if path == "/guest" and method == "POST":
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return json_response(400, {"error": "Invalid request"})
        room_id = str(data.get("roomId") or "").strip()
        name = " ".join(str(data.get("name") or "").split())
        if not re.fullmatch(r"[A-Za-z0-9]+", room_id) or room_id not in rooms:
            return json_response(404, {"error": "That room is gone"})
        if not 2 <= len(name) <= 24 or any(ord(char) < 32 for char in name):
            return json_response(400, {"error": "Choose a name between 2 and 24 characters."})
        if len(pending_guests(room_id)) >= 20:
            return json_response(429, {"error": "Too many people are waiting for this room."})
        token = secrets.token_urlsafe(24)
        guest_id = "guest-" + secrets.token_hex(8)
        GUESTS[token] = {"id": guest_id, "name": name, "roomId": room_id, "status": "accepted"}
        room = rooms[room_id]
        await broadcast_room(room, {"type": "room", "room": room_state(room)})
        return json_response(201, {
            "token": token, "userId": guest_id, "name": name, "roomId": room_id, "status": "accepted",
        })

    if path == "/register" and method == "POST":
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return json_response(400, {"error": "Invalid request"})
        username = str(data.get("username") or "").strip()
        password = str(data.get("password") or "")
        display = str(data.get("displayName") or "").strip()
        bio = str(data.get("bio") or "").strip()[:180]
        if not USERNAME_RE.match(username):
            return json_response(400, {"error": "Username must be 3-24 letters, numbers, or _"})
        if len(password) < 6:
            return json_response(400, {"error": "Password must be at least 6 characters"})
        if len(display) < 2:
            return json_response(400, {"error": "A display name is required to create an account"})
        try:
            token = admin_token()
        except RuntimeError:
            return json_response(400, {"error": "Account creation is unavailable right now"})
        status, created = jellyfin("/Users/New", "POST", {"Name": username, "Password": password}, token)
        if status == 400 or status == 409:
            return json_response(409, {"error": "That username is already taken"})
        if status not in (200, 201) or not created:
            return json_response(400, {"error": "Could not create the account"})
        user_id = created["Id"]
        stored = profiles()
        stored[user_id] = {
            "username": username,
            "displayName": display,
            "bio": bio,
        }
        save_json(PROFILES_PATH, stored)
        return json_response(201, {"ok": True, "profile": public_profile(user_id, username)})

    user = await asyncio.to_thread(user_from_token, bearer(headers))
    if path.startswith("/avatar/") and method == "GET":
        user_id = path.split("/", 2)[2]
        avatar = AVATARS / f"{user_id}.jpg"
        if not avatar.exists() or "/" in user_id or ".." in user_id:
            return bytes_response(404, b"", "text/plain")
        return bytes_response(200, avatar.read_bytes(), "image/jpeg")

    if not user:
        return json_response(401, {"error": "Sign in first"})

    if user.get("guest"):
        join = re.fullmatch(r"/rooms/([A-Za-z0-9]+)/(join|leave)", path)
        info = re.fullmatch(r"/rooms/([A-Za-z0-9]+)/library-info", path)
        allowed = (
            (path == "/me" and method == "GET")
            or (join and join.group(1) == user["roomId"] and method == "POST")
            or (info and info.group(1) == user["roomId"] and method == "GET")
            or (path == "/ice" and method == "GET")
        )
        if not allowed:
            return json_response(403, {"error": "Guests can only watch this room."})

    if path == "/library" or path.startswith("/library/") or re.fullmatch(r"/rooms/[A-Za-z0-9]+/queue", path):
        return await get_library().api(method, path, headers, body, user)

    if path == "/ice" and method == "GET":
        return json_response(200, {"iceServers": ice_servers(user)})

    if path == "/me" and method == "GET":
        profile = public_profile(user["id"], user["username"])
        profile["admin"] = id_is_admin(user["id"]) or str(user.get("username") or "").strip().lower() == admin_username()
        profile["pins"] = [room_id for room_id in (profiles().get(user["id"], {}).get("pins") or []) if room_id in rooms]
        if user.get("guest"):
            profile["guestStatus"] = "gone" if user.get("roomId") not in rooms else (user.get("status") or "accepted")
            profile["roomId"] = user.get("roomId") or ""
        return json_response(200, profile)

    if path == "/me" and method == "PUT":
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return json_response(400, {"error": "Invalid request"})
        display = str(data.get("displayName") or "").strip()
        bio = str(data.get("bio") or "").strip()[:180]
        if len(display) < 2:
            return json_response(400, {"error": "Display name is required"})
        stored = profiles()
        current = stored.get(user["id"], {})
        current.update({
            "username": user["username"],
            "displayName": display,
            "bio": bio,
            "emojis": clean_emojis(data.get("emojis")),
        })
        stored[user["id"]] = current
        save_json(PROFILES_PATH, stored)
        profile = public_profile(user["id"], user["username"])
        profile["admin"] = id_is_admin(user["id"])
        profile["pins"] = list(current.get("pins") or [])
        await broadcast({"type": "presence", "people": presence_list()})
        return json_response(200, profile)

    if path == "/me/pins" and method == "POST":
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return json_response(400, {"error": "Invalid request"})
        room_id = str(data.get("roomId") or "")
        pinned = data.get("pinned")
        room = rooms.get(room_id)
        if not room or not isinstance(pinned, bool) or not can_see_room(room, user["id"]):
            return json_response(400, {"error": "Choose a room to pin."})
        stored = profiles()
        current = stored.get(user["id"], {})
        pins = [item for item in current.get("pins") or [] if isinstance(item, str) and item != room_id]
        if pinned:
            pins.insert(0, room_id)
        current["username"] = user["username"]
        current["pins"] = pins[:40]
        stored[user["id"]] = current
        save_json(PROFILES_PATH, stored)
        profile = public_profile(user["id"], user["username"])
        profile["admin"] = id_is_admin(user["id"])
        profile["pins"] = pins[:40]
        return json_response(200, profile)

    if path == "/me/avatar" and method == "POST":
        try:
            data = json.loads(body.decode("utf-8") or "{}")
            image = str(data.get("image") or "")
            raw = base64.b64decode(image.split(",", 1)[-1])
        except Exception:
            return json_response(400, {"error": "Could not read that profile photo"})
        if len(raw) < 32 or len(raw) > 1_200_000 or raw[:2] != b"\xff\xd8":
            return json_response(400, {"error": "Photo must be a JPEG under 1 MB"})
        (AVATARS / f"{user['id']}.jpg").write_bytes(raw)
        profile = public_profile(user["id"], user["username"])
        await broadcast({"type": "presence", "people": presence_list()})
        return json_response(200, profile)

    if path == "/people" and method == "GET":
        return json_response(200, {"people": presence_list()})

    if path == "/friends" and method == "GET":
        return json_response(200, friends_payload(user["id"]))

    if path == "/directory" and method == "GET":
        return json_response(200, {"people": directory_for(user["id"])})

    if path.startswith("/profile/") and method == "GET":
        other_id = path.split("/", 2)[2]
        if not other_id or "/" in other_id or ".." in other_id:
            return json_response(404, {"error": "Profile not found"})
        stored = profiles().get(other_id)
        if not stored or not stored.get("displayName"):
            return json_response(404, {"error": "Profile not found"})
        return json_response(200, decorate_person(other_id, user["id"]))

    if path == "/friends/request" and method == "POST":
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return json_response(400, {"error": "Invalid request"})
        target_id = str(data.get("userId") or "").strip()
        username = str(data.get("username") or "").strip()
        if not target_id and username:
            target_id = find_profile_by_username(username)
        if not target_id or target_id not in profiles() or not profiles()[target_id].get("displayName"):
            return json_response(404, {"error": "No profile found for that username"})
        if target_id == user["id"]:
            return json_response(400, {"error": "You cannot add yourself"})
        current = relation(user["id"], target_id)
        if current == "friends":
            return json_response(409, {"error": "You are already friends"})
        if current == "outgoing":
            return json_response(409, {"error": "Friend request already sent"})
        stored = friends_data()
        if current == "incoming":
            stored["requests"] = [
                request for request in stored["requests"]
                if not (request.get("from") == target_id and request.get("to") == user["id"])
            ]
            stored["pairs"].append(pair_key(user["id"], target_id))
            save_json(FRIENDS_PATH, stored)
            await notify_friend_change(user["id"], target_id)
            return json_response(200, friends_payload(user["id"]))
        stored["requests"].append({
            "id": f"{time.time_ns()}",
            "from": user["id"],
            "to": target_id,
            "at": int(time.time()),
        })
        save_json(FRIENDS_PATH, stored)
        await notify_friend_change(user["id"], target_id)
        return json_response(201, friends_payload(user["id"]))

    if path == "/friends/accept" and method == "POST":
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return json_response(400, {"error": "Invalid request"})
        other_id = str(data.get("userId") or "").strip()
        stored = friends_data()
        match = next((
            request for request in stored["requests"]
            if request.get("from") == other_id and request.get("to") == user["id"]
        ), None)
        if not match:
            return json_response(404, {"error": "No friend request from that person"})
        stored["requests"] = [request for request in stored["requests"] if request is not match]
        if pair_key(user["id"], other_id) not in stored["pairs"]:
            stored["pairs"].append(pair_key(user["id"], other_id))
        save_json(FRIENDS_PATH, stored)
        await notify_friend_change(user["id"], other_id)
        return json_response(200, friends_payload(user["id"]))

    if path == "/friends/decline" and method == "POST":
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return json_response(400, {"error": "Invalid request"})
        other_id = str(data.get("userId") or "").strip()
        stored = friends_data()
        before = len(stored["requests"])
        stored["requests"] = [
            request for request in stored["requests"]
            if not (
                (request.get("from") == other_id and request.get("to") == user["id"])
                or (request.get("from") == user["id"] and request.get("to") == other_id)
            )
        ]
        if len(stored["requests"]) == before:
            return json_response(404, {"error": "No friend request to cancel"})
        save_json(FRIENDS_PATH, stored)
        await notify_friend_change(user["id"], other_id)
        return json_response(200, friends_payload(user["id"]))

    if path == "/friends/remove" and method == "POST":
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return json_response(400, {"error": "Invalid request"})
        other_id = str(data.get("userId") or "").strip()
        stored = friends_data()
        key = pair_key(user["id"], other_id)
        if key not in stored["pairs"]:
            return json_response(404, {"error": "You are not friends with that person"})
        stored["pairs"] = [pair for pair in stored["pairs"] if pair != key]
        save_json(FRIENDS_PATH, stored)
        await notify_friend_change(user["id"], other_id)
        return json_response(200, friends_payload(user["id"]))

    if path == "/messages" and method == "GET":
        return json_response(200, {"messages": messages()[-80:]})

    if path == "/rooms" and method == "GET":
        return json_response(200, {"rooms": room_list(user["id"])})

    info_match = re.fullmatch(r"/rooms/([A-Za-z0-9]+)/library-info", path)
    if info_match and method == "GET":
        room = rooms.get(info_match.group(1))
        if not room or user["id"] not in room["members"]:
            return json_response(403, {"error": "Join the room first"})
        source = room.get("source") or {}
        if source.get("kind") != "library" or not source.get("itemId"):
            return json_response(404, {"error": "This room has no library video"})
        try:
            token = await asyncio.to_thread(cached_admin_token)
            status, item = await asyncio.to_thread(jellyfin, f"/Items/{source['itemId']}?Fields=MediaStreams,MediaSources", "GET", None, token)
        except Exception:
            return json_response(502, {"error": "Could not open that video."})
        if status != 200 or not item:
            return json_response(404, {"error": "Could not open that video."})
        streams = item.get("MediaStreams") or []
        video = next((entry for entry in streams if entry.get("Type") == "Video"), {})
        source_id = ((item.get("MediaSources") or [{}])[0] or {}).get("Id") or source["itemId"]
        return json_response(200, {
            "itemId": source["itemId"],
            "sourceId": source_id,
            "height": int(video.get("Height") or item.get("Height") or 0),
            "duration": (item.get("RunTimeTicks") or 0) / 10_000_000,
            "subtitles": [
                {"index": entry.get("Index"), "label": entry.get("DisplayTitle") or entry.get("Language") or "Subtitle",
                 "preferred": bool(entry.get("IsDefault") or entry.get("IsForced"))}
                for entry in streams if entry.get("Type") == "Subtitle"
            ],
        })

    if path == "/rooms" and method == "POST":
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return json_response(400, {"error": "Invalid request"})
        name = str(data.get("name") or "").strip()[:40]
        link = str(data.get("url") or "").strip()
        if len(name) < 2:
            return json_response(400, {"error": "Room name must be at least 2 characters"})
        schedule = None
        if data.get("startAt") is not None:
            try:
                schedule, _ = parse_schedule(data)
            except ValueError as error:
                return json_response(400, {"error": str(error)})
        source = None
        if link:
            try:
                source = await asyncio.to_thread(probe_link, link)
            except ValueError as error:
                return json_response(400, {"error": str(error)})
            except Exception:
                return json_response(400, {"error": "Could not open that video link."})
        room_id = f"{time.time_ns():x}"
        private = bool(data.get("private"))
        try:
            allowed = parse_allowed(data, user["id"]) if private else []
        except ValueError as error:
            return json_response(400, {"error": str(error)})
        room = {
            "id": room_id,
            "name": name,
            "hostId": user["id"],
            "members": [user["id"]],
            "source": source,
            "sourceVersion": 1 if source else 0,
            "playbackVersion": 0,
            "playback": {"paused": True, "position": 0, "at": time.time(), "by": user["id"]},
            "messages": [],
            "private": private,
            "allowed": allowed,
        }
        get_library().create_room(room)
        get_library().save_access(room)
        if schedule:
            apply_schedule(room, schedule, True)
        current = user_room(user["id"])
        left = leave_room(user["id"], current["id"]) if current else None
        rooms[room_id] = room
        set_client_room(user["id"], room_id, (source or {}).get("title") or name)
        if left:
            await broadcast_room(left, {"type": "room", "room": room_state(left)})
        await publish_rooms()
        return json_response(201, {"room": room_state(room)})

    room_match = re.fullmatch(r"/rooms/([A-Za-z0-9]+)/(join|leave|source|close|permissions|schedule|access|guest)", path)
    if room_match and method == "POST":
        room = rooms.get(room_match.group(1))
        action = room_match.group(2)
        if not room:
            return json_response(404, {"error": "That room is gone"})
        if action == "guest":
            if not room_controls(room, user["id"]):
                return json_response(403, {"error": "Only the host can accept a guest."})
            try:
                data = json.loads(body.decode("utf-8") or "{}")
            except (json.JSONDecodeError, UnicodeDecodeError):
                return json_response(400, {"error": "Invalid request"})
            if not isinstance(data, dict) or not isinstance(data.get("accept"), bool):
                return json_response(400, {"error": "Accept or decline this request."})
            record = guest_record(str(data.get("userId") or ""))
            if not record or record.get("roomId") != room["id"] or record.get("status") != "pending":
                return json_response(404, {"error": "That request is gone."})
            record["status"] = "accepted" if data["accept"] else "denied"
            await broadcast_room(room, {"type": "room", "room": room_state(room)})
            return json_response(200, {"room": room_state(room)})
        if action == "join":
            if user.get("guest"):
                if user.get("roomId") != room["id"]:
                    return json_response(403, {"error": "This guest link is for another room."})
                if user.get("status") == "denied":
                    return json_response(403, {"error": "The host declined this request."})
                if user.get("status") != "accepted":
                    return json_response(403, {"error": "Waiting for the host to accept you."})
            elif not can_see_room(room, user["id"]):
                return json_response(403, {"error": "This room is private"})
            cancel_leave(user["id"])
            current = user_room(user["id"])
            left = None
            if current and current["id"] != room["id"]:
                left = leave_room(user["id"], current["id"])
            source = room.get("source") or {}
            if source.get("kind") == "upload" and (
                uploads is None or not uploads.asset_source(room, source["uploadId"])
            ):
                set_room_source(room, None, room["hostId"])
            if user["id"] not in room["members"]:
                room["members"].append(user["id"])
                change_membership_version(room, user["id"])
                if library is not None:
                    with library.tx():
                        library.save_room(room, bump=False)
            title = (room.get("source") or {}).get("title") or room["name"]
            set_client_room(user["id"], room["id"], title)
            if left:
                await broadcast_room(left, {"type": "room", "room": room_state(left)})
            await broadcast_room(room, {"type": "room", "room": room_state(room)})
            await publish_rooms()
            return json_response(200, {"room": room_state(room)})
        if action == "schedule":
            try:
                data = json.loads(body.decode("utf-8") or "{}")
            except (json.JSONDecodeError, UnicodeDecodeError):
                return json_response(400, {"error": "Invalid request"})
            return await update_schedule(room, user["id"], data)
        if action == "access":
            if not room_controls(room, user["id"]):
                return json_response(403, {"error": "Only the creator can change who can join"})
            try:
                data = json.loads(body.decode("utf-8") or "{}")
                private = bool(data.get("private"))
                allowed = parse_allowed(data, room["hostId"]) if private else []
            except (json.JSONDecodeError, UnicodeDecodeError):
                return json_response(400, {"error": "Invalid request"})
            except ValueError as error:
                return json_response(400, {"error": str(error)})
            room["private"] = private
            room["allowed"] = allowed
            get_library().save_access(room)
            if private:
                allowed_ids = set(allowed)
                for member in list(room["members"]):
                    if member in allowed_ids:
                        continue
                    leave_room(member, room["id"])
                    await send_to_user(member, {"type": "room-closed", "roomId": room["id"], "reason": "access"})
            await broadcast_room(room, {"type": "room", "room": room_state(room)})
            await publish_rooms()
            return json_response(200, {"room": room_state(room)})
        if action == "close":
            if not room_controls(room, user["id"]):
                return json_response(403, {"error": "Only the creator can delete this room"})
            members = list(room["members"])
            if library is not None:
                library.room_closed(room, explicit=True)
            rooms.pop(room["id"], None)
            if uploads is not None:
                uploads.room_closed(room["id"])
            for member in members:
                set_client_room(member, "", "")
            await broadcast({"type": "room-closed", "roomId": room["id"]})
            await publish_rooms()
            return json_response(200, {"ok": True})
        if user["id"] not in room["members"]:
            return json_response(403, {"error": "Join the room first"})
        if action == "leave":
            left = leave_room(user["id"], room["id"])
            if left:
                await broadcast_room(left, {"type": "room", "room": room_state(left)})
            await publish_rooms()
            return json_response(200, {"ok": True})
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return json_response(400, {"error": "Invalid request"})
        if not isinstance(data, dict):
            return json_response(400, {"error": "Invalid request"})
        if action == "permissions":
            return await update_permissions(room, user["id"], data)
        if not room_allows(room, user["id"], "media"):
            return json_response(403, {"error": "The host has restricted media changes."})
        link = str(data.get("url") or "").strip()
        item_id = str(data.get("itemId") or "").strip()
        title = str(data.get("title") or "").strip()[:80]
        upload_id = str(data.get("uploadId") or "").strip()
        membership = room.get("_membershipVersions", {}).get(user["id"], 0)

        if not link and not (item_id and title) and not upload_id:
            return json_response(400, {"error": "Paste a direct video link."})

        if not link and not (item_id and title) and upload_id:
            source = uploads.asset_source(room, upload_id) if uploads is not None else None
            if source is None:
                return json_response(404, {"error": "That uploaded video is no longer available."})

        request_seq = room.get("_sourceRequest", 0) + 1
        room["_sourceRequest"] = request_seq
        if link:
            try:
                source = await asyncio.to_thread(probe_link, link)
            except ValueError as error:
                return json_response(400, {"error": str(error)})
            except Exception:
                return json_response(400, {"error": "Could not open that video link."})
        elif item_id and title:
            source = {"kind": "library", "itemId": item_id, "title": title, "playback": "file"}

        if rooms.get(room["id"]) is not room:
            return json_response(404, {"error": "That room is gone"})
        if (
            not room_allows(room, user["id"], "media")
            or room.get("_membershipVersions", {}).get(user["id"], 0) != membership
        ):
            return json_response(403, {"error": "Join the room first"})
        if room.get("_sourceRequest", 0) != request_seq:
            return json_response(409, {
                "error": "Another video was selected while this link was loading.",
                "room": room_state(room),
            })
        if uploads is not None:
            uploads.source_changed(room, source)
        set_room_source(room, source, user["id"])
        for member in room["members"]:
            set_client_room(member, room["id"], source["title"])
        await broadcast_room(room, {"type": "room", "room": room_state(room)})
        await publish_rooms()
        return json_response(200, {"room": room_state(room)})

    return json_response(404, {"error": "Not found"})


def open_upstream(url, range_header=None, timeout=20):
    headers = {"User-Agent": "WatchRoom/1.0"}
    if range_header:
        headers["Range"] = range_header
    request = urllib.request.Request(url, headers=headers)
    return urllib.request.urlopen(request, timeout=timeout)


def rewrite_playlist(text, base_url, room_id, token):
    base_host = urllib.parse.urlparse(base_url).hostname
    lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            absolute = urllib.parse.urljoin(base_url, stripped)
            if urllib.parse.urlparse(absolute).hostname != base_host:
                continue
            lines.append(stream_path(room_id, token, absolute))
            continue
        if "URI=" in line:
            def replace(match):
                absolute = urllib.parse.urljoin(base_url, match.group(1))
                if urllib.parse.urlparse(absolute).hostname != base_host:
                    return match.group(0)
                return f'URI="{stream_path(room_id, token, absolute)}"'
            line = URI_ATTR.sub(replace, line)
        lines.append(line)
    return "\n".join(lines) + "\n"


def ffmpeg_command():
    found = shutil.which("ffmpeg")
    if found:
        return [found]
    if shutil.which("docker") and Path("/usr/lib/jellyfin-ffmpeg/ffmpeg").exists():
        return ["/usr/lib/jellyfin-ffmpeg/ffmpeg"]
    if shutil.which("docker"):
        return ["docker", "exec", "-i", "watch-jellyfin", "/usr/lib/jellyfin-ffmpeg/ffmpeg"]
    return None


async def stop_container_transcode(command, marker):
    # docker exec dying does not stop ffmpeg inside the Jellyfin container.
    if not command or command[0] != "docker" or not marker:
        return
    killer = await asyncio.create_subprocess_exec(
        "docker", "exec", "watch-jellyfin", "sh", "-c",
        "self=$$; for p in /proc/[0-9]*; do "
        "pid=${p#/proc/}; [ \"$pid\" = \"$self\" ] && continue; "
        "cmd=$(tr '\\0' ' ' < \"$p/cmdline\" 2>/dev/null) || continue; "
        "case \"$cmd\" in *\"$1\"*) kill -9 \"$pid\" ;; esac; "
        "done",
        "stop-transcode", marker,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    await killer.wait()


async def end_transcode(proc, command, marker):
    if proc is not None:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        # asyncio's wait() never returns while unread stdout is buffered.
        proc._transport.close()
        try:
            await asyncio.wait_for(proc.wait(), 5)
        except asyncio.TimeoutError:
            pass
    await stop_container_transcode(command, marker)


def safe_ffmpeg_error(raw):
    text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw or "")
    text = re.sub(r"https?://\S+", "<url>", text)
    return " ".join(text.split())[:240]


async def start_transcode(args, command, marker):
    last_error = ""
    for _attempt in range(2):
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        errors = []

        async def drain(process=proc, bucket=errors):
            try:
                while True:
                    chunk = await process.stderr.read(4096)
                    if not chunk:
                        break
                    bucket.append(chunk)
                    if sum(len(part) for part in bucket) > 8000:
                        del bucket[:-2]
            except (ConnectionError, asyncio.CancelledError):
                pass

        reader = asyncio.create_task(drain())
        try:
            first = await asyncio.wait_for(proc.stdout.read(64 * 1024), 25)
        except asyncio.TimeoutError:
            first = b""
        if first:
            proc._watch_errors = errors
            proc._watch_stderr = reader
            return first, proc, ""
        await end_transcode(proc, command, marker)
        reader.cancel()
        last_error = safe_ffmpeg_error(b"".join(errors))
    return b"", None, last_error


class UpstreamProxy(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def do_HEAD(self):
        self.serve_upstream(False)

    def do_GET(self):
        self.serve_upstream(True)

    def serve_upstream(self, send_body):
        if self.path != self.server.watch_path:
            self.send_error(404)
            return
        source = self.server.watch_url
        try:
            upstream = open_upstream(source, self.headers.get("Range"), timeout=60)
            final = upstream.geturl()
            parse_public_url(final)
            if urllib.parse.urlparse(final).hostname != urllib.parse.urlparse(source).hostname:
                raise ValueError("redirect")
        except Exception:
            self.send_error(502)
            return
        status = getattr(upstream, "status", 200) or 200
        self.send_response(status)
        for key in ("Content-Type", "Content-Length", "Content-Range"):
            value = upstream.headers.get(key)
            if value:
                self.send_header(key, value)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Connection", "close")
        self.end_headers()
        if send_body:
            try:
                while True:
                    chunk = upstream.read(64 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
                pass
        upstream.close()


async def ffmpeg_listen_host(command):
    if not command or command[0] != "docker":
        return "127.0.0.1"
    proc = await asyncio.create_subprocess_exec(
        "docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.Gateway}}{{end}}", command[3],
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    out, _ = await proc.communicate()
    return out.decode().strip()


def start_upstream_proxy(url, listen_host):
    server = ThreadingHTTPServer((listen_host, 0), UpstreamProxy)
    server.daemon_threads = True
    server.watch_url = url
    server.watch_path = "/" + secrets.token_hex(16)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    return server, f"http://{host}:{port}{server.watch_path}"


def stop_upstream_proxy(server):
    if not server:
        return
    server.shutdown()
    server.server_close()


class LocalFileProxy(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def do_HEAD(self):
        self.serve_file(False)

    def do_GET(self):
        self.serve_file(True)

    def serve_file(self, send_body):
        if self.path != self.server.watch_path:
            self.send_error(404)
            return
        path = self.server.watch_file
        try:
            info = path.stat()
            if path.is_symlink() or not path.is_file():
                raise OSError("missing")
            selected = local_media.parse_range(self.headers.get("Range"), info.st_size)
        except local_media.MediaError:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{info.st_size}")
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            return
        except OSError:
            self.send_error(404)
            return
        start, end = selected if selected else (0, info.st_size - 1)
        self.send_response(206 if selected else 200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        if selected:
            self.send_header("Content-Range", f"bytes {start}-{end}/{info.st_size}")
        self.send_header("Connection", "close")
        self.end_headers()
        if not send_body:
            return
        try:
            with path.open("rb") as source:
                source.seek(start)
                remaining = end - start + 1
                while remaining:
                    chunk = source.read(min(64 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            pass


def start_local_file_proxy(path, listen_host):
    server = ThreadingHTTPServer((listen_host, 0), LocalFileProxy)
    server.daemon_threads = True
    server.watch_file = Path(path)
    server.watch_path = "/" + secrets.token_hex(16)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    return server, f"http://{host}:{port}{server.watch_path}"


def parse_start(start_text):
    try:
        return max(0.0, float(start_text or 0))
    except ValueError:
        return 0.0


async def emit_transcode(writer, command, input_url, input_args, quality, start, proxy=None):
    height, bitrate = LINK_QUALITIES[quality]
    marker = "watchtx" + secrets.token_hex(8)
    proc = None
    args = command + [
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        *input_args,
        "-ss",
        f"{start:.3f}",
        "-i",
        input_url,
        "-flush_packets",
        "1",
        "-metadata",
        f"comment={marker}",
        "-vf",
        f"scale=-2:'min({height},ih)'",
        "-c:v",
        "libx264",
        "-threads",
        "4",
        "-preset",
        "ultrafast",
        "-tune",
        "zerolatency",
        "-pix_fmt",
        "yuv420p",
        "-crf",
        "23",
        "-maxrate",
        bitrate,
        "-bufsize",
        bitrate,
        "-c:a",
        "aac",
        "-ac",
        "2",
        "-b:a",
        "128k",
        "-movflags",
        "frag_keyframe+empty_moov+default_base_moof",
        "-f",
        "mp4",
        "pipe:1",
    ]
    try:
        first, proc, detail = await start_transcode(args, command, marker)
        if not first:
            print("Transcode produced no video:", detail or "no ffmpeg output", flush=True)
            writer.write(json_response(502, {"error": "Could not convert this video."}))
            try:
                await writer.drain()
            except (ConnectionError, ConnectionResetError, asyncio.CancelledError):
                pass
            return
        writer.write(
            (
                "HTTP/1.1 200 OK\r\n"
                "Content-Type: video/mp4\r\n"
                "Cache-Control: no-cache\r\n"
                "Access-Control-Allow-Origin: *\r\n"
                "Connection: close\r\n\r\n"
            ).encode("utf-8")
        )
        writer.write(first)
        try:
            await writer.drain()
            while True:
                chunk = await proc.stdout.read(64 * 1024)
                if not chunk:
                    break
                writer.write(chunk)
                await writer.drain()
        except (ConnectionError, ConnectionResetError, asyncio.CancelledError):
            pass
        except RuntimeError as error:
            # A dropped phone can close the socket while drain is already waiting.
            if "already awaited" not in str(error):
                raise
    finally:
        try:
            if proc is not None:
                await end_transcode(proc, command, marker)
                proc._watch_stderr.cancel()
        finally:
            await asyncio.to_thread(stop_upstream_proxy, proxy)


async def stream_file_transcode(writer, path, quality, start_text):
    command = ffmpeg_command()
    if not command:
        writer.write(json_response(503, {"error": "Quality switching is not available on this server."}))
        await writer.drain()
        return
    source = Path(path)
    if source.is_symlink() or not source.is_file():
        writer.write(json_response(404, {"error": "Media not found"}))
        await writer.drain()
        return
    start = parse_start(start_text)
    proxy = None
    input_args = []
    input_url = str(source)
    # Jellyfin's converter cannot see upload files on this host, so hand it a local URL.
    if command[0] == "docker":
        listen = await ffmpeg_listen_host(command)
        if not listen:
            writer.write(json_response(503, {"error": "Quality switching is not available on this server."}))
            await writer.drain()
            return
        try:
            proxy, input_url = await asyncio.to_thread(start_local_file_proxy, source, listen)
        except OSError:
            writer.write(json_response(503, {"error": "Quality switching is not available on this server."}))
            await writer.drain()
            return
        input_args = [
            "-reconnect", "1",
            "-reconnect_on_network_error", "1",
            "-reconnect_delay_max", "2",
            "-rw_timeout", "15000000",
        ]
    await emit_transcode(writer, command, input_url, input_args, quality, start, proxy)


async def handle_room_quality(writer, method, path, headers, query):
    match = re.fullmatch(r"/rooms/([A-Za-z0-9]+)/quality", path)
    if not match or method not in ("GET", "HEAD"):
        writer.write(json_response(404, {"error": "Not found"}))
        await writer.drain()
        return
    token = bearer(headers) or query_value(query, "token")
    user = await asyncio.to_thread(user_from_token, token)
    room = rooms.get(match.group(1))
    if not user or not room or user["id"] not in room["members"]:
        writer.write(json_response(401, {"error": "Join the room first"}))
        await writer.drain()
        return
    source = room.get("source") or {}
    if source.get("kind") not in ("upload", "downloaded"):
        writer.write(json_response(404, {"error": "This room is not playing a local video."}))
        await writer.drain()
        return
    if source.get("kind") == "downloaded":
        getter = globals().get("get_downloaded_media")
        media = getter() if getter else None
        if not media or not (media.can_view(user) or user.get("guest")):
            writer.write(json_response(403, {"error": "You do not have permission to access downloaded media."}))
            await writer.drain()
            return
    quality = query_value(query, "quality")
    if quality not in LINK_QUALITIES:
        writer.write(json_response(400, {"error": "Unknown quality"}))
        await writer.drain()
        return
    source_path = poster_source_path(room)
    if source_path is None:
        writer.write(json_response(404, {"error": "Media not found"}))
        await writer.drain()
        return
    if method == "HEAD":
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: video/mp4\r\nCache-Control: no-cache\r\n"
            b"Access-Control-Allow-Origin: *\r\nConnection: close\r\n\r\n"
        )
        await writer.drain()
        return
    await stream_file_transcode(writer, source_path, quality, query_value(query, "start"))


async def stream_transcode(writer, url, quality, start_text):
    command = ffmpeg_command()
    if not command:
        writer.write(json_response(503, {"error": "Quality switching is not available on this server."}))
        await writer.drain()
        return
    start = parse_start(start_text)
    try:
        upstream = await asyncio.to_thread(open_upstream, url, "bytes=0-0")
        final = upstream.geturl()
        upstream.close()
        await asyncio.to_thread(parse_public_url, final)
    except Exception:
        writer.write(json_response(502, {"error": "Could not open that video link."}))
        await writer.drain()
        return
    input_args = []
    input_url = final
    proxy = None
    if final.startswith("http://") or final.startswith("https://"):
        # The converter runs beside Jellyfin and has to fetch the file itself.
        # Serve that file from this host, which already reads the link with ranges.
        listen = await ffmpeg_listen_host(command)
        if listen:
            try:
                proxy, input_url = await asyncio.to_thread(start_upstream_proxy, final, listen)
            except OSError:
                proxy = None
                input_url = final
        # A remote seek can stall before the first frame. Reconnect instead of
        # sitting silent until the player gives up.
        input_args = [
            "-reconnect", "1",
            "-reconnect_on_network_error", "1",
            "-reconnect_delay_max", "2",
            "-rw_timeout", "15000000",
        ]
    await emit_transcode(writer, command, input_url, input_args, quality, start, proxy)


def stream_path(room_id, token, target=None):
    path = f"/social/rooms/{room_id}/stream?token={urllib.parse.quote(token)}"
    if target:
        path += "&u=" + urllib.parse.quote(target, safe="")
    return path


def open_jellyfin_media(path, range_header=None):
    token = cached_admin_token()
    joiner = "&" if "?" in path else "?"
    url = f"{JELLYFIN}{path}{joiner}api_key={urllib.parse.quote(token)}"
    request = urllib.request.Request(url, headers={"Range": range_header} if range_header else {})
    try:
        return urllib.request.urlopen(request, timeout=30)
    except urllib.error.HTTPError as error:
        return error


async def handle_library_media(writer, method, match, headers, query):
    if method not in ("GET", "HEAD"):
        writer.write(json_response(405, {"error": "Method not allowed"}))
        await writer.drain()
        return
    token = bearer(headers) or query_value(query, "token")
    user = await asyncio.to_thread(user_from_token, token)
    room = rooms.get(match.group(1))
    source = (room or {}).get("source") or {}
    if not user or not room or user["id"] not in room["members"] or source.get("kind") != "library" or not source.get("itemId"):
        writer.write(json_response(401, {"error": "Join the room first"}))
        await writer.drain()
        return
    item_id = source["itemId"]
    kind = match.group(2)
    if kind.startswith("subtitles/"):
        index = kind.split("/", 1)[1]
        try:
            admin = await asyncio.to_thread(cached_admin_token)
            status, item = await asyncio.to_thread(
                jellyfin, f"/Items/{item_id}?Fields=MediaSources", "GET", None, admin
            )
        except Exception:
            writer.write(json_response(502, {"error": "Could not open that subtitle."}))
            await writer.drain()
            return
        source_id = ((item or {}).get("MediaSources") or [{}])[0].get("Id") or item_id
        upstream_path = f"/Videos/{item_id}/{source_id}/Subtitles/{index}/Stream.vtt"
    else:
        quality = query_value(query, "quality") or "original"
        if quality == "original":
            upstream_path = f"/Videos/{item_id}/stream.mp4?Static=true"
        elif quality in ("1080", "720", "480", "360"):
            bitrate = {"1080": 4000000, "720": 2500000, "480": 1200000, "360": 700000}[quality]
            height = int(quality)
            width = {1080: 1920, 720: 1280, 480: 854, 360: 640}[height]
            start = int(float(query_value(query, "start") or 0) * 10_000_000)
            upstream_path = (
                f"/Videos/{item_id}/stream.mp4?Static=false&VideoCodec=h264&AudioCodec=aac"
                f"&VideoBitrate={bitrate}&AudioBitrate=128000&MaxStreamingBitrate={bitrate}"
                f"&MaxWidth={width}&MaxHeight={height}&StartTimeTicks={start}&MediaSourceId={item_id}"
            )
        else:
            writer.write(json_response(400, {"error": "Unknown quality"}))
            await writer.drain()
            return
    try:
        upstream = await asyncio.to_thread(open_jellyfin_media, upstream_path, headers.get("range"))
    except Exception:
        writer.write(json_response(502, {"error": "Could not open that video."}))
        await writer.drain()
        return
    status = getattr(upstream, "status", None) or getattr(upstream, "code", 502)
    if status not in (200, 206):
        writer.write(json_response(502, {"error": "Could not open that video."}))
        await writer.drain()
        upstream.close()
        return
    reason = "Partial Content" if status == 206 else "OK"
    parts = [
        f"HTTP/1.1 {status} {reason}",
        f"Content-Type: {upstream.headers.get('Content-Type') or 'application/octet-stream'}",
        "Accept-Ranges: bytes",
        "Cache-Control: no-cache",
        "Access-Control-Allow-Origin: *",
        "Connection: close",
    ]
    if upstream.headers.get("Content-Length"):
        parts.append(f"Content-Length: {upstream.headers.get('Content-Length')}")
    if upstream.headers.get("Content-Range"):
        parts.append(f"Content-Range: {upstream.headers.get('Content-Range')}")
    writer.write(("\r\n".join(parts) + "\r\n\r\n").encode("utf-8"))
    try:
        await writer.drain()
        if method == "GET":
            while True:
                chunk = await asyncio.to_thread(upstream.read, 64 * 1024)
                if not chunk:
                    break
                writer.write(chunk)
                await writer.drain()
    finally:
        upstream.close()


async def handle_stream(writer, method, path, headers, query):
    match = re.fullmatch(r"/rooms/([A-Za-z0-9]+)/stream", path)
    if not match or method not in ("GET", "HEAD"):
        writer.write(json_response(404, {"error": "Not found"}))
        await writer.drain()
        return
    token = bearer(headers) or query_value(query, "token")
    user = await asyncio.to_thread(user_from_token, token)
    room = rooms.get(match.group(1))
    if not user or not room or user["id"] not in room["members"]:
        writer.write(json_response(401, {"error": "Join the room first"}))
        await writer.drain()
        return
    source = room.get("source") or {}
    if source.get("kind") != "link" or not source.get("url"):
        writer.write(json_response(404, {"error": "This room has no video link"}))
        await writer.drain()
        return
    target = query_value(query, "u") or source["url"]
    try:
        parsed = await asyncio.to_thread(parse_public_url, target)
        source_host = urllib.parse.urlparse(source["url"]).hostname
        if parsed.hostname != source_host:
            raise ValueError("That link is not part of this room.")
    except ValueError as error:
        writer.write(json_response(400, {"error": str(error)}))
        await writer.drain()
        return

    kind = media_kind(target)
    quality = query_value(query, "quality")
    if (
        method == "GET"
        and quality in LINK_QUALITIES
        and kind != "hls"
        and not query_value(query, "u")
    ):
        await stream_transcode(writer, target, quality, query_value(query, "start"))
        return
    if kind == "hls" and not query_value(query, "segment"):
        try:
            upstream = await asyncio.to_thread(open_upstream, target)
            raw = await asyncio.to_thread(upstream.read, 2_000_000)
            final = upstream.geturl()
            parse_public_url(final)
            upstream.close()
        except Exception:
            writer.write(json_response(502, {"error": "Could not open that video link."}))
            await writer.drain()
            return
        body = rewrite_playlist(raw.decode("utf-8", "replace"), final, room["id"], token).encode("utf-8")
        header = (
            "HTTP/1.1 200 OK\r\n"
            "Content-Type: application/vnd.apple.mpegurl\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Cache-Control: no-cache\r\n"
            "Access-Control-Allow-Origin: *\r\n"
            "Connection: close\r\n\r\n"
        )
        writer.write(header.encode("utf-8"))
        if method == "GET":
            writer.write(body)
        await writer.drain()
        return

    try:
        upstream = await asyncio.to_thread(open_upstream, target, headers.get("range"))
        final = upstream.geturl()
        await asyncio.to_thread(parse_public_url, final)
    except Exception:
        writer.write(json_response(502, {"error": "Could not open that video link."}))
        await writer.drain()
        return

    status = getattr(upstream, "status", 200) or 200
    reason = "Partial Content" if status == 206 else "OK"
    content_type = upstream.headers.get("Content-Type") or "application/octet-stream"
    parts = [
        f"HTTP/1.1 {status} {reason}",
        f"Content-Type: {content_type}",
        "Accept-Ranges: bytes",
        "Cache-Control: no-cache",
        "Access-Control-Allow-Origin: *",
        "Connection: close",
    ]
    if upstream.headers.get("Content-Length"):
        parts.append(f"Content-Length: {upstream.headers.get('Content-Length')}")
    if upstream.headers.get("Content-Range"):
        parts.append(f"Content-Range: {upstream.headers.get('Content-Range')}")
    writer.write(("\r\n".join(parts) + "\r\n\r\n").encode("utf-8"))
    origin = 0
    end = None
    found = re.fullmatch(r"bytes (\d+)-(\d+)/\S+", (upstream.headers.get("Content-Range") or "").strip())
    if status == 206 and found:
        origin, end = int(found.group(1)), int(found.group(2))
    sent = 0
    retries = 0
    try:
        await writer.drain()
        if method == "GET":
            while True:
                try:
                    chunk = await asyncio.to_thread(upstream.read1, 64 * 1024)
                except (TimeoutError, OSError):
                    # A slow remote read used to abort the whole movie.
                    upstream.close()
                    if retries >= 4 or (status == 206 and not found):
                        break
                    retries += 1
                    nxt = origin + sent
                    if end is not None and nxt > end:
                        break
                    resume = f"bytes={nxt}-" + ("" if end is None else str(end))
                    try:
                        upstream = await asyncio.to_thread(open_upstream, target, resume)
                        if getattr(upstream, "status", 200) != 206:
                            upstream.close()
                            break
                        await asyncio.to_thread(parse_public_url, upstream.geturl())
                    except Exception:
                        break
                    continue
                if not chunk:
                    break
                retries = 0
                sent += len(chunk)
                writer.write(chunk)
                await writer.drain()
    except (ConnectionError, ConnectionResetError, asyncio.CancelledError):
        pass
    except RuntimeError as error:
        if "already awaited" not in str(error):
            raise
    upstream.close()


async def ws_send(writer, text):
    payload = text.encode("utf-8")
    header = bytearray([0x81])
    length = len(payload)
    if length < 126:
        header.append(length)
    elif length < 65536:
        header.append(126)
        header.extend(length.to_bytes(2, "big"))
    else:
        header.append(127)
        header.extend(length.to_bytes(8, "big"))
    writer.write(header + payload)
    await writer.drain()


async def deliver(writer, text):
    # A viewer with a full send buffer must not hold the room clock for everyone else.
    await asyncio.wait_for(ws_send(writer, text), 2)


async def fanout(pairs, text):
    async def one(key, writer):
        try:
            await deliver(writer, text)
            return None
        except Exception:
            try:
                writer.close()
            except Exception:
                pass
            return key
    dead = await asyncio.gather(*(one(key, writer) for key, writer in pairs))
    for key in dead:
        if key:
            clients.pop(key, None)


async def ws_recv(reader):
    header = await reader.readexactly(2)
    opcode = header[0] & 0x0F
    masked = header[1] & 0x80
    length = header[1] & 0x7F
    if length == 126:
        length = int.from_bytes(await reader.readexactly(2), "big")
    elif length == 127:
        length = int.from_bytes(await reader.readexactly(8), "big")
    if length > 200_000:
        raise ConnectionError("frame too large")
    mask = await reader.readexactly(4) if masked else b""
    data = bytearray(await reader.readexactly(length))
    if masked:
        for index in range(length):
            data[index] ^= mask[index % 4]
    if opcode == 0x8:
        return None
    if opcode == 0x9:
        return ("ping", bytes(data))
    if opcode == 0x1:
        return ("text", data.decode("utf-8"))
    return ("other", b"")


async def handle_ws(reader, writer, headers, query):
    token = bearer(headers)
    if not token:
        for part in query.split("&"):
            if part.startswith("token="):
                token = urllib.parse.unquote(part.split("=", 1)[1])
    user = await asyncio.to_thread(user_from_token, token)
    profile = public_profile(user["id"], user["username"]) if user else None
    if not user or not profile["complete"]:
        writer.write(b"HTTP/1.1 401 Unauthorized\r\nConnection: close\r\n\r\n")
        await writer.drain()
        writer.close()
        return

    key = headers.get("sec-websocket-key", "")
    accept = base64.b64encode(hashlib.sha1((key + WS_MAGIC).encode()).digest()).decode()
    writer.write(
        (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
        ).encode()
    )
    await writer.drain()

    cancel_leave(user["id"])
    client_id = secrets.token_hex(16)
    requested_session = query_value(query, "session")
    session_id = secrets.token_hex(16)
    previous = playback_sessions.get(requested_session) if requested_session else None
    if previous and previous["userId"] == user["id"]:
        active = clients.get(previous["connectionId"])
        if active is None:
            session_id = requested_session
    current = user_room(user["id"])
    clients[client_id] = {
        "writer": writer,
        "user": user,
        "sessionId": session_id,
        "watching": "",
        "voice": False,
        "roomId": current["id"] if current else "",
    }
    playback_sessions[session_id] = {
        "userId": user["id"],
        "connectionId": client_id,
        "updated": time.monotonic(),
    }
    touch_last_seen(user["id"])
    await ws_send(writer, json.dumps({
        "type": "hello",
        "sessionId": session_id,
        "connectionId": client_id,
        "you": profile,
        "people": presence_list(),
        "rooms": room_list(user["id"]),
        "friends": friends_payload(user["id"]),
        "room": room_state(current) if current else None,
        "activity": activity_for(user),
    }, ensure_ascii=False))
    await broadcast({"type": "presence", "people": presence_list()}, skip=client_id)

    try:
        while True:
            frame = await ws_recv(reader)
            if frame is None:
                break
            kind, payload = frame
            if kind == "ping":
                writer.write(bytes([0x8A, len(payload)]) + payload)
                await writer.drain()
                continue
            if kind != "text":
                continue
            try:
                data = json.loads(payload)
            except json.JSONDecodeError:
                continue
            if not isinstance(data, dict):
                continue
            kind = data.get("type")
            room = user_room(user["id"])
            if kind in ("playback", "chat", "react", "voice", "signal"):
                if not room or data.get("roomId", room["id"]) != room["id"]:
                    continue
                action = "voice" if kind == "signal" else "chat" if kind == "react" else kind
                if not room_allows(room, user["id"], action):
                    await ws_send(writer, json.dumps({"type": "permission-denied", "roomId": room["id"],
                                                     "action": action}))
                    continue
            if kind == "chat":
                text = str(data.get("text") or "").strip()[:400]
                if not text:
                    continue
                profile = public_profile(user["id"], user["username"])
                message = {
                    "id": f"{time.time_ns()}",
                    "userId": user["id"],
                    "name": profile["displayName"] or user["username"],
                    "emojis": profile.get("emojis") or [],
                    "avatar": profile["avatar"],
                    "text": text,
                    "at": int(time.time()),
                }
                reply_id = str(data.get("replyTo") or "")
                original = next((item for item in room["messages"] if str(item.get("id")) == reply_id), None) if reply_id else None
                if original:
                    message["reply"] = {
                        "id": str(original["id"]),
                        "name": str(original.get("name") or "")[:40],
                        "text": str(original.get("text") or "")[:140],
                    }
                if library is not None:
                    library.save_message(room["id"], message)
                room["messages"].append(message)
                room["messages"] = room["messages"][-80:]
                await broadcast_room(room, {"type": "chat", "roomId": room["id"], "message": message})
            elif kind == "burst":
                emoji = str(data.get("emoji") or "")
                if not room or data.get("roomId", room["id"]) != room["id"] or user["id"] not in room["members"]:
                    continue
                if emoji not in CHAT_REACTIONS:
                    continue
                now = time.monotonic()
                if now - clients[client_id].get("burstAt", 0) < 0.35:
                    continue
                clients[client_id]["burstAt"] = now
                await broadcast_room(room, {"type": "burst", "roomId": room["id"], "userId": user["id"], "emoji": emoji})
            elif kind == "react":
                emoji = str(data.get("emoji") or "")
                message_id = str(data.get("messageId") or "")
                if emoji not in CHAT_REACTIONS or not message_id:
                    continue
                message = next((item for item in room["messages"] if str(item.get("id")) == message_id), None)
                if not message:
                    continue
                reactions = message.setdefault("reactions", {})
                people = [uid for uid in reactions.get(emoji, []) if uid != user["id"]]
                if user["id"] not in reactions.get(emoji, []):
                    people.append(user["id"])
                if people:
                    reactions[emoji] = people
                else:
                    reactions.pop(emoji, None)
                if library is not None:
                    library.update_message(room["id"], message)
                await broadcast_room(room, {"type": "reaction", "roomId": room["id"], "messageId": message_id, "reactions": reactions})
            elif kind == "duration":
                duration = data.get("duration")
                if (room and library is not None and room.get("schedule")
                        and (room_allows(room, user["id"], "playback") or room_allows(room, user["id"], "media"))
                        and data.get("roomId") == room["id"]
                        and data.get("sourceVersion") == room.get("sourceVersion", 0)
                        and isinstance(duration, (int, float)) and not isinstance(duration, bool)
                        and math.isfinite(duration)):
                    library.remember_duration(room, float(duration))
            elif kind == "watch":
                clients[client_id]["watching"] = str(data.get("title") or "")[:80]
                await broadcast({"type": "presence", "people": presence_list()})
            elif kind == "progress":
                if not room or data.get("roomId", room["id"]) != room["id"]:
                    continue
                try:
                    position = float(data.get("position") or 0)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(position):
                    continue
                room.setdefault("_views", {})[user["id"]] = {
                    "position": max(0.0, position),
                    "paused": bool(data.get("paused")),
                    "at": time.time(),
                }
                await publish_views(room)
            elif kind == "playback":
                if "sourceVersion" in data and data.get("sourceVersion") != room.get("sourceVersion", 0):
                    continue
                try:
                    position = float(data.get("position") or 0)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(position):
                    continue
                position = max(0, position)
                was_paused = room["playback"]["paused"]
                room["playbackVersion"] = room.get("playbackVersion", 0) + 1
                room["playback"] = {
                    "paused": bool(data.get("paused")),
                    "position": position,
                    "at": time.time(),
                    "by": user["id"],
                    "sessionId": session_id,
                    "connectionId": client_id,
                    "action": "seek" if data.get("action") == "seek" else "playback",
                    "clientSeq": data.get("clientSeq") if isinstance(data.get("clientSeq"), int) else None,
                }
                if library is not None:
                    library.save_playback(room)
                await broadcast_room(room, {
                    "type": "playback",
                    "roomId": room["id"],
                    "sourceVersion": room.get("sourceVersion", 0),
                    "playback": {
                        **room["playback"],
                        "sourceVersion": room.get("sourceVersion", 0),
                        "version": room["playbackVersion"],
                    },
                })
                if was_paused != room["playback"]["paused"] or room["playback"]["action"] == "seek":
                    await publish_rooms()
            elif kind == "voice":
                clients[client_id]["voice"] = bool(data.get("joined"))
                await broadcast({
                    "type": "voice",
                    "userId": user["id"],
                    "roomId": room["id"] if room else "",
                    "joined": bool(data.get("joined")),
                    "people": presence_list(),
                })
            elif kind == "signal":
                target = str(data.get("to") or "")
                if not clients[client_id]["voice"] or not room_allows(room, target, "voice"):
                    continue
                packet = {"type": "signal", "roomId": room["id"], "from": user["id"], "data": data.get("data")}
                for other_id, other in list(clients.items()):
                    if other["user"]["id"] == target and other["voice"] and other.get("roomId") == room["id"]:
                        try:
                            await ws_send(other["writer"], json.dumps(packet, ensure_ascii=False))
                        except Exception:
                            clients.pop(other_id, None)
    except (asyncio.IncompleteReadError, ConnectionError, ConnectionResetError):
        pass
    finally:
        clients.pop(client_id, None)
        now = time.monotonic()
        saved_session = playback_sessions.get(session_id)
        if saved_session and saved_session["connectionId"] == client_id:
            saved_session["updated"] = now
        for saved_id, saved in list(playback_sessions.items()):
            if saved["connectionId"] not in clients and now - saved["updated"] > 300:
                playback_sessions.pop(saved_id, None)
        if not any(client["user"]["id"] == user["id"] for client in clients.values()):
            touch_last_seen(user["id"])
            pending_leaves[user["id"]] = asyncio.create_task(delayed_leave(user["id"]))
        await broadcast({"type": "presence", "people": presence_list()})
        try:
            writer.close()
        except Exception:
            pass


async def handle(reader, writer):
    try:
        header_bytes = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=15)
    except Exception:
        writer.close()
        return
    lines = header_bytes.decode("iso-8859-1").split("\r\n")
    try:
        method, target, _ = lines[0].split(" ", 2)
    except ValueError:
        writer.close()
        return
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            key, value = line.split(":", 1)
            headers[key.strip().lower()] = value.strip()
    path, _, query = target.partition("?")
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    if local_media.matches(path):
        try:
            await get_uploads().handle(reader, writer, method, path, headers, query, header_bytes)
        finally:
            writer.close()
        return

    length = int(headers.get("content-length") or 0)
    if length > MAX_BODY:
        writer.write(json_response(400, {"error": "Request is too large"}))
        await writer.drain()
        writer.close()
        return
    body = await reader.readexactly(length) if length else b""

    if headers.get("upgrade", "").lower() == "websocket" and path == "/ws":
        await handle_ws(reader, writer, headers, query)
        return

    if re.fullmatch(r"/rooms/[A-Za-z0-9]+/subtitles", path):
        if method == "OPTIONS":
            response = json_response(200, {"ok": True})
        else:
            user = await asyncio.to_thread(user_from_token, bearer(headers))
            if not user:
                response = json_response(401, {"error": "Sign in first"})
            else:
                import link_subtitles
                response = await link_subtitles.handle(sys.modules[__name__], method, path, body, user, query)
        writer.write(response)
        await writer.drain()
        writer.close()
        return

    library_stream = re.fullmatch(r"/rooms/([A-Za-z0-9]+)/library/(stream|subtitles/\d+)", path)
    if library_stream:
        try:
            await handle_library_media(writer, method, library_stream, headers, query)
        except (ConnectionError, ConnectionResetError, asyncio.CancelledError, TimeoutError, OSError):
            pass
        writer.close()
        return

    if path.endswith("/poster"):
        try:
            await handle_poster(writer, method, path, headers, query)
        except (ConnectionError, ConnectionResetError, asyncio.CancelledError, TimeoutError, OSError):
            pass
        writer.close()
        return

    if path.endswith("/stream"):
        try:
            await handle_stream(writer, method, path, headers, query)
        except (ConnectionError, ConnectionResetError, asyncio.CancelledError, TimeoutError, OSError):
            pass
        writer.close()
        return

    if path.endswith("/quality"):
        try:
            await handle_room_quality(writer, method, path, headers, query)
        except (ConnectionError, ConnectionResetError, asyncio.CancelledError, TimeoutError, OSError):
            pass
        writer.close()
        return

    response = await handle_api(method, path, headers, body)
    writer.write(response)
    await writer.drain()
    writer.close()


async def main():
    try:
        get_uploads().start()
    except Exception as error:
        print(f"Upload service could not start: {type(error).__name__}: {error}", flush=True)
    get_library().start()
    start_activity()
    server = await asyncio.start_server(handle, HOST, PORT)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())

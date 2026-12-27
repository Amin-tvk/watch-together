#!/usr/bin/env python3
"""Profile, chat, presence, rooms, and voice signaling for the private Watch app."""

import asyncio
import base64
import hashlib
import ipaddress
import math
import json
import os
import re
import secrets
import shutil
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import local_media

HOST = "127.0.0.1"
PORT = 8098
JELLYFIN = "http://127.0.0.1:8096"
DATA = Path("/opt/watch/social/data")
CREDENTIALS = Path("/opt/watch/credentials.txt")
MAX_BODY = 1_800_000
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,24}$")
WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MEDIA_EXT = (".mp4", ".webm", ".ogg", ".ogv", ".mov", ".m4v", ".m3u8")
MEDIA_TYPES = (
    "video/",
    "audio/",
    "application/vnd.apple.mpegurl",
    "application/x-mpegurl",
    "application/octet-stream",
)
URI_ATTR = re.compile(r'URI="([^"]+)"')
LINK_QUALITIES = {
    "1080": (1080, "8000k"),
    "720": (720, "4000k"),
    "480": (480, "1500k"),
    "360": (360, "800k"),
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
    status, payload = jellyfin("/Users/Me", token=token)
    if status != 200 or not payload:
        return None
    return {"id": payload["Id"], "username": payload["Name"]}


def profiles():
    return load_json(PROFILES_PATH, {})


def public_profile(user_id, username=None):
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


def decorate_person(user_id, viewer_id, online=None):
    online = online if online is not None else online_map()
    profile = public_profile(user_id)
    live = online.get(user_id) or {}
    return {
        **profile,
        "online": user_id in online,
        "watching": live.get("watching") or "",
        "roomId": live.get("roomId") or "",
        "roomName": live.get("roomName") or "",
        "voice": bool(live.get("voice")),
        "relation": relation(viewer_id, user_id),
    }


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
        502: "Bad Gateway",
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


def room_summary(room):
    source = room.get("source") or {}
    host = public_profile(room["hostId"])
    return {
        "id": room["id"],
        "name": room["name"],
        "hostId": room["hostId"],
        "hostName": host.get("displayName") or host.get("username") or "Host",
        "memberCount": len(room["members"]),
        "title": source.get("title") or "",
        "paused": bool(room["playback"]["paused"]),
    }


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


def change_membership_version(room, user_id):
    versions = room.setdefault("_membershipVersions", {})
    versions[user_id] = versions.get(user_id, 0) + 1


def room_state(room):
    members = []
    for user_id in room["members"]:
        profile = public_profile(user_id)
        members.append(profile)
    state = {
        **room_summary(room),
        "members": members,
        "source": room.get("source"),
        "sourceVersion": room.get("sourceVersion", 0),
        "playback": current_playback(room),
        "messages": room["messages"][-40:],
    }
    if uploads is not None:
        upload = uploads.room_status(room)
        if upload:
            state["upload"] = upload
        state["uploads"] = uploads.room_assets(room)
    return state


def room_list():
    return [room_summary(room) for room in rooms.values()]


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
    dead = []
    for key, client in list(clients.items()):
        if client["user"]["id"] != user_id:
            continue
        try:
            await ws_send(client["writer"], raw)
        except Exception:
            dead.append(key)
    for key in dead:
        clients.pop(key, None)


async def notify_friend_change(*user_ids):
    for user_id in user_ids:
        await send_to_user(user_id, {"type": "friends", **friends_payload(user_id)})


async def broadcast(payload, skip=None):
    dead = []
    raw = json.dumps(payload, ensure_ascii=False)
    for key, client in list(clients.items()):
        if skip and key == skip:
            continue
        try:
            await ws_send(client["writer"], raw)
        except Exception:
            dead.append(key)
    for key in dead:
        clients.pop(key, None)


async def broadcast_room(room, payload):
    raw = json.dumps(payload, ensure_ascii=False)
    members = set(room["members"])
    dead = []
    for key, client in list(clients.items()):
        if client["user"]["id"] not in members:
            continue
        try:
            await ws_send(client["writer"], raw)
        except Exception:
            dead.append(key)
    for key in dead:
        clients.pop(key, None)


async def publish_rooms():
    await broadcast({"type": "rooms", "rooms": room_list()})
    await broadcast({"type": "presence", "people": presence_list()})


def set_client_room(user_id, room_id, title=""):
    for client in clients.values():
        if client["user"]["id"] == user_id:
            client["roomId"] = room_id or ""
            if title:
                client["watching"] = title


def leave_room(user_id, room_id=None):
    room = rooms.get(room_id) if room_id else user_room(user_id)
    if not room or user_id not in room["members"]:
        return None
    room["members"] = [member for member in room["members"] if member != user_id]
    change_membership_version(room, user_id)
    set_client_room(user_id, "", "")
    for client in clients.values():
        if client["user"]["id"] == user_id:
            client["watching"] = ""
            client["voice"] = False
    if not room["members"]:
        rooms.pop(room["id"], None)
        if uploads is not None:
            uploads.room_closed(room["id"])
        return None
    if room["hostId"] == user_id:
        room["hostId"] = room["members"][0]
    return room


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

    user = user_from_token(bearer(headers))
    if path.startswith("/avatar/") and method == "GET":
        user_id = path.split("/", 2)[2]
        avatar = AVATARS / f"{user_id}.jpg"
        if not avatar.exists() or "/" in user_id or ".." in user_id:
            return bytes_response(404, b"", "text/plain")
        return bytes_response(200, avatar.read_bytes(), "image/jpeg")

    if not user:
        return json_response(401, {"error": "Sign in first"})

    if path == "/me" and method == "GET":
        return json_response(200, public_profile(user["id"], user["username"]))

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
        await broadcast({"type": "presence", "people": presence_list()})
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
        return json_response(200, {"rooms": room_list()})

    if path == "/rooms" and method == "POST":
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return json_response(400, {"error": "Invalid request"})
        name = str(data.get("name") or "").strip()[:40]
        link = str(data.get("url") or "").strip()
        if len(name) < 2:
            return json_response(400, {"error": "Room name must be at least 2 characters"})
        source = None
        if link:
            try:
                source = await asyncio.to_thread(probe_link, link)
            except ValueError as error:
                return json_response(400, {"error": str(error)})
            except Exception:
                return json_response(400, {"error": "Could not open that video link."})
        current = user_room(user["id"])
        left = leave_room(user["id"], current["id"]) if current else None
        room_id = f"{time.time_ns():x}"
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
        }
        rooms[room_id] = room
        set_client_room(user["id"], room_id, (source or {}).get("title") or name)
        if left:
            await broadcast_room(left, {"type": "room", "room": room_state(left)})
        await publish_rooms()
        return json_response(201, {"room": room_state(room)})

    room_match = re.fullmatch(r"/rooms/([A-Za-z0-9]+)/(join|leave|source|close)", path)
    if room_match and method == "POST":
        room = rooms.get(room_match.group(1))
        action = room_match.group(2)
        if not room:
            return json_response(404, {"error": "That room is gone"})
        if action == "join":
            cancel_leave(user["id"])
            current = user_room(user["id"])
            left = None
            if current and current["id"] != room["id"]:
                left = leave_room(user["id"], current["id"])
            if user["id"] not in room["members"]:
                room["members"].append(user["id"])
                change_membership_version(room, user["id"])
            title = (room.get("source") or {}).get("title") or room["name"]
            set_client_room(user["id"], room["id"], title)
            if left:
                await broadcast_room(left, {"type": "room", "room": room_state(left)})
            await broadcast_room(room, {"type": "room", "room": room_state(room)})
            await publish_rooms()
            return json_response(200, {"room": room_state(room)})
        if user["id"] not in room["members"]:
            return json_response(403, {"error": "Join the room first"})
        if action == "leave":
            left = leave_room(user["id"], room["id"])
            if left:
                await broadcast_room(left, {"type": "room", "room": room_state(left)})
            await publish_rooms()
            return json_response(200, {"ok": True})
        if action == "close":
            if room["hostId"] != user["id"]:
                return json_response(403, {"error": "Only the host can close this room"})
            members = list(room["members"])
            rooms.pop(room["id"], None)
            if uploads is not None:
                uploads.room_closed(room["id"])
            for member in members:
                set_client_room(member, "", "")
            await broadcast({"type": "room-closed", "roomId": room["id"]})
            await publish_rooms()
            return json_response(200, {"ok": True})
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return json_response(400, {"error": "Invalid request"})
        if not isinstance(data, dict):
            return json_response(400, {"error": "Invalid request"})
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
            user["id"] not in room["members"]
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


def open_upstream(url, range_header=None):
    headers = {"User-Agent": "WatchRoom/1.0"}
    if range_header:
        headers["Range"] = range_header
    request = urllib.request.Request(url, headers=headers)
    return urllib.request.urlopen(request, timeout=20)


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


async def stream_transcode(writer, url, quality, start_text):
    command = ffmpeg_command()
    if not command:
        writer.write(json_response(503, {"error": "Quality switching is not available on this server."}))
        await writer.drain()
        return
    height, bitrate = LINK_QUALITIES[quality]
    try:
        start = max(0.0, float(start_text or 0))
    except ValueError:
        start = 0.0
    try:
        upstream = await asyncio.to_thread(open_upstream, url)
        final = upstream.geturl()
        parse_public_url(final)
        upstream.close()
    except Exception:
        writer.write(json_response(502, {"error": "Could not open that video link."}))
        await writer.drain()
        return
    args = command + [
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{start:.3f}",
        "-i",
        final,
        "-vf",
        f"scale=-2:'min({height},ih)'",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-pix_fmt",
        "yuv420p",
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
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    writer.write(
        (
            "HTTP/1.1 200 OK\r\n"
            "Content-Type: video/mp4\r\n"
            "Cache-Control: no-cache\r\n"
            "Access-Control-Allow-Origin: *\r\n"
            "Connection: close\r\n\r\n"
        ).encode("utf-8")
    )
    await writer.drain()
    try:
        while True:
            chunk = await proc.stdout.read(64 * 1024)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
    except (ConnectionError, ConnectionResetError, asyncio.CancelledError):
        pass
    finally:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()


def stream_path(room_id, token, target=None):
    path = f"/social/rooms/{room_id}/stream?token={urllib.parse.quote(token)}"
    if target:
        path += "&u=" + urllib.parse.quote(target, safe="")
    return path


async def handle_stream(writer, method, path, headers, query):
    match = re.fullmatch(r"/rooms/([A-Za-z0-9]+)/stream", path)
    if not match or method not in ("GET", "HEAD"):
        writer.write(json_response(404, {"error": "Not found"}))
        await writer.drain()
        return
    token = bearer(headers) or query_value(query, "token")
    user = user_from_token(token)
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
        parsed = parse_public_url(target)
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
        parse_public_url(final)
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
    await writer.drain()
    if method == "GET":
        try:
            while True:
                chunk = await asyncio.to_thread(upstream.read, 64 * 1024)
                if not chunk:
                    break
                writer.write(chunk)
                await writer.drain()
        except (ConnectionError, ConnectionResetError, asyncio.CancelledError):
            pass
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
    user = user_from_token(token)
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
    await ws_send(writer, json.dumps({
        "type": "hello",
        "sessionId": session_id,
        "connectionId": client_id,
        "you": profile,
        "people": presence_list(),
        "rooms": room_list(),
        "friends": friends_payload(user["id"]),
        "room": room_state(current) if current else None,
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
            kind = data.get("type")
            room = user_room(user["id"])
            if kind == "chat":
                text = str(data.get("text") or "").strip()[:400]
                if not text or not room:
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
                room["messages"].append(message)
                room["messages"] = room["messages"][-80:]
                await broadcast_room(room, {"type": "chat", "message": message})
            elif kind == "watch":
                clients[client_id]["watching"] = str(data.get("title") or "")[:80]
                await broadcast({"type": "presence", "people": presence_list()})
            elif kind == "playback":
                if not room:
                    continue
                if "roomId" in data and data.get("roomId") != room["id"]:
                    continue
                if "sourceVersion" in data and data.get("sourceVersion") != room.get("sourceVersion", 0):
                    continue
                try:
                    position = float(data.get("position") or 0)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(position):
                    continue
                position = max(0, position)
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
                packet = {"type": "signal", "from": user["id"], "data": data.get("data")}
                for other_id, other in list(clients.items()):
                    if other["user"]["id"] == target and room and other.get("roomId") == room["id"]:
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

    if path.endswith("/stream"):
        await handle_stream(writer, method, path, headers, query)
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
    server = await asyncio.start_server(handle, HOST, PORT)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())

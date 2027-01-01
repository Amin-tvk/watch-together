"""Persistent media organization and authoritative room queues."""

import asyncio
import base64
import hashlib
import json
import math
import random
import re
import secrets
import sqlite3
import time
import urllib.parse
from contextlib import contextmanager
from datetime import datetime

SCHEMA = """
CREATE TABLE IF NOT EXISTS media_items (
 id TEXT PRIMARY KEY,
 source_kind TEXT NOT NULL CHECK(source_kind IN ('library','link','upload','downloaded','none')),
 source_key TEXT,
 owner_id TEXT,
 origin_room_id TEXT,
 media_type TEXT NOT NULL CHECK(media_type IN ('movie','series','season','episode','video')),
 title TEXT NOT NULL,
 description TEXT NOT NULL DEFAULT '',
 poster TEXT NOT NULL DEFAULT '',
 duration REAL NOT NULL DEFAULT 0,
 release_year INTEGER,
 parent_id TEXT,
 ordinal INTEGER,
 source_data TEXT NOT NULL DEFAULT '{}',
 added_at REAL NOT NULL,
 UNIQUE(source_kind, source_key)
);
CREATE TABLE IF NOT EXISTS user_media (
 user_id TEXT NOT NULL,
 media_id TEXT NOT NULL REFERENCES media_items(id) ON DELETE CASCADE,
 added_at REAL NOT NULL,
 visible INTEGER NOT NULL DEFAULT 1,
 customized INTEGER NOT NULL DEFAULT 0,
 media_type TEXT CHECK(media_type IS NULL OR media_type IN ('movie','series','season','episode','video')),
 title TEXT,
 description TEXT,
 poster TEXT,
 duration REAL,
 release_year INTEGER,
 parent_id TEXT REFERENCES media_items(id) ON DELETE SET NULL,
 ordinal INTEGER,
 PRIMARY KEY(user_id, media_id)
);
CREATE TABLE IF NOT EXISTS media_labels (
 media_id TEXT NOT NULL REFERENCES media_items(id) ON DELETE CASCADE,
 scope TEXT NOT NULL DEFAULT '',
 kind TEXT NOT NULL CHECK(kind IN ('genre','tag')),
 value TEXT NOT NULL,
 PRIMARY KEY(media_id, scope, kind, value)
);
CREATE TABLE IF NOT EXISTS user_media_progress (
 user_id TEXT NOT NULL,
 media_id TEXT NOT NULL REFERENCES media_items(id) ON DELETE CASCADE,
 position REAL NOT NULL DEFAULT 0,
 duration REAL NOT NULL DEFAULT 0,
 completed INTEGER NOT NULL DEFAULT 0,
 updated_at REAL NOT NULL,
 PRIMARY KEY(user_id, media_id)
);
CREATE TABLE IF NOT EXISTS library_preferences (
 user_id TEXT PRIMARY KEY,
 auto_next_episode INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS playlists (
 id TEXT PRIMARY KEY,
 owner_id TEXT NOT NULL,
 name TEXT NOT NULL,
 description TEXT NOT NULL DEFAULT '',
 cover_media_id TEXT REFERENCES media_items(id) ON DELETE SET NULL,
 cover_url TEXT NOT NULL DEFAULT '',
 system_key TEXT,
 repeat_mode TEXT NOT NULL DEFAULT 'off' CHECK(repeat_mode IN ('off','all','one')),
 auto_advance INTEGER NOT NULL DEFAULT 1,
 last_entry_id TEXT,
 created_at REAL NOT NULL,
 updated_at REAL NOT NULL,
 version INTEGER NOT NULL DEFAULT 0,
 UNIQUE(owner_id, system_key)
);
CREATE TABLE IF NOT EXISTS playlist_items (
 id TEXT PRIMARY KEY,
 playlist_id TEXT NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
 media_id TEXT NOT NULL REFERENCES media_items(id) ON DELETE CASCADE,
 position INTEGER NOT NULL,
 added_at REAL NOT NULL,
 UNIQUE(playlist_id, media_id)
);
CREATE TABLE IF NOT EXISTS collections (
 id TEXT PRIMARY KEY,
 owner_id TEXT NOT NULL,
 name TEXT NOT NULL,
 description TEXT NOT NULL DEFAULT '',
 cover_media_id TEXT REFERENCES media_items(id) ON DELETE SET NULL,
 cover_url TEXT NOT NULL DEFAULT '',
 created_at REAL NOT NULL,
 updated_at REAL NOT NULL,
 version INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS collection_items (
 id TEXT PRIMARY KEY,
 collection_id TEXT NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
 media_id TEXT NOT NULL REFERENCES media_items(id) ON DELETE CASCADE,
 position INTEGER NOT NULL,
 added_at REAL NOT NULL,
 UNIQUE(collection_id, media_id)
);
CREATE TABLE IF NOT EXISTS room_queues (
 room_id TEXT PRIMARY KEY,
 room_name TEXT NOT NULL,
 host_id TEXT NOT NULL,
 version INTEGER NOT NULL DEFAULT 0,
 source_version INTEGER NOT NULL DEFAULT 0,
 auto_advance INTEGER NOT NULL DEFAULT 1,
 repeat_mode TEXT NOT NULL DEFAULT 'off' CHECK(repeat_mode IN ('off','all','one')),
 mode TEXT NOT NULL DEFAULT 'playlist',
 ended INTEGER NOT NULL DEFAULT 0,
 position REAL NOT NULL DEFAULT 0,
 paused INTEGER NOT NULL DEFAULT 1,
 state TEXT NOT NULL DEFAULT 'active' CHECK(state IN ('active','saved')),
 playlist_id TEXT REFERENCES playlists(id) ON DELETE SET NULL,
 current_source TEXT,
 updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS room_queue_items (
 id TEXT PRIMARY KEY,
 room_id TEXT NOT NULL REFERENCES room_queues(room_id) ON DELETE CASCADE,
 media_id TEXT NOT NULL REFERENCES media_items(id),
 added_by TEXT NOT NULL,
 position INTEGER NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('played','current','upcoming')),
 added_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS room_queue_members (
 room_id TEXT NOT NULL REFERENCES room_queues(room_id) ON DELETE CASCADE,
 user_id TEXT NOT NULL,
 position INTEGER NOT NULL,
 PRIMARY KEY(room_id, user_id)
);
CREATE TABLE IF NOT EXISTS room_messages (
 room_id TEXT NOT NULL REFERENCES room_queues(room_id) ON DELETE CASCADE,
 message_id INTEGER NOT NULL,
 payload TEXT NOT NULL,
 PRIMARY KEY(room_id, message_id)
);
CREATE TABLE IF NOT EXISTS room_permissions (
 room_id TEXT NOT NULL REFERENCES room_queues(room_id) ON DELETE CASCADE,
 user_id TEXT NOT NULL,
 grants TEXT NOT NULL,
 PRIMARY KEY(room_id, user_id)
);
CREATE TABLE IF NOT EXISTS room_schedules (
 room_id TEXT PRIMARY KEY REFERENCES room_queues(room_id) ON DELETE CASCADE,
 payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS room_access (
 room_id TEXT PRIMARY KEY REFERENCES room_queues(room_id) ON DELETE CASCADE,
 private INTEGER NOT NULL DEFAULT 0,
 allowed TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS library_images (
 id TEXT PRIMARY KEY,
 owner_id TEXT NOT NULL,
 created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_media_owner ON media_items(owner_id);
CREATE INDEX IF NOT EXISTS idx_media_parent ON media_items(parent_id);
CREATE INDEX IF NOT EXISTS idx_user_media_parent ON user_media(user_id, parent_id);
CREATE INDEX IF NOT EXISTS idx_progress_recent ON user_media_progress(user_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_playlists_owner ON playlists(owner_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_playlist_order ON playlist_items(playlist_id, position);
CREATE INDEX IF NOT EXISTS idx_playlist_media ON playlist_items(media_id);
CREATE INDEX IF NOT EXISTS idx_collections_owner ON collections(owner_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_collection_media ON collection_items(media_id);
CREATE INDEX IF NOT EXISTS idx_queue_order ON room_queue_items(room_id, status, position);
CREATE INDEX IF NOT EXISTS idx_queue_media ON room_queue_items(media_id);
CREATE INDEX IF NOT EXISTS idx_queue_members_user ON room_queue_members(user_id);
"""

PLAYABLE = ("movie", "episode", "video")
TYPES = ("movie", "series", "season", "episode", "video")
MAX_ITEMS = 500


class LibraryError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def fail(status, message):
    raise LibraryError(status, message)


def uid():
    return secrets.token_hex(12)


def text(value, name, limit=120, required=False):
    if value is None:
        value = ""
    if not isinstance(value, str):
        fail(400, f"{name} must be text.")
    value = value.strip()
    if required and not value:
        fail(400, f"{name} is required.")
    if len(value) > limit:
        fail(400, f"{name} must be at most {limit} characters.")
    return value


def number(value, name, minimum=0, maximum=1_000_000, optional=False, integer=False):
    if optional and (value is None or value == ""):
        return None
    if isinstance(value, bool):
        fail(400, f"{name} is invalid.")
    try:
        result = float(value)
    except (TypeError, ValueError):
        fail(400, f"{name} is invalid.")
    if not math.isfinite(result) or result < minimum or result > maximum:
        fail(400, f"{name} is invalid.")
    if integer:
        if result != int(result):
            fail(400, f"{name} must be a whole number.")
        return int(result)
    return result


def boolean(value, name):
    if not isinstance(value, bool):
        fail(400, f"{name} must be true or false.")
    return value


def timestamp(value, fallback):
    if not value:
        return fallback
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError):
        return fallback


def source_key(source):
    if not source:
        return None
    kind = source.get("kind")
    if kind == "library" and source.get("itemId"):
        return "library", str(source["itemId"])
    if kind == "link" and source.get("url"):
        return "link", str(source["url"])
    if kind == "upload" and source.get("uploadId"):
        return "upload", str(source["uploadId"])
    if kind == "downloaded" and source.get("mediaId"):
        return "downloaded", str(source["mediaId"])
    return None


class MediaLibrary:
    def __init__(self, social):
        self.s = social
        self.path = social.DATA / "library.sqlite3"
        self.db = sqlite3.connect(str(self.path), isolation_level=None, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.allow_downloaded()
        self.images = social.DATA / "library-images"
        self.synced = {}
        self.depth = 0
        self.task = None

    @contextmanager
    def tx(self):
        outer = self.depth == 0
        name = f"sp{self.depth}"
        self.db.execute("BEGIN IMMEDIATE" if outer else f"SAVEPOINT {name}")
        self.depth += 1
        try:
            yield self.db
        except BaseException:
            self.depth -= 1
            if outer:
                self.db.execute("ROLLBACK")
            else:
                self.db.execute(f"ROLLBACK TO {name}")
                self.db.execute(f"RELEASE {name}")
            raise
        else:
            self.depth -= 1
            self.db.execute("COMMIT" if outer else f"RELEASE {name}")

    def one(self, sql, args=()):
        return self.db.execute(sql, args).fetchone()

    def all(self, sql, args=()):
        return self.db.execute(sql, args).fetchall()

    def run(self, sql, args=()):
        return self.db.execute(sql, args)

    def allow_downloaded(self):
        row = self.one("SELECT sql FROM sqlite_master WHERE type='table' AND name='media_items'")
        if not row or "downloaded" in row["sql"]:
            return
        # Existing libraries were created with a CHECK that rejects downloaded files.
        self.db.execute("PRAGMA foreign_keys=OFF")
        try:
            self.db.executescript("""
            CREATE TABLE media_items_new (
             id TEXT PRIMARY KEY,
             source_kind TEXT NOT NULL CHECK(source_kind IN ('library','link','upload','downloaded','none')),
             source_key TEXT,
             owner_id TEXT,
             origin_room_id TEXT,
             media_type TEXT NOT NULL CHECK(media_type IN ('movie','series','season','episode','video')),
             title TEXT NOT NULL,
             description TEXT NOT NULL DEFAULT '',
             poster TEXT NOT NULL DEFAULT '',
             duration REAL NOT NULL DEFAULT 0,
             release_year INTEGER,
             parent_id TEXT,
             ordinal INTEGER,
             source_data TEXT NOT NULL DEFAULT '{}',
             added_at REAL NOT NULL,
             UNIQUE(source_kind, source_key)
            );
            INSERT INTO media_items_new SELECT * FROM media_items;
            DROP TABLE media_items;
            ALTER TABLE media_items_new RENAME TO media_items;
            """)
        finally:
            self.db.execute("PRAGMA foreign_keys=ON")
        broken = self.all("PRAGMA foreign_key_check")
        if broken:
            raise RuntimeError("Library migration left broken references.")

    def downloaded_service(self):
        getter = getattr(self.s, "get_downloaded_media", None)
        return getter() if getter else None

    def downloaded_item(self, media_id, user=None):
        service = self.downloaded_service()
        if not service or not isinstance(media_id, str):
            return None
        if user is not None and hasattr(service, "can_view") and not service.can_view(user):
            return None
        item = service.items.get(media_id)
        if not item or not item.get("available"):
            return None
        return item

    def downloaded_list(self, user):
        service = self.downloaded_service()
        if not service:
            return []
        if hasattr(service, "can_view") and not service.can_view(user):
            return []
        items = []
        for item in service.items.values():
            if item.get("available") and item.get("mediaId"):
                items.append({
                    "mediaId": item["mediaId"],
                    "title": item.get("title") or "Media",
                    "duration": float(item.get("duration") or 0),
                })
        items.sort(key=lambda item: item["title"].casefold())
        return items

    def find_source(self, source):
        key = source_key(source)
        if not key:
            return None
        return self.one("SELECT * FROM media_items WHERE source_kind=? AND source_key=?", key)

    def grant(self, user_id, media_id, visible=True):
        self.run(
            """INSERT INTO user_media(user_id,media_id,added_at,visible) VALUES(?,?,?,?)
               ON CONFLICT(user_id,media_id) DO UPDATE SET
               visible=CASE WHEN excluded.visible=1 THEN 1 ELSE user_media.visible END""",
            (user_id, media_id, time.time(), int(visible)),
        )

    def set_labels(self, media_id, scope, kind, values):
        self.run("DELETE FROM media_labels WHERE media_id=? AND scope=? AND kind=?", (media_id, scope, kind))
        for value in dict.fromkeys(values):
            self.run("INSERT INTO media_labels(media_id,scope,kind,value) VALUES(?,?,?,?)",
                     (media_id, scope, kind, value))

    async def sync_catalog(self, user, token, force=False):
        user_id = user["id"]
        cached = self.synced.get(user_id)
        if cached and not force and time.monotonic() - cached < 15:
            return ""
        query = urllib.parse.urlencode({
            "IncludeItemTypes": "Movie,Series,Season,Episode,Video,MusicVideo,HomeVideo",
            "Recursive": "true",
            "Fields": "Overview,Genres,Tags,ProductionYear,RunTimeTicks,DateCreated,ParentId,SeriesId,SeasonId,IndexNumber,ParentIndexNumber",
            "EnableUserData": "true",
        })
        try:
            status, payload = await asyncio.to_thread(
                self.s.jellyfin,
                f"/Users/{urllib.parse.quote(user_id, safe='')}/Items?{query}",
                "GET", None, token,
            )
        except Exception:
            status, payload = 0, None
        if status != 200 or not isinstance(payload, dict):
            return "The server catalog could not be refreshed. Showing saved library information."
        items = payload.get("Items") or []
        mapping = {
            "Movie": "movie", "Series": "series", "Season": "season", "Episode": "episode",
            "Video": "video", "MusicVideo": "video", "HomeVideo": "video",
        }
        now = time.time()
        seen = set()
        with self.tx():
            for item in items:
                kind = mapping.get(item.get("Type"))
                if not kind or not item.get("Id"):
                    continue
                jid = str(item["Id"])
                mid = f"jf-{jid}"
                seen.add(mid)
                parent = None
                if kind == "season" and item.get("SeriesId"):
                    parent = f"jf-{item['SeriesId']}"
                elif kind == "episode" and item.get("SeasonId"):
                    parent = f"jf-{item['SeasonId']}"
                poster = f"jellyfin:{jid}" if (item.get("ImageTags") or {}).get("Primary") else ""
                if not poster and kind == "episode" and item.get("SeriesId"):
                    poster = f"jellyfin:{item['SeriesId']}"
                duration = float(item.get("RunTimeTicks") or 0) / 10_000_000
                added = timestamp(item.get("DateCreated"), now)
                self.run(
                    """INSERT INTO media_items
                       (id,source_kind,source_key,media_type,title,description,poster,duration,
                        release_year,parent_id,ordinal,source_data,added_at)
                       VALUES(?,'library',?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(id) DO UPDATE SET
                       media_type=excluded.media_type,title=excluded.title,
                       description=excluded.description,poster=excluded.poster,
                       duration=excluded.duration,release_year=excluded.release_year,
                       parent_id=excluded.parent_id,ordinal=excluded.ordinal""",
                    (mid, jid, kind, str(item.get("Name") or "Untitled")[:200],
                     str(item.get("Overview") or "")[:4000], poster, duration,
                     item.get("ProductionYear"), parent, item.get("IndexNumber"),
                     json.dumps({"kind": "library", "itemId": jid, "playback": "file"}), added),
                )
                self.set_labels(mid, "", "genre", [str(x)[:40] for x in (item.get("Genres") or [])[:20]])
                self.set_labels(mid, "", "tag", [str(x)[:40] for x in (item.get("Tags") or [])[:20]])
                self.run(
                    """INSERT INTO user_media(user_id,media_id,added_at,visible) VALUES(?,?,?,1)
                       ON CONFLICT(user_id,media_id) DO UPDATE SET visible=1""",
                    (user_id, mid, added),
                )
                data = item.get("UserData") or {}
                position = float(data.get("PlaybackPositionTicks") or 0) / 10_000_000
                if kind in PLAYABLE and (position > 0 or data.get("Played")):
                    self.run(
                        """INSERT OR IGNORE INTO user_media_progress
                           (user_id,media_id,position,duration,completed,updated_at)
                           VALUES(?,?,?,?,?,?)""",
                        (user_id, mid, position, duration, int(bool(data.get("Played"))),
                         timestamp(data.get("LastPlayedDate"), 0)),
                    )
            for row in self.all(
                """SELECT m.id FROM user_media u JOIN media_items m ON m.id=u.media_id
                   WHERE u.user_id=? AND m.source_kind='library' AND u.visible=1""", (user_id,)
            ):
                if row["id"] not in seen:
                    self.run("UPDATE user_media SET visible=0 WHERE user_id=? AND media_id=?",
                             (user_id, row["id"]))
        self.synced[user_id] = time.monotonic()
        return ""

    def sync_uploads(self, user_id):
        uploads = self.s.uploads
        if uploads is None:
            return
        room = self.s.user_room(user_id)
        if not room:
            return
        for item in uploads.items.values():
            if item["room"] != room["id"] or item.get("retired") or not item.get("published"):
                continue
            if item["owner"] != user_id:
                continue
            source = item.get("source")
            if source:
                with self.tx():
                    self.ensure_source(source, user_id, room, visible=True)

    def ensure_source(self, source, user_id, room=None, visible=True):
        key = source_key(source)
        if not key:
            return None
        row = self.find_source(source)
        kind, value = key
        if row is None:
            if kind == "library":
                # Only the authenticated catalog sync can introduce Jellyfin items.
                return None
            if kind == "link":
                title = urllib.parse.unquote(urllib.parse.urlparse(value).path.rsplit("/", 1)[-1]) or "Video"
                data = {"kind": "link", "url": value, "playback": source.get("playback") or "file"}
                origin = None
                duration = 0
            elif kind == "downloaded":
                item = self.downloaded_item(value)
                if not item:
                    return None
                title = item.get("title") or "Media"
                data = {
                    "kind": "downloaded", "mediaId": value, "playback": "file",
                    "duration": float(item.get("duration") or 0),
                    "height": ((item.get("video") or {}).get("height") or 0),
                    "available": True,
                    "browserCompatible": bool(item.get("browserCompatible", True)),
                }
                origin = None
                duration = float(item.get("duration") or 0)
            else:
                item = self.s.uploads.items.get(value) if self.s.uploads is not None else None
                if not item:
                    return None
                title = item["title"]
                data = dict(item.get("source") or source)
                origin = item["room"]
                duration = float(source.get("duration") or 0)
            mid = ("up-" + value) if kind == "upload" else uid()
            self.run(
                """INSERT INTO media_items
                   (id,source_kind,source_key,owner_id,origin_room_id,media_type,title,duration,source_data,added_at)
                   VALUES(?,?,?,?,?,'video',?,?,?,?)""",
                (mid, kind, value, user_id if kind == "link" else None, origin,
                 title[:200], duration, json.dumps(data), time.time()),
            )
            row = self.one("SELECT * FROM media_items WHERE id=?", (mid,))
        self.grant(user_id, row["id"], visible=visible)
        return row["id"]

    def available(self, row, room=None):
        if row["source_kind"] == "upload":
            uploads = self.s.uploads
            item = uploads.items.get(row["source_key"]) if uploads is not None else None
            if not item or item.get("retired") or not item.get("published") or item["state"] != "ready":
                return False
            return room is None or item["room"] == room["id"]
        if row["source_kind"] == "downloaded":
            return self.downloaded_item(row["source_key"]) is not None
        return True

    def media(self, user_id, media_id, required=True):
        if not isinstance(media_id, str):
            if required:
                fail(400, "Invalid media item.")
            return None
        row = self.one(
            """SELECT m.*,u.visible,u.customized,u.added_at AS user_added,
                      u.media_type AS u_type,u.title AS u_title,u.description AS u_description,
                      u.poster AS u_poster,u.duration AS u_duration,u.release_year AS u_year,
                      u.parent_id AS u_parent,u.ordinal AS u_ordinal
               FROM media_items m JOIN user_media u ON u.media_id=m.id
               WHERE u.user_id=? AND m.id=?""", (user_id, media_id))
        if not row or not row["visible"]:
            if required:
                fail(404, "Media item not found.")
            return None
        return self.serialize(user_id, row)

    def serialize(self, user_id, row):
        custom = bool(row["customized"])
        def value(base, override):
            return row[override] if custom else row[base]
        progress = self.one(
            "SELECT * FROM user_media_progress WHERE user_id=? AND media_id=?",
            (user_id, row["id"]),
        )
        labels = self.all(
            "SELECT kind,value FROM media_labels WHERE media_id=? AND scope=? ORDER BY rowid",
            (row["id"], user_id if custom else ""),
        )
        duration = float(value("duration", "u_duration") or 0)
        if not duration and progress:
            duration = float(progress["duration"] or 0)
        source = json.loads(row["source_data"] or "{}")
        return {
            "id": row["id"],
            "type": value("media_type", "u_type"),
            "title": value("title", "u_title"),
            "description": value("description", "u_description") or "",
            "poster": value("poster", "u_poster") or "",
            "duration": duration,
            "year": value("release_year", "u_year"),
            "parentId": value("parent_id", "u_parent"),
            "number": value("ordinal", "u_ordinal"),
            "genres": [x["value"] for x in labels if x["kind"] == "genre"],
            "tags": [x["value"] for x in labels if x["kind"] == "tag"],
            "sourceKind": row["source_kind"],
            "sourceId": row["source_key"] if row["source_kind"] != "link" else row["id"],
            "source": source if row["source_kind"] != "upload" else {
                "kind": "upload", "uploadId": row["source_key"]
            },
            "originRoomId": row["origin_room_id"],
            "addedAt": row["user_added"],
            "available": self.available(row),
            "progress": {
                "position": progress["position"] if progress else 0,
                "duration": (progress["duration"] if progress else 0) or duration,
                "completed": bool(progress["completed"]) if progress else False,
                "updatedAt": progress["updated_at"] if progress else 0,
            },
        }

    def all_media(self, user_id):
        rows = self.all(
            """SELECT m.*,u.visible,u.customized,u.added_at AS user_added,
                      u.media_type AS u_type,u.title AS u_title,u.description AS u_description,
                      u.poster AS u_poster,u.duration AS u_duration,u.release_year AS u_year,
                      u.parent_id AS u_parent,u.ordinal AS u_ordinal
               FROM media_items m JOIN user_media u ON u.media_id=m.id
               WHERE u.user_id=? AND u.visible=1""", (user_id,))
        return [self.serialize(user_id, row) for row in rows]

    def children(self, user_id, media_id, items=None):
        items = self.all_media(user_id) if items is None else items
        result = [m for m in items if m["parentId"] == media_id]
        return sorted(result, key=lambda m: (
            m["number"] if m["number"] is not None else 1_000_000,
            m["title"].casefold(), m["id"],
        ))

    def episodes(self, user_id, media_id, items=None):
        items = self.all_media(user_id) if items is None else items
        by_id = {m["id"]: m for m in items}
        item = by_id.get(media_id)
        if not item:
            return []
        if item["type"] == "series":
            result = []
            for season in self.children(user_id, media_id, items):
                if season["type"] == "season":
                    result.extend(e for e in self.children(user_id, season["id"], items) if e["type"] == "episode")
            return result
        if item["type"] == "season":
            return [e for e in self.children(user_id, media_id, items) if e["type"] == "episode"]
        return [item]

    def expand(self, user_id, media_ids):
        if not isinstance(media_ids, list) or not media_ids:
            fail(400, "Choose at least one media item.")
        if len(media_ids) > MAX_ITEMS:
            fail(400, f"Choose at most {MAX_ITEMS} items.")
        items = self.all_media(user_id)
        by_id = {m["id"]: m for m in items}
        result = []
        for mid in media_ids:
            if not isinstance(mid, str) or mid not in by_id:
                fail(404, "Media item not found.")
            expanded = self.episodes(user_id, mid, items)
            if not expanded:
                fail(400, f"{by_id[mid]['title']} has no episodes yet.")
            result.extend(m["id"] for m in expanded)
        return list(dict.fromkeys(result))

    def image_value(self, user_id, value):
        value = text(value, "Image", 2000)
        if not value:
            return ""
        if value.startswith("jellyfin:"):
            jid = value.split(":", 1)[1]
            if not self.media(user_id, f"jf-{jid}", required=False):
                # An episode may inherit its series poster.
                found = any(m["poster"] == value for m in self.all_media(user_id))
                if not found:
                    fail(400, "That image is not available.")
            return value
        if value.startswith("image:"):
            image_id = value.split(":", 1)[1]
            if not self.one("SELECT 1 FROM library_images WHERE id=? AND owner_id=?", (image_id, user_id)):
                fail(400, "That image is not available.")
            return value
        parsed = urllib.parse.urlparse(value)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
            fail(400, "Use an http or https image address.")
        return value

    def labels(self, value, name):
        if not isinstance(value, list) or len(value) > 20:
            fail(400, f"{name} must contain at most 20 values.")
        return list(dict.fromkeys(text(v, name, 40, required=True) for v in value))

    def save_metadata(self, user_id, mid, data, creating=False):
        current = self.media(user_id, mid)
        merged = dict(current)
        for key in ("type", "title", "description", "poster", "duration", "year", "parentId", "number", "genres", "tags"):
            if key in data:
                merged[key] = data[key]
        kind = merged["type"]
        if kind not in TYPES:
            fail(400, "Choose a valid media type.")
        row = self.one("SELECT * FROM media_items WHERE id=?", (mid,))
        if kind in PLAYABLE and row["source_kind"] == "none":
            fail(400, "A playable item needs a video source.")
        if kind not in PLAYABLE and row["source_kind"] != "none":
            fail(400, "A video source must be a movie, an episode, or another video.")
        parent = merged.get("parentId") or None
        ordinal = number(merged.get("number"), "Number", 0, 100000, optional=True, integer=True)
        if kind in ("season", "episode"):
            if not parent:
                fail(400, "Choose the parent TV show." if kind == "season" else "Choose the parent season.")
            parent_item = self.media(user_id, parent)
            expected = "series" if kind == "season" else "season"
            if parent_item["type"] != expected or parent == mid:
                fail(400, "Choose a valid parent for this item.")
        elif parent:
            fail(400, "Only seasons and episodes can have a parent.")

        items = self.all_media(user_id)
        if not creating and kind != current["type"]:
            if any(m["parentId"] == mid for m in items):
                fail(409, "Move or remove the items inside this group before changing its type.")
            if kind not in PLAYABLE or current["type"] not in PLAYABLE:
                pass
            if kind not in ("movie", "series", "video"):
                if self.one(
                    """SELECT 1 FROM collection_items ci JOIN collections c ON c.id=ci.collection_id
                       WHERE c.owner_id=? AND ci.media_id=?""", (user_id, mid)):
                    fail(409, "Remove this item from your collections before changing it to a season or episode.")
        if kind in ("season", "episode"):
            siblings = [m for m in items if m["parentId"] == parent and m["id"] != mid]
            if ordinal is None:
                ordinal = max([m["number"] or 0 for m in siblings] or [0]) + 1
            if any(m["number"] == ordinal for m in siblings):
                fail(409, f"Number {ordinal} is already used here. Choose another number.")
        else:
            ordinal = None

        title = text(merged["title"], "Title", 200, required=True)
        description = text(merged.get("description"), "Description", 4000)
        poster = merged.get("poster") or ""
        if poster != current.get("poster") or creating:
            poster = self.image_value(user_id, poster)
        duration = number(merged.get("duration") or 0, "Duration", 0, 1_000_000)
        year = number(merged.get("year"), "Release year", 1870, 2200, optional=True, integer=True)
        genres = self.labels(merged.get("genres") or [], "Genres")
        tags = self.labels(merged.get("tags") or [], "Tags")
        self.run(
            """UPDATE user_media SET customized=1,media_type=?,title=?,description=?,poster=?,
               duration=?,release_year=?,parent_id=?,ordinal=? WHERE user_id=? AND media_id=?""",
            (kind, title, description, poster, duration, year, parent, ordinal, user_id, mid),
        )
        self.set_labels(mid, user_id, "genre", genres)
        self.set_labels(mid, user_id, "tag", tags)
        return self.media(user_id, mid)

    def ensure_watch_later(self, user_id):
        row = self.one("SELECT * FROM playlists WHERE owner_id=? AND system_key='watch-later'", (user_id,))
        if row:
            return row
        now = time.time()
        pid = uid()
        self.run(
            """INSERT INTO playlists(id,owner_id,name,description,system_key,created_at,updated_at)
               VALUES(?,?,'Watch Later','Videos saved for another time.','watch-later',?,?)""",
            (pid, user_id, now, now),
        )
        return self.one("SELECT * FROM playlists WHERE id=?", (pid,))

    def group_tables(self, kind):
        if kind == "playlists":
            return "playlists", "playlist_items", "playlist_id"
        if kind == "collections":
            return "collections", "collection_items", "collection_id"
        fail(404, "Not found.")

    def owned(self, user_id, kind, gid):
        table, _, _ = self.group_tables(kind)
        if not isinstance(gid, str):
            fail(404, "Not found.")
        row = self.one(f"SELECT * FROM {table} WHERE id=? AND owner_id=?", (gid, user_id))
        if not row:
            fail(404, "Playlist not found." if kind == "playlists" else "Collection not found.")
        return row

    def group(self, user_id, kind, gid, media_map=None):
        table, entries, fk = self.group_tables(kind)
        row = self.owned(user_id, kind, gid)
        if media_map is None:
            media_map = {m["id"]: m for m in self.all_media(user_id)}
        result_items = []
        for entry in self.all(f"SELECT * FROM {entries} WHERE {fk}=? ORDER BY position,added_at,id", (gid,)):
            item = media_map.get(entry["media_id"])
            if item:
                result_items.append({"id": entry["id"], "mediaId": item["id"], "position": entry["position"]})
        all_items = list(media_map.values())
        duration = 0
        completed = 0
        playable = 0
        for entry in result_items:
            item = media_map[entry["mediaId"]]
            expanded = self.episodes(user_id, item["id"], all_items) if item["type"] in ("series", "season") else [item]
            for m in expanded:
                duration += m["duration"] or 0
                playable += 1
                completed += int(m["progress"]["completed"])
        if kind == "collections":
            result_items.sort(key=lambda e: media_map[e["mediaId"]]["title"].casefold())
        cover = ""
        if row["cover_url"]:
            cover = row["cover_url"]
        elif row["cover_media_id"] and row["cover_media_id"] in media_map:
            cover = media_map[row["cover_media_id"]]["poster"]
        covers = []
        for entry in result_items:
            item = media_map[entry["mediaId"]]
            covers.append({"mediaId": item["id"], "poster": item["poster"], "title": item["title"]})
            if len(covers) == 4:
                break
        result = {
            "id": row["id"], "kind": kind, "name": row["name"], "description": row["description"],
            "cover": cover, "coverMediaId": row["cover_media_id"], "covers": covers,
            "items": result_items, "count": len(result_items), "duration": duration,
            "completed": completed, "playableCount": playable,
            "createdAt": row["created_at"], "updatedAt": row["updated_at"], "version": row["version"],
        }
        if kind == "playlists":
            result.update({
                "watchLater": row["system_key"] == "watch-later",
                "repeat": row["repeat_mode"], "autoAdvance": bool(row["auto_advance"]),
                "lastEntryId": row["last_entry_id"],
            })
            result["continue"] = self.continue_point(result_items, media_map, row["last_entry_id"])
        return result

    def continue_point(self, entries, media_map, last_entry=None):
        if not entries:
            return None
        index = next((i for i, e in enumerate(entries) if e["id"] == last_entry), None)
        if index is not None:
            item = media_map[entries[index]["mediaId"]]
            if not item["progress"]["completed"]:
                return {"entryId": entries[index]["id"], "position": item["progress"]["position"]}
            for entry in entries[index + 1:]:
                item = media_map[entry["mediaId"]]
                if not item["progress"]["completed"]:
                    return {"entryId": entry["id"], "position": item["progress"]["position"]}
        candidates = [
            e for e in entries
            if not media_map[e["mediaId"]]["progress"]["completed"]
            and media_map[e["mediaId"]]["progress"]["position"] > 0
        ]
        if candidates:
            entry = max(candidates, key=lambda e: media_map[e["mediaId"]]["progress"]["updatedAt"])
            return {"entryId": entry["id"], "position": media_map[entry["mediaId"]]["progress"]["position"]}
        for entry in entries:
            if not media_map[entry["mediaId"]]["progress"]["completed"]:
                return {"entryId": entry["id"], "position": 0}
        return None

    def touch(self, kind, gid):
        table, _, _ = self.group_tables(kind)
        self.run(f"UPDATE {table} SET updated_at=?,version=version+1 WHERE id=?", (time.time(), gid))

    def add_to_group(self, user_id, kind, gid, data):
        self.owned(user_id, kind, gid)
        _, entries, fk = self.group_tables(kind)
        if data.get("collectionId"):
            collection = self.owned(user_id, "collections", data["collectionId"])
            ids = [r["media_id"] for r in self.all(
                "SELECT media_id FROM collection_items WHERE collection_id=? ORDER BY position", (collection["id"],))]
            if not ids:
                fail(400, "This collection is empty.")
            ids.sort(key=lambda mid: (self.media(user_id, mid, required=False) or {"title": ""})["title"].casefold())
        else:
            ids = data.get("mediaIds")
        if not isinstance(ids, list) or not ids or len(ids) > MAX_ITEMS:
            fail(400, "Choose at least one media item.")
        if kind == "playlists":
            ids = self.expand(user_id, ids)
        else:
            for mid in ids:
                item = self.media(user_id, mid)
                if item["type"] not in ("movie", "series", "video"):
                    fail(400, "Collections contain movies, TV shows, and other videos.")
            ids = list(dict.fromkeys(ids))
        existing = {r["media_id"] for r in self.all(f"SELECT media_id FROM {entries} WHERE {fk}=?", (gid,))}
        additions = [mid for mid in ids if mid not in existing]
        if len(existing) + len(additions) > MAX_ITEMS:
            fail(400, f"A list can contain at most {MAX_ITEMS} items.")
        position = self.one(f"SELECT COALESCE(MAX(position),-1)+1 AS n FROM {entries} WHERE {fk}=?", (gid,))["n"]
        for mid in additions:
            self.run(f"INSERT INTO {entries}(id,{fk},media_id,position,added_at) VALUES(?,?,?,?,?)",
                     (uid(), gid, mid, position, time.time()))
            position += 1
        if additions:
            self.touch(kind, gid)
        return {"added": len(additions), "skipped": len(ids) - len(additions)}

    def group_action(self, user_id, kind, gid, data):
        table, entries, fk = self.group_tables(kind)
        row = self.owned(user_id, kind, gid)
        action = data.get("action")
        extra = {}
        if action == "update":
            name = text(data.get("name", row["name"]), "Name", 80, required=True)
            description = text(data.get("description", row["description"]), "Description", 1000)
            cover_media = row["cover_media_id"]
            cover_url = row["cover_url"]
            if "coverMediaId" in data or "coverUrl" in data:
                cover_media = data.get("coverMediaId") or None
                cover_url = self.image_value(user_id, data.get("coverUrl") or "")
                if cover_media:
                    item = self.media(user_id, cover_media)
                    if not cover_url:
                        # Store the selected artwork so a later edit cannot expose another item.
                        cover_url = item["poster"]
            self.run(f"UPDATE {table} SET name=?,description=?,cover_media_id=?,cover_url=? WHERE id=?",
                     (name, description, cover_media, cover_url, gid))
            if kind == "playlists":
                repeat = data.get("repeat", row["repeat_mode"])
                if repeat not in ("off", "all", "one"):
                    fail(400, "Invalid repeat mode.")
                auto = boolean(data.get("autoAdvance", bool(row["auto_advance"])), "Auto-advance")
                self.run("UPDATE playlists SET repeat_mode=?,auto_advance=? WHERE id=?", (repeat, int(auto), gid))
            self.touch(kind, gid)
        elif action == "delete":
            self.run(f"DELETE FROM {table} WHERE id=? AND owner_id=?", (gid, user_id))
            return {"ok": True}
        elif action == "add":
            extra = self.add_to_group(user_id, kind, gid, data)
        elif action == "remove":
            entry = data.get("entryId")
            deleted = self.run(f"DELETE FROM {entries} WHERE id=? AND {fk}=?", (entry, gid)).rowcount
            if not deleted:
                fail(404, "Item not found in this list.")
            self.touch(kind, gid)
        elif action == "reorder" and kind == "playlists":
            order = data.get("order")
            current = [r["id"] for r in self.all(
                "SELECT id FROM playlist_items WHERE playlist_id=? ORDER BY position", (gid,))]
            if "version" in data and data["version"] != row["version"]:
                fail(409, "This playlist changed in another window. The latest version has been loaded.")
            if not isinstance(order, list) or any(not isinstance(x, str) for x in order) \
                    or len(order) != len(current) or set(order) != set(current):
                fail(409, "The playlist items changed. Reload the playlist and try again.")
            for position, entry in enumerate(order):
                self.run("UPDATE playlist_items SET position=? WHERE id=? AND playlist_id=?", (position, entry, gid))
            self.touch(kind, gid)
        else:
            fail(400, "Unknown action.")
        return {"group": self.group(user_id, kind, gid), **extra}

    # Room queues

    def queue_row(self, room_id):
        return self.one("SELECT * FROM room_queues WHERE room_id=?", (room_id,))

    def queue_items(self, room_id):
        return self.all("SELECT * FROM room_queue_items WHERE room_id=? ORDER BY position,added_at,id", (room_id,))

    def current_entry(self, room_id):
        return self.one("SELECT * FROM room_queue_items WHERE room_id=? AND status='current'", (room_id,))

    def shared_media(self, entry):
        row = self.one("SELECT * FROM media_items WHERE id=?", (entry["media_id"],))
        if not row:
            return None
        item = self.media(entry["added_by"], entry["media_id"], required=False)
        if item:
            return item
        # The item was shared with the room even if its owner later removed it.
        return {
            "id": row["id"], "type": row["media_type"], "title": row["title"],
            "poster": row["poster"], "duration": row["duration"],
            "description": "", "year": row["release_year"], "parentId": None, "number": None,
        }

    def queue_state(self, room):
        q = self.queue_row(room["id"])
        if not q:
            return None
        items = []
        for entry in self.queue_items(room["id"]):
            m = self.shared_media(entry)
            row = self.one("SELECT * FROM media_items WHERE id=?", (entry["media_id"],))
            if not m or not row:
                continue
            items.append({
                "id": entry["id"], "mediaId": entry["media_id"], "title": m["title"],
                "poster": m["poster"], "duration": m["duration"], "type": m["type"],
                "status": entry["status"], "available": self.available(row, room),
            })
        current = next((i for i in items if i["status"] == "current"), None)
        return {
            "roomId": room["id"], "version": q["version"], "items": items,
            "currentId": current["id"] if current else None,
            "autoAdvance": bool(q["auto_advance"]), "repeat": q["repeat_mode"],
            "mode": q["mode"], "ended": bool(q["ended"]),
        }

    def save_room(self, room, bump=True):
        q = self.queue_row(room["id"])
        if not q:
            return
        playback = self.s.current_playback(room)
        self.run(
            """UPDATE room_queues SET room_name=?,host_id=?,version=version+?,source_version=?,
               position=?,paused=?,current_source=?,updated_at=? WHERE room_id=?""",
            (room["name"], room["hostId"], int(bump), room.get("sourceVersion", 0),
             playback.get("position") or 0, int(bool(playback.get("paused"))),
             json.dumps(room.get("source")) if room.get("source") else None,
             time.time(), room["id"]),
        )
        self.run("DELETE FROM room_queue_members WHERE room_id=?", (room["id"],))
        for i, member in enumerate(room["members"]):
            self.run("INSERT INTO room_queue_members(room_id,user_id,position) VALUES(?,?,?)",
                     (room["id"], member, i))

    def ensure_queue(self, room):
        if not self.queue_row(room["id"]):
            self.run(
                "INSERT INTO room_queues(room_id,host_id,room_name,updated_at) VALUES(?,?,?,?)",
                (room["id"], room["hostId"], room["name"], time.time()),
            )

    def create_room(self, room):
        # A room's queue row also stores its playback state, even before it has items.
        with self.tx():
            self.ensure_queue(room)
            self.save_room(room, bump=False)

    def save_message(self, room_id, message):
        with self.tx():
            self.run("INSERT INTO room_messages(room_id,message_id,payload) VALUES(?,?,?)",
                     (room_id, int(message["id"]), json.dumps(message, ensure_ascii=False)))
            self.run(
                """DELETE FROM room_messages WHERE room_id=? AND message_id <= (
                     SELECT message_id FROM room_messages WHERE room_id=?
                     ORDER BY message_id DESC LIMIT 1 OFFSET 80)""", (room_id, room_id))

    def update_message(self, room_id, message):
        with self.tx():
            self.run("UPDATE room_messages SET payload=? WHERE room_id=? AND message_id=?",
                     (json.dumps(message, ensure_ascii=False), room_id, int(message["id"])))

    def save_playback(self, room):
        playback = self.s.current_playback(room)
        self.run("UPDATE room_queues SET position=?,paused=?,updated_at=? WHERE room_id=?",
                 (playback["position"], int(playback["paused"]), time.time(), room["id"]))

    def save_permissions(self, room, user_id, grants):
        # An empty user_id holds room defaults. No personal row means inherit.
        with self.tx():
            if not self.queue_row(room["id"]):
                self.create_room(room)
            if grants is None:
                self.run("DELETE FROM room_permissions WHERE room_id=? AND user_id=?", (room["id"], user_id))
            else:
                self.run("""INSERT INTO room_permissions(room_id,user_id,grants) VALUES(?,?,?)
                            ON CONFLICT(room_id,user_id) DO UPDATE SET grants=excluded.grants""",
                         (room["id"], user_id, json.dumps(grants)))

    def save_access(self, room):
        with self.tx():
            if not self.queue_row(room["id"]):
                self.create_room(room)
            self.run(
                """INSERT INTO room_access(room_id,private,allowed) VALUES(?,?,?)
                   ON CONFLICT(room_id) DO UPDATE SET private=excluded.private, allowed=excluded.allowed""",
                (room["id"], int(bool(room.get("private"))), json.dumps(room.get("allowed") or [])),
            )

    def save_schedule(self, room, schedule):
        with self.tx():
            if not self.queue_row(room["id"]):
                self.create_room(room)
            if schedule is None:
                self.run("DELETE FROM room_schedules WHERE room_id=?", (room["id"],))
            else:
                self.run("""INSERT INTO room_schedules(room_id,payload) VALUES(?,?)
                            ON CONFLICT(room_id) DO UPDATE SET payload=excluded.payload""",
                         (room["id"], json.dumps(schedule)))
        if schedule is None:
            room.pop("schedule", None)
        else:
            room["schedule"] = schedule

    def schedule_duration(self, room):
        duration = self.duration(room)
        schedule = room.get("schedule") or {}
        if not duration and schedule.get("durationVersion") == room.get("sourceVersion", 0):
            duration = float(schedule.get("duration") or 0)
        return duration

    def remember_duration(self, room, duration):
        schedule = room.get("schedule")
        version = room.get("sourceVersion", 0)
        if not schedule or not room.get("source") or not 0 < duration <= 86400:
            return
        if schedule.get("durationVersion") == version and abs(schedule.get("duration", 0) - duration) < 1:
            return
        media = self.find_source(room.get("source"))
        if media and not media["duration"]:
            self.run("UPDATE media_items SET duration=? WHERE id=?", (duration, media["id"]))
        self.save_schedule(room, {**schedule, "duration": duration, "durationVersion": version})

    def start_schedule(self, room):
        schedule = room["schedule"]
        host = room["hostId"]
        with self.tx():
            q = self.queue_row(room["id"])
            if not room.get("source") or (q and q["ended"]):
                transition = self.advance(room, host)
                if not transition:
                    for entry in self.queue_items(room["id"]):
                        media = self.one("SELECT * FROM media_items WHERE id=?", (entry["media_id"],))
                        if media and self.available(media, room):
                            transition = self.activate(room, entry["id"], host)
                            break
                if transition:
                    self.apply_source(room, transition[0], host, 0, paused=False)
                    self.remember_playlist(room)
                    self.save_room(room)
                elif q and q["ended"]:
                    self.run("UPDATE room_queues SET ended=0 WHERE room_id=?", (room["id"],))
            if not room.get("source"):
                self.finish_schedule(room)
                return
            offset = float(schedule.get("offset") or 0)
            if schedule.get("offsetVersion") != room.get("sourceVersion", 0):
                offset = 0
            duration = self.schedule_duration(room)
            if duration and offset >= duration - 1:
                offset = 0
            room["playbackVersion"] = room.get("playbackVersion", 0) + 1
            room["playback"] = {"paused": False, "position": offset, "at": schedule["startAt"],
                                "by": host, "action": "seek"}
            self.save_schedule(room, {**schedule, "state": "running"})
            self.save_room(room, bump=False)

    def finish_schedule(self, room):
        schedule = room.get("schedule")
        if not schedule:
            return
        period = {"daily": 86400, "weekly": 7 * 86400}.get(schedule.get("repeat"))
        if not period:
            self.save_schedule(room, None)
            return
        now = time.time()
        steps = max(1, math.floor((now - schedule["startAt"]) / period) + 1)
        self.save_schedule(room, {**schedule, "state": "pending", "startAt": schedule["startAt"] + steps * period})

    def stop_scheduled_playback(self, room, position):
        room["playbackVersion"] = room.get("playbackVersion", 0) + 1
        room["playback"] = {"paused": True, "position": position, "at": time.time(), "by": room["hostId"]}
        with self.tx():
            self.finish_schedule(room)
            self.save_room(room, bump=False)

    async def tick_schedule(self, room, now):
        schedule = room.get("schedule")
        if not schedule:
            return
        period = {"daily": 86400, "weekly": 7 * 86400}.get(schedule.get("repeat"))
        if schedule["state"] == "pending":
            if now >= schedule["startAt"]:
                if period and now >= schedule["startAt"] + period:
                    steps = math.floor((now - schedule["startAt"]) / period)
                    self.save_schedule(room, {**schedule, "startAt": schedule["startAt"] + steps * period})
                self.start_schedule(room)
                await self.publish(room, changed=True)
            return
        if period and now >= schedule["startAt"] + period:
            with self.tx():
                steps = math.floor((now - schedule["startAt"]) / period)
                self.save_schedule(room, {**schedule, "state": "pending",
                                          "startAt": schedule["startAt"] + steps * period})
                self.start_schedule(room)
            await self.publish(room, changed=True)
            return
        if not room.get("source"):
            self.stop_scheduled_playback(room, 0)
            await self.publish(room, changed=True)
            return
        playback = self.s.current_playback(room)
        duration = self.schedule_duration(room)
        position = playback["position"]
        if playback["paused"]:
            finished = duration and position >= duration - 1.5
            if finished or not room["members"]:
                self.stop_scheduled_playback(room, position)
                await self.publish(room, changed=True)
            return
        limit = duration or 6 * 3600
        if position < limit + (3 if room["members"] and duration else 0):
            return
        q = self.queue_row(room["id"])
        if duration and q and not q["ended"] and self.queue_items(room["id"]):
            snapshot = {key: room.get(key) for key in
                        ("source", "sourceVersion", "playbackVersion", "playback", "_sourceRequest")}
            transition = None
            try:
                with self.tx():
                    _, transition = self.complete(room, room["hostId"])
                    if transition:
                        self.apply_source(room, transition[0], room["hostId"], transition[1])
                        room["playback"]["at"] = now - max(0, position - duration)
                        self.remember_playlist(room)
                        self.save_room(room)
                    else:
                        self.stop_scheduled_playback(room, duration)
            except Exception:
                if transition:
                    room.update(snapshot)
                raise
        else:
            self.stop_scheduled_playback(room, limit)
        await self.publish(room, changed=True)

    def insert_queue(self, room, mid, user_id, status="upcoming", position=None):
        if position is None:
            position = self.one(
                "SELECT COALESCE(MAX(position),-1)+1 AS n FROM room_queue_items WHERE room_id=?",
                (room["id"],))["n"]
        entry = uid()
        self.run(
            """INSERT INTO room_queue_items(id,room_id,media_id,added_by,position,status,added_at)
               VALUES(?,?,?,?,?,?,?)""",
            (entry, room["id"], mid, user_id, position, status, time.time()),
        )
        return entry

    def normalize_queue(self, room_id):
        rows = self.queue_items(room_id)
        ordered = (
            [r for r in rows if r["status"] == "played"]
            + [r for r in rows if r["status"] == "current"]
            + [r for r in rows if r["status"] == "upcoming"]
        )
        # Limit retained history without removing current or upcoming items.
        played = [r for r in ordered if r["status"] == "played"]
        if len(played) > 100:
            for r in played[:-100]:
                self.run("DELETE FROM room_queue_items WHERE id=?", (r["id"],))
            ordered = [r for r in ordered if r["id"] not in {p["id"] for p in played[:-100]}]
        for i, row in enumerate(ordered):
            if row["position"] != i:
                self.run("UPDATE room_queue_items SET position=? WHERE id=?", (i, row["id"]))

    def resolve_source(self, room, entry):
        row = self.one("SELECT * FROM media_items WHERE id=?", (entry["media_id"],))
        if not row:
            fail(404, "This media item is no longer available.")
        m = self.shared_media(entry)
        if row["source_kind"] == "upload":
            source = self.s.uploads.asset_source(room, row["source_key"]) if self.s.uploads is not None else None
            if not source:
                fail(409, f"{m['title']} is an uploaded video that is only available in its original room while it exists.")
            source = dict(source)
        elif row["source_kind"] in ("library", "link"):
            source = json.loads(row["source_data"])
        elif row["source_kind"] == "downloaded":
            item = self.downloaded_item(row["source_key"])
            if not item:
                fail(409, f"{m['title']} is no longer available on the server.")
            source = {
                "kind": "downloaded",
                "mediaId": row["source_key"],
                "playback": "file",
                "duration": float(item.get("duration") or 0),
                "height": ((item.get("video") or {}).get("height") or 0),
                "video": item.get("video"),
                "audio": item.get("audio") or [],
                "available": True,
                "browserCompatible": bool(item.get("browserCompatible", True)),
            }
        else:
            fail(400, "This item cannot be played.")
        source["title"] = m["title"]
        source["libraryMediaId"] = row["id"]
        if m.get("duration") and row["source_kind"] != "upload":
            source["libraryDuration"] = m["duration"]
        return source

    def activate(self, room, entry_id, user_id, position=0):
        entry = self.one("SELECT * FROM room_queue_items WHERE id=? AND room_id=?", (entry_id, room["id"]))
        if not entry:
            fail(404, "Queue item not found.")
        source = self.resolve_source(room, entry)
        rows = self.queue_items(room["id"])
        found = False
        for row in rows:
            if row["id"] == entry_id:
                status = "current"
                found = True
            elif not found:
                status = "played"
            else:
                status = "upcoming"
            self.run("UPDATE room_queue_items SET status=? WHERE id=?", (status, row["id"]))
        self.run("UPDATE room_queues SET ended=0 WHERE room_id=?", (room["id"],))
        return source, position

    def apply_source(self, room, source, user_id, position=0, paused=False):
        if self.s.uploads is not None:
            self.s.uploads.source_changed(room, source)
        room["_queue_transition"] = True
        try:
            self.s.set_room_source(room, source, user_id)
        finally:
            room.pop("_queue_transition", None)
        room["_sourceRequest"] = room.get("_sourceRequest", 0) + 1
        room["playback"] = {
            "paused": bool(paused), "position": max(0, float(position or 0)),
            "at": time.time(), "by": user_id,
        }
        for member in room["members"]:
            self.s.set_client_room(member, room["id"], source["title"] if source else room["name"])

    def external_source_changed(self, room, source, user_id):
        q = self.queue_row(room["id"])
        if not q:
            return
        with self.tx():
            entries = self.queue_items(room["id"])
            if not entries:
                self.save_room(room, bump=False)
                return
            upcoming = [e for e in entries if e["status"] == "upcoming"]
            self.run("UPDATE room_queue_items SET status='played' WHERE room_id=? AND status='current'", (room["id"],))
            self.run("UPDATE room_queues SET ended=0,playlist_id=NULL,mode='playlist' WHERE room_id=?", (room["id"],))
            if not upcoming:
                # A manual selection after the queue has no remaining items restores normal playback.
                self.run("DELETE FROM room_queue_items WHERE room_id=?", (room["id"],))
                self.save_room(room)
                return
            media = self.find_source(source)
            if media is None and source:
                mid = self.ensure_source(source, user_id, room, visible=False)
            else:
                mid = media["id"] if media else None
            if mid:
                match = next((e for e in upcoming if e["media_id"] == mid), None)
                if match:
                    self.run("UPDATE room_queue_items SET status='current' WHERE id=?", (match["id"],))
                else:
                    self.insert_queue(room, mid, user_id, "current")
            self.normalize_queue(room["id"])
            self.save_room(room)

    def selection(self, user_id, data, starting=False):
        """Resolve a private selection on the server and return independent media references."""
        options = {"repeat": "off", "autoAdvance": True, "mode": "playlist", "playlistId": None}
        position = 0
        if data.get("playlistId"):
            p = self.owned(user_id, "playlists", data["playlistId"])
            group = self.group(user_id, "playlists", p["id"])
            entries = group["items"]
            if not entries:
                fail(400, "This playlist is empty.")
            ids = [e["mediaId"] for e in entries]
            options.update({
                "repeat": p["repeat_mode"], "autoAdvance": bool(p["auto_advance"]),
                "playlistId": p["id"],
            })
            if starting:
                start = data.get("startEntryId")
                if data.get("resume"):
                    point = group.get("continue")
                    if not point:
                        start = entries[0]["id"]
                    else:
                        start = point["entryId"]
                        position = point["position"]
                if start:
                    index = next((i for i, e in enumerate(entries) if e["id"] == start), None)
                    if index is None:
                        fail(404, "Playlist item not found.")
                    ids = ids[index:]
        elif data.get("collectionId"):
            c = self.owned(user_id, "collections", data["collectionId"])
            group = self.group(user_id, "collections", c["id"])
            if not group["items"]:
                fail(400, "This collection is empty.")
            ids = self.expand(user_id, [e["mediaId"] for e in group["items"]])
        else:
            ids = self.expand(user_id, data.get("mediaIds"))
            if starting and data.get("series"):
                items = self.all_media(user_id)
                by_id = {m["id"]: m for m in items}
                first = by_id[data["mediaIds"][0]]
                if first["type"] in ("series", "season"):
                    episodes = self.episodes(user_id, first["id"], items)
                    if data.get("resume", True):
                        next_episode = self.next_unfinished(episodes)
                        if next_episode:
                            ids = [e["id"] for e in episodes[episodes.index(next_episode):]]
                            position = next_episode["progress"]["position"]
                elif first["type"] == "episode":
                    season = by_id.get(first["parentId"])
                    series_id = season["parentId"] if season else None
                    episodes = self.episodes(user_id, series_id, items) if series_id in by_id else [first]
                    index = next((i for i, e in enumerate(episodes) if e["id"] == first["id"]), 0)
                    ids = [e["id"] for e in episodes[index:]] or [first["id"]]
                    if data.get("resume"):
                        position = first["progress"]["position"]
                else:
                    fail(400, "Choose a TV show, season, or episode.")
                pref = self.preferences(user_id)
                options.update({"mode": "series", "autoAdvance": pref["autoNextEpisode"]})
            elif starting and data.get("resume") and len(ids) == 1:
                p = self.media(user_id, ids[0])["progress"]
                position = 0 if p["completed"] else p["position"]

        if starting and data.get("shuffle"):
            ids = list(ids)
            random.SystemRandom().shuffle(ids)
            position = 0
        return ids, options, position

    def next_unfinished(self, episodes):
        watched = [e for e in episodes if e["progress"]["updatedAt"] and (
            e["progress"]["position"] > 0 or e["progress"]["completed"])]
        if watched:
            last = max(watched, key=lambda e: e["progress"]["updatedAt"])
            index = episodes.index(last)
            if not last["progress"]["completed"]:
                return last
            for episode in episodes[index + 1:]:
                if not episode["progress"]["completed"]:
                    return episode
        return next((e for e in episodes if not e["progress"]["completed"]), None)

    def preferences(self, user_id):
        row = self.one("SELECT * FROM library_preferences WHERE user_id=?", (user_id,))
        return {"autoNextEpisode": bool(row["auto_next_episode"]) if row else False}

    def remember_playlist(self, room):
        q = self.queue_row(room["id"])
        current = self.current_entry(room["id"])
        if q and q["playlist_id"] and current:
            entry = self.one(
                "SELECT id FROM playlist_items WHERE playlist_id=? AND media_id=?",
                (q["playlist_id"], current["media_id"]),
            )
            if entry:
                self.run("UPDATE playlists SET last_entry_id=? WHERE id=?", (entry["id"], q["playlist_id"]))

    def advance(self, room, user_id, automatic=False):
        q = self.queue_row(room["id"])
        if not q:
            return None
        rows = self.queue_items(room["id"])
        if not rows:
            return None
        current = next((r for r in rows if r["status"] == "current"), None)
        candidates = []
        if automatic and q["repeat_mode"] == "one" and current:
            candidates.append(current)
        candidates.extend(r for r in rows if r["status"] == "upcoming")
        if q["repeat_mode"] == "all":
            candidates.extend(r for r in rows if r["status"] in ("played", "current") and r not in candidates)
        for candidate in candidates:
            media = self.one("SELECT * FROM media_items WHERE id=?", (candidate["media_id"],))
            if media and self.available(media, room):
                return self.activate(room, candidate["id"], user_id)
        return None

    def duration(self, room):
        source = room.get("source") or {}
        duration = source.get("duration") or source.get("libraryDuration") or 0
        if not duration:
            media = self.find_source(source)
            if media:
                duration = media["duration"] or 0
        return float(duration or 0)

    def record_progress(self, user_id, mid, position, duration=0, completed=None):
        row = self.one("SELECT * FROM media_items WHERE id=?", (mid,))
        if not row:
            return
        if not duration:
            duration = row["duration"] or 0
        if completed is None:
            completed = bool(duration > 0 and position >= duration * 0.95)
        if completed and duration:
            position = duration
        self.run(
            """INSERT INTO user_media_progress(user_id,media_id,position,duration,completed,updated_at)
               VALUES(?,?,?,?,?,?)
               ON CONFLICT(user_id,media_id) DO UPDATE SET
               position=excluded.position,
               duration=CASE WHEN excluded.duration>0 THEN excluded.duration ELSE user_media_progress.duration END,
               completed=excluded.completed,updated_at=excluded.updated_at""",
            (user_id, mid, position, duration, int(bool(completed)), time.time()),
        )
        if duration and not row["duration"] and row["source_kind"] != "none":
            self.run("UPDATE media_items SET duration=? WHERE id=?", (duration, mid))

    def complete(self, room, user_id):
        """Handle one completion. Caller checks the source version before calling."""
        q = self.queue_row(room["id"])
        if not q or not self.queue_items(room["id"]):
            return False, None
        if q["ended"]:
            return False, None
        media = self.find_source(room.get("source"))
        if media:
            duration = self.duration(room)
            for member in room["members"]:
                self.record_progress(member, media["id"], duration, duration, completed=True)
        if not q["auto_advance"]:
            self.run("UPDATE room_queues SET ended=1 WHERE room_id=?", (room["id"],))
            self.save_room(room)
            return False, None
        transition = self.advance(room, user_id, automatic=True)
        if transition is None:
            self.run("UPDATE room_queues SET ended=1 WHERE room_id=?", (room["id"],))
            self.save_room(room)
            return False, None
        return True, transition

    def member_room(self, room_id, user_id):
        room = self.s.rooms.get(room_id)
        if not room:
            fail(404, "That room is gone.")
        if user_id not in room["members"]:
            fail(403, "Join the room first.")
        return room

    async def publish(self, room, changed=False):
        await self.s.broadcast_room(room, {"type": "room", "room": self.s.room_state(room)})
        if changed:
            await self.s.publish_rooms()

    async def queue_api(self, method, room_id, user, token, data):
        user_id = user["id"]
        room = self.member_room(room_id, user_id)
        if method == "GET":
            return self.s.json_response(200, {"queue": self.queue_state(room)})
        if method != "POST":
            fail(405, "Method not allowed.")
        if not self.s.room_allows(room, user_id, "media"):
            fail(403, "The host has restricted media and queue changes.")
        action = data.get("action")
        if action in ("start", "add"):
            membership = room.get("_membershipVersions", {}).get(user_id, 0)
            await self.sync_catalog(user, token)
            room = self.member_room(room_id, user_id)
            if room.get("_membershipVersions", {}).get(user_id, 0) != membership:
                fail(403, "Join the room first.")
            if not self.s.room_allows(room, user_id, "media"):
                fail(403, "The host has restricted media and queue changes.")

        snapshot = {
            key: room.get(key)
            for key in ("source", "sourceVersion", "playbackVersion", "playback", "_sourceRequest")
        }
        transition = None
        ignored = False
        added = 0
        try:
            with self.tx():
                q = self.queue_row(room_id)
                if action == "start":
                    if "version" in data and data["version"] != (q["version"] if q else 0):
                        fail(409, "The room queue changed. Review it and try again.")
                    ids, options, position = self.selection(user_id, data, starting=True)
                    self.ensure_queue(room)
                    self.run("DELETE FROM room_queue_items WHERE room_id=?", (room_id,))
                    for mid in ids:
                        row = self.one("SELECT * FROM media_items WHERE id=?", (mid,))
                        if not self.available(row, room):
                            item = self.media(user_id, mid)
                            fail(409, f"{item['title']} is unavailable in this room. Uploaded videos can only play in their original room.")
                        self.insert_queue(room, mid, user_id)
                    self.run(
                        """UPDATE room_queues SET auto_advance=?,repeat_mode=?,mode=?,playlist_id=?,ended=0,state='active'
                           WHERE room_id=?""",
                        (int(options["autoAdvance"]), options["repeat"], options["mode"],
                         options["playlistId"], room_id),
                    )
                    first = self.queue_items(room_id)[0]
                    transition = self.activate(room, first["id"], user_id, position)
                    added = len(ids)

                elif action == "add":
                    ids, _, _ = self.selection(user_id, data, starting=False)
                    self.ensure_queue(room)
                    entries = self.queue_items(room_id)
                    for mid in ids:
                        row = self.one("SELECT * FROM media_items WHERE id=?", (mid,))
                        if not self.available(row, room):
                            item = self.media(user_id, mid)
                            fail(409, f"{item['title']} is unavailable in this room. Uploaded videos can only play in their original room.")
                    if not entries and room.get("source"):
                        current_source = room["source"]
                        media = self.find_source(current_source)
                        current_mid = media["id"] if media else self.ensure_source(
                            current_source, user_id, room, visible=False)
                        if current_mid:
                            self.insert_queue(room, current_mid, user_id, "current")
                            playback = self.s.current_playback(room)
                            duration = self.duration(room)
                            if duration and playback["position"] >= duration - 0.5:
                                self.run("UPDATE room_queues SET ended=1 WHERE room_id=?", (room_id,))
                    entries = self.queue_items(room_id)
                    existing = {e["media_id"] for e in entries if e["status"] in ("current", "upcoming")}
                    for mid in ids:
                        if mid in existing:
                            continue
                        self.insert_queue(room, mid, user_id, "upcoming")
                        existing.add(mid)
                        added += 1
                    if len(self.queue_items(room_id)) > MAX_ITEMS:
                        fail(400, f"The room queue can contain at most {MAX_ITEMS} items.")
                    if not room.get("source"):
                        upcoming = [e for e in self.queue_items(room_id) if e["status"] == "upcoming"]
                        if upcoming:
                            transition = self.activate(room, upcoming[0]["id"], user_id)

                elif action == "restore":
                    saved = self.queue_row(str(data.get("savedRoomId") or ""))
                    if not saved or saved["state"] != "saved":
                        fail(404, "Saved queue not found.")
                    if saved["host_id"] != user_id:
                        fail(403, "Only the person who hosted this queue can restore it.")
                    saved_items = self.queue_items(saved["room_id"])
                    remaining = [e for e in saved_items if e["status"] in ("current", "upcoming")]
                    if not remaining:
                        remaining = list(saved_items)
                    if not remaining:
                        fail(400, "The saved queue is empty.")
                    self.ensure_queue(room)
                    self.run("DELETE FROM room_queue_items WHERE room_id=?", (room_id,))
                    for e in remaining:
                        row = self.one("SELECT * FROM media_items WHERE id=?", (e["media_id"],))
                        if row and self.available(row, room):
                            self.insert_queue(room, e["media_id"], e["added_by"])
                    restored = self.queue_items(room_id)
                    if not restored:
                        fail(409, "None of the saved videos are available in this room.")
                    self.run(
                        "UPDATE room_queues SET auto_advance=?,repeat_mode=?,mode=?,playlist_id=?,ended=0 WHERE room_id=?",
                        (saved["auto_advance"], saved["repeat_mode"], saved["mode"], saved["playlist_id"], room_id),
                    )
                    first = restored[0]
                    position = saved["position"] if (
                        remaining and first["media_id"] == remaining[0]["media_id"]
                        and remaining[0]["status"] == "current" and not saved["ended"]
                    ) else 0
                    transition = self.activate(room, first["id"], user_id, position)
                    self.run("DELETE FROM room_queues WHERE room_id=?", (saved["room_id"],))

                else:
                    if not q:
                        if action == "ended":
                            return self.s.json_response(200, {"ignored": True, "room": self.s.room_state(room)})
                        fail(409, "The room queue is empty.")
                    entries = self.queue_items(room_id)
                    if action in ("next", "ended", "play"):
                        if data.get("sourceVersion") != room.get("sourceVersion", 0):
                            if action == "ended":
                                ignored = True
                            else:
                                fail(409, "The room has already moved to another video.")
                    if ignored:
                        pass
                    elif action == "ended":
                        current = self.current_entry(room_id)
                        if "entryId" in data and data["entryId"] != (current["id"] if current else None):
                            ignored = True
                        elif not entries or q["ended"]:
                            ignored = True
                        else:
                            playback = self.s.current_playback(room)
                            duration = self.duration(room)
                            reported = number(data.get("duration") or 0, "Duration", 0, 1_000_000)
                            if not duration and reported:
                                duration = reported
                                media = self.find_source(room.get("source"))
                                if media:
                                    self.run("UPDATE media_items SET duration=? WHERE id=?", (duration, media["id"]))
                            if duration and playback["position"] < duration - 8:
                                fail(409, "The current video has not finished yet.")
                            changed, transition = self.complete(room, user_id)
                    elif action == "next":
                        if not entries:
                            fail(409, "The room queue is empty.")
                        transition = self.advance(room, user_id, automatic=False)
                        if transition is None:
                            fail(409, "There are no more available items in the queue.")
                    elif action == "play":
                        entry_id = data.get("entryId")
                        transition = self.activate(room, entry_id, user_id)
                    elif action == "remove":
                        entry = self.one("SELECT * FROM room_queue_items WHERE id=? AND room_id=?",
                                         (data.get("entryId"), room_id))
                        if not entry:
                            fail(404, "Queue item not found.")
                        self.run("DELETE FROM room_queue_items WHERE id=?", (entry["id"],))
                    elif action == "clear":
                        self.run("DELETE FROM room_queue_items WHERE room_id=?", (room_id,))
                        self.run("UPDATE room_queues SET ended=0,playlist_id=NULL,mode='playlist' WHERE room_id=?",
                                 (room_id,))
                    elif action == "reorder":
                        if data.get("version") != q["version"]:
                            fail(409, "The room queue changed. The latest queue has been loaded.")
                        upcoming = [e["id"] for e in entries if e["status"] == "upcoming"]
                        order = data.get("order")
                        if not isinstance(order, list) or any(not isinstance(x, str) for x in order) \
                                or len(order) != len(upcoming) or set(order) != set(upcoming):
                            fail(409, "The upcoming queue items changed. Try again.")
                        for i, entry_id in enumerate(order):
                            self.run("UPDATE room_queue_items SET position=? WHERE id=?", (i, entry_id))
                        self.normalize_queue(room_id)
                    elif action == "settings":
                        auto = boolean(data.get("autoAdvance", bool(q["auto_advance"])), "Auto-advance")
                        repeat = data.get("repeat", q["repeat_mode"])
                        if repeat not in ("off", "all", "one"):
                            fail(400, "Invalid repeat mode.")
                        self.run("UPDATE room_queues SET auto_advance=?,repeat_mode=? WHERE id=0".replace("id=0", "room_id=?"),
                                 (int(auto), repeat, room_id))
                    else:
                        fail(400, "Unknown queue action.")

                if not ignored:
                    if transition:
                        source, position = transition
                        waiting = (room.get("schedule") or {}).get("state") == "pending"
                        self.apply_source(room, source, user_id, position, paused=waiting)
                        self.remember_playlist(room)
                    self.save_room(room, bump=action != "ended" or True)
        except BaseException:
            # Restore in-memory playback if the database transaction did not commit.
            if transition:
                room.update(snapshot)
            raise

        if not ignored:
            await self.publish(room, changed=bool(transition))
        return self.s.json_response(200, {
            "room": self.s.room_state(room), "queue": self.queue_state(room),
            "ignored": ignored, "added": added,
        })

    def saved_queues(self, user_id):
        result = []
        for q in self.all(
            "SELECT * FROM room_queues WHERE host_id=? AND state='saved' ORDER BY updated_at DESC LIMIT 10",
            (user_id,),
        ):
            count = self.one("SELECT COUNT(*) AS n FROM room_queue_items WHERE room_id=?", (q["room_id"],))["n"]
            if count:
                result.append({
                    "roomId": q["room_id"], "name": q["room_name"], "count": count,
                    "updatedAt": q["updated_at"],
                })
        return result

    def library_payload(self, user_id, warning="", user=None):
        with self.tx():
            self.ensure_watch_later(user_id)
        items = self.all_media(user_id)
        media_map = {m["id"]: m for m in items}
        result = {"media": items, "preferences": self.preferences(user_id),
                  "savedQueues": self.saved_queues(user_id), "warning": warning,
                  "downloaded": self.downloaded_list(user or {"id": user_id})}
        for kind in ("playlists", "collections"):
            result[kind] = [
                self.group(user_id, kind, row["id"], media_map)
                for row in self.all(f"SELECT id FROM {kind} WHERE owner_id=? ORDER BY updated_at DESC", (user_id,))
            ]
        return result

    def progress_media(self, user_id, data):
        if data.get("roomId"):
            room = self.member_room(str(data["roomId"]), user_id)
            if data.get("sourceVersion") != room.get("sourceVersion", 0):
                return None
            source = room.get("source")
            media = self.find_source(source)
            if media:
                return media["id"]
            if source and source.get("kind") in ("link", "upload", "downloaded"):
                return self.ensure_source(source, user_id, room, visible=False)
            return None
        return self.media(user_id, data.get("mediaId"))["id"]

    def remove_media(self, user_id, mid):
        item = self.media(user_id, mid)
        row = self.one("SELECT * FROM media_items WHERE id=?", (mid,))
        if row["source_kind"] == "library":
            fail(400, "Server catalog items cannot be removed from the library.")
        items = self.all_media(user_id)
        if any(m["parentId"] == mid for m in items):
            fail(409, "Move or remove the items inside this TV show or season first.")
        self.run("DELETE FROM playlist_items WHERE media_id=? AND playlist_id IN (SELECT id FROM playlists WHERE owner_id=?)",
                 (mid, user_id))
        self.run("DELETE FROM collection_items WHERE media_id=? AND collection_id IN (SELECT id FROM collections WHERE owner_id=?)",
                 (mid, user_id))
        self.run("UPDATE user_media SET visible=0 WHERE user_id=? AND media_id=?", (user_id, mid))
        self.run("DELETE FROM user_media_progress WHERE user_id=? AND media_id=?", (user_id, mid))
        return {"ok": True, "removed": item["id"]}

    def image_access(self, user_id, image_id):
        image = self.one("SELECT * FROM library_images WHERE id=?", (image_id,))
        if not image:
            return False
        if image["owner_id"] == user_id:
            return True
        room = self.s.user_room(user_id)
        if room:
            q = self.queue_state(room)
            if q and any(i["poster"] == f"image:{image_id}" for i in q["items"]):
                return True
        return False

    async def api(self, method, path, headers, body, user):
        try:
            return await self._api(method, path, headers, body, user)
        except LibraryError as error:
            return self.s.json_response(error.status, {"error": error.message})
        except sqlite3.IntegrityError:
            return self.s.json_response(409, {"error": "This change conflicts with existing library data."})
        except sqlite3.Error as error:
            print(f"Library database error: {type(error).__name__}: {error}", flush=True)
            return self.s.json_response(503, {"error": "Could not save or load the library. Try again."})

    async def _api(self, method, path, headers, body, user):
        user_id = user["id"]
        token = self.s.bearer(headers)
        data = {}
        if method in ("POST", "PUT"):
            try:
                data = json.loads(body.decode("utf-8") or "{}")
            except (json.JSONDecodeError, UnicodeDecodeError):
                fail(400, "Invalid request.")
            if not isinstance(data, dict):
                fail(400, "Invalid request.")

        queue_match = re.fullmatch(r"/rooms/([A-Za-z0-9]+)/queue", path)
        if queue_match:
            return await self.queue_api(method, queue_match.group(1), user, token, data)

        if path == "/library" and method == "GET":
            warning = await self.sync_catalog(user, token)
            self.sync_uploads(user_id)
            return self.s.json_response(200, self.library_payload(user_id, warning, user))

        if path == "/library/preferences" and method == "POST":
            value = boolean(data.get("autoNextEpisode"), "Automatic next episode")
            with self.tx():
                self.run(
                    """INSERT INTO library_preferences(user_id,auto_next_episode) VALUES(?,?)
                       ON CONFLICT(user_id) DO UPDATE SET auto_next_episode=excluded.auto_next_episode""",
                    (user_id, int(value)),
                )
            await self.changed(user_id)
            return self.s.json_response(200, {"preferences": self.preferences(user_id)})

        if path == "/library/images" and method == "POST":
            try:
                image = data.get("image") or ""
                raw = base64.b64decode(image.split(",", 1)[-1], validate=True)
            except Exception:
                fail(400, "Could not read that image.")
            if len(raw) < 32 or len(raw) > 1_000_000 or raw[:2] != b"\xff\xd8":
                fail(400, "Use a JPEG image under 1 MB.")
            image_id = uid()
            self.images.mkdir(parents=True, exist_ok=True)
            target = self.images / f"{image_id}.jpg"
            target.write_bytes(raw)
            try:
                with self.tx():
                    self.run("INSERT INTO library_images(id,owner_id,created_at) VALUES(?,?,?)",
                             (image_id, user_id, time.time()))
            except BaseException:
                target.unlink(missing_ok=True)
                raise
            return self.s.json_response(201, {"image": f"image:{image_id}"})

        image_match = re.fullmatch(r"/library/images/([a-f0-9]{24})", path)
        if image_match and method == "GET":
            image_id = image_match.group(1)
            target = self.images / f"{image_id}.jpg"
            if not self.image_access(user_id, image_id) or not target.is_file():
                fail(404, "Image not found.")
            return self.s.bytes_response(200, target.read_bytes(), "image/jpeg")

        if path == "/library/media" and method == "POST":
            await self.sync_catalog(user, token)
            self.sync_uploads(user_id)
            kind = data.get("type", "video")
            if kind not in TYPES:
                fail(400, "Choose a valid media type.")
            source = None
            if data.get("fromRoom"):
                room = self.member_room(str(data["fromRoom"]), user_id)
                source = room.get("source")
                if not source_key(source):
                    fail(400, "The current room video cannot be added to the library.")
            elif kind in PLAYABLE:
                if data.get("mediaId"):
                    mid = self.media(user_id, data["mediaId"])["id"]
                    with self.tx():
                        item = self.save_metadata(user_id, mid, data)
                    await self.changed(user_id)
                    return self.s.json_response(200, {"media": item})
                if data.get("downloadedId"):
                    media_id = text(data.get("downloadedId"), "Downloaded media", 80, required=True)
                    if not re.fullmatch(r"[a-f0-9-]{36}", media_id) or not self.downloaded_item(media_id, user):
                        fail(404, "This downloaded media is no longer available.")
                    source = {"kind": "downloaded", "mediaId": media_id}
                    existing = self.find_source(source)
                    if existing and self.media(user_id, existing["id"], required=False):
                        return self.s.json_response(200, {"media": self.media(user_id, existing["id"]), "existing": True})
                else:
                    link = text(data.get("url"), "Video link", 4000, required=True)
                    existing = self.find_source({"kind": "link", "url": link})
                    if existing and self.media(user_id, existing["id"], required=False):
                        return self.s.json_response(200, {"media": self.media(user_id, existing["id"]), "existing": True})
                    try:
                        source = await asyncio.to_thread(self.s.probe_link, link)
                    except ValueError as error:
                        fail(400, str(error))
                    except Exception:
                        fail(400, "Could not open that video link.")

            with self.tx():
                if source:
                    mid = self.ensure_source(source, user_id, visible=True)
                    if not mid:
                        fail(404, "This media item is not available in your library.")
                    if data.get("fromRoom") and not data.get("edit"):
                        item = self.media(user_id, mid)
                    else:
                        item = self.save_metadata(user_id, mid, data, creating=True)
                else:
                    mid = uid()
                    title = text(data.get("title"), "Title", 200, required=True)
                    self.run(
                        """INSERT INTO media_items(id,source_kind,owner_id,media_type,title,added_at)
                           VALUES(?,'none',?,?,?,?)""",
                        (mid, user_id, kind, title, time.time()),
                    )
                    self.grant(user_id, mid)
                    item = self.save_metadata(user_id, mid, data, creating=True)
            await self.changed(user_id)
            return self.s.json_response(201, {"media": item})

        media_match = re.fullmatch(r"/library/media/([A-Za-z0-9_-]+)", path)
        if media_match:
            mid = media_match.group(1)
            if method == "GET":
                return self.s.json_response(200, {"media": self.media(user_id, mid)})
            if method == "POST":
                with self.tx():
                    if data.get("action") == "delete":
                        result = self.remove_media(user_id, mid)
                    else:
                        result = {"media": self.save_metadata(user_id, mid, data)}
                await self.changed(user_id)
                return self.s.json_response(200, result)

        if path == "/library/progress" and method == "POST":
            with self.tx():
                mid = self.progress_media(user_id, data)
                if not mid:
                    return self.s.json_response(200, {"ignored": True})
                if not data.get("roomId"):
                    item = self.media(user_id, mid)
                    if item["type"] not in PLAYABLE:
                        fail(400, "Progress is tracked for individual videos and episodes.")
                position = number(data.get("position", 0), "Position", 0, 1_000_000)
                duration = number(data.get("duration", 0), "Duration", 0, 1_000_000)
                completed = data.get("completed")
                if completed is not None:
                    completed = boolean(completed, "Completed")
                self.record_progress(user_id, mid, position, duration, completed)
                if data.get("roomId"):
                    room = self.s.rooms.get(str(data["roomId"]))
                    if room:
                        self.remember_playlist(room)
            return self.s.json_response(200, {"ok": True})

        if path == "/library/import-history" and method == "POST":
            await self.sync_catalog(user, token)
            entries = data.get("entries")
            if not isinstance(entries, list) or len(entries) > 20:
                fail(400, "Invalid watch history.")
            with self.tx():
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    kind = entry.get("kind")
                    if kind == "library":
                        source = {"kind": "library", "itemId": str(entry.get("itemId") or "")}
                    elif kind == "link":
                        url = str(entry.get("url") or "")
                        parsed = urllib.parse.urlparse(url)
                        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
                            continue
                        source = {"kind": "link", "url": url, "playback": self.s.media_kind(url) or "file"}
                    else:
                        continue
                    position = number(entry.get("position") or 0, "Position", 0, 1_000_000)
                    duration = number(entry.get("duration") or 0, "Duration", 0, 1_000_000)
                    mid = self.ensure_source(source, user_id, visible=True)
                    if not mid or not self.media(user_id, mid, required=False):
                        continue
                    at = number(entry.get("at") or 0, "Date", 0, 10_000_000_000_000) / 1000
                    self.run(
                        """INSERT OR IGNORE INTO user_media_progress
                           (user_id,media_id,position,duration,completed,updated_at)
                           VALUES(?,?,?,?,0,?)""",
                        (user_id, mid, position, duration, at),
                    )
                    if kind == "link" and entry.get("title"):
                        row = self.one("SELECT customized FROM user_media WHERE user_id=? AND media_id=?", (user_id, mid))
                        if row and not row["customized"]:
                            self.save_metadata(user_id, mid, {"title": str(entry["title"])[:200]})
            return self.s.json_response(200, {"ok": True})

        saved_match = re.fullmatch(r"/library/saved-queues/([A-Za-z0-9]+)", path)
        if saved_match and method == "POST":
            with self.tx():
                deleted = self.run(
                    "DELETE FROM room_queues WHERE room_id=? AND host_id=? AND state='saved'",
                    (saved_match.group(1), user_id),
                ).rowcount
                if not deleted:
                    fail(404, "Saved queue not found.")
            return self.s.json_response(200, {"ok": True})

        group_match = re.fullmatch(r"/library/(playlists|collections)(?:/([A-Za-z0-9]+))?", path)
        if group_match:
            kind, gid = group_match.groups()
            table, _, _ = self.group_tables(kind)
            if not gid and method == "GET":
                groups = [self.group(user_id, kind, r["id"]) for r in self.all(
                    f"SELECT id FROM {table} WHERE owner_id=? ORDER BY updated_at DESC", (user_id,))]
                return self.s.json_response(200, {kind: groups})
            if not gid and method == "POST":
                name = text(data.get("name"), "Name", 80, required=True)
                description = text(data.get("description"), "Description", 1000)
                with self.tx():
                    count = self.one(f"SELECT COUNT(*) AS n FROM {table} WHERE owner_id=?", (user_id,))["n"]
                    if count >= 200:
                        fail(400, "You have reached the limit of 200 lists.")
                    gid = uid()
                    now = time.time()
                    self.run(f"INSERT INTO {table}(id,owner_id,name,description,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                             (gid, user_id, name, description, now, now))
                    if data.get("mediaIds") or data.get("collectionId"):
                        self.add_to_group(user_id, kind, gid, data)
                    result = {"group": self.group(user_id, kind, gid)}
                await self.changed(user_id)
                return self.s.json_response(201, result)
            if gid and method == "GET":
                return self.s.json_response(200, {"group": self.group(user_id, kind, gid)})
            if gid and method == "POST":
                with self.tx():
                    result = self.group_action(user_id, kind, gid, data)
                await self.changed(user_id)
                return self.s.json_response(200, result)

        fail(404, "Not found.")

    async def changed(self, user_id):
        await self.s.send_to_user(user_id, {"type": "library-changed"})

    def room_closed(self, room, explicit=False):
        q = self.queue_row(room["id"])
        if not q:
            return
        with self.tx():
            if explicit or not self.queue_items(room["id"]):
                self.run("DELETE FROM room_queues WHERE room_id=?", (room["id"],))
            else:
                playback = self.s.current_playback(room)
                self.run(
                    """UPDATE room_queues SET state='saved',position=?,paused=1,current_source=?,updated_at=?
                       WHERE room_id=?""",
                    (playback["position"], json.dumps(room.get("source")) if room.get("source") else None,
                     time.time(), room["id"]),
                )
                # Keep a bounded set of saved queues per host.
                old = self.all(
                    """SELECT room_id FROM room_queues WHERE host_id=? AND state='saved'
                       ORDER BY updated_at DESC LIMIT -1 OFFSET 10""", (q["host_id"],))
                for row in old:
                    self.run("DELETE FROM room_queues WHERE room_id=?", (row["room_id"],))

    def restore_rooms(self):
        # 'saved' rows are private legacy queue snapshots, not public rooms.
        # A restart ends live sessions, not ownership or the room itself.
        self.run("DELETE FROM room_queue_members WHERE room_id IN (SELECT room_id FROM room_queues WHERE state='active')")
        for q in self.all("SELECT * FROM room_queues WHERE state='active' ORDER BY room_id"):
            room_id = q["room_id"]
            if room_id in self.s.rooms:
                continue
            source = json.loads(q["current_source"]) if q["current_source"] else None
            if source and source.get("kind") == "upload":
                # Uploads do not survive a service restart.
                source = None
            host = q["host_id"]
            messages = self.all("SELECT payload FROM room_messages WHERE room_id=? ORDER BY message_id", (room_id,))
            permissions = self.all("SELECT user_id,grants FROM room_permissions WHERE room_id=?", (room_id,))
            schedule = self.one("SELECT payload FROM room_schedules WHERE room_id=?", (room_id,))
            access = self.one("SELECT private, allowed FROM room_access WHERE room_id=?", (room_id,))
            self.s.rooms[room_id] = {
                "id": room_id, "name": q["room_name"], "hostId": host, "members": [],
                "_permissions": {row["user_id"]: json.loads(row["grants"]) for row in permissions},
                "source": source, "sourceVersion": q["source_version"],
                "playbackVersion": 0,
                "playback": {"paused": True, "position": q["position"] if source else 0, "at": time.time(), "by": host},
                "messages": [json.loads(row["payload"]) for row in messages],
                "private": bool(access["private"]) if access else False,
                "allowed": json.loads(access["allowed"]) if access else [],
            }
            if schedule:
                room = self.s.rooms[room_id]
                room["schedule"] = json.loads(schedule["payload"])
                if room["schedule"]["state"] == "running" and source and not q["paused"]:
                    # Keep the scheduled clock running across a restart.
                    room["playback"] = {"paused": False, "position": q["position"], "at": q["updated_at"], "by": host}

    async def tick(self):
        now = time.time()
        for room in list(self.s.rooms.values()):
            if room.get("schedule"):
                await self.tick_schedule(room, now)
                if self.s.rooms.get(room["id"]) is not room:
                    continue
                if (room.get("schedule") or {}).get("state") == "running":
                    q = self.queue_row(room["id"])
                    if q and not room["playback"]["paused"] and now - q["updated_at"] >= 10:
                        self.save_playback(room)
                    continue
            if not room["members"] or room["playback"]["paused"]:
                continue
            q = self.queue_row(room["id"])
            if not q:
                continue
            transition = None
            changed = False
            duration = self.duration(room)
            playback = self.s.current_playback(room)
            if (
                room.get("source") and not q["ended"] and duration > 0
                and not playback.get("paused")
                and playback["position"] >= duration + 3
                and self.queue_items(room["id"])
            ):
                snapshot = {key: room.get(key) for key in
                            ("source", "sourceVersion", "playbackVersion", "playback", "_sourceRequest")}
                try:
                    with self.tx():
                        changed, transition = self.complete(room, room["hostId"])
                        if transition:
                            self.apply_source(room, transition[0], room["hostId"], transition[1])
                            self.remember_playlist(room)
                            self.save_room(room)
                except Exception:
                    if transition:
                        room.update(snapshot)
                    raise
                await self.publish(room, changed=changed)
            elif now - q["updated_at"] >= 10:
                self.save_playback(room)

    async def monitor(self):
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as error:
                print(f"Queue monitor error: {type(error).__name__}: {error}", flush=True)
            await asyncio.sleep(1)

    def start(self):
        self.restore_rooms()
        if not self.task:
            self.task = asyncio.create_task(self.monitor())

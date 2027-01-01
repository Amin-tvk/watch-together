#!/usr/bin/env python3
"""Tests for private media organization and synchronized room queues."""

import asyncio
import json
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))


class MediaLibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="watch-library-test-")
        source = (SERVER / "watch_social.py").read_text()
        source = source.replace('DATA = Path("/opt/watch/social/data")',
                                f"DATA = Path({str(Path(self.temp.name) / 'data')!r})")
        self.s = types.ModuleType("watch_library_test")
        self.s.__file__ = str(SERVER / "watch_social.py")
        sys.modules[self.s.__name__] = self.s
        exec(compile(source, self.s.__file__, "exec"), self.s.__dict__)
        self.catalog = [
            {"Id": "m1", "Name": "Watch Test", "Type": "Movie", "RunTimeTicks": 100 * 10_000_000,
             "Genres": ["Drama"], "ProductionYear": 2024},
            {"Id": "m2", "Name": "Watch Quality", "Type": "Movie", "RunTimeTicks": 80 * 10_000_000},
            {"Id": "m3", "Name": "Third Test", "Type": "Movie", "RunTimeTicks": 60 * 10_000_000},
            {"Id": "show", "Name": "Test Series", "Type": "Series"},
            {"Id": "s2", "Name": "Season 2", "Type": "Season", "SeriesId": "show", "IndexNumber": 2},
            {"Id": "s1", "Name": "Season 1", "Type": "Season", "SeriesId": "show", "IndexNumber": 1},
            {"Id": "e3", "Name": "Episode 3", "Type": "Episode", "SeriesId": "show", "SeasonId": "s2",
             "IndexNumber": 1, "RunTimeTicks": 50 * 10_000_000},
            {"Id": "e2", "Name": "Episode 2", "Type": "Episode", "SeriesId": "show", "SeasonId": "s1",
             "IndexNumber": 2, "RunTimeTicks": 50 * 10_000_000},
            {"Id": "e1", "Name": "Episode 1", "Type": "Episode", "SeriesId": "show", "SeasonId": "s1",
             "IndexNumber": 1, "RunTimeTicks": 50 * 10_000_000},
        ]

        def jellyfin(path, method="GET", body=None, token=None):
            users = {"a": "a", "b": "b", "c": "c"}
            if path == "/Users/Me":
                return (200, {"Id": users[token], "Name": token}) if token in users else (401, None)
            if "/Items?" in path:
                items = self.catalog if token != "c" else self.catalog[:1]
                return 200, {"Items": items}
            return 404, None

        self.s.jellyfin = jellyfin
        self.s.probe_link = lambda url: {"kind": "link", "url": url, "title": "Link", "playback": "file"}
        self.events = []

        async def broadcast_room(room, payload):
            self.events.append((room["id"], json.loads(json.dumps(payload))))

        async def noop(*args, **kwargs):
            pass

        self.s.broadcast_room = broadcast_room
        self.s.publish_rooms = noop
        self.loop = asyncio.new_event_loop()
        for rid, members in (("r1", ["a", "b"]), ("r2", ["c"])):
            self.s.rooms[rid] = {
                "id": rid, "name": rid, "hostId": members[0], "members": list(members),
                "source": None, "sourceVersion": 0, "playbackVersion": 0,
                "playback": {"paused": True, "position": 0, "at": time.time(), "by": members[0]},
                "messages": [],
            }
        self.req("GET", "/library")

    def tearDown(self):
        if self.s.library:
            self.s.library.db.close()
        self.loop.close()
        self.temp.cleanup()

    def req(self, method, path, data=None, user="a", status=None):
        headers = {"authorization": f"Bearer {user}"} if user else {}
        body = json.dumps(data).encode() if data is not None else b""
        raw = self.loop.run_until_complete(self.s.handle_api(method, path, headers, body))
        head, payload = raw.split(b"\r\n\r\n", 1)
        code = int(head.split(b" ")[1])
        result = json.loads(payload)
        if status is None:
            self.assertIn(code, (200, 201), (path, code, result))
        else:
            self.assertEqual(code, status, (path, code, result))
        return result

    def create(self, kind="playlists", name="Favorites", user="a", **extra):
        return self.req("POST", f"/library/{kind}", {"name": name, **extra}, user=user)["group"]

    def action(self, group, action, user="a", status=None, **data):
        return self.req("POST", f"/library/{group['kind']}/{group['id']}",
                        {"action": action, **data}, user=user, status=status)

    def queue(self, action, user="a", room="r1", status=None, **data):
        return self.req("POST", f"/rooms/{room}/queue", {"action": action, **data}, user=user, status=status)

    def end(self, user="a"):
        room = self.s.rooms["r1"]
        duration = self.s.library.duration(room)
        room["playback"] = {"paused": False, "position": duration, "at": time.time(), "by": user}
        q = self.s.library.queue_state(room)
        return self.queue("ended", user=user, sourceVersion=room["sourceVersion"], entryId=q["currentId"])

    def test_playlists_collections_and_privacy(self):
        p1 = self.create(name="Favorites", mediaIds=["jf-m1", "jf-m2", "jf-m3"])
        p2 = self.create(name="Weekend", mediaIds=["jf-m1"])
        self.assertEqual(p1["items"][0]["mediaId"], p2["items"][0]["mediaId"])
        duplicate = self.action(p1, "add", mediaIds=["jf-m1"])
        self.assertEqual(duplicate["added"], 0)
        order = [e["id"] for e in reversed(p1["items"])]
        changed = self.action(p1, "reorder", order=order, version=p1["version"])["group"]
        self.assertEqual([e["id"] for e in changed["items"]], order)
        self.action(p1, "reorder", order=order, version=p1["version"], status=409)
        self.action(p1, "update", name="Renamed", repeat="all")
        self.req("GET", f"/library/playlists/{p1['id']}", user="b", status=404)
        self.action(p1, "delete", user="b", status=404)
        self.req("GET", "/library", user=None, status=401)

        c = self.create("collections", "Collection", mediaIds=["jf-m1", "jf-show"])
        c = self.action(c, "update", name="Best", coverMediaId="jf-m1")["group"]
        self.assertEqual(c["name"], "Best")
        self.action(c, "add", mediaIds=["jf-e1"], status=400)
        self.req("GET", f"/library/collections/{c['id']}", user="b", status=404)
        added = self.action(p2, "add", collectionId=c["id"])["group"]
        self.assertEqual(len(added["items"]), 4)

        self.queue("start", playlistId=p1["id"])
        self.action(p1, "delete")
        lib = self.req("GET", "/library")
        self.assertTrue(any(m["id"] == "jf-m1" for m in lib["media"]))
        self.assertEqual(len(self.s.rooms["r1"] and self.s.library.queue_items("r1")), 3)
        count = self.s.library.one("SELECT COUNT(*) AS n FROM media_items WHERE source_key='m1'")["n"]
        self.assertEqual(count, 1)

    def test_room_permissions_owner_only_and_room_scoped(self):
        path = "/rooms/r1/permissions"
        grants = {**self.s.ROOM_GRANTS, "media": False, "playback": False}
        body = {"userId": "b", "permissions": grants}
        self.req("POST", path, body, user="b", status=403)
        for invalid in ({"userId": "a"}, {"userId": "c"}, {"permissions": {"chat": True}},
                        {"permissions": {**grants, "admin": True}}, {"permissions": {**grants, "chat": 1}}):
            self.req("POST", path, {**body, **invalid}, status=400)
        state = self.req("POST", path, body)["room"]
        self.assertEqual(state["members"][1]["permissions"], grants)
        self.assertTrue(state["members"][1]["customPermissions"])
        self.assertNotIn("permissions", self.s.room_summary(self.s.rooms["r1"]))
        self.req("POST", path, {**body, "version": 0}, status=409)
        self.req("GET", "/rooms/r1/queue", user="b")
        self.queue("add", user="b", mediaIds=["jf-m1"], status=403)
        self.queue("clear", user="b", status=403)
        link = {"url": "https://example.org/movie.mp4"}
        self.req("POST", "/rooms/r1/source", link, user="b", status=403)
        self.req("POST", "/rooms/r1/source", link)
        self.req("POST", "/rooms/r2/join", user="b")
        self.req("POST", "/rooms/r2/source", link, user="b")
        self.req("POST", "/rooms/r1/join", user="b")
        self.req("POST", "/rooms/r1/source", link, user="b", status=403)

    def test_room_defaults_and_overrides_survive_restart(self):
        path = "/rooms/r1/permissions"
        defaults = {**self.s.ROOM_GRANTS, "chat": False}
        self.req("POST", path, {"userId": "b", "permissions": self.s.ROOM_GRANTS})
        self.req("POST", path, {"userId": None, "permissions": defaults})
        self.s.rooms.clear()
        self.s.library.restore_rooms()
        for user in "abc":
            self.req("POST", "/rooms/r1/join", user=user)
        room = self.s.rooms["r1"]
        self.assertTrue(self.s.room_allows(room, "a", "chat"))
        self.assertTrue(self.s.room_allows(room, "b", "chat"))
        self.assertFalse(self.s.room_allows(room, "c", "chat"))
        self.req("POST", path, {"userId": "b", "permissions": None})
        self.assertFalse(self.s.room_allows(room, "b", "chat"))
        self.req("POST", "/rooms/r1/close")
        self.assertFalse(self.s.library.all("SELECT * FROM room_permissions WHERE room_id='r1'"))

    def test_scheduled_playback_runs_without_members(self):
        path = "/rooms/r1/schedule"
        start = time.time() + 60
        self.req("POST", path, {"startAt": start}, status=400)
        self.queue("start", mediaIds=["jf-m1", "jf-m2"])
        self.req("POST", path, {"startAt": start}, user="b", status=403)
        self.req("POST", path, {"startAt": time.time() - 10}, status=400)
        self.req("POST", path, {"startAt": start, "repeat": "hourly"}, status=400)
        state = self.req("POST", path, {"startAt": start})["room"]
        self.assertEqual(state["schedule"]["state"], "pending")
        self.assertTrue(state["playback"]["paused"])
        for user in "ab":
            self.req("POST", "/rooms/r1/leave", user=user)
        room = self.s.rooms["r1"]
        room["schedule"]["startAt"] = time.time() - 20
        self.loop.run_until_complete(self.s.library.tick())
        self.assertEqual(room["schedule"]["state"], "running")
        self.assertFalse(room["playback"]["paused"])
        self.assertGreaterEqual(self.s.current_playback(room)["position"], 19)

        self.req("POST", "/rooms/r1/join", user="b")
        self.req("POST", "/rooms/r1/leave", user="b")
        self.assertFalse(room["playback"]["paused"])

        self.s.rooms.clear()
        self.s.library.restore_rooms()
        room = self.s.rooms["r1"]
        self.assertFalse(room["playback"]["paused"])
        self.assertGreaterEqual(self.s.current_playback(room)["position"], 19)

        room["playback"]["at"] -= 100
        self.loop.run_until_complete(self.s.library.tick())
        self.assertEqual(room["source"]["itemId"], "m2")
        self.assertFalse(room["playback"]["paused"])
        room["playback"]["at"] -= 100
        self.loop.run_until_complete(self.s.library.tick())
        self.assertTrue(room["playback"]["paused"])
        self.assertNotIn("schedule", room)

    def test_repeating_schedule_and_cancel(self):
        self.req("POST", "/rooms/r1/source", {"url": "https://example.org/movie.mp4"})
        path = "/rooms/r1/schedule"
        self.req("POST", path, {"startAt": time.time() + 60, "repeat": "daily", "duration": 30})
        room = self.s.rooms["r1"]
        room["schedule"]["startAt"] = time.time() - 40
        for user in "ab":
            self.req("POST", "/rooms/r1/leave", user=user)
        self.loop.run_until_complete(self.s.library.tick())
        self.loop.run_until_complete(self.s.library.tick())
        self.assertEqual(room["schedule"]["state"], "pending")
        self.assertGreater(room["schedule"]["startAt"], time.time() + 86000)
        self.assertTrue(room["playback"]["paused"])
        state = self.req("POST", path, {"startAt": None})["room"]
        self.assertIsNone(state["schedule"])

    def test_queue_sync_completion_and_permissions(self):
        p = self.create(mediaIds=["jf-m1", "jf-m2"])
        c = self.create("collections", "More", mediaIds=["jf-m3"])
        started = self.queue("start", playlistId=p["id"])["room"]
        self.assertFalse(started["playback"]["paused"])
        self.queue("add", user="b", collectionId=c["id"], status=404)
        self.queue("add", user="a", collectionId=c["id"])
        q = self.req("GET", "/rooms/r1/queue", user="b")["queue"]
        self.assertEqual([i["mediaId"] for i in q["items"]], ["jf-m1", "jf-m2", "jf-m3"])
        self.req("GET", "/rooms/r1/queue", user="c", status=403)
        self.queue("clear", user="c", status=403)

        self.action(p, "remove", entryId=p["items"][1]["id"])
        self.assertEqual(len(self.s.library.queue_items("r1")), 3)

        upcoming = [i["id"] for i in q["items"] if i["status"] == "upcoming"]
        self.queue("reorder", version=q["version"], order=list(reversed(upcoming)))
        self.queue("reorder", user="b", version=q["version"], order=upcoming, status=409)

        version = self.s.rooms["r1"]["sourceVersion"]
        self.queue("ended", sourceVersion=version, status=409)
        ended = self.end()
        self.assertEqual(ended["room"]["source"]["itemId"], "m3")
        duplicate = self.queue("ended", user="b", sourceVersion=version)
        self.assertTrue(duplicate["ignored"])
        self.assertEqual(self.s.rooms["r1"]["source"]["itemId"], "m3")

        self.queue("settings", repeat="one")
        repeated = self.end()
        self.assertEqual(repeated["room"]["source"]["itemId"], "m3")
        self.queue("settings", repeat="all")
        self.end()
        self.assertEqual(self.s.rooms["r1"]["source"]["itemId"], "m2")
        self.end()
        self.assertEqual(self.s.rooms["r1"]["source"]["itemId"], "m1")

        q = self.s.library.queue_state(self.s.rooms["r1"])
        self.queue("remove", entryId=q["items"][-1]["id"])
        self.queue("clear")
        self.assertEqual(self.s.library.queue_state(self.s.rooms["r1"])["items"], [])
        self.assertTrue(any(e[1]["type"] == "room" for e in self.events))

    def test_series_progress_and_custom_media(self):
        started = self.queue("start", mediaIds=["jf-show"], series=True, resume=True)["room"]
        self.assertEqual([i["mediaId"] for i in started["queue"]["items"]], ["jf-e1", "jf-e2", "jf-e3"])
        self.assertFalse(started["queue"]["autoAdvance"])
        ended = self.end()["room"]
        self.assertEqual(ended["source"]["itemId"], "e1")
        self.assertTrue(ended["queue"]["ended"])
        self.queue("next", sourceVersion=ended["sourceVersion"])
        self.assertEqual(self.s.rooms["r1"]["source"]["itemId"], "e2")

        self.req("POST", "/library/progress", {"mediaId": "jf-e2", "position": 12, "duration": 50})
        lib = self.req("GET", "/library")
        e2 = next(m for m in lib["media"] if m["id"] == "jf-e2")
        self.assertEqual(e2["progress"]["position"], 12)
        other = self.req("GET", "/library", user="b")
        self.assertEqual(next(m for m in other["media"] if m["id"] == "jf-e2")["progress"]["position"], 0)

        show = self.req("POST", "/library/media", {"type": "series", "title": "My Show"})["media"]
        season = self.req("POST", "/library/media", {"type": "season", "title": "Season 1", "parentId": show["id"], "number": 1})["media"]
        ep = self.req("POST", "/library/media", {
            "type": "episode", "title": "Pilot", "parentId": season["id"], "number": 1,
            "url": "https://example.com/test.mp4", "tags": ["test"],
        })["media"]
        self.req("POST", "/library/media", {
            "type": "episode", "title": "Duplicate", "parentId": season["id"], "number": 1,
            "url": "https://example.com/other.mp4",
        }, status=409)
        self.req("GET", f"/library/media/{ep['id']}", user="b", status=404)
        self.req("POST", "/library/media", {"type": "episode", "title": "Bad", "parentId": show["id"],
                                           "url": "https://example.com/bad.mp4"}, status=400)
        self.req("GET", "/library", user="c")
        self.queue("add", user="c", room="r2", mediaIds=["jf-m2"], status=404)

    def test_persistence_and_server_advance(self):
        p = self.create(mediaIds=["jf-m1", "jf-m2"])
        self.queue("start", playlistId=p["id"])
        room = self.s.rooms["r1"]
        room["playback"] = {"paused": False, "position": 104, "at": time.time(), "by": "a"}
        self.loop.run_until_complete(self.s.library.tick())
        self.assertEqual(room["source"]["itemId"], "m2")

        with self.s.library.tx():
            self.s.library.save_room(room)
        self.s.library.db.close()
        self.s.library = None
        self.s.rooms.clear()
        lib = self.s.get_library()
        lib.restore_rooms()
        restored = self.s.rooms["r1"]
        self.assertEqual(restored["source"]["itemId"], "m2")
        self.assertTrue(restored["playback"]["paused"])
        self.assertEqual(len(lib.queue_items("r1")), 2)

        lib.room_closed(restored)
        self.s.rooms.pop("r1")
        saved = self.req("GET", "/library")["savedQueues"]
        self.assertEqual(saved[0]["roomId"], "r1")
        self.s.rooms["r3"] = {
            "id": "r3", "name": "New", "hostId": "a", "members": ["a"], "source": None,
            "sourceVersion": 0, "playbackVersion": 0,
            "playback": {"paused": True, "position": 0, "at": time.time(), "by": "a"}, "messages": [],
        }
        result = self.queue("restore", room="r3", savedRoomId="r1")
        self.assertEqual(result["room"]["source"]["itemId"], "m2")

    def test_rooms_survive_switch_leave_and_restart(self):
        self.s.rooms.clear()
        first = self.req("POST", "/rooms", {"name": "Friday", "url": "https://example.com/test.mp4"})["room"]["id"]
        self.s.rooms[first]["playback"].update(paused=False, position=20, at=time.time() - 2)
        for i in range(82):
            self.s.library.save_message(first, {"id": str(i), "text": f"message {i}"})
        second = self.req("POST", "/rooms", {"name": "Saturday"})["room"]["id"]
        self.queue("start", room=second, mediaIds=["jf-m1", "jf-m2"])
        third = self.req("POST", "/rooms", {"name": "Sunday"})["room"]["id"]
        listing = self.req("GET", "/rooms", user="b")["rooms"]
        self.assertEqual([(r["id"], r["memberCount"]) for r in listing], [(third, 1), (second, 0), (first, 0)])
        self.assertTrue(all(r["hostId"] == "a" and "messages" not in r and "source" not in r for r in listing))
        self.assertEqual(self.s.user_room("a")["id"], third)
        self.req("POST", f"/rooms/{third}/leave")
        self.assertIsNone(self.s.user_room("a"))
        position = self.s.rooms[first]["playback"]["position"]
        self.assertGreaterEqual(position, 22)
        self.assertTrue(self.s.rooms[first]["playback"]["paused"])
        self.s.library.db.close()
        self.s.library = None
        self.s.rooms.clear()
        library = self.s.get_library()
        library.restore_rooms()
        self.assertEqual(set(self.s.rooms), {first, second, third})
        self.assertTrue(all(not r["members"] for r in self.s.rooms.values()))
        self.assertIsNone(self.s.rooms[third]["source"])
        self.s.rooms[second]["playback"]["at"] -= 1000
        self.loop.run_until_complete(library.tick())
        resumed = self.req("POST", f"/rooms/{second}/join")["room"]
        self.assertTrue(resumed["playback"]["paused"])
        self.assertEqual(resumed["source"]["itemId"], "m1")
        self.assertEqual(len(resumed["queue"]["items"]), 2)
        restored = self.req("POST", f"/rooms/{first}/join")["room"]
        self.assertEqual(restored["source"]["kind"], "link")
        self.assertEqual(restored["playback"]["position"], position)
        self.assertEqual(restored["messages"][-1]["text"], "message 81")
        self.assertEqual(len(self.s.rooms[first]["messages"]), 80)

    def test_creator_keeps_ownership_and_can_delete_from_another_room(self):
        self.s.rooms.clear()
        first = self.req("POST", "/rooms", {"name": "Shared"})["room"]["id"]
        self.req("POST", f"/rooms/{first}/join", user="b")
        self.queue("start", room=first, mediaIds=["jf-m1"])
        self.s.library.save_message(first, {"id": "1", "text": "test"})
        second = self.req("POST", "/rooms", {"name": "Other"})["room"]["id"]
        self.assertEqual(self.s.rooms[first]["hostId"], "a")
        self.assertEqual(self.s.rooms[first]["members"], ["b"])
        self.assertFalse(self.s.rooms[first]["playback"]["paused"])
        self.req("POST", f"/rooms/{first}/close", user="b", status=403)
        self.req("POST", f"/rooms/{first}/leave", user="b")
        self.req("POST", f"/rooms/{first}/close", user="c", status=403)
        self.req("POST", f"/rooms/{first}/close")
        self.assertIsNone(self.s.library.queue_row(first))
        self.assertFalse(self.s.library.all("SELECT * FROM room_messages WHERE room_id=?", (first,)))
        self.assertEqual(self.s.user_room("a")["id"], second)
        self.req("POST", f"/rooms/{first}/join", status=404)

    def test_downloaded_media_joins_a_playlist_and_plays(self):
        media_id = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        catalog = types.SimpleNamespace(items={
            media_id: {
                "mediaId": media_id, "title": "Part 1", "duration": 42,
                "available": True, "browserCompatible": True,
                "video": {"height": 720}, "audio": [],
            },
        })
        catalog.can_view = lambda user: True
        self.s.get_downloaded_media = lambda: catalog

        library = self.req("GET", "/library")
        self.assertEqual(library["downloaded"][0]["mediaId"], media_id)
        self.assertNotIn("url", library["downloaded"][0])
        saved = self.req("POST", "/library/media", {"type": "video", "downloadedId": media_id})["media"]
        self.assertEqual(saved["sourceKind"], "downloaded")
        self.assertEqual(saved["sourceId"], media_id)
        playlist = self.create(name="Parts", mediaIds=[saved["id"]])
        self.assertEqual(playlist["items"][0]["mediaId"], saved["id"])
        started = self.queue("start", playlistId=playlist["id"])["room"]
        self.assertEqual(started["source"]["kind"], "downloaded")
        self.assertEqual(started["source"]["mediaId"], media_id)
        self.assertEqual(started["source"]["title"], "Part 1")

        self.s.library.db.close()
        path = self.s.DATA / "library.sqlite3"
        path.unlink()
        for suffix in ("-wal", "-shm"):
            extra = path.with_name(path.name + suffix)
            if extra.exists():
                extra.unlink()
        raw = sqlite3.connect(str(path))
        raw.executescript("""
            CREATE TABLE media_items (
             id TEXT PRIMARY KEY,
             source_kind TEXT NOT NULL CHECK(source_kind IN ('library','link','upload','none')),
             source_key TEXT, owner_id TEXT, origin_room_id TEXT,
             media_type TEXT NOT NULL CHECK(media_type IN ('movie','series','season','episode','video')),
             title TEXT NOT NULL,
             description TEXT NOT NULL DEFAULT '', poster TEXT NOT NULL DEFAULT '',
             duration REAL NOT NULL DEFAULT 0, release_year INTEGER, parent_id TEXT, ordinal INTEGER,
             source_data TEXT NOT NULL DEFAULT '{}', added_at REAL NOT NULL,
             UNIQUE(source_kind, source_key)
            );
            INSERT INTO media_items(id,source_kind,source_key,media_type,title,added_at)
            VALUES('keep-1','link','https://example.com/keep.mp4','video','Keep',1);
        """)
        raw.close()
        self.s.library = None
        migrated = self.s.get_library()
        sql = migrated.one("SELECT sql FROM sqlite_master WHERE name='media_items'")["sql"]
        self.assertIn("downloaded", sql)
        self.assertEqual(migrated.one("SELECT title FROM media_items WHERE id='keep-1'")["title"], "Keep")

    def test_transaction_rolls_back(self):
        p = self.create(mediaIds=["jf-m1"])
        self.action(p, "add", mediaIds=["jf-m2", "missing"], status=404)
        result = self.req("GET", f"/library/playlists/{p['id']}")["group"]
        self.assertEqual(len(result["items"]), 1)
        with self.assertRaises(sqlite3.IntegrityError):
            with self.s.library.tx():
                self.s.library.run(
                    "INSERT INTO playlist_items(id,playlist_id,media_id,position,added_at) VALUES('x',?,'jf-m1',2,0)",
                    (p["id"],))


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Integration tests for session-based playback and retained room uploads."""

import base64
import http.server
import json
import os
import socket
import threading
import time
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from test_local_media import UploadTests, wait_for


class Client:
    def __init__(self, test, token, session=None):
        self.sock = socket.create_connection(("127.0.0.1", test.port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        path = f"/ws?token={token}"
        if session:
            path += f"&session={session}"
        self.sock.sendall((
            f"GET {path} HTTP/1.1\r\nHost: localhost\r\n"
            f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        ).encode())
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = self.sock.recv(1)
            if not chunk:
                raise AssertionError("WebSocket handshake failed")
            data += chunk
        if b" 101 " not in data:
            raise AssertionError(data)
        self.hello = self.receive(lambda m: m["type"] == "hello")

    def exact(self, count):
        data = b""
        while len(data) < count:
            chunk = self.sock.recv(count - len(data))
            if not chunk:
                raise AssertionError("WebSocket closed")
            data += chunk
        return data

    def receive(self, predicate):
        end = time.time() + 10
        while time.time() < end:
            first, second = self.exact(2)
            length = second & 127
            if length == 126:
                length = int.from_bytes(self.exact(2), "big")
            elif length == 127:
                length = int.from_bytes(self.exact(8), "big")
            message = json.loads(self.exact(length))
            if predicate(message):
                return message
        raise AssertionError("WebSocket message not received")

    def send(self, message):
        payload = json.dumps(message).encode()
        mask = os.urandom(4)
        encoded = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
        length = len(payload)
        if length < 126:
            header = bytes([0x81, 0x80 | length])
        else:
            header = bytes([0x81, 0x80 | 126]) + length.to_bytes(2, "big")
        self.sock.sendall(header + mask + encoded)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class PlaybackSyncTests(UploadTests):
    def setUp(self):
        super().setUp()
        self.clients = []
        profiles = self.social.profiles()
        for user in ("a", "b", "c"):
            profiles[user] = {"username": user, "displayName": user}
        self.social.save_json(self.social.PROFILES_PATH, profiles)

    def tearDown(self):
        for client in self.clients:
            client.close()

        async def cancel():
            for user in ("a", "b", "c"):
                self.social.cancel_leave(user)
            if self.social.library:
                self.social.library.db.close()
                self.social.library = None
        self.call(cancel())
        for room_id in list(self.social.rooms):
            if room_id not in (self.room, self.other):
                self.social.rooms.pop(room_id, None)
        super().tearDown()

    def connect(self, token="token-a", session=None):
        client = Client(self, token, session)
        self.clients.append(client)
        return client

    def api(self, action, data=None, token="token-a", room=None):
        status, _, body = self.request(
            "POST", f"/rooms/{room or self.room}/{action}",
            token=token, json_body={} if data is None else data,
        )
        return status, json.loads(body or b"{}")

    def select(self, item="library-test", token="token-a"):
        return self.api("source", {"itemId": item, "title": item}, token=token)

    def test_pin_room_stays_on_the_profile(self):
        status, _, body = self.request("POST", "/rooms", token="token-b", json_body={"name": "Pinned night"})
        self.assertEqual(status, 201, body)
        room_id = json.loads(body)["room"]["id"]
        status, _, body = self.request(
            "POST", "/me/pins", token="token-a", json_body={"roomId": room_id, "pinned": True},
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["pins"], [room_id])
        status, _, body = self.request("GET", "/me", token="token-a")
        self.assertEqual(json.loads(body)["pins"], [room_id])
        status, _, body = self.request(
            "POST", "/me/pins", token="token-a", json_body={"roomId": room_id, "pinned": False},
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["pins"], [])
        self.assertEqual(self.api("close", token="token-b", room=room_id)[0], 200)

    def test_admin_can_control_any_room(self):
        previous_user = os.environ.get("WATCH_ADMIN_USER")
        previous_password = os.environ.get("WATCH_ADMIN_PASSWORD")
        os.environ["WATCH_ADMIN_USER"] = "alice"
        os.environ["WATCH_ADMIN_PASSWORD"] = "test-admin"
        try:
            status, _, body = self.request(
                "POST", "/rooms", token="token-b",
                json_body={"name": "Admin night", "private": True, "allowed": []},
            )
            self.assertEqual(status, 201, body)
            room_id = json.loads(body)["room"]["id"]
            status, _, body = self.request("GET", "/me", token="token-a")
            self.assertTrue(json.loads(body)["admin"])
            status, _, body = self.request("GET", "/rooms", token="token-c")
            self.assertFalse(any(item["id"] == room_id for item in json.loads(body)["rooms"]))
            status, _, body = self.request("GET", "/rooms", token="token-a")
            self.assertTrue(any(item["id"] == room_id for item in json.loads(body)["rooms"]))
            self.assertEqual(self.api("join", token="token-a", room=room_id)[0], 200)
            grants = dict.fromkeys(self.social.ROOM_GRANTS, False)
            self.assertEqual(self.api("permissions", {"userId": "b", "permissions": grants}, room=room_id)[0], 200)
            status, _, body = self.request(
                "POST", f"/rooms/{room_id}/access", token="token-a",
                json_body={"private": True, "allowed": ["b"]},
            )
            self.assertEqual(status, 200, body)
            self.assertIn("b", self.social.rooms[room_id]["allowed"])
            self.assertEqual(self.api("close", token="token-c", room=room_id)[0], 403)
            self.assertEqual(self.api("close", token="token-a", room=room_id)[0], 200)
        finally:
            if previous_user is None:
                os.environ.pop("WATCH_ADMIN_USER", None)
            else:
                os.environ["WATCH_ADMIN_USER"] = previous_user
            if previous_password is None:
                os.environ.pop("WATCH_ADMIN_PASSWORD", None)
            else:
                os.environ["WATCH_ADMIN_PASSWORD"] = previous_password

    def test_admin_sees_last_seen_after_disconnect(self):
        previous_user = os.environ.get("WATCH_ADMIN_USER")
        previous_password = os.environ.get("WATCH_ADMIN_PASSWORD")
        os.environ["WATCH_ADMIN_USER"] = "alice"
        os.environ["WATCH_ADMIN_PASSWORD"] = "test-admin"
        bob = None
        try:
            bob = self.connect("token-b")
            bob.close()
            bob = None
            wait_for(lambda: (self.social.profiles().get("b") or {}).get("lastSeen"), 5)
            status, _, body = self.request("GET", "/profile/b", token="token-a")
            self.assertEqual(status, 200, body)
            admin_view = json.loads(body)
            self.assertFalse(admin_view["online"])
            self.assertGreater(admin_view["lastSeen"], 0)
            status, _, body = self.request("GET", "/profile/b", token="token-c")
            self.assertEqual(status, 200, body)
            self.assertNotIn("lastSeen", json.loads(body))
            status, _, body = self.request("GET", "/people", token="token-c")
            self.assertEqual(status, 200, body)
            self.assertTrue(all("lastSeen" not in person for person in json.loads(body)["people"]))
        finally:
            if bob:
                bob.close()
            if previous_user is None:
                os.environ.pop("WATCH_ADMIN_USER", None)
            else:
                os.environ["WATCH_ADMIN_USER"] = previous_user
            if previous_password is None:
                os.environ.pop("WATCH_ADMIN_PASSWORD", None)
            else:
                os.environ["WATCH_ADMIN_PASSWORD"] = previous_password

    def test_private_room_access(self):
        status, _, body = self.request(
            "POST", "/rooms", token="token-a",
            json_body={"name": "Private night", "private": True, "allowed": ["b"]},
        )
        self.assertEqual(status, 201, body)
        created = json.loads(body)["room"]
        room_id = created["id"]
        self.assertTrue(created["private"])

        status, _, body = self.request("GET", "/rooms", token="token-c")
        self.assertEqual(status, 200)
        self.assertFalse(any(item["id"] == room_id for item in json.loads(body)["rooms"]))

        status, _, body = self.request("GET", "/rooms", token="token-b")
        self.assertTrue(any(item["id"] == room_id for item in json.loads(body)["rooms"]))

        status, joined = self.api("join", token="token-c", room=room_id)
        self.assertEqual(status, 403)
        status, joined = self.api("join", token="token-b", room=room_id)
        self.assertEqual(status, 200, joined)

        status, updated = self.api("access", {"private": True, "allowed": []}, token="token-a", room=room_id)
        self.assertEqual(status, 200, updated)
        self.assertNotIn("b", [person["userId"] for person in updated["room"]["members"]])
        status, joined = self.api("join", token="token-b", room=room_id)
        self.assertEqual(status, 403)
        self.assertEqual(self.api("close", token="token-a", room=room_id)[0], 200)

    def test_revoke_live_room_permissions(self):
        source = {"kind": "link", "url": "https://example.com/test.mp4", "title": "Test", "playback": "file"}
        with mock.patch.object(self.social, "probe_link", return_value=source):
            self.assertEqual(self.api("source", {"url": source["url"]})[0], 200)
        guest = self.connect("token-b")
        guest.send({"type": "voice", "joined": True})
        guest.receive(lambda m: m["type"] == "voice" and m["joined"])
        grants = dict.fromkeys(self.social.ROOM_GRANTS, False)
        status, _ = self.api("permissions", {"userId": "b", "permissions": grants})
        self.assertEqual(status, 200)
        guest.receive(lambda m: m["type"] == "voice" and not m["joined"] and m["userId"] == "b")
        self.assertFalse(self.social.clients[guest.hello["connectionId"]]["voice"])
        for packet in ({"type": "chat", "text": "denied"},
                       {"type": "playback", "paused": True, "position": 42},
                       {"type": "voice", "joined": True}, {"type": "signal", "to": "a"}):
            guest.send(packet)
            guest.receive(lambda m: m["type"] == "permission-denied")
        room = self.social.rooms[self.room]
        self.assertFalse(room["messages"])
        self.assertNotEqual(room["playback"]["position"], 42)
        self.assertEqual(self.upload("direct.mp4", token="token-b", data=b"test")[0], 403)
        self.assertEqual(self.api("subtitles", {"name": "test.srt"}, token="token-b")[0], 403)
        grants["chat"] = True
        self.assertEqual(self.api("permissions", {"userId": "b", "permissions": grants})[0], 200)
        guest.send({"type": "chat", "text": "allowed"})
        self.assertEqual(guest.receive(lambda m: m["type"] == "chat")["message"]["text"], "allowed")

    def test_member_seek_does_not_move_room(self):
        status, payload = self.select()
        self.assertEqual(status, 200)
        version = payload["room"]["sourceVersion"]
        host = self.connect()
        guest = self.connect("token-b")
        host.send({
            "type": "playback", "paused": False, "position": 12,
            "action": "playback", "roomId": self.room, "sourceVersion": version,
        })
        host.receive(lambda m: m["type"] == "playback")
        guest.send({
            "type": "playback", "paused": False, "position": 3,
            "action": "seek", "roomId": self.room, "sourceVersion": version,
        })
        guest.receive(lambda m: m["type"] == "permission-denied" and m["action"] == "playback")
        host.send({
            "type": "playback", "paused": False, "position": 20,
            "action": "seek", "roomId": self.room, "sourceVersion": version,
        })
        moved = host.receive(lambda m: m["type"] == "playback" and m["playback"]["action"] == "seek")
        self.assertEqual(moved["playback"]["position"], 20)
        self.assertEqual(moved["playback"]["by"], "a")
        self.assertEqual(self.social.rooms[self.room]["playback"]["position"], 20)

    def test_guest_play_pause_does_not_move_the_room(self):
        status, payload = self.select()
        self.assertEqual(status, 200)
        version = payload["room"]["sourceVersion"]
        host = self.connect()
        guest = self.connect("token-b")
        host.send({
            "type": "playback", "paused": False, "position": 40,
            "action": "playback", "roomId": self.room, "sourceVersion": version,
        })
        host.receive(lambda m: m["type"] == "playback")
        guest.send({
            "type": "playback", "paused": True, "position": 3,
            "action": "playback", "roomId": self.room, "sourceVersion": version,
        })
        guest.receive(lambda m: m["type"] == "permission-denied" and m["action"] == "playback")
        playback = self.social.rooms[self.room]["playback"]
        self.assertFalse(playback["paused"])
        self.assertEqual(playback["position"], 40)
        self.assertEqual(playback["by"], "a")

    def test_granted_guest_can_seek(self):
        status, payload = self.select()
        self.assertEqual(status, 200)
        version = payload["room"]["sourceVersion"]
        grants = {**self.social.ROOM_GRANTS, "playback": True}
        self.assertEqual(self.api("permissions", {"userId": "b", "permissions": grants})[0], 200)
        host = self.connect()
        guest = self.connect("token-b")
        guest.send({
            "type": "playback", "paused": False, "position": 18,
            "action": "seek", "roomId": self.room, "sourceVersion": version,
        })
        moved = host.receive(lambda m: m["type"] == "playback" and m["playback"]["action"] == "seek")
        self.assertEqual(moved["playback"]["position"], 18)
        self.assertEqual(moved["playback"]["by"], "b")

    def test_host_leave_keeps_playing_for_the_other_viewer(self):
        status, payload = self.select()
        self.assertEqual(status, 200)
        version = payload["room"]["sourceVersion"]
        host = self.connect()
        guest = self.connect("token-b")
        self.assertEqual(self.api("join", token="token-b")[0], 200)
        host.send({
            "type": "playback", "paused": False, "position": 25,
            "action": "playback", "roomId": self.room, "sourceVersion": version,
        })
        host.receive(lambda m: m["type"] == "playback")
        self.assertEqual(self.api("leave", token="token-a")[0], 200)
        room = self.social.rooms[self.room]
        self.assertIn("b", room["members"])
        self.assertNotIn("a", room["members"])
        self.assertFalse(room["playback"]["paused"])
        time.sleep(1.1)
        self.assertGreaterEqual(self.social.current_playback(room)["position"], 26)

    def test_chat_reaction_toggles_for_the_room(self):
        host = self.connect()
        guest = self.connect("token-b")
        self.assertEqual(self.api("join", token="token-b")[0], 200)
        host.send({"type": "chat", "roomId": self.room, "text": "hello"})
        message = guest.receive(lambda m: m["type"] == "chat")["message"]
        guest.send({"type": "react", "roomId": self.room, "messageId": message["id"], "emoji": "👍"})
        reacted = host.receive(lambda m: m["type"] == "reaction")
        self.assertEqual(reacted["reactions"]["👍"], ["b"])
        guest.send({"type": "react", "roomId": self.room, "messageId": message["id"], "emoji": "👍"})
        cleared = host.receive(lambda m: m["type"] == "reaction")
        self.assertNotIn("👍", cleared["reactions"])

    def test_film_reaction_reaches_the_room(self):
        host = self.connect()
        guest = self.connect("token-b")
        self.assertEqual(self.api("join", token="token-b")[0], 200)
        guest.send({"type": "burst", "roomId": self.room, "emoji": "nope"})
        guest.send({"type": "burst", "roomId": self.room, "emoji": "😂"})
        seen = host.receive(lambda m: m["type"] == "burst")
        self.assertEqual(seen["emoji"], "😂")
        self.assertEqual(seen["userId"], "b")
        self.assertEqual(seen["roomId"], self.room)

    def test_ice_servers_stay_on_this_server(self):
        status, _, body = self.request("GET", "/ice", token=None)
        self.assertEqual(status, 401)
        status, _, body = self.request("GET", "/ice", token="token-a")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        urls = json.dumps(payload)
        self.assertIn("stun:watch.amintvk.ir:3478", urls)
        self.assertNotIn("google", urls)
        self.assertNotIn("static-auth-secret", urls)

    def test_download_activity_hides_source_links(self):
        job = self.social.clean_download_job({
            "id": "7bb74825-e2d6-42f5-9955-3146d934e51f",
            "status": "downloading",
            "filename": "movie.mkv",
            "progress_percent": 41.8,
            "url": "https://example.invalid/private-source",
            "source_url": "https://example.invalid/private-source",
        })
        self.assertEqual(job["title"], "movie.mkv")
        self.assertEqual(job["progress"], 41)
        self.assertNotIn("url", job)
        self.assertNotIn("source_url", job)
        self.assertIsNone(self.social.clean_download_job({
            "id": "7bb74825-e2d6-42f5-9955-3146d934e51f",
            "status": "completed",
            "filename": "movie.mkv",
        }))

    def test_upload_activity_is_visible_to_other_users(self):
        watcher = self.connect("token-b")
        self.assertEqual(self.api("join", token="token-b")[0], 200)
        data = (self.fixtures / "direct.mp4").read_bytes()
        sock = self.raw_upload("direct.mp4", len(data), data[:200])
        try:
            message = watcher.receive(lambda item: item.get("type") == "activity" and item.get("items"))
            upload = next(item for item in message["items"] if item.get("kind") == "upload")
            self.assertEqual(upload["roomId"], self.room)
            self.assertEqual(upload["status"], "uploading")
            self.assertEqual(upload["by"], "a")
            self.assertNotIn("url", upload)
        finally:
            sock.close()
            wait_for(lambda: not any(
                item["room"] == self.room and item["state"] == "uploading" and not item.get("retired")
                for item in self.media.items.values()
            ), 8)

    def test_viewer_progress_is_visible_to_the_host(self):
        self.assertEqual(self.select()[0], 200)
        host = self.connect()
        guest = self.connect("token-b")
        self.assertEqual(self.api("join", token="token-b")[0], 200)
        guest.send({"type": "progress", "roomId": self.room, "position": 33.5, "paused": False})
        state = host.receive(lambda m: m["type"] == "views")
        seen = {item["userId"]: item for item in state["views"]}
        self.assertEqual(seen["b"]["position"], 33.5)
        self.assertFalse(seen["b"]["paused"])
        self.assertIsInstance(seen["b"]["at"], float)
        guest.send({"type": "progress", "roomId": self.room, "position": 41, "paused": True})
        state = host.receive(lambda m: m["type"] == "views" and any(item["userId"] == "b" and item["position"] == 41 for item in m["views"]))
        seen = {item["userId"]: item for item in state["views"]}
        self.assertTrue(seen["b"]["paused"])

    def test_sync_multiple_sessions_and_reconnect(self):
        status, payload = self.select()
        self.assertEqual(status, 200)
        version = payload["room"]["sourceVersion"]
        first = self.connect()
        second = self.connect()
        other = self.connect("token-b")
        ids = {c.hello["sessionId"] for c in (first, second, other)}
        self.assertEqual(len(ids), 3)
        self.assertEqual(len({c.hello["connectionId"] for c in (first, second, other)}), 3)

        first.send({
            "type": "playback", "paused": True, "position": 4.5,
            "action": "seek", "roomId": self.room, "sourceVersion": version,
            "sessionId": second.hello["sessionId"],
        })
        for client in (first, second, other):
            message = client.receive(lambda m: m["type"] == "playback")
            self.assertEqual(message["playback"]["sessionId"], first.hello["sessionId"])
            self.assertEqual(message["playback"]["position"], 4.5)
            self.assertTrue(message["playback"]["paused"])
            self.assertEqual(message["playback"]["action"], "seek")

        session = first.hello["sessionId"]
        first.close()
        wait_for(lambda: first.hello["connectionId"] not in self.social.clients, 5)
        resumed = self.connect(session=session)
        self.assertEqual(resumed.hello["sessionId"], session)
        self.assertNotEqual(resumed.hello["connectionId"], first.hello["connectionId"])
        self.assertEqual(resumed.hello["room"]["playback"]["position"], 4.5)

        # Another account cannot resume this session.
        stolen = self.connect("token-b", session=session)
        self.assertNotEqual(stolen.hello["sessionId"], session)
        # A live session cannot be shared by two connections.
        duplicate = self.connect(session=session)
        self.assertNotEqual(duplicate.hello["sessionId"], session)

    def test_sync_repeated_selection_and_stale_events(self):
        first_status, first = self.select()
        second_status, second = self.select()
        self.assertEqual((first_status, second_status), (200, 200))
        self.assertEqual(first["room"]["source"], second["room"]["source"])
        old = first["room"]["sourceVersion"]
        new = second["room"]["sourceVersion"]
        self.assertEqual(new, old + 1)
        self.assertEqual(second["room"]["playback"]["position"], 0)
        self.assertTrue(second["room"]["playback"]["paused"])

        client = self.connect()
        client.send({"type": "playback", "paused": False, "position": 30, "sourceVersion": old})
        client.send({"type": "playback", "paused": False, "position": 40, "roomId": self.other})
        # Legacy clients may omit the new fields.
        client.send({"type": "playback", "paused": True, "position": 2})
        message = client.receive(lambda m: m["type"] == "playback")
        self.assertEqual(message["playback"]["position"], 2)
        self.assertEqual(message["playback"]["sourceVersion"], new)

    def test_sync_late_joiner_current_position(self):
        self.select()

        async def advance():
            room = self.social.rooms[self.room]
            room["playback"] = {
                "paused": False, "position": 10, "at": time.time() - 5, "by": "a",
            }
        self.call(advance())

        status, payload = self.api("join", token="token-c")
        # Carol belongs to another test room; joining switches her to this one.
        self.assertEqual(status, 200, payload)
        self.assertGreaterEqual(payload["room"]["playback"]["position"], 14.9)
        self.assertLess(payload["room"]["playback"]["position"], 17)
        client = self.connect("token-c")
        self.assertGreaterEqual(client.hello["room"]["playback"]["position"], 14.9)

        async def pause():
            self.social.rooms[self.room]["playback"] = {
                "paused": True, "position": 12, "at": time.time() - 20, "by": "a",
            }
        self.call(pause())
        status, payload = self.api("join", token="token-b")
        self.assertEqual(payload["room"]["playback"]["position"], 12)

    def blocked_probe(self):
        started = threading.Event()
        release = threading.Event()

        def probe(url):
            started.set()
            if not release.wait(10):
                raise RuntimeError("test timed out")
            return {"kind": "link", "url": url, "title": "Test link", "playback": "file"}

        return started, release, probe

    def start_source_request(self):
        result = {}

        def run():
            result["value"] = self.api("source", {"url": "https://example.com/test.mp4"}, token="token-b")

        thread = threading.Thread(target=run)
        thread.start()
        return thread, result

    def test_sync_membership_rechecked_after_probe(self):
        for scenario in ("leave", "rejoin", "revoke", "close"):
            with self.subTest(scenario=scenario):
                if scenario != "leave":
                    async def restore():
                        self.social.rooms[self.room] = {
                            "id": self.room, "name": self.room, "hostId": "a",
                            "members": ["a", "b"], "source": None,
                            "playback": {"paused": True, "position": 0, "at": time.time(), "by": "a"},
                            "messages": [],
                        }
                    self.call(restore())
                started, release, probe = self.blocked_probe()
                with mock.patch.object(self.social, "probe_link", side_effect=probe):
                    thread, result = self.start_source_request()
                    try:
                        self.assertTrue(started.wait(5))
                        if scenario in ("leave", "rejoin"):
                            self.assertEqual(self.api("leave", token="token-b")[0], 200)
                            if scenario == "rejoin":
                                self.assertEqual(self.api("join", token="token-b")[0], 200)
                        elif scenario == "revoke":
                            for allowed in (False, True):
                                grants = {**self.social.ROOM_GRANTS, "media": allowed}
                                self.assertEqual(self.api("permissions", {"userId": "b", "permissions": grants})[0], 200)
                        else:
                            self.assertEqual(self.api("close", token="token-a")[0], 200)
                    finally:
                        release.set()
                        thread.join(10)
                expected = 404 if scenario == "close" else 403
                self.assertEqual(result["value"][0], expected, result)
                if scenario != "close":
                    self.assertIsNone(self.social.rooms[self.room]["source"])

    def test_sync_newer_selection_wins(self):
        started, release, probe = self.blocked_probe()
        with mock.patch.object(self.social, "probe_link", side_effect=probe):
            thread, result = self.start_source_request()
            try:
                self.assertTrue(started.wait(5))
                self.assertEqual(self.select("newer")[0], 200)
            finally:
                release.set()
                thread.join(10)
        self.assertEqual(result["value"][0], 409, result)
        self.assertEqual(self.social.rooms[self.room]["source"]["itemId"], "newer")

    def test_sync_retain_multiple_uploads(self):
        status, first = self.upload("direct.mp4")
        self.assertEqual(status, 202)
        first_id = first["upload"]["uploadId"]
        self.ready(first_id)

        status, second = self.upload("remux.mkv")
        self.assertEqual(status, 202)
        second_id = second["upload"]["uploadId"]
        self.ready(second_id)

        status, changed = self.select()
        self.assertEqual(status, 200)
        self.assertEqual(
            {item["uploadId"] for item in changed["room"]["uploads"]},
            {first_id, second_id},
        )
        self.assertTrue((self.media.incoming / first_id).exists())
        self.assertTrue((self.media.processed / second_id).exists())

        self.assertEqual(self.api("source", {"uploadId": first_id}, token="token-c")[0], 403)
        self.assertEqual(
            self.api("source", {"uploadId": first_id}, token="token-c", room=self.other)[0],
            404,
        )

        status, selected = self.api("source", {"uploadId": first_id}, token="token-b")
        self.assertEqual(status, 200, selected)
        self.assertEqual(selected["room"]["source"]["uploadId"], first_id)
        status, _, body = self.request("GET", self.asset(first_id, "video.mp4"), token="token-b")
        self.assertEqual(status, 200)
        self.assertEqual(body, (self.fixtures / "direct.mp4").read_bytes())

        status, again = self.api("source", {"uploadId": first_id})
        self.assertEqual(status, 200)
        self.assertEqual(again["room"]["sourceVersion"], selected["room"]["sourceVersion"] + 1)

        self.assertEqual(self.api("close")[0], 200)
        wait_for(lambda: first_id not in self.media.items and second_id not in self.media.items, 10)

    def test_transcode_disconnect_during_first_drain_does_not_raise(self):
        """A viewer whose phone drops the stream must not kill the transcode handler."""
        fixture = self.fixtures / "direct.mp4"

        class Fixture(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                data = fixture.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_address[1]}/direct.mp4"

        class DropWriter:
            def write(self, _data):
                pass

            async def drain(self):
                raise ConnectionResetError("Connection lost")

        async def run():
            with mock.patch.object(self.social, "parse_public_url", side_effect=lambda value: urllib.parse.urlparse(value)):
                await self.social.stream_transcode(DropWriter(), url, "360", "1")

        try:
            self.call(run())
        finally:
            server.shutdown()
            server.server_close()

    def test_transcode_seek_returns_video_through_host_proxy(self):
        """A seeked transcode must read the file through this host and return video."""
        fixture = self.fixtures / "direct.mp4"

        class Fixture(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=str(fixture.parent), **kwargs)

            def log_message(self, *_args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_address[1]}/direct.mp4"
        received = bytearray()

        class BufferWriter:
            def write(self, data):
                received.extend(data)

            async def drain(self):
                return None

        async def run():
            with mock.patch.object(self.social, "parse_public_url", side_effect=lambda value: urllib.parse.urlparse(value)):
                await self.social.stream_transcode(BufferWriter(), url, "360", "1")

        try:
            self.call(run())
        finally:
            server.shutdown()
            server.server_close()
        self.assertIn(b"ftyp", received)
        self.assertGreater(len(received), 1000)

    def test_end_transcode_returns_with_unread_output(self):
        import asyncio
        import sys

        async def run():
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-c",
                "import sys\nwhile True: sys.stdout.buffer.write(b'x' * 65536)",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            await proc.stdout.read(1024)
            await asyncio.sleep(0.3)
            started = time.monotonic()
            await self.social.end_transcode(proc, [sys.executable], "marker")
            return time.monotonic() - started

        self.assertLess(self.call(run()), 2)

    def test_guest_can_watch_but_cannot_chat_or_use_voice(self):
        status, _, body = self.request("POST", "/rooms", token="token-a", json_body={"name": "Guest night"})
        self.assertEqual(status, 201, body)
        room_id = json.loads(body)["room"]["id"]
        status, _, body = self.request("POST", "/guest", token=None, json_body={"roomId": room_id, "name": "Sara"})
        self.assertEqual(status, 201, body)
        guest = json.loads(body)
        self.assertEqual(guest["status"], "accepted")
        status, _, body = self.request("GET", "/me", token=guest["token"])
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["guestStatus"], "accepted")
        status, joined = self.api("join", token=guest["token"], room=room_id)
        self.assertEqual(status, 200, joined)
        status, _, body = self.request("POST", "/library/progress", token=guest["token"], json_body={
            "roomId": room_id, "position": 4, "duration": 8,
        })
        self.assertEqual(status, 403, body)
        member = next(person for person in joined["room"]["members"] if person["userId"] == guest["userId"])
        self.assertEqual(member["displayName"], "Sara")
        self.assertEqual(member["permissions"], {"playback": False, "media": False, "chat": False, "voice": False})

        status, _, body = self.request("GET", "/library", token=guest["token"])
        self.assertEqual(status, 403)
        status, _, body = self.request("POST", "/rooms", token=guest["token"], json_body={"name": "Nope"})
        self.assertEqual(status, 403)

        client = self.connect(guest["token"])
        self.assertEqual(client.hello["you"]["displayName"], "Sara")
        client.send({"type": "chat", "roomId": room_id, "text": "hello"})
        denied = client.receive(lambda message: message["type"] == "permission-denied")
        self.assertEqual(denied["action"], "chat")
        client.send({"type": "voice", "roomId": room_id, "joined": True})
        denied = client.receive(lambda message: message["type"] == "permission-denied")
        self.assertEqual(denied["action"], "voice")
        host = self.connect()
        client.send({"type": "burst", "roomId": room_id, "emoji": "🔥"})
        burst = host.receive(lambda message: message["type"] == "burst")
        self.assertEqual(burst["emoji"], "🔥")
        self.assertEqual(burst["userId"], guest["userId"])

    def test_chat_reply_keeps_the_original_message(self):
        room_id = self.room
        host = self.connect()
        guest = self.connect("token-b")
        host.send({"type": "chat", "roomId": room_id, "text": "start here"})
        original = host.receive(lambda message: message["type"] == "chat")["message"]
        guest.receive(lambda message: message["type"] == "chat" and message["message"]["id"] == original["id"])
        guest.send({"type": "chat", "roomId": room_id, "text": "replying", "replyTo": original["id"]})
        reply = guest.receive(lambda message: message["type"] == "chat" and message["message"]["text"] == "replying")["message"]
        self.assertEqual(reply["reply"], {"id": str(original["id"]), "name": original["name"], "text": "start here"})
        guest.send({"type": "chat", "roomId": room_id, "text": "missing", "replyTo": "nope"})
        plain = guest.receive(lambda message: message["type"] == "chat" and message["message"]["text"] == "missing")["message"]
        self.assertNotIn("reply", plain)

    def test_slow_host_socket_does_not_delay_the_other_viewer(self):
        status, payload = self.select()
        self.assertEqual(status, 200)
        version = payload["room"]["sourceVersion"]
        host = self.connect()
        guest = self.connect("token-b")
        writer = self.social.clients[host.hello["connectionId"]]["writer"]
        original = writer.drain

        async def stuck():
            await asyncio.sleep(8)
            await original()

        writer.drain = stuck
        started = time.monotonic()
        host.send({
            "type": "playback", "paused": False, "position": 15,
            "action": "playback", "roomId": self.room, "sourceVersion": version,
        })
        message = guest.receive(lambda item: item["type"] == "playback")
        self.assertEqual(message["playback"]["position"], 15)
        self.assertLess(time.monotonic() - started, 3)

    def test_ffmpeg_error_hides_the_source_url(self):
        hidden = self.social.safe_ffmpeg_error(b"failed https://cdn.example/movie.mkv?token=secret now")
        self.assertNotIn("cdn.example", hidden)
        self.assertNotIn("secret", hidden)
        self.assertIn("<url>", hidden)


class PlaybackClientSyncTests(unittest.TestCase):
    def test_transcode_hold_compares_live_playback_time(self):
        """Structural: a transcode sync hold must use the current playhead.
        streamOffset is only the start of the pipe, so a viewer stuck behind
        that start time was left playing while the other person moved on.
        Replace this with a browser assertion when seek decisions are callable.
        """
        source = (Path(__file__).resolve().parents[2] / "app.js").read_text(encoding="utf-8")
        self.assertIn('video.addEventListener("seeked"', source)
        self.assertIn("scheduleStreamRetry()", source[source.index("function checkOriginalPicture"):source.index("function fallbackQuality")])
        start = source.index("function seekTo")
        end = source.index("function noteStall")
        body = source[start:end]
        self.assertNotIn(
            "target - streamOffset",
            body,
            "holdStream treats any target after the pipe start as already reached",
        )
        self.assertIn("playbackTime()", body)


# Reuse the upload test fixture without collecting its tests a second time.
for _name in list(vars(UploadTests)):
    if _name.startswith("test_"):
        setattr(PlaybackSyncTests, _name, None)

del UploadTests


if __name__ == "__main__":
    unittest.main(verbosity=2)

#!/usr/bin/env python3
"""Integration tests for session-based playback and retained room uploads."""

import base64
import json
import os
import socket
import threading
import time
import unittest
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
        self.call(cancel())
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
        for scenario in ("leave", "rejoin", "close"):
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


# Reuse the upload test fixture without collecting its tests a second time.
for _name in list(vars(UploadTests)):
    if _name.startswith("test_"):
        setattr(PlaybackSyncTests, _name, None)

del UploadTests


if __name__ == "__main__":
    unittest.main(verbosity=2)

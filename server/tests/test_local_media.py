#!/usr/bin/env python3
"""Integration tests for local uploads. Requires FFmpeg and FFprobe."""

import asyncio
import base64
import http.server
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))


class AuthHandler(http.server.BaseHTTPRequestHandler):
    """Minimal Jellyfin identity endpoint used only by the isolated test server."""

    def do_GET(self):
        auth = self.headers.get("Authorization", "")
        users = {"token-a": ("a", "alice"), "token-b": ("b", "bob"), "token-c": ("c", "carol")}
        found = None
        for token, user in users.items():
            if f'Token="{token}"' in auth or auth == f"Bearer {token}":
                found = user
        if self.path != "/Users/Me" or not found:
            self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = json.dumps({"Id": found[0], "Name": found[1]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def run(args):
    subprocess.run(args, check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def wait_for(predicate, timeout=30, interval=0.1):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"Timed out waiting for condition; last value: {last!r}")


class UploadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = Path(tempfile.mkdtemp(prefix="watch-upload-test-"))
        cls.fixtures = cls.temp / "fixtures"
        cls.fixtures.mkdir()
        f = cls.fixtures
        (f / "subs.srt").write_text(
            "1\n00:00:00,500 --> 00:00:02,500\nHello from uploaded video\n\n",
            encoding="utf-8",
        )
        base = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
        run(base + [
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", "8", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "24",
            "-c:a", "aac", "-movflags", "+faststart", str(f / "direct.mp4"),
        ])
        run(base + ["-i", str(f / "direct.mp4"), "-c:v", "libvpx", "-b:v", "300k", "-c:a", "libopus", str(f / "direct.webm")])
        run(base + [
            "-i", str(f / "direct.mp4"), "-i", str(f / "subs.srt"),
            "-map", "0", "-map", "1", "-c", "copy", "-c:s", "srt",
            "-metadata:s:s:0", "language=eng", str(f / "remux.mkv"),
        ])
        run(base + ["-i", str(f / "direct.mp4"), "-c:v", "copy", "-c:a", "ac3", str(f / "audio.mov")])
        run(base + ["-i", str(f / "direct.mp4"), "-c:v", "mpeg4", "-c:a", "libmp3lame", str(f / "transcode.avi")])
        run(base + ["-i", str(f / "direct.mp4"), "-c", "copy", str(f / "compatible.mov")])

        cls.auth = http.server.ThreadingHTTPServer(("127.0.0.1", 0), AuthHandler)
        threading.Thread(target=cls.auth.serve_forever, daemon=True).start()

        cls.storage = cls.temp / "storage"
        os.environ.update({
            "WATCH_UPLOAD_ROOT": str(cls.storage),
            "WATCH_UPLOAD_MAX_BYTES": str(4 * 1024 * 1024),
            "WATCH_UPLOAD_MIN_FREE_BYTES": "0",
            "WATCH_UPLOAD_IDLE_TIMEOUT": "2",
            "WATCH_UPLOAD_CLEANUP_SECONDS": "1",
        })
        source = (SERVER / "watch_social.py").read_text(encoding="utf-8")
        source = source.replace('DATA = Path("/opt/watch/social/data")', f"DATA = Path({str(cls.temp / 'data')!r})")
        module = types.ModuleType("watch_social_test")
        module.__file__ = str(SERVER / "watch_social.py")
        sys.modules[module.__name__] = module
        exec(compile(source, module.__file__, "exec"), module.__dict__)
        cls.social = module
        module.JELLYFIN = f"http://127.0.0.1:{cls.auth.server_address[1]}"

        cls.loop = asyncio.new_event_loop()
        cls.thread = threading.Thread(target=cls.loop.run_forever, daemon=True)
        cls.thread.start()

        async def start():
            module.get_uploads().start()
            cls.server = await asyncio.start_server(module.handle, "127.0.0.1", 0)
            cls.port = cls.server.sockets[0].getsockname()[1]

        cls.call(start())
        cls.worker = subprocess.Popen(
            [sys.executable, str(SERVER / "media_worker.py")],
            env=os.environ.copy(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        wait_for(lambda: module.get_uploads().worker_healthy(), 10)

    @classmethod
    def tearDownClass(cls):
        cls.worker.terminate()
        try:
            cls.worker.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.worker.kill()
        if cls.worker.stderr:
            cls.worker.stderr.close()

        async def stop():
            cls.server.close()
            await cls.server.wait_closed()
            # Disconnects may schedule a delayed room leave after the last test.
            pending = list(cls.social.pending_leaves.values())
            if cls.social.uploads.task:
                pending.append(cls.social.uploads.task)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

        cls.call(stop())
        cls.loop.call_soon_threadsafe(cls.loop.stop)
        cls.auth.shutdown()
        cls.auth.server_close()
        shutil.rmtree(cls.temp, ignore_errors=True)

    @classmethod
    def call(cls, coro):
        return asyncio.run_coroutine_threadsafe(coro, cls.loop).result(timeout=30)

    def setUp(self):
        self.room = "room" + os.urandom(4).hex()
        self.other = "room" + os.urandom(4).hex()
        for room_id, members in ((self.room, ["a", "b"]), (self.other, ["c"])):
            self.social.rooms[room_id] = {
                "id": room_id,
                "name": room_id,
                "hostId": members[0],
                "members": list(members),
                "source": None,
                "playback": {"paused": True, "position": 0, "at": time.time(), "by": members[0]},
                "messages": [],
            }
        self.media = self.social.get_uploads()

    def tearDown(self):
        async def clean():
            for room_id in (self.room, self.other):
                self.social.rooms.pop(room_id, None)
                self.media.room_closed(room_id)
            self.media.cleanup()
        self.call(clean())
        wait_for(lambda: not any(
            item["room"] in (self.room, self.other) for item in self.media.items.values()
        ), 15)

    def request(self, method, path, token="token-a", data=None, headers=None, json_body=None):
        headers = dict(headers or {})
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if json_body is not None:
            data = json.dumps(json_body).encode()
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data, headers=headers, method=method
        )
        try:
            result = urllib.request.urlopen(request, timeout=30)
        except urllib.error.HTTPError as error:
            result = error
        with result:
            body = result.read()
            return result.status if hasattr(result, "status") else result.code, dict(result.headers), body

    def upload(self, name, filename=None, token="token-a", data=None, room=None):
        if data is None:
            data = (self.fixtures / name).read_bytes()
        filename = filename or name
        path = f"/rooms/{room or self.room}/upload?filename={urllib.parse.quote(filename)}"
        status, _, body = self.request(
            "POST", path, token=token, data=data,
            headers={"Content-Type": "application/octet-stream"},
        )
        return status, json.loads(body or b"{}")

    def ready(self, upload_id):
        def check():
            item = self.media.items.get(upload_id)
            if not item:
                raise AssertionError("Upload disappeared")
            if item["state"] == "failed":
                raise AssertionError(item.get("error"))
            return item if item["state"] == "ready" and item.get("complete") else None
        return wait_for(check, 40)

    def asset(self, upload_id, name, room=None):
        return f"/rooms/{room or self.room}/uploads/{upload_id}/{name}"

    def probe(self, path):
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
            check=True, capture_output=True,
        )
        return json.loads(result.stdout)

    def raw_upload(self, filename, length, content=b"", token="token-a"):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        request = (
            f"POST /rooms/{self.room}/upload?filename={urllib.parse.quote(filename)} HTTP/1.1\r\n"
            f"Host: localhost\r\nAuthorization: Bearer {token}\r\n"
            f"Content-Type: application/octet-stream\r\nContent-Length: {length}\r\n\r\n"
        ).encode()
        sock.sendall(request + content)
        return sock

    def read_socket(self, sock):
        data = b""
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            data += chunk
        sock.close()
        return data

    def test_01_upload_validation_and_storage(self):
        self.assertEqual(self.upload("direct.mp4", token=None)[0], 401)
        self.assertEqual(self.upload("direct.mp4", token="token-c")[0], 403)
        self.assertEqual(self.upload("direct.mp4", filename="movie.exe")[0], 415)
        self.assertEqual(self.upload("direct.mp4", data=b"#EXTM3U\nhttp://127.0.0.1/private\n")[0], 415)
        self.assertEqual(self.upload("direct.mp4", filename="wrong.webm")[0], 415)
        sock = self.raw_upload("large.mp4", 5 * 1024 * 1024)
        self.assertIn(b" 413 ", self.read_socket(sock).split(b"\r\n")[0])
        sock = self.raw_upload("direct.mp4", 10000, (self.fixtures / "direct.mp4").read_bytes()[:100])
        sock.shutdown(socket.SHUT_WR)
        self.assertIn(b" 400 ", self.read_socket(sock).split(b"\r\n")[0])
        wait_for(lambda: not list(self.media.incoming.iterdir()), 5)

        status, payload = self.upload("direct.mp4", filename="../../escape.mp4")
        self.assertEqual(status, 202, payload)
        upload_id = payload["upload"]["uploadId"]
        self.assertRegex(upload_id, r"^[a-f0-9]{32}$")
        self.assertEqual(payload["upload"]["title"], "escape.mp4")
        self.ready(upload_id)
        stored = self.media.incoming / upload_id / f"{upload_id}.mp4"
        self.assertEqual(stored.read_bytes(), (self.fixtures / "direct.mp4").read_bytes())
        self.assertEqual(stored.stat().st_mode & 0o007, 0)

    def test_02_direct_playback_and_ranges(self):
        for name, content_type in (("direct.mp4", "video/mp4"), ("direct.webm", "video/webm")):
            with self.subTest(name=name):
                status, payload = self.upload(name)
                self.assertEqual(status, 202, payload)
                upload_id = payload["upload"]["uploadId"]
                item = self.ready(upload_id)
                self.assertEqual(item["mode"], "direct")
                source = self.social.rooms[self.room]["source"]
                self.assertEqual(source["kind"], "upload")
                self.assertEqual(source["playback"], "file")
                self.assertNotIn(str(self.storage), json.dumps(self.social.room_state(self.social.rooms[self.room])))
                path = self.asset(upload_id, source["file"])
                original = (self.fixtures / name).read_bytes()

                status, headers, body = self.request("GET", path, token="token-b")
                self.assertEqual(status, 200)
                self.assertEqual(body, original)
                self.assertEqual(headers["Content-Type"], content_type)
                status, headers, body = self.request("GET", path, headers={"Range": "bytes=10-99"})
                self.assertEqual((status, body), (206, original[10:100]))
                self.assertEqual(headers["Content-Range"], f"bytes 10-99/{len(original)}")
                status, _, body = self.request("GET", path, headers={"Range": "bytes=-20"})
                self.assertEqual((status, body), (206, original[-20:]))
                status, _, body = self.request("GET", path, headers={"Range": f"bytes={len(original)-10}-"})
                self.assertEqual((status, body), (206, original[-10:]))
                self.assertEqual(self.request("GET", path, headers={"Range": f"bytes={len(original)}-"})[0], 416)
                status, headers, body = self.request("HEAD", path)
                self.assertEqual(status, 200)
                self.assertEqual(body, b"")
                self.assertEqual(int(headers["Content-Length"]), len(original))

                self.assertEqual(self.request("GET", path, token=None)[0], 401)
                self.assertEqual(self.request("GET", path, token="token-c")[0], 403)
                self.assertEqual(self.request("GET", self.asset(upload_id, source["file"], self.other), token="token-c")[0], 404)
                self.assertEqual(self.request("GET", self.asset(upload_id, "status.json"))[0], 404)
                self.assertEqual(self.request("GET", self.asset(upload_id, "..%2f..%2fetc"))[0], 404)
                status, _, rooms = self.request("GET", "/rooms")
                self.assertEqual(status, 200)
                listed = next(entry for entry in json.loads(rooms)["rooms"] if entry["id"] == self.room)
                self.assertEqual(listed["poster"], upload_id)
                poster = f"/rooms/{self.room}/poster?token=token-a"
                status, headers, body = self.request("GET", poster, token=None)
                self.assertEqual(status, 200)
                self.assertEqual(headers["Content-Type"], "image/jpeg")
                self.assertTrue(body.startswith(b"\xff\xd8"))
                self.assertEqual(self.request("GET", f"/rooms/{self.room}/poster", token=None)[0], 401)

    def test_03_hls_processing_and_subtitles(self):
        cases = [
            ("remux.mkv", "remux", "h264", "aac"),
            ("compatible.mov", "remux", "h264", "aac"),
            ("audio.mov", "audio", "h264", "aac"),
            ("transcode.avi", "transcode", "h264", "aac"),
        ]
        for name, mode, video_codec, audio_codec in cases:
            with self.subTest(name=name):
                status, payload = self.upload(name)
                self.assertEqual(status, 202, payload)
                upload_id = payload["upload"]["uploadId"]
                item = self.ready(upload_id)
                self.assertEqual(item["mode"], mode)
                source = self.social.rooms[self.room]["source"]
                self.assertEqual(source["playback"], "hls")
                path = self.asset(upload_id, "index.m3u8") + "?token=token-b"
                status, _, body = self.request("GET", path, token=None)
                self.assertEqual(status, 200)
                playlist = body.decode()
                self.assertIn("#EXT-X-ENDLIST", playlist)
                segments = [line for line in playlist.splitlines() if line and not line.startswith("#")]
                self.assertTrue(segments)
                self.assertTrue(all("?token=token-b" in line for line in segments))
                segment = self.asset(upload_id, segments[0])
                self.assertEqual(self.request("GET", segment, token=None)[0], 200)
                self.assertEqual(self.request("GET", segment.split("?")[0], token=None)[0], 401)
                self.assertEqual(self.request("GET", segment.split("?")[0], token="token-c")[0], 403)
                info = self.probe(self.media.processed / upload_id / "index.m3u8")
                codecs = {s["codec_type"]: s["codec_name"] for s in info["streams"]}
                self.assertEqual(codecs.get("video"), video_codec)
                self.assertEqual(codecs.get("audio"), audio_codec)
                if name == "remux.mkv":
                    self.assertEqual(len(source["subtitles"]), 1)
                    sub = source["subtitles"][0]["file"]
                    status, _, body = self.request("GET", self.asset(upload_id, sub), token="token-b")
                    self.assertEqual(status, 200)
                    self.assertTrue(body.startswith(b"WEBVTT"))
                    self.assertIn(b"Hello from uploaded video", body)

    def test_04_invalid_media_and_chunked_upload(self):
        fake = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 100
        status, payload = self.upload("direct.mp4", data=fake)
        self.assertEqual(status, 202)
        upload_id = payload["upload"]["uploadId"]
        wait_for(lambda: upload_id not in self.media.items or self.media.items[upload_id]["state"] == "failed", 15)
        self.assertIsNone(self.social.rooms[self.room]["source"])

        data = (self.fixtures / "direct.mp4").read_bytes()
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        sock.sendall((
            f"POST /rooms/{self.room}/upload?filename=chunked.mp4 HTTP/1.1\r\n"
            "Host: localhost\r\nAuthorization: Bearer token-a\r\n"
            "Content-Type: application/octet-stream\r\nTransfer-Encoding: chunked\r\n\r\n"
        ).encode())
        for offset in range(0, len(data), 65536):
            chunk = data[offset:offset + 65536]
            sock.sendall(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
        sock.sendall(b"0\r\n\r\n")
        result = self.read_socket(sock)
        self.assertIn(b" 202 ", result.split(b"\r\n")[0], result)
        payload = json.loads(result.split(b"\r\n\r\n", 1)[1])
        self.ready(payload["upload"]["uploadId"])

    def test_05_concurrency_cancellation_and_cleanup(self):
        data = (self.fixtures / "direct.mp4").read_bytes()
        sock = self.raw_upload("direct.mp4", len(data), data[:100])
        wait_for(lambda: any(i["room"] == self.room and i["state"] == "uploading" for i in self.media.items.values()))
        self.assertEqual(self.upload("direct.mp4", token="token-b")[0], 409)
        self.assertEqual(self.request("POST", f"/rooms/{self.room}/upload/cancel", token="token-b")[0], 403)
        self.assertEqual(self.request("POST", f"/rooms/{self.room}/upload/cancel", token="token-a")[0], 200)
        sock.close()
        wait_for(lambda: not any(i["room"] == self.room for i in self.media.items.values()), 10)

        sock = self.raw_upload("direct.mp4", len(data), data[:100])
        result = self.read_socket(sock)
        self.assertIn(b" 408 ", result.split(b"\r\n")[0])

        status, payload = self.upload("direct.mp4")
        self.assertEqual(status, 202)
        upload_id = payload["upload"]["uploadId"]
        item = self.ready(upload_id)

        async def expire():
            item["created"] = time.time() - self.media.ttl - 10
            self.media.cleanup()
        self.call(expire())
        self.assertIn(upload_id, self.media.items, "Active room media must survive expiration")

        async def hold():
            item["readers"] += 1
        self.call(hold())
        status, _, _ = self.request(
            "POST", f"/rooms/{self.room}/source",
            json_body={"itemId": "library-test", "title": "Library test"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(self.social.rooms[self.room]["source"]["kind"], "library")
        time.sleep(1.2)
        self.assertIn(upload_id, self.media.items, "Active reader must retain the file")

        async def release():
            item["readers"] -= 1
            self.media.cleanup()
        self.call(release())
        wait_for(lambda: upload_id not in self.media.items, 10)
        self.assertFalse((self.media.incoming / upload_id).exists())

        status, payload = self.upload("direct.webm")
        upload_id = payload["upload"]["uploadId"]
        self.ready(upload_id)
        self.assertEqual(self.request("POST", f"/rooms/{self.room}/close", token="token-b")[0], 403)
        self.assertEqual(self.request("POST", f"/rooms/{self.room}/close", token="token-a")[0], 200)
        wait_for(lambda: upload_id not in self.media.items, 10)

    def test_06_symlink_and_disk_protection(self):
        status, payload = self.upload("remux.mkv")
        self.assertEqual(status, 202)
        upload_id = payload["upload"]["uploadId"]
        self.ready(upload_id)
        link = self.media.processed / upload_id / "seg99999.ts"
        link.symlink_to(self.fixtures / "direct.mp4")
        self.assertEqual(self.request("GET", self.asset(upload_id, link.name))[0], 404)
        link.unlink()

        original = self.media.min_free
        try:
            self.media.min_free = shutil.disk_usage(self.storage).total * 2
            status, payload = self.upload("direct.mp4")
            self.assertEqual(status, 507, payload)
        finally:
            self.media.min_free = original

    def test_07_websocket_shared_upload_and_playback(self):
        social = self.social
        for user in ("a", "b"):
            social.save_json(social.PROFILES_PATH, {
                **social.profiles(),
                user: {"username": user, "displayName": user},
            })

        sockets = []

        def connect(token):
            sock = socket.create_connection(("127.0.0.1", self.port), timeout=10)
            key = base64.b64encode(os.urandom(16)).decode()
            sock.sendall((
                f"GET /ws?token={token} HTTP/1.1\r\nHost: localhost\r\n"
                f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
            ).encode())
            data = b""
            while b"\r\n\r\n" not in data:
                data += sock.recv(1)
            self.assertIn(b" 101 ", data)
            sockets.append(sock)
            return sock

        def exact(sock, count):
            data = b""
            while len(data) < count:
                chunk = sock.recv(count - len(data))
                if not chunk:
                    raise AssertionError("WebSocket closed")
                data += chunk
            return data

        def receive(sock, predicate):
            end = time.time() + 30
            while time.time() < end:
                first, second = exact(sock, 2)
                length = second & 127
                if length == 126:
                    length = int.from_bytes(exact(sock, 2), "big")
                elif length == 127:
                    length = int.from_bytes(exact(sock, 8), "big")
                payload = exact(sock, length)
                message = json.loads(payload)
                if predicate(message):
                    return message
            raise AssertionError("WebSocket message not received")

        def send(sock, message):
            payload = json.dumps(message).encode()
            mask = os.urandom(4)
            encoded = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
            sock.sendall(bytes([0x81, 0x80 | len(payload)]) + mask + encoded)

        try:
            a = connect("token-a")
            b = connect("token-b")
            receive(a, lambda m: m["type"] == "hello")
            receive(b, lambda m: m["type"] == "hello")
            status, payload = self.upload("remux.mkv")
            self.assertEqual(status, 202)
            upload_id = payload["upload"]["uploadId"]
            for sock in (a, b):
                message = receive(sock, lambda m: (
                    m["type"] == "room"
                    and (m["room"].get("source") or {}).get("uploadId") == upload_id
                ))
                self.assertEqual(message["room"]["source"]["kind"], "upload")
            self.assertEqual(len([p for p in self.media.queue.glob("*.json") if p.stem == upload_id]), 1)
            for paused, position in ((False, 1), (True, 2), (True, 5)):
                send(a, {"type": "playback", "paused": paused, "position": position})
                message = receive(b, lambda m: m["type"] == "playback")
                self.assertEqual(message["playback"]["paused"], paused)
                self.assertEqual(message["playback"]["position"], position)
        finally:
            for sock in sockets:
                sock.close()

            async def cancel_leaves():
                for user in ("a", "b"):
                    social.cancel_leave(user)
            self.call(cancel_leaves())


if __name__ == "__main__":
    unittest.main(verbosity=2)

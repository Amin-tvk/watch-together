#!/usr/bin/env python3
"""Uploaded room videos can be served at a lower quality."""

import json
import subprocess
import tempfile
import unittest
import urllib.request
from pathlib import Path

from test_local_media import UploadTests


class RoomQualityTests(UploadTests):
    def test_uploaded_video_quality_returns_converted_mp4(self):
        status, payload = self.upload("direct.mp4")
        self.assertEqual(status, 202, payload)
        upload_id = payload["upload"]["uploadId"]
        self.ready(upload_id)
        self.assertEqual(self.social.rooms[self.room]["source"]["kind"], "upload")

        path = f"/rooms/{self.room}/quality?quality=360&start=1&token=token-b"
        status, headers, body = self.request("GET", path, token=None)
        self.assertEqual(status, 200, body[:200])
        self.assertEqual(headers.get("Content-Type"), "video/mp4")
        self.assertIn(b"ftyp", body)
        self.assertGreater(len(body), 1000)

        with tempfile.NamedTemporaryFile(suffix=".mp4") as converted:
            converted.write(body)
            converted.flush()
            probe = json.loads(subprocess.run(
                ["ffprobe", "-v", "error", "-show_streams", "-of", "json", converted.name],
                check=True, capture_output=True,
            ).stdout)
        video = next(stream for stream in probe["streams"] if stream.get("codec_type") == "video")
        self.assertEqual(video.get("codec_name"), "h264")
        self.assertLessEqual(int(video.get("height") or 0), 360)

        self.assertEqual(self.request("GET", f"/rooms/{self.room}/quality?quality=360", token=None)[0], 401)
        self.assertEqual(self.request("GET", path.replace("token-b", "token-c"), token=None)[0], 401)
        self.assertEqual(
            self.request("GET", f"/rooms/{self.room}/quality?quality=original&token=token-a", token=None)[0],
            400,
        )

    def test_local_file_proxy_supports_ranges(self):
        fixture = self.fixtures / "direct.mp4"
        server, url = self.social.start_local_file_proxy(fixture, "127.0.0.1")
        try:
            request = urllib.request.Request(url, headers={"Range": "bytes=0-15"})
            with urllib.request.urlopen(request, timeout=5) as result:
                self.assertEqual(result.status, 206)
                self.assertEqual(result.read(), fixture.read_bytes()[:16])
        finally:
            self.social.stop_upstream_proxy(server)


for _name in list(vars(UploadTests)):
    if _name.startswith("test_"):
        setattr(RoomQualityTests, _name, None)

del UploadTests


if __name__ == "__main__":
    unittest.main(verbosity=2)

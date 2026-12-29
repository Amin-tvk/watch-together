#!/usr/bin/env python3
"""Embedded subtitles of a downloaded file are served through the subtitle endpoint."""

import asyncio
import json
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import link_subtitles


class DownloadedSubtitleTests(unittest.TestCase):
    def test_downloaded_file_exposes_embedded_subtitles(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            srt = folder / "sub.srt"
            srt.write_text("1\n00:00:01,000 --> 00:00:03,000\nHello there\n", encoding="utf-8")
            video = folder / "clip.mkv"
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10",
                "-i", str(srt), "-t", "5", "-c:v", "libx264", "-c:s", "srt", str(video),
            ], check=True)
            item = {"mediaId": "clip", "size": video.stat().st_size, "available": True}
            allowed = {"value": True}
            media = types.SimpleNamespace(
                enabled=True, items={"clip": item},
                can_view=lambda user: allowed["value"],
                open_file=lambda _item: (video.open("rb"), None),
            )
            room = {"id": "r1", "members": ["a"], "sourceVersion": 1,
                    "source": {"kind": "downloaded", "mediaId": "clip", "playback": "file"}}
            social = types.SimpleNamespace(
                rooms={"r1": room},
                get_downloaded_media=lambda: media,
                json_response=lambda status, body: (status, json.loads(json.dumps(body))),
            )

            def get(query=""):
                return asyncio.run(link_subtitles.handle(social, "GET", "/rooms/r1/subtitles", b"", {"id": "a"}, query))

            status, body = get("version=1")
            self.assertEqual(status, 200)
            self.assertEqual(len(body["tracks"]), 1)
            status, body = get(f"version=1&track={body['tracks'][0]['id']}&window=0")
            self.assertEqual(status, 200)
            self.assertEqual(body["cues"][0]["text"], "Hello there")
            allowed["value"] = False
            self.assertEqual(get("version=1")[0], 403)


if __name__ == "__main__":
    unittest.main()

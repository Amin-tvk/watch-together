#!/usr/bin/env python3
"""Create the Jellyfin admin account used by Watch, once."""

import json
import os
import time
import urllib.error
import urllib.request

JELLYFIN = os.environ.get("WATCH_JELLYFIN", "http://jellyfin:8096").rstrip("/")
USER = os.environ["WATCH_ADMIN_USER"]
PASSWORD = os.environ["WATCH_ADMIN_PASSWORD"]


def call(path, method="GET", body=None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        JELLYFIN + path,
        data=data,
        method=method,
        headers={
            "Content-Type": "application/json",
            "Authorization": 'MediaBrowser Client="Watch", Device="bootstrap", DeviceId="watch-bootstrap", Version="1.0.0"',
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            raw = response.read()
            return response.status, json.loads(raw.decode()) if raw else None
    except urllib.error.HTTPError as error:
        raw = error.read()
        try:
            payload = json.loads(raw.decode()) if raw else None
        except json.JSONDecodeError:
            payload = None
        return error.code, payload


def wait():
    for _ in range(60):
        try:
            status, _ = call("/health")
            if status == 200:
                return
        except Exception:
            pass
        time.sleep(2)
    raise SystemExit("Jellyfin did not become ready")


def main():
    wait()
    status, _ = call("/Users/AuthenticateByName", "POST", {"Username": USER, "Pw": PASSWORD})
    if status == 200:
        print("Jellyfin admin already exists", flush=True)
        return
    for path, body in (
        ("/Startup/Configuration", {"UICulture": "en-US", "MetadataCountryCode": "US", "PreferredMetadataLanguage": "en"}),
        ("/Startup/User", {"Name": USER, "Password": PASSWORD}),
        ("/Startup/RemoteAccess", {"EnableRemoteAccess": True, "EnableAutomaticPortMapping": False}),
        ("/Startup/Complete", None),
    ):
        status, payload = call(path, "POST", body if body is not None else {})
        if status >= 400:
            raise SystemExit(f"Jellyfin setup failed at {path}: {status} {payload}")
    status, _ = call("/Users/AuthenticateByName", "POST", {"Username": USER, "Pw": PASSWORD})
    if status != 200:
        raise SystemExit("Jellyfin admin login failed after setup")
    print("Jellyfin admin created", flush=True)


if __name__ == "__main__":
    main()

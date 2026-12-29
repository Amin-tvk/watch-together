# Watch

Watch is a private watch-party app. People sign in, open a room, and watch the same video together with chat and voice.

The browser app talks to Jellyfin for accounts and the library, and to the Watch social service for rooms.

## Run it on your own server

You need Docker and Docker Compose.

```bash
cp .env.example .env
```

Edit `.env` and set a real admin password. Then:

```bash
docker compose --env-file .env -f deploy/docker-compose.yml up -d --build
```

Open `http://YOUR_SERVER:8080`.

The first start creates the Jellyfin admin from `.env`. Sign in to Watch with that username and password. Other people can register from the Watch login screen.

Put movie files in `deploy/media` if you want them in the Jellyfin library, then scan the library from Jellyfin at `http://YOUR_SERVER:8096` if you publish that port yourself. The compose file keeps Jellyfin on the internal Docker network. Watch reaches it through `/jellyfin`.

To stop:

```bash
docker compose --env-file .env -f deploy/docker-compose.yml down
```

Data stays in Docker volumes until you remove them.

## Android

The Android project is in `android/`. On first launch the app asks for your Watch server address, for example `https://watch.example.com`.

Build it with `android/build.sh` after installing the Android SDK and Kotlin compiler. The script writes the APK under `android/out/`.

## What this repository does not include

- Your production passwords, tokens, or uploaded videos
- A public media downloader

Direct-link playback uses the link itself. Saving a remote file onto the server needs a separate downloader service, which is not part of this repository.

## Local checks

```bash
python3 -m unittest discover -s server/tests
```

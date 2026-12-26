# Watch Together redesign plan

## Purpose

Watch Together is a private service for watching videos with friends. Any signed-in user can create a room from a direct video link, a library video, or a local upload, and other signed-in users can join. The room provides synchronized playback, chat, and voice. The redesign keeps these actions easy to reach.

## Existing implementation

| Area | Source | Reusable behavior |
| --- | --- | --- |
| Authentication and profile setup | `#login`, `#profile-setup`, `login()`, `enterApp()`, `logout()` | Existing Jellyfin authentication, registration, and profile setup |
| Navigation | `show()`, `handleBack()`, `navigateBrowse()`, `WatchNav.back()` | Separate browsing pages and Android back handling |
| Home and Library | `loadHome()`, `browse.js` | Jellyfin metadata and artwork, search, filters, details, local watch history |
| Rooms | `#room-form`, `joinRoom()`, `enterRoom()`, `leaveCurrentRoom()` | Room creation from a direct link, library item, or upload; joining and leaving |
| Watch room | `#player`, `loadRoomSource()`, `applyRemotePlayback()`, `publishPlayback()` | Existing video element, HLS, quality, subtitles, fullscreen, and synchronization |
| Chat and voice | `#chat`, `addChat()`, `startVoice()`, `stopVoice()` | Existing WebSocket messages and WebRTC connections |
| Friends and profiles | `personCard()`, `renderFriends()`, `friendAction()`, `#profile`, `#person` | Friend requests, presence, avatars, and profile editing |
| Download and Android | `download.html`, `android/src/ir/watch/app/MainActivity.java` | APK download and WebView bridge for landscape, files, microphone, and back |

The frontend is plain HTML, CSS, and JavaScript. `styles.css` contains the original styles. `design-system.css` styles the redesigned browsing pages.

## Data and risks

- Room summaries provide the room name, host, media title, participant count, and paused state. Participant avatars are available from presence data (`roomId`) and from the current room's members.
- All rooms are visible to signed-in users. The backend has no room descriptions or privacy settings.
- Watch history is stored locally per account and supplemented by Jellyfin user data.
- Many library videos have no artwork, so title-based covers remain necessary.
- Preserve existing HTML IDs, event handlers, WebSocket events, and Android back behavior. Hidden elements rely on the global `[hidden]` rule.
- The player, fullscreen layout, and chat depend on the existing DOM structure. Leave them unchanged during Phase 1.
- The Android app loads the site over HTTPS. Fonts should be served locally.
- Presence and room updates can redraw browsing content. Avoid unnecessary redraws that remove keyboard focus or reload images.
- Creating or joining another room leaves the user's current room.

## Phases

Create a Git checkpoint before each phase. Do not deploy without explicit approval.

### Phase 1 — Foundation, Navigation, Home, Library, Rooms

Update `design-system.css` in place to the revised tokens and self-hosted Inter and Vazirmatn fonts. Keep the existing browsing implementation and refine navigation, the hero, participant avatars, and poster grids. Put direct-link, library, and upload actions prominently on Home so starting a shared viewing session remains simple.

Verify with the local test environment and `Watch-Test.mp4` and `Watch-Quality-1080.mp4`, across widths 360, 390, 430, 768, 1024, 1280, 1440, and 1920. Check browser console and backend logs. Stop after reporting Phase 1.

### Phase 2 — Watch Room

Redesign the player layout, chat, participants, and voice controls while retaining the playback engine. Verify synchronization with two authenticated users.

### Phase 3 — Friends, Profile, Authentication

Redesign Friends, Profile, Login, Profile Setup, and the download page.

### Phase 4 — Quality Assurance

Run the complete functional, responsive, and Android WebView checks.

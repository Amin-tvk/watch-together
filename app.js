if (navigator.serviceWorker) {
  navigator.serviceWorker.getRegistrations().then((registrations) => {
    registrations.forEach((registration) => registration.unregister());
  }).catch(() => {});
}

const SERVER = "/jellyfin";
const SOCIAL = "/social";
const TICKS = 10000000;
const QUALITY = {
  original: null,
  "1080": 4000000,
  "720": 2500000,
  "480": 1200000,
  "360": 700000,
};

const screens = {
  login: document.getElementById("login"),
  setup: document.getElementById("profile-setup"),
  home: document.getElementById("home"),
  profile: document.getElementById("profile"),
  person: document.getElementById("person"),
  player: document.getElementById("player"),
};

const video = document.getElementById("video");
const toast = document.getElementById("toast");
const notice = document.getElementById("notice");
const chatLog = document.getElementById("chat-log");

let session = loadSession();
let profile = null;
let pollTimer = null;
let socket = null;
let hls = null;
let currentItem = null;
let qualityMode = "auto";
let activeQuality = "original";
let sourceHeight = 0;
let streamOffset = 0;
let knownDuration = 0;
let libraryDuration = 0;
let switchingQuality = false;
let stallCount = 0;
let originalBroken = false;
let qualityLoadedAt = 0;
let pictureTimer = null;
let resumeNeeded = false;
let localBehind = false;
let holdLocal = false;
let heldPosition = 0;
const LIVE_WINDOW = 300;
const LIVE_EDGE = 2;
let autoUpTimer = null;
let linkPlayback = "";
let subtitleTracks = [];
let subtitleCues = [];
let activeSubtitle = -1;
let subtitlesOn = true;
let registerMode = false;
let pendingAvatar = "";
let voiceStream = null;
let voiceMuted = false;
const peers = new Map();
let toastTimer = null;
let reconnectTimer = null;
let rooms = [];
let room = null;
let libraryItems = [];
let screenName = "login";
let profileReturn = "home";
let applyingRemote = false;
let remotePlayback = null;
let remoteReceivedAt = 0;
let playbackSessionId = "";
let playbackConnectionId = "";
let playerGeneration = 0;
let mediaLoadGeneration = 0;
let playerListeners = [];
let remoteApplyTimer = null;
let pendingRemoteApply = false;
let pendingSeek = null;
let playbackClientSeq = 0;
let voiceGeneration = 0;
const departedRooms = new Set();
let unreadChat = 0;
let setupEmojis = [];
let profileEmojis = [];
let friendsState = { friends: [], incoming: [], outgoing: [] };
let viewingPerson = null;
let personReturn = "home";
let seeking = false;
let playerDismissed = false;
let enteredRoomId = null;
let renderedChatRoom = null;
let renderedUploadKey = null;
let renderedWatchKey = null;
const pendingSourceSelections = [];
let chromeTimer = null;
const EMOJI_CHOICES = [
  { id: "kitty", label: "Hello Kitty" },
  { id: "melody", label: "My Melody" },
  { id: "😀", label: "Grin" },
  { id: "😂", label: "Laugh" },
  { id: "😍", label: "Love" },
  { id: "😎", label: "Cool" },
  { id: "🥳", label: "Party" },
  { id: "❤️", label: "Heart" },
  { id: "🔥", label: "Fire" },
  { id: "⭐", label: "Star" },
  { id: "✨", label: "Spark" },
  { id: "🎬", label: "Movie" },
  { id: "🍿", label: "Popcorn" },
  { id: "🎧", label: "Headphones" },
  { id: "🎀", label: "Bow" },
  { id: "🌸", label: "Blossom" },
  { id: "🐱", label: "Cat" },
  { id: "🐰", label: "Bunny" },
];

function deviceId() {
  let id = localStorage.getItem("watch-device");
  if (!id) {
    id = `${Date.now().toString(16)}-${Math.random().toString(16).slice(2)}`;
    localStorage.setItem("watch-device", id);
  }
  return id;
}

function authHeader(token) {
  const base = `MediaBrowser Client="Watch", Device="Phone", DeviceId="${deviceId()}", Version="1.0.0"`;
  return token ? `${base}, Token="${token}"` : base;
}

function loadSession() {
  try {
    return JSON.parse(localStorage.getItem("watch-session") || "null");
  } catch {
    return null;
  }
}

function saveSession(next) {
  session = next;
  if (next) localStorage.setItem("watch-session", JSON.stringify(next));
  else localStorage.removeItem("watch-session");
}

function show(name) {
  if (window.WatchMiniPlayer) WatchMiniPlayer.beforeNavigate(name);
  const app = document.getElementById("app");
  const inApp = name === "home" || name === "player";
  screens.login.hidden = name !== "login";
  screens.setup.hidden = name !== "setup";
  screens.profile.hidden = name !== "profile";
  screens.person.hidden = name !== "person";
  app.hidden = !inApp;
  screens.home.hidden = name !== "home";
  screens.player.hidden = name !== "player";
  screens.player.classList.toggle("watching", name === "player");
  document.body.classList.toggle("watching-now", name === "player");
  if (name !== screenName) {
    history.pushState({ screen: name }, "", location.pathname + location.search + location.hash);
    screenName = name;
  }
  paintContinue();
  if (name === "player" && playerDismissed && room) {
    playerDismissed = false;
    if (window.WatchMiniPlayer) WatchMiniPlayer.sync();
    explicitSeekPublished = false;
    loadRoomSource(room);
  }
  if (window.WatchMiniPlayer) WatchMiniPlayer.sync();
  if (name === "home") {
    syncBrowseNavigation();
    renderContinueWatching();
  }
  renderActivity(activityItems);
}

function menusOpen() {
  return ["quality-menu", "subs-menu", "settings-menu"].some((id) => !document.getElementById(id).hidden);
}

function handleBack() {
  if (window.WatchLibrary && WatchLibrary.back()) return true;
  if (window.WatchRoomUI && WatchRoomUI.closeDialog()) return true;
  if (closeBrowseDialogs()) return true;
  if (!screens.setup.hidden) return true;
  if (!screens.person.hidden) {
    show(personReturn === "player" && !room ? "home" : personReturn);
    return true;
  }
  if (!screens.profile.hidden) {
    show(profileReturn === "player" && !room ? "home" : profileReturn);
    return true;
  }
  if (menusOpen()) {
    closePlayerMenus();
    return true;
  }
  if (screens.player.classList.contains("is-fullscreen")) {
    if (screens.player.classList.contains("chat-open")) setChatOpen(false);
    else setFullscreen(false);
    return true;
  }
  if (screens.player.classList.contains("watching")) {
    show("home");
    return true;
  }
  const form = document.getElementById("room-form");
  if (form && !form.hidden) {
    form.hidden = true;
    return true;
  }
  if (!screens.home.hidden && browseView !== "home") {
    navigateBrowse("home");
    return true;
  }
  return false;
}

window.WatchNav = { back: handleBack };

window.addEventListener("popstate", () => {
  if (handleBack()) return;
  if (screenName === "home" || screenName === "login" || screenName === "setup") {
    history.pushState({ screen: screenName }, "", location.pathname + location.search + location.hash);
  }
});

function showToast(text, inPlayer) {
  const box = inPlayer && !screens.player.hidden ? notice : toast;
  box.hidden = false;
  box.textContent = text;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    box.hidden = true;
  }, 4200);
}

async function api(path, options = {}) {
  const headers = {
    Authorization: authHeader(session && session.token),
    ...(options.body ? { "Content-Type": "application/json" } : {}),
    ...(options.headers || {}),
  };
  const response = await fetch(`${SERVER}${path}`, { ...options, headers });
  if (response.status === 401) {
    logout(false);
    throw new Error("Session expired");
  }
  if (!response.ok) throw new Error("Request failed");
  if (response.status === 204) return null;
  const text = await response.text();
  return text ? JSON.parse(text) : null;
}

let membershipRequests = 0;
let membershipRevision = 0;
let membershipCheck = null;

async function social(path, options = {}) {
  const changesMembership = options.method === "POST"
    && (path === "/rooms" || /^\/rooms\/[^/]+\/(join|leave|close)$/.test(path));
  if (!changesMembership) return socialRequest(path, options);
  membershipRequests += 1;
  membershipRevision += 1;
  try {
    return await socialRequest(path, options);
  } finally {
    setTimeout(() => { membershipRequests -= 1; }, 0);
  }
}

async function reconcileAccountRoom(people) {
  if (!room || !session || membershipRequests) return;
  const me = (people || []).find((person) => person.userId === session.userId);
  if (!me || (me.roomId || "") === room.id) return;
  if (membershipCheck) return;

  const roomId = room.id;
  const currentSession = session;
  const revision = membershipRevision;
  membershipCheck = (async () => {
    try {
      const data = await socialRequest("/people");
      if (!room || room.id !== roomId || session !== currentSession
          || membershipRequests || revision !== membershipRevision) return;
      const current = (data.people || []).find((person) => person.userId === session.userId);
      if (!current || (current.roomId || "") === roomId) return;
      const wasWatching = screenName === "player";
      releaseCurrentRoom(false);
      if (wasWatching) show("home");
      paintContinue();
      showToast(current.roomName
        ? `Your account moved to ${current.roomName} in another session.`
        : "Your account left this room in another session.", false);
    } catch {
      // A later presence update or reconnection will check membership again.
    } finally {
      membershipCheck = null;
    }
  })();
  await membershipCheck;
}

async function socialRequest(path, options = {}) {
  const headers = {
    ...(session ? { Authorization: authHeader(session.token) } : {}),
    ...(options.body ? { "Content-Type": "application/json" } : {}),
  };
  const response = await fetch(`${SOCIAL}${path}`, { ...options, headers });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || "Request failed");
  return data;
}

function avatarUrl(path) {
  if (!path) return "";
  return path.startsWith("http") ? path : `${SOCIAL}${path}`;
}

function paintAvatar(img, fallback, path, letter) {
  if (path) {
    img.onerror = () => {
      img.hidden = true;
      fallback.hidden = false;
      fallback.textContent = (letter || "?").slice(0, 1).toUpperCase();
    };
    img.src = avatarUrl(path);
    img.hidden = false;
    fallback.hidden = true;
  } else {
    img.hidden = true;
    fallback.hidden = false;
    fallback.textContent = (letter || "?").slice(0, 1).toUpperCase();
  }
}

async function login(username, password) {
  const response = await fetch(`${SERVER}/Users/AuthenticateByName`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: authHeader(),
    },
    body: JSON.stringify({ Username: username, Pw: password }),
  });
  if (!response.ok) throw new Error("Login or password is invalid.");
  const data = await response.json();
  saveSession({
    token: data.AccessToken,
    userId: data.User.Id,
    name: data.User.Name,
  });
}

async function loadProfile() {
  profile = await social("/me");
  if (!profile.complete) {
    document.getElementById("setup-name").value = profile.displayName || "";
    setupEmojis = [...(profile.emojis || [])];
    renderEmojiPicker("setup-emojis", "setup-chosen", (next) => { setupEmojis = next; });
    show("setup");
    return false;
  }
  return true;
}

function emojiNode(id) {
  if (id === "kitty" || id === "melody") {
    const img = document.createElement("img");
    img.src = `emoji/${id}.svg?v=friends1`;
    img.alt = id === "kitty" ? "Hello Kitty" : "My Melody";
    return img;
  }
  const span = document.createElement("span");
  span.textContent = id;
  return span;
}

function paintEmojis(target, emojis) {
  target.innerHTML = "";
  for (const id of emojis || []) target.appendChild(emojiNode(id));
}

function currentEmojis(gridId) {
  return gridId === "setup-emojis" ? setupEmojis : profileEmojis;
}

function renderEmojiPicker(gridId, chosenId, setSelected) {
  const grid = document.getElementById(gridId);
  const chosen = document.getElementById(chosenId);
  const paint = () => {
    const selected = currentEmojis(gridId);
    chosen.innerHTML = "";
    selected.forEach((id) => {
      const button = document.createElement("button");
      button.type = "button";
      button.appendChild(emojiNode(id));
      button.addEventListener("click", () => {
        setSelected(selected.filter((item) => item !== id));
        paint();
      });
      chosen.appendChild(button);
    });
    grid.innerHTML = "";
    for (const choice of EMOJI_CHOICES) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = selected.includes(choice.id) ? "on" : "";
      button.appendChild(emojiNode(choice.id));
      if (choice.id === "kitty" || choice.id === "melody") {
        const label = document.createElement("small");
        label.textContent = choice.label;
        button.appendChild(label);
      }
      button.title = choice.label;
      button.addEventListener("click", () => {
        const latest = currentEmojis(gridId);
        if (latest.includes(choice.id)) setSelected(latest.filter((item) => item !== choice.id));
        else if (latest.length < 6) setSelected(latest.concat(choice.id));
        paint();
      });
      grid.appendChild(button);
    }
  };
  paint();
}

function renderProfileChrome() {
  document.getElementById("hello").textContent = profile.displayName;
  paintEmojis(document.getElementById("hello-emojis"), profile.emojis);
  document.getElementById("hello-user").textContent = profile.username;
  paintAvatar(
    document.getElementById("home-avatar"),
    document.getElementById("home-avatar-fallback"),
    profile.avatar,
    profile.displayName,
  );
}

function sharedRoomId() {
  const roomId = new URLSearchParams(location.search).get("room") || "";
  return /^[A-Za-z0-9]+$/.test(roomId) ? roomId : "";
}

function showGuestGate(roomId) {
  show("login");
  document.getElementById("login-form").hidden = true;
  document.querySelector("#login .switch-line").hidden = true;
  document.getElementById("guest-form").hidden = false;
  document.getElementById("guest-wait").hidden = true;
  document.querySelector("#login h1").textContent = "Watch as guest";
  document.getElementById("auth-lead").textContent = "Enter your name to watch.";
  document.getElementById("guest-form").dataset.roomId = roomId;
}

function showGuestWait() {
  show("login");
  document.getElementById("login-form").hidden = true;
  document.querySelector("#login .switch-line").hidden = true;
  document.getElementById("guest-form").hidden = true;
  document.getElementById("guest-wait").hidden = false;
  document.querySelector("#login h1").textContent = "Waiting for the host";
  document.getElementById("auth-lead").textContent = "Your request was sent. You can watch after the host accepts you.";
}

async function waitForGuestAccept() {
  showGuestWait();
  while (session && session.guest) {
    try {
      const me = await social("/me");
      if (me.guestStatus === "accepted") {
        profile = me;
        return;
      }
      if (me.guestStatus === "denied") throw new Error("The host declined this request.");
      if (me.guestStatus === "gone") throw new Error("That room is gone.");
    } catch (error) {
      if (error.message === "The host declined this request." || error.message === "That room is gone."
          || error.message === "Sign in first") throw error;
    }
    await new Promise((resolve) => setTimeout(resolve, 1000));
  }
}

async function enterApp() {
  if (session.guest) {
    try {
      profile = await social("/me");
      if (profile.guestStatus !== "accepted") await waitForGuestAccept();
    } catch (error) {
      const guestRoom = session.roomId || sharedRoomId();
      saveSession(null);
      showGuestGate(guestRoom);
      throw error;
    }
    connectSocket();
    await joinRoom(session.roomId);
    return;
  }
  const ready = await loadProfile();
  if (!ready) return;
  renderProfileChrome();
  paintProfileHero();
  show("home");
  await loadHome();
  await loadFriends();
  connectSocket();
  startPolling();
  const shared = sharedRoomId();
  if (shared) {
    try {
      await joinRoom(shared);
    } catch (error) {
      showToast(error.message || "Could not join that room", false);
    }
  }
}

async function loadHome() {
  const requestSession = session;
  const errorBox = document.getElementById("w-library-error");
  const roomsError = document.getElementById("w-rooms-error");
  errorBox.hidden = true;
  roomsError.hidden = true;
  const roomRequest = social("/rooms").then((data) => {
    if (session !== requestSession) return;
    browseRoomsLoaded = true;
    roomsError.hidden = true;
    renderRooms(data.rooms || []);
  }).catch(() => {
    if (session !== requestSession) return;
    browseRoomsLoaded = true;
    roomsError.hidden = false;
    renderRooms(rooms);
  });
  try {
    const items = await api(`/Users/${session.userId}/Items?IncludeItemTypes=Movie&Recursive=true&SortBy=SortName&Fields=ImageTags,Overview,Genres,ProductionYear,RunTimeTicks,Container,MediaSources,BackdropImageTags,DateCreated,UserData&EnableUserData=true`);
    if (session === requestSession) renderMovies(items.Items || []);
  } catch (error) {
    if (session !== requestSession) throw error;
    browseLibraryState = "error";
    document.getElementById("w-library-error-text").textContent = "Could not load your library.";
    errorBox.hidden = false;
    document.getElementById("empty").hidden = true;
    renderHero();
    throw error;
  } finally {
    if (session === requestSession) document.getElementById("w-library-loading").hidden = true;
    await roomRequest;
  }
}

function paintContinue() {
  const bar = document.getElementById("continue");
  if (!bar) return;
  renderQuickStart();
  const visible = Boolean(room) && !screens.home.hidden;
  bar.hidden = !visible;
  if (!visible) return;
  document.getElementById("continue-title").textContent = (room.source && room.source.title) || room.name;
}

let adminSeen = new Map();

function formatLastSeen(stamp) {
  const date = new Date(Number(stamp) * 1000);
  if (!Number.isFinite(date.getTime()) || date.getTime() <= 0) return "";
  const time = date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (date.toDateString() === new Date().toDateString()) return time;
  return `${date.toLocaleDateString()} ${time}`;
}

function adminLastSeenText(userId, stamp) {
  if (!profile || !profile.admin) return "";
  return formatLastSeen(stamp || adminSeen.get(userId));
}

async function loadAdminSeen() {
  if (!profile || !profile.admin) {
    adminSeen = new Map();
    return;
  }
  const data = await social("/directory");
  adminSeen = new Map((data.people || []).filter((person) => person.lastSeen).map((person) => [person.userId, person.lastSeen]));
  if (window.WatchRoomUI) WatchRoomUI.renderVoice();
}

function personStatus(person) {
  if (profile && profile.admin) {
    if (person.online === false) return adminLastSeenText(person.userId, person.lastSeen) || "Offline";
    return "Online";
  }
  if (person.roomName) return `Watching ${person.roomName}`;
  if (person.voice) return "In voice";
  if (person.online === false) return "Offline";
  return "Online";
}

function personCard(person, subtitle) {
  const row = document.createElement("button");
  row.className = "person";
  row.type = "button";
  const img = document.createElement("img");
  const mark = document.createElement("span");
  mark.className = "mark avatar-fallback";
  paintAvatar(img, mark, person.avatar, person.displayName || person.username);
  const text = document.createElement("div");
  text.innerHTML = `<strong></strong><small></small>`;
  text.querySelector("strong").textContent = person.displayName || person.username;
  text.querySelector("strong").dir = "auto";
  text.querySelector("small").dir = "auto";
  const marks = document.createElement("span");
  marks.className = "name-emojis";
  paintEmojis(marks, person.emojis);
  text.querySelector("strong").appendChild(marks);
  text.querySelector("small").textContent = subtitle || personStatus(person);
  row.append(img.hidden ? mark : img, text);
  row.addEventListener("click", () => openPerson(person.userId));
  return row;
}

function renderPeople(people) {
  browsePeople = people || [];
  if (window.WatchRoomUI) WatchRoomUI.renderVoice();
  const box = document.getElementById("people");
  box.innerHTML = "";
  for (const person of people || []) {
    box.appendChild(personCard({ ...person, online: true }));
  }
  if (rooms.length) renderRooms(rooms);
}

function renderRequestList(target, requests, incoming) {
  const box = document.getElementById(target);
  if (!box) return;
  box.innerHTML = "";
  for (const request of requests || []) {
    const person = request.person || {};
    const row = document.createElement("article");
    row.className = "request-card";
    const info = personCard(person, incoming ? "Wants to be friends" : "Request sent");
    const actions = document.createElement("div");
    actions.className = "request-actions";
    if (incoming) {
      const accept = document.createElement("button");
      accept.type = "button";
      accept.textContent = "Accept";
      accept.addEventListener("click", () => friendAction("/friends/accept", person.userId));
      const decline = document.createElement("button");
      decline.type = "button";
      decline.className = "quiet";
      decline.textContent = "Decline";
      decline.addEventListener("click", () => friendAction("/friends/decline", person.userId));
      actions.append(accept, decline);
    } else {
      const cancel = document.createElement("button");
      cancel.type = "button";
      cancel.className = "quiet";
      cancel.textContent = "Cancel";
      cancel.addEventListener("click", () => friendAction("/friends/decline", person.userId));
      actions.append(cancel);
    }
    row.append(info, actions);
    box.appendChild(row);
  }
}

function renderFriends(payload) {
  friendsState = payload || { friends: [], incoming: [], outgoing: [] };
  const friends = friendsState.friends || [];
  const box = document.getElementById("friends");
  box.innerHTML = "";
  friends.forEach((person) => box.appendChild(personCard(person)));
  document.getElementById("friends-empty").hidden = friends.length > 0
    || (friendsState.incoming || []).length > 0
    || (friendsState.outgoing || []).length > 0;
  renderRequestList("friend-requests", friendsState.incoming, true);
  renderRequestList("profile-requests", friendsState.incoming, true);
  const outgoingBox = document.getElementById("friend-requests");
  (friendsState.outgoing || []).forEach((request) => {
    const person = request.person || {};
    const row = document.createElement("article");
    row.className = "request-card";
    row.appendChild(personCard(person, "Request sent"));
    const actions = document.createElement("div");
    actions.className = "request-actions";
    const cancel = document.createElement("button");
    cancel.type = "button";
    cancel.className = "quiet";
    cancel.textContent = "Cancel";
    cancel.addEventListener("click", () => friendAction("/friends/decline", person.userId));
    actions.appendChild(cancel);
    row.appendChild(actions);
    outgoingBox.appendChild(row);
  });
  const profileFriends = document.getElementById("profile-friends");
  if (profileFriends) {
    profileFriends.innerHTML = "";
    friends.forEach((person) => profileFriends.appendChild(personCard(person)));
    const friendsEmpty = document.getElementById("profile-friends-empty");
    if (friendsEmpty) friendsEmpty.hidden = friends.length > 0;
  }
  const empty = document.getElementById("profile-requests-empty");
  if (empty) empty.hidden = (friendsState.incoming || []).length > 0;
  renderBrowseFriends();
}

async function loadFriends() {
  renderFriends(await social("/friends"));
}

async function friendAction(path, userId) {
  try {
    renderFriends(await social(path, { method: "POST", body: JSON.stringify({ userId }) }));
    if (viewingPerson && viewingPerson.userId === userId) await openPerson(userId, true);
  } catch (error) {
    showToast(error.message, false);
  }
}

function paintProfileHero() {
  if (!profile) return;
  document.getElementById("profile-hero-name").textContent = profile.displayName || "Profile";
  paintEmojis(document.getElementById("profile-hero-emojis"), profile.emojis);
  document.getElementById("profile-hero-user").textContent = `@${profile.username}`;
  document.getElementById("profile-hero-bio").textContent = profile.bio || "No bio yet.";
  paintAvatar(
    document.getElementById("profile-hero-avatar"),
    document.getElementById("profile-hero-fallback"),
    profile.avatar,
    profile.displayName,
  );
}

async function openPerson(userId, stay) {
  if (!userId || (profile && userId === profile.userId)) {
    document.getElementById("open-profile").click();
    return;
  }
  try {
    viewingPerson = await social(`/profile/${userId}`);
  } catch (error) {
    showToast(error.message, false);
    return;
  }
  document.getElementById("person-name").textContent = viewingPerson.displayName || viewingPerson.username;
  paintEmojis(document.getElementById("person-emojis"), viewingPerson.emojis);
  document.getElementById("person-user").textContent = `@${viewingPerson.username}`;
  document.getElementById("person-status").textContent = personStatus(viewingPerson);
  document.getElementById("person-bio").textContent = viewingPerson.bio || "No bio yet.";
  paintAvatar(
    document.getElementById("person-avatar"),
    document.getElementById("person-fallback"),
    viewingPerson.avatar,
    viewingPerson.displayName || viewingPerson.username,
  );
  const actions = document.getElementById("person-actions");
  actions.innerHTML = "";
  document.getElementById("person-error").hidden = true;
  const add = (label, path, quiet) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = quiet ? "profile-quiet" : "hero-play";
    button.textContent = label;
    button.addEventListener("click", () => friendAction(path, viewingPerson.userId));
    actions.appendChild(button);
  };
  if (viewingPerson.relation === "none") add("Add friend", "/friends/request");
  if (viewingPerson.relation === "outgoing") add("Cancel request", "/friends/decline", true);
  if (viewingPerson.relation === "incoming") {
    add("Accept", "/friends/accept");
    add("Decline", "/friends/decline", true);
  }
  if (viewingPerson.relation === "friends") add("Remove friend", "/friends/remove", true);
  if (viewingPerson.roomId) {
    const join = document.createElement("button");
    join.type = "button";
    join.className = "hero-play";
    join.textContent = "Join room";
    join.addEventListener("click", () => joinRoom(viewingPerson.roomId));
    actions.appendChild(join);
  }
  if (!stay) {
    personReturn = screenName === "profile" || screenName === "person" ? personReturn : screenName === "player" ? "player" : "home";
    show("person");
  }
}

function destroyHls() {
  if (hls) {
    hls.destroy();
    hls = null;
  }
}

function clearPlayerListeners() {
  for (const [name, listener] of playerListeners) video.removeEventListener(name, listener);
  playerListeners = [];
}

function onPlayerMetadata(callback) {
  const generation = playerGeneration;
  const load = mediaLoadGeneration;
  const listener = () => {
    playerListeners = playerListeners.filter((entry) => entry[1] !== listener);
    if (!room || generation !== playerGeneration || load !== mediaLoadGeneration) return;
    callback();
  };
  playerListeners.push(["loadedmetadata", listener]);
  video.addEventListener("loadedmetadata", listener, { once: true });
}

function beginMediaLoad() {
  clearPlayerListeners();
  mediaLoadGeneration += 1;
}

function suppressPlaybackEvents(delay = 300) {
  applyingRemote = true;
  clearTimeout(remoteApplyTimer);
  remoteApplyTimer = setTimeout(() => {
    remoteApplyTimer = null;
    applyingRemote = false;
    if (pendingRemoteApply) {
      pendingRemoteApply = false;
      applyRemotePlayback();
    }
  }, delay);
}

function playbackTime() {
  if (pendingSeek !== null) return pendingSeek;
  return streamOffset + (video.currentTime || 0);
}

function playbackDuration() {
  if (libraryDuration) return libraryDuration;
  if (knownDuration) return knownDuration;
  const duration = video.duration;
  if (duration && Number.isFinite(duration)) return streamOffset + duration;
  return 0;
}

function qualityChoices() {
  const choices = [{ value: "auto", label: "Auto" }, { value: "original", label: sourceHeight ? `Original (${sourceHeight}p)` : "Original" }];
  for (const height of [1080, 720, 480, 360]) {
    if (!sourceHeight || height < sourceHeight) choices.push({ value: String(height), label: `${height}p` });
  }
  return choices;
}

function qualityLabel() {
  if (qualityMode === "auto") {
    const current = activeQuality === "original" ? (sourceHeight ? `${sourceHeight}p` : "Original") : `${activeQuality}p`;
    return `Auto · ${current}`;
  }
  if (activeQuality === "original") return sourceHeight ? `Original (${sourceHeight}p)` : "Original";
  return `${activeQuality}p`;
}

function renderQualityChoices() {
  const select = document.getElementById("quality");
  const menu = document.getElementById("quality-menu");
  const choices = qualityChoices();
  select.innerHTML = "";
  menu.innerHTML = "";
  for (const choice of choices) {
    const option = document.createElement("option");
    option.value = choice.value;
    option.textContent = choice.label;
    select.appendChild(option);
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.quality = choice.value;
    button.textContent = choice.label;
    button.classList.toggle("on", choice.value === qualityMode || (qualityMode !== "auto" && choice.value === activeQuality));
    if (qualityMode === "auto") button.classList.toggle("on", choice.value === "auto");
    else button.classList.toggle("on", choice.value === activeQuality);
    button.addEventListener("click", () => {
      menu.hidden = true;
      applyQuality(choice.value, true);
    });
    menu.appendChild(button);
  }
  select.value = qualityMode === "auto" ? "auto" : activeQuality;
  const qualityTag = document.getElementById("fs-quality");
  if (qualityTag) qualityTag.textContent = qualityLabel();
  document.getElementById("quality-wrap").hidden = !(currentItem || linkPlayback || isUploadedSource());
}

function lowerQuality(from) {
  const height = from === "original" ? (sourceHeight || 1080) : Number(from);
  const next = [1080, 720, 480, 360].find((step) => step < height);
  return next ? String(next) : "";
}

function higherQuality(from) {
  if (from === "original") return "";
  const height = Number(from) || 0;
  const next = [360, 480, 720, 1080].find((step) => step > height && (!sourceHeight || step < sourceHeight));
  if (next) return String(next);
  if (!sourceHeight || height < sourceHeight) return "original";
  return "";
}

function pickAutoQuality() {
  return "original";
}

function streamUrl(item, quality, startSeconds) {
  if (session && session.guest) {
    let url = `${SOCIAL}/rooms/${encodeURIComponent(room.id)}/library/stream?token=${encodeURIComponent(session.token)}`;
    if (quality && quality !== "original" && quality !== "auto") {
      url += `&quality=${encodeURIComponent(quality)}&start=${encodeURIComponent(String(startSeconds || 0))}`;
    }
    return url;
  }
  const token = encodeURIComponent(session.token);
  if (quality === "original") {
    return `${SERVER}/Videos/${item.Id}/stream.mp4?Static=true&api_key=${token}`;
  }
  const bitrate = QUALITY[quality] || QUALITY["720"];
  const start = Math.floor((startSeconds || 0) * TICKS);
  const height = Number(quality) || 720;
  const width = { 1080: 1920, 720: 1280, 480: 854, 360: 640 }[height] || 1280;
  const playSession = `${item.Id}-${quality}-${Date.now()}`;
  return `${SERVER}/Videos/${item.Id}/stream.mp4?Static=false&api_key=${token}&VideoCodec=h264&AudioCodec=aac&VideoBitrate=${bitrate}&AudioBitrate=128000&MaxStreamingBitrate=${bitrate}&MaxWidth=${width}&MaxHeight=${height}&StartTimeTicks=${start}&PlaySessionId=${playSession}&MediaSourceId=${item.Id}`;
}

function linkStreamUrl(quality, startSeconds) {
  let url = `${SOCIAL}/rooms/${room.id}/stream?token=${encodeURIComponent(session.token)}`;
  if (quality && quality !== "original" && quality !== "auto") {
    url += `&quality=${encodeURIComponent(quality)}&start=${encodeURIComponent(String(startSeconds || 0))}`;
  }
  return url;
}

function resetQualityState() {
  qualityMode = "auto";
  activeQuality = "original";
  originalBroken = false;
  sourceHeight = 0;
  streamOffset = 0;
  knownDuration = 0;
  libraryDuration = 0;
  stallCount = 0;
  linkPlayback = "";
  clearTimeout(autoUpTimer);
  clearTimeout(pictureTimer);
  resumeNeeded = false;
  localBehind = false;
  holdLocal = false;
  heldPosition = 0;
  syncResumePrompt();
  document.getElementById("quality-menu").hidden = true;
  clearSubtitles();
}

function parseStamp(value) {
  const parts = value.trim().replace(",", ".").split(":");
  if (parts.length === 3) return Number(parts[0]) * 3600 + Number(parts[1]) * 60 + Number(parts[2]);
  if (parts.length === 2) return Number(parts[0]) * 60 + Number(parts[1]);
  return Number(parts[0]) || 0;
}

function parseVtt(text) {
  const cues = [];
  const blocks = text.replace(/\r/g, "").split(/\n\n+/);
  for (const block of blocks) {
    const lines = block.split("\n").map((line) => line.trim()).filter(Boolean);
    const timeIndex = lines.findIndex((line) => line.includes("-->"));
    if (timeIndex < 0) continue;
    const [startText, endText] = lines[timeIndex].split("-->");
    const body = lines.slice(timeIndex + 1).join("\n").replace(/<[^>]+>/g, "").trim();
    if (!body) continue;
    cues.push({
      start: parseStamp(startText),
      end: parseStamp((endText || "").trim().split(/\s+/)[0] || "0"),
      text: body,
    });
  }
  return cues;
}

function renderSubtitleMenu() {
  const menu = document.getElementById("subs-menu");
  const button = document.getElementById("subs-toggle");
  const fsButton = document.getElementById("fs-subs");
  menu.innerHTML = "";
  const off = document.createElement("button");
  off.type = "button";
  off.textContent = "Off";
  off.classList.toggle("on", !subtitlesOn || activeSubtitle < 0);
  off.addEventListener("click", () => {
    if (window.WatchLinkSubtitles) WatchLinkSubtitles.chose();
    subtitlesOn = false;
    activeSubtitle = -1;
    subtitleCues = [];
    menu.hidden = true;
    paintSubtitle();
    renderSubtitleMenu();
  });
  menu.appendChild(off);
  if (!subtitleTracks.length) {
    const empty = document.createElement("button");
    empty.type = "button";
    empty.textContent = "No subtitles";
    empty.disabled = true;
    menu.appendChild(empty);
  }
  subtitleTracks.forEach((track, index) => {
    const choice = document.createElement("button");
    choice.type = "button";
    choice.textContent = track.label;
    choice.classList.toggle("on", subtitlesOn && activeSubtitle === index);
    choice.addEventListener("click", () => {
      menu.hidden = true;
      if (window.WatchLinkSubtitles) WatchLinkSubtitles.chose();
      selectSubtitle(index);
    });
    menu.appendChild(choice);
  });
  if (window.WatchLinkSubtitles) WatchLinkSubtitles.renderMenu(menu);
  const on = subtitlesOn && activeSubtitle >= 0;
  button.classList.toggle("on", on);
  if (fsButton) fsButton.classList.toggle("on", on);
}

// The clock can jump before the decoder has a frame for that moment.
function pictureLoading() {
  return video.seeking || pendingSeek !== null || video.readyState < 2;
}

function paintSubtitle() {
  const layer = document.getElementById("subtitle-layer");
  const busy = Boolean(room && room.source && !video.ended && !video.error
    && (video.seeking || pendingSeek !== null || switchingQuality || (!video.paused && video.readyState < 3)));
  screens.player.classList.toggle("is-buffering", busy);
  if (!subtitlesOn || activeSubtitle < 0 || !subtitleCues.length || pictureLoading()) {
    layer.hidden = true;
    layer.textContent = "";
    return;
  }
  const time = playbackTime();
  const cue = subtitleCues.find((entry) => time >= entry.start && time <= entry.end);
  layer.hidden = !cue;
  layer.textContent = cue ? cue.text : "";
}

async function selectSubtitle(index) {
  const track = subtitleTracks[index];
  if (!track) return;
  if (track.linkId && window.WatchLinkSubtitles) return WatchLinkSubtitles.select(index);
  const generation = playerGeneration;
  subtitlesOn = true;
  activeSubtitle = index;
  try {
    const token = encodeURIComponent(session.token);
    const url = track.uploadUrl || (session.guest
      ? `${SOCIAL}/rooms/${encodeURIComponent(room.id)}/library/subtitles/${track.index}?token=${token}`
      : `${SERVER}/Videos/${track.itemId}/${track.sourceId}/Subtitles/${track.index}/Stream.vtt?api_key=${token}`);
    const response = await fetch(url);
    if (!response.ok) throw new Error("Subtitle failed");
    const cues = parseVtt(await response.text());
    if (generation !== playerGeneration || !room || subtitleTracks[index] !== track || activeSubtitle !== index) return;
    subtitleCues = cues;
  } catch {
    if (generation !== playerGeneration || !room || subtitleTracks[index] !== track || activeSubtitle !== index) return;
    subtitleCues = [];
    showToast("Could not load subtitles", true);
  }
  renderSubtitleMenu();
  paintSubtitle();
}

function clearSubtitles() {
  if (window.WatchLinkSubtitles) WatchLinkSubtitles.clear();
  subtitleTracks = [];
  subtitleCues = [];
  activeSubtitle = -1;
  document.getElementById("subs-menu").hidden = true;
  paintSubtitle();
  renderSubtitleMenu();
}

function paintStatus() {
  const live = document.getElementById("status-live");
  const playing = !video.paused && !video.ended && Boolean(video.currentSrc);
  live.textContent = playing ? "Playing" : "Paused";
  live.classList.toggle("live", playing);
  document.getElementById("status-quality").textContent = qualityLabel();
  const count = room ? room.memberCount || 1 : 1;
  document.getElementById("status-people").textContent = `${count} watching`;
}

async function loadLibraryHeight(itemId) {
  const generation = playerGeneration;
  try {
    if (session.guest) {
      const info = await social(`/rooms/${encodeURIComponent(room.id)}/library-info`);
      if (generation !== playerGeneration || !room) return;
      sourceHeight = Number(info.height) || 0;
      if (info.duration) {
        libraryDuration = info.duration;
        knownDuration = libraryDuration;
      }
      subtitleTracks = (info.subtitles || []).map((entry) => ({
        index: entry.index,
        sourceId: info.sourceId,
        itemId,
        label: entry.label,
        preferred: Boolean(entry.preferred),
      }));
    } else {
    const item = await api(`/Users/${session.userId}/Items/${itemId}?Fields=MediaStreams,MediaSources`);
    if (generation !== playerGeneration || !room) return;
    const stream = (item.MediaStreams || []).find((entry) => entry.Type === "Video");
    sourceHeight = Number((stream && stream.Height) || item.Height) || 0;
    if (item.RunTimeTicks) {
      libraryDuration = item.RunTimeTicks / TICKS;
      knownDuration = libraryDuration;
    }
    const sourceId = (item.MediaSources && item.MediaSources[0] && item.MediaSources[0].Id) || itemId;
    subtitleTracks = (item.MediaStreams || [])
      .filter((entry) => entry.Type === "Subtitle")
      .map((entry) => ({
        index: entry.Index,
        sourceId,
        itemId,
        label: entry.DisplayTitle || entry.Language || `Subtitle ${entry.Index}`,
        preferred: Boolean(entry.IsDefault || entry.IsForced),
      }));
    }
    const preferred = subtitleTracks.findIndex((entry) => entry.preferred);
    if (subtitleTracks.length) await selectSubtitle(preferred >= 0 ? preferred : 0);
    else clearSubtitles();
  } catch {
    if (generation !== playerGeneration || !room) return;
    sourceHeight = 0;
    clearSubtitles();
  }
  if (generation !== playerGeneration || !room) return;
  renderQualityChoices();
  paintStatus();
}

function isUploadedSource() {
  return Boolean(room && room.source && ["upload", "downloaded"].includes(room.source.kind));
}

function uploadMediaUrl(file, targetRoom = room) {
  const source = targetRoom.source;
  if (source.kind === "downloaded") {
    return `${SOCIAL}/rooms/${encodeURIComponent(targetRoom.id)}/downloaded/${encodeURIComponent(source.mediaId)}/stream?token=${encodeURIComponent(session.token)}`;
  }
  return `${SOCIAL}/rooms/${encodeURIComponent(targetRoom.id)}/uploads/${encodeURIComponent(source.uploadId)}/${encodeURIComponent(file)}?token=${encodeURIComponent(session.token)}`;
}

function uploadQualityUrl(quality, startSeconds, targetRoom = room) {
  return `${SOCIAL}/rooms/${encodeURIComponent(targetRoom.id)}/quality?token=${encodeURIComponent(session.token)}&quality=${encodeURIComponent(quality)}&start=${encodeURIComponent(String(startSeconds || 0))}`;
}

let uploadRecoveryTimer = null;
let uploadRecoveryAttempts = 0;
let uploadGeneration = 0;

function resetUploadRecovery() {
  clearTimeout(uploadRecoveryTimer);
  uploadRecoveryTimer = null;
  uploadRecoveryAttempts = 0;
  uploadGeneration += 1;
}

function loadUploadedSource(next, startSeconds = 0, paused = true, quality = "original") {
  const source = next.source;
  uploadGeneration += 1;
  const generation = uploadGeneration;
  beginMediaLoad();
  destroyHls();
  const wanted = quality && quality !== "auto" ? quality : "original";
  const useHls = wanted === "original" && source.playback === "hls" && window.Hls && Hls.isSupported();
  activeQuality = wanted === "original" ? "original" : wanted;
  linkPlayback = "";
  const start = Math.max(0, startSeconds || 0);
  streamOffset = activeQuality === "original" ? 0 : start;
  const stream = activeQuality === "original"
    ? uploadMediaUrl(source.file, next)
    : uploadQualityUrl(activeQuality, start, next);
  const restore = () => {
    if (generation !== uploadGeneration || !room || room.id !== next.id || !room.source || room.source.uploadId !== source.uploadId || room.source.mediaId !== source.mediaId) return;
    const playback = remotePlayback || next.playback;
    let target = Math.max(0, startSeconds || 0);
    let shouldPause = paused;
    if (playback) {
      target = Math.max(0, expectedPosition());
      shouldPause = Boolean(playback.paused);
    }
    restorePlayerState(target, shouldPause);
  };
  switchingQuality = true;
  onPlayerMetadata(restore);
  if (useHls) {
    const instance = new Hls({
      startPosition: Math.max(0, startSeconds || expectedPosition() || 0),
      liveDurationInfinity: false,
    });
    hls = instance;
    instance.on(Hls.Events.ERROR, (_event, data) => {
      if (hls !== instance || generation !== uploadGeneration || !data.fatal) return;
      recoverUploadedPlayback(data.type);
    });
    instance.loadSource(stream);
    instance.attachMedia(video);
  } else {
    video.src = stream;
  }
}

function recoverUploadedPlayback(type) {
  if (playerDismissed || !isUploadedSource() || uploadRecoveryTimer) return;
  if (room.source.kind === "downloaded") {
    if (activeQuality === "original" && !originalBroken && room.source.available !== false) {
      fallbackFromOriginal();
      return;
    }
    switchingQuality = false;
    pendingSeek = null;
    document.getElementById("player-status").textContent = room.source.available === false
      ? "This media is no longer available."
      : "Unable to play this media in this browser.";
    return;
  }
  if (uploadRecoveryAttempts >= 3) {
    showToast("Could not play the uploaded video. Try reopening the room.", true);
    return;
  }
  uploadRecoveryAttempts += 1;
  const generation = uploadGeneration;
  const position = playbackTime() || expectedPosition();
  const paused = remotePlayback ? Boolean(remotePlayback.paused) : video.paused;
  uploadRecoveryTimer = setTimeout(() => {
    uploadRecoveryTimer = null;
    if (generation !== uploadGeneration || !isUploadedSource()) return;
    if (hls && type === window.Hls?.ErrorTypes.MEDIA_ERROR) {
      hls.recoverMediaError();
      return;
    }
    loadUploadedSource(room, position, paused);
  }, 1000 * uploadRecoveryAttempts);
}

function restorePlayerState(target, paused) {
  if (playerDismissed) return;
  suppressPlaybackEvents();
  const duration = playbackDuration();
  const position = Math.max(0, Number(target) || 0);
  const bounded = duration ? Math.min(position, duration) : position;
  const transcoded = activeQuality !== "original" && linkPlayback !== "hls";
  pendingSeek = null;
  if (transcoded) {
    const local = Math.max(0, bounded - streamOffset);
    if (local > 0.25 && video.seekable && video.seekable.length) {
      const end = video.seekable.end(video.seekable.length - 1);
      // A live pipe reports 0 to 0; seeking it jumps back to the start.
      if (end > 1 && local <= end) video.currentTime = local;
    }
  } else {
    video.currentTime = bounded;
  }
  switchingQuality = false;
  qualityLoadedAt = performance.now();
  if (!paused) {
    requestPlay();
  } else {
    video.pause();
  }
  syncChrome();
  syncResumePrompt();
}

// Mobile browsers only allow an automatic play() for a few seconds after the
// user opened the page. Later attempts (after a reload or reconnect) are
// rejected, so ask for a tap instead of silently staying paused.
function requestPlay() {
  const generation = playerGeneration;
  return video.play().then(() => {
    resumeNeeded = false;
    syncResumePrompt();
  }).catch(() => {
    if (!room || generation !== playerGeneration || video.ended) return;
    if (remotePlayback && !remotePlayback.paused) {
      resumeNeeded = true;
      syncResumePrompt();
    }
  });
}

function syncResumePrompt() {
  const prompt = document.getElementById("wr-resume");
  if (!prompt) return;
  const show = Boolean(resumeNeeded && room && room.source && !playerDismissed && video.paused
    && remotePlayback && !remotePlayback.paused);
  if (!show) resumeNeeded = resumeNeeded && Boolean(room && video.paused);
  prompt.hidden = !show;
}

function playCurrent(quality, startSeconds, paused) {
  if (!room || !room.source || playerDismissed) return;
  if (isUploadedSource()) {
    loadUploadedSource(room, startSeconds, paused, quality);
    renderQualityChoices();
    return;
  }
  const start = Math.max(0, startSeconds || 0);
  if (holdLocal) heldPosition = start;
  video.playbackRate = 1;
  switchingQuality = true;
  beginMediaLoad();
  destroyHls();
  suppressPlaybackEvents();
  const useOffset = quality !== "original";
  streamOffset = useOffset ? start : 0;
  if (hls || linkPlayback === "hls") {
    activeQuality = quality === "original" ? "original" : quality;
    renderQualityChoices();
    switchingQuality = false;
    return;
  }
  pendingSeek = useOffset || start > 0 ? start : null;
  if (currentItem) video.src = streamUrl(currentItem, quality, useOffset ? start : 0);
  else video.src = linkStreamUrl(quality, useOffset ? start : 0);
  qualityLoadedAt = performance.now();
  onPlayerMetadata(() => {
    const playback = remotePlayback;
    const target = holdLocal ? start : (playback ? expectedPosition() : start);
    const shouldPause = playback ? Boolean(playback.paused) : paused;
    restorePlayerState(target, shouldPause);
    checkOriginalPicture();
  });
}

// Subtitles are drawn separately from the video. If a seek or a failed
// transcode leaves the picture empty, recover the stream instead of leaving
// only the subtitle text on screen.
function checkOriginalPicture() {
  clearTimeout(pictureTimer);
  if (!linkPlayback || linkPlayback === "hls" || playerDismissed) return;
  const generation = playerGeneration;
  let tries = 0;
  const check = () => {
    if (!room || generation !== playerGeneration || playerDismissed || linkPlayback === "hls") return;
    if (video.videoWidth > 0) return;
    tries += 1;
    if (activeQuality === "original") {
      if ((video.currentTime > 0.5 || tries >= 8) && video.readyState >= 2 && !originalBroken) {
        fallbackFromOriginal();
        return;
      }
    } else if (video.readyState >= 2 && tries >= 8) {
      scheduleStreamRetry();
      return;
    } else if (tries >= 120) {
      // The converter may use its full start window, including one retry.
      scheduleStreamRetry();
      return;
    }
    pictureTimer = setTimeout(check, 500);
  };
  pictureTimer = setTimeout(check, 800);
}

function fallbackQuality() {
  const lower = lowerQuality("original");
  return lower === "720" || !lower ? "480" : lower;
}

function roomFollowPosition() {
  if (holdLocal) return playbackTime() || heldPosition;
  if (!remotePlayback) return playbackTime();
  return expectedPosition();
}

function rememberLocalPlace() {
  holdLocal = true;
  heldPosition = playbackTime() || heldPosition;
}

function moviePosition() {
  const duration = playbackDuration();
  const position = expectedPosition();
  return duration ? Math.min(position, duration) : position;
}

function holdIfBehind() {
  if (!remotePlayback || remotePlayback.paused || holdLocal || video.ended) return;
  if (playbackTime() > 1 && moviePosition() - playbackTime() > 4) rememberLocalPlace();
}

function fallbackFromOriginal() {
  if (!room || !room.source || originalBroken || linkPlayback === "hls") return;
  if (isUploadedSource() && room.source.playback === "hls") return;
  originalBroken = true;
  const paused = remotePlayback ? Boolean(remotePlayback.paused) : video.paused;
  const next = fallbackQuality();
  activeQuality = next;
  renderQualityChoices();
  document.getElementById("player-status").textContent = qualityLabel();
  playCurrent(next, roomFollowPosition(), paused);
}

async function applyQuality(choice, keepTime) {
  if (!currentItem && !linkPlayback && !isUploadedSource()) return;
  const time = keepTime ? playbackTime() : 0;
  const paused = video.paused;
  qualityMode = choice === "auto" ? "auto" : "manual";
  let next = choice;
  if (choice === "auto") next = pickAutoQuality();
  if (next !== "original" && sourceHeight && Number(next) >= sourceHeight) next = "original";
  if (linkPlayback === "hls" && hls) {
    qualityMode = choice === "auto" ? "auto" : "manual";
    if (choice === "auto") hls.currentLevel = -1;
    else {
      const want = next === "original" ? (sourceHeight || 1080) : Number(next);
      let best = 0;
      hls.levels.forEach((level, index) => {
        if ((level.height || 0) <= want) best = index;
      });
      hls.currentLevel = best;
      next = String(hls.levels[best] && hls.levels[best].height || want);
    }
    activeQuality = choice === "auto" ? activeQuality : next;
    renderQualityChoices();
    document.getElementById("player-status").textContent = qualityLabel();
    return;
  }
  activeQuality = next;
  renderQualityChoices();
  document.getElementById("player-status").textContent = `Quality ${qualityLabel()}`;
  playCurrent(next, time, paused);
}

function transcodedLink() {
  if (activeQuality === "original" || linkPlayback === "hls") return false;
  if (isUploadedSource()) return true;
  return Boolean(linkPlayback);
}

// A stream that stops early looks exactly like the movie ending.
function earlyTranscodeEnd() {
  if (!video.ended) return false;
  if (isUploadedSource() && activeQuality === "original") return false;
  const duration = knownDuration || libraryDuration || playbackDuration();
  if (duration > 0) return playbackTime() < duration - 2.5;
  return Boolean(remotePlayback && !remotePlayback.paused);
}

function seekTo(seconds, holdStream = false) {
  const duration = playbackDuration();
  const target = Math.max(0, duration ? Math.min(duration, seconds) : seconds);
  if (isUploadedSource() && !transcodedLink()) {
    video.currentTime = target;
    return;
  }
  if (transcodedLink()) {
    // This live transcode is not seekable. Setting currentTime jumps back to
    // the start of the pipe. Hold only a healthy player that is already near
    // the room time. streamOffset is the pipe start, not the current playhead.
    const drift = target - playbackTime();
    if (holdStream && !video.error && !video.ended) {
      // Keep this pipe while it is opening, paused near the room time, or only
      // a little behind. Restarting every sync correction starts another
      // server transcode and the movie stops playing.
      if (video.readyState < 2 || switchingQuality) return;
      if (drift >= -0.5 && drift < 12) return;
    }
    const paused = remotePlayback ? Boolean(remotePlayback.paused) : video.paused;
    playCurrent(activeQuality, target, paused);
    return;
  }
  video.currentTime = target;
}

function noteStall() {
  holdIfBehind();
  if (qualityMode !== "auto" || switchingQuality || video.paused || linkPlayback === "hls") return;
  // Right after a quality change the new stream is still filling its buffer.
  if (performance.now() - qualityLoadedAt < 8000) return;
  stallCount += 1;
  if (stallCount < 2) return;
  stallCount = 0;
  const next = lowerQuality(activeQuality);
  if (!next) return;
  activeQuality = next;
  playCurrent(next, roomFollowPosition(), remotePlayback ? Boolean(remotePlayback.paused) : false);
  renderQualityChoices();
  document.getElementById("player-status").textContent = qualityLabel();
}

function scheduleAutoRaise() {
  clearTimeout(autoUpTimer);
  if (qualityMode !== "auto") return;
  autoUpTimer = setTimeout(() => {
    if (qualityMode !== "auto" || video.paused || switchingQuality) return;
    // Raising restarts the stream, which makes a struggling connection stall
    // again and flap between qualities. Only raise on a healthy buffer.
    if (performance.now() - qualityLoadedAt < 60000) return scheduleAutoRaise();
    const buffered = video.buffered;
    const ahead = buffered.length ? buffered.end(buffered.length - 1) - video.currentTime : 0;
    if (ahead < 20) return scheduleAutoRaise();
    const next = higherQuality(activeQuality);
    if (!next || (originalBroken && next === "original")) return scheduleAutoRaise();
    activeQuality = next;
    playCurrent(next, roomFollowPosition(), remotePlayback ? Boolean(remotePlayback.paused) : false);
    renderQualityChoices();
    scheduleAutoRaise();
  }, 18000);
}

function clearPlayerMedia() {
  playerGeneration += 1;
  beginMediaLoad();
  resetUploadRecovery();
  destroyHls();
  pendingSeek = null;
  switchingQuality = false;
  suppressPlaybackEvents();
  video.pause();
  video.removeAttribute("src");
  video.srcObject = null;
  video.load();
  currentItem = null;
  resetQualityState();
  document.getElementById("quality-wrap").hidden = true;
}

function loadRoomSource(next) {
  if (playerDismissed) return;
  if (window.WatchLibrary) WatchLibrary.sourceLoaded(next);
  const source = next && next.source;
  clearPlayerMedia();
  if (!source) {
    document.getElementById("player-title").textContent = next ? next.name : "Room";
    document.getElementById("player-status").textContent = "Waiting for a direct video link";
    return;
  }
  document.getElementById("player-title").textContent = source.title || next.name;
  document.getElementById("player-status").textContent = `${next.memberCount} in ${next.name}`;
  if (source.kind === "downloaded" && source.available === false) {
    document.getElementById("player-status").textContent = "This media is no longer available.";
    return;
  }
  if (source.kind === "upload" || source.kind === "downloaded") {
    switchingQuality = true;
    video.pause();
    video.removeAttribute("src");
    video.load();
    knownDuration = Number(source.duration) || 0;
    sourceHeight = Number(source.height) || 0;
    subtitleTracks = (source.subtitles || []).map((track, index) => ({
      index,
      label: track.label,
      preferred: track.preferred,
      uploadUrl: uploadMediaUrl(track.file, next),
    }));
    renderSubtitleMenu();
    const preferred = subtitleTracks.findIndex((track) => track.preferred);
    if (subtitleTracks.length) selectSubtitle(preferred >= 0 ? preferred : 0);
    renderQualityChoices();
    loadUploadedSource(next, expectedPosition(), !next.playback || next.playback.paused, "original");
    if (source.kind === "downloaded" && window.WatchLinkSubtitles) WatchLinkSubtitles.start(next);
    return;
  }
  if (source.kind === "library") {
    currentItem = { Id: source.itemId, Name: source.title };
    renderQualityChoices();
    playCurrent("original", 0, true);
    const generation = playerGeneration;
    loadLibraryHeight(source.itemId).then(() => {
      if (!room || generation !== playerGeneration) return;
      renderQualityChoices();
      if (qualityMode !== "auto" || activeQuality !== "original") return;
      const wanted = pickAutoQuality();
      if (wanted !== "original") {
        activeQuality = wanted;
        playCurrent(wanted, roomFollowPosition(), video.paused);
        renderQualityChoices();
      }
    });
    return;
  }
  linkPlayback = source.playback === "hls" ? "hls" : "file";
  renderQualityChoices();
  if (window.WatchLinkSubtitles) WatchLinkSubtitles.start(next);
  const stream = linkStreamUrl("original", 0);
  switchingQuality = true;
  onPlayerMetadata(() => {
    restorePlayerState(expectedPosition(), !remotePlayback || Boolean(remotePlayback.paused));
  });
  if (linkPlayback === "hls" && window.Hls && Hls.isSupported()) {
    const instance = new Hls();
    hls = instance;
    hls.on(Hls.Events.MANIFEST_PARSED, () => {
      if (hls !== instance || !room) return;
      const heights = hls.levels.map((level) => level.height || 0);
      sourceHeight = Math.max(0, ...heights);
      hls.currentLevel = -1;
      renderQualityChoices();
    });
    hls.on(Hls.Events.LEVEL_SWITCHED, (_event, data) => {
      if (hls !== instance || !room) return;
      const level = hls.levels[data.level];
      if (level && level.height) activeQuality = level.height >= (sourceHeight || level.height) ? "original" : String(level.height);
      renderQualityChoices();
    });
    hls.loadSource(stream);
    hls.attachMedia(video);
    return;
  }
  video.src = stream;
}

function rememberPlayback(playback) {
  remotePlayback = playback || null;
  remoteReceivedAt = performance.now();
}

function expectedPosition() {
  if (!remotePlayback) return 0;
  if (remotePlayback.paused) return remotePlayback.position || 0;
  return (remotePlayback.position || 0) + (performance.now() - remoteReceivedAt) / 1000;
}

function isOwnPlayback(playback) {
  if (!playback) return false;
  if (playback.sessionId) return playback.sessionId === playbackSessionId;
  if (typeof playback.version === "number") return false;
  return Boolean(session && playback.by === session.userId);
}

function olderPlayback(playback) {
  return Boolean(
    playback && remotePlayback
    && typeof playback.version === "number"
    && typeof remotePlayback.version === "number"
    && playback.version < remotePlayback.version
  );
}

function canInRoom(action, state = room) {
  if (!state || !state.defaultPermissions) return true;
  if (!session) return false;
  if (state.hostId === session.userId || (profile && profile.admin)) return true;
  const me = state.members.find((person) => person.userId === session.userId);
  return Boolean(me && me.permissions && me.permissions[action]);
}

function isRoomHost() {
  return Boolean(room && session && (room.hostId === session.userId || (profile && profile.admin)));
}

function canControlPlayback() {
  return canInRoom("playback");
}

function liveWindowStart() {
  return Math.max(0, expectedPosition() - LIVE_WINDOW);
}

function syncLiveEdge() {
  const button = document.getElementById("live-edge");
  if (button) button.hidden = true;
}

function bufferedAhead() {
  const ranges = video.buffered;
  if (!ranges.length) return 0;
  const now = video.currentTime || 0;
  for (let i = 0; i < ranges.length; i += 1) {
    if (now >= ranges.start(i) - 0.25 && now <= ranges.end(i) + 0.25) return Math.max(0, ranges.end(i) - now);
  }
  return 0;
}

function paintPlace() {
  const place = document.getElementById("place-label");
  const buffer = document.getElementById("buffer-label");
  const show = Boolean(room && room.source && !playerDismissed);
  if (place) {
    place.hidden = !show;
    if (show) place.textContent = `Movie ${formatTime(moviePosition())} · You ${formatTime(playbackTime())}`;
  }
  if (buffer) {
    const ahead = bufferedAhead();
    buffer.hidden = !show;
    buffer.textContent = ahead >= 1 ? `Loaded +${Math.floor(ahead)}s` : "Loading ahead";
  }
}

async function applyRemotePlayback(force = false) {
  if (!room || !room.source || !remotePlayback || playerDismissed) return;
  if (remotePlayback.action === "seek" && !isOwnPlayback(remotePlayback)) {
    holdLocal = false;
    localBehind = false;
  }
  if (holdLocal) {
    if (remotePlayback.paused && !video.paused) video.pause();
    else if (!remotePlayback.paused && video.paused && !video.ended && !resumeNeeded) await requestPlay();
    return;
  }
  if (force !== true && isOwnPlayback(remotePlayback) && canInRoom("playback")) return;
  if (switchingQuality || seeking) {
    if (force === true) pendingRemoteApply = true;
    return;
  }
  if (applyingRemote && force !== true) {
    pendingRemoteApply = true;
    return;
  }
  const playback = remotePlayback;
  const target = expectedPosition();
  const generation = playerGeneration;
  suppressPlaybackEvents();
  try {
    const tolerance = playback.paused && playback.action === "seek" ? 0.15 : 1.5;
    if (Math.abs(playbackTime() - target) > tolerance) seekTo(target, true);
    if (playback.paused && !video.paused) video.pause();
    if (!playback.paused && video.paused && !video.ended) {
      await requestPlay();
    }
    if (playback.paused) {
      resumeNeeded = false;
      syncResumePrompt();
    }
  } finally {
    if (room && generation === playerGeneration) suppressPlaybackEvents();
  }
}

function sendPlayback(position, paused, action = "playback") {
  if (!room || !room.source || !canControlPlayback()) return false;
  const safePosition = Math.max(0, Number(position) || 0);
  const message = {
    type: "playback",
    roomId: room.id,
    paused: Boolean(paused),
    position: safePosition,
    action,
    clientSeq: ++playbackClientSeq,
  };
  if (typeof room.sourceVersion === "number") message.sourceVersion = room.sourceVersion;
  const sent = sendSocket(message);
  if (sent) {
    rememberPlayback({
      paused: Boolean(paused),
      position: safePosition,
      by: session ? session.userId : "",
      sessionId: playbackSessionId,
      action,
      clientSeq: playbackClientSeq,
      sourceVersion: room.sourceVersion,
      version: remotePlayback ? remotePlayback.version : undefined,
    });
  }
  return sent;
}

function publishPlayback(event) {
  if (event && event.type === "pause" && video.ended && window.WatchLibrary && WatchLibrary.activeQueue()) return;
  if (!room || playerDismissed || applyingRemote || switchingQuality || !room.source) return;
  // A pause that the browser or a broken stream caused must not pause the room.
  if (event && event.type === "pause" && remotePlayback && !remotePlayback.paused
      && (resumeNeeded || video.error || video.readyState < 3 || document.hidden || !document.hasFocus() || earlyTranscodeEnd())) return;
  if (isUploadedSource() && video.readyState === 0) return;
  if (event && event.type === "seeked" && explicitSeekPublished) {
    explicitSeekPublished = false;
    return;
  }
  // Only the host, or a guest the host allowed, moves the shared clock.
  if (!canControlPlayback()) return;
  // A reload that lands far from the room clock must not drag everyone backward.
  if (remotePlayback && Math.abs(playbackTime() - expectedPosition()) > 3) {
    applyRemotePlayback(true);
    return;
  }
  sendPlayback(playbackTime(), video.paused, event && event.type === "seeked" ? "seek" : "playback");
}

let explicitSeekPublished = false;

function userSeek(seconds) {
  if (!room || !room.source || !session) return;
  const host = canControlPlayback();
  if (!host) {
    syncChrome();
    return;
  }
  const duration = playbackDuration();
  let target = Math.max(0, duration ? Math.min(duration, Number(seconds) || 0) : Math.max(0, Number(seconds) || 0));
  const paused = switchingQuality && remotePlayback ? Boolean(remotePlayback.paused) : video.paused;
  const transcoded = activeQuality !== "original" && linkPlayback !== "hls";

  // Publish the requested position before reloading a transcoded stream.
  holdLocal = false;
  clearTimeout(streamRetryTimer);
  streamRetryTimer = null;
  sendPlayback(target, paused, "seek");
  suppressPlaybackEvents();
  if (transcoded) {
    seekTo(target);
  } else if (switchingQuality && video.readyState === 0) {
    // The metadata callback restores the latest playback state.
  } else {
    explicitSeekPublished = Math.abs((video.currentTime || 0) - target) > 0.001;
    seekTo(target);
  }
  syncChrome();
}

async function requestRoomSource(roomId, payload) {
  if (room && room.id === roomId && !canInRoom("media")) {
    throw new Error("The host has restricted media changes. Create a new room to play this video.");
  }
  const selection = { roomId, payload, version: null };
  pendingSourceSelections.push(selection);
  try {
    const data = await social(`/rooms/${roomId}/source`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
    selection.version = data.room ? data.room.sourceVersion : null;
    // The caller applies the response in the promise continuation.
    setTimeout(() => removeSourceSelection(selection), 0);
    return data;
  } catch (error) {
    removeSourceSelection(selection);
    throw error;
  }
}

function removeSourceSelection(selection) {
  const index = pendingSourceSelections.indexOf(selection);
  if (index >= 0) pendingSourceSelections.splice(index, 1);
}

function isLocalSourceSelection(next) {
  return pendingSourceSelections.some((selection) => {
    if (selection.roomId !== next.id || !next.source) return false;
    if (selection.version !== null && selection.version !== undefined) {
      return selection.version === next.sourceVersion;
    }
    const source = next.source;
    const payload = selection.payload;
    if (payload.itemId) return source.kind === "library" && source.itemId === payload.itemId;
    if (payload.uploadId) return source.kind === "upload" && source.uploadId === payload.uploadId;
    if (payload.url) return source.kind === "link";
    if (payload.queueStart) return true;
    return false;
  });
}

function updateChatMeta() {
  const value = room ? `${room.memberCount || 1} in ${room.name}` : "Watch together";
  const meta = document.getElementById("chat-meta");
  if (meta.textContent !== value) meta.textContent = value;
}

function syncRoomChat(next, sameRoom) {
  const incoming = next.messages || [];
  if (!sameRoom || renderedChatRoom !== next.id || !chatLog.firstChild) {
    resetChatLog();
    incoming.forEach((message) => addChat(message, false));
    renderedChatRoom = next.id;
    updateChatMeta();
    return;
  }

  const rows = Array.from(chatLog.children).filter((node) => node.classList.contains("chat-item"));
  let desired = incoming.slice();
  if (rows.length) {
    if (!incoming.length) {
      desired = rows.map((row) => row.chatMessage);
    } else {
      const lastId = incoming[incoming.length - 1].id;
      const index = rows.findIndex((row) => row.chatMessage && row.chatMessage.id === lastId);
      if (index >= 0 && index < rows.length - 1) {
        // An HTTP response can predate a message already received over the WebSocket.
        desired = desired.concat(rows.slice(index + 1).map((row) => row.chatMessage));
      }
    }
  }

  const unchanged = desired.length === rows.length
    && desired.every((message, index) => rows[index].chatSignature === JSON.stringify(message));
  if (unchanged) {
    updateChatMeta();
    return;
  }

  const existing = new Map();
  for (const row of rows) {
    if (row.chatMessage && row.chatMessage.id != null) existing.set(row.chatMessage.id, row);
  }

  const result = desired.map((message) => {
    const row = message.id != null ? existing.get(message.id) : null;
    if (row && row.chatSignature === JSON.stringify(message)) {
      existing.delete(message.id);
      return row;
    }
    return createChatRow(message);
  });

  const keep = new Set(result);
  for (const row of Array.from(chatLog.children)) {
    if (!keep.has(row)) row.remove();
  }
  result.forEach((row, index) => {
    const current = chatLog.children[index] || null;
    if (current !== row) chatLog.insertBefore(row, current);
  });
  if (!result.length) resetChatLog();
  pinChat();
  updateChatMeta();
}

function pinChat() {
  const stick = () => { chatLog.scrollTop = chatLog.scrollHeight; };
  stick();
  requestAnimationFrame(stick);
}

async function enterRoom(next, options = {}) {
  if (!next || !session) return;
  if (departedRooms.has(next.id)) return;
  const sameRoom = Boolean(room && room.id === next.id);
  if (sameRoom && !options.reconnect && next.permissionsVersion < room.permissionsVersion) return;
  if (
    sameRoom
    && typeof room.sourceVersion === "number"
    && typeof next.sourceVersion === "number"
    && next.sourceVersion < room.sourceVersion
  ) return;

  if (sameRoom && room.queue && (!next.queue || next.queue.version < room.queue.version)) {
    next = { ...next, queue: room.queue };
  }
  const sourceKey = JSON.stringify((room && room.source) || null);
  const nextKey = JSON.stringify(next.source || null);
  const versioned = sameRoom && typeof room.sourceVersion === "number" && typeof next.sourceVersion === "number";
  const changed = !sameRoom || enteredRoomId !== next.id || (versioned ? room.sourceVersion !== next.sourceVersion : sourceKey !== nextKey);
  if (changed && room) saveWatchHistory(true);
  if (room && !sameRoom) {
    abortLocalUpload();
    stopVoice();
    clearPlayerMedia();
    document.getElementById("chat-float").replaceChildren();
    document.getElementById("chat-text").value = "";
  }

  const firstEntry = enteredRoomId !== next.id;
  const localSelection = changed && isLocalSourceSelection(next);
  const browsing = screenName === "home" || screenName === "profile" || screenName === "person";
  const openFull = firstEntry || !sameRoom || localSelection || screens.player.classList.contains("watching")
    || (!browsing && !options.reconnect && changed);
  const resumeDismissed = playerDismissed && openFull && (localSelection || firstEntry || !sameRoom);

  const stalePlayback = sameRoom && !changed && olderPlayback(next.playback);
  const previous = remotePlayback;
  const lostPlayback = sameRoom && canInRoom("playback") && !canInRoom("playback", next);
  const mediaChanged = sameRoom && canInRoom("media") !== canInRoom("media", next);
  const lostVoice = sameRoom && canInRoom("voice") && !canInRoom("voice", next);
  room = next;
  if (Array.isArray(next.views)) rememberViews(next.views);
  enteredRoomId = next.id;
  if (lostVoice) stopVoice(false);
  if (lostPlayback) {
    seeking = false;
    explicitSeekPublished = false;
  }
  if (mediaChanged) {
    if (!canInRoom("media")) abortLocalUpload();
    renderSubtitleMenu();
  }
  for (const [userId] of peers) {
    const peer = next.members.find((person) => person.userId === userId);
    if (!peer || peer.permissions?.voice === false) closePeer(userId);
  }
  if (!sameRoom) renderRooms(rooms);
  if (!stalePlayback) {
    const unchanged = sameRoom && !changed && previous && next.playback
      && typeof previous.version === "number"
      && previous.version === next.playback.version
      && !options.reconnect;
    if (!unchanged || lostPlayback) rememberPlayback(next.playback);
  }
  syncRoomChat(next, sameRoom && !firstEntry);
  if (!sameRoom || firstEntry) {
    const chat = document.getElementById("chat");
    if (chat.hidden) chat.hidden = false;
  }
  if (changed || firstEntry) {
    const link = document.getElementById("source-link");
    const value = next.source && next.source.kind === "link" ? next.source.url : "";
    if (link.value !== value) link.value = value;
  }
  const uploadKey = JSON.stringify([next.id, next.upload || null]);
  if (mediaChanged || uploadKey !== renderedUploadKey) {
    renderedUploadKey = uploadKey;
    renderUploadStatus(next.upload || null);
  }
  paintContinue();

  if (!sameRoom || firstEntry) playerDismissed = false;
  if (resumeDismissed) playerDismissed = false;

  if (openFull) {
    if (changed || firstEntry || screens.player.classList.contains("watching")) show("player");
  }
  if (changed || resumeDismissed) {
    explicitSeekPublished = false;
    if (!playerDismissed) loadRoomSource(next);
    else {
      document.getElementById("player-title").textContent = next.source ? next.source.title || next.name : next.name;
    }
  } else if (playerDismissed) {
    document.getElementById("player-status").textContent = `${next.memberCount} in ${next.name}`;
  } else {
    document.getElementById("player-status").textContent = `${next.memberCount} in ${next.name}`;
    if (options.reconnect || lostPlayback) {
      await applyRemotePlayback(true);
    } else if (!stalePlayback && next.playback && previous
      && typeof next.playback.version === "number"
      && next.playback.version !== previous.version) {
      await applyRemotePlayback();
    }
  }
  syncPlaybackAccess();
  if (window.WatchRoomUI) WatchRoomUI.render();
  if (window.WatchMiniPlayer) WatchMiniPlayer.sync();
  if (window.WatchLibrary) WatchLibrary.roomChanged();
  const watchTitle = (next.source && next.source.title) || next.name;
  const watchKey = JSON.stringify([next.id, watchTitle]);
  if (options.reconnect || watchKey !== renderedWatchKey) {
    if (sendSocket({ type: "watch", title: watchTitle })) renderedWatchKey = watchKey;
  }
}

async function joinRoom(roomId) {
  const data = await social(`/rooms/${roomId}/join`, { method: "POST", body: "{}" });
  departedRooms.delete(roomId);
  await enterRoom(data.room);
  if (room && room.id === roomId && screenName !== "player") show("player");
}

async function playLibraryItem(item) {
  if (!room) {
    const created = await social("/rooms", {
      method: "POST",
      body: JSON.stringify({ name: item.Name.slice(0, 40) }),
    });
    room = created.room;
  }
  const data = await requestRoomSource(room.id, { itemId: item.Id, title: item.Name });
  await enterRoom(data.room);
}

async function selectRoomUpload(uploadId) {
  if (!room) return;
  const roomId = room.id;
  const data = await requestRoomSource(roomId, { uploadId });
  if (room && room.id === roomId) await enterRoom(data.room);
}

function dismissMiniPlayer() {
  if (!room || !room.source || playerDismissed) return;
  saveWatchHistory(true);
  playerDismissed = true;
  pendingRemoteApply = false;
  explicitSeekPublished = false;
  seeking = false;
  clearPlayerMedia();
  closePlayerMenus();
  clearTimeout(chromeTimer);
  syncChrome();
  if (window.WatchMiniPlayer) WatchMiniPlayer.sync();
}

function releaseCurrentRoom(notifyVoice = true) {
  if (room) {
    saveWatchHistory(true);
    departedRooms.add(room.id);
  }
  abortLocalUpload();
  room = null;
  playerDismissed = false;
  enteredRoomId = null;
  renderedChatRoom = null;
  renderedUploadKey = null;
  renderedWatchKey = null;
  remotePlayback = null;
  pendingRemoteApply = false;
  explicitSeekPublished = false;
  seeking = false;
  renderUploadStatus(null);
  stopVoice(notifyVoice);
  clearPlayerMedia();
  clearTimeout(chromeTimer);
  closePlayerMenus();
  chatLog.innerHTML = "";
  document.getElementById("chat-float").replaceChildren();
  document.getElementById("film-reacts").replaceChildren();
  syncFilmReactBar();
  document.getElementById("chat-text").value = "";
  clearReply();
  document.getElementById("chat").hidden = true;
  document.getElementById("player-title").textContent = "";
  document.getElementById("player-status").textContent = "";
  document.getElementById("source-link").value = "";
  if (screens.player.classList.contains("is-fullscreen") || screens.player.classList.contains("force-landscape")) {
    setFullscreen(false).catch(() => {});
  }
  syncChrome();
  if (window.WatchRoomUI) WatchRoomUI.render();
  if (window.WatchMiniPlayer) WatchMiniPlayer.sync();
  if (window.WatchLibrary) WatchLibrary.roomChanged();
}

async function leaveCurrentRoom() {
  if (!room) return;
  const roomId = room.id;
  releaseCurrentRoom();
  try {
    await social(`/rooms/${roomId}/leave`, { method: "POST", body: "{}" });
  } catch {
    // The room may already be gone.
  }
  if (room) return;
  sendSocket({ type: "watch", title: "" });
  if (session && session.guest) {
    const guestRoom = session.roomId || sharedRoomId();
    logout(false);
    showGuestGate(guestRoom);
    return;
  }
  show("home");
  await loadHome();
}

function startPolling() {
  stopPolling();
  pollTimer = setInterval(async () => {
    try {
      if (room && !playerDismissed && (!screens.player.hidden || (window.WatchMiniPlayer && WatchMiniPlayer.isMinimized()))) {
        await applyRemotePlayback();
      }
    } catch {
      // Keep the current screen if a poll fails.
    }
  }, 1000);
}

function stopPolling() {
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = null;
}

function resetChatLog() {
  chatLog.innerHTML = "";
  const empty = document.createElement("p");
  empty.id = "chat-empty";
  empty.className = "chat-empty";
  empty.textContent = "No messages yet. React while you watch.";
  chatLog.appendChild(empty);
}

function showChatFloat(message) {
  if (!screens.player.classList.contains("is-fullscreen") || !document.getElementById("chat").hidden) return;
  const box = document.getElementById("chat-float");
  const line = document.createElement("p");
  line.textContent = `${message.name}: ${message.text}`;
  box.appendChild(line);
  box.hidden = false;
  setTimeout(() => {
    line.remove();
    box.hidden = !box.children.length;
  }, 4200);
}

function createChatRow(message) {
  const row = document.createElement("article");
  row.chatMessage = message;
  row.chatSignature = JSON.stringify(message);
  row.className = "chat-item" + (message.userId === session.userId ? " mine" : "");
  const img = document.createElement("img");
  const mark = document.createElement("span");
  mark.className = "avatar-fallback";
  paintAvatar(img, mark, message.avatar, message.name);
  const body = document.createElement("div");
  body.className = "chat-bubble";
  const stamp = message.at ? new Date(message.at * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";
  body.innerHTML = `<div class="meta"><strong></strong><time></time></div><p></p>`;
  body.querySelector("strong").textContent = message.name;
  const marks = document.createElement("span");
  marks.className = "name-emojis";
  paintEmojis(marks, message.emojis);
  body.querySelector("strong").appendChild(marks);
  body.querySelector("time").textContent = stamp;
  body.querySelector("p").textContent = message.text;
  body.querySelector("p").dir = "auto";
  body.querySelector("strong").dir = "auto";
  if (message.reply && message.reply.id) {
    const quote = document.createElement("button");
    quote.type = "button";
    quote.className = "chat-quote";
    quote.innerHTML = "<strong></strong><span></span>";
    quote.querySelector("strong").textContent = message.reply.name || "Message";
    quote.querySelector("span").textContent = message.reply.text || "";
    quote.addEventListener("click", (event) => {
      event.stopPropagation();
      const target = [...chatLog.querySelectorAll(".chat-item")].find((item) => item.chatMessage && String(item.chatMessage.id) === String(message.reply.id));
      if (target) target.scrollIntoView({ block: "center" });
    });
    body.insertBefore(quote, body.querySelector("p"));
  }
  const reacts = document.createElement("div");
  reacts.className = "chat-reacts";
  paintReactions(reacts, message);
  body.appendChild(reacts);
  row.append(img.hidden ? mark : img, body);
  if (canInRoom("chat")) {
    const more = document.createElement("button");
    more.type = "button";
    more.className = "chat-more";
    more.textContent = "☺";
    more.setAttribute("aria-label", "React or reply");
    more.addEventListener("click", (event) => {
      event.stopPropagation();
      const box = more.getBoundingClientRect();
      openChatMenu(message, box.left, box.top);
    });
    row.appendChild(more);
  }
  bindChatActions(row, message);
  return row;
}

const CHAT_EMOJIS = ["👍", "❤️", "😂", "😮", "😢", "🔥"];
let chatMenu = null;

function closeChatMenu() {
  if (chatMenu) chatMenu.remove();
  chatMenu = null;
}

function openChatMenu(message, x, y) {
  if (!canInRoom("chat") || !room || !message) return;
  closeChatMenu();
  const menu = document.createElement("div");
  menu.className = "chat-menu";
  for (const emoji of CHAT_EMOJIS) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = emoji;
    button.setAttribute("aria-label", `React ${emoji}`);
    button.addEventListener("click", () => {
      sendSocket({ type: "react", roomId: room.id, messageId: String(message.id), emoji });
      closeChatMenu();
    });
    menu.appendChild(button);
  }
  const reply = document.createElement("button");
  reply.type = "button";
  reply.className = "chat-menu-reply";
  reply.textContent = "Reply";
  reply.addEventListener("click", () => {
    startReply(message);
    closeChatMenu();
  });
  menu.appendChild(reply);
  const host = screens.player && !screens.player.hidden ? screens.player : document.body;
  menu.style.position = host === document.body ? "fixed" : "absolute";
  host.appendChild(menu);
  const point = chatMenuPoint(host, x, y);
  const left = Math.max(8, Math.min(point.x, point.width - menu.offsetWidth - 8));
  const top = Math.max(8, Math.min(point.y - menu.offsetHeight - 8, point.height - menu.offsetHeight - 8));
  menu.style.left = `${left}px`;
  menu.style.top = `${top}px`;
  chatMenu = menu;
}

function chatMenuPoint(host, x, y) {
  if (host === document.body) return { x, y, width: window.innerWidth, height: window.innerHeight };
  const box = host.getBoundingClientRect();
  if (host.classList.contains("force-landscape")) {
    return {
      x: y - box.top,
      y: box.left + box.width - x,
      width: host.offsetWidth,
      height: host.offsetHeight,
    };
  }
  return { x: x - box.left, y: y - box.top, width: box.width, height: box.height };
}

function bindChatActions(row, message) {
  let timer = null;
  let startX = 0;
  let startY = 0;
  row.addEventListener("contextmenu", (event) => {
    if (!canInRoom("chat")) return;
    event.preventDefault();
    openChatMenu(message, event.clientX, event.clientY);
  });
  row.addEventListener("pointerdown", (event) => {
    if (!canInRoom("chat") || event.pointerType !== "touch") return;
    startX = event.clientX;
    startY = event.clientY;
    clearTimeout(timer);
    timer = setTimeout(() => {
      timer = null;
      openChatMenu(message, event.clientX, event.clientY);
    }, 420);
  });
  row.addEventListener("pointermove", (event) => {
    if (Math.abs(event.clientX - startX) > 12 || Math.abs(event.clientY - startY) > 12) {
      clearTimeout(timer);
      timer = null;
    }
  });
  const finish = (event) => {
    clearTimeout(timer);
    timer = null;
    if (event.pointerType === "touch" && Math.abs(event.clientX - startX) > 56 && Math.abs(event.clientY - startY) < 36) {
      startReply(message);
    }
  };
  row.addEventListener("dblclick", (event) => {
    if (!canInRoom("chat")) return;
    event.preventDefault();
    startReply(message);
  });
  row.addEventListener("pointerup", finish);
  row.addEventListener("pointercancel", () => {
    clearTimeout(timer);
    timer = null;
  });
}

function paintReactions(box, message) {
  const reactions = message.reactions || {};
  box.replaceChildren();
  for (const emoji of CHAT_EMOJIS) {
    const people = reactions[emoji] || [];
    if (!people.length) continue;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "chat-react" + (people.includes(session.userId) ? " is-mine" : "");
    button.textContent = `${emoji} ${people.length}`;
    button.disabled = !canInRoom("chat");
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      if (!canInRoom("chat")) return;
      sendSocket({ type: "react", roomId: room.id, messageId: String(message.id), emoji });
    });
    box.appendChild(button);
  }
  box.hidden = !box.children.length;
}

let lastFilmReact = 0;

function filmReactAllowed() {
  return Boolean(room && session && room.source && !playerDismissed);
}

function closeFilmReactMenu() {
  const menu = document.getElementById("film-react-menu");
  const toggle = document.getElementById("film-react-toggle");
  if (menu) {
    menu.hidden = false;
    menu.classList.remove("is-open");
    menu.setAttribute("aria-hidden", "true");
  }
  if (toggle) toggle.setAttribute("aria-expanded", "false");
}

function placeFilmReacts() {
  const video = document.getElementById("video");
  const shell = video && video.parentElement;
  const layer = document.getElementById("film-reacts");
  const bar = document.getElementById("film-react-bar");
  if (!shell || !layer || !bar || !video.videoWidth || !video.videoHeight) return;
  const box = shell.getBoundingClientRect();
  if (!box.width || !box.height) return;
  const scale = Math.min(box.width / video.videoWidth, box.height / video.videoHeight);
  const shownW = video.videoWidth * scale;
  const shownH = video.videoHeight * scale;
  const midY = (box.height - shownH) / 2 + shownH / 2;
  const side = Math.max(10, (box.width - shownW) / 2 + 10);
  const chatOpen = screens.player.classList.contains("chat-open");
  bar.style.bottom = "auto";
  layer.style.top = "auto";
  layer.style.bottom = `${Math.max(64, (box.height - shownH) / 2 + 72)}px`;
  layer.style.left = chatOpen ? `${side}px` : "auto";
  layer.style.right = chatOpen ? "auto" : `${side}px`;
  bar.style.top = `${Math.max(36, midY - shownH / 2 + 28)}px`;
  bar.style.left = chatOpen ? `${side}px` : "auto";
  bar.style.right = chatOpen ? "auto" : `${Math.max(8, (box.width - shownW) / 2 + 8)}px`;
}

function syncFilmReactBar() {
  const bar = document.getElementById("film-react-bar");
  if (!bar) return;
  bar.hidden = !filmReactAllowed();
  if (bar.hidden) closeFilmReactMenu();
  else placeFilmReacts();
}

function sendFilmReact(emoji) {
  if (!filmReactAllowed() || !CHAT_EMOJIS.includes(emoji)) return;
  const now = Date.now();
  if (now - lastFilmReact < 400) return;
  lastFilmReact = now;
  sendSocket({ type: "burst", roomId: room.id, emoji });
  closeFilmReactMenu();
}

function showFilmReact(emoji) {
  if (!CHAT_EMOJIS.includes(emoji) || screens.player.hidden) return;
  const layer = document.getElementById("film-reacts");
  if (!layer) return;
  const item = document.createElement("span");
  item.className = "film-react";
  item.textContent = emoji;
  layer.appendChild(item);
  while (layer.children.length > 4) layer.firstElementChild.remove();
  setTimeout(() => item.remove(), 1350);
}

function applyReaction(messageId, reactions) {
  for (const row of chatLog.querySelectorAll(".chat-item")) {
    if (!row.chatMessage || String(row.chatMessage.id) !== String(messageId)) continue;
    row.chatMessage = { ...row.chatMessage, reactions };
    row.chatSignature = JSON.stringify(row.chatMessage);
    const box = row.querySelector(".chat-reacts");
    if (box) paintReactions(box, row.chatMessage);
  }
}

function addChat(message, announce) {
  const empty = document.getElementById("chat-empty");
  if (empty) empty.remove();
  const row = createChatRow(message);
  chatLog.appendChild(row);
  pinChat();
  updateChatMeta();
  if (announce && message.userId !== session.userId) {
    const chatClosed = document.getElementById("chat").hidden;
    const watching = !screens.player.hidden;
    const fullscreen = screens.player.classList.contains("is-fullscreen");
    if (fullscreen && chatClosed) setUnread(unreadChat + 1);
    if (announce) showChatFloat(message);
    if (watching && (chatClosed || fullscreen || document.fullscreenElement)) {
      showToast(`${message.name}: ${message.text}`, true);
    } else if (!watching) {
      showToast(`${message.name}: ${message.text}`, false);
    }
  }
}

function setUnread(count) {
  unreadChat = count;
  const badge = document.getElementById("fs-unread");
  badge.hidden = count < 1;
  badge.textContent = count > 9 ? "9+" : String(count);
}

function setChatOpen(open) {
  document.getElementById("chat").hidden = !open;
  screens.player.classList.toggle("chat-open", open && screens.player.classList.contains("is-fullscreen"));
  document.getElementById("fs-chat").classList.toggle("active", open && screens.player.classList.contains("is-fullscreen"));
  if (open) {
    setUnread(0);
    pinChat();
    if (screens.player.classList.contains("is-fullscreen")) revealChrome();
  }
  if (window.WatchRoomUI) WatchRoomUI.chatChanged(open);
  placeFilmReacts();
}

let nativeFullscreen = false;

function viewportBox() {
  const view = window.visualViewport;
  return {
    width: Math.round(view ? view.width : window.innerWidth),
    height: Math.round(view ? view.height : window.innerHeight),
    left: Math.round(view ? view.offsetLeft : 0),
    top: Math.round(view ? view.offsetTop : 0),
  };
}

async function enterNativeFullscreen(player) {
  const root = document.documentElement;
  const request = player.requestFullscreen || player.webkitRequestFullscreen;
  const requestRoot = root.requestFullscreen || root.webkitRequestFullscreen;
  try {
    if (request) await request.call(player);
    else if (requestRoot) await requestRoot.call(root);
    else if (video.webkitEnterFullscreen) video.webkitEnterFullscreen();
  } catch {
    try {
      if (requestRoot) await requestRoot.call(root);
    } catch {
      // CSS fullscreen still covers the page when the browser refuses the API.
    }
  }
  nativeFullscreen = Boolean(document.fullscreenElement || document.webkitFullscreenElement || video.webkitDisplayingFullscreen);
}

async function setFullscreen(on) {
  const player = screens.player;
  player.classList.toggle("is-fullscreen", on);
  document.body.classList.toggle("fs-active", on);
  document.body.style.overflow = on ? "hidden" : "";
  document.getElementById("fullscreen").classList.toggle("is-fullscreen", on);
  document.getElementById("fullscreen").setAttribute("aria-label", on ? "Exit full screen" : "Full screen");
  if (on) {
    setChatOpen(false);
    player.classList.remove("chat-open");
    document.getElementById("fs-top").hidden = false;
    document.getElementById("fs-title").textContent = document.getElementById("player-title").textContent;
    document.getElementById("settings-menu").hidden = true;
    if (window.WatchApp && WatchApp.setLandscape) WatchApp.setLandscape(true);
    const portrait = window.innerHeight > window.innerWidth;
    // Ask for real fullscreen on phones too. The rotated layout is only a
    // fallback when the browser refuses the fullscreen API.
    await enterNativeFullscreen(player);
    try {
      if (screen.orientation && screen.orientation.lock) await screen.orientation.lock("landscape");
    } catch {
      // Some mobile browsers only allow this after a rotate, so the layout fallback still runs.
    }
    syncLandscapeFallback();
    revealChrome();
  } else {
    nativeFullscreen = false;
    player.classList.remove("force-landscape");
    player.classList.remove("chat-open");
    document.getElementById("fs-chat").classList.remove("active");
    document.getElementById("fs-top").hidden = true;
    document.getElementById("settings-menu").hidden = true;
    syncLandscapeFallback();
    setChatOpen(true);
    if (window.WatchApp && WatchApp.setLandscape) WatchApp.setLandscape(false);
    try {
      if (screen.orientation && screen.orientation.unlock) screen.orientation.unlock();
    } catch {
      // Orientation unlock is optional.
    }
    if (document.fullscreenElement) await document.exitFullscreen().catch(() => {});
    else if (document.webkitFullscreenElement && document.webkitExitFullscreen) document.webkitExitFullscreen();
  }
  placeFilmReacts();
}

function isPhone() {
  return window.matchMedia("(max-width: 899px), (pointer: coarse)").matches;
}

function syncLandscapeFallback() {
  const player = screens.player;
  const box = viewportBox();
  const portrait = box.height > box.width;
  const native = Boolean(document.fullscreenElement || document.webkitFullscreenElement || video.webkitDisplayingFullscreen);
  const force = player.classList.contains("is-fullscreen") && isPhone() && portrait && !native;
  player.classList.toggle("force-landscape", force);
  if (force) {
    player.style.width = `${box.height}px`;
    player.style.height = `${box.width}px`;
    player.style.minHeight = "0px";
    player.style.minWidth = "0px";
    player.style.top = `${box.top}px`;
    player.style.left = `${box.left + box.width}px`;
    player.style.right = "auto";
    player.style.bottom = "auto";
    player.style.transform = "rotate(90deg)";
    player.style.transformOrigin = "top left";
  } else if (player.classList.contains("is-fullscreen")) {
    player.style.width = `${box.width}px`;
    player.style.height = `${box.height}px`;
    player.style.minHeight = "0px";
    player.style.minWidth = "0px";
    player.style.top = `${box.top}px`;
    player.style.left = `${box.left}px`;
    player.style.right = "auto";
    player.style.bottom = "auto";
    player.style.transform = "";
    player.style.transformOrigin = "";
  } else {
    player.style.width = "";
    player.style.height = "";
    player.style.minHeight = "";
    player.style.minWidth = "";
    player.style.top = "";
    player.style.left = "";
    player.style.right = "";
    player.style.bottom = "";
    player.style.transform = "";
    player.style.transformOrigin = "";
  }
}

function formatTime(seconds) {
  const total = Math.max(0, Math.floor(seconds || 0));
  const hours = Math.floor(total / 3600);
  const mins = Math.floor((total % 3600) / 60);
  const secs = String(total % 60).padStart(2, "0");
  if (hours) return `${hours}:${String(mins).padStart(2, "0")}:${secs}`;
  return `${String(mins).padStart(2, "0")}:${secs}`;
}

function revealChrome() {
  screens.player.classList.remove("chrome-hidden");
  clearTimeout(chromeTimer);
  chromeTimer = setTimeout(() => {
    const focused = document.activeElement;
    const keyboardFocus = focused && screens.player.querySelector(".video-shell").contains(focused) && focused.matches(":focus-visible");
    if (!video.paused && !video.ended && screens.player.classList.contains("watching") && !screens.player.classList.contains("chat-open")
        && !menusOpen() && !seeking && !keyboardFocus) {
      screens.player.classList.add("chrome-hidden");
    }
  }, 2800);
}

function paintSeek(seek, ratio) {
  const pct = Math.max(0, Math.min(100, ratio * 100));
  seek.style.background = `linear-gradient(to right, #E63946 ${pct}%, rgba(255, 255, 255, 0.28) ${pct}%)`;
}

function paintVolume() {
  const mute = document.getElementById("mute-toggle");
  const volume = document.getElementById("volume");
  if (!mute || !volume) return;
  const silent = video.muted || video.volume === 0;
  mute.classList.toggle("is-muted", silent);
  mute.setAttribute("aria-label", silent ? "Unmute" : "Mute");
  volume.value = String(silent ? 0 : video.volume);
  paintSeek(volume, Number(volume.value));
}

function syncPlaybackAccess() {
  syncFilmReactBar();
  const playing = !video.paused && !video.ended;
  // A viewer may still need a local gesture to follow an already playing room.
  const locked = !canInRoom("playback") && !localBehind && (playing || !remotePlayback || remotePlayback.paused);
  for (const id of ["play-toggle", "center-play", "mini-play"]) {
    const control = document.getElementById(id);
    if (control && control.disabled !== locked) control.disabled = locked;
  }
  const seek = document.getElementById("seek");
  if (seek) seek.disabled = !canControlPlayback();
  for (const id of ["skip-back", "skip-forward", "next-skip"]) {
    const control = document.getElementById(id);
    if (control) control.disabled = !canControlPlayback();
  }
}

function syncChrome() {
  syncPlaybackAccess();
  const playing = !video.paused && !video.ended;
  const play = document.getElementById("play-toggle");
  if (play) {
    play.classList.toggle("is-playing", playing);
    play.setAttribute("aria-label", playing ? "Pause" : "Play");
  }
  const center = document.getElementById("center-play");
  if (center) {
    center.hidden = false;
    center.classList.toggle("is-playing", playing);
    center.setAttribute("aria-label", playing ? "Pause" : "Play");
  }
  paintVolume();
  const duration = playbackDuration();
  const seek = document.getElementById("seek");
  const ratio = duration ? playbackTime() / duration : 0;
  if (seek && !seeking && duration) seek.value = String(Math.round(ratio * 1000));
  if (seek) paintSeek(seek, Number(seek.value) / 1000);
  const label = document.getElementById("time-label");
  if (label) label.textContent = formatTime(playbackTime());
  const total = document.getElementById("time-duration");
  if (total) total.textContent = formatTime(duration);
  syncLiveEdge();
  paintPlace();
  paintSubtitle();
  paintStatus();
  if (window.WatchRoomUI) WatchRoomUI.renderPlayback();
  renderHostViews();
}

let activityItems = [];

function activityLabel(item) {
  const title = item.title || "Media";
  const percent = Number.isFinite(Number(item.progress)) ? ` · ${Math.round(Number(item.progress))}%` : "";
  if (item.kind === "download") {
    const labels = {
      queued: "Waiting to download",
      validating: "Checking download",
      downloading: "Downloading",
      verifying: "Preparing download",
    };
    return `${labels[item.status] || "Downloading"} ${title}${percent}`;
  }
  const who = item.by ? `${item.by} is ` : "";
  const labels = {
    uploading: "uploading",
    queued: "waiting to prepare",
    processing: "preparing",
  };
  const action = labels[item.status] || "preparing";
  const roomName = item.roomName ? ` in ${item.roomName}` : "";
  return `${who}${action} ${title}${roomName}${percent}`;
}

function renderActivity(items) {
  activityItems = Array.isArray(items) ? items.slice(0, 4) : [];
  window.watchActivity = activityItems;
  const box = document.getElementById("watch-activity");
  if (!box) return;
  const visible = Boolean(session) && screenName !== "login" && screenName !== "setup" && activityItems.length;
  box.hidden = !visible;
  box.replaceChildren(...activityItems.map((item) => {
    const row = document.createElement("div");
    row.className = "watch-activity-item";
    const text = document.createElement("span");
    text.textContent = activityLabel(item);
    row.appendChild(text);
    if (["uploading", "downloading", "processing", "verifying"].includes(item.status)) {
      const bar = document.createElement("progress");
      bar.max = 100;
      bar.value = Math.max(0, Math.min(100, Number(item.progress) || 0));
      bar.setAttribute("aria-label", activityLabel(item));
      row.appendChild(bar);
    }
    return row;
  }));
  if (screenName === "home" && typeof renderRooms === "function") renderRooms(rooms);
}

function renderHostViews() {
  const box = document.getElementById("host-views");
  if (!box) return;
  const show = Boolean(isRoomHost() && room && room.source && !playerDismissed);
  box.hidden = !show;
  if (!show) {
    box.replaceChildren();
    return;
  }
  const views = Array.isArray(room.views) ? room.views : [];
  const roomTime = expectedPosition();
  box.replaceChildren(...views.map((view) => {
    const chip = document.createElement("div");
    chip.className = "host-view";
    const name = document.createElement("strong");
    name.textContent = view.userId === session.userId ? "You" : (view.name || "Viewer");
    const time = document.createElement("span");
    const position = shownViewPosition(view);
    const known = typeof position === "number";
    time.textContent = known ? formatTime(position) : "--:--";
    const age = typeof view.receivedAt === "number" ? (performance.now() - view.receivedAt) / 1000 : 0;
    if (view.userId !== session.userId && age > 8) chip.classList.add("is-stale");
    else if (known && Math.abs(position - roomTime) > 3) chip.classList.add("is-behind");
    chip.append(name, time);
    return chip;
  }));
}

function shownViewPosition(view) {
  if (view.userId === session.userId) return playbackTime();
  if (typeof view.position !== "number") return null;
  if (view.paused || typeof view.receivedAt !== "number") return view.position;
  const age = Math.max(0, (performance.now() - view.receivedAt) / 1000);
  return age > 8 ? view.position : view.position + age;
}

function rememberViews(views) {
  const previous = new Map((room.views || []).map((view) => [view.userId, view]));
  const receivedAt = performance.now();
  room.views = (views || []).map((view) => {
    const old = previous.get(view.userId);
    const same = old && old.at === view.at && old.position === view.position && old.paused === view.paused;
    return { ...view, receivedAt: same && typeof old.receivedAt === "number" ? old.receivedAt : receivedAt };
  });
}

function reportViewerProgress() {
  if (!room || !room.source || playerDismissed || !session) return;
  sendSocket({
    type: "progress",
    roomId: room.id,
    position: playbackTime(),
    paused: video.paused,
  });
  if (window.WatchApp && WatchApp.setWatching) {
    WatchApp.setWatching(!playerDismissed && !video.paused && !video.ended);
  }
}

function connectSocket() {
  if (socket) socket.close();
  const protocol = location.protocol === "https:" ? "wss" : "ws";
  const resume = playbackSessionId ? `&session=${encodeURIComponent(playbackSessionId)}` : "";
  const connection = new WebSocket(`${protocol}://${location.host}/ws?token=${encodeURIComponent(session.token)}${resume}`);
  socket = connection;
  connection.addEventListener("message", async (event) => {
    if (socket !== connection) return;
    const data = JSON.parse(event.data);
    if (data.type === "hello") {
      playbackSessionId = data.sessionId || "";
      playbackConnectionId = data.connectionId || "";
      browseRoomsLoaded = true;
      renderPeople(data.people || []);
      renderRooms(data.rooms || []);
      if (data.friends) renderFriends(data.friends);
      loadAdminSeen().catch(() => {});
      renderActivity(data.activity || []);
      if (data.room) {
        if (room && room.id === data.room.id && playbackTime() > 1) {
          rememberLocalPlace();
          holdIfBehind();
        }
        await enterRoom(data.room, { reconnect: true });
      } else if (room) {
        releaseCurrentRoom(false);
        show("home");
      }
    }
    if (data.type === "presence" || data.type === "voice") {
      renderPeople(data.people || []);
      loadFriends().catch(() => {});
      loadAdminSeen().catch(() => {});
      reconcileAccountRoom(data.people || []);
    }
    if (data.type === "friends") {
      const before = (friendsState.incoming || []).length;
      renderFriends(data);
      if ((data.incoming || []).length > before) showToast("New friend request", false);
    }
    if (data.type === "rooms") renderRooms(data.rooms || []);
    if (data.type === "activity") renderActivity(data.items || []);
    if (data.type === "library-changed" && window.WatchLibrary) WatchLibrary.libraryChanged();
    if (data.type === "subtitle-added" && window.WatchLinkSubtitles) WatchLinkSubtitles.received(data);
    if (data.type === "room" && room && data.room && data.room.id === room.id) await enterRoom(data.room);
    if (data.type === "downloaded-media" && room && data.roomId === room.id) {
      window.dispatchEvent(new CustomEvent("watch-downloaded-media"));
    }
    if (data.type === "upload" && room && data.roomId === room.id) {
      room.upload = data.upload;
      renderUploadStatus(data.upload);
    }
    if (data.type === "room-closed") {
      if (data.roomId) departedRooms.add(data.roomId);
      if (room && data.roomId === room.id) {
        releaseCurrentRoom();
        showToast(data.reason === "access" ? "You no longer have access to this room" : "This room was closed", false);
        show("home");
      }
    }
    if (data.type === "views" && room && data.roomId === room.id) {
      rememberViews(data.views);
      renderHostViews();
    }
    if (data.type === "playback" && room && data.roomId === room.id) {
      const playback = data.playback;
      if (!playback) return;
      if (typeof playback.sourceVersion === "number" && typeof room.sourceVersion === "number"
          && playback.sourceVersion !== room.sourceVersion) return;
      if (olderPlayback(playback)) return;
      if (isOwnPlayback(playback) && typeof playback.clientSeq === "number"
          && playback.clientSeq < playbackClientSeq) {
        // A newer local action is still waiting for the server.
        remotePlayback = { ...remotePlayback, version: playback.version };
        return;
      }
      rememberPlayback(playback);
      syncPlaybackAccess();
      if (isOwnPlayback(playback)) {
        const mismatch = Boolean(playback.paused) !== Boolean(video.paused)
          || Math.abs(playbackTime() - expectedPosition()) > 1.5;
        if (mismatch && !switchingQuality && !seeking) await applyRemotePlayback(true);
      } else {
        await applyRemotePlayback();
      }
    }
    if (data.type === "chat" && room && (!data.roomId || data.roomId === room.id)) addChat(data.message, true);
    if (data.type === "reaction" && room && data.roomId === room.id) applyReaction(data.messageId, data.reactions || {});
    if (data.type === "burst" && room && data.roomId === room.id) showFilmReact(data.emoji);
    if (data.type === "permission-denied" && room && data.roomId === room.id) {
      if (data.action === "voice") stopVoice(false);
      if (data.action === "playback") await applyRemotePlayback(true);
      showToast("The host has restricted this action.", !screens.player.hidden);
    }
    if (data.type === "signal" && room && (!data.roomId || data.roomId === room.id) && canInRoom("voice")) {
      await onSignal(data.from, data.data);
    }
    if (data.type === "voice" && data.joined && voiceStream && data.userId !== session.userId && room && data.roomId === room.id) {
      await callPeer(data.userId);
    }
    if (data.type === "voice" && !data.joined && room && data.roomId === room.id) closePeer(data.userId);
  });
  connection.addEventListener("close", () => {
    if (socket !== connection) return;
    if (!session || reconnectTimer) return;
    reconnectTimer = setTimeout(() => {
      reconnectTimer = null;
      if (session) connectSocket();
    }, 1200);
  });
}

function sendSocket(payload) {
  if (socket && socket.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify(payload));
    return true;
  }
  if (session && !(socket && socket.readyState === WebSocket.CONNECTING)) connectSocket();
  return false;
}

async function startVoice() {
  if (!canInRoom("voice")) return;
  if (!room) {
    showToast("Join a room before starting voice", true);
    return;
  }
  const generation = ++voiceGeneration;
  const roomId = room.id;
  await loadIceServers();
  const stream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
  if (generation !== voiceGeneration || !room || room.id !== roomId || !canInRoom("voice")) {
    stream.getTracks().forEach((track) => track.stop());
    return;
  }
  voiceStream = stream;
  voiceMuted = false;
  document.getElementById("voice-box").hidden = false;
  document.getElementById("voice-status").textContent = "Voice connected";
  document.getElementById("voice-toggle").textContent = "Leave voice";
  if (window.WatchRoomUI) WatchRoomUI.renderVoice();
  document.getElementById("fs-voice").classList.add("active");
  document.getElementById("fs-voice").setAttribute("aria-label", "Leave voice");
  sendSocket({ type: "voice", roomId, joined: true });
}

function stopVoice(notify = true) {
  voiceGeneration += 1;
  if (voiceStream) voiceStream.getTracks().forEach((track) => track.stop());
  voiceStream = null;
  [...peers.keys()].forEach(closePeer);
  const remoteAudio = document.getElementById("remote-audio");
  if (remoteAudio) {
    remoteAudio.pause();
    remoteAudio.srcObject = null;
  }
  document.getElementById("voice-box").hidden = true;
  document.getElementById("voice-toggle").textContent = "Join voice";
  if (window.WatchRoomUI) WatchRoomUI.renderVoice();
  document.getElementById("fs-voice").classList.remove("active");
  document.getElementById("fs-voice").setAttribute("aria-label", "Voice");
  if (notify !== false && room) sendSocket({ type: "voice", roomId: room.id, joined: false });
}

let iceServers = [{ urls: "stun:watch.amintvk.ir:3478" }];

async function loadIceServers() {
  try {
    const data = await social("/ice");
    if (Array.isArray(data.iceServers) && data.iceServers.length) iceServers = data.iceServers;
  } catch {
    iceServers = [{ urls: "stun:watch.amintvk.ir:3478" }];
  }
}

function peerConnection(userId) {
  if (peers.has(userId)) return peers.get(userId);
  const roomId = room.id;
  // Voice stays on this server when international routes are down.
  const pc = new RTCPeerConnection({ iceServers });
  voiceStream.getTracks().forEach((track) => pc.addTrack(track, voiceStream));
  pc.onicecandidate = (event) => {
    if (event.candidate) sendSocket({ type: "signal", roomId, to: userId, data: { candidate: event.candidate } });
  };
  pc.ontrack = (event) => {
    document.getElementById("remote-audio").srcObject = event.streams[0];
  };
  peers.set(userId, pc);
  return pc;
}

async function callPeer(userId) {
  const roomId = room.id;
  const pc = peerConnection(userId);
  const offer = await pc.createOffer();
  await pc.setLocalDescription(offer);
  sendSocket({ type: "signal", roomId, to: userId, data: { sdp: pc.localDescription } });
}

async function onSignal(from, data) {
  if (!voiceStream || !data) return;
  const roomId = room.id;
  const pc = peerConnection(from);
  if (data.sdp) {
    await pc.setRemoteDescription(data.sdp);
    if (data.sdp.type === "offer") {
      const answer = await pc.createAnswer();
      await pc.setLocalDescription(answer);
      sendSocket({ type: "signal", roomId, to: from, data: { sdp: pc.localDescription } });
    }
  } else if (data.candidate) {
    try { await pc.addIceCandidate(data.candidate); } catch { /* late candidate */ }
  }
}

function closePeer(userId) {
  const pc = peers.get(userId);
  if (pc) pc.close();
  peers.delete(userId);
}

function fileToJpeg(file) {
  return new Promise((resolve, reject) => {
    const image = new Image();
    const url = URL.createObjectURL(file);
    image.onload = () => {
      const canvas = document.createElement("canvas");
      const size = 256;
      canvas.width = size;
      canvas.height = size;
      const ctx = canvas.getContext("2d");
      const side = Math.min(image.width, image.height);
      ctx.drawImage(image, (image.width - side) / 2, (image.height - side) / 2, side, side, 0, 0, size, size);
      URL.revokeObjectURL(url);
      resolve(canvas.toDataURL("image/jpeg", 0.86));
    };
    image.onerror = reject;
    image.src = url;
  });
}

function logout(showLogin = true) {
  releaseCurrentRoom(false);
  stopPolling();
  playbackSessionId = "";
  playbackConnectionId = "";
  if (reconnectTimer) clearTimeout(reconnectTimer);
  reconnectTimer = null;
  saveSession(null);
  if (socket) socket.close();
  socket = null;
  profile = null;
  currentItem = null;
  room = null;
  resetBrowseState();
  if (window.WatchLibrary) WatchLibrary.reset();
  if (showLogin) {
    const shared = sharedRoomId();
    if (shared) showGuestGate(shared);
    else show("login");
  }
}

document.getElementById("tab-login").addEventListener("click", () => {
  registerMode = false;
  document.getElementById("tab-login").classList.add("active");
  document.getElementById("tab-register").classList.remove("active");
  document.getElementById("register-fields").hidden = true;
  document.getElementById("auth-submit").textContent = "Sign In";
  document.querySelector("#login h1").textContent = "Sign In";
  document.getElementById("auth-lead").textContent = "Use the account for your private watch server.";
});

document.getElementById("tab-register").addEventListener("click", () => {
  registerMode = true;
  document.getElementById("tab-register").classList.add("active");
  document.getElementById("tab-login").classList.remove("active");
  document.getElementById("register-fields").hidden = false;
  document.getElementById("auth-submit").textContent = "Create Account";
  document.querySelector("#login h1").textContent = "Create an account";
  document.getElementById("auth-lead").textContent = "Create a profile and join the server.";
});

document.getElementById("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const errorBox = document.getElementById("login-error");
  errorBox.hidden = true;
  const username = document.getElementById("username").value.trim();
  const password = document.getElementById("password").value;
  try {
    if (registerMode) {
      await social("/register", {
        method: "POST",
        body: JSON.stringify({
          username,
          password,
          displayName: document.getElementById("display-name").value.trim(),
          bio: document.getElementById("bio").value.trim(),
        }),
      });
    }
    await login(username, password);
    await enterApp();
  } catch (error) {
    errorBox.hidden = false;
    errorBox.textContent = error.message;
  }
});

document.getElementById("setup-file").addEventListener("change", async (event) => {
  const file = event.target.files && event.target.files[0];
  if (!file) return;
  pendingAvatar = await fileToJpeg(file);
  const img = document.getElementById("setup-avatar");
  img.src = pendingAvatar;
  img.hidden = false;
  document.getElementById("setup-avatar-fallback").hidden = true;
});

document.getElementById("setup-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const errorBox = document.getElementById("setup-error");
  errorBox.hidden = true;
  try {
    profile = await social("/me", {
      method: "PUT",
      body: JSON.stringify({
        displayName: document.getElementById("setup-name").value.trim(),
        bio: document.getElementById("setup-bio").value.trim(),
        emojis: setupEmojis,
      }),
    });
    if (pendingAvatar) {
      profile = await social("/me/avatar", { method: "POST", body: JSON.stringify({ image: pendingAvatar }) });
      pendingAvatar = "";
    }
    await enterApp();
  } catch (error) {
    errorBox.hidden = false;
    errorBox.textContent = error.message;
  }
});

document.getElementById("open-profile").addEventListener("click", () => {
  document.getElementById("profile-username").textContent = profile.username;
  document.getElementById("profile-name").value = profile.displayName;
  document.getElementById("profile-bio").value = profile.bio || "";
  profileEmojis = [...(profile.emojis || [])];
  renderEmojiPicker("profile-emojis", "profile-chosen", (next) => { profileEmojis = next; });
  paintAvatar(
    document.getElementById("profile-avatar"),
    document.getElementById("profile-avatar-fallback"),
    profile.avatar,
    profile.displayName,
  );
  paintProfileHero();
  renderFriends(friendsState);
  document.getElementById("profile-form").hidden = true;
  profileReturn = screenName === "player" ? "player" : "home";
  show("profile");
});

document.getElementById("profile-edit-toggle").addEventListener("click", () => {
  const form = document.getElementById("profile-form");
  form.hidden = !form.hidden;
});

document.getElementById("person-back").addEventListener("click", () => show(personReturn === "player" && !room ? "home" : personReturn));

document.getElementById("friend-add-toggle").addEventListener("click", () => {
  const form = document.getElementById("friend-form");
  form.hidden = !form.hidden;
});

document.getElementById("friend-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const errorBox = document.getElementById("friend-error");
  errorBox.hidden = true;
  try {
    renderFriends(await social("/friends/request", {
      method: "POST",
      body: JSON.stringify({ username: document.getElementById("friend-username").value.trim() }),
    }));
    document.getElementById("friend-form").reset();
    document.getElementById("friend-form").hidden = true;
    showToast("Friend request sent", false);
  } catch (error) {
    errorBox.hidden = false;
    errorBox.textContent = error.message;
  }
});

document.getElementById("profile-back").addEventListener("click", () => show(profileReturn === "player" && !room ? "home" : profileReturn));
document.getElementById("profile-logout").addEventListener("click", () => logout(true));
document.getElementById("tab-me").addEventListener("click", () => document.getElementById("open-profile").click());
document.getElementById("continue").addEventListener("click", () => show("player"));
document.querySelectorAll("[data-jump]").forEach((button) => {
  button.addEventListener("click", () => navigateBrowse(button.dataset.jump));
});

document.getElementById("profile-file").addEventListener("change", async (event) => {
  const file = event.target.files && event.target.files[0];
  if (!file) return;
  pendingAvatar = await fileToJpeg(file);
  const img = document.getElementById("profile-avatar");
  img.src = pendingAvatar;
  img.hidden = false;
  document.getElementById("profile-avatar-fallback").hidden = true;
});

document.getElementById("profile-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const errorBox = document.getElementById("profile-error");
  errorBox.hidden = true;
  try {
    profile = await social("/me", {
      method: "PUT",
      body: JSON.stringify({
        displayName: document.getElementById("profile-name").value.trim(),
        bio: document.getElementById("profile-bio").value.trim(),
        emojis: profileEmojis,
      }),
    });
    if (pendingAvatar) {
      profile = await social("/me/avatar", { method: "POST", body: JSON.stringify({ image: pendingAvatar }) });
      pendingAvatar = "";
    }
    renderProfileChrome();
    paintProfileHero();
    show("profile");
  } catch (error) {
    errorBox.hidden = false;
    errorBox.textContent = error.message;
  }
});

document.getElementById("logout").addEventListener("click", () => logout(true));

document.getElementById("room-create-toggle").addEventListener("click", () => {
  const form = document.getElementById("room-form");
  if (form.hidden) openRoomDialog();
  else closeRoomDialog();
});

document.getElementById("room-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (browseRoomSubmitting) return;
  const errorBox = document.getElementById("room-error");
  errorBox.hidden = true;
  const type = document.getElementById("w-room-media-type").value;
  const selected = type === "library"
    ? libraryItems.find((item) => item.Id === document.getElementById("w-room-library").value)
    : null;
  const file = type === "upload" ? document.getElementById("w-room-upload").files[0] : null;
  const submit = document.getElementById("w-room-submit");
  try {
    if (type === "library" && !selected) throw new Error("Choose a video from your library.");
    if (type === "upload" && !file) throw new Error("Choose a video file to upload.");
    if (file) {
      const extension = file.name.includes(".") ? `.${file.name.split(".").pop().toLowerCase()}` : "";
      if (![".mp4", ".mkv", ".avi", ".mov", ".webm"].includes(extension)) {
        throw new Error("Upload an MP4, MKV, AVI, MOV, or WebM video.");
      }
    }
    const schedule = (type === "library" || type === "link") && document.getElementById("w-create-schedule-on").checked
      ? { startAt: wReadStart(document.getElementById("w-create-start")), repeat: document.getElementById("w-create-repeat").value }
      : null;
    browseRoomSubmitting = true;
    submit.disabled = true;
    submit.textContent = "Creating…";
    const data = await social("/rooms", {
      method: "POST",
      body: JSON.stringify({
        name: document.getElementById("room-name").value.trim(),
        url: type === "link" ? document.getElementById("room-link").value.trim() : "",
        private: document.getElementById("w-create-private-on").checked,
        allowed: document.getElementById("w-create-private-on").checked ? wAllowedNames() : [],
        ...(schedule && type === "link" ? schedule : {}),
      }),
    });
    let next = data.room;
    let mediaError = "";
    if (selected) {
      try {
        const changed = await social(`/rooms/${next.id}/source`, {
          method: "POST",
          body: JSON.stringify({ itemId: selected.Id, title: selected.Name }),
        });
        next = changed.room;
      } catch (error) {
        mediaError = `Room created, but the video could not be added. ${error.message}`;
      }
      if (schedule && !mediaError) {
        try {
          const duration = wItemDuration(selected);
          const scheduled = await social(`/rooms/${next.id}/schedule`, {
            method: "POST",
            body: JSON.stringify({ ...schedule, ...(duration > 0 ? { duration } : {}) }),
          });
          next = scheduled.room;
        } catch (error) {
          mediaError = `Room created, but playback could not be scheduled. ${error.message}`;
        }
      }
    }
    document.getElementById("room-form").reset();
    document.getElementById("room-form").hidden = true;
    browseRoomSubmitting = false;
    closeRoomDialog();
    await enterRoom(next);
    if (mediaError) showToast(mediaError, true);
    if (file) uploadVideo(file);
  } catch (error) {
    errorBox.hidden = false;
    errorBox.textContent = error.message;
  } finally {
    browseRoomSubmitting = false;
    submit.disabled = false;
    submit.textContent = "Create Room";
  }
});

let localUpload = null;
let displayedUpload = null;

function uploadBusy(upload) {
  return Boolean(upload && (
    ["uploading", "queued", "processing"].includes(upload.status)
    || (upload.status === "ready" && upload.complete === false)
  ));
}

function renderUploadStatus(upload) {
  displayedUpload = upload;
  const status = document.getElementById("upload-status");
  const progress = document.getElementById("upload-progress");
  const cancel = document.getElementById("upload-cancel");
  const button = document.getElementById("upload-video");
  status.classList.remove("upload-failed");
  progress.hidden = true;
  cancel.hidden = true;
  button.disabled = !room || !canInRoom("media") || Boolean(localUpload) || uploadBusy(upload);

  if (localUpload && room && localUpload.roomId === room.id) {
    status.textContent = `Uploading ${localUpload.name} · ${localUpload.percent}%`;
    progress.hidden = false;
    progress.value = localUpload.percent;
    cancel.hidden = false;
    return;
  }
  if (!upload || !room) {
    status.textContent = "";
    return;
  }
  const labels = {
    uploading: "Uploading",
    queued: "Waiting to process",
    processing: "Preparing",
  };
  if (labels[upload.status]) {
    const percent = ["uploading", "processing"].includes(upload.status) ? ` · ${upload.progress || 0}%` : "";
    status.textContent = `${labels[upload.status]} ${upload.title}${percent}`;
    progress.hidden = false;
    progress.value = upload.progress || 0;
  } else if (upload.status === "ready") {
    status.textContent = upload.complete === false
      ? `${upload.title} is available · processing ${upload.progress || 0}%`
      : `${upload.title} is ready`;
    if (upload.complete === false) {
      progress.hidden = false;
      progress.value = upload.progress || 0;
    }
  } else if (upload.status === "failed") {
    status.textContent = upload.error || "Could not upload this video.";
    status.classList.add("upload-failed");
  } else if (upload.status === "cancelled") {
    status.textContent = "Upload cancelled";
  } else {
    status.textContent = "";
  }
  const canCancel = session && canInRoom("media") && (upload.uploadedBy === session.userId || isRoomHost());
  cancel.hidden = !(uploadBusy(upload) && canCancel);
  if (window.WatchRoomUI) WatchRoomUI.renderPlayback();
}

function abortLocalUpload() {
  if (!localUpload) return;
  const request = localUpload.xhr;
  localUpload = null;
  request.abort();
  renderUploadStatus(null);
}

async function uploadVideo(file) {
  if (!room || !file || localUpload || !canInRoom("media")) return;
  const roomId = room.id;
  const extension = file.name.includes(".") ? `.${file.name.split(".").pop().toLowerCase()}` : "";
  const fail = (message) => {
    renderUploadStatus(null);
    const status = document.getElementById("upload-status");
    status.textContent = message;
    status.classList.add("upload-failed");
  };
  if (![".mp4", ".mkv", ".avi", ".mov", ".webm"].includes(extension)) {
    fail("Upload an MP4, MKV, AVI, MOV, or WebM video.");
    return;
  }
  if (!file.size) {
    fail("The video file is empty.");
    return;
  }
  try {
    const info = await social(`/rooms/${roomId}/upload`);
    if (!room || room.id !== roomId) return;
    if (file.size > info.maxBytes) {
      fail(`The video exceeds the upload limit of ${Math.round(info.maxBytes / (1024 * 1024))} MB.`);
      return;
    }
    if (uploadBusy(info.upload)) {
      renderUploadStatus(info.upload);
      return;
    }
  } catch (error) {
    if (room && room.id === roomId) fail(error.message);
    return;
  }
  if (!room || room.id !== roomId || localUpload) return;

  const xhr = new XMLHttpRequest();
  const transfer = { xhr, roomId, name: file.name, percent: 0 };
  localUpload = transfer;
  xhr.open("POST", `${SOCIAL}/rooms/${encodeURIComponent(roomId)}/upload?filename=${encodeURIComponent(file.name)}`);
  xhr.setRequestHeader("Authorization", authHeader(session.token));
  xhr.setRequestHeader("Content-Type", "application/octet-stream");
  xhr.upload.addEventListener("progress", (event) => {
    if (localUpload !== transfer || !event.lengthComputable) return;
    transfer.percent = Math.min(100, Math.round((event.loaded / event.total) * 100));
    renderUploadStatus(displayedUpload);
  });
  xhr.addEventListener("load", () => {
    if (localUpload !== transfer) return;
    localUpload = null;
    let data = {};
    try { data = JSON.parse(xhr.responseText || "{}"); } catch { /* Show a general error below. */ }
    if (!room || room.id !== roomId) return;
    if (xhr.status >= 200 && xhr.status < 300 && data.upload) {
      const current = room.upload;
      if (current && current.uploadId === data.upload.uploadId) renderUploadStatus(current);
      else {
        room.upload = data.upload;
        renderUploadStatus(data.upload);
      }
    } else if (xhr.status === 413) {
      fail("The video exceeds the upload limit.");
    } else {
      fail(data.error || "Could not upload this video.");
    }
  });
  xhr.addEventListener("error", () => {
    if (localUpload !== transfer) return;
    localUpload = null;
    if (room && room.id === roomId) fail("The upload was interrupted. Try again.");
  });
  xhr.addEventListener("abort", () => {
    if (localUpload !== transfer) return;
    localUpload = null;
    renderUploadStatus(null);
  });
  renderUploadStatus(null);
  xhr.send(file);
}

document.getElementById("upload-video").addEventListener("click", () => {
  if (room) document.getElementById("upload-file").click();
});
document.getElementById("upload-file").addEventListener("change", (event) => {
  const file = event.target.files && event.target.files[0];
  event.target.value = "";
  if (file) uploadVideo(file);
});
document.getElementById("upload-cancel").addEventListener("click", async () => {
  if (!room) return;
  const roomId = room.id;
  if (localUpload) {
    abortLocalUpload();
    renderUploadStatus({ status: "cancelled" });
    return;
  }
  try {
    await social(`/rooms/${roomId}/upload/cancel`, { method: "POST" });
  } catch (error) {
    showToast(error.message, true);
  }
});

video.addEventListener("error", () => {
  if (!room || !room.source) return;
  if (isUploadedSource() && video.getAttribute("src") && activeQuality === "original") recoverUploadedPlayback("media");
  else if (video.error) {
    rememberLocalPlace();
    holdIfBehind();
    switchingQuality = false;
    pendingSeek = null;
    if (activeQuality === "original" && !originalBroken && linkPlayback !== "hls" && (room.source.kind === "link" || (isUploadedSource() && room.source.playback !== "hls"))) {
      fallbackFromOriginal();
    } else {
      scheduleStreamRetry();
    }
  }
});

let streamRetries = 0;
let streamRetryTimer = null;
function scheduleStreamRetry() {
  if (streamRetryTimer || !room || !room.source || playerDismissed) return;
  streamRetries += 1;
  const generation = playerGeneration;
  const wait = Math.min(8000, 1000 * streamRetries);
  streamRetryTimer = setTimeout(() => {
    streamRetryTimer = null;
    if (!room || !room.source || generation !== playerGeneration || playerDismissed) return;
    const paused = remotePlayback ? Boolean(remotePlayback.paused) : video.paused;
    rememberLocalPlace();
    playCurrent(activeQuality, roomFollowPosition(), paused);
  }, wait);
}
video.addEventListener("playing", () => {
  if (isUploadedSource()) uploadRecoveryAttempts = 0;
  streamRetries = 0;
  resumeNeeded = false;
  syncResumePrompt();
  checkOriginalPicture();
});

// Keep following the room when the local player fell behind or stopped:
// a phone that slept, a tab that lost focus, or a stream that stalled.
let stuckTime = -1;
let stuckBuffer = -1;
let stuckSince = 0;
function recoverStuckPicture() {
  if (seeking || video.ended || linkPlayback === "hls") return false;
  if (!linkPlayback && !(isUploadedSource() && activeQuality !== "original")) return false;
  const wantsPlay = remotePlayback ? !remotePlayback.paused : !video.paused;
  const now = performance.now();
  const time = playbackTime();
  const ahead = bufferedAhead();
  const loading = video.seeking || video.readyState < 3;
  if ((!wantsPlay && !video.seeking) || time !== stuckTime || ahead > stuckBuffer + 0.1 || !loading) {
    stuckTime = time;
    stuckBuffer = ahead;
    stuckSince = now;
    return false;
  }
  // A transcode may legitimately spend its whole start window opening.
  const limit = switchingQuality && transcodedLink() ? 60000 : 12000;
  if (now - stuckSince < limit) return false;
  stuckSince = now;
  if (activeQuality === "original" && !originalBroken && streamRetries >= 1) fallbackFromOriginal();
  else scheduleStreamRetry();
  return true;
}

setInterval(() => {
  if (!room || !room.source || !remotePlayback || playerDismissed || document.hidden) return;
  if (recoverStuckPicture()) return;
  if (switchingQuality || seeking || applyingRemote) return;
  if (!(isUploadedSource() && activeQuality === "original") && (video.error || (video.ended && earlyTranscodeEnd()))) {
    if (!remotePlayback.paused) scheduleStreamRetry();
    return;
  }
  if (holdLocal) {
    video.playbackRate = 1;
    if (remotePlayback.paused && !video.paused) video.pause();
    else if (!remotePlayback.paused && video.paused && !resumeNeeded) requestPlay();
    paintPlace();
    return;
  }
  if (remotePlayback.paused) {
    video.playbackRate = 1;
    if (!video.paused && canInRoom("playback") === false) video.pause();
    return;
  }
  if (video.ended) {
    video.playbackRate = 1;
    if (earlyTranscodeEnd()) scheduleStreamRetry();
    return;
  }
  holdIfBehind();
  if (holdLocal) {
    video.playbackRate = 1;
    if (video.paused && !resumeNeeded) requestPlay();
    paintPlace();
    return;
  }
  if (video.paused) {
    if (!resumeNeeded) applyRemotePlayback(true);
    return;
  }
  const drift = expectedPosition() - playbackTime();
  if (transcodedLink() && drift > 2 && drift < 12) {
    video.playbackRate = 1.08;
    return;
  }
  video.playbackRate = 1;
  // One catch-up reload only after the current transcode has had time to play.
  if (transcodedLink() && drift > 8 && !video.error && performance.now() - qualityLoadedAt > 45000) {
    playCurrent(activeQuality, expectedPosition(), false);
    return;
  }
  if (Math.abs(drift) > 3) applyRemotePlayback(true);
  reportViewerProgress();
  renderHostViews();
}, 4000);

setInterval(() => {
  reportViewerProgress();
  renderHostViews();
}, 1000);

["play", "pause", "seeked"].forEach((name) => {
  video.addEventListener(name, reportViewerProgress);
});

document.addEventListener("visibilitychange", () => {
  if (!document.hidden && room && room.source && remotePlayback) applyRemotePlayback(true);
});

document.getElementById("save-link").addEventListener("click", async () => {
  const status = document.getElementById("save-link-status");
  const url = document.getElementById("source-link").value.trim();
  if (!room || !url || !session) return;
  status.hidden = false;
  status.textContent = "Saving on the server…";
  try {
    const response = await fetch("/downloader/api/downloads", {
      method: "POST",
      headers: { Authorization: `Bearer ${session.token}`, "Content-Type": "application/json" },
      body: JSON.stringify({ url }),
    });
    const data = await response.json().catch(() => null);
    if (!response.ok || !data || !(data.id || data.media_id)) {
      const detail = data && data.error;
      throw new Error((typeof detail === "string" ? detail : detail && detail.message)
        || (data ? "Could not save that link." : "The server downloader is not reachable."));
    }
    status.textContent = "Saving on the server. Playback can switch to this copy when it is ready.";
    pollSavedLink(data.id || data.media_id || "");
  } catch (error) {
    status.textContent = error.message;
  }
});

async function pollSavedLink(jobId) {
  const status = document.getElementById("save-link-status");
  const roomId = room && room.id;
  for (let i = 0; i < 1800 && room && room.id === roomId; i += 1) {
    await new Promise((resolve) => setTimeout(resolve, 4000));
    try {
      const response = await fetch(`/downloader/api/progress?room=${encodeURIComponent(roomId)}`, {
        headers: { Authorization: `Bearer ${session.token}` },
      });
      const data = await response.json();
      const items = Array.isArray(data.items) ? data.items : [];
      const job = items.find((item) => item.id === jobId || item.media_id === jobId);
      if (!job) continue;
      const pct = Number.isFinite(Number(job.progress_percent))
        ? Math.min(100, Math.round(Number(job.progress_percent)))
        : 0;
      if (job.status === "failed") {
        status.textContent = "Could not save that link on the server.";
        return;
      }
      if (job.status === "completed" && job.media_id) {
        if (canInRoom("media")) {
          const saved = await social(`/rooms/${encodeURIComponent(roomId)}/downloaded/${encodeURIComponent(job.media_id)}/select`, {
            method: "POST",
            body: "{}",
          });
          if (saved.room) await enterRoom(saved.room);
          status.textContent = "Saved on the server and playing from this copy.";
        } else {
          status.textContent = "Saved on the server. The host can play this copy from In this room.";
        }
        return;
      }
      status.textContent = `Saving on the server · ${pct}%`;
    } catch (error) {
      status.textContent = error.message || "Could not check the save progress.";
      return;
    }
  }
}

document.getElementById("source-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const errorBox = document.getElementById("source-error");
  errorBox.hidden = true;
  if (!room) return;
  const url = document.getElementById("source-link").value.trim();
  window.dispatchEvent(new CustomEvent("watch-direct-link", { detail: { phase: "processing", url, room: room.id } }));
  try {
    const data = await requestRoomSource(room.id, { url });
    await enterRoom(data.room);
    if (window.WatchRoomUI) WatchRoomUI.closeDialog();
    window.dispatchEvent(new CustomEvent("watch-direct-link", { detail: { phase: "loading", url, room: data.room && data.room.id } }));
  } catch (error) {
    errorBox.hidden = false;
    errorBox.textContent = error.message;
    window.dispatchEvent(new CustomEvent("watch-direct-link", { detail: { phase: "failed", url, error: error.message } }));
  }
});

document.getElementById("back").addEventListener("click", async () => {
  if (screens.player.classList.contains("is-fullscreen")) await setFullscreen(false);
  show("home");
});

document.getElementById("leave-room").addEventListener("click", async () => {
  if (screens.player.classList.contains("is-fullscreen")) await setFullscreen(false);
  await leaveCurrentRoom();
});

document.getElementById("quality").addEventListener("change", async (event) => {
  if (!currentItem && !linkPlayback && !isUploadedSource()) return;
  document.getElementById("player-status").textContent = "Changing quality";
  await applyQuality(event.target.value, true);
});

document.getElementById("chat-toggle").addEventListener("click", () => {
  setChatOpen(document.getElementById("chat").hidden);
});

document.getElementById("fs-chat").addEventListener("click", () => {
  setChatOpen(document.getElementById("chat").hidden);
});

document.getElementById("fs-voice").addEventListener("click", () => {
  document.getElementById("voice-toggle").click();
});

function closePlayerMenus() {
  document.getElementById("quality-menu").hidden = true;
  document.getElementById("subs-menu").hidden = true;
  document.getElementById("settings-menu").hidden = true;
  document.getElementById("wr-settings")?.setAttribute("aria-expanded", "false");
}

function toggleQualityMenu() {
  const menu = document.getElementById("quality-menu");
  const open = menu.hidden;
  closePlayerMenus();
  menu.hidden = !open;
  revealChrome();
}

function toggleSubtitleMenu() {
  const menu = document.getElementById("subs-menu");
  const open = menu.hidden;
  closePlayerMenus();
  menu.hidden = !open;
  revealChrome();
}

document.getElementById("quality-toggle").addEventListener("click", toggleQualityMenu);
document.getElementById("subs-toggle").addEventListener("click", toggleSubtitleMenu);
document.getElementById("fs-subs").addEventListener("click", toggleSubtitleMenu);
document.getElementById("fs-settings").addEventListener("click", () => {
  const menu = document.getElementById("settings-menu");
  const open = menu.hidden;
  closePlayerMenus();
  menu.hidden = !open;
  revealChrome();
});
document.getElementById("settings-menu").addEventListener("click", (event) => {
  const action = event.target.closest("button")?.dataset.playerAction;
  if (!action) return;
  closePlayerMenus();
  if (action === "close") return;
  if (action === "quality") toggleQualityMenu();
  if (action === "subs") toggleSubtitleMenu();
  const fullscreen = screens.player.classList.contains("is-fullscreen") || Boolean(document.fullscreenElement);
  if (action === "chat") {
    if (fullscreen) setChatOpen(document.getElementById("chat").hidden);
    else {
      setChatOpen(true);
      window.WatchRoomUI?.openSocial?.("chat");
    }
  }
  if (action === "voice") {
    if (fullscreen) document.getElementById("voice-toggle").click();
    else window.WatchRoomUI?.openSocial?.("voice");
  }
});
document.getElementById("next-skip").addEventListener("click", () => skipBy(10));
document.getElementById("mute-toggle").addEventListener("click", () => {
  if (video.muted || video.volume === 0) {
    video.muted = false;
    if (video.volume === 0) video.volume = 1;
  } else {
    video.muted = true;
  }
  paintVolume();
  revealChrome();
});
document.getElementById("volume").addEventListener("input", (event) => {
  video.volume = Number(event.target.value);
  video.muted = video.volume === 0;
  paintVolume();
  revealChrome();
});
document.querySelector(".volume-wrap").addEventListener("click", (event) => {
  if (event.target.closest("#mute-toggle") && window.matchMedia("(pointer: coarse)").matches) {
    event.currentTarget.classList.toggle("open");
  }
});
document.getElementById("chat-close").addEventListener("click", () => setChatOpen(false));

document.getElementById("chat-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (!canInRoom("chat")) return;
  const input = document.getElementById("chat-text");
  const text = input.value.trim();
  if (!text) return;
  if (!room) {
    showToast("Join a room to chat", !screens.player.hidden);
    return;
  }
  const payload = { type: "chat", roomId: room.id, text };
  if (replyTarget) payload.replyTo = String(replyTarget.id);
  if (!sendSocket(payload)) {
    showToast("Chat is reconnecting. Try again.", !screens.player.hidden);
    return;
  }
  input.value = "";
  clearReply();
});

let replyTarget = null;

function startReply(message) {
  if (!canInRoom("chat") || !message) return;
  if (document.getElementById("chat").hidden) setChatOpen(true);
  replyTarget = message;
  const bar = document.getElementById("chat-reply");
  document.getElementById("chat-reply-text").textContent = `${message.name}: ${message.text}`;
  bar.hidden = false;
  const input = document.getElementById("chat-text");
  input.focus();
  syncChatKeyboard();
}

function clearReply() {
  replyTarget = null;
  const bar = document.getElementById("chat-reply");
  if (bar) bar.hidden = true;
}

document.getElementById("chat-reply-cancel").addEventListener("click", clearReply);
document.addEventListener("pointerdown", (event) => {
  if (chatMenu && !chatMenu.contains(event.target)) closeChatMenu();
});
chatLog.addEventListener("scroll", closeChatMenu);

document.getElementById("voice-toggle").addEventListener("click", async () => {
  try {
    if (voiceStream) stopVoice();
    else await startVoice();
  } catch {
    showToast("Microphone permission was denied", true);
  }
});

document.getElementById("voice-mute").addEventListener("click", () => {
  if (!voiceStream) return;
  voiceMuted = !voiceMuted;
  voiceStream.getAudioTracks().forEach((track) => {
    track.enabled = !voiceMuted;
  });
  document.getElementById("voice-mute").textContent = voiceMuted ? "Unmute" : "Mute";
  document.getElementById("voice-status").textContent = voiceMuted ? "Microphone muted" : "Voice connected";
  if (window.WatchRoomUI) WatchRoomUI.renderVoice();
});

document.getElementById("fullscreen").addEventListener("click", () => {
  setFullscreen(!screens.player.classList.contains("is-fullscreen"));
});

async function togglePlay() {
  if (!room || !room.source || playerDismissed) return;
  if (!isRoomHost() && localBehind) {
    try {
      if (video.paused) await video.play();
      else video.pause();
    } catch {
      revealChrome();
    }
    revealChrome();
    return;
  }
  if (!canInRoom("playback")) return applyRemotePlayback(true);
  if (switchingQuality) {
    const paused = remotePlayback ? !remotePlayback.paused : false;
    sendPlayback(expectedPosition(), paused);
    revealChrome();
    return;
  }
  const generation = playerGeneration;
  const shouldPlay = video.paused;
  try {
    if (shouldPlay) await video.play();
    else video.pause();
  } catch {
    revealChrome();
    return;
  }
  if (!room || generation !== playerGeneration) return;
  // Publish user controls even if a remote update recently suppressed media events.
  if (applyingRemote) sendPlayback(playbackTime(), video.paused);
  revealChrome();
}

function flashSkip(direction) {
  const flash = document.getElementById("skip-flash");
  flash.hidden = false;
  flash.className = `skip-flash ${direction}`;
  flash.textContent = direction === "back" ? "-10" : "+10";
  clearTimeout(flashSkip.timer);
  flashSkip.timer = setTimeout(() => { flash.hidden = true; }, 700);
}

function skipBy(seconds) {
  if (!room || !room.source || !canControlPlayback()) return;
  userSeek(playbackTime() + seconds);
  flashSkip(seconds < 0 ? "back" : "forward");
  revealChrome();
}

document.getElementById("play-toggle").addEventListener("click", togglePlay);
document.getElementById("center-play").addEventListener("click", togglePlay);
document.getElementById("fs-back").addEventListener("click", () => setFullscreen(false));

document.getElementById("skip-back").addEventListener("click", () => skipBy(-10));
document.getElementById("skip-forward").addEventListener("click", () => skipBy(10));

let lastTap = 0;
document.getElementById("film-react-toggle").addEventListener("click", (event) => {
  event.stopPropagation();
  if (!filmReactAllowed()) return;
  const menu = document.getElementById("film-react-menu");
  const open = !menu.classList.contains("is-open");
  menu.hidden = false;
  menu.classList.toggle("is-open", open);
  menu.setAttribute("aria-hidden", open ? "false" : "true");
  event.currentTarget.setAttribute("aria-expanded", open ? "true" : "false");
});
document.getElementById("film-react-menu").addEventListener("click", (event) => {
  const button = event.target.closest("[data-film-react]");
  if (!button) return;
  event.stopPropagation();
  sendFilmReact(button.dataset.filmReact);
});

document.querySelector(".video-shell").addEventListener("click", (event) => {
  if (event.target.closest("button, input")) return;
  closeFilmReactMenu();
  closePlayerMenus();
  const now = Date.now();
  if (desktopPointer()) {
    clearTimeout(desktopClickTimer);
    desktopClickTimer = setTimeout(togglePlay, 220);
    return;
  }
  if (now - lastTap < 280 && !screens.player.classList.contains("force-landscape")) {
    const rect = event.currentTarget.getBoundingClientRect();
    skipBy(event.clientX < rect.left + rect.width / 2 ? -10 : 10);
  } else {
    revealChrome();
  }
  lastTap = now;
});

let desktopClickTimer = null;
function desktopPointer() {
  return window.matchMedia("(hover: hover) and (pointer: fine)").matches;
}

document.querySelector(".video-shell").addEventListener("dblclick", (event) => {
  if (!desktopPointer() || event.target.closest("button, input")) return;
  clearTimeout(desktopClickTimer);
  document.getElementById("fullscreen").click();
});

document.querySelector(".video-shell").addEventListener("wheel", (event) => {
  if (!desktopPointer() || !room || !room.source) return;
  event.preventDefault();
  video.volume = Math.min(1, Math.max(0, video.volume + (event.deltaY < 0 ? 0.05 : -0.05)));
  video.muted = video.volume === 0;
  paintVolume();
  revealChrome();
}, { passive: false });

document.addEventListener("keydown", (event) => {
  if (screens.player.hidden || playerDismissed || !room || !room.source || event.ctrlKey || event.metaKey || event.altKey) return;
  if (event.target.closest("input, textarea, select, [contenteditable]")) return;
  const key = event.key;
  if (key === " " || key === "k" || key === "K") togglePlay();
  else if (key === "ArrowLeft") skipBy(event.shiftKey ? -30 : -10);
  else if (key === "ArrowRight") skipBy(event.shiftKey ? 30 : 10);
  else if (key === "ArrowUp" || key === "ArrowDown") {
    video.volume = Math.min(1, Math.max(0, video.volume + (key === "ArrowUp" ? 0.05 : -0.05)));
    video.muted = video.volume === 0;
    paintVolume();
  } else if (key === "m" || key === "M") document.getElementById("mute-toggle").click();
  else if (key === "f" || key === "F") document.getElementById("fullscreen").click();
  else if (key === "c" || key === "C") document.getElementById("subs-toggle").click();
  else return;
  event.preventDefault();
  revealChrome();
});

document.getElementById("seek").addEventListener("input", (event) => {
  if (!room || !room.source) return;
  if (!canControlPlayback()) {
    syncChrome();
    return;
  }
  seeking = true;
  const duration = playbackDuration();
  // Seek once on release; scrubbing would open a new stream request per step.
  if (duration) {
    const label = document.getElementById("time-label");
    if (label) label.textContent = formatTime((Number(event.target.value) / 1000) * duration);
  }
  paintSeek(event.target, Number(event.target.value) / 1000);
  revealChrome();
});

document.getElementById("seek").addEventListener("input", () => {
  suppressPlaybackEvents();
});

document.getElementById("seek").addEventListener("change", (event) => {
  seeking = false;
  if (!canControlPlayback()) {
    syncChrome();
    return;
  }
  const duration = playbackDuration();
  if (duration) userSeek((Number(event.target.value) / 1000) * duration);
  else publishPlayback();
});

document.getElementById("video").addEventListener("click", revealChrome);
document.getElementById("wr-resume").addEventListener("click", () => {
  resumeNeeded = false;
  syncResumePrompt();
  requestPlay();
  revealChrome();
});
["play", "pause", "timeupdate", "loadedmetadata"].forEach((name) => {
  video.addEventListener(name, syncChrome);
});
video.addEventListener("pause", revealChrome);
video.addEventListener("ended", () => {
  if (earlyTranscodeEnd() && remotePlayback && !remotePlayback.paused) {
    scheduleStreamRetry();
    return;
  }
  revealChrome();
});
video.addEventListener("waiting", noteStall);
video.addEventListener("playing", () => {
  stallCount = 0;
  scheduleAutoRaise();
});
video.addEventListener("seeked", () => {
  checkOriginalPicture();
  syncChrome();
});
["seeking", "waiting", "loadstart", "loadeddata", "canplay", "playing", "pause", "error"].forEach((name) => {
  video.addEventListener(name, paintSubtitle);
});
video.addEventListener("loadedmetadata", () => {
  if (video.videoHeight) sourceHeight = sourceHeight || video.videoHeight;
  if (!libraryDuration && !streamOffset && Number.isFinite(video.duration) && video.duration > 0) {
    knownDuration = video.duration;
  }
  renderQualityChoices();
  placeFilmReacts();
  if (qualityMode === "auto" && linkPlayback !== "hls" && activeQuality === "original" && !switchingQuality) {
    const wanted = pickAutoQuality();
    if (wanted !== activeQuality) {
      activeQuality = wanted;
      playCurrent(wanted, roomFollowPosition(), video.paused);
    }
  }
});

function onFullscreenChange() {
  if (!document.fullscreenElement && !document.webkitFullscreenElement && nativeFullscreen) {
    nativeFullscreen = false;
    if (screens.player.classList.contains("is-fullscreen")) setFullscreen(false);
    return;
  }
  if (screens.player.classList.contains("is-fullscreen")) syncLandscapeFallback();
}
document.addEventListener("fullscreenchange", onFullscreenChange);
document.addEventListener("webkitfullscreenchange", onFullscreenChange);

["play", "pause", "seeked"].forEach((name) => {
  video.addEventListener(name, publishPlayback);
});

window.addEventListener("resize", () => {
  syncLandscapeFallback();
  placeFilmReacts();
  if (!screens.player.classList.contains("watching") && !screens.home.hidden) show("home");
});

function syncChatKeyboard() {
  const view = window.visualViewport;
  const root = document.documentElement;
  if (!view) return;
  root.style.setProperty("--vv-top", `${Math.round(view.offsetTop)}px`);
  root.style.setProperty("--vv-left", `${Math.round(view.offsetLeft)}px`);
  root.style.setProperty("--vv-width", `${Math.round(view.width)}px`);
  root.style.setProperty("--vv-height", `${Math.round(view.height)}px`);
  const typing = document.activeElement && document.activeElement.id === "chat-text" && isPhone();
  screens.player.classList.toggle("chat-typing", Boolean(typing && !screens.player.hidden));
  if (typing) {
    window.scrollTo(0, 0);
    pinChat();
  }
}

document.getElementById("chat-text").addEventListener("focus", syncChatKeyboard);
document.getElementById("chat-text").addEventListener("blur", () => {
  setTimeout(syncChatKeyboard, 80);
});

if (window.visualViewport) {
  window.visualViewport.addEventListener("resize", () => {
    syncLandscapeFallback();
    placeFilmReacts();
    syncChatKeyboard();
  });
  window.visualViewport.addEventListener("scroll", () => {
    syncLandscapeFallback();
    syncChatKeyboard();
  });
}

window.addEventListener("orientationchange", () => {
  setTimeout(syncLandscapeFallback, 250);
});

if (window.WatchApp) {
  document.querySelectorAll("[data-app-download]").forEach((node) => {
    node.hidden = true;
  });
}

document.getElementById("share-room").addEventListener("click", async () => {
  if (!room) return;
  const link = `${location.origin}${location.pathname}?room=${encodeURIComponent(room.id)}`;
  try {
    if (navigator.share) await navigator.share({ title: room.name, url: link });
    else {
      await navigator.clipboard.writeText(link);
      showToast("Room link copied", true);
    }
  } catch (error) {
    if (error && error.name === "AbortError") return;
    try {
      await navigator.clipboard.writeText(link);
      showToast("Room link copied", true);
    } catch {
      showToast(link, true);
    }
  }
});

document.getElementById("guest-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const roomId = event.currentTarget.dataset.roomId || sharedRoomId();
  const name = document.getElementById("guest-name").value.trim();
  const errorBox = document.getElementById("guest-error");
  errorBox.hidden = true;
  try {
    const response = await fetch(`${SOCIAL}/guest`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ roomId, name }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || "Could not join as a guest.");
    saveSession({ token: data.token, userId: data.userId, name: data.name, guest: true, roomId: data.roomId });
    await enterApp();
  } catch (error) {
    showGuestGate(roomId);
    errorBox.textContent = error.message;
    errorBox.hidden = false;
  }
});

function watchAppIntent() {
  const fallback = location.href;
  return "intent://" + location.host + location.pathname + location.search
    + "#Intent;scheme=https;package=ir.watch.app;S.browser_fallback_url="
    + encodeURIComponent(fallback) + ";end";
}

function offerWatchApp() {
  if (window.WatchApp || !/Android/i.test(navigator.userAgent)) return;
  const link = document.getElementById("open-app");
  if (link) {
    link.hidden = false;
    link.href = watchAppIntent();
  }
  if (sessionStorage.getItem("watch-web") === "1") return;
  sessionStorage.setItem("watch-web", "1");
  location.href = watchAppIntent();
}

offerWatchApp();

const bootRoom = sharedRoomId();
if (session && session.guest && bootRoom && session.roomId !== bootRoom) saveSession(null);
if (session) {
  enterApp().catch((error) => {
    if (session && session.guest) {
      const guestRoom = session.roomId || bootRoom;
      saveSession(null);
      showGuestGate(guestRoom);
      const errorBox = document.getElementById("guest-error");
      errorBox.textContent = (error && error.message) || "Could not join as a guest.";
      errorBox.hidden = false;
    } else logout(true);
  });
} else if (bootRoom) {
  showGuestGate(bootRoom);
} else {
  show("login");
}

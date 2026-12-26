const SERVER = location.protocol === "https:" ? "/jellyfin" : "http://212.80.24.140:8096";
const SOCIAL = "/social";
const TICKS = 10000000;
const QUALITY = {
  original: null,
  "1080": 8000000,
  "720": 4000000,
  "480": 1500000,
  "360": 800000,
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
let unreadChat = 0;
let setupEmojis = [];
let profileEmojis = [];
let friendsState = { friends: [], incoming: [], outgoing: [] };
let viewingPerson = null;
let personReturn = "home";
let seeking = false;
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
    history.pushState({ screen: name }, "");
    screenName = name;
  }
  paintContinue();
}

function menusOpen() {
  return ["quality-menu", "subs-menu", "settings-menu"].some((id) => !document.getElementById(id).hidden);
}

function handleBack() {
  if (!screens.setup.hidden) return true;
  if (!screens.person.hidden) {
    show(personReturn);
    return true;
  }
  if (!screens.profile.hidden) {
    show(profileReturn);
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
  return false;
}

window.WatchNav = { back: handleBack };

window.addEventListener("popstate", () => {
  if (handleBack()) return;
  if (screenName === "home" || screenName === "login" || screenName === "setup") {
    history.pushState({ screen: screenName }, "");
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

async function social(path, options = {}) {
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

async function enterApp() {
  const ready = await loadProfile();
  if (!ready) return;
  renderProfileChrome();
  paintProfileHero();
  show("home");
  await loadHome();
  await loadFriends();
  connectSocket();
  startPolling();
}

async function loadHome() {
  const items = await api(`/Users/${session.userId}/Items?IncludeItemTypes=Movie&Recursive=true&SortBy=SortName&Fields=ImageTags`);
  renderMovies(items.Items || []);
  renderRooms(rooms);
}

function paintContinue() {
  const bar = document.getElementById("continue");
  if (!bar) return;
  const visible = Boolean(room) && !screens.home.hidden;
  bar.hidden = !visible;
  if (!visible) return;
  document.getElementById("continue-title").textContent = (room.source && room.source.title) || room.name;
}

function renderHero() {
  const now = document.getElementById("now");
  const live = rooms.find((entry) => entry.title);
  const featured = libraryItems.find((item) => (item.Name || "").trim().length > 2) || libraryItems[0];
  if (live) {
    now.hidden = false;
    now.classList.remove("has-art");
    now.style.backgroundImage = "";
    document.getElementById("now-kicker").textContent = "Watching now";
    document.getElementById("now-title").textContent = live.title || live.name;
    document.getElementById("now-meta").textContent = `${live.hostName} · ${live.paused ? "Paused" : "Live"} · ${live.name}`;
    document.getElementById("join-now").textContent = "Play";
    document.getElementById("join-now").onclick = () => joinRoom(live.id);
    return;
  }
  if (featured) {
    now.hidden = false;
    now.classList.add("has-art");
    now.style.backgroundImage = featured.ImageTags && featured.ImageTags.Primary
      ? `linear-gradient(90deg, rgba(0,0,0,.86), rgba(0,0,0,.28)), url("${SERVER}/Items/${featured.Id}/Images/Primary?maxWidth=900&api_key=${encodeURIComponent(session.token)}")`
      : "";
    document.getElementById("now-kicker").textContent = "Featured";
    document.getElementById("now-title").textContent = featured.Name;
    document.getElementById("now-meta").textContent = "From your library";
    document.getElementById("join-now").textContent = "Play";
    document.getElementById("join-now").onclick = () => playLibraryItem(featured);
    return;
  }
  now.hidden = true;
}

function renderRooms(list) {
  rooms = list || [];
  const box = document.getElementById("rooms");
  box.innerHTML = "";
  document.getElementById("rooms-empty").hidden = rooms.length > 0;
  for (const entry of rooms) {
    const row = document.createElement("button");
    row.className = "poster room-poster";
    row.type = "button";
    row.innerHTML = `<span class="poster-art"></span><strong></strong><small></small>`;
    row.querySelector(".poster-art").textContent = (entry.title || entry.name).slice(0, 1).toUpperCase();
    row.querySelector("strong").textContent = entry.title || entry.name;
    row.querySelector("small").textContent = entry.title
      ? `${entry.memberCount} watching · ${entry.name}`
      : `${entry.memberCount} in room · waiting`;
    row.addEventListener("click", () => joinRoom(entry.id));
    box.appendChild(row);
  }
  renderHero();
  paintContinue();
}

function renderMovies(items) {
  libraryItems = items || [];
  const moviesEl = document.getElementById("movies");
  moviesEl.innerHTML = "";
  document.getElementById("empty").hidden = libraryItems.length > 0;
  for (const item of libraryItems) {
    const row = document.createElement("button");
    row.className = "poster";
    row.type = "button";
    const art = document.createElement("span");
    art.className = "poster-art";
    const fallback = document.createElement("span");
    fallback.className = "poster-fallback";
    fallback.textContent = item.Name.trim().slice(0, 1).toUpperCase() || "W";
    art.appendChild(fallback);
    if (item.ImageTags && item.ImageTags.Primary) {
      const img = document.createElement("img");
      img.alt = "";
      img.src = `${SERVER}/Items/${item.Id}/Images/Primary?maxWidth=360&api_key=${encodeURIComponent(session.token)}`;
      img.addEventListener("load", () => { fallback.hidden = true; });
      img.addEventListener("error", () => { img.remove(); fallback.hidden = false; });
      art.appendChild(img);
    }
    const title = document.createElement("strong");
    title.textContent = item.Name;
    row.append(art, title);
    row.addEventListener("click", () => playLibraryItem(item));
    moviesEl.appendChild(row);
  }
  renderHero();
}

function personStatus(person) {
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
  const box = document.getElementById("people");
  box.innerHTML = "";
  for (const person of people || []) {
    box.appendChild(personCard({ ...person, online: true }));
  }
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
  }
  const empty = document.getElementById("profile-requests-empty");
  if (empty) empty.hidden = (friendsState.incoming || []).length > 0;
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

function playbackTime() {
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
  document.getElementById("quality-wrap").hidden = isUploadedSource() || !(currentItem || linkPlayback);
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
  sourceHeight = 0;
  streamOffset = 0;
  knownDuration = 0;
  libraryDuration = 0;
  stallCount = 0;
  linkPlayback = "";
  clearTimeout(autoUpTimer);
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
      selectSubtitle(index);
    });
    menu.appendChild(choice);
  });
  const on = subtitlesOn && activeSubtitle >= 0;
  button.classList.toggle("on", on);
  if (fsButton) fsButton.classList.toggle("on", on);
}

function paintSubtitle() {
  const layer = document.getElementById("subtitle-layer");
  if (!subtitlesOn || activeSubtitle < 0 || !subtitleCues.length) {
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
  subtitlesOn = true;
  activeSubtitle = index;
  try {
    const token = encodeURIComponent(session.token);
    const url = track.uploadUrl || `${SERVER}/Videos/${track.itemId}/${track.sourceId}/Subtitles/${track.index}/Stream.vtt?api_key=${token}`;
    const response = await fetch(url);
    if (!response.ok) throw new Error("Subtitle failed");
    const cues = parseVtt(await response.text());
    if (track.uploadUrl && subtitleTracks[index] !== track) return;
    subtitleCues = cues;
  } catch {
    if (track.uploadUrl && subtitleTracks[index] !== track) return;
    subtitleCues = [];
    showToast("Could not load subtitles", true);
  }
  renderSubtitleMenu();
  paintSubtitle();
}

function clearSubtitles() {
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
  live.textContent = playing ? "Live" : "Paused";
  live.classList.toggle("live", playing);
  document.getElementById("status-quality").textContent = qualityLabel();
  const count = room ? room.memberCount || 1 : 1;
  document.getElementById("status-people").textContent = `${count} watching`;
}

async function loadLibraryHeight(itemId) {
  try {
    const item = await api(`/Users/${session.userId}/Items/${itemId}?Fields=MediaStreams,MediaSources`);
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
    const preferred = subtitleTracks.findIndex((entry) => entry.preferred);
    if (subtitleTracks.length) await selectSubtitle(preferred >= 0 ? preferred : 0);
    else clearSubtitles();
  } catch {
    sourceHeight = 0;
    clearSubtitles();
  }
  renderQualityChoices();
  paintStatus();
}

function isUploadedSource() {
  return Boolean(room && room.source && room.source.kind === "upload");
}

function uploadMediaUrl(file, targetRoom = room) {
  const source = targetRoom.source;
  return `${SOCIAL}/rooms/${encodeURIComponent(targetRoom.id)}/uploads/${encodeURIComponent(source.uploadId)}/${encodeURIComponent(file)}?token=${encodeURIComponent(session.token)}`;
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

function loadUploadedSource(next, startSeconds = 0, paused = true) {
  const source = next.source;
  const generation = uploadGeneration;
  destroyHls();
  streamOffset = 0;
  activeQuality = "original";
  linkPlayback = "";
  const stream = uploadMediaUrl(source.file, next);
  const restore = () => {
    if (generation !== uploadGeneration || !room || room.id !== next.id || !room.source || room.source.uploadId !== source.uploadId) return;
    const playback = remotePlayback || next.playback;
    let target = Math.max(0, startSeconds || 0);
    let shouldPause = paused;
    if (playback) {
      target = Math.max(0, expectedPosition());
      shouldPause = Boolean(playback.paused);
    }
    if (target) {
      const duration = playbackDuration();
      video.currentTime = duration ? Math.min(target, duration) : target;
    }
    if (!shouldPause) {
      video.play().catch(() => {
        document.getElementById("player-status").textContent = "Press play to stay in sync";
      });
    } else {
      video.pause();
    }
    switchingQuality = false;
    syncChrome();
  };
  switchingQuality = true;
  video.addEventListener("loadedmetadata", restore, { once: true });
  if (source.playback === "hls" && window.Hls && Hls.isSupported()) {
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
  if (!isUploadedSource() || uploadRecoveryTimer) return;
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

function playCurrent(quality, startSeconds, paused) {
  if (isUploadedSource()) {
    loadUploadedSource(room, startSeconds, paused);
    return;
  }
  const start = Math.max(0, startSeconds || 0);
  switchingQuality = true;
  destroyHls();
  const useOffset = quality !== "original";
  streamOffset = useOffset ? start : 0;
  if (hls || linkPlayback === "hls") {
    activeQuality = quality === "original" ? "original" : quality;
    renderQualityChoices();
    switchingQuality = false;
    return;
  }
  if (currentItem) video.src = streamUrl(currentItem, quality, useOffset ? start : 0);
  else video.src = linkStreamUrl(quality, useOffset ? start : 0);
  const restore = () => {
    if (!useOffset && start) video.currentTime = start;
    if (!paused) video.play().catch(() => {});
    switchingQuality = false;
    syncChrome();
  };
  video.addEventListener("loadedmetadata", restore, { once: true });
}

async function applyQuality(choice, keepTime) {
  if (isUploadedSource()) return;
  if (!currentItem && !linkPlayback) return;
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

function seekTo(seconds) {
  const duration = playbackDuration();
  const target = Math.max(0, duration ? Math.min(duration, seconds) : seconds);
  if (isUploadedSource()) {
    video.currentTime = target;
    return;
  }
  if (activeQuality !== "original" && linkPlayback !== "hls") {
    playCurrent(activeQuality, target, video.paused);
    return;
  }
  video.currentTime = target;
}

function noteStall() {
  if (isUploadedSource()) return;
  if (qualityMode !== "auto" || switchingQuality || video.paused || linkPlayback === "hls") return;
  stallCount += 1;
  if (stallCount < 2) return;
  stallCount = 0;
  const next = lowerQuality(activeQuality);
  if (!next) return;
  activeQuality = next;
  playCurrent(next, playbackTime(), false);
  renderQualityChoices();
  document.getElementById("player-status").textContent = qualityLabel();
}

function scheduleAutoRaise() {
  clearTimeout(autoUpTimer);
  if (isUploadedSource()) return;
  if (qualityMode !== "auto") return;
  autoUpTimer = setTimeout(() => {
    if (qualityMode !== "auto" || video.paused || switchingQuality) return;
    const next = higherQuality(activeQuality);
    if (!next) return;
    activeQuality = next;
    playCurrent(next, playbackTime(), false);
    renderQualityChoices();
    scheduleAutoRaise();
  }, 18000);
}

function loadRoomSource(next) {
  const source = next && next.source;
  resetUploadRecovery();
  destroyHls();
  currentItem = null;
  resetQualityState();
  document.getElementById("quality-wrap").hidden = true;
  if (!source) {
    video.removeAttribute("src");
    video.load();
    document.getElementById("player-title").textContent = next ? next.name : "Room";
    document.getElementById("player-status").textContent = "Waiting for a direct video link";
    return;
  }
  document.getElementById("player-title").textContent = source.title || next.name;
  document.getElementById("player-status").textContent = `${next.memberCount} in ${next.name}`;
  if (source.kind === "upload") {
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
    loadUploadedSource(next, expectedPosition(), !next.playback || next.playback.paused);
    return;
  }
  if (source.kind === "library") {
    currentItem = { Id: source.itemId, Name: source.title };
    renderQualityChoices();
    playCurrent("original", 0, true);
    loadLibraryHeight(source.itemId).then(() => {
      renderQualityChoices();
      if (qualityMode !== "auto" || activeQuality !== "original") return;
      const wanted = pickAutoQuality();
      if (wanted !== "original") {
        activeQuality = wanted;
        playCurrent(wanted, playbackTime(), video.paused);
        renderQualityChoices();
      }
    });
    return;
  }
  linkPlayback = source.playback === "hls" ? "hls" : "file";
  renderQualityChoices();
  const stream = linkStreamUrl("original", 0);
  if (linkPlayback === "hls" && window.Hls && Hls.isSupported()) {
    hls = new Hls();
    hls.on(Hls.Events.MANIFEST_PARSED, () => {
      const heights = hls.levels.map((level) => level.height || 0);
      sourceHeight = Math.max(0, ...heights);
      hls.currentLevel = -1;
      renderQualityChoices();
    });
    hls.on(Hls.Events.LEVEL_SWITCHED, (_event, data) => {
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

async function applyRemotePlayback() {
  if (!room || !remotePlayback || applyingRemote) return;
  if (remotePlayback.by === session.userId) return;
  const target = expectedPosition();
  applyingRemote = true;
  try {
    if (Math.abs(playbackTime() - target) > 1.5) seekTo(target);
    if (remotePlayback.paused && !video.paused) video.pause();
    if (!remotePlayback.paused && video.paused) {
      try { await video.play(); } catch { /* gesture may be required */ }
    }
  } finally {
    setTimeout(() => { applyingRemote = false; }, 250);
  }
}

function publishPlayback() {
  if (!room || applyingRemote || switchingQuality || !room.source) return;
  if (isUploadedSource() && video.readyState === 0) return;
  sendSocket({
    type: "playback",
    paused: video.paused,
    position: playbackTime(),
  });
}

async function enterRoom(next) {
  const sourceKey = JSON.stringify((room && room.source) || null);
  const nextKey = JSON.stringify(next.source || null);
  const changed = !room || room.id !== next.id || sourceKey !== nextKey;
  room = next;
  rememberPlayback(next.playback);
  resetChatLog();
  (next.messages || []).forEach((message) => addChat(message, false));
  document.getElementById("chat").hidden = false;
  document.getElementById("source-link").value = next.source && next.source.kind === "link" ? next.source.url : "";
  renderUploadStatus(next.upload || null);
  paintContinue();
  if (changed || screens.player.classList.contains("watching")) show("player");
  if (changed) {
    loadRoomSource(next);
    const startAt = () => {
      const target = expectedPosition();
      if (target) seekTo(target);
      if (next.playback && !next.playback.paused) video.play().catch(() => {
        document.getElementById("player-status").textContent = "Press play to stay in sync";
      });
    };
    if (!next.source || next.source.kind !== "upload") {
      video.addEventListener("loadedmetadata", startAt, { once: true });
    }
  } else {
    document.getElementById("player-status").textContent = `${next.memberCount} in ${next.name}`;
  }
  sendSocket({ type: "watch", title: (next.source && next.source.title) || next.name });
}

async function joinRoom(roomId) {
  const data = await social(`/rooms/${roomId}/join`, { method: "POST", body: "{}" });
  await enterRoom(data.room);
}

async function playLibraryItem(item) {
  if (!room) {
    const created = await social("/rooms", {
      method: "POST",
      body: JSON.stringify({ name: item.Name.slice(0, 40) }),
    });
    room = created.room;
  }
  const data = await social(`/rooms/${room.id}/source`, {
    method: "POST",
    body: JSON.stringify({ itemId: item.Id, title: item.Name }),
  });
  await enterRoom(data.room);
}

async function leaveCurrentRoom() {
  if (!room) return;
  abortLocalUpload();
  resetUploadRecovery();
  const roomId = room.id;
  room = null;
  renderUploadStatus(null);
  remotePlayback = null;
  stopVoice();
  destroyHls();
  video.pause();
  video.removeAttribute("src");
  currentItem = null;
  chatLog.innerHTML = "";
  try {
    await social(`/rooms/${roomId}/leave`, { method: "POST", body: "{}" });
  } catch {
    // The room may already be gone.
  }
  sendSocket({ type: "watch", title: "" });
  show("home");
  await loadHome();
}

function startPolling() {
  stopPolling();
  pollTimer = setInterval(async () => {
    try {
      if (room && !screens.player.hidden) await applyRemotePlayback();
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

function addChat(message, announce) {
  const empty = document.getElementById("chat-empty");
  if (empty) empty.remove();
  const row = document.createElement("article");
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
  row.append(img.hidden ? mark : img, body);
  chatLog.appendChild(row);
  chatLog.scrollTop = chatLog.scrollHeight;
  document.getElementById("chat-meta").textContent = room ? `${room.memberCount || 1} in ${room.name}` : "Watch together";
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
    if (screens.player.classList.contains("is-fullscreen")) revealChrome();
  }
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
  } catch {
    try {
      if (requestRoot) await requestRoot.call(root);
    } catch {
      // CSS fullscreen still covers the page when the browser refuses the API.
    }
  }
  nativeFullscreen = Boolean(document.fullscreenElement || document.webkitFullscreenElement);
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
    if (!isPhone() || !portrait) await enterNativeFullscreen(player);
    try {
      if (screen.orientation && screen.orientation.lock) await screen.orientation.lock("landscape");
    } catch {
      // Some mobile browsers only allow this after a rotate, so the layout fallback still runs.
    }
    if (isPhone() && window.innerHeight <= window.innerWidth && !document.fullscreenElement) {
      await enterNativeFullscreen(player);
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
}

function isPhone() {
  return window.matchMedia("(max-width: 899px), (pointer: coarse)").matches;
}

function syncLandscapeFallback() {
  const player = screens.player;
  const box = viewportBox();
  const portrait = box.height > box.width;
  const force = player.classList.contains("is-fullscreen") && isPhone() && portrait;
  player.classList.toggle("force-landscape", force);
  if (force && (document.fullscreenElement || document.webkitFullscreenElement)) {
    const exit = document.exitFullscreen || document.webkitExitFullscreen;
    if (exit) Promise.resolve(exit.call(document)).catch(() => {});
    nativeFullscreen = false;
  }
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
    if (!video.paused && !video.ended && screens.player.classList.contains("watching") && !screens.player.classList.contains("chat-open")) {
      screens.player.classList.add("chrome-hidden");
    }
  }, 2800);
}

function paintSeek(seek, ratio) {
  const pct = Math.max(0, Math.min(100, ratio * 100));
  seek.style.background = `linear-gradient(to right, #f08a24 ${pct}%, rgba(255, 255, 255, 0.28) ${pct}%)`;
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

function syncChrome() {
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
  paintSubtitle();
  paintStatus();
}

function connectSocket() {
  if (socket) socket.close();
  const protocol = location.protocol === "https:" ? "wss" : "ws";
  socket = new WebSocket(`${protocol}://${location.host}/ws?token=${encodeURIComponent(session.token)}`);
  socket.addEventListener("message", async (event) => {
    const data = JSON.parse(event.data);
    if (data.type === "hello") {
      renderPeople(data.people || []);
      renderRooms(data.rooms || []);
      if (data.friends) renderFriends(data.friends);
      if (data.room) await enterRoom(data.room);
    }
    if (data.type === "presence" || data.type === "voice") {
      renderPeople(data.people || []);
      loadFriends().catch(() => {});
    }
    if (data.type === "friends") {
      const before = (friendsState.incoming || []).length;
      renderFriends(data);
      if ((data.incoming || []).length > before) showToast("New friend request", false);
    }
    if (data.type === "rooms") renderRooms(data.rooms || []);
    if (data.type === "room" && room && data.room && data.room.id === room.id) await enterRoom(data.room);
    if (data.type === "upload" && room && data.roomId === room.id) {
      room.upload = data.upload;
      renderUploadStatus(data.upload);
    }
    if (data.type === "room-closed" && room && data.roomId === room.id) {
      abortLocalUpload();
      resetUploadRecovery();
      room = null;
      renderUploadStatus(null);
      showToast("This room was closed", false);
      show("home");
    }
    if (data.type === "playback" && room && data.roomId === room.id) {
      rememberPlayback(data.playback);
      await applyRemotePlayback();
    }
    if (data.type === "chat") addChat(data.message, true);
    if (data.type === "signal") await onSignal(data.from, data.data);
    if (data.type === "voice" && data.joined && voiceStream && data.userId !== session.userId && room && data.roomId === room.id) {
      await callPeer(data.userId);
    }
    if (data.type === "voice" && !data.joined) closePeer(data.userId);
  });
  socket.addEventListener("close", () => {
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
  if (session) connectSocket();
  return false;
}

async function startVoice() {
  if (!room) {
    showToast("Join a room before starting voice", true);
    return;
  }
  voiceStream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
  voiceMuted = false;
  document.getElementById("voice-box").hidden = false;
  document.getElementById("voice-status").textContent = "Voice connected";
  document.getElementById("voice-toggle").textContent = "Leave";
  document.getElementById("fs-voice").classList.add("active");
  document.getElementById("fs-voice").setAttribute("aria-label", "Leave voice");
  sendSocket({ type: "voice", joined: true });
}

function stopVoice() {
  if (voiceStream) voiceStream.getTracks().forEach((track) => track.stop());
  voiceStream = null;
  [...peers.keys()].forEach(closePeer);
  document.getElementById("voice-box").hidden = true;
  document.getElementById("voice-toggle").textContent = "Voice";
  document.getElementById("fs-voice").classList.remove("active");
  document.getElementById("fs-voice").setAttribute("aria-label", "Voice");
  sendSocket({ type: "voice", joined: false });
}

function peerConnection(userId) {
  if (peers.has(userId)) return peers.get(userId);
  const pc = new RTCPeerConnection({ iceServers: [{ urls: "stun:stun.l.google.com:19302" }] });
  voiceStream.getTracks().forEach((track) => pc.addTrack(track, voiceStream));
  pc.onicecandidate = (event) => {
    if (event.candidate) sendSocket({ type: "signal", to: userId, data: { candidate: event.candidate } });
  };
  pc.ontrack = (event) => {
    document.getElementById("remote-audio").srcObject = event.streams[0];
  };
  peers.set(userId, pc);
  return pc;
}

async function callPeer(userId) {
  const pc = peerConnection(userId);
  const offer = await pc.createOffer();
  await pc.setLocalDescription(offer);
  sendSocket({ type: "signal", to: userId, data: { sdp: pc.localDescription } });
}

async function onSignal(from, data) {
  if (!voiceStream || !data) return;
  const pc = peerConnection(from);
  if (data.sdp) {
    await pc.setRemoteDescription(data.sdp);
    if (data.sdp.type === "offer") {
      const answer = await pc.createAnswer();
      await pc.setLocalDescription(answer);
      sendSocket({ type: "signal", to: from, data: { sdp: pc.localDescription } });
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
  abortLocalUpload();
  resetUploadRecovery();
  if (screens.player.classList.contains("is-fullscreen")) setFullscreen(false);
  stopPolling();
  stopVoice();
  destroyHls();
  video.pause();
  video.removeAttribute("src");
  if (reconnectTimer) clearTimeout(reconnectTimer);
  reconnectTimer = null;
  saveSession(null);
  if (socket) socket.close();
  socket = null;
  profile = null;
  currentItem = null;
  room = null;
  if (showLogin) show("login");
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

document.getElementById("person-back").addEventListener("click", () => show(personReturn));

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

document.getElementById("profile-back").addEventListener("click", () => show(profileReturn));
document.getElementById("profile-logout").addEventListener("click", () => logout(true));
document.getElementById("tab-me").addEventListener("click", () => document.getElementById("open-profile").click());
document.getElementById("continue").addEventListener("click", () => show("player"));
document.querySelectorAll(".nf-tabbar [data-jump]").forEach((button) => {
  button.addEventListener("click", () => {
    show("home");
    document.querySelectorAll(".nf-tabbar button").forEach((item) => item.classList.remove("on"));
    button.classList.add("on");
    const target = button.dataset.jump === "home"
      ? document.getElementById("home")
      : document.getElementById(button.dataset.jump);
    target.scrollIntoView({ behavior: "smooth", block: "start" });
  });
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
  form.hidden = !form.hidden;
});

document.getElementById("room-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const errorBox = document.getElementById("room-error");
  errorBox.hidden = true;
  try {
    const data = await social("/rooms", {
      method: "POST",
      body: JSON.stringify({
        name: document.getElementById("room-name").value.trim(),
        url: document.getElementById("room-link").value.trim(),
      }),
    });
    document.getElementById("room-form").reset();
    document.getElementById("room-form").hidden = true;
    await enterRoom(data.room);
  } catch (error) {
    errorBox.hidden = false;
    errorBox.textContent = error.message;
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
  button.disabled = !room || Boolean(localUpload) || uploadBusy(upload);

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
    const percent = upload.status === "processing" ? ` · ${upload.progress || 0}%` : "";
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
  const canCancel = session && (upload.uploadedBy === session.userId || room.hostId === session.userId);
  cancel.hidden = !(uploadBusy(upload) && canCancel);
}

function abortLocalUpload() {
  if (!localUpload) return;
  const request = localUpload.xhr;
  localUpload = null;
  request.abort();
  renderUploadStatus(null);
}

async function uploadVideo(file) {
  if (!room || !file || localUpload) return;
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
  if (isUploadedSource() && video.getAttribute("src")) recoverUploadedPlayback("media");
});
video.addEventListener("playing", () => {
  if (isUploadedSource()) uploadRecoveryAttempts = 0;
});

document.getElementById("source-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const errorBox = document.getElementById("source-error");
  errorBox.hidden = true;
  if (!room) return;
  try {
    const data = await social(`/rooms/${room.id}/source`, {
      method: "POST",
      body: JSON.stringify({ url: document.getElementById("source-link").value.trim() }),
    });
    await enterRoom(data.room);
  } catch (error) {
    errorBox.hidden = false;
    errorBox.textContent = error.message;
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
  if (!currentItem && !linkPlayback) return;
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
  if (action === "quality") toggleQualityMenu();
  if (action === "subs") toggleSubtitleMenu();
  if (action === "chat") setChatOpen(document.getElementById("chat").hidden);
  if (action === "voice") document.getElementById("voice-toggle").click();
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
  const input = document.getElementById("chat-text");
  const text = input.value.trim();
  if (!text) return;
  if (!room) {
    showToast("Join a room to chat", !screens.player.hidden);
    return;
  }
  if (!sendSocket({ type: "chat", text })) {
    showToast("Chat is reconnecting. Try again.", !screens.player.hidden);
    return;
  }
  input.value = "";
});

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
});

document.getElementById("fullscreen").addEventListener("click", () => {
  setFullscreen(!screens.player.classList.contains("is-fullscreen"));
});

async function togglePlay() {
  if (video.paused) await video.play().catch(() => {});
  else video.pause();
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
  seekTo(playbackTime() + seconds);
  flashSkip(seconds < 0 ? "back" : "forward");
  revealChrome();
  publishPlayback();
}

document.getElementById("play-toggle").addEventListener("click", togglePlay);
document.getElementById("center-play").addEventListener("click", togglePlay);
document.getElementById("fs-back").addEventListener("click", () => setFullscreen(false));

document.getElementById("skip-back").addEventListener("click", () => skipBy(-10));
document.getElementById("skip-forward").addEventListener("click", () => skipBy(10));

let lastTap = 0;
document.querySelector(".video-shell").addEventListener("click", (event) => {
  if (event.target.closest("button, input")) return;
  closePlayerMenus();
  const now = Date.now();
  if (now - lastTap < 280 && !screens.player.classList.contains("force-landscape")) {
    const rect = event.currentTarget.getBoundingClientRect();
    skipBy(event.clientX < rect.left + rect.width / 2 ? -10 : 10);
  } else {
    revealChrome();
  }
  lastTap = now;
});

document.getElementById("seek").addEventListener("input", (event) => {
  seeking = true;
  const duration = playbackDuration();
  if (duration && activeQuality === "original") video.currentTime = (Number(event.target.value) / 1000) * duration;
  else if (duration) {
    const label = document.getElementById("time-label");
    if (label) label.textContent = formatTime((Number(event.target.value) / 1000) * duration);
  }
  paintSeek(event.target, Number(event.target.value) / 1000);
  revealChrome();
});

document.getElementById("seek").addEventListener("change", (event) => {
  seeking = false;
  const duration = playbackDuration();
  if (duration && activeQuality !== "original") seekTo((Number(event.target.value) / 1000) * duration);
  publishPlayback();
});

document.getElementById("video").addEventListener("click", revealChrome);
["play", "pause", "timeupdate", "loadedmetadata"].forEach((name) => {
  video.addEventListener(name, syncChrome);
});
video.addEventListener("pause", revealChrome);
video.addEventListener("ended", revealChrome);
video.addEventListener("waiting", noteStall);
video.addEventListener("playing", () => {
  stallCount = 0;
  scheduleAutoRaise();
});
video.addEventListener("loadedmetadata", () => {
  if (video.videoHeight) sourceHeight = sourceHeight || video.videoHeight;
  if (!libraryDuration && !streamOffset && Number.isFinite(video.duration) && video.duration > 0) {
    knownDuration = video.duration;
  }
  renderQualityChoices();
  if (qualityMode === "auto" && linkPlayback !== "hls" && activeQuality === "original" && !switchingQuality) {
    const wanted = pickAutoQuality();
    if (wanted !== activeQuality) {
      activeQuality = wanted;
      playCurrent(wanted, playbackTime(), video.paused);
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
  if (!screens.player.classList.contains("watching") && !screens.home.hidden) show("home");
});

if (window.visualViewport) {
  window.visualViewport.addEventListener("resize", syncLandscapeFallback);
  window.visualViewport.addEventListener("scroll", syncLandscapeFallback);
}

window.addEventListener("orientationchange", () => {
  setTimeout(syncLandscapeFallback, 250);
});

if (window.WatchApp) {
  document.querySelectorAll("[data-app-download]").forEach((node) => {
    node.hidden = true;
  });
}

if (session) {
  enterApp().catch(() => logout(true));
} else {
  show("login");
}

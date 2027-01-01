/* Phase 1 browsing views. Uses the existing session, API, and room handlers. */
let browseView = "home";
let browsePeople = [];
let browseLibraryState = "loading";
let browseRoomsLoaded = false;
let roomFilter = "all";
let browseLibraryFilter = "all";
let browseHomeFilter = "all";
let browseLayout = "grid";
let browseSelectedMedia = null;
let browseHistorySavedAt = 0;
let browseRoomSubmitting = false;
let browseClockOffset = 0;
let browseScheduleRoom = "";
let browseProfileCache = new Map();
const browseRenderCache = new Map();

function wChanged(key, data) {
  const signature = JSON.stringify(data);
  if (browseRenderCache.get(key) === signature) return false;
  browseRenderCache.set(key, signature);
  return true;
}

const w = (id) => document.getElementById(id);

function wEl(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

function wText(tag, className, text) {
  const node = wEl(tag, className, text);
  node.dir = "auto";
  return node;
}

function wIcon(name) {
  const paths = {
    play: '<path d="m8 5 11 7-11 7z" fill="currentColor" stroke="none"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/>',
    film: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 4v16M17 4v16M3 9h4M3 15h4M17 9h4M17 15h4"/>',
    users: '<circle cx="9" cy="8" r="3"/><path d="M3 20v-1a5 5 0 0 1 5-5h2a5 5 0 0 1 5 5v1M16 5a3 3 0 0 1 0 6M18 14a4 4 0 0 1 3 4v2"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    pin: '<path d="M12 17v5M8 3h8l-1 7 3 3H6l3-3z"/>',
    trash: '<path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7"/>',
  };
  const span = document.createElement("span");
  span.className = "w-icon-wrap";
  span.setAttribute("aria-hidden", "true");
  span.innerHTML = `<svg class="w-icon" viewBox="0 0 24 24">${paths[name] || paths.film}</svg>`;
  return span;
}

function wButton(label, className, action) {
  const button = wEl("button", className, label);
  button.type = "button";
  button.addEventListener("click", action);
  return button;
}

async function wRun(action, button) {
  if (button) {
    if (button.disabled) return;
    button.disabled = true;
    button.setAttribute("aria-busy", "true");
  }
  try {
    await action();
  } catch (error) {
    showToast(error.message || "Something went wrong. Try again.", false);
  } finally {
    if (button) {
      button.disabled = false;
      button.removeAttribute("aria-busy");
    }
  }
}

function wNormalize(value) {
  return String(value || "")
    .normalize("NFKC")
    .replace(/[يى]/g, "ی")
    .replace(/ك/g, "ک")
    .replace(/[\u200c\u200d]/g, " ")
    .toLocaleLowerCase()
    .trim();
}

function wDuration(seconds) {
  seconds = Number(seconds) || 0;
  if (seconds <= 0) return "";
  if (seconds < 60) return `${Math.max(1, Math.round(seconds))} sec`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest ? `${hours} hr ${rest} min` : `${hours} hr`;
}

function wItemDuration(item) {
  return Number(item && item.RunTimeTicks) ? Number(item.RunTimeTicks) / TICKS : 0;
}

function wFormat(item) {
  const source = (item.MediaSources || [])[0] || {};
  const container = item.Container || source.Container || "";
  return String(container).split(",")[0].trim().toUpperCase();
}

function wMeta(item) {
  return [
    item.ProductionYear ? String(item.ProductionYear) : "",
    wDuration(wItemDuration(item)),
    wFormat(item),
  ].filter(Boolean);
}

function wImage(item, wide = false) {
  if (!item || !session) return "";
  const id = encodeURIComponent(item.Id);
  const token = encodeURIComponent(session.token);
  if (wide && Array.isArray(item.BackdropImageTags) && item.BackdropImageTags.length) {
    return `${SERVER}/Items/${id}/Images/Backdrop/0?maxWidth=1600&api_key=${token}`;
  }
  if (item.ImageTags && item.ImageTags.Primary) {
    return `${SERVER}/Items/${id}/Images/Primary?maxWidth=${wide ? 1200 : 480}&api_key=${token}`;
  }
  return "";
}

function wTone(value) {
  let hash = 0;
  for (const char of String(value || "")) hash = (hash * 31 + char.codePointAt(0)) >>> 0;
  return hash % 5;
}

function wRoomPoster(entry) {
  if (!entry || !entry.poster || !session) return "";
  return `/social/rooms/${encodeURIComponent(entry.id)}/poster?token=${encodeURIComponent(session.token)}&v=${encodeURIComponent(entry.poster)}`;
}

function wArtwork(item, title, wide = false, poster = "") {
  const art = wEl("span", `w-art w-tone-${wTone((item && item.Id) || title)}`);
  const fallback = wEl("span", "w-art-fallback");
  fallback.setAttribute("aria-hidden", "true");
  const symbol = wEl("span", "w-art-symbol");
  symbol.appendChild(wIcon("film"));
  fallback.append(symbol, wText("span", "w-art-title", title || "Watch"));
  art.appendChild(fallback);
  const url = wImage(item, wide) || poster;
  if (url) {
    const img = wEl("img");
    img.alt = "";
    img.loading = "lazy";
    img.decoding = "async";
    img.src = url;
    img.addEventListener("load", () => { fallback.hidden = true; });
    img.addEventListener("error", () => { img.remove(); fallback.hidden = false; });
    art.appendChild(img);
  }
  return art;
}

function wRoomItem(entry) {
  if (!entry || !entry.title) return null;
  return (entry.itemId && libraryItems.find((item) => item.Id === entry.itemId))
    || libraryItems.find((item) => item.Name === entry.title) || null;
}

function wHost(entry) {
  const online = browsePeople.find((person) => person.userId === entry.hostId);
  const friend = (friendsState.friends || []).find((person) => person.userId === entry.hostId);
  const member = room && (room.members || []).find((person) => person.userId === entry.hostId);
  const own = profile && profile.userId === entry.hostId ? profile : null;
  const cached = browseProfileCache.get(entry.hostId);
  return online || own || member || friend || cached || {
    userId: entry.hostId,
    displayName: entry.hostName || "Host",
    avatar: entry.hostAvatar || "",
  };
}

function wAvatar(person) {
  const wrap = wEl("span", "w-avatar");
  const img = wEl("img");
  img.alt = "";
  const fallback = wEl("span", "w-avatar-fallback");
  paintAvatar(img, fallback, person.avatar, person.displayName || person.username);
  wrap.append(img.hidden ? fallback : img);
  return wrap;
}

function wSetButtonLabel(button, label, icon) {
  button.replaceChildren();
  if (icon) button.appendChild(wIcon(icon));
  button.appendChild(wEl("span", "", label));
}

function navigateBrowse(target) {
  const views = {
    home: "w-home-view",
    "rooms-section": "rooms-section",
    "library-section": "library-section",
    "friends-section": "w-friends-view",
  };
  if (!views[target]) target = "home";
  browseView = target;
  w("home").dataset.view = target;
  for (const [key, id] of Object.entries(views)) w(id).hidden = key !== target;
  show("home");
  syncBrowseNavigation();
  if (target === "home") renderContinueWatching();
  if (target === "rooms-section") renderRooms(rooms);
  window.scrollTo(0, 0);
  if (target === "library-section" && window.WatchLibrary) WatchLibrary.navigate();
}

function syncBrowseNavigation() {
  document.querySelectorAll("[data-jump]").forEach((button) => {
    const active = button.dataset.jump === browseView;
    button.classList.toggle("on", active);
    if (active) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
}

function closeBrowseDialogs() {
  let closed = false;
  for (const id of ["w-room-dialog", "w-media-dialog", "w-delete-room", "w-schedule-dialog"]) {
    const dialog = w(id);
    if (dialog && dialog.open) {
      if (id === "w-room-dialog") closeRoomDialog();
      else dialog.close();
      closed = true;
    }
  }
  return closed;
}

function openBrowseDialog(id) {
  const dialog = w(id);
  if (!dialog.open) dialog.showModal();
}

function renderHero() {
  const now = w("now");
  const live = (room && rooms.find((entry) => entry.id === room.id && entry.title))
    || rooms.find((entry) => wRoomActive(entry) && entry.title && !entry.paused)
    || rooms.find((entry) => wRoomActive(entry) && entry.title);
  const featured = libraryItems.find((item) => (item.Name || "").trim().length > 2) || libraryItems[0];
  const item = live ? wRoomItem(live) : featured;
  const art = w("w-hero-art");
  const play = w("join-now");
  const explore = w("w-hero-together");

  if (!live && !featured) {
    now.hidden = true;
    w("w-home-loading").hidden = browseLibraryState !== "loading";
    w("w-home-empty").hidden = browseLibraryState === "loading";
    browseRenderCache.delete("hero");
    return;
  }

  now.hidden = false;
  w("w-home-loading").hidden = true;
  w("w-home-empty").hidden = true;
  const title = live ? (live.title || live.name) : featured.Name;
  const current = Boolean(live && room && room.id === live.id);
  if (!wChanged("hero", [live && { ...live, serverTime: 0 }, item, current, Boolean(room), session && session.userId, live && live.poster])) return;

  art.replaceChildren(wArtwork(item, title, true, live ? wRoomPoster(live) : ""));
  w("now-title").textContent = title;
  explore.hidden = false;
  wSetButtonLabel(explore, "Explore Library");
  explore.onclick = () => navigateBrowse("library-section");

  let description = "";
  if (live) {
    w("now-kicker").textContent = live.paused ? "Featured room" : "Watching now";
    w("now-meta").replaceChildren(
      wText("bdi", "", live.hostName), document.createTextNode(" · "),
      wText("bdi", "", live.paused ? "Paused" : "Playing"), document.createTextNode(" · "),
      wText("bdi", "", live.name)
    );
    description = (item && item.Overview) || "";
    wSetButtonLabel(play, "Watch Together", "play");
    play.onclick = () => wRun(() => openBrowseRoom(live.id), play);
  } else {
    w("now-kicker").textContent = "From your library";
    w("now-meta").textContent = wMeta(featured).join("  ·  ");
    description = featured.Overview || "";
    wSetButtonLabel(play, "Watch Together", "play");
    play.onclick = () => openRoomDialog({ item: featured });
  }
  w("now-meta").hidden = !w("now-meta").textContent;
  w("w-hero-description").textContent = description;
  w("w-hero-description").hidden = !description;
}

async function openBrowseRoom(roomId) {
  if (room && room.id === roomId) {
    show("player");
    return;
  }
  await joinRoom(roomId);
}

function wRoomParticipants(entry) {
  const participants = new Map();
  for (const person of entry.participants || []) participants.set(person.userId, person);
  if (room && room.id === entry.id) {
    for (const person of room.members || []) participants.set(person.userId, person);
  }
  for (const person of browsePeople) {
    if (person.roomId === entry.id) participants.set(person.userId, person);
  }
  return [...participants.values()];
}

function confirmRoomDeletion(entry) {
  const dialog = w("w-delete-room");
  const errorBox = w("w-delete-error");
  const confirm = w("w-delete-confirm");
  w("w-delete-title").textContent = `Delete “${entry.name}”?`;
  errorBox.hidden = true;
  confirm.onclick = () => wRun(async () => {
    try {
      await social(`/rooms/${entry.id}/close`, { method: "POST", body: "{}" });
      if (room && room.id === entry.id) releaseCurrentRoom(false);
      renderRooms(rooms.filter((item) => item.id !== entry.id));
      dialog.close();
    } catch (error) {
      errorBox.textContent = error.message;
      errorBox.hidden = false;
    }
  }, confirm);
  openBrowseDialog("w-delete-room");
}

function wRoomActive(entry) {
  return Boolean(entry.memberCount) || Boolean(entry.schedule && entry.schedule.state === "running" && !entry.paused);
}

function wRoomScheduled(entry) {
  return Boolean(entry.schedule && entry.schedule.state === "pending");
}

function wServerNow() {
  return Date.now() / 1000 + browseClockOffset;
}

function wRoomPosition(entry) {
  const base = Number(entry.position) || 0;
  if (entry.paused || !entry.positionAt) return base;
  return base + Math.max(0, wServerNow() - entry.positionAt);
}

function wRoomDuration(entry) {
  return Number(entry.duration) || wItemDuration(wRoomItem(entry));
}

function wScheduleWhen(startAt) {
  const date = new Date(startAt * 1000);
  const today = new Date();
  const tomorrow = new Date(today.getFullYear(), today.getMonth(), today.getDate() + 1);
  const time = date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  if (date.toDateString() === today.toDateString()) return `Today, ${time}`;
  if (date.toDateString() === tomorrow.toDateString()) return `Tomorrow, ${time}`;
  return `${date.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" })}, ${time}`;
}

function wScheduleCountdown(startAt) {
  const seconds = Math.max(0, Math.round(startAt - wServerNow()));
  if (seconds < 60) return "in less than a minute";
  const minutes = Math.max(1, Math.round(seconds / 60));
  if (minutes < 60) return `in ${minutes} min`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return minutes % 60 ? `in ${hours} hr ${minutes % 60} min` : `in ${hours} hr`;
  const days = Math.floor(hours / 24);
  return `in ${days} ${days === 1 ? "day" : "days"}`;
}

function wRepeatLabel(repeat) {
  return { daily: "Every day", weekly: "Every week" }[repeat] || "";
}

function wRoomStatus(entry) {
  if (wRoomActive(entry)) {
    if (!entry.title) return ["waiting", "Waiting"];
    if (entry.paused) return wRoomScheduled(entry) ? ["scheduled", "Scheduled"] : ["paused", "Paused"];
    return ["live", "Playing"];
  }
  if (wRoomScheduled(entry)) return ["scheduled", "Scheduled"];
  return ["idle", "Offline"];
}

function wRoomCard(entry, manage) {
  const card = wEl("article", "w-room-card");
  const mine = Boolean(room && room.id === entry.id);
  const owner = Boolean(session && session.userId === entry.hostId);
  const active = wRoomActive(entry);
  const [state, label] = wRoomStatus(entry);
  card.dataset.state = state;
  card.dataset.roomId = entry.id;
  card.classList.toggle("is-current", mine);
  const join = wButton("", "w-room-cover", () => wRun(() => openBrowseRoom(entry.id), join));
  join.setAttribute("aria-label", `${mine ? "Return to" : active ? "Join" : "Open"} ${entry.name}`);
  join.appendChild(wArtwork(wRoomItem(entry), entry.title || entry.name, true, wRoomPoster(entry)));
  const status = wEl("span", `w-badge w-room-status is-${state}`);
  status.append(wEl("span", "w-status-dot"), document.createTextNode(label));
  join.appendChild(status);
  if (mine) join.appendChild(wEl("span", "w-badge w-room-count w-room-here", "You're here"));
  else if (entry.memberCount) {
    const count = wEl("span", "w-badge w-room-count");
    count.append(wIcon("users"), document.createTextNode(String(entry.memberCount)));
    count.setAttribute("aria-label", `${entry.memberCount} participants`);
    join.appendChild(count);
  }
  const duration = entry.title ? wRoomDuration(entry) : 0;
  if (duration > 0 && (wRoomPosition(entry) > 0 || !entry.paused)) {
    const progress = wEl("span", "w-progress w-room-progress");
    progress.appendChild(wEl("span"));
    join.appendChild(progress);
  }

  const body = wEl("div", "w-room-body");
  body.appendChild(wText("h3", "w-room-title", entry.private ? `${entry.name} · Private` : entry.name));
  body.appendChild(wText("p", "w-room-media", entry.title || "No video selected yet"));
  const activity = (window.watchActivity || []).find((item) => item.kind === "upload" && item.roomId === entry.id);
  if (activity) {
    const percent = Number.isFinite(Number(activity.progress)) ? ` · ${Math.round(Number(activity.progress))}%` : "";
    const verb = activity.status === "uploading" ? "Uploading" : "Preparing";
    body.appendChild(wText("p", "w-room-activity", `${verb} ${activity.title || "video"}${percent}`));
  }
  if (entry.schedule) {
    const line = wEl("p", "w-room-schedule");
    line.append(wIcon("clock"), wEl("span", "w-room-schedule-text"));
    body.appendChild(line);
  }

  const hostPresent = entry.hostPresent ?? browsePeople.some((person) => person.userId === entry.hostId && person.roomId === entry.id);
  const host = wEl("div", "w-room-host");
  host.appendChild(wAvatar(wHost(entry)));
  const hostCopy = wEl("div", "w-room-host-copy");
  hostCopy.appendChild(wText("span", "", owner ? "You" : entry.hostName || "Host"));
  hostCopy.appendChild(wEl("small", hostPresent ? "is-present" : "", hostPresent ? "Host in room" : "Room owner"));
  host.appendChild(hostCopy);
  const pinned = Boolean(profile && (profile.pins || []).includes(entry.id));
  const pin = wButton("", "w-icon-btn w-room-pin" + (pinned ? " is-pinned" : ""), () => wRun(() => toggleRoomPin(entry.id, !pinned), pin));
  pin.setAttribute("aria-label", `${pinned ? "Unpin" : "Pin"} ${entry.name}`);
  pin.setAttribute("aria-pressed", String(pinned));
  pin.title = pinned ? "Unpin room" : "Pin room";
  pin.appendChild(wIcon("pin"));
  host.appendChild(pin);
  if (manage && (owner || (profile && profile.admin))) {
    if (entry.title || entry.schedule) {
      const schedule = wButton("", "w-icon-btn w-room-schedule-btn", () => openScheduleDialog(entry.id));
      const action = entry.schedule ? "Edit schedule" : "Schedule playback";
      schedule.setAttribute("aria-label", `${action} for ${entry.name}`);
      schedule.setAttribute("aria-haspopup", "dialog");
      schedule.title = action;
      schedule.appendChild(wIcon("clock"));
      host.appendChild(schedule);
    }
    const remove = wButton("", "w-icon-btn w-room-delete", () => confirmRoomDeletion(entry));
    remove.setAttribute("aria-label", `Delete ${entry.name}`);
    remove.title = "Delete room";
    remove.appendChild(wIcon("trash"));
    host.appendChild(remove);
  }
  body.appendChild(host);

  const footer = wEl("div", "w-room-footer");
  const participation = wEl("div", "w-room-participants");
  const participants = wRoomParticipants(entry);
  const total = entry.memberCount || 0;
  if (participants.length) {
    const stack = wEl("span", "w-avatar-stack");
    for (const person of participants.slice(0, 3)) {
      const avatar = wAvatar(person);
      const name = person.displayName || person.username || "Participant";
      avatar.title = name;
      avatar.dataset.tooltip = name;
      avatar.setAttribute("role", "img");
      avatar.setAttribute("aria-label", name);
      stack.appendChild(avatar);
    }
    const extra = Math.max(total, participants.length) - 3;
    if (extra > 0) stack.appendChild(wEl("span", "w-avatar w-avatar-more", `+${extra}`));
    participation.appendChild(stack);
  }
  const people = total ? `${total} watching` : active ? "Playing on its own" : "Nobody here";
  participation.appendChild(wEl("span", "w-muted", people));
  footer.appendChild(participation);
  const action = wButton(mine ? "Return" : active ? "Join" : "Open", `w-btn w-btn-small ${active && !mine ? "w-btn-primary" : "w-btn-secondary"}`,
    () => wRun(() => openBrowseRoom(entry.id), action));
  action.setAttribute("aria-label", `${mine ? "Return to" : active ? "Join" : "Open"} ${entry.name}`);
  footer.appendChild(action);
  body.appendChild(footer);
  card.append(join, body);
  wPaintRoomClock(card, entry);
  return card;
}

function wPaintRoomClock(card, entry) {
  const bar = card.querySelector(".w-room-progress > span");
  if (bar) {
    const duration = wRoomDuration(entry);
    bar.style.width = `${duration ? Math.min(100, Math.max(0, wRoomPosition(entry) / duration * 100)) : 0}%`;
  }
  const text = card.querySelector(".w-room-schedule-text");
  if (text && entry.schedule) {
    const { startAt, state, repeat } = entry.schedule;
    const value = state === "running"
      ? "Scheduled playback is running"
      : [`${wScheduleWhen(startAt)} · ${wScheduleCountdown(startAt)}`, wRepeatLabel(repeat)].filter(Boolean).join(" · ");
    if (text.textContent !== value) text.textContent = value;
  }
}

function roomPinned(entry) {
  return Boolean(profile && (profile.pins || []).includes(entry.id));
}

async function toggleRoomPin(roomId, pinned) {
  profile = await social("/me/pins", { method: "POST", body: JSON.stringify({ roomId, pinned }) });
  renderRooms(rooms);
}

function wRoomFilterMatch(entry, filter) {
  if (filter === "pinned") return roomPinned(entry);
  if (filter === "mine") return Boolean(session && entry.hostId === session.userId);
  if (filter === "active") return wRoomActive(entry);
  if (filter === "scheduled") return wRoomScheduled(entry);
  return true;
}

function wRoomRank(entry) {
  if (roomPinned(entry)) return -1;
  if (room && room.id === entry.id) return 0;
  if (wRoomActive(entry)) return entry.paused || !entry.title ? 2 : 1;
  if (wRoomScheduled(entry)) return 3;
  return session && entry.hostId === session.userId ? 4 : 5;
}

function renderRooms(list) {
  if (list && list !== rooms && list[0] && list[0].serverTime) {
    browseClockOffset = list[0].serverTime - Date.now() / 1000;
  }
  rooms = list || [];
  if (list && list.length) browseRoomsLoaded = true;
  const query = wNormalize(w("w-room-search").value);
  const matches = (entry) => !query || wNormalize(`${entry.name} ${entry.title || ""} ${entry.hostName || ""}`).includes(query);
  const ordered = [...rooms].sort((a, b) => wRoomRank(a) - wRoomRank(b)
    || (wRoomScheduled(a) && wRoomScheduled(b) ? a.schedule.startAt - b.schedule.startAt : 0)
    || (b.memberCount || 0) - (a.memberCount || 0));
  const visible = ordered.filter((entry) => wRoomFilterMatch(entry, roomFilter) && matches(entry));
  for (const button of w("w-room-filters").children) {
    const filter = button.dataset.rooms;
    const count = rooms.filter((entry) => wRoomFilterMatch(entry, filter)).length;
    button.setAttribute("aria-pressed", String(filter === roomFilter));
    button.querySelector(".w-chip-count").textContent = String(count);
    button.classList.toggle("has-live", filter === "active" && count > 0);
  }

  const signature = (entries) => entries.map((entry) => {
    const item = wRoomItem(entry);
    const host = wHost(entry);
    const { serverTime, ...stable } = entry;
    return [
      stable, Boolean(room && room.id === entry.id), session && session.userId, roomPinned(entry),
      item && [item.Id, item.ImageTags, item.BackdropImageTags, item.RunTimeTicks],
      [host.userId, host.displayName, host.avatar],
      wRoomParticipants(entry).map((person) => [person.userId, person.displayName, person.username, person.avatar]),
      (window.watchActivity || []).filter((item) => item.kind === "upload" && item.roomId === entry.id),
    ];
  });

  if (wChanged("rooms", [roomFilter, signature(visible)])) {
    const groups = roomFilter === "all" ? [
      ["Active now", visible.filter(wRoomActive)],
      ["Scheduled", visible.filter((entry) => !wRoomActive(entry) && wRoomScheduled(entry))],
      ["Other rooms", visible.filter((entry) => !wRoomActive(entry) && !wRoomScheduled(entry))],
    ].filter(([, entries]) => entries.length) : [["", visible]];
    w("rooms").replaceChildren(...groups.filter(([, entries]) => entries.length).map(([title, entries]) => {
      const group = wEl("section", "w-room-group");
      if (title) {
        const heading = wEl("h2", "w-room-group-title", title);
        heading.appendChild(wEl("span", "w-chip-count", String(entries.length)));
        group.appendChild(heading);
      }
      const grid = wEl("div", "w-room-grid");
      grid.append(...entries.map((entry) => wRoomCard(entry, true)));
      group.appendChild(grid);
      return group;
    }));
  }
  w("rooms-empty").hidden = visible.length > 0 || !browseRoomsLoaded;
  w("rooms-empty").textContent = query
    ? "No rooms match your search."
    : roomFilter === "mine" ? "You haven’t created any rooms yet."
    : roomFilter === "active" ? "No rooms are active right now. Open one to get things started."
    : roomFilter === "scheduled" ? "Nothing is scheduled. Use the clock on one of your rooms to set a start time."
    : roomFilter === "pinned" ? "Pin a room to keep it here."
    : "No rooms yet. Create one so others can join.";
  w("w-room-count").textContent = `${visible.length} ${visible.length === 1 ? "room" : "rooms"}`;
  w("w-room-count").hidden = !query;
  w("w-rooms-loading").hidden = browseRoomsLoaded;

  const activeCount = rooms.filter(wRoomActive).length;
  const scheduledCount = rooms.filter((entry) => !wRoomActive(entry) && wRoomScheduled(entry)).length;
  w("w-home-rooms-title").textContent = activeCount ? "Active rooms" : scheduledCount ? "Upcoming rooms" : "Rooms";
  w("w-home-rooms-note").textContent = activeCount
    ? `${activeCount} ${activeCount === 1 ? "room is" : "rooms are"} active right now.`
    : scheduledCount ? `${scheduledCount} scheduled ${scheduledCount === 1 ? "room" : "rooms"} coming up.`
    : "No one is watching right now. Open a room or create a new one.";
  const homeRooms = ordered.slice(0, 4);
  if (wChanged("w-home-rooms", signature(homeRooms))) {
    w("w-home-rooms").replaceChildren(...homeRooms.map((entry) => wRoomCard(entry, false)));
  }
  w("w-home-rooms-empty").hidden = homeRooms.length > 0 || !browseRoomsLoaded;
  renderHero();
  paintContinue();
  renderQuickStart();
}

function wLocalInput(date) {
  const pad = (value) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function wPresetTime(preset) {
  const now = new Date();
  if (preset === "tonight" || preset === "tomorrow") {
    const date = new Date(now.getFullYear(), now.getMonth(), now.getDate() + (preset === "tomorrow" ? 1 : 0), 21, 0);
    if (date.getTime() <= now.getTime() + 60000) date.setDate(date.getDate() + 1);
    return date;
  }
  return new Date(Math.ceil((now.getTime() + Number(preset) * 60000) / 60000) * 60000);
}

function wReadStart(input) {
  const value = input.value ? new Date(input.value).getTime() / 1000 : NaN;
  if (!Number.isFinite(value)) throw new Error("Choose a start time.");
  if (value < wServerNow() + 10) throw new Error("Choose a start time in the future.");
  return value;
}

function openScheduleDialog(roomId) {
  const entry = room && room.id === roomId ? room : rooms.find((item) => item.id === roomId);
  if (!entry || !session || entry.hostId !== session.userId) return;
  browseScheduleRoom = roomId;
  const schedule = entry.schedule;
  w("w-schedule-room").textContent = entry.name;
  w("w-schedule-title").textContent = schedule ? "Edit schedule" : "Schedule playback";
  const start = w("w-schedule-start");
  start.min = wLocalInput(new Date());
  start.value = wLocalInput(schedule && schedule.state === "pending" ? new Date(schedule.startAt * 1000) : wPresetTime(60));
  w("w-schedule-repeat").value = schedule ? schedule.repeat || "none" : "none";
  const position = room && room.id === roomId ? expectedPosition() : wRoomPosition(entry);
  w("w-schedule-from-start-row").hidden = position < 5;
  w("w-schedule-from-start").checked = schedule ? schedule.fromStart !== false : true;
  const now = new Date();
  document.querySelector('[data-schedule-preset="tonight"]').hidden = now.getHours() >= 21 || (now.getHours() === 20 && now.getMinutes() >= 58);
  w("w-schedule-remove").hidden = !schedule;
  w("w-schedule-error").hidden = true;
  openBrowseDialog("w-schedule-dialog");
}

async function saveSchedule(remove) {
  const roomId = browseScheduleRoom;
  const errorBox = w("w-schedule-error");
  const button = w(remove ? "w-schedule-remove" : "w-schedule-save");
  errorBox.hidden = true;
  await wRun(async () => {
    try {
      const payload = { startAt: null };
      if (!remove) {
        const entry = rooms.find((item) => item.id === roomId) || room;
        payload.startAt = wReadStart(w("w-schedule-start"));
        payload.repeat = w("w-schedule-repeat").value;
        payload.fromStart = w("w-schedule-from-start-row").hidden || w("w-schedule-from-start").checked;
        const duration = room && room.id === roomId && video.readyState >= 1
          ? playbackDuration() : entry ? wRoomDuration(entry) : 0;
        if (duration > 0 && Number.isFinite(duration)) payload.duration = duration;
      }
      const data = await social(`/rooms/${roomId}/schedule`, { method: "POST", body: JSON.stringify(payload) });
      w("w-schedule-dialog").close();
      if (room && room.id === roomId) await enterRoom(data.room);
      showToast(remove ? "Schedule removed" : `Playback scheduled for ${wScheduleWhen(payload.startAt)}`, true);
    } catch (error) {
      errorBox.textContent = error.message || "Could not save the schedule.";
      errorBox.hidden = false;
    }
  }, button);
}

function renderQuickStart() {
  if (!w("w-start")) return;
  const restricted = room && !canInRoom("media");
  const description = restricted
    ? "The host has restricted media changes. Playing a link will leave this room and create a new one."
    : room
    ? "Paste a direct video link to play it in your current room."
    : "Paste a direct video link to create a room. Anyone signed in can join.";
  w("w-start-description").textContent = description;
  if (!w("w-quick-link-submit").disabled) {
    w("w-quick-link-submit").textContent = restricted ? "Play in a new room" : room ? "Play in current room" : "Play link";
  }
}

function wCategories() {
  const genres = new Set();
  for (const item of libraryItems) {
    for (const genre of item.Genres || []) {
      if (genre) genres.add(`genre:${genre}`);
    }
  }
  const formats = new Set(libraryItems.map(wFormat).filter(Boolean));
  const categories = [...genres].sort((a, b) => a.localeCompare(b)).map((value) => ({
    value, label: value.slice(6),
  }));
  if (!genres.size || formats.size > 1) {
    for (const format of [...formats].sort()) categories.push({ value: `format:${format}`, label: format });
  }
  return categories;
}

function wFilterItems(query, filter) {
  const needle = wNormalize(query);
  return libraryItems.filter((item) => {
    const haystack = wNormalize([item.Name, item.OriginalTitle, ...(item.Genres || []), item.ProductionYear].filter(Boolean).join(" "));
    if (needle && !haystack.includes(needle)) return false;
    if (filter === "all") return true;
    if (filter.startsWith("genre:")) return (item.Genres || []).includes(filter.slice(6));
    if (filter.startsWith("format:")) return wFormat(item) === filter.slice(7);
    return true;
  });
}

function wRenderFilters(container, selected, onSelect) {
  const categories = wCategories();
  if (!wChanged(container.id, [categories, selected])) return;
  container.replaceChildren();
  if (!categories.length) return;
  for (const category of [{ value: "all", label: "All" }, ...categories]) {
    const button = wButton(category.label, "w-chip", () => {
      onSelect(category.value);
      const replacement = [...container.children].find((child) => child.textContent === category.label);
      if (replacement) replacement.focus({ preventScroll: true });
    });
    button.dir = "auto";
    button.setAttribute("aria-pressed", String(category.value === selected));
    container.appendChild(button);
  }
}

function wMediaCard(item) {
  const card = wEl("article", "w-media-card");
  const open = wButton("", "w-media-open", () => openMediaDetails(item));
  open.setAttribute("aria-label", `View details for ${item.Name}`);
  open.appendChild(wArtwork(item, item.Name));
  const overlay = wEl("span", "w-media-overlay");
  overlay.append(wIcon("info"), wEl("span", "", "View details"));
  open.appendChild(overlay);
  const duration = wDuration(wItemDuration(item));
  if (duration) open.appendChild(wEl("span", "w-media-duration", duration));

  const body = wEl("div", "w-media-body");
  const title = wButton(item.Name, "w-media-title", () => openMediaDetails(item));
  title.dir = "auto";
  title.title = item.Name;
  const meta = [item.ProductionYear ? String(item.ProductionYear) : "", wFormat(item), duration].filter(Boolean);
  body.append(title, wEl("p", "w-media-meta", meta.join(" · ") || "Movie"));
  if (item.Overview) body.appendChild(wText("p", "w-media-summary", item.Overview));

  const actions = wEl("div", "w-media-actions");
  const play = wButton("", "w-icon-btn w-play-small", () => wRun(() => playLibraryItem(item), play));
  play.appendChild(wIcon("play"));
  play.setAttribute("aria-label", `Play ${item.Name}`);
  play.title = "Play";
  const add = wButton("Add to room", "w-btn w-btn-ghost w-btn-small", () => wRun(() => addMediaToRoom(item), add));
  actions.append(play, add);
  body.appendChild(actions);
  card.append(open, body);
  return card;
}

function renderMovies(items) {
  libraryItems = items || [];
  browseLibraryState = "ready";
  const valid = new Set(["all", ...wCategories().map((category) => category.value)]);
  if (!valid.has(browseLibraryFilter)) browseLibraryFilter = "all";
  if (!valid.has(browseHomeFilter)) browseHomeFilter = "all";
  renderLibraryViews();
  renderRooms(rooms);
  renderContinueWatching();
}

function renderLibraryViews() {
  const items = wFilterItems(w("w-library-search").value, browseLibraryFilter);
  const sort = w("w-library-sort").value;
  items.sort((a, b) => {
    let result = 0;
    if (sort === "recent") result = String(b.DateCreated || "").localeCompare(String(a.DateCreated || ""));
    else if (sort === "year") result = (b.ProductionYear || 0) - (a.ProductionYear || 0);
    else if (sort === "duration") result = wItemDuration(b) - wItemDuration(a);
    return result || String(a.Name || "").localeCompare(String(b.Name || ""));
  });
  const movies = w("movies");
  movies.classList.toggle("is-list", browseLayout === "list");
  if (wChanged("movies", [items, session && session.userId])) movies.replaceChildren(...items.map(wMediaCard));
  w("empty").hidden = items.length > 0 || browseLibraryState === "loading" || browseLibraryState === "error";
  w("empty").textContent = libraryItems.length
    ? "No videos match your search or filter."
    : "No movies on the server yet. Create a room to upload a video or play a direct link.";
  w("w-library-count").textContent = items.length === libraryItems.length
    ? `${libraryItems.length} ${libraryItems.length === 1 ? "video" : "videos"} in your library`
    : `${items.length} of ${libraryItems.length} videos`;

  const home = wFilterItems(w("w-home-search").value, browseHomeFilter);
  if (wChanged("w-home-movies", [home.slice(0, 6), session && session.userId])) {
    w("w-home-movies").replaceChildren(...home.slice(0, 6).map(wMediaCard));
  }
  w("w-home-library-empty").hidden = home.length > 0 || browseLibraryState === "loading";
  w("w-home-library-empty").querySelector("p").textContent = libraryItems.length
    ? "No videos match your search or filter."
    : "No movies on the server yet. Create a room to upload a video or play a direct link.";

  wRenderFilters(w("w-library-filters"), browseLibraryFilter, (value) => {
    browseLibraryFilter = value;
    renderLibraryViews();
  });
  wRenderFilters(w("w-home-filters"), browseHomeFilter, (value) => {
    browseHomeFilter = value;
    renderLibraryViews();
  });
}

function renderBrowseFriends() {
  const online = (friendsState.friends || []).filter((person) => person.online);
  if (wChanged("w-home-friends", online)) {
    w("w-home-friends").replaceChildren(...online.map((person) => personCard(person)));
  }
  w("w-home-friends-empty").hidden = online.length > 0;
}

function openMediaDetails(item) {
  if (window.WatchLibrary && WatchLibrary.openJellyfin(item)) return;
  browseSelectedMedia = item;
  w("w-media-art").replaceChildren(wArtwork(item, item.Name, true));
  w("w-media-title").textContent = item.Name;
  w("w-media-meta").textContent = wMeta(item).join(" · ");
  w("w-media-genres").replaceChildren(...(item.Genres || []).map((genre) => wText("span", "w-tag", genre)));
  w("w-media-description").textContent = item.Overview || "No description is available for this video.";
  w("w-media-error").hidden = true;
  w("w-media-add").textContent = room && canInRoom("media") ? "Add to current room" : "Add to new room";
  openBrowseDialog("w-media-dialog");

  const userId = session && session.userId;
  if (!userId) return;
  api(`/Users/${encodeURIComponent(userId)}/Items/${encodeURIComponent(item.Id)}?Fields=Overview,Genres,MediaSources`)
    .then((details) => {
      if (!details || browseSelectedMedia !== item || !w("w-media-dialog").open) return;
      const merged = { ...item, ...details };
      w("w-media-meta").textContent = wMeta(merged).join(" · ");
      w("w-media-genres").replaceChildren(...(merged.Genres || []).map((genre) => wText("span", "w-tag", genre)));
      w("w-media-description").textContent = merged.Overview || "No description is available for this video.";
    })
    .catch(() => {
      // The library entry already provides the available details.
    });
}

async function addMediaToRoom(item) {
  if (w("w-media-dialog").open) w("w-media-dialog").close();
  if (room && canInRoom("media")) {
    await playLibraryItem(item);
    return;
  }
  openRoomDialog({ item });
}

let wAllowed = [];

function wAllowedNames() {
  return wAllowed.slice();
}

function wAllowedReset() {
  wAllowed = [];
  wRenderAllowed();
}

function wRenderAllowed() {
  const box = w("w-create-allowed");
  if (!box) return;
  const friends = (friendsState.friends || []).filter((person) => person.username);
  const rows = friends.map((person) => {
    const label = wEl("label", "w-check");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.checked = wAllowed.includes(person.username);
    input.addEventListener("change", () => {
      if (input.checked && !wAllowed.includes(person.username)) wAllowed.push(person.username);
      if (!input.checked) wAllowed = wAllowed.filter((name) => name !== person.username);
    });
    label.append(input, document.createTextNode(person.displayName || person.username));
    return label;
  });
  const extras = wAllowed.filter((name) => !friends.some((person) => person.username === name)).map((name) => {
    const row = wEl("div", "w-allowed-extra");
    row.append(wEl("span", "", name));
    const remove = wButton("Remove", "w-btn w-btn-secondary w-btn-small", () => {
      wAllowed = wAllowed.filter((item) => item !== name);
      wRenderAllowed();
    });
    row.appendChild(remove);
    return row;
  });
  box.replaceChildren(...rows, ...extras);
}

function wAddAllowedName() {
  const input = w("w-create-allowed-name");
  const name = input.value.trim();
  if (!name) return;
  if (!wAllowed.includes(name)) wAllowed.push(name);
  input.value = "";
  wRenderAllowed();
}

function updateRoomMediaFields() {
  const type = w("w-room-media-type").value;
  w("w-room-library-field").hidden = type !== "library";
  w("w-room-link-field").hidden = type !== "link";
  w("w-room-upload-field").hidden = type !== "upload";
  w("room-link").required = type === "link";
  w("w-room-library").required = type === "library";
  w("w-room-upload").required = type === "upload";
  const privateOn = w("w-create-private-on").checked;
  w("w-create-private-fields").hidden = !privateOn;
  w("w-room-public-note").hidden = privateOn;
  const schedulable = type === "library" || type === "link";
  w("w-create-schedule").hidden = !schedulable;
  const on = schedulable && w("w-create-schedule-on").checked;
  w("w-create-schedule-fields").hidden = !on;
  w("w-create-start").required = on;
  if (on && !w("w-create-start").value) w("w-create-start").value = wLocalInput(wPresetTime(60));
}

function openRoomDialog(options = {}) {
  const form = w("room-form");
  form.reset();
  w("room-error").hidden = true;
  const select = w("w-room-library");
  select.replaceChildren(...libraryItems.map((item) => {
    const option = wEl("option", "", item.Name);
    option.value = item.Id;
    return option;
  }));
  select.querySelectorAll("option").forEach((option) => { option.dir = "auto"; });
  const libraryOption = w("w-room-media-type").querySelector('option[value="library"]');
  libraryOption.disabled = libraryItems.length === 0;
  libraryOption.textContent = libraryItems.length ? "From your library" : "From your library (empty)";
  if (options.item) {
    w("w-room-media-type").value = "library";
    select.value = options.item.Id;
    w("room-name").value = String(options.item.Name || "").slice(0, 40);
  } else {
    w("w-room-media-type").value = options.type || "none";
  }
  w("w-room-leave-note").hidden = !room;
  wAllowedReset();
  updateRoomMediaFields();
  form.hidden = false;
  openBrowseDialog("w-room-dialog");
  w("room-name").focus();
}

function closeRoomDialog() {
  if (browseRoomSubmitting) return;
  w("room-form").hidden = true;
  const dialog = w("w-room-dialog");
  if (dialog.open) dialog.close();
}

function wHistoryKey() {
  return session && session.userId ? `watch-history:${session.userId}` : "";
}

function readWatchHistory() {
  const key = wHistoryKey();
  if (!key) return [];
  try {
    const value = JSON.parse(localStorage.getItem(key) || "[]");
    return Array.isArray(value) ? value : [];
  } catch {
    return [];
  }
}

function saveWatchHistory(force = false) {
  if (window.WatchLibrary) WatchLibrary.saveProgress(force);
  if (!session || !room || !room.source || !video.currentSrc) return;
  if (video.readyState < 2) return;
  const now = Date.now();
  if (!force && now - browseHistorySavedAt < 5000) return;
  const position = playbackTime();
  const duration = playbackDuration();
  if (!Number.isFinite(position) || position < 1) return;
  const source = room.source;
  let key = "";
  if (source.kind === "library") key = `library:${source.itemId}`;
  else if (source.kind === "link" && source.url) key = `link:${source.url}`;
  else if (source.kind === "upload") key = `upload:${source.uploadId}`;
  if (!key) return;

  const history = readWatchHistory().filter((entry) => entry.key !== key);
  if (!video.ended && !(duration > 0 && position / duration > 0.95)) {
    const entry = {
      key,
      kind: source.kind,
      title: source.title || room.name,
      position,
      duration: duration || 0,
      at: now,
      roomId: room.id,
    };
    if (source.kind === "library") entry.itemId = source.itemId;
    if (source.kind === "link") entry.url = source.url;
    if (source.kind === "upload") entry.uploadId = source.uploadId;
    history.unshift(entry);
  }
  history.sort((a, b) => b.at - a.at);
  try {
    localStorage.setItem(wHistoryKey(), JSON.stringify(history.slice(0, 20)));
    browseHistorySavedAt = now;
  } catch {
    // Storage may be unavailable in private browsing.
  }
}

function wRelativeTime(timestamp) {
  if (!timestamp) return "";
  const seconds = Math.max(0, Math.floor((Date.now() - timestamp) / 1000));
  if (seconds < 60) return "Just now";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} hr ago`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days} ${days === 1 ? "day" : "days"} ago`;
  return new Date(timestamp).toLocaleDateString();
}

function continueEntries() {
  const entries = new Map();
  for (const entry of readWatchHistory()) {
    if (entry.kind === "library" && !libraryItems.some((item) => item.Id === entry.itemId)) continue;
    if (entry.kind === "upload") {
      const active = room && room.id === entry.roomId && (
        (room.source && room.source.uploadId === entry.uploadId)
        || (room.uploads || []).some((upload) => upload.uploadId === entry.uploadId)
      );
      if (!active) continue;
    }
    entries.set(entry.key, entry);
  }
  for (const item of libraryItems) {
    const data = item.UserData || {};
    const position = Number(data.PlaybackPositionTicks || 0) / TICKS;
    if (position <= 0) continue;
    const key = `library:${item.Id}`;
    const at = data.LastPlayedDate ? Date.parse(data.LastPlayedDate) || 0 : 0;
    const existing = entries.get(key);
    if (!existing || at > existing.at) {
      entries.set(key, {
        key, kind: "library", itemId: item.Id, title: item.Name,
        position, duration: wItemDuration(item), at,
      });
    }
  }
  return [...entries.values()].sort((a, b) => b.at - a.at).slice(0, 12);
}

function renderContinueWatching() {
  const list = w("w-continue-list");
  if (!list) return;
  const entries = session ? continueEntries() : [];
  list.replaceChildren(...entries.map((entry) => {
    const item = entry.kind === "library" ? libraryItems.find((movie) => movie.Id === entry.itemId) : null;
    const card = wButton("", "w-continue-card", () => wRun(() => resumeWatchHistory(entry), card));
    card.setAttribute("aria-label", `Continue watching ${entry.title}`);
    const cover = wEl("span", "w-continue-cover");
    cover.appendChild(wArtwork(item, entry.title, true));
    const play = wEl("span", "w-continue-play");
    play.appendChild(wIcon("play"));
    cover.appendChild(play);
    if (entry.duration > 0) {
      const progress = wEl("span", "w-progress");
      const fill = wEl("span");
      fill.style.width = `${Math.min(100, Math.max(0, entry.position / entry.duration * 100))}%`;
      progress.appendChild(fill);
      cover.appendChild(progress);
    }
    const body = wEl("span", "w-continue-body");
    body.appendChild(wText("strong", "", entry.title));
    const details = [];
    if (entry.duration > 0) details.push(`${wDuration(Math.max(1, entry.duration - entry.position))} left`);
    if (entry.at) details.push(wRelativeTime(entry.at));
    body.appendChild(wEl("small", "", details.join(" · ")));
    card.append(cover, body);
    return card;
  }));
  w("w-continue-empty").hidden = entries.length > 0;
}

async function resumeWatchHistory(entry) {
  const current = room && room.source;
  if (current) {
    const same = (entry.kind === "library" && current.kind === "library" && current.itemId === entry.itemId)
      || (entry.kind === "link" && current.kind === "link" && current.url === entry.url)
      || (entry.kind === "upload" && current.kind === "upload" && current.uploadId === entry.uploadId);
    if (same) {
      show("player");
      return;
    }
  }

  if (entry.kind === "upload") {
    if (!room || room.id !== entry.roomId || !(room.uploads || []).some((upload) => upload.uploadId === entry.uploadId)) {
      showToast("This uploaded video is no longer available.", false);
      renderContinueWatching();
      return;
    }
  }

  // Joining or changing a shared room would change playback for everyone there.
  // Resume in a new room when the current room has other participants.
  // Uploaded videos are stored with their original room.
  if (room && ((room.members || []).length > 1 || !canInRoom("media")) && entry.kind !== "upload") {
    const created = await social("/rooms", {
      method: "POST",
      body: JSON.stringify({ name: String(entry.title || "Watch together").slice(0, 40) }),
    });
    if (room) {
      saveWatchHistory(true);
      stopVoice();
      clearPlayerMedia();
    }
    room = created.room;
  }

  if (entry.kind === "upload") {
    const data = await requestRoomSource(room.id, { uploadId: entry.uploadId });
    await enterRoom(data.room);
  } else if (entry.kind === "library") {
    const item = libraryItems.find((movie) => movie.Id === entry.itemId);
    if (!item) throw new Error("This video is no longer in your library.");
    await playLibraryItem(item);
  } else if (entry.kind === "link") {
    if (!room) {
      const created = await social("/rooms", {
        method: "POST",
        body: JSON.stringify({ name: String(entry.title || "Watch together").slice(0, 40), url: entry.url }),
      });
      await enterRoom(created.room);
    } else {
      const data = await requestRoomSource(room.id, { url: entry.url });
      await enterRoom(data.room);
    }
  }

  if (!room) return;
  const roomId = room.id;
  const sourceKey = JSON.stringify(room.source);
  const generation = playerGeneration;
  const restore = () => {
    if (!room || room.id !== roomId || generation !== playerGeneration || JSON.stringify(room.source) !== sourceKey) return;
    const position = Math.max(0, Number(entry.position) || 0);
    userSeek(position);
  };
  if (video.readyState >= 1 && !switchingQuality) restore();
  else onPlayerMetadata(restore);
}

function resetBrowseState() {
  for (const id of ["w-room-dialog", "w-media-dialog", "w-delete-room", "w-schedule-dialog"]) {
    const dialog = w(id);
    if (dialog && dialog.open) dialog.close();
  }
  w("room-form").hidden = true;
  browseView = "home";
  w("home").dataset.view = "home";
  for (const id of ["w-home-view", "rooms-section", "library-section", "w-friends-view"]) {
    w(id).hidden = id !== "w-home-view";
  }
  browsePeople = [];
  browseRenderCache.clear();
  browseSelectedMedia = null;
  w("w-quick-link-input").value = "";
  w("w-quick-link-error").hidden = true;
  w("w-rooms-error").hidden = true;
  w("w-library-error").hidden = true;
  browseRoomsLoaded = false;
  roomFilter = "all";
  browseLibraryState = "loading";
  browseLibraryFilter = "all";
  browseHomeFilter = "all";
  libraryItems = [];
  rooms = [];
  for (const id of ["w-home-search", "w-library-search", "w-room-search"]) w(id).value = "";
  for (const id of ["w-home-rooms", "w-home-movies", "w-home-friends", "w-continue-list", "movies", "rooms", "w-hero-art"]) {
    w(id).replaceChildren();
  }
  syncBrowseNavigation();
}

document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll("[data-browse]").forEach((button) => {
    button.addEventListener("click", () => {
      if (button.dataset.browse === "rooms-section") {
        roomFilter = "all";
        w("w-room-search").value = "";
      }
      navigateBrowse(button.dataset.browse);
    });
  });
  document.querySelectorAll("[data-create-room]").forEach((button) => {
    button.addEventListener("click", () => openRoomDialog());
  });
  w("w-brand").addEventListener("click", () => navigateBrowse("home"));
  w("w-nav-profile").addEventListener("click", () => w("open-profile").click());
  w("w-room-search").addEventListener("input", () => renderRooms(rooms));
  for (const button of w("w-room-filters").children) {
    button.addEventListener("click", () => {
      roomFilter = button.dataset.rooms;
      renderRooms(rooms);
    });
  }
  w("w-delete-cancel").addEventListener("click", () => w("w-delete-room").close());
  w("w-library-search").addEventListener("input", renderLibraryViews);
  w("w-home-search").addEventListener("input", renderLibraryViews);
  w("w-library-sort").addEventListener("change", renderLibraryViews);

  const setLayout = (layout) => {
    browseLayout = layout;
    w("w-grid-view").setAttribute("aria-pressed", String(layout === "grid"));
    w("w-list-view").setAttribute("aria-pressed", String(layout === "list"));
    w("movies").classList.toggle("is-list", layout === "list");
  };
  w("w-grid-view").addEventListener("click", () => setLayout("grid"));
  w("w-list-view").addEventListener("click", () => setLayout("list"));

  w("w-start-library").addEventListener("click", () => {
    if (libraryItems.length) openRoomDialog({ type: "library" });
    else navigateBrowse("library-section");
  });
  w("w-start-upload").addEventListener("click", () => w("w-library-upload").click());
  w("w-rooms-link").addEventListener("click", () => {
    openRoomDialog({ type: "link" });
    w("room-link").focus();
  });
  w("w-quick-link").addEventListener("submit", (event) => {
    event.preventDefault();
    const input = w("w-quick-link-input");
    const errorBox = w("w-quick-link-error");
    const button = w("w-quick-link-submit");
    errorBox.hidden = true;
    const url = input.value.trim();
    wRun(async () => {
      try {
        let parsed;
        try { parsed = new URL(url); } catch {
          throw new Error("Enter a direct http or https video link.");
        }
        if (!["http:", "https:"].includes(parsed.protocol)) {
          throw new Error("Enter a direct http or https video link.");
        }
        if (browseRoomSubmitting) return;
        browseRoomSubmitting = true;
        button.textContent = "Opening…";
        let data;
        if (room && canInRoom("media")) {
          data = await requestRoomSource(room.id, { url });
        } else {
          let name = parsed.pathname.split("/").filter(Boolean).pop() || parsed.hostname;
          try { name = decodeURIComponent(name); } catch {
            // Use the original filename if it cannot be decoded.
          }
          name = name.replace(/\.[^.]+$/, "").trim();
          if (name.length < 2) name = "Watch together";
          data = await social("/rooms", {
            method: "POST",
            body: JSON.stringify({ name: name.slice(0, 40), url }),
          });
        }
        input.value = "";
        await enterRoom(data.room);
      } catch (error) {
        errorBox.textContent = error.message || "Could not open that video link.";
        errorBox.hidden = false;
      } finally {
        browseRoomSubmitting = false;
        button.disabled = false;
        renderQuickStart();
      }
    }, button);
  });
  for (const id of ["w-library-retry", "w-rooms-retry"]) {
    w(id).addEventListener("click", () => wRun(() => loadHome(), w(id)));
  }

  w("w-room-media-type").addEventListener("change", updateRoomMediaFields);
  w("w-create-schedule-on").addEventListener("change", updateRoomMediaFields);
  w("w-create-private-on").addEventListener("change", () => {
    if (w("w-create-private-on").checked) wRenderAllowed();
    updateRoomMediaFields();
  });
  w("w-create-allowed-add").addEventListener("click", () => wAddAllowedName());
  w("w-create-allowed-name").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      wAddAllowedName();
    }
  });
  w("w-schedule-close").addEventListener("click", () => w("w-schedule-dialog").close());
  w("w-schedule-form").addEventListener("submit", (event) => {
    event.preventDefault();
    saveSchedule(false);
  });
  w("w-schedule-remove").addEventListener("click", () => saveSchedule(true));
  for (const button of document.querySelectorAll("[data-schedule-preset]")) {
    button.addEventListener("click", () => {
      w("w-schedule-start").value = wLocalInput(wPresetTime(button.dataset.schedulePreset));
      w("w-schedule-error").hidden = true;
    });
  }
  setInterval(() => {
    if (document.hidden || !rooms.length || w("home").hidden) return;
    const byId = new Map(rooms.map((entry) => [entry.id, entry]));
    for (const card of document.querySelectorAll(".w-room-card[data-room-id]")) {
      const entry = byId.get(card.dataset.roomId);
      if (entry) wPaintRoomClock(card, entry);
    }
  }, 5000);
  w("w-room-close").addEventListener("click", closeRoomDialog);
  w("w-room-cancel").addEventListener("click", closeRoomDialog);
  w("w-media-close").addEventListener("click", () => w("w-media-dialog").close());
  for (const id of ["w-room-dialog", "w-media-dialog", "w-delete-room", "w-schedule-dialog"]) {
    const dialog = w(id);
    dialog.addEventListener("click", (event) => {
      if (event.target !== dialog) return;
      const rect = dialog.getBoundingClientRect();
      if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) {
        if (id === "w-room-dialog") closeRoomDialog();
        else dialog.close();
      }
    });
    dialog.addEventListener("cancel", (event) => {
      if (id === "w-room-dialog") {
        event.preventDefault();
        closeRoomDialog();
      }
    });
  }

  w("w-media-play").addEventListener("click", () => {
    const item = browseSelectedMedia;
    if (!item) return;
    const button = w("w-media-play");
    wRun(async () => {
      try {
        await playLibraryItem(item);
        w("w-media-dialog").close();
      } catch (error) {
        w("w-media-error").textContent = error.message;
        w("w-media-error").hidden = false;
      }
    }, button);
  });
  w("w-media-add").addEventListener("click", () => {
    if (browseSelectedMedia) {
      const item = browseSelectedMedia;
      wRun(() => addMediaToRoom(item), w("w-media-add"));
    }
  });
  w("w-library-upload").addEventListener("click", () => {
    if (room && canInRoom("media")) {
      show("player");
      w("upload-file").click();
    } else {
      openRoomDialog({ type: "upload" });
    }
  });

  video.addEventListener("timeupdate", () => {
    if (!video.paused) saveWatchHistory(false);
  });
  video.addEventListener("pause", () => saveWatchHistory(true));
  video.addEventListener("ended", () => saveWatchHistory(true));
  window.addEventListener("pagehide", () => saveWatchHistory(true));
});

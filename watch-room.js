/* Watch Room presentation. Playback, chat, voice, and uploads remain in app.js. */
(() => {
  const el = (id) => document.getElementById(id);
  const player = el("player");
  const dialog = el("wr-media-dialog");
  const tabs = [...player.querySelectorAll("[data-wr-tab]")];
  let activeTab = "chat";
  let currentRoom = "";
  let peopleSignature = "";
  let knownGuestRequests = new Set();
  let mediaSignature = "";
  let librarySignature = "";
  let artSignature = "";
  let returnFocus = null;
  let downloadedItems = [];
  let downloadedRoom = "";
  let downloadedRequest = 0;
  let downloadedCanSelect = false;
  let reportedDuration = "";

  async function refreshDownloaded() {
    if (!room || !dialog.open) return;
    const roomId = room.id;
    const request = ++downloadedRequest;
    if (session && session.guest) return;
    try {
      const data = await social(`/rooms/${encodeURIComponent(roomId)}/downloaded`);
      if (request !== downloadedRequest || !room || room.id !== roomId) return;
      downloadedItems = Array.isArray(data.items) ? data.items : [];
      downloadedRoom = roomId;
      downloadedCanSelect = Boolean(data.canSelect);
    } catch (_) {
      if (request !== downloadedRequest) return;
      downloadedItems = [];
      downloadedRoom = roomId;
      downloadedCanSelect = false;
    }
    renderLibrary();
  }

  window.addEventListener("watch-downloaded-media", refreshDownloaded);
  setInterval(refreshDownloaded, 15000);

  function text(id, value) {
    const node = el(id);
    if (node.textContent !== value) node.textContent = value;
  }

  function meta(id, value) {
    text(id, value || "");
    el(id).hidden = !value;
  }

  function avatar(person, className = "") {
    const wrap = document.createElement("span");
    wrap.className = `wr-avatar ${className}`.trim();
    const img = document.createElement("img");
    img.alt = "";
    const fallback = document.createElement("span");
    fallback.className = "avatar-fallback";
    const name = person.displayName || person.username || "?";
    paintAvatar(img, fallback, person.avatar, name);
    wrap.title = name;
    wrap.append(img, fallback);
    return wrap;
  }

  function fullscreen() {
    return player.classList.contains("is-fullscreen") || document.fullscreenElement === player;
  }

  function selectTab(name, focus = false) {
    activeTab = name;
    player.dataset.socialTab = name;
    for (const tab of tabs) {
      const selected = tab.dataset.wrTab === name;
      tab.setAttribute("aria-selected", String(selected));
      tab.tabIndex = selected ? 0 : -1;
      el(`wr-panel-${tab.dataset.wrTab}`).hidden = !selected;
      if (selected && focus) tab.focus();
    }
    if (name === "chat") {
      if (el("chat").hidden && room && !fullscreen()) setChatOpen(true);
      if (typeof pinChat === "function") pinChat();
      else el("chat-log").scrollTop = el("chat-log").scrollHeight;
    }
    syncChat();
  }

  function syncChat() {
    el("wr-chat-closed").hidden = !el("chat").hidden || !room;
  }

  const permissionsDialog = el("wr-permissions");
  const permissionsForm = el("wr-permissions-form");
  const switches = [...permissionsForm.querySelectorAll("input")];
  const isHost = () => Boolean(room && session && room.defaultPermissions && (room.hostId === session.userId || (profile && profile.admin)));
  let editing = null;

  function openPermissions(person = null) {
    if (!isHost() || permissionsDialog.open) return;
    editing = { roomId: room.id, userId: person?.userId || null, version: room.permissionsVersion };
    const grants = person ? person.permissions : room.defaultPermissions;
    for (const input of switches) input.checked = grants[input.name];
    text("wr-permissions-title", person ? "Participant permissions" : "Default permissions");
    text("wr-permissions-note", person
      ? `${person.displayName || person.username} · Only in this room`
      : "Applies to current and future participants without custom permissions.");
    el("wr-permissions-reset").hidden = !person?.customPermissions;
    el("wr-permissions-error").hidden = true;
    permissionsDialog.showModal();
  }

  async function savePermissions(reset) {
    if (!editing || !isHost() || editing.roomId !== room.id) return;
    const request = editing;
    const permissions = reset ? null : Object.fromEntries(switches.map((input) => [input.name, input.checked]));
    const controls = [...permissionsForm.elements];
    for (const control of controls) control.disabled = true;
    try {
      const data = await social(`/rooms/${request.roomId}/permissions`, {
        method: "POST",
        body: JSON.stringify({ userId: request.userId, version: request.version, permissions }),
      });
      if (editing === request) permissionsDialog.close();
      if (room && room.id === request.roomId) {
        await enterRoom(data.room);
        showToast(reset ? "Using room defaults" : "Permissions saved", true);
      }
    } catch (error) {
      if (editing !== request) return;
      text("wr-permissions-error", error.message || "Could not save permissions.");
      el("wr-permissions-error").hidden = false;
    } finally {
      for (const control of controls) control.disabled = false;
    }
  }

  el("wr-defaults").addEventListener("click", () => openPermissions());
  el("wr-room-access").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!room || !isHost()) return;
    const errorBox = el("wr-access-error");
    errorBox.hidden = true;
    const name = el("wr-access-name").value.trim();
    if (!name) return;
    const allowed = [...(room.allowed || []).map((person) => person.username).filter(Boolean), name];
    try {
      const data = await social(`/rooms/${room.id}/access`, {
        method: "POST",
        body: JSON.stringify({ private: true, allowed }),
      });
      el("wr-access-name").value = "";
      if (room && data.room) await enterRoom(data.room);
    } catch (error) {
      errorBox.hidden = false;
      errorBox.textContent = error.message;
    }
  });
  el("wr-permissions-close").addEventListener("click", () => permissionsDialog.close());
  permissionsDialog.addEventListener("close", () => { editing = null; });
  el("wr-permissions-reset").addEventListener("click", () => savePermissions(true));
  permissionsForm.addEventListener("submit", (event) => {
    event.preventDefault();
    savePermissions(false);
  });

  function participant(person, presence, manage = false) {
    const li = document.createElement("li");
    li.className = "wr-participant";
    const online = Boolean(presence);
    const inVoice = Boolean(presence && presence.voice) || Boolean(
      session && person.userId === session.userId && voiceStream
    );
    const av = avatar(person);
    const dot = document.createElement("i");
    dot.className = `wr-online-dot${online ? " is-online" : ""}`;
    av.appendChild(dot);

    const copy = document.createElement("div");
    copy.className = "wr-participant-copy";
    const line = document.createElement("div");
    line.className = "wr-participant-name";
    const name = document.createElement("strong");
    name.dir = "auto";
    name.textContent = person.displayName || person.username || "Participant";
    line.appendChild(name);
    if (session && person.userId === session.userId) {
      const you = document.createElement("span");
      you.className = "wr-you";
      you.textContent = "You";
      line.appendChild(you);
    }
    if (room && person.userId === room.hostId) {
      const host = document.createElement("span");
      host.className = "wr-host";
      host.textContent = "Host";
      line.appendChild(host);
    }
    const status = document.createElement("small");
    const seen = !online && typeof adminLastSeenText === "function" ? adminLastSeenText(person.userId) : "";
    status.textContent = online ? "Online" : (seen || "Offline");
    if (manage && person.customPermissions) status.textContent += " · Custom";
    copy.append(line, status);
    li.append(av, copy);
    if (inVoice) {
      const badge = document.createElement("span");
      badge.className = "wr-in-voice";
      badge.textContent = session && person.userId === session.userId && voiceMuted ? "Muted" : "In voice";
      li.appendChild(badge);
    }
    if (manage && person.userId !== room.hostId) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "wr-manage";
      button.textContent = "Permissions";
      button.setAttribute("aria-label", `Permissions for ${name.textContent}`);
      button.addEventListener("click", () => openPermissions(person));
      li.appendChild(button);
    }
    return li;
  }

  async function decideGuest(userId, accept) {
    if (!room) return;
    try {
      await social(`/rooms/${encodeURIComponent(room.id)}/guest`, {
        method: "POST",
        body: JSON.stringify({ userId, accept }),
      });
    } catch (error) {
      if (typeof showToast === "function") showToast(error.message || "Could not update that request.", false);
    }
  }

  function guestRequestRow(person) {
    const row = document.createElement("div");
    row.className = "wr-guest-request";
    const name = document.createElement("strong");
    name.dir = "auto";
    name.textContent = person.name || "Guest";
    const accept = document.createElement("button");
    accept.type = "button";
    accept.className = "wr-btn wr-primary";
    accept.textContent = "Accept";
    accept.addEventListener("click", () => decideGuest(person.userId, true));
    const decline = document.createElement("button");
    decline.type = "button";
    decline.className = "wr-btn wr-secondary";
    decline.textContent = "Decline";
    decline.addEventListener("click", () => decideGuest(person.userId, false));
    row.append(name, accept, decline);
    return row;
  }

  function renderGuestRequests() {
    const banner = el("wr-guest-banner");
    const host = Boolean(room && session && (room.hostId === session.userId || (profile && profile.admin)));
    const pending = host ? (room.pendingGuests || []) : [];
    banner.hidden = pending.length === 0;
    banner.replaceChildren();
    for (const person of pending) {
      if (!knownGuestRequests.has(person.userId) && typeof showToast === "function") {
        showToast(`${person.name} wants to join`, true);
      }
      banner.appendChild(guestRequestRow(person));
    }
    knownGuestRequests = new Set(pending.map((person) => person.userId));
  }

  function renderPeopleList() {
    renderGuestRequests();
    const members = room ? room.members || [] : [];
    const presence = new Map((browsePeople || []).map((person) => [person.userId, person]));
    const rows = members.map((person) => {
      const live = presence.get(person.userId);
      return { person, live };
    });
    const onlineCount = rows.filter((row) => row.live).length;
    text("wr-presence-text", `${onlineCount} online`);
    el("wr-presence").classList.toggle("is-online", onlineCount > 0);
    text("wr-participant-count", String(members.length));
    if (room) text("status-people", `${room.memberCount || members.length || 1} watching`);
    text("wr-social-summary", room
      ? `${members.length} ${members.length === 1 ? "participant" : "participants"} · ${onlineCount} online`
      : "");
    el("wr-people").setAttribute("aria-label", `Show participants (${members.length})`);

    const signature = JSON.stringify([
      room && room.id, room && room.hostId, room && room.permissionsVersion, isHost(),
      Boolean(voiceStream), voiceMuted,
      rows.map(({ person, live }) => [
        person.userId, person.displayName, person.username, person.avatar,
        Boolean(live), Boolean(live && live.voice),
        typeof adminLastSeenText === "function" ? adminLastSeenText(person.userId) : "",
      ]),
    ]);
    if (signature === peopleSignature) return;
    peopleSignature = signature;

    const stack = el("wr-avatars");
    stack.replaceChildren();
    const visible = members.length > 4 ? members.slice(0, 3) : members;
    for (const person of visible) stack.appendChild(avatar(person));
    if (members.length > visible.length) {
      const more = document.createElement("span");
      more.className = "wr-avatar wr-avatar-more";
      more.textContent = `+${members.length - visible.length}`;
      stack.appendChild(more);
    }

    const list = el("wr-participants");
    const voices = el("wr-voice-participants");
    list.replaceChildren();
    voices.replaceChildren();
    let voiceCount = 0;
    for (const { person, live } of rows) {
      list.appendChild(participant(person, live, isHost()));
      const ownVoice = session && person.userId === session.userId && voiceStream;
      if ((live && live.voice) || ownVoice) {
        voices.appendChild(participant(person, live));
        voiceCount += 1;
      }
    }
    text("wr-voice-count", String(voiceCount));
    el("wr-voice-empty").hidden = voiceCount > 0;
  }

  function showError(message) {
    const box = el("wr-media-error");
    box.textContent = message || "";
    box.hidden = !message;
  }

  function libraryButton(title, subtitle, item, active, action, poster) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "wr-library-item";
    if (active) button.classList.add("is-active");
    const art = document.createElement("span");
    art.className = "wr-library-art";
    const url = (item ? wImage(item, true) || wImage(item, false) : "") || poster || "";
    if (url) {
      const img = document.createElement("img");
      img.src = url;
      img.alt = "";
      img.loading = "lazy";
      img.addEventListener("error", () => img.remove());
      art.appendChild(img);
    } else {
      art.appendChild(el("wr-media-art").querySelector("svg").cloneNode(true));
    }
    const copy = document.createElement("span");
    copy.className = "wr-library-copy";
    const name = document.createElement("strong");
    name.textContent = title;
    name.dir = "auto";
    const detail = document.createElement("small");
    detail.textContent = subtitle;
    copy.append(name, detail);
    button.append(art, copy);
    if (active) {
      const current = document.createElement("span");
      current.className = "wr-current";
      current.textContent = "Selected";
      button.appendChild(current);
    }
    button.addEventListener("click", async () => {
      if (!room || button.disabled) return;
      const roomId = room.id;
      button.disabled = true;
      showError("");
      try {
        await action();
        if (room && room.id === roomId && dialog.open) dialog.close();
      } catch (error) {
        if (room && room.id === roomId) {
          if (dialog.open) showError(error.message || "Could not select this video.");
          else showToast(error.message || "Could not select this video.", true);
        }
      } finally {
        button.disabled = false;
      }
    });
    return button;
  }

  function renderLibrary() {
    if (!dialog.open) return;
    const query = el("wr-library-search").value.trim().toLocaleLowerCase();
    const items = libraryItems.filter((item) => String(item.Name || "").toLocaleLowerCase().includes(query));
    const source = room && room.source;
    const downloaded = room && downloadedRoom === room.id
      ? downloadedItems.filter((item) => String(item.title || "").toLocaleLowerCase().includes(query))
      : [];
    const signature = JSON.stringify([
      query, items.map((item) => [item.Id, item.Name, item.RunTimeTicks]),
      source && source.kind, source && source.itemId, source && source.mediaId,
      downloaded, downloadedCanSelect,
    ]);
    if (signature === librarySignature) return;
    librarySignature = signature;
    const list = el("wr-library-list");
    list.replaceChildren();
    for (const item of items) {
      const duration = item.RunTimeTicks ? formatTime(item.RunTimeTicks / TICKS) : "";
      const detail = ["Jellyfin library", duration].filter(Boolean).join(" · ");
      list.appendChild(libraryButton(
        item.Name || "Untitled", detail, item,
        Boolean(source && source.kind === "library" && source.itemId === item.Id),
        () => playLibraryItem(item),
      ));
    }
    for (const item of downloaded) {
      const details = ["Downloaded media"];
      if (item.duration) details.push(formatTime(item.duration));
      if (item.video) {
        details.push([item.video.codec, item.video.height ? `${item.video.height}p` : ""].filter(Boolean).join(" "));
      }
      if (item.audio && item.audio.length) {
        details.push(item.audio.map((audio) => audio.codec + (audio.language ? ` (${audio.language})` : "")).join(", "));
      }
      details.push(item.available ? "Available" : "Unavailable");
      if (item.available && !item.browserCompatible) details.push("May not play in this browser");
      const poster = item.available && item.mediaId && session
        ? `/social/rooms/${encodeURIComponent(room.id)}/downloaded/${encodeURIComponent(item.mediaId)}/poster?token=${encodeURIComponent(session.token)}`
        : "";
      const button = libraryButton(
        item.title || "Untitled", details.join(" · "), null,
        Boolean(source && source.kind === "downloaded" && source.mediaId === item.mediaId),
        async () => {
          const roomId = room.id;
          const data = await social(
            `/rooms/${encodeURIComponent(roomId)}/downloaded/${encodeURIComponent(item.mediaId)}/select`,
            { method: "POST", body: "{}" },
          );
          if (room && room.id === roomId) await enterRoom(data.room);
        },
        poster,
      );
      if (!item.available || !downloadedCanSelect) button.disabled = true;
      list.appendChild(button);
    }
    if (!items.length && !downloaded.length) {
      const empty = document.createElement("p");
      empty.className = "wr-list-empty";
      empty.textContent = query ? "No videos match your search." : "No videos are available in your Jellyfin library.";
      list.appendChild(empty);
    }
  }

  function renderRoomMedia() {
    const uploads = room && canInRoom("media") ? room.uploads || [] : [];
    const source = room && room.source;
    const signature = JSON.stringify([
      room && room.id,
      uploads.map((item) => [item.uploadId, item.title, item.duration]),
      source && source.uploadId,
    ]);
    if (signature === mediaSignature) return;
    mediaSignature = signature;
    el("wr-room-media").hidden = uploads.length === 0;
    const strip = el("wr-room-media-list");
    const list = el("wr-dialog-room-list");
    strip.replaceChildren();
    list.replaceChildren();
    for (const upload of uploads) {
      const active = Boolean(source && source.kind === "upload" && source.uploadId === upload.uploadId);
      const detail = ["Uploaded video", upload.duration ? formatTime(upload.duration) : ""].filter(Boolean).join(" · ");
      list.appendChild(libraryButton(upload.title, detail, null, active, () => selectRoomUpload(upload.uploadId)));

      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = `wr-media-chip${active ? " is-active" : ""}`;
      chip.textContent = upload.title;
      chip.title = upload.title;
      chip.dir = "auto";
      if (active) chip.setAttribute("aria-current", "true");
      chip.addEventListener("click", async () => {
        if (!room) return;
        chip.disabled = true;
        try {
          await selectRoomUpload(upload.uploadId);
        } catch (error) {
          showToast(error.message || "Could not select this video.", true);
        } finally {
          chip.disabled = false;
        }
      });
      strip.appendChild(chip);
    }
    if (!uploads.length) {
      const empty = document.createElement("p");
      empty.className = "wr-list-empty";
      empty.textContent = "Videos uploaded to this room will appear here.";
      list.appendChild(empty);
    }
  }

  function renderPlayback() {
    const source = room && room.source;
    const empty = Boolean(room && !source);
    el("wr-empty").hidden = !empty;
    player.classList.toggle("wr-no-media", !source);
    if (!room) {
      el("wr-schedule").hidden = true;
      return;
    }

    text("wr-room-name", room.name || "Watch room");
    const upload = room.upload;
    const processing = upload && (
      ["uploading", "queued", "processing"].includes(upload.status)
      || (upload.status === "ready" && upload.complete === false)
    );
    let status = canInRoom("media") ? "Add a video to get started" : "Waiting for a video";
    if (source) {
      if (video.error) status = "Unable to play";
      else if (switchingQuality || video.readyState < 1) status = "Loading";
      else if (video.ended) status = "Finished";
      else status = video.paused ? "Paused" : "Playing";
    } else if (processing) {
      status = upload.status === "uploading" ? "Uploading" : "Preparing video";
    }
    text("wr-media-status", status);
    text("wr-media-eyebrow", source ? "Now in this room" : "Your watch room");

    const duration = source ? playbackDuration() : 0;
    renderSchedule(duration);
    meta("wr-media-duration", duration > 0 ? formatTime(duration) : "");
    const height = source ? (video.videoHeight || sourceHeight || Number(source.height) || 0) : 0;
    meta("wr-media-quality", source ? (height ? `${height}p` : qualityLabel()) : "");
    const kinds = { library: "Jellyfin library", upload: "Uploaded video", link: "Direct link", downloaded: "Downloaded media" };
    meta("wr-media-source", source ? kinds[source.kind] || "" : "");
    if (!source) {
      // Keep the existing title element, but describe the empty media area clearly.
      if (el("player-title").textContent !== "No video selected") el("player-title").textContent = "No video selected";
    }

    const item = source && source.kind === "library"
      ? libraryItems.find((entry) => entry.Id === source.itemId)
      : null;
    const poster = room && room.poster && session
      ? `/social/rooms/${encodeURIComponent(room.id)}/poster?token=${encodeURIComponent(session.token)}&v=${encodeURIComponent(room.poster)}`
      : "";
    const image = (item ? wImage(item, true) || wImage(item, false) : "") || poster;
    const nextArt = `${source ? JSON.stringify([source.kind, source.itemId, source.uploadId, source.mediaId, room && room.poster]) : ""}|${image}`;
    if (nextArt !== artSignature) {
      artSignature = nextArt;
      const art = el("wr-media-art");
      const old = art.querySelector("img");
      if (old) old.remove();
      if (image) {
        const img = document.createElement("img");
        img.alt = "";
        img.src = image;
        img.addEventListener("error", () => img.remove());
        art.appendChild(img);
      }
    }
  }

  function renderSchedule(duration = room && room.source ? playbackDuration() : 0) {
    const box = el("wr-schedule");
    if (!room) {
      box.hidden = true;
      return;
    }
    const schedule = room.schedule;
    const host = isHost();
    const hasMedia = Boolean(room.source || (room.queue && room.queue.items && room.queue.items.length));
    box.hidden = !schedule && !(host && hasMedia);
    if (box.hidden) return;
    box.classList.toggle("is-set", Boolean(schedule));
    const edit = el("wr-schedule-edit");
    edit.hidden = !host;
    text("wr-schedule-edit", schedule ? "Edit" : "Schedule");
    if (!schedule) {
      text("wr-schedule-title", "Schedule playback");
      text("wr-schedule-detail", "Start this video automatically at a set time, even if nobody is here.");
      return;
    }
    const repeat = wRepeatLabel(schedule.repeat);
    if (schedule.state === "running") {
      text("wr-schedule-title", "Scheduled playback is running");
      text("wr-schedule-detail", ["Keeps playing even when the room is empty.", repeat].filter(Boolean).join(" · "));
    } else {
      text("wr-schedule-title", `Starts ${wScheduleCountdown(schedule.startAt)}`);
      text("wr-schedule-detail", [wScheduleWhen(schedule.startAt), repeat].filter(Boolean).join(" · "));
    }
    if (room.source && duration > 0 && Number.isFinite(duration) && video.readyState >= 1 && !switchingQuality
        && Math.abs((room.duration || 0) - duration) >= 1 && (canInRoom("playback") || canInRoom("media"))) {
      const key = `${room.id}:${room.sourceVersion}:${schedule.startAt}:${Math.round(duration)}`;
      if (key !== reportedDuration && sendSocket({
        type: "duration", roomId: room.id, sourceVersion: room.sourceVersion, duration,
      })) reportedDuration = key;
    }
  }

  function renderVoice() {
    const connected = Boolean(voiceStream);
    player.classList.toggle("wr-voice-connected", connected);
    const allowed = canInRoom("voice");
    el("voice-toggle").disabled = !allowed;
    el("fs-voice").disabled = !allowed;
    el("settings-menu").querySelector('[data-player-action="voice"]').disabled = !allowed;
    text("wr-voice-title", !allowed ? "Voice restricted" : connected ? "You're in voice" : "Talk while you watch");
    text("wr-voice-description", !allowed ? "Ask the host for permission to join voice." : connected
      ? (voiceMuted ? "Your microphone is muted." : "Your microphone is on.")
      : "Join voice to talk with everyone in this room.");
    const toggle = el("voice-toggle");
    toggle.setAttribute("aria-label", connected ? "Leave voice" : "Join voice");
  }

  function renderPermissions() {
    if (editing && (!isHost() || editing.roomId !== room.id
        || (editing.userId && !room.members.some((p) => p.userId === editing.userId)))) {
      permissionsDialog.close();
    }
    el("wr-defaults").hidden = !isHost();
    const accessForm = el("wr-room-access");
    if (accessForm) {
      accessForm.hidden = !(isHost() && room && room.private);
      if (!accessForm.hidden) {
        const names = (room.allowed || []).map((person) => person.displayName || person.username).filter(Boolean);
        text("wr-access-list", names.length ? `Can join: ${names.join(", ")}` : "Only you can join.");
      }
    }
    const labels = { playback: "playback controls", media: "media and queue", chat: "sending messages", voice: "voice" };
    const restricted = Object.keys(labels).filter((key) => !canInRoom(key));
    el("wr-access-note").hidden = !restricted.length;
    text("wr-access-note", `Restricted by the host: ${restricted.map((key) => labels[key]).join(", ")}.`);
    const media = canInRoom("media");
    if (!media && dialog.open) dialog.close();
    el("wr-add-media").hidden = !media;
    el("wr-empty-add").hidden = !media;
    el("wr-empty").querySelector("p").textContent = media
      ? "Add a video and watch it together. Everyone in the room stays in sync."
      : "Waiting for someone to add a video.";
    for (const id of ["skip-back", "skip-forward", "next-skip", "seek"]) {
      el(id).disabled = false;
    }
    const chat = canInRoom("chat");
    el("chat-text").disabled = !chat;
    el("chat-text").placeholder = chat ? "Write a message" : "Read-only chat";
    el("chat-form").querySelector("button").disabled = !chat;
  }

  function render() {
    const id = room ? room.id : "";
    if (id !== currentRoom) {
      currentRoom = id;
      peopleSignature = "";
      knownGuestRequests = new Set();
      mediaSignature = "";
      librarySignature = "";
      artSignature = "";
      if (dialog.open) dialog.close();
      activeTab = "chat";
      player.dataset.socialTab = "chat";
      for (const tab of tabs) {
        const selected = tab.dataset.wrTab === "chat";
        tab.setAttribute("aria-selected", String(selected));
        tab.tabIndex = selected ? 0 : -1;
        el(`wr-panel-${tab.dataset.wrTab}`).hidden = !selected;
      }
    }
    renderPermissions();
    renderPlayback();
    renderPeopleList();
    renderRoomMedia();
    renderLibrary();
    renderVoice();
    syncChat();
  }

  function watchDownloadFrame(frame) {
    if (frame.dataset.watched === "1") return;
    frame.dataset.watched = "1";
    frame.addEventListener("load", () => {
      const status = el("wr-download-status");
      if (!status || !frame.getAttribute("src")) return;
      let ready = false;
      try {
        ready = Boolean(frame.contentDocument && frame.contentDocument.getElementById("download-form"));
      } catch (_) {
        ready = false;
      }
      status.hidden = ready;
      status.textContent = ready ? "" : "The download panel could not be opened. Close this window and try again.";
      frame.hidden = !ready;
    });
  }

  function showAddPanel(name) {
    for (const button of dialog.querySelectorAll("[data-wr-add]")) {
      button.setAttribute("aria-pressed", String(button.dataset.wrAdd === name));
    }
    for (const panel of dialog.querySelectorAll("[data-wr-add-panel]")) {
      panel.hidden = panel.dataset.wrAddPanel !== name;
    }
    const downloadFrame = el("wr-download-frame");
    if (downloadFrame) {
      if (name === "download") {
        watchDownloadFrame(downloadFrame);
        downloadFrame.hidden = false;
        const status = el("wr-download-status");
        if (status) status.hidden = true;
        if (!downloadFrame.getAttribute("src")) downloadFrame.src = "/downloader/?embedded=1";
      } else {
        downloadFrame.removeAttribute("src");
        const status = el("wr-download-status");
        if (status) status.hidden = true;
      }
    }
    showError("");
  }

  function openDialog() {
    if (!room || dialog.open || !canInRoom("media")) return;
    returnFocus = document.activeElement;
    el("wr-library-search").value = "";
    librarySignature = "";
    showAddPanel("library");
    el("source-error").hidden = true;
    dialog.showModal();
    renderLibrary();
    refreshDownloaded();
  }

  for (const id of ["wr-add-media", "wr-empty-add"]) el(id).addEventListener("click", openDialog);
  el("wr-media-close").addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (event) => {
    if (event.target !== dialog) return;
    const box = dialog.getBoundingClientRect();
    if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) {
      dialog.close();
    }
  });
  dialog.addEventListener("close", () => {
    const downloadFrame = el("wr-download-frame");
    if (downloadFrame) downloadFrame.removeAttribute("src");
    if (returnFocus && returnFocus.isConnected && !player.hidden) returnFocus.focus({ preventScroll: true });
    returnFocus = null;
  });
  for (const button of dialog.querySelectorAll("[data-wr-add]")) {
    button.addEventListener("click", () => showAddPanel(button.dataset.wrAdd));
  }
  el("wr-library-search").addEventListener("input", renderLibrary);
  el("upload-file").addEventListener("change", () => {
    if (dialog.open) dialog.close();
  });

  for (const tab of tabs) {
    tab.addEventListener("click", () => selectTab(tab.dataset.wrTab));
    tab.addEventListener("keydown", (event) => {
      const index = tabs.indexOf(tab);
      let next = -1;
      if (event.key === "ArrowRight") next = (index + 1) % tabs.length;
      else if (event.key === "ArrowLeft") next = (index - 1 + tabs.length) % tabs.length;
      else if (event.key === "Home") next = 0;
      else if (event.key === "End") next = tabs.length - 1;
      if (next >= 0) {
        event.preventDefault();
        selectTab(tabs[next].dataset.wrTab, true);
      }
    });
  }
  el("wr-schedule-edit").addEventListener("click", () => {
    if (room) openScheduleDialog(room.id);
  });
  setInterval(() => {
    if (room && room.schedule && !document.hidden) renderSchedule();
  }, 15000);
  el("wr-people").addEventListener("click", () => selectTab("participants"));
  el("wr-voice-shortcut").addEventListener("click", () => selectTab("voice"));
  el("wr-chat-reopen").addEventListener("click", () => selectTab("chat"));

  el("wr-settings").addEventListener("click", () => {
    const menu = el("settings-menu");
    const open = menu.hidden;
    closePlayerMenus();
    menu.hidden = !open;
    el("wr-settings").setAttribute("aria-expanded", String(open));
    revealChrome();
  });

  const shell = player.querySelector(".video-shell");
  shell.addEventListener("pointermove", (event) => {
    if (event.pointerType === "mouse" && room && room.source) revealChrome();
  });
  shell.addEventListener("focusin", () => {
    if (room && room.source) revealChrome();
  });
  player.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && menusOpen()) {
      closePlayerMenus();
      event.stopPropagation();
    }
  });

  for (const name of ["loadstart", "loadedmetadata", "loadeddata", "playing", "pause", "waiting", "canplay", "ended", "error", "emptied", "durationchange", "resize"]) {
    video.addEventListener(name, renderPlayback);
  }

  window.WatchRoomUI = {
    render,
    renderPlayback,
    renderVoice() {
      renderVoice();
      renderPeopleList();
    },
    chatChanged(open) {
      if (open && !fullscreen() && activeTab !== "chat") selectTab("chat");
      syncChat();
    },
    openSocial(name) {
      selectTab(name);
      player.querySelector(".wr-social")?.scrollIntoView({ block: "start", behavior: "smooth" });
    },
    closeDialog() {
      if (permissionsDialog.open) {
        permissionsDialog.close();
        return true;
      }
      if (!dialog.open) return false;
      dialog.close();
      return true;
    },
  };
  render();
})();

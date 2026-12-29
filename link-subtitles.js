(() => {
  let state = null;
  const WINDOW = 120;

  function supported(source) {
    return Boolean(source && (source.kind === "link" || (source.kind === "downloaded" && source.available !== false)));
  }

  function current(context) {
    return Boolean(context && state === context && room && room.id === context.roomId
      && supported(room.source)
      && (room.sourceVersion || 0) === context.version);
  }

  function endpoint(context, extra = "") {
    return `/rooms/${encodeURIComponent(context.roomId)}/subtitles?version=${context.version}${extra}`;
  }

  function clear() {
    if (state) {
      clearInterval(state.timer);
      state.controller.abort();
    }
    state = null;
  }

  function makeTrack(entry) {
    return {
      linkId: entry.id,
      label: entry.label,
      preferred: Boolean(entry.preferred),
      language: entry.language || "",
      windows: new Map(),
      pending: new Map(),
      full: false,
      fullCues: [],
      retryAt: 0,
      failures: 0,
    };
  }

  function position() {
    const time = playbackTime();
    return Number.isFinite(time) ? Math.max(0, time) : 0;
  }

  async function start(next) {
    clear();
    if (!next || !supported(next.source)) return;
    const context = {
      roomId: next.id,
      version: next.sourceVersion || 0,
      controller: new AbortController(),
      loading: true,
      error: false,
      userChoice: false,
      added: [],
      timer: null,
    };
    state = context;
    context.timer = setInterval(() => {
      if (!current(context)) {
        if (state === context) clear();
        return;
      }
      tick();
    }, 250);
    renderSubtitleMenu();
    await discover(context);
  }

  async function discover(context) {
    const retry = context.discoveredOnce;
    context.discoveredOnce = true;
    context.loading = true;
    context.error = false;
    renderSubtitleMenu();
    try {
      const data = await social(endpoint(context, retry ? "&retry=1" : ""), { signal: context.controller.signal });
      if (!current(context)) return;
      const existing = new Map(subtitleTracks.map((track) => [track.linkId, track]));
      const active = subtitleTracks[activeSubtitle];
      const entries = [...(data.tracks || [])];
      for (const entry of context.added) {
        if (!entries.some((item) => item.id === entry.id)) entries.push(entry);
      }
      subtitleTracks = entries.map((entry) => existing.get(entry.id) || makeTrack(entry));
      if (active && subtitleTracks.includes(active)) activeSubtitle = subtitleTracks.indexOf(active);
      context.loading = false;
      context.error = Boolean(data.failed && !subtitleTracks.length);
      if (!context.userChoice && subtitleTracks.length) {
        // Enable the default track automatically, matching uploaded videos.
        let index = subtitleTracks.findIndex((track) => track.preferred);
        if (index < 0) index = subtitleTracks.findIndex((track) => ["fa", "fas", "per"].includes(track.language.toLowerCase()));
        if (index < 0) index = 0;
        selectSubtitle(index);
      }
    } catch (error) {
      if (!current(context) || error.name === "AbortError") return;
      context.loading = false;
      context.error = true;
    }
    if (current(context)) renderSubtitleMenu();
  }

  async function loadWindow(context, track, windowIndex) {
    if (track.full) return;
    if (track.windows.has(windowIndex)) return;
    if (track.pending.has(windowIndex)) return track.pending.get(windowIndex);
    const request = (async () => {
      try {
        const data = await social(
          endpoint(context, `&track=${encodeURIComponent(track.linkId)}&window=${windowIndex}`),
          { signal: context.controller.signal },
        );
        if (!current(context)) return;
        if (data.full) {
          track.full = true;
          track.fullCues = data.cues || [];
          track.windows.clear();
        } else {
          track.windows.set(windowIndex, data.cues || []);
          while (track.windows.size > 6) {
            const oldest = [...track.windows.keys()].find((key) => key !== windowIndex);
            track.windows.delete(oldest);
          }
        }
        track.failures = 0;
        track.retryAt = 0;
      } catch (error) {
        if (!current(context) || error.name === "AbortError") return;
        track.failures += 1;
        track.retryAt = Date.now() + 5000 * track.failures;
        if (track.failures === 1 && subtitleTracks[activeSubtitle] === track) {
          showToast("Could not load subtitles", true);
        }
      } finally {
        track.pending.delete(windowIndex);
      }
      if (current(context) && subtitlesOn && subtitleTracks[activeSubtitle] === track) {
        updateCues(track);
        paintSubtitle();
      }
    })();
    track.pending.set(windowIndex, request);
    return request;
  }

  function updateCues(track) {
    if (track.full) {
      subtitleCues = track.fullCues;
      return;
    }
    const index = Math.floor(position() / WINDOW);
    subtitleCues = track.windows.get(index) || [];
  }

  function tick() {
    const context = state;
    if (!current(context) || !subtitlesOn || activeSubtitle < 0) return;
    const track = subtitleTracks[activeSubtitle];
    if (!track || !track.linkId) return;
    const time = position();
    const index = Math.floor(time / WINDOW);
    updateCues(track);
    if (!track.full && Date.now() >= track.retryAt && track.failures < 4) {
      if (!track.windows.has(index)) {
        loadWindow(context, track, index);
      } else if (time - index * WINDOW >= WINDOW - 20) {
        const duration = playbackDuration();
        if (!duration || (index + 1) * WINDOW < duration) {
          loadWindow(context, track, index + 1);
        }
      }
    }
    paintSubtitle();
  }

  async function select(index) {
    const context = state;
    const track = subtitleTracks[index];
    if (!current(context) || !track) return;
    subtitlesOn = true;
    activeSubtitle = index;
    track.failures = 0;
    track.retryAt = 0;
    updateCues(track);
    renderSubtitleMenu();
    paintSubtitle();
    await loadWindow(context, track, Math.floor(position() / WINDOW));
    if (current(context)) tick();
  }

  function add(entry, selectNow = false, data = null) {
    const context = state;
    if (!current(context)) return;
    context.added.push(entry);
    let index = subtitleTracks.findIndex((track) => track.linkId === entry.id);
    if (index < 0) {
      subtitleTracks.push(makeTrack(entry));
      index = subtitleTracks.length - 1;
    }
    const track = subtitleTracks[index];
    if (data && data.full) {
      track.full = true;
      track.fullCues = data.cues || [];
    }
    if (selectNow || (!context.userChoice && activeSubtitle < 0)) selectSubtitle(index);
    else renderSubtitleMenu();
  }

  async function upload(payload, context) {
    try {
      const data = await social(`/rooms/${encodeURIComponent(context.roomId)}/subtitles`, {
        method: "POST",
        body: JSON.stringify({ version: context.version, ...payload }),
        signal: context.controller.signal,
      });
      if (!current(context)) return;
      context.userChoice = true;
      add(data.track, true, data);
      document.getElementById("subs-menu").hidden = true;
    } catch (error) {
      if (current(context) && error.name !== "AbortError") {
        showToast(error.message || "Could not load subtitles", true);
      }
    }
  }

  function readFile(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result).split(",", 2)[1] || "");
      reader.onerror = () => reject(new Error("Could not read that subtitle file."));
      reader.readAsDataURL(file);
    });
  }

  function renderMenu(menu) {
    const context = state;
    if (!current(context)) return;
    if (context.loading || context.error) {
      const empty = [...menu.querySelectorAll("button")].find((button) => button.disabled && button.textContent === "No subtitles");
      if (empty) {
        empty.textContent = context.loading ? "Finding subtitles…" : "Retry finding subtitles";
        if (context.error) {
          empty.disabled = false;
          empty.addEventListener("click", () => discover(context));
        }
      }
    }
    if (!canInRoom("media")) return;
    const fileButton = document.createElement("button");
    fileButton.type = "button";
    fileButton.textContent = "Load subtitle file…";
    fileButton.addEventListener("click", () => {
      const input = document.createElement("input");
      input.type = "file";
      // Android file pickers may hide subtitle files with uncommon MIME types.
      if (!/Android/i.test(navigator.userAgent)) input.accept = ".srt,.vtt,.ass,.ssa,text/plain,text/vtt";
      input.hidden = true;
      document.body.appendChild(input);
      input.addEventListener("change", async () => {
        const file = input.files && input.files[0];
        input.remove();
        if (!file || !current(context)) return;
        if (file.size > 1024 * 1024) {
          showToast("Choose a subtitle file smaller than 1 MB.", true);
          return;
        }
        try {
          const content = await readFile(file);
          if (current(context)) await upload({ name: file.name, content }, context);
        } catch (error) {
          showToast(error.message, true);
        }
      }, { once: true });
      input.addEventListener("cancel", () => input.remove(), { once: true });
      input.click();
    });
    menu.appendChild(fileButton);

    const linkButton = document.createElement("button");
    linkButton.type = "button";
    linkButton.textContent = "Add subtitle link…";
    linkButton.addEventListener("click", () => {
      const form = document.createElement("form");
      form.className = "link-subtitle-form";
      const input = document.createElement("input");
      input.type = "url";
      input.required = true;
      input.placeholder = "https://…/subtitle.srt";
      input.setAttribute("aria-label", "Subtitle link");
      const submit = document.createElement("button");
      submit.type = "submit";
      submit.textContent = "Add subtitles";
      form.append(input, submit);
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (!current(context)) return;
        submit.disabled = true;
        await upload({ url: input.value.trim() }, context);
        submit.disabled = false;
      });
      linkButton.replaceWith(form);
      input.focus();
    });
    menu.appendChild(linkButton);
  }

  window.WatchLinkSubtitles = {
    start,
    clear,
    select,
    renderMenu,
    chose() { if (state) state.userChoice = true; },
    received(data) {
      if (state && data.roomId === state.roomId && data.sourceVersion === state.version) add(data.track);
    },
  };
})();

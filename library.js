/* Unified library, private playlists and collections, and shared room queues. */
(() => {
  const $ = (id) => document.getElementById(id);
  const TYPE = { movie: "Movie", series: "TV Show", season: "Season", episode: "Episode", video: "Video" };
  const SECTIONS = [
    ["overview", "Overview"],
    ["continue", "Continue Watching"],
    ["recent", "Recently Added"],
    ["playlists", "My Playlists"],
    ["collections", "My Collections"],
    ["movies", "Movies"],
    ["series", "TV Shows"],
    ["videos", "Other Videos"],
    ["later", "Watch Later"],
  ];
  let data = null;
  let media = new Map();
  let owner = null;
  let loading = false;
  let error = "";
  let requestId = 0;
  let section = "overview";
  let detail = null;
  let search = "";
  let sort = "title";
  let genre = "all";
  let layout = "grid";
  let seasonId = null;
  let root, content, queuePanel;
  let dialog, dialogError;
  let refreshTimer = null;
  let dragging = false;
  let queueSignature = "";
  let loadedPlayback = null;
  let lastProgress = 0;
  let endedKey = "";
  const imageCache = new Map();

  function el(tag, cls = "", value) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (value !== undefined && value !== null) node.textContent = String(value);
    return node;
  }

  function txt(tag, cls, value) {
    const node = el(tag, cls, value);
    node.dir = "auto";
    return node;
  }

  function icon(name) {
    const paths = {
      play: '<path d="m8 5 11 7-11 7z" fill="currentColor" stroke="none"/>',
      more: '<circle cx="5" cy="12" r="1.5" fill="currentColor"/><circle cx="12" cy="12" r="1.5" fill="currentColor"/><circle cx="19" cy="12" r="1.5" fill="currentColor"/>',
      plus: '<path d="M12 5v14M5 5v0M5 12h14"/>',
      list: '<path d="M4 6h12M4 12h12M4 18h8M18 15v6M15 18h6"/>',
      collection: '<rect x="3" y="7" width="14" height="14" rx="2"/><path d="M7 3h12a2 2 0 0 1 2 2v12"/>',
      film: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 4v16M17 4v16M3 9h4M3 15h4M17 9h4M17 15h4"/>',
      tv: '<rect x="3" y="6" width="18" height="13" rx="2"/><path d="m8 2 4 4 4-4M8 22h8"/>',
      grip: '<path d="M9 5h.01M15 5h.01M9 12h.01M15 12h.01M9 19h.01M15 19h.01" stroke-width="3"/>',
      up: '<path d="m6 15 6-6 6 6"/>',
      down: '<path d="m6 9 6 6 6-6"/>',
      close: '<path d="m6 6 12 12M18 6 6 18"/>',
      back: '<path d="m15 5-7 7 7 7"/>',
      next: '<path d="m5 5 10 7-10 7zM19 5v14"/>',
      shuffle: '<path d="M3 6h3c5 0 7 12 12 12h3M3 18h3c2 0 3.5-2 5-4M13 9c1.5-2 3-3 5-3h3M18 3l3 3-3 3M18 15l3 3-3 3"/>',
      check: '<path d="m5 12 4 4L19 6"/>',
      clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
      library: '<path d="M4 3h4v18H4zM10 3h4v18h-4zM16 4l4-1 3 17-4 1z"/>',
    };
    const span = el("span", "lib-icon");
    span.setAttribute("aria-hidden", "true");
    span.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${paths[name] || paths.film}</svg>`;
    return span;
  }

  function btn(label, action, cls = "", iconName = "") {
    const b = el("button", `lib-btn ${cls}`.trim());
    b.type = "button";
    if (iconName) b.append(icon(iconName));
    if (label) b.append(el("span", "", label));
    b.addEventListener("click", async (event) => {
      if (b.disabled) return;
      try {
        const result = action(event);
        if (result && typeof result.then === "function") {
          b.disabled = true;
          await result;
        }
      } catch (err) {
        report(err);
      } finally {
        if (b.hasAttribute("data-keep-disabled")) return;
        b.disabled = false;
      }
    });
    return b;
  }

  function iconBtn(name, label, action, cls = "") {
    const b = btn("", action, `lib-icon-btn ${cls}`.trim(), name);
    b.setAttribute("aria-label", label);
    b.title = label;
    return b;
  }

  function disable(b, value = true) {
    b.disabled = value;
    if (value) b.setAttribute("data-keep-disabled", "");
    else b.removeAttribute("data-keep-disabled");
    return b;
  }

  function report(err) {
    const message = (err && err.message) || "Something went wrong. Try again.";
    if (dialog && dialog.open && dialogError) {
      dialogError.textContent = message;
      dialogError.hidden = false;
      dialogError.scrollIntoView({ block: "nearest" });
    } else {
      showToast(message, false);
    }
  }

  const post = (path, body = {}) => social(path, { method: "POST", body: JSON.stringify(body) });
  const count = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
  const duration = (seconds) => wDuration(seconds) || "0 min";
  const updated = (time) => {
    const relative = wRelativeTime(Number(time || 0) * 1000);
    return relative === "Just now" ? "Updated just now" : `Updated ${relative}`;
  };
  const playable = (m) => m && ["movie", "episode", "video"].includes(m.type);
  const groups = (kind) => (data && data[kind]) || [];
  const getGroup = (kind, id) => groups(kind).find((g) => g.id === id);
  const children = (id) => [...media.values()].filter((m) => m.parentId === id).sort((a, b) =>
    ((a.number ?? 1e6) - (b.number ?? 1e6)) || a.title.localeCompare(b.title));

  function episodes(m) {
    if (!m) return [];
    if (m.type === "series") return children(m.id).filter((s) => s.type === "season").flatMap(episodes);
    if (m.type === "season") return children(m.id).filter((e) => e.type === "episode");
    return [m];
  }

  function nextUnfinished(m) {
    const list = episodes(m);
    const watched = list.filter((e) => e.progress.updatedAt && (e.progress.position > 0 || e.progress.completed));
    if (watched.length) {
      const last = watched.reduce((a, b) => a.progress.updatedAt >= b.progress.updatedAt ? a : b);
      if (!last.progress.completed) return last;
      const following = list.slice(list.indexOf(last) + 1).find((e) => !e.progress.completed);
      if (following) return following;
    }
    return list.find((e) => !e.progress.completed) || list[0] || null;
  }

  function episodeLabel(m) {
    if (!m || m.type !== "episode") return "";
    const season = media.get(m.parentId);
    return `${season ? `S${season.number ?? 0} ` : ""}E${m.number ?? 0}`;
  }

  function seriesOf(m) {
    if (!m) return null;
    if (m.type === "series") return m;
    if (m.type === "season") return media.get(m.parentId) || null;
    if (m.type === "episode") return seriesOf(media.get(m.parentId));
    return null;
  }

  function imageUrl(poster) {
    if (!poster || !session) return "";
    if (poster.startsWith("jellyfin:")) {
      return `${SERVER}/Items/${encodeURIComponent(poster.slice(9))}/Images/Primary?maxWidth=480&api_key=${encodeURIComponent(session.token)}`;
    }
    if (/^https?:\/\//i.test(poster)) return poster;
    return "";
  }

  function art(m, cls = "") {
    const title = (m && m.title) || "Watch";
    const box = el("span", `lib-art w-tone-${wTone((m && (m.id || m.mediaId)) || title)} ${cls}`.trim());
    const fallback = el("span", "lib-art-fallback");
    fallback.append(icon(m && ["series", "season", "episode"].includes(m.type) ? "tv" : "film"),
      txt("span", "lib-art-title", title));
    box.append(fallback);
    let poster = m && m.poster;
    if (!poster && m && m.type === "episode") {
      const series = seriesOf(m);
      poster = series && series.poster;
    }
    if (!poster) return box;
    const img = el("img");
    img.alt = "";
    img.loading = "lazy";
    img.decoding = "async";
    img.draggable = false;
    img.referrerPolicy = "no-referrer";
    img.addEventListener("load", () => { fallback.hidden = true; });
    img.addEventListener("error", () => { img.remove(); fallback.hidden = false; });
    if (poster.startsWith("image:")) {
      const id = poster.slice(6);
      if (!imageCache.has(id)) {
        const requestSession = session;
        imageCache.set(id, fetch(`${SOCIAL}/library/images/${encodeURIComponent(id)}`, {
          headers: { Authorization: authHeader(session.token) },
        }).then((r) => {
          if (!r.ok) throw new Error("Image unavailable");
          return r.blob();
        }).then((blob) => {
          if (session !== requestSession) throw new Error("Session changed");
          return URL.createObjectURL(blob);
        }).catch((err) => {
          imageCache.delete(id);
          throw err;
        }));
      }
      imageCache.get(id).then((url) => { img.src = url; }).catch(() => img.remove());
      box.append(img);
    } else {
      const url = imageUrl(poster);
      if (url) {
        img.src = url;
        box.append(img);
      }
    }
    return box;
  }

  function progressBar(m) {
    if (!m) return null;
    let ratio = 0;
    if (m.type === "series" || m.type === "season") {
      const list = episodes(m);
      if (list.length) ratio = list.filter((e) => e.progress.completed).length / list.length;
    } else if (m.progress) {
      const p = m.progress;
      ratio = p.completed ? 1 : (p.duration || m.duration) > 0 ? p.position / (p.duration || m.duration) : 0;
    }
    if (ratio <= 0) return null;
    const bar = el("span", "lib-progress");
    const fill = el("span");
    fill.style.width = `${Math.min(100, ratio * 100)}%`;
    bar.append(fill);
    bar.setAttribute("role", "progressbar");
    bar.setAttribute("aria-label", "Watch progress");
    bar.setAttribute("aria-valuemin", "0");
    bar.setAttribute("aria-valuemax", "100");
    bar.setAttribute("aria-valuenow", String(Math.round(ratio * 100)));
    return bar;
  }

  function progressText(m) {
    if (!m) return "";
    if (m.type === "series" || m.type === "season") {
      const list = episodes(m);
      return `${list.filter((e) => e.progress.completed).length} of ${list.length} episodes watched`;
    }
    const p = m.progress || {};
    if (p.completed) return "Watched";
    if (p.position > 0) {
      const total = p.duration || m.duration;
      return total > p.position ? `${duration(total - p.position)} left` : `${duration(p.position)} watched`;
    }
    return "";
  }

  function visible() {
    return Boolean(root && session && !screens.home.hidden && browseView === "library-section");
  }

  async function load(silent = false) {
    if (!session || session.guest) return;
    const requestSession = session;
    if (owner !== session.userId) {
      clearState();
      owner = session.userId;
    }
    const id = ++requestId;
    if (!data && !silent) {
      loading = true;
      render();
    }
    try {
      const importKey = `watch-library-history-imported:${session.userId}`;
      let imported = false;
      try { imported = localStorage.getItem(importKey) === "1"; } catch (_) { /* Storage unavailable. */ }
      if (!imported) {
        const history = readWatchHistory().filter((e) => e.kind === "library" || e.kind === "link").slice(0, 20);
        if (history.length) {
          try {
            await post("/library/import-history", { entries: history });
            localStorage.setItem(importKey, "1");
          } catch (_) {
            // The existing local history remains available on Home.
          }
        }
      }
      const result = await social("/library");
      if (session !== requestSession || id !== requestId) return;
      data = result;
      media = new Map(result.media.map((m) => [m.id, m]));
      error = "";
    } catch (err) {
      if (session !== requestSession || id !== requestId) return;
      error = err.message || "Could not load your library.";
    } finally {
      if (session === requestSession && id === requestId) {
        loading = false;
        if (!dragging) render();
        renderQueue(true);
      }
    }
  }

  function scheduleRefresh(delay = 250) {
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(() => {
      if (!session || session.guest) return;
      load(true);
    }, delay);
  }

  async function ensure() {
    if (!data || owner !== (session && session.userId)) await load();
    if (!data) throw new Error(error || "Could not load your library.");
  }

  async function mutate(path, body, message = "") {
    const requestSession = session;
    try {
      const result = await post(path, body);
      if (session === requestSession) await load(true);
      if (message) showToast(message, false);
      return result;
    } catch (err) {
      if (session === requestSession) await load(true);
      throw err;
    }
  }

  function closeDialog() {
    if (dialog && dialog.open) dialog.close();
  }

  function openDialog(title, build, cls = "") {
    closeDialog();
    if (!dialog) {
      dialog = el("dialog", "lib-dialog");
      dialog.id = "lib-dialog";
      dialog.setAttribute("aria-labelledby", "lib-dialog-title");
      document.body.append(dialog);
      dialog.addEventListener("click", (event) => {
        if (event.target !== dialog) return;
        const r = dialog.getBoundingClientRect();
        if (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom) closeDialog();
      });
      dialog.addEventListener("close", () => {
        if (!dialog.open) {
          dialog.replaceChildren();
          dialogError = null;
        }
      });
    }
    dialog.className = `lib-dialog ${cls}`.trim();
    dialog.replaceChildren();
    const head = el("header", "lib-dialog-head");
    const heading = txt("h2", "", title);
    heading.id = "lib-dialog-title";
    head.append(heading, iconBtn("close", "Close", closeDialog));
    dialogError = el("p", "lib-error");
    dialogError.hidden = true;
    dialogError.setAttribute("role", "alert");
    const body = el("div", "lib-dialog-body");
    dialog.append(head, dialogError, body);
    build(body);
    dialog.showModal();
    return body;
  }

  function menu(title, entries) {
    openDialog(title, (body) => {
      const list = el("div", "lib-menu");
      for (const entry of entries.filter(Boolean)) {
        const b = btn(entry.label, async () => {
          closeDialog();
          try { await entry.action(); }
          catch (err) { report(err); }
        }, `lib-menu-item ${entry.danger ? "lib-danger" : ""}`, entry.icon || "");
        list.append(b);
      }
      body.append(list);
    }, "lib-menu-dialog");
  }

  function confirmAction(title, message, label, action) {
    openDialog(title, (body) => {
      body.append(el("p", "lib-muted", message));
      const actions = el("div", "lib-actions lib-dialog-actions");
      actions.append(btn("Cancel", closeDialog), btn(label, async () => {
        await action();
        closeDialog();
      }, "lib-primary"));
      body.append(actions);
    });
  }

  function field(label, input, hint = "") {
    const wrap = el("label", "lib-field");
    wrap.append(el("span", "", label), input);
    if (hint) wrap.append(el("small", "lib-muted", hint));
    return wrap;
  }

  function input(type = "text", value = "", attrs = {}) {
    const node = el(type === "textarea" ? "textarea" : "input");
    if (type !== "textarea") node.type = type;
    node.value = value ?? "";
    if (["text", "textarea", "search"].includes(type)) node.dir = "auto";
    for (const [key, val] of Object.entries(attrs)) {
      if (key === "required") node.required = Boolean(val);
      else node.setAttribute(key, val);
    }
    return node;
  }

  function select(options, value = "", label = "") {
    const node = el("select");
    for (const option of options) {
      const [val, name] = Array.isArray(option) ? option : [option, option];
      const o = el("option", "", name);
      o.value = val;
      node.append(o);
    }
    node.value = value ?? "";
    if (label) node.setAttribute("aria-label", label);
    return node;
  }

  function checkbox(label, checked, change) {
    const wrap = el("label", "lib-check");
    const box = input("checkbox");
    box.checked = Boolean(checked);
    if (change) box.addEventListener("change", async () => {
      box.disabled = true;
      try { await change(box.checked); }
      catch (err) {
        box.checked = !box.checked;
        report(err);
      } finally { box.disabled = false; }
    });
    wrap.append(box, el("span", "", label));
    return { wrap, box };
  }

  function formSubmit(form, label) {
    const actions = el("div", "lib-actions lib-dialog-actions");
    const save = el("button", "lib-btn lib-primary", label);
    save.type = "submit";
    actions.append(btn("Cancel", closeDialog), save);
    form.append(actions);
    return save;
  }

  function bindForm(form, save, action) {
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (save.disabled) return;
      save.disabled = true;
      if (dialogError) dialogError.hidden = true;
      try { await action(); }
      catch (err) { report(err); }
      finally { save.disabled = false; }
    });
  }

  function empty(title, description, actions = [], iconName = "library") {
    const box = el("div", "lib-empty");
    box.append(icon(iconName), el("h3", "", title), el("p", "", description));
    if (actions.length) {
      const row = el("div", "lib-actions");
      row.append(...actions);
      box.append(row);
    }
    return box;
  }

  function heading(title, actionLabel, action) {
    const row = el("div", "lib-section-head");
    row.append(el("h2", "", title));
    if (actionLabel) row.append(btn(actionLabel, action, "lib-ghost"));
    return row;
  }

  function go(next) {
    section = next;
    detail = null;
    seasonId = null;
    search = "";
    genre = "all";
    render();
    window.scrollTo(0, 0);
  }

  function openDetail(kind, id) {
    closeDialog();
    detail = { kind, id };
    seasonId = null;
    if (browseView !== "library-section" || screenName !== "home") {
      navigateBrowse("library-section");
      detail = { kind, id };
    }
    render();
    window.scrollTo(0, 0);
  }

  function openMedia(m) {
    if (!m) return;
    if (m.type === "series") return openDetail("series", m.id);
    if (m.type === "season") {
      openDetail("series", m.parentId);
      seasonId = m.id;
      render();
      return;
    }
    mediaDetails(m);
  }

  function mediaCard(m, extra = []) {
    const card = el("article", "lib-card");
    card.dataset.mediaId = m.id;
    const open = btn("", () => openMedia(m), "lib-card-open");
    open.setAttribute("aria-label", `View ${m.title}`);
    open.append(art(m));
    const badge = el("span", "lib-badge", m.type === "series" ? count(children(m.id).length, "season") :
      m.duration ? duration(m.duration) : TYPE[m.type]);
    open.append(badge);
    if (!m.available) open.append(el("span", "lib-badge lib-badge-left", "Unavailable"));
    else if (m.progress && m.progress.completed) {
      const done = el("span", "lib-badge lib-badge-left lib-watched");
      done.append(icon("check"), el("span", "", "Watched"));
      open.append(done);
    }
    const bar = progressBar(m);
    if (bar) open.append(bar);

    const quick = el("div", "lib-quick");
    const play = iconBtn("play", `Play ${m.title}`, () => playMedia(m), "lib-quick-play");
    disable(play, !m.available || !episodes(m).length);
    quick.append(play);
    const more = iconBtn("more", `More actions for ${m.title}`, () => mediaMenu(m, extra), "lib-more");
    const cover = el("div", "lib-card-cover");
    cover.append(open, quick, more);

    const body = el("div", "lib-card-body");
    const title = btn(m.title, () => openMedia(m), "lib-card-title");
    title.dir = "auto";
    title.title = m.title;
    const series = m.type === "episode" ? seriesOf(m) : null;
    const meta = [
      series ? `${series.title} · ${episodeLabel(m)}` : TYPE[m.type],
      m.year || "",
      ...(m.genres || []).slice(0, 1),
    ].filter(Boolean).join(" · ");
    body.append(title, txt("p", "lib-meta", meta));
    const progress = progressText(m);
    if (progress && !m.progress.completed) body.append(el("p", "lib-meta", progress));
    card.append(cover, body);
    return card;
  }

  function mediaGrid(items, extra = () => []) {
    const grid = el("div", `lib-grid ${layout === "list" ? "lib-list-layout" : ""}`);
    for (const m of items) grid.append(mediaCard(m, extra(m)));
    return grid;
  }

  function mediaMenu(m, extra = []) {
    const entries = [
      { label: "View details", icon: "film", action: () => openMedia(m) },
      { label: "Add to playlist", icon: "list", action: () => chooseGroup("playlists", { mediaIds: [m.id] }) },
    ];
    if (["movie", "series", "video"].includes(m.type)) {
      entries.push({ label: "Add to collection", icon: "collection", action: () => chooseGroup("collections", { mediaIds: [m.id] }) });
    }
    const later = groups("playlists").find((p) => p.watchLater);
    if (later) {
      const existing = later.items.find((e) => e.mediaId === m.id);
      entries.push({
        label: existing ? "Remove from Watch Later" : "Save to Watch Later",
        icon: "clock",
        action: () => existing
          ? groupAction(later, "remove", { entryId: existing.id }, "Removed from Watch Later")
          : groupAction(later, "add", { mediaIds: [m.id] }, "Saved to Watch Later"),
      });
    }
    entries.push({ label: "Add to room queue", icon: "plus", action: () => addQueue({ mediaIds: [m.id] }) });
    if (playable(m)) {
      entries.push({
        label: m.progress.completed ? "Mark as unwatched" : "Mark as watched",
        icon: "check", action: () => mark(m, !m.progress.completed),
      });
    }
    entries.push({ label: "Edit details", icon: "film", action: () => editMedia(m) });
    entries.push(...extra);
    if (m.sourceKind !== "library") {
      entries.push({
        label: "Remove from my library", danger: true,
        action: () => confirmAction("Remove media", `Remove “${m.title}” from your library, playlists, and collections?`,
          "Remove", async () => {
            await mutate(`/library/media/${encodeURIComponent(m.id)}`, { action: "delete" }, "Removed from your library");
            if (detail && detail.id === m.id) go("overview");
          }),
      });
    }
    menu(m.title, entries);
  }

  async function mark(m, completed) {
    await mutate("/library/progress", {
      mediaId: m.id, position: 0, duration: m.duration || 0, completed,
    }, completed ? "Marked as watched" : "Marked as unwatched");
  }

  function mediaDetails(m) {
    openDialog(m.title, (body) => {
      const hero = el("div", "lib-detail-dialog");
      hero.append(art(m, "lib-detail-poster"));
      const info = el("div", "lib-detail-info");
      info.append(el("p", "lib-eyebrow", m.type === "episode" ?
        `${(seriesOf(m) || {}).title || "TV Show"} · ${episodeLabel(m)}` : TYPE[m.type]));
      info.append(el("p", "lib-meta", [m.year, m.duration ? duration(m.duration) : ""].filter(Boolean).join(" · ")));
      info.append(txt("p", "lib-description", m.description || "No description is available."));
      const tags = el("div", "lib-tags");
      for (const tag of [...m.genres, ...m.tags]) tags.append(txt("span", "lib-tag", tag));
      info.append(tags);
      const bar = progressBar(m);
      if (bar) info.append(bar, el("p", "lib-meta", progressText(m)));
      if (!m.available) info.append(el("p", "lib-error", "This uploaded video is no longer available."));
      hero.append(info);
      body.append(hero);

      const actions = el("div", "lib-actions");
      const resume = m.progress.position > 0 && !m.progress.completed;
      const selection = m.type === "episode" ? { mediaIds: [m.id], series: true } : { mediaIds: [m.id] };
      if (resume) actions.append(disable(btn("Resume", () => startPlayback({ ...selection, resume: true }, m.title), "lib-primary", "play"), !m.available));
      actions.append(disable(btn(resume ? "Play from beginning" : "Play", () => startPlayback(selection, m.title),
        resume ? "" : "lib-primary", "play"), !m.available));
      actions.append(
        btn("Add to playlist", () => chooseGroup("playlists", { mediaIds: [m.id] }), "", "list"),
      );
      if (["movie", "series", "video"].includes(m.type)) {
        actions.append(btn("Add to collection", () => chooseGroup("collections", { mediaIds: [m.id] }), "", "collection"));
      }
      actions.append(btn("Add to room queue", () => addQueue({ mediaIds: [m.id] }), "", "plus"));
      body.append(actions);
      const secondary = el("div", "lib-actions lib-separated");
      secondary.append(
        btn(m.progress.completed ? "Mark as unwatched" : "Mark as watched", async () => {
          await mark(m, !m.progress.completed);
          mediaDetails(media.get(m.id));
        }, "lib-ghost", "check"),
        btn("Edit details", () => editMedia(m), "lib-ghost"),
      );
      if (m.type === "episode") {
        const series = seriesOf(m);
        if (series) secondary.append(btn("View TV show", () => openMedia(series), "lib-ghost", "tv"));
      }
      body.append(secondary);
    }, "lib-wide-dialog");
  }

  async function createRoom(name) {
    let roomName = String(name || "Watch together").trim().slice(0, 40);
    if (roomName.length < 2) roomName = "Watch together";
    const created = await social("/rooms", { method: "POST", body: JSON.stringify({ name: roomName }) });
    if (room && room.id !== created.room.id) {
      saveWatchHistory(true);
      releaseCurrentRoom();
    }
    room = created.room;
    return created.room;
  }

  async function queueRequest(roomId, payload, open = false) {
    if (!room || room.id !== roomId || !canInRoom("media")) {
      throw new Error("You can’t change this room’s queue.");
    }
    const selection = { roomId, payload: { queueStart: true }, version: null };
    if (open) pendingSourceSelections.push(selection);
    try {
      const result = await post(`/rooms/${encodeURIComponent(roomId)}/queue`, payload);
      if (result.room && room && room.id === roomId) {
        if (open) selection.version = result.room.sourceVersion;
        await enterRoom(result.room);
        if (open && room && room.id === roomId && screenName !== "player") show("player");
      }
      return result;
    } finally {
      if (open) setTimeout(() => removeSourceSelection(selection), 0);
    }
  }

  async function startPlayback(payload, title) {
    await ensure();
    const launch = async (newRoom) => {
      if (newRoom || !room) await createRoom(title);
      const target = room.id;
      const q = room.queue;
      await queueRequest(target, {
        action: "start", ...payload,
        version: q ? q.version : 0,
      }, true);
      closeDialog();
    };
    if (!room) {
      await launch(true);
      return;
    }
    if (!canInRoom("media")) {
      openDialog("Play in a new room", (body) => {
        body.append(el("p", "lib-muted", "The host has restricted media changes. Creating a new room leaves this one."),
          btn("Create room and play", () => launch(true), "lib-primary", "play"));
      });
      return;
    }
    const hasQueue = room.queue && room.queue.items.length;
    if (!room.source && !hasQueue) {
      await launch(false);
      return;
    }
    openDialog("Watch together", (body) => {
      body.append(el("p", "lib-muted",
        `Starting “${title}” in ${room.name} replaces the current video and shared queue for everyone in that room.`));
      const choices = el("div", "lib-menu");
      choices.append(
        btn(`Play in ${room.name}`, () => launch(false), "lib-primary", "play"),
        btn("Create a new room", () => launch(true), "", "plus"),
        btn("Add to current room queue", () => addQueue(stripStart(payload)), "", "list"),
      );
      body.append(choices, el("p", "lib-muted lib-small", "Creating a new room leaves your current room."));
    });
  }

  function stripStart(payload) {
    const result = {};
    for (const key of ["playlistId", "collectionId", "mediaIds"]) {
      if (payload[key]) result[key] = payload[key];
    }
    return result;
  }

  async function addQueue(payload) {
    if (room && !canInRoom("media")) {
      showToast("The host has restricted queue changes.", false);
      return;
    }
    if (!room) {
      await ensure();
      openDialog("Choose a room", (body) => {
        body.append(el("p", "lib-muted", "Create a room to start a shared queue."));
        body.append(btn("Create room and play", async () => {
          closeDialog();
          const first = payload.mediaIds && media.get(payload.mediaIds[0]);
          const group = payload.playlistId ? getGroup("playlists", payload.playlistId) :
            payload.collectionId ? getGroup("collections", payload.collectionId) : null;
          await startPlayback(payload, (group && group.name) || (first && first.title) || "Watch together");
        }, "lib-primary", "play"));
      });
      return;
    }
    const result = await queueRequest(room.id, { action: "add", ...stripStart(payload) });
    closeDialog();
    showToast(result.added ? `Added ${count(result.added, "item")} to the shared queue` : "Already in the shared queue", false);
  }

  function playMedia(m, resume = false) {
    if (m.type === "series" || m.type === "season") {
      return startPlayback({ mediaIds: [m.id], series: true, resume: true }, m.title);
    }
    if (m.type === "episode") {
      return startPlayback({ mediaIds: [m.id], series: true, resume }, m.title);
    }
    return startPlayback({ mediaIds: [m.id], resume }, m.title);
  }

  async function groupAction(g, action, values = {}, message = "") {
    return mutate(`/library/${g.kind}/${encodeURIComponent(g.id)}`, { action, ...values }, message);
  }

  async function chooseGroup(kind, selection) {
    await ensure();
    const singular = kind === "playlists" ? "playlist" : "collection";
    openDialog(`Add to ${singular}`, (body) => {
      const list = el("div", "lib-menu");
      for (const g of groups(kind)) {
        const b = btn("", async () => {
          const result = await groupAction(g, "add", selection);
          closeDialog();
          showToast(result.added ? `Added to ${g.name}` : `Already in ${g.name}`, false);
        }, "lib-picker-row");
        b.append(groupCover(g, "lib-picker-cover"));
        const copy = el("span", "lib-row-copy");
        copy.append(txt("strong", "", g.name), el("small", "lib-muted", count(g.count, "item")));
        b.append(copy);
        list.append(b);
      }
      if (!groups(kind).length) list.append(el("p", "lib-muted", `You haven't created any ${kind} yet.`));
      body.append(list);
      const form = el("form", "lib-inline-form");
      const name = input("text", "", { maxlength: 80, required: true, placeholder: `New ${singular} name`, "aria-label": `New ${singular} name` });
      const save = el("button", "lib-btn lib-primary", "Create and add");
      save.type = "submit";
      form.append(name, save);
      bindForm(form, save, async () => {
        await mutate(`/library/${kind}`, { name: name.value, ...selection }, `Created ${singular}`);
        closeDialog();
      });
      body.append(form);
    });
  }

  function groupCover(g, cls = "") {
    const box = el("span", `lib-group-cover ${cls}`.trim());
    if (g.cover) {
      box.append(art({ id: g.id, title: g.name, poster: g.cover }));
    } else if (g.covers.length) {
      const mosaic = el("span", `lib-mosaic lib-mosaic-${Math.min(4, g.covers.length)}`);
      for (const c of g.covers) {
        const m = media.get(c.mediaId);
        mosaic.append(art(m || { id: c.mediaId, title: c.title, poster: c.poster }));
      }
      box.append(mosaic);
    } else {
      const blank = el("span", "lib-cover-empty");
      blank.append(icon(g.kind === "playlists" ? "list" : "collection"));
      box.append(blank);
    }
    return box;
  }

  function groupCard(g) {
    const card = el("article", "lib-card lib-group-card");
    card.dataset.groupId = g.id;
    const open = btn("", () => openDetail(g.kind, g.id), "lib-card-open");
    open.setAttribute("aria-label", `Open ${g.name}`);
    open.append(groupCover(g));
    const cover = el("div", "lib-card-cover");
    cover.append(open, iconBtn("more", `More actions for ${g.name}`, () => groupMenu(g), "lib-more"));
    const body = el("div", "lib-card-body");
    body.append(btn(g.name, () => openDetail(g.kind, g.id), "lib-card-title"));
    body.append(el("p", "lib-meta", g.kind === "playlists"
      ? `${count(g.count, "item")} · ${duration(g.duration)}`
      : `Collection · ${count(g.count, "item")}`));
    body.append(el("p", "lib-meta", updated(g.updatedAt)));
    if (g.kind === "playlists" && g.playableCount && g.completed) {
      const bar = el("span", "lib-progress lib-progress-inline");
      const fill = el("span");
      fill.style.width = `${g.completed / g.playableCount * 100}%`;
      bar.append(fill);
      body.append(bar);
    }
    card.append(cover, body);
    return card;
  }

  function groupGrid(list) {
    const grid = el("div", "lib-grid lib-group-grid");
    for (const g of list) grid.append(groupCard(g));
    return grid;
  }

  function groupMenu(g) {
    const isPlaylist = g.kind === "playlists";
    const selection = isPlaylist ? { playlistId: g.id } : { collectionId: g.id };
    const entries = [
      { label: "Open", action: () => openDetail(g.kind, g.id) },
      { label: "Add media", icon: "plus", action: () => pickMedia(g) },
    ];
    if (g.count) {
      entries.push({ label: "Add to room queue", icon: "list", action: () => addQueue(selection) });
      if (!isPlaylist) entries.push({ label: "Add entire collection to playlist", icon: "list",
        action: () => chooseGroup("playlists", { collectionId: g.id }) });
    }
    entries.push({ label: "Rename and edit cover", action: () => editGroup(g.kind, g) });
    entries.push({
      label: `Delete ${isPlaylist ? "playlist" : "collection"}`, danger: true,
      action: () => confirmAction(`Delete ${isPlaylist ? "playlist" : "collection"}`,
        `Delete “${g.name}”? The media and any active room queues will remain unchanged.`,
        "Delete", async () => {
          await groupAction(g, "delete", {}, `${isPlaylist ? "Playlist" : "Collection"} deleted`);
          if (detail && detail.id === g.id) go(isPlaylist ? "playlists" : "collections");
          else if (section === "later") go("playlists");
        }),
    });
    menu(g.name, entries);
  }

  async function uploadImage(file) {
    if (!file.type.startsWith("image/")) throw new Error("Choose an image file.");
    const bitmap = await createImageBitmap(file);
    try {
      const scale = Math.min(1, 1000 / Math.max(bitmap.width, bitmap.height));
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(bitmap.width * scale));
      canvas.height = Math.max(1, Math.round(bitmap.height * scale));
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = "#111115";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      const result = await post("/library/images", { image: canvas.toDataURL("image/jpeg", 0.86) });
      return result.image;
    } finally {
      bitmap.close();
    }
  }

  function imageEditor(initial, choices = []) {
    const wrap = el("div", "lib-image-editor");
    let value = initial || "";
    const preview = el("div", "lib-image-preview");
    const controls = el("div", "lib-image-controls");
    const url = input("url", /^https?:/i.test(value) ? value : "", { placeholder: "https://example.com/poster.jpg" });
    const file = input("file", "", { accept: "image/*" });
    const paint = () => preview.replaceChildren(art({ id: "preview", title: "Cover", poster: value }));
    url.addEventListener("input", () => { value = url.value.trim(); paint(); });
    if (choices.length) {
      const choice = select([["", "Choose artwork from an item"], ...choices.map((m) => [m.id, m.title])], "", "Choose cover artwork");
      choice.addEventListener("change", () => {
        const m = media.get(choice.value);
        if (!m) return;
        value = m.poster || "";
        if (!value) {
          // Use an uploaded image or URL when the selected item has no artwork.
          showToast("This item has no poster. Upload an image or enter an image address.", false);
        }
        url.value = "";
        paint();
      });
      controls.append(field("Cover artwork", choice));
    }
    controls.append(field("Image address", url));
    const upload = btn("Upload image", () => file.click(), "lib-small-btn");
    file.hidden = true;
    file.addEventListener("change", async () => {
      if (!file.files[0]) return;
      upload.disabled = true;
      wrap.dataset.uploading = "1";
      try {
        value = await uploadImage(file.files[0]);
        url.value = "";
        paint();
      } catch (err) { report(err); }
      finally {
        upload.disabled = false;
        delete wrap.dataset.uploading;
        file.value = "";
      }
    });
    const row = el("div", "lib-actions");
    row.append(upload, file, btn("Remove image", () => { value = ""; url.value = ""; paint(); }, "lib-ghost lib-small-btn"));
    controls.append(row);
    wrap.append(preview, controls);
    paint();
    return {
      wrap,
      value() {
        if (wrap.dataset.uploading) throw new Error("Wait for the image upload to finish.");
        return value;
      },
    };
  }

  function editGroup(kind, g = null) {
    const singular = kind === "playlists" ? "playlist" : "collection";
    openDialog(g ? `Edit ${singular}` : `New ${singular}`, (body) => {
      const form = el("form", "lib-form");
      const name = input("text", g ? g.name : "", { maxlength: 80, required: true });
      const description = input("textarea", g ? g.description : "", { maxlength: 1000, rows: 3 });
      form.append(field("Name", name), field("Description", description));
      let cover = null;
      if (g) {
        const choices = g.items.map((e) => media.get(e.mediaId)).filter(Boolean);
        cover = imageEditor(g.cover, choices);
        form.append(cover.wrap);
      }
      if (!g && kind === "playlists") {
        const suggestions = el("div", "lib-tags");
        for (const suggestion of ["My Favorites", "Movies to Watch", "Weekend Movies", "Anime"]) {
          suggestions.append(btn(suggestion, () => { name.value = suggestion; name.focus(); }, "lib-chip"));
        }
        form.append(suggestions);
      }
      const save = formSubmit(form, g ? "Save changes" : `Create ${singular}`);
      bindForm(form, save, async () => {
        if (g) {
          await groupAction(g, "update", {
            name: name.value, description: description.value,
            coverUrl: cover.value(), coverMediaId: null,
          }, "Changes saved");
          closeDialog();
        } else {
          const result = await mutate(`/library/${kind}`, { name: name.value, description: description.value });
          closeDialog();
          section = kind;
          openDetail(kind, result.group.id);
        }
      });
      body.append(form);
    });
  }

  function sourceLabel(m) {
    if (!m) return "";
    if (m.sourceKind === "downloaded") return "On the server";
    if (m.sourceKind === "upload") return "Uploaded";
    if (m.sourceKind === "link") return "Link";
    if (m.sourceKind === "library") return "Library";
    return "";
  }

  function downloadedLibraryId(mediaId) {
    for (const item of media.values()) {
      if (item.sourceKind === "downloaded" && item.sourceId === mediaId) return item.id;
    }
    return "";
  }

  async function saveDownloaded(mediaId) {
    const existingId = downloadedLibraryId(mediaId);
    if (existingId) return existingId;
    const result = await post("/library/media", { type: "video", downloadedId: mediaId });
    return result.media.id;
  }

  function pickMedia(g) {
    openDialog(`Add media to ${g.name}`, (body) => {
      const query = input("search", "", { placeholder: "Search your library or server", "aria-label": "Search media to add" });
      const list = el("div", "lib-picker-list");
      const selected = new Set();
      const saved = new Set();
      const existing = new Set(g.items.map((e) => e.mediaId));
      const link = input("url", "", { placeholder: "https://example.com/video.mp4", "aria-label": "Video link" });
      const status = el("p", "lib-muted");
      status.hidden = true;
      const syncAdd = () => disable(add, !(selected.size || saved.size || link.value.trim()));
      const add = btn("Add selected", async () => {
        const mediaIds = [...selected];
        try {
          for (const mediaId of saved) mediaIds.push(await saveDownloaded(mediaId));
          const url = link.value.trim();
          if (url) {
            const created = await post("/library/media", { type: "video", url });
            mediaIds.push(created.media.id);
          }
          if (!mediaIds.length) return;
          const result = await groupAction(g, "add", { mediaIds });
          closeDialog();
          showToast(`Added ${count(result.added, "item")} to ${g.name}`, false);
        } catch (err) {
          report(err);
          syncAdd();
        }
      }, "lib-primary");
      disable(add);
      const candidates = [...media.values()].filter((m) => {
        if (g.kind === "collections") return ["movie", "series", "video"].includes(m.type);
        return m.type !== "season";
      }).sort((a, b) => a.title.localeCompare(b.title));

      const paint = () => {
        const q = wNormalize(query.value);
        list.replaceChildren();
        if (g.kind === "playlists") {
          for (const item of (data && data.downloaded) || []) {
            if (downloadedLibraryId(item.mediaId)) continue;
            if (q && !wNormalize(item.title).includes(q)) continue;
            const row = el("label", "lib-picker-row");
            const box = input("checkbox");
            box.checked = saved.has(item.mediaId);
            box.addEventListener("change", () => {
              if (box.checked) saved.add(item.mediaId); else saved.delete(item.mediaId);
              syncAdd();
            });
            const copy = el("span", "lib-row-copy");
            copy.append(txt("strong", "", item.title), el("small", "lib-muted",
              ["On the server", item.duration ? duration(item.duration) : ""].filter(Boolean).join(" · ")));
            row.append(box, art({ id: item.mediaId, title: item.title }, "lib-thumb"), copy);
            list.append(row);
          }
        }
        for (const m of candidates) {
          if (q && !matches(m, q)) continue;
          const already = existing.has(m.id);
          const row = el("label", `lib-picker-row ${already ? "is-disabled" : ""}`);
          const box = input("checkbox");
          box.checked = selected.has(m.id);
          box.disabled = already;
          box.addEventListener("change", () => {
            if (box.checked) selected.add(m.id); else selected.delete(m.id);
            syncAdd();
          });
          const copy = el("span", "lib-row-copy");
          copy.append(txt("strong", "", m.title), el("small", "lib-muted",
            already ? "Already added" : [TYPE[m.type], episodeLabel(m), sourceLabel(m),
              m.duration ? duration(m.duration) : ""].filter(Boolean).join(" · ")));
          row.append(box, art(m, "lib-thumb"), copy);
          list.append(row);
        }
        if (!list.children.length) list.append(el("p", "lib-muted", "No matching media."));
      };
      query.addEventListener("input", paint);
      link.addEventListener("input", syncAdd);
      paint();
      const save = btn("Save on server", async () => {
        const url = link.value.trim();
        if (!url || !session) return;
        save.disabled = true;
        status.hidden = false;
        status.textContent = "Saving on the server…";
        try {
          const response = await fetch("/downloader/api/downloads", {
            method: "POST",
            headers: { Authorization: `Bearer ${session.token}`, "Content-Type": "application/json" },
            body: JSON.stringify({ url }),
          });
          const started = await response.json().catch(() => null);
          const jobId = started && (started.id || started.media_id);
          if (!response.ok || !jobId) {
            const detail = started && started.error;
            throw new Error((typeof detail === "string" ? detail : detail && detail.message)
              || "Could not save that link on the server.");
          }
          for (let i = 0; i < 1800; i += 1) {
            await new Promise((resolve) => setTimeout(resolve, 4000));
            const progressUrl = room
              ? `/downloader/api/progress?room=${encodeURIComponent(room.id)}`
              : "/downloader/api/progress";
            const progress = await fetch(progressUrl, { headers: { Authorization: `Bearer ${session.token}` } });
            const progressData = await progress.json().catch(() => null);
            if (!progress.ok) throw new Error("Could not check the save progress.");
            const job = progressData && Array.isArray(progressData.items)
              ? progressData.items.find((item) => item.id === jobId || item.media_id === jobId)
              : null;
            if (!job) continue;
            if (job.status === "failed") throw new Error("Could not save that link on the server.");
            if (job.status === "completed" && job.media_id) {
              const mediaId = await saveDownloaded(job.media_id);
              await groupAction(g, "add", { mediaIds: [mediaId] });
              closeDialog();
              showToast(`Saved on the server and added to ${g.name}`, false);
              return;
            }
            const pct = Number.isFinite(Number(job.progress_percent))
              ? Math.min(100, Math.round(Number(job.progress_percent))) : 0;
            status.textContent = `Saving on the server · ${pct}%`;
          }
          throw new Error("Saving on the server is taking too long. Open this playlist and try again.");
        } catch (err) {
          status.textContent = err.message || "Could not save that link on the server.";
          report(err);
        } finally {
          save.disabled = false;
        }
      });
      const actions = el("div", "lib-actions lib-dialog-actions");
      if (g.kind === "playlists") actions.append(btn("Cancel", closeDialog), save, add);
      else actions.append(btn("Cancel", closeDialog), add);
      body.append(query, list);
      if (g.kind === "playlists") body.append(field("Video link", link), status);
      body.append(actions);
    }, "lib-wide-dialog");
  }

  function editMedia(m = null, defaults = {}) {
    openDialog(m ? "Edit media details" : "Add to library", (body) => {
      const form = el("form", "lib-form");
      const type = select(Object.entries(TYPE), m ? m.type : defaults.type || "movie");
      const title = input("text", m ? m.title : "", { maxlength: 200, required: true });
      const description = input("textarea", m ? m.description : "", { maxlength: 4000, rows: 3 });
      const sourceMode = select([
        ["link", "Direct video link"],
        ["existing", "Existing library video"],
        ...(room && room.source && ["library", "link", "upload", "downloaded"].includes(room.source.kind)
          ? [["room", "Current room video"]] : []),
      ], "link");
      const link = input("url", "", { placeholder: "https://example.com/video.mp4" });
      const existing = select([["", "Choose a video"], ...[...media.values()].filter(playable)
        .sort((a, b) => a.title.localeCompare(b.title)).map((x) => [x.id, x.title])]);
      const sourceBox = el("div", "lib-form-section");
      const linkField = field("Direct video link", link);
      const existingField = field("Library video", existing);
      sourceBox.append(field("Video source", sourceMode), linkField, existingField);

      const parent = select([]);
      const parentField = field("Parent", parent);
      const number = input("number", m && m.number != null ? m.number : "", { min: 0, max: 100000, step: 1 });
      const numberField = field("Number", number);
      const year = input("number", m && m.year || "", { min: 1870, max: 2200, step: 1 });
      const minutes = input("number", m && m.duration ? Math.round(m.duration * 100) / 100 : "", { min: 0, step: "any" });
      const genres = input("text", m ? m.genres.join(", ") : "", { placeholder: "Drama, Comedy" });
      const tags = input("text", m ? m.tags.join(", ") : "", { placeholder: "Weekend, Family" });
      const poster = imageEditor(m ? m.poster : "");

      const paintParent = () => {
        const kind = type.value;
        const container = kind === "series" || kind === "season";
        sourceBox.hidden = Boolean(m) || container;
        linkField.hidden = sourceMode.value !== "link";
        existingField.hidden = sourceMode.value !== "existing";
        link.required = !sourceBox.hidden && sourceMode.value === "link";
        existing.required = !sourceBox.hidden && sourceMode.value === "existing";
        const needsParent = kind === "season" || kind === "episode";
        parentField.hidden = !needsParent;
        numberField.hidden = !needsParent;
        minutesField.hidden = container;
        parent.required = needsParent;
        const previous = parent.value || (m && m.parentId) || defaults.parentId || "";
        const parents = [...media.values()].filter((x) => x.type === (kind === "season" ? "series" : "season"));
        parent.replaceChildren();
        const blank = el("option", "", kind === "season" ? "Choose a TV show" : "Choose a season");
        blank.value = "";
        parent.append(blank);
        for (const p of parents.sort((a, b) => a.title.localeCompare(b.title))) {
          const series = p.type === "season" ? media.get(p.parentId) : null;
          const option = el("option", "", series ? `${series.title} · ${p.title}` : p.title);
          option.value = p.id;
          parent.append(option);
        }
        parent.value = parents.some((p) => p.id === previous) ? previous : "";
        parentField.firstChild.textContent = kind === "season" ? "TV show" : "Season";
        numberField.firstChild.textContent = kind === "season" ? "Season number" : "Episode number";
      };

      const grid = el("div", "lib-form-grid");
      const minutesField = field("Duration (seconds)", minutes, "Filled automatically when the video is played.");
      grid.append(field("Media type", type), field("Release year", year), parentField, numberField,
        minutesField, field("Genres", genres, "Separate with commas."), field("Tags", tags, "Separate with commas."));
      form.append(sourceBox, field("Title", title), grid, field("Description", description), poster.wrap);
      if (m && m.sourceKind === "library") {
        form.append(el("p", "lib-muted lib-small", "These details are saved to your personal library."));
      }
      type.addEventListener("change", paintParent);
      sourceMode.addEventListener("change", paintParent);
      existing.addEventListener("change", () => {
        const x = media.get(existing.value);
        if (x && !title.value) title.value = x.title;
      });
      paintParent();

      const split = (value) => [...new Set(value.split(",").map((x) => x.trim()).filter(Boolean))];
      const save = formSubmit(form, m ? "Save changes" : "Add to library");
      bindForm(form, save, async () => {
        const payload = {
          type: type.value, title: title.value, description: description.value,
          poster: poster.value(), year: year.value === "" ? null : Number(year.value),
          duration: minutes.value === "" ? 0 : Number(minutes.value),
          parentId: ["season", "episode"].includes(type.value) ? parent.value : null,
          number: ["season", "episode"].includes(type.value) && number.value !== "" ? Number(number.value) : null,
          genres: split(genres.value), tags: split(tags.value),
        };
        let result;
        if (m) {
          result = await mutate(`/library/media/${encodeURIComponent(m.id)}`, payload, "Media details saved");
        } else {
          if (!["series", "season"].includes(type.value)) {
            if (sourceMode.value === "existing") payload.mediaId = existing.value;
            else if (sourceMode.value === "room") {
              if (!room) throw new Error("Join a room first.");
              payload.fromRoom = room.id;
              payload.edit = true;
            } else payload.url = link.value.trim();
          }
          result = await mutate("/library/media", payload);
          if (result.existing) showToast("This video is already in your library.", false);
          else showToast("Added to your library", false);
        }
        closeDialog();
        const saved = media.get(result.media.id) || result.media;
        if (saved.type === "series") openDetail("series", saved.id);
        else if (saved.type === "season") openMedia(saved);
        else if (saved.type === "episode" && seriesOf(saved)) {
          openDetail("series", seriesOf(saved).id);
          seasonId = saved.parentId;
          render();
        }
      });
      body.append(form);
    }, "lib-wide-dialog");
  }

  function matches(m, q = wNormalize(search)) {
    const series = m.type === "episode" ? seriesOf(m) : null;
    return !q || wNormalize([m.title, m.description, m.year, ...m.genres, ...m.tags, series && series.title]
      .filter(Boolean).join(" ")).includes(q);
  }

  function sorted(items) {
    return [...items].sort((a, b) => {
      let result = 0;
      if (sort === "recent") result = b.addedAt - a.addedAt;
      else if (sort === "year") result = (b.year || 0) - (a.year || 0);
      else if (sort === "duration") result = (b.duration || 0) - (a.duration || 0);
      return result || a.title.localeCompare(b.title);
    });
  }

  function continueList() {
    const result = [];
    const seenSeries = new Set();
    const recent = [...media.values()].filter((m) => playable(m) && m.progress.updatedAt)
      .sort((a, b) => b.progress.updatedAt - a.progress.updatedAt);
    for (const m of recent) {
      if (m.type === "episode") {
        const series = seriesOf(m);
        if (series) {
          if (seenSeries.has(series.id)) continue;
          seenSeries.add(series.id);
          const next = nextUnfinished(series);
          const list = episodes(series);
          if (next && !next.progress.completed && list.some((e) => e.progress.completed || e.progress.position > 0)) result.push(next);
          continue;
        }
      }
      if (!m.progress.completed && m.progress.position > 0) result.push(m);
    }
    return result.filter((m) => m.available);
  }

  function render() {
    if (!root) return;
    const active = document.activeElement;
    const restoreSearch = active && active.id === "lib-search";
    const selectionStart = restoreSearch ? active.selectionStart : null;
    const scroll = window.scrollY;
    root.replaceChildren();

    const head = el("div", "lib-head");
    const copy = el("div");
    copy.append(el("p", "lib-eyebrow", "Your media"), el("h1", "", "Library"),
      el("p", "lib-muted", "Organize movies and TV shows, and watch them together."));
    const actions = el("div", "lib-actions");
    actions.append(
      btn("New collection", async () => { await ensure(); editGroup("collections"); }, "", "collection"),
      btn("New playlist", async () => { await ensure(); editGroup("playlists"); }, "", "list"),
      btn("Add media", async () => {
        await ensure();
        menu("Add media", [
          { label: "Add movie, video, or TV show", icon: "plus", action: () => editMedia() },
          { label: "Upload video", icon: "film", action: () => $("w-library-upload").click() },
          ...(room && room.source && ["library", "link", "upload"].includes(room.source.kind) ? [{
            label: "Save current room video", icon: "check",
            action: () => mutate("/library/media", { fromRoom: room.id }, "Saved to your library"),
          }] : []),
        ]);
      }, "lib-primary", "plus"),
    );
    head.append(copy, actions);
    root.append(head);

    const shell = el("div", "lib-shell");
    const nav = el("nav", "lib-nav");
    nav.setAttribute("aria-label", "Library sections");
    for (const [key, label] of SECTIONS) {
      const b = btn(label, () => go(key), `lib-nav-item ${section === key ? "is-active" : ""}`);
      if (section === key) b.setAttribute("aria-current", "page");
      nav.append(b);
    }
    content = el("div", "lib-content");
    shell.append(nav, content);
    root.append(shell);

    if (loading && !data) {
      const status = el("div", "lib-grid");
      status.setAttribute("role", "status");
      status.setAttribute("aria-label", "Loading library");
      for (let i = 0; i < 6; i++) status.append(el("div", "lib-skeleton"));
      content.append(status);
      return;
    }
    if (error) {
      const box = el("div", "lib-error lib-error-box");
      box.setAttribute("role", "alert");
      box.append(el("span", "", error), btn("Try again", () => load(), "lib-small-btn"));
      content.append(box);
    }
    if (!data) return;
    if (data.warning) {
      const warning = el("div", "lib-warning");
      warning.append(el("span", "", data.warning), btn("Retry", () => load(), "lib-small-btn"));
      content.append(warning);
    }

    if (detail) {
      if (detail.kind === "series") {
        const m = media.get(detail.id);
        if (m) renderSeries(m);
        else content.append(empty("TV show unavailable", "This TV show is no longer in your library."));
      } else {
        const g = getGroup(detail.kind, detail.id);
        if (g) renderGroup(g);
        else content.append(empty("List unavailable", "This playlist or collection no longer exists."));
      }
    } else if (section === "overview") {
      renderOverview();
    } else if (section === "playlists" || section === "collections") {
      const isPlaylist = section === "playlists";
      content.append(heading(isPlaylist ? "My Playlists" : "My Collections"));
      content.append(el("p", "lib-muted lib-intro", isPlaylist
        ? "Ordered sequences of videos to play one after another."
        : "Groups of related movies and TV shows to browse together."));
      const list = groups(section);
      if (list.length) content.append(groupGrid(list));
      else content.append(empty(isPlaylist ? "No playlists yet" : "No collections yet",
        isPlaylist ? "Create a playlist for your next movie night." : "Group related movies and TV shows into a collection.",
        [btn(isPlaylist ? "Create playlist" : "Create collection", () => editGroup(section), "lib-primary", "plus")]));
    } else if (section === "later") {
      const later = groups("playlists").find((p) => p.watchLater);
      if (later) renderGroup(later, true);
    } else {
      renderCategory();
    }
    if (restoreSearch && $("lib-search")) {
      $("lib-search").focus({ preventScroll: true });
      try { $("lib-search").setSelectionRange(selectionStart, selectionStart); } catch (_) { /* Not supported. */ }
    }
    if (restoreSearch) window.scrollTo(0, scroll);
  }

  function block(title, node, target) {
    const wrap = el("section", "lib-block");
    wrap.append(heading(title, target ? "View all" : "", () => go(target)), node);
    return wrap;
  }

  function renderOverview() {
    const continuing = continueList();
    const top = [...media.values()].filter((m) => ["movie", "series", "video"].includes(m.type));
    const recent = [...top].sort((a, b) => b.addedAt - a.addedAt).slice(0, 6);
    if (continuing.length) {
      content.append(block("Continue Watching", mediaGrid(continuing.slice(0, 6)), "continue"));
    }
    if (recent.length) content.append(block("Recently Added", mediaGrid(recent), "recent"));
    else content.append(empty("Your library is ready", "Add a movie, create a TV show, or upload a video to get started.",
      [btn("Add media", () => editMedia(), "lib-primary", "plus")]));

    const playlists = groups("playlists");
    content.append(block("My Playlists", playlists.length ? groupGrid(playlists.slice(0, 4)) :
      empty("No playlists yet", "Create an ordered playlist for watching together."), "playlists"));
    const collections = groups("collections");
    content.append(block("My Collections", collections.length ? groupGrid(collections.slice(0, 4)) :
      empty("No collections yet", "Collect related movies and TV shows.", 
        [btn("Create collection", () => editGroup("collections"), "", "plus")], "collection"), "collections"));

    const movies = sorted(top.filter((m) => m.type === "movie"));
    const series = sorted(top.filter((m) => m.type === "series"));
    if (movies.length) content.append(block("Movies", mediaGrid(movies.slice(0, 6)), "movies"));
    if (series.length) content.append(block("TV Shows", mediaGrid(series.slice(0, 6)), "series"));

    if (data.savedQueues && data.savedQueues.length) {
      const list = el("div", "lib-saved-list");
      for (const saved of data.savedQueues) {
        const row = el("div", "lib-saved");
        const copy = el("div", "lib-row-copy");
        copy.append(txt("strong", "", saved.name), el("small", "lib-muted",
          `${count(saved.count, "item")} · ${updated(saved.updatedAt)}`));
        row.append(copy, btn("Restore queue", async () => {
          const restore = async (newRoom) => {
            if (newRoom || !room) await createRoom(saved.name);
            await queueRequest(room.id, { action: "restore", savedRoomId: saved.roomId }, true);
            closeDialog();
            await load(true);
          };
          if (room && (room.source || (room.queue && room.queue.items.length))) {
            confirmAction("Restore saved queue", `Replace the current video and shared queue in ${room.name}?`,
              "Restore", () => restore(false));
          } else await restore(false);
        }, "lib-small-btn"), iconBtn("close", `Discard saved queue ${saved.name}`, () =>
          confirmAction("Discard saved queue", "Remove this saved queue?", "Discard",
            () => mutate(`/library/saved-queues/${encodeURIComponent(saved.roomId)}`, {}))));
        list.append(row);
      }
      content.append(block("Saved Room Queues", list));
    }
  }

  function renderCategory() {
    const titles = { continue: "Continue Watching", recent: "Recently Added", movies: "Movies", series: "TV Shows", videos: "Other Videos" };
    content.append(heading(titles[section] || "Library"));
    const toolbar = el("div", "lib-toolbar");
    const query = input("search", search, { id: "lib-search", placeholder: "Search titles, genres, and tags", "aria-label": "Search library" });
    const sorting = select([
      ["title", "Title A–Z"], ["recent", "Recently added"], ["year", "Release year"], ["duration", "Duration"],
    ], section === "recent" && sort === "title" ? "recent" : sort, "Sort library");
    const genres = [...new Set([...media.values()].flatMap((m) => [...m.genres, ...m.tags]))].sort((a, b) => a.localeCompare(b));
    const filter = select([["all", "All genres and tags"], ...genres.map((g) => [g, g])], genre, "Filter by genre or tag");
    const view = select([["grid", "Grid"], ["list", "List"]], layout, "Library layout");
    toolbar.append(query, filter, sorting, view);
    content.append(toolbar);
    const results = el("div");
    content.append(results);

    const paint = () => {
      let items;
      if (section === "continue") items = continueList();
      else {
        items = [...media.values()].filter((m) => {
          if (section === "movies") return m.type === "movie";
          if (section === "series") return m.type === "series";
          if (section === "videos") return m.type === "video";
          return ["movie", "series", "video"].includes(m.type);
        });
      }
      items = items.filter((m) => matches(m) && (genre === "all" || m.genres.includes(genre) || m.tags.includes(genre)));
      if (section !== "continue") {
        if (section === "recent" && sorting.value === "recent") items.sort((a, b) => b.addedAt - a.addedAt);
        else items = sorted(items);
      }
      results.replaceChildren();
      if (!items.length) {
        const filtered = search || genre !== "all";
        results.append(empty(filtered ? "No matching media" : section === "continue" ? "Nothing to continue" : "Nothing here yet",
          filtered ? "Try another search or filter." :
          section === "continue" ? "Videos and episodes you start watching will appear here." :
          section === "series" ? "Create a TV show, then add its seasons and episodes." :
          "Add media to start building your library.",
          filtered ? [] : [btn(section === "series" ? "Create TV show" : "Add media",
            () => editMedia(null, section === "series" ? { type: "series" } : {}), "lib-primary", "plus")]));
      } else results.append(mediaGrid(items));
    };
    query.addEventListener("input", () => { search = query.value; paint(); });
    sorting.addEventListener("change", () => { sort = sorting.value; paint(); });
    filter.addEventListener("change", () => { genre = filter.value; paint(); });
    view.addEventListener("change", () => { layout = view.value; paint(); });
    paint();
  }

  function backButton(label, target) {
    return btn(label, () => go(target), "lib-ghost lib-back", "back");
  }

  async function setAutoNext(value) {
    await mutate("/library/preferences", { autoNextEpisode: value });
    if (room && canInRoom("media") && room.queue && room.queue.mode === "series" && room.queue.items.length) {
      await queueRequest(room.id, { action: "settings", autoAdvance: value });
    }
  }

  function renderSeries(m) {
    const parentSection = section === "collections" ? "collections" : section === "overview" ? "overview" : "series";
    content.append(backButton("Back to library", parentSection));
    const list = episodes(m);
    const seasons = children(m.id).filter((s) => s.type === "season");
    if (!seasons.some((s) => s.id === seasonId)) {
      const next = nextUnfinished(m);
      seasonId = next ? next.parentId : seasons[0] && seasons[0].id;
    }
    const hero = el("div", "lib-hero");
    hero.append(art(m, "lib-hero-art"));
    const info = el("div", "lib-hero-info");
    info.append(el("p", "lib-eyebrow", "TV Show"), txt("h2", "", m.title));
    info.append(el("p", "lib-meta", [m.year, count(seasons.length, "season"), count(list.length, "episode"),
      list.length ? duration(list.reduce((sum, e) => sum + (e.duration || 0), 0)) : ""].filter(Boolean).join(" · ")));
    info.append(txt("p", "lib-description", m.description || "No description is available."));
    const tags = el("div", "lib-tags");
    for (const tag of [...m.genres, ...m.tags]) tags.append(txt("span", "lib-tag", tag));
    info.append(tags);
    const next = nextUnfinished(m);
    const actions = el("div", "lib-actions");
    const started = list.some((e) => e.progress.position > 0 || e.progress.completed);
    actions.append(disable(btn(next && started ? `Continue ${episodeLabel(next)}` : "Play series",
      () => playMedia(m), "lib-primary", "play"), !list.length));
    actions.append(
      btn("Add to playlist", () => chooseGroup("playlists", { mediaIds: [m.id] }), "", "list"),
      btn("Add to collection", () => chooseGroup("collections", { mediaIds: [m.id] }), "", "collection"),
      iconBtn("more", `More actions for ${m.title}`, () => mediaMenu(m)),
    );
    info.append(actions);
    hero.append(info);
    content.append(hero);

    const settings = el("div", "lib-settings");
    settings.append(checkbox("Automatically play the next episode", data.preferences.autoNextEpisode, setAutoNext).wrap,
      el("span", "lib-muted", progressText(m)));
    content.append(settings);

    const seasonBar = el("div", "lib-season-bar");
    const tabs = el("div", "lib-seasons");
    tabs.setAttribute("role", "tablist");
    tabs.setAttribute("aria-label", "Seasons");
    for (const s of seasons) {
      const tab = btn(s.title, () => { seasonId = s.id; render(); }, `lib-chip ${s.id === seasonId ? "is-active" : ""}`);
      tab.setAttribute("role", "tab");
      tab.setAttribute("aria-selected", String(s.id === seasonId));
      tabs.append(tab);
    }
    seasonBar.append(tabs, btn("Add season", () => editMedia(null, { type: "season", parentId: m.id }), "lib-small-btn", "plus"));
    content.append(seasonBar);

    const season = media.get(seasonId);
    if (!season) {
      content.append(empty("No seasons yet", "Add a season to organize this TV show's episodes.", [], "tv"));
      return;
    }
    const seasonHead = el("div", "lib-section-head");
    const seasonCopy = el("div");
    seasonCopy.append(txt("h3", "", season.title));
    if (season.description) seasonCopy.append(txt("p", "lib-muted", season.description));
    seasonHead.append(seasonCopy);
    const seasonActions = el("div", "lib-actions");
    seasonActions.append(
      btn("Add episode", () => editMedia(null, { type: "episode", parentId: season.id }), "lib-small-btn", "plus"),
      iconBtn("more", `More actions for ${season.title}`, () => menu(season.title, [
        { label: "Play season", icon: "play", action: () => playMedia(season) },
        { label: "Add season to playlist", icon: "list", action: () => chooseGroup("playlists", { mediaIds: [season.id] }) },
        { label: "Add season to room queue", icon: "plus", action: () => addQueue({ mediaIds: [season.id] }) },
        { label: "Edit season", action: () => editMedia(season) },
        ...(season.sourceKind !== "library" ? [{
          label: "Remove season", danger: true,
          action: () => confirmAction("Remove season", `Remove “${season.title}”? Move or remove its episodes first.`,
            "Remove", () => mutate(`/library/media/${encodeURIComponent(season.id)}`, { action: "delete" })),
        }] : []),
      ])),
    );
    seasonHead.append(seasonActions);
    content.append(seasonHead);

    const eps = episodes(season);
    if (!eps.length) {
      content.append(empty("No episodes in this season", "Add an episode or assign an existing video to this season.", [], "tv"));
      return;
    }
    const ol = el("ol", "lib-rows");
    for (const e of eps) {
      const row = el("li", `lib-row lib-episode ${next && next.id === e.id ? "is-next" : ""}`);
      row.dataset.mediaId = e.id;
      const thumb = btn("", () => openMedia(e), "lib-row-thumb");
      thumb.setAttribute("aria-label", `View ${e.title}`);
      thumb.append(art(e));
      const bar = progressBar(e);
      if (bar) thumb.append(bar);
      const copy = el("div", "lib-row-copy");
      copy.append(el("small", "lib-eyebrow", `Episode ${e.number ?? ""}`),
        btn(e.title, () => openMedia(e), "lib-card-title"));
      if (e.description) copy.append(txt("p", "lib-episode-description", e.description));
      copy.append(el("small", "lib-muted", [e.duration ? duration(e.duration) : "", progressText(e)].filter(Boolean).join(" · ")));
      const controls = el("div", "lib-row-actions");
      controls.append(
        disable(iconBtn("play", `Play ${e.title}`, () => playMedia(e, e.progress.position > 0 && !e.progress.completed)), !e.available),
        iconBtn("check", e.progress.completed ? `Mark ${e.title} as unwatched` : `Mark ${e.title} as watched`,
          () => mark(e, !e.progress.completed), e.progress.completed ? "is-active" : ""),
        iconBtn("more", `More actions for ${e.title}`, () => mediaMenu(e)),
      );
      row.append(thumb, copy, controls);
      ol.append(row);
    }
    content.append(ol);
  }

  function renderGroup(g, fixed = false) {
    const isPlaylist = g.kind === "playlists";
    if (!fixed) content.append(backButton(isPlaylist ? "My Playlists" : "My Collections", g.kind));
    const hero = el("div", "lib-hero");
    hero.append(groupCover(g, "lib-hero-cover"));
    const info = el("div", "lib-hero-info");
    info.append(el("p", "lib-eyebrow", isPlaylist ? "Private playlist" : "Private collection"), txt("h2", "", g.name));
    if (g.description) info.append(txt("p", "lib-description", g.description));
    info.append(el("p", "lib-meta", `${count(g.count, "item")} · ${duration(g.duration)} · ${updated(g.updatedAt)}`));
    if (isPlaylist && g.count) info.append(el("p", "lib-meta", `${g.completed} of ${g.playableCount} watched`));
    const selection = isPlaylist ? { playlistId: g.id } : { collectionId: g.id };
    const actions = el("div", "lib-actions");
    if (isPlaylist) {
      actions.append(disable(btn("Play all", () => startPlayback(selection, g.name), "lib-primary", "play"), !g.count));
      if (g.continue && g.items.some((e) => {
        const m = media.get(e.mediaId);
        return m && (m.progress.position > 0 || m.progress.completed);
      })) {
        actions.append(btn("Continue", () => startPlayback({ ...selection, resume: true }, g.name), "", "play"));
      }
      actions.append(disable(btn("Shuffle", () => startPlayback({ ...selection, shuffle: true }, g.name), "", "shuffle"), !g.count));
    } else {
      actions.append(disable(btn("Add to playlist", () => chooseGroup("playlists", { collectionId: g.id }), "lib-primary", "list"), !g.count));
    }
    actions.append(
      btn("Add media", () => pickMedia(g), "", "plus"),
      disable(btn("Add to room queue", () => addQueue(selection), "", "plus"), !g.count),
      iconBtn("more", `More actions for ${g.name}`, () => groupMenu(g)),
    );
    info.append(actions);
    hero.append(info);
    content.append(hero);

    if (isPlaylist) {
      const settings = el("div", "lib-settings");
      const repeat = select([["off", "Repeat off"], ["all", "Repeat playlist"], ["one", "Repeat current item"]], g.repeat, "Playlist repeat");
      repeat.addEventListener("change", async () => {
        try { await groupAction(g, "update", { repeat: repeat.value }); }
        catch (err) { report(err); }
      });
      settings.append(field("Repeat", repeat),
        checkbox("Automatically play the next item", g.autoAdvance,
          (value) => groupAction(g, "update", { autoAdvance: value })).wrap);
      content.append(settings);
      content.append(el("p", "lib-muted lib-small lib-intro",
        "Playing this playlist creates a separate shared queue in your room. Later changes to this playlist won't change that queue."));
    }

    if (!g.items.length) {
      content.append(empty(isPlaylist ? "This playlist is empty" : "This collection is empty",
        isPlaylist ? "Add movies, episodes, or other videos in the order you want to watch them."
          : "Add related movies and TV shows. Collections don't impose a playback order.",
        [btn("Add media", () => pickMedia(g), "lib-primary", "plus")], isPlaylist ? "list" : "collection"));
      return;
    }

    if (!isPlaylist) {
      content.append(mediaGrid(g.items.map((e) => media.get(e.mediaId)).filter(Boolean), (m) => {
        const entry = g.items.find((e) => e.mediaId === m.id);
        return [{ label: "Remove from this collection", icon: "close",
          action: () => groupAction(g, "remove", { entryId: entry.id }, "Removed from collection") }];
      }));
      return;
    }

    const list = el("ol", "lib-rows lib-sortable");
    const order = g.items.map((e) => e.id);
    const reorder = (next) => groupAction(g, "reorder", { order: next, version: g.version });
    g.items.forEach((entry, index) => {
      const m = media.get(entry.mediaId);
      if (!m) return;
      const row = el("li", "lib-row lib-playlist-row");
      row.dataset.entryId = entry.id;
      const handle = el("button", "lib-drag");
      handle.type = "button";
      handle.append(icon("grip"));
      handle.setAttribute("aria-label", `Drag to reorder ${m.title}`);
      handle.title = "Drag to reorder";
      const thumb = btn("", () => openMedia(m), "lib-row-thumb");
      thumb.setAttribute("aria-label", `View ${m.title}`);
      thumb.append(art(m));
      const bar = progressBar(m);
      if (bar) thumb.append(bar);
      const copy = el("div", "lib-row-copy");
      copy.append(btn(m.title, () => openMedia(m), "lib-card-title"));
      const series = m.type === "episode" ? seriesOf(m) : null;
      const state = sourceLabel(m);
      if (state) copy.append(el("span", "lib-tag", state));
      copy.append(txt("small", "lib-muted", [
        series ? `${series.title} · ${episodeLabel(m)}` : TYPE[m.type],
        m.duration ? duration(m.duration) : "",
        progressText(m),
        !m.available ? "Unavailable" : "",
      ].filter(Boolean).join(" · ")));
      const controls = el("div", "lib-row-actions");
      controls.append(
        disable(iconBtn("play", `Play ${m.title} from this playlist`,
          () => startPlayback({ playlistId: g.id, startEntryId: entry.id }, g.name)), !m.available),
        disable(iconBtn("up", `Move ${m.title} up`, () => reorder(move(order, index, index - 1))), index === 0),
        disable(iconBtn("down", `Move ${m.title} down`, () => reorder(move(order, index, index + 1))), index === order.length - 1),
        iconBtn("more", `More actions for ${m.title}`, () => mediaMenu(m, [{
          label: "Remove from this playlist", icon: "close",
          action: () => groupAction(g, "remove", { entryId: entry.id }, "Removed from playlist"),
        }])),
      );
      row.append(handle, el("span", "lib-index", index + 1), thumb, copy, controls);
      list.append(row);
      attachDrag(handle, row, list, reorder);
    });
    content.append(list);
  }

  function move(order, from, to) {
    const next = [...order];
    if (from < 0 || to < 0 || from >= next.length || to >= next.length) return next;
    const [item] = next.splice(from, 1);
    next.splice(to, 0, item);
    return next;
  }

  function attachDrag(handle, row, list, commit) {
    let pointer = null;
    let target = null;
    let after = false;
    let original = [];
    let lastY = 0;
    let frame = 0;

    const clear = () => {
      row.classList.remove("is-dragging");
      list.querySelectorAll(".drop-before,.drop-after").forEach((n) => n.classList.remove("drop-before", "drop-after"));
    };
    const locate = () => {
      const rows = [...list.children].filter((n) => n.dataset.entryId);
      target = null;
      for (const candidate of rows) {
        const r = candidate.getBoundingClientRect();
        if (lastY < r.top + r.height / 2) {
          target = candidate;
          after = false;
          break;
        }
        target = candidate;
        after = true;
      }
      list.querySelectorAll(".drop-before,.drop-after").forEach((n) => n.classList.remove("drop-before", "drop-after"));
      if (target && target !== row) target.classList.add(after ? "drop-after" : "drop-before");
    };
    const autoScroll = () => {
      if (pointer === null) return;
      if (lastY < 70) window.scrollBy(0, -12);
      else if (lastY > window.innerHeight - 70) window.scrollBy(0, 12);
      locate();
      frame = requestAnimationFrame(autoScroll);
    };
    const finish = async (cancelled) => {
      if (pointer === null) return;
      pointer = null;
      cancelAnimationFrame(frame);
      dragging = false;
      clear();
      if (!cancelled && target && target !== row) {
        const id = row.dataset.entryId;
        const next = original.filter((x) => x !== id);
        let index = next.indexOf(target.dataset.entryId);
        if (after) index += 1;
        next.splice(index, 0, id);
        if (next.join() !== original.join()) {
          try { await commit(next); }
          catch (err) { report(err); }
        }
      }
      queueSignature = "";
      renderQueue();
    };
    handle.addEventListener("pointerdown", (event) => {
      if (event.button !== 0) return;
      event.preventDefault();
      pointer = event.pointerId;
      lastY = event.clientY;
      original = [...list.children].map((n) => n.dataset.entryId).filter(Boolean);
      dragging = true;
      row.classList.add("is-dragging");
      handle.setPointerCapture(pointer);
      frame = requestAnimationFrame(autoScroll);
    });
    handle.addEventListener("pointermove", (event) => {
      if (pointer !== event.pointerId) return;
      lastY = event.clientY;
      locate();
    });
    handle.addEventListener("pointerup", (event) => { if (pointer === event.pointerId) finish(false); });
    handle.addEventListener("pointercancel", () => finish(true));
    handle.addEventListener("lostpointercapture", () => { if (pointer !== null) finish(true); });
  }

  function currentMedia() {
    if (!room || !room.source) return null;
    const s = room.source;
    if (s.libraryMediaId && media.has(s.libraryMediaId)) return media.get(s.libraryMediaId);
    for (const m of media.values()) {
      if (s.kind === "library" && m.sourceKind === "library" && m.sourceId === String(s.itemId)) return m;
      if (s.kind === "link" && m.sourceKind === "link" && m.source.url === s.url) return m;
      if (s.kind === "upload" && m.sourceKind === "upload" && m.sourceId === s.uploadId) return m;
      if (s.kind === "downloaded" && m.sourceKind === "downloaded" && m.sourceId === s.mediaId) return m;
    }
    return null;
  }

  function renderQueue(force = false) {
    if (!queuePanel) return;
    if (dragging) return;
    const q = room && room.queue;
    const editable = canInRoom("media");
    const m = currentMedia();
    const signature = JSON.stringify([
      editable, room && room.id, room && room.sourceVersion, room && room.source, q || null,
      m && [m.id, m.type, m.parentId],
      m && m.type === "episode" ? episodes(seriesOf(m)).map((e) => [e.id, e.progress.completed]) : [],
      video.ended,
    ]);
    if (!force && signature === queueSignature) return;
    queueSignature = signature;
    queuePanel.replaceChildren();
    queuePanel.hidden = !room;
    if (!room) return;

    const items = (q && q.items) || [];
    const upcoming = items.filter((i) => i.status === "upcoming");
    const current = items.find((i) => i.status === "current");
    const head = el("div", "lib-queue-head");
    const copy = el("div");
    copy.append(el("p", "lib-eyebrow", "Shared with everyone in this room"), el("h2", "", "Room Queue"));
    const actions = el("div", "lib-actions");
    const roomId = room.id;
    const send = (payload) => queueRequest(roomId, payload);
    actions.append(
      disable(btn("Next", () => send({ action: "next", sourceVersion: room.sourceVersion }), "lib-small-btn", "next"),
        !upcoming.length && !(q && q.repeat === "all" && items.length)),
      btn("Add from library", () => navigateBrowse("library-section"), "lib-small-btn", "plus"),
    );
    if (items.length) {
      actions.append(iconBtn("more", "Room queue actions", () => menu("Room Queue", [
        { label: "Clear shared queue", danger: true, action: () =>
          confirmAction("Clear shared queue", "Clear the queue for everyone in this room? The current video will keep playing.",
            "Clear queue", () => send({ action: "clear" })) },
      ])));
    }
    head.append(copy);
    if (editable) head.append(actions);
    else copy.append(el("small", "lib-muted", "Read only"));
    queuePanel.append(head);

    if (editable && items.length) {
      const settings = el("div", "lib-settings");
      const autoLabel = q.mode === "series" ? "Automatically play next episode" : "Automatically play next item";
      settings.append(checkbox(autoLabel, q.autoAdvance, (value) => send({ action: "settings", autoAdvance: value })).wrap);
      const repeat = select([["off", "Repeat off"], ["all", "Repeat queue"], ["one", "Repeat current item"]], q.repeat, "Room queue repeat");
      repeat.addEventListener("change", async () => {
        try { await send({ action: "settings", repeat: repeat.value }); }
        catch (err) { report(err); renderQueue(true); }
      });
      settings.append(repeat);
      queuePanel.append(settings);
    }

    if (editable && q && q.ended) {
      let next = upcoming[0];
      if (!next && q.repeat === "all") next = items[0];
      if (next) {
        const suggestion = el("div", "lib-suggestion");
        const text = el("div", "lib-row-copy");
        text.append(el("small", "lib-eyebrow", next.type === "episode" ? "Next episode" : "Up next"),
          txt("strong", "", next.title));
        suggestion.append(art(next, "lib-thumb"), text,
          btn(next.type === "episode" ? "Play next episode" : "Play next",
            () => send({ action: "play", entryId: next.id, sourceVersion: room.sourceVersion }), "lib-primary"));
        queuePanel.append(suggestion);
      } else {
        queuePanel.append(el("p", "lib-muted", "You've reached the end of the shared queue."));
      }
    } else if (editable && !items.length && m && m.type === "episode" && video.ended) {
      const list = episodes(seriesOf(m));
      const next = list[list.findIndex((e) => e.id === m.id) + 1];
      if (next) {
        const suggestion = el("div", "lib-suggestion");
        const text = el("div", "lib-row-copy");
        text.append(el("small", "lib-eyebrow", "Next episode"), txt("strong", "", next.title));
        suggestion.append(art(next, "lib-thumb"), text,
          btn("Play next episode", () => playMedia(next), "lib-primary", "play"));
        queuePanel.append(suggestion);
      }
    }

    if (!items.length) {
      queuePanel.append(el("p", "lib-muted lib-queue-empty",
        editable ? "The shared queue is empty. Add media, a playlist, or a collection from your library to keep watching together."
          : "The shared queue is empty."));
      return;
    }

    const makeRow = (item, list = null, order = []) => {
      const row = el("li", `lib-row lib-queue-row ${item.status === "current" ? "is-current" : ""}`);
      row.dataset.entryId = item.id;
      if (item.status === "current") row.setAttribute("aria-current", "true");
      if (editable && list) {
        const handle = el("button", "lib-drag");
        handle.type = "button";
        handle.append(icon("grip"));
        handle.setAttribute("aria-label", `Drag to reorder ${item.title}`);
        attachDrag(handle, row, list, (next) => send({ action: "reorder", order: next, version: q.version }));
        row.append(handle);
      }
      row.append(art(item, "lib-thumb"));
      const info = el("div", "lib-row-copy");
      info.append(txt("strong", "", item.title));
      info.append(el("small", "lib-muted", [
        item.status === "current" ? (q.ended ? "Finished" : "Now playing") : item.status === "played" ? "Played" : "Up next",
        item.duration ? duration(item.duration) : "",
        !item.available ? "Unavailable" : "",
      ].filter(Boolean).join(" · ")));
      row.append(info);
      if (!editable) return row;
      const controls = el("div", "lib-row-actions");
      if (item.status !== "current") {
        controls.append(disable(iconBtn("play", `Play ${item.title} now`,
          () => send({ action: "play", entryId: item.id, sourceVersion: room.sourceVersion })), !item.available));
      }
      if (list) {
        const index = order.indexOf(item.id);
        const reorder = (to) => send({ action: "reorder", order: move(order, index, to), version: q.version });
        controls.append(
          disable(iconBtn("up", `Move ${item.title} up`, () => reorder(index - 1)), index === 0),
          disable(iconBtn("down", `Move ${item.title} down`, () => reorder(index + 1)), index === order.length - 1),
        );
      }
      controls.append(iconBtn("close", `Remove ${item.title} from queue`, () => send({ action: "remove", entryId: item.id })));
      row.append(controls);
      return row;
    };

    if (current) {
      const now = el("ol", "lib-rows");
      now.append(makeRow(current));
      queuePanel.append(now);
    }
    if (upcoming.length) {
      queuePanel.append(el("h3", "lib-queue-label", `Up next · ${count(upcoming.length, "item")}`));
      const list = el("ol", "lib-rows lib-sortable");
      const order = upcoming.map((i) => i.id);
      for (const item of upcoming) list.append(makeRow(item, list, order));
      queuePanel.append(list);
    }
    const played = items.filter((i) => i.status === "played");
    if (played.length) {
      const details = el("details", "lib-played");
      details.append(el("summary", "", `Previously played (${played.length})`));
      const list = el("ol", "lib-rows");
      for (const item of played) list.append(makeRow(item));
      details.append(list);
      queuePanel.append(details);
    }
  }

  function sourceLoaded(next) {
    loadedPlayback = next && next.source && session ? {
      roomId: next.id,
      sourceVersion: next.sourceVersion,
      userId: session.userId,
      ready: false,
    } : null;
    endedKey = "";
  }

  function saveProgress(force = false, completed = false) {
    if (!session || session.guest || !room || !room.source || !loadedPlayback || playerDismissed) return;
    if (loadedPlayback.roomId !== room.id || loadedPlayback.sourceVersion !== room.sourceVersion
        || loadedPlayback.userId !== session.userId || !loadedPlayback.ready) return;
    if (!video.currentSrc || video.readyState < 2) return;
    const now = Date.now();
    if (!force && now - lastProgress < 5000) return;
    const position = playbackTime();
    const durationValue = playbackDuration();
    if (!Number.isFinite(position) || (position < 1 && !completed)) return;
    lastProgress = now;
    const payload = {
      roomId: room.id, sourceVersion: room.sourceVersion,
      position: Math.max(0, position), duration: Number.isFinite(durationValue) ? durationValue : 0,
    };
    const endedEarly = video.ended && durationValue > 0 && position < durationValue - 3;
    if ((completed || video.ended) && !endedEarly) payload.completed = true;
    social("/library/progress", {
      method: "POST", body: JSON.stringify(payload), keepalive: true,
    }).catch(() => {});
  }

  function activeQueue() {
    return Boolean(room && room.queue && room.queue.items && room.queue.items.length);
  }

  async function onEnded() {
    if (!room || !session || playerDismissed || !loadedPlayback || !loadedPlayback.ready) return;
    if (loadedPlayback.roomId !== room.id || loadedPlayback.sourceVersion !== room.sourceVersion) return;
    const duration = playbackDuration();
    if (duration > 0 && playbackTime() < duration - 3) return;
    saveProgress(true, true);
    if (!canInRoom("media")) return;
    const roomId = room.id;
    const version = room.sourceVersion;
    const key = `${roomId}:${version}`;
    if (endedKey === key) return;
    endedKey = key;
    if (activeQueue()) {
      const q = room.queue;
      try {
        await queueRequest(roomId, {
          action: "ended", sourceVersion: version, entryId: q.currentId,
          duration: playbackDuration() || 0,
        });
      } catch (err) {
        // The server also advances the queue from its authoritative playback clock.
        if (room && room.id === roomId && room.sourceVersion === version) {
          console.warn("Queue completion:", err.message);
        }
      }
    } else {
      const m = currentMedia();
      if (m && m.type === "episode") {
        await load(true);
        if (!room || room.id !== roomId || room.sourceVersion !== version) return;
        const list = episodes(seriesOf(m));
        const next = list[list.findIndex((e) => e.id === m.id) + 1];
        if (next && data.preferences.autoNextEpisode) {
          // The creator can be in another room. Elect one present participant.
          const leader = room.members.find((person) => person.userId === room.hostId)
            || room.members.find((person) => person.permissions?.media !== false);
          if (leader && leader.userId === session.userId) {
            try {
              await queueRequest(roomId, {
                action: "start", mediaIds: [next.id], series: true,
                version: room.queue ? room.queue.version : 0,
              });
            } catch (err) { report(err); }
          }
        }
      }
    }
    renderQueue(true);
  }

  function clearState() {
    data = null;
    media = new Map();
    detail = null;
    section = "overview";
    error = "";
    loading = false;
    for (const promise of imageCache.values()) promise.then((url) => URL.revokeObjectURL(url)).catch(() => {});
    imageCache.clear();
  }

  function reset() {
    requestId += 1;
    clearTimeout(refreshTimer);
    closeDialog();
    clearState();
    owner = null;
    loadedPlayback = null;
    if (root) root.replaceChildren();
    queueSignature = "";
    renderQueue(true);
  }

  function init() {
    const legacy = $("library-section");
    const wrapper = el("div");
    wrapper.hidden = true;
    wrapper.id = "lib-legacy";
    while (legacy.firstChild) wrapper.append(legacy.firstChild);
    legacy.append(wrapper);
    root = el("div", "lib-root");
    root.id = "media-library";
    legacy.append(root);

    queuePanel = el("section", "lib-queue");
    queuePanel.id = "room-queue";
    queuePanel.setAttribute("aria-label", "Shared room queue");
    const anchor = document.querySelector("#player .wr-media");
    anchor.after(queuePanel);
    renderQueue(true);

    video.addEventListener("loadedmetadata", () => {
      if (loadedPlayback && room && loadedPlayback.roomId === room.id
          && loadedPlayback.sourceVersion === room.sourceVersion) loadedPlayback.ready = true;
    });
    video.addEventListener("ended", onEnded);

    const viewport = window.visualViewport;
    if (viewport) {
      const update = () => {
        document.documentElement.style.setProperty("--lib-viewport-height", `${viewport.height}px`);
        document.body.classList.toggle("lib-keyboard", viewport.height < window.innerHeight - 120);
      };
      viewport.addEventListener("resize", update);
      update();
    }
  }

  window.WatchLibrary = {
    init,
    navigate() {
      if (session) load(Boolean(data));
    },
    roomChanged() {
      renderQueue();
      if (session && session.guest) return;
      if (room && room.source && session && (!data || !currentMedia())) {
        // Load metadata once for episode suggestions and room media.
        if (!data && !loading) load(true);
      }
    },
    sourceLoaded,
    saveProgress,
    activeQueue,
    reset,
    libraryChanged() {
      scheduleRefresh();
    },
    back() {
      if (dialog && dialog.open) {
        closeDialog();
        return true;
      }
      if (visible() && detail) {
        const kind = detail.kind;
        go(kind === "series" ? "series" : kind);
        return true;
      }
      return false;
    },
    openJellyfin(item) {
      const m = item && media.get(`jf-${item.Id}`);
      if (!m) return false;
      openMedia(m);
      return true;
    },
    getData() { return data; },
  };

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();

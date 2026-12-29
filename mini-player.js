/* Global presentation for the single playback session owned by app.js. */
(() => {
  const el = (id) => document.getElementById(id);
  const host = el("mini-player");
  const preview = el("mini-preview");
  const subtitles = el("subtitle-layer");
  const tabbar = document.querySelector(".w-tabbar");
  const mobile = window.matchMedia("(max-width: 899px), (max-height: 500px) and (pointer: coarse)");

  const videoHome = document.createComment("video");
  const subtitleHome = document.createComment("subtitles");
  video.before(videoHome);
  subtitles.before(subtitleHome);

  let minimized = false;
  let preferredPosition = null;
  let drag = null;
  let suppressClick = false;
  let layoutFrame = 0;
  let roomScroll = 0;
  let chatScroll = null;
  let previousScreen = screenName;

  function setText(node, value) {
    if (node.textContent !== value) node.textContent = value;
  }

  function moveToMini() {
    if (video.parentNode !== preview) preview.prepend(video);
    if (subtitles.parentNode !== preview) preview.insertBefore(subtitles, el("mini-preview-restore"));
  }

  function moveToRoom() {
    if (video.parentNode !== videoHome.parentNode) videoHome.after(video);
    if (subtitles.parentNode !== subtitleHome.parentNode) subtitleHome.after(subtitles);
  }

  function editable(node) {
    if (!node || host.contains(node)) return false;
    if (node.isContentEditable || node.tagName === "TEXTAREA") return true;
    if (node.tagName !== "INPUT") return false;
    return !["button", "checkbox", "file", "hidden", "image", "radio", "range", "reset", "submit", "color"].includes(node.type);
  }

  function navigationHeight() {
    if (!tabbar || document.getElementById("app").hidden) return 0;
    const style = getComputedStyle(tabbar);
    if (style.display === "none" || style.visibility === "hidden") return 0;
    return tabbar.getBoundingClientRect().height;
  }

  function bounds() {
    const margin = 12;
    const header = document.querySelector("#app .w-header");
    const headerVisible = header && !document.getElementById("app").hidden && getComputedStyle(header).display !== "none";
    const top = headerVisible ? Math.max(margin, header.getBoundingClientRect().bottom + 8) : margin;
    const width = host.offsetWidth;
    const height = host.offsetHeight;
    return {
      left: margin,
      top: Math.min(top, Math.max(margin, window.innerHeight - height - margin)),
      right: Math.max(margin, document.documentElement.clientWidth - width - margin),
      bottom: Math.max(margin, window.innerHeight - height - margin),
    };
  }

  function clampPosition(left, top) {
    const b = bounds();
    return {
      left: Math.min(b.right, Math.max(b.left, left)),
      top: Math.min(b.bottom, Math.max(b.top, top)),
    };
  }

  function layout() {
    layoutFrame = 0;
    const active = !host.hidden;
    document.body.classList.toggle("mini-player-active", active);
    if (!active) return;

    const nav = navigationHeight();
    document.body.style.setProperty("--mini-nav-height", `${nav}px`);
    host.classList.toggle("mini-above-nav", nav > 0);

    const keyboard = mobile.matches && editable(document.activeElement);
    host.classList.toggle("mini-keyboard-hidden", keyboard);
    host.inert = keyboard;

    if (!mobile.matches && preferredPosition) {
      const position = clampPosition(preferredPosition.left, preferredPosition.top);
      host.style.left = `${position.left}px`;
      host.style.top = `${position.top}px`;
      host.style.right = "auto";
      host.style.bottom = "auto";
    } else {
      host.style.left = "";
      host.style.top = "";
      host.style.right = "";
      host.style.bottom = "";
    }
    document.body.style.setProperty("--mini-player-height", `${host.offsetHeight}px`);
  }

  function scheduleLayout() {
    if (!layoutFrame) layoutFrame = requestAnimationFrame(layout);
  }

  function render() {
    if (host.hidden || !room) return;
    const source = room.source;
    const title = (source && source.title) || room.name || "Watch";
    setText(el("mini-title"), title);
    let roomText = room.name || "Watch room";
    if (video.error) roomText += " · Unable to play";
    else if (socket && socket.readyState !== WebSocket.OPEN) roomText += " · Reconnecting";
    else if (video.ended) roomText += " · Finished";
    setText(el("mini-room"), roomText);
    el("mini-title").title = title;
    el("mini-room").title = roomText;

    const playing = !video.paused && !video.ended;
    const play = el("mini-play");
    const label = playing ? "Pause" : "Play";
    play.classList.toggle("is-playing", playing);
    if (play.getAttribute("aria-label") !== label) {
      play.setAttribute("aria-label", label);
      play.title = label;
    }
    const restoreLabel = `Restore Watch Room: ${title}`;
    if (el("mini-info").getAttribute("aria-label") !== restoreLabel) {
      el("mini-info").setAttribute("aria-label", restoreLabel);
    }

    const duration = playbackDuration();
    const ratio = duration > 0 ? Math.min(1, Math.max(0, playbackTime() / duration)) : 0;
    el("mini-progress-bar").style.transform = `scaleX(${ratio})`;
    const percent = String(Math.round(ratio * 100));
    const progress = el("mini-progress");
    if (progress.getAttribute("aria-valuenow") !== percent) progress.setAttribute("aria-valuenow", percent);
  }

  function animate(node, from) {
    if (!node || window.matchMedia("(prefers-reduced-motion: reduce)").matches || typeof node.animate !== "function") return;
    node.animate(
      [{ opacity: 0.65, transform: from }, { opacity: 1, transform: "none" }],
      { duration: 180, easing: "ease-out" },
    );
  }

  function beforeNavigate(name) {
    if (screenName === "player" && name !== "player") {
      roomScroll = window.scrollY;
      chatScroll = {
        top: chatLog.scrollTop,
        bottom: chatLog.scrollHeight - chatLog.scrollTop - chatLog.clientHeight < 40,
      };
      closePlayerMenus();
      if (window.WatchRoomUI) WatchRoomUI.closeDialog();
      if (screens.player.classList.contains("is-fullscreen") || document.fullscreenElement || document.webkitFullscreenElement) {
        setFullscreen(false).catch(() => {});
      }
      clearTimeout(chromeTimer);
      // Keep the video in a visible container before hiding the room screen.
      if ((name === "home" || name === "profile" || name === "person")
          && session && room && room.source && !playerDismissed) {
        host.hidden = false;
        moveToMini();
      }
    }
  }

  function sync() {
    const browsing = screenName === "home" || screenName === "profile" || screenName === "person";
    const showMini = Boolean(session && room && room.source && !playerDismissed && browsing);
    const wasVisible = minimized;

    if (showMini) {
      host.hidden = false;
      moveToMini();
    } else {
      endDrag();
      moveToRoom();
      host.hidden = true;
    }
    minimized = showMini;
    layout();

    if (showMini) {
      render();
      if (!wasVisible) animate(host, mobile.matches ? "translateY(12px)" : "translateY(12px) scale(.98)");
    } else if (wasVisible) {
      if (host.getAnimations) host.getAnimations().forEach((animation) => animation.cancel());
      if (screenName === "player") animate(screens.player.querySelector(".video-shell"), "scale(.985)");
    }

    if (previousScreen !== "player" && screenName === "player") {
      window.scrollTo(0, roomScroll || 0);
      if (chatScroll) {
        chatLog.scrollTop = chatScroll.bottom ? chatLog.scrollHeight : chatScroll.top;
      }
      revealChrome();
    }
    previousScreen = screenName;
  }

  function restore() {
    if (!room || !session) return;
    const keyboardFocus = host.contains(document.activeElement);
    closeBrowseDialogs();
    show("player");
    if (keyboardFocus) {
      const target = el("play-toggle");
      if (target) target.focus({ preventScroll: true });
    }
  }

  host.addEventListener("click", (event) => {
    if (suppressClick) {
      suppressClick = false;
      event.preventDefault();
      event.stopPropagation();
      return;
    }
    if (event.target.closest("#mini-play")) {
      togglePlay();
      return;
    }
    if (event.target.closest("#mini-close")) {
      dismissMiniPlayer();
      return;
    }
    if (event.target.closest("#mini-preview, #mini-info, #mini-expand")) restore();
  }, true);

  function onPointerMove(event) {
    if (!drag || event.pointerId !== drag.id) return;
    const dx = event.clientX - drag.x;
    const dy = event.clientY - drag.y;
    if (!drag.moved && Math.hypot(dx, dy) < 6) return;
    if (!drag.moved) {
      drag.moved = true;
      host.classList.add("mini-dragging");
      try { host.setPointerCapture(event.pointerId); } catch { /* pointer may have ended */ }
    }
    event.preventDefault();
    preferredPosition = clampPosition(drag.left + dx, drag.top + dy);
    layout();
  }

  function endDrag(event) {
    if (!drag) return;
    if (event && event.pointerId !== undefined && event.pointerId !== drag.id) return;
    const id = drag.id;
    if (drag.moved) {
      suppressClick = true;
      setTimeout(() => { suppressClick = false; }, 0);
    }
    drag = null;
    host.classList.remove("mini-dragging");
    try {
      if (host.hasPointerCapture(id)) host.releasePointerCapture(id);
    } catch { /* pointer may have ended */ }
    window.removeEventListener("pointermove", onPointerMove);
    window.removeEventListener("pointerup", endDrag);
    window.removeEventListener("pointercancel", endDrag);
  }

  host.addEventListener("pointerdown", (event) => {
    suppressClick = false;
    if (mobile.matches || event.button !== 0 || !event.isPrimary) return;
    if (event.target.closest(".mini-controls")) return;
    if (host.getAnimations) host.getAnimations().forEach((animation) => animation.cancel());
    const rect = host.getBoundingClientRect();
    drag = {
      id: event.pointerId,
      x: event.clientX,
      y: event.clientY,
      left: rect.left,
      top: rect.top,
      moved: false,
    };
    window.addEventListener("pointermove", onPointerMove, { passive: false });
    window.addEventListener("pointerup", endDrag);
    window.addEventListener("pointercancel", endDrag);
  });

  host.addEventListener("keydown", (event) => {
    if (mobile.matches || !event.altKey) return;
    const steps = { ArrowLeft: [-24, 0], ArrowRight: [24, 0], ArrowUp: [0, -24], ArrowDown: [0, 24] };
    const step = steps[event.key];
    if (!step) return;
    event.preventDefault();
    const rect = host.getBoundingClientRect();
    preferredPosition = clampPosition(rect.left + step[0], rect.top + step[1]);
    layout();
  });

  ["play", "pause", "timeupdate", "loadedmetadata", "durationchange", "seeked", "ended", "emptied", "error", "playing"].forEach((name) => {
    video.addEventListener(name, render);
  });

  window.addEventListener("resize", scheduleLayout);
  window.addEventListener("orientationchange", scheduleLayout);
  if (window.visualViewport) {
    window.visualViewport.addEventListener("resize", scheduleLayout);
    window.visualViewport.addEventListener("scroll", scheduleLayout);
  }
  if (mobile.addEventListener) mobile.addEventListener("change", () => { endDrag(); scheduleLayout(); });
  else if (mobile.addListener) mobile.addListener(() => { endDrag(); scheduleLayout(); });

  document.addEventListener("focusin", (event) => {
    layout();
    if (host.hidden || host.classList.contains("mini-keyboard-hidden")) return;
    const target = event.target;
    if (!editable(target) || target.closest("dialog")) return;
    const field = target.getBoundingClientRect();
    const box = host.getBoundingClientRect();
    if (field.bottom > box.top && field.top < box.bottom && field.right > box.left && field.left < box.right) {
      window.scrollBy(0, field.bottom - box.top + 12);
    }
  });
  document.addEventListener("focusout", () => setTimeout(layout, 0));

  if (window.ResizeObserver) {
    const observer = new ResizeObserver(scheduleLayout);
    if (tabbar) observer.observe(tabbar);
    observer.observe(host);
  }

  window.WatchMiniPlayer = {
    beforeNavigate,
    sync,
    render,
    restore,
    isMinimized: () => minimized,
  };
  sync();
})();

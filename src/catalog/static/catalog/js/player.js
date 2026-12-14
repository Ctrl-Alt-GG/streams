(() => {
  const media = document.querySelector("[data-hls-player]");
  const message = document.querySelector("[data-player-message]");
  const startButton = document.querySelector("[data-audio-start]");
  if (!media || !message) {
    return;
  }

  let dispose = null;
  let retryTimer = null;
  let playbackRequested = false;
  let retryDelay = 2000;
  let videoOnlyFallbackAttempted = false;
  let suspended = false;

  const showMessage = (text) => {
    message.textContent = text;
    message.classList.remove("hidden");
    message.classList.add("grid");
  };

  const hideMessage = () => {
    message.classList.add("hidden");
    message.classList.remove("grid");
  };

  const originScopedRequest = (playbackToken) => (xhr, url) => {
    const requestUrl = new URL(url, window.location.href);
    requestUrl.searchParams.set("_streams_origin", window.location.origin);
    if (requestUrl.pathname.endsWith("/index.m3u8")) {
      requestUrl.searchParams.set("cookieCheck", "1");
      requestUrl.searchParams.set("_streams_playback", playbackToken);
    }
    xhr.open("GET", requestUrl.href, true);
  };

  const videoOnlySource = (player) => {
    const level = player.levels?.[player.currentLevel >= 0 ? player.currentLevel : 0];
    const url = Array.isArray(level?.url) ? level.url[level.urlId ?? 0] : level?.url;
    return typeof url === "string" ? url : null;
  };

  const handleMediaReady = () => {
    hideMessage();
    startButton?.classList.add("hidden");
    media.classList.remove("hidden");
    if (media.autoplay || playbackRequested) {
      media.play().catch(() => {});
    }
  };

  // Playback failed: the connection dropped, or the stream paused or ended. The player tries the
  // stream again, less and less often, and keeps playing audio that the visitor started once it
  // is back. Whether the stream went offline is for catalog.js to say: it reloads the page once a
  // fresh check of the media server confirms that, while a stale or unknown status changes nothing.
  const scheduleRetry = () => {
    if (suspended || retryTimer !== null) return;
    showMessage(media.dataset.retryMessage);
    retryTimer = window.setTimeout(() => loadStream(), retryDelay);
    retryDelay = Math.min(retryDelay * 2, 30000);
  };

  const loadStream = (source = media.dataset.source) => {
    if (suspended) return;
    window.clearTimeout(retryTimer);
    retryTimer = null;
    dispose?.();

    // A manifest or metadata can arrive on every failed attempt. Reset backoff only
    // after this load has played past its starting position (or the latest seek).
    let player = null;
    let active = true;
    let position = null;
    const ready = () => {
      if (active) handleMediaReady();
    };
    const rememberPosition = () => {
      position = media.currentTime;
    };
    const progress = () => {
      if (!active || position === null || media.paused || media.seeking) return;
      if (media.currentTime > position) {
        retryDelay = 2000;
        media.removeEventListener("timeupdate", progress);
      }
    };
    const failed = () => {
      if (!active) return;
      dispose();
      scheduleRetry();
    };
    dispose = () => {
      active = false;
      media.removeEventListener("loadedmetadata", ready);
      media.removeEventListener("error", failed);
      media.removeEventListener("playing", rememberPosition);
      media.removeEventListener("seeked", rememberPosition);
      media.removeEventListener("timeupdate", progress);
      player?.destroy();
      dispose = null;
    };
    media.addEventListener("playing", rememberPosition);
    media.addEventListener("seeked", rememberPosition);
    media.addEventListener("timeupdate", progress);

    if (window.Hls?.isSupported()) {
      const playbackToken = window.crypto.randomUUID();
      player = new window.Hls({
        maxLiveSyncPlaybackRate: 1.5,
        xhrSetup: originScopedRequest(playbackToken),
      });
      player.on(window.Hls.Events.ERROR, (_event, data) => {
        if (!active || !data.fatal) {
          return;
        }
        const fallbackSource =
          data.type === window.Hls.ErrorTypes.MEDIA_ERROR && !videoOnlyFallbackAttempted
            ? videoOnlySource(player)
            : null;
        if (fallbackSource) {
          videoOnlyFallbackAttempted = true;
          loadStream(fallbackSource);
          return;
        }
        failed();
      });
      player.on(window.Hls.Events.MANIFEST_PARSED, ready);
      player.loadSource(source);
      player.attachMedia(media);
      return;
    }

    if (media.canPlayType("application/vnd.apple.mpegurl")) {
      media.addEventListener("loadedmetadata", ready, { once: true });
      media.addEventListener("error", failed, { once: true });
      media.src = source;
      return;
    }

    dispose();
    showMessage(window.Hls ? media.dataset.unsupportedMessage : media.dataset.libraryMessage);
  };

  window.addEventListener(
    "pagehide",
    () => {
      suspended = true;
      window.clearTimeout(retryTimer);
      retryTimer = null;
      dispose?.();
    },
  );
  window.addEventListener("pageshow", (event) => {
    suspended = false;
    if (event.persisted && (media.autoplay || playbackRequested)) loadStream();
  });

  if (startButton) {
    startButton.addEventListener(
      "click",
      () => {
        startButton.disabled = true;
        playbackRequested = true;
        loadStream();
      },
      { once: true },
    );
  } else {
    loadStream();
  }
})();

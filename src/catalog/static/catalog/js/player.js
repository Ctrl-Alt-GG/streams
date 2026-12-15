(() => {
  const media = document.querySelector("[data-hls-player]");
  const message = document.querySelector("[data-player-message]");
  const startButton = document.querySelector("[data-audio-start]");
  const unmuteButton = document.querySelector("[data-unmute-button]");
  const liveEdgeButton = document.querySelector("[data-live-edge-button]");
  const volumeSlider = document.querySelector("[data-audio-volume]");
  const muteButton = document.querySelector("[data-audio-mute]");
  const liveIndicator = document.querySelector("[data-audio-live-indicator]");
  if (!media || !message) {
    return;
  }

  const isAudioMode = Boolean(startButton);
  const LIVE_LAG_THRESHOLD_SECONDS = 6;

  let dispose = null;
  let activePlayer = null;
  let retryTimer = null;
  let playbackRequested = false;
  let streamLoaded = false;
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

  const syncUnmuteOverlay = () => {
    if (!unmuteButton) return;
    const isMuted = Boolean(media.muted || media.volume === 0);
    unmuteButton.classList.toggle("hidden", !isMuted);
    unmuteButton.classList.toggle("inline-flex", isMuted);
  };

  const getLiveEdgeTime = () => {
    if (typeof activePlayer?.liveSyncPosition === "number" && Number.isFinite(activePlayer.liveSyncPosition)) {
      return activePlayer.liveSyncPosition;
    }
    if (media.seekable && media.seekable.length > 0) {
      const end = media.seekable.end(media.seekable.length - 1);
      if (Number.isFinite(end)) return end;
    }
    return null;
  };

  const syncLiveEdgeButton = () => {
    if (!liveEdgeButton) return;
    if (!streamLoaded) {
      liveEdgeButton.classList.add("hidden");
      liveEdgeButton.classList.remove("inline-flex");
      return;
    }
    const edge = getLiveEdgeTime();
    const lagging = edge !== null && edge - media.currentTime > LIVE_LAG_THRESHOLD_SECONDS;
    const show = Boolean(media.paused || lagging);
    liveEdgeButton.classList.toggle("hidden", !show);
    liveEdgeButton.classList.toggle("inline-flex", show);
  };

  const syncAudioControls = () => {
    if (!isAudioMode) return;
    const playing = streamLoaded && !media.paused && !media.ended;
    if (startButton) {
      const labelNode = startButton.querySelector("[data-audio-label]");
      const playIcon = startButton.querySelector("[data-audio-icon='play']");
      const pauseIcon = startButton.querySelector("[data-audio-icon='pause']");
      startButton.setAttribute("aria-pressed", String(playing));
      if (labelNode) {
        labelNode.textContent = playing
          ? startButton.dataset.pauseLabel || "Pause"
          : startButton.dataset.playLabel || "Listen live";
      }
      playIcon?.classList.toggle("hidden", playing);
      pauseIcon?.classList.toggle("hidden", !playing);
    }
    if (liveIndicator) {
      liveIndicator.dataset.playing = String(playing);
      liveIndicator.classList.toggle("animate-pulse", playing);
    }
    if (volumeSlider) {
      volumeSlider.value = String(media.muted ? 0 : media.volume);
    }
    if (muteButton) {
      const muted = Boolean(media.muted || media.volume === 0);
      muteButton.setAttribute("aria-pressed", String(muted));
      muteButton.querySelector("[data-volume-icon='on']")?.classList.toggle("hidden", muted);
      muteButton.querySelector("[data-volume-icon='off']")?.classList.toggle("hidden", !muted);
    }
  };

  const videoOnlySource = (player) => {
    const level = player.levels?.[player.currentLevel >= 0 ? player.currentLevel : 0];
    const url = Array.isArray(level?.url) ? level.url[level.urlId ?? 0] : level?.url;
    return typeof url === "string" ? url : null;
  };

  const handleMediaReady = () => {
    streamLoaded = true;
    hideMessage();
    if (startButton) {
      startButton.disabled = false;
    }
    if (media.autoplay || playbackRequested) {
      media.play().catch(() => {});
    }
    syncUnmuteOverlay();
    syncLiveEdgeButton();
    syncAudioControls();
  };

  const scheduleRetry = () => {
    if (suspended || retryTimer !== null) return;
    streamLoaded = false;
    showMessage(media.dataset.retryMessage);
    if (startButton) {
      startButton.disabled = false;
    }
    syncAudioControls();
    syncLiveEdgeButton();
    retryTimer = window.setTimeout(() => loadStream(), retryDelay);
    retryDelay = Math.min(retryDelay * 2, 30000);
  };

  const loadStream = (source = media.dataset.source) => {
    if (suspended) return;
    window.clearTimeout(retryTimer);
    retryTimer = null;
    dispose?.();

    let player = null;
    let active = true;
    let position = null;
    const ready = () => {
      if (active) handleMediaReady();
    };
    const rememberPosition = () => {
      position = media.currentTime;
      syncAudioControls();
      syncLiveEdgeButton();
    };
    const progress = () => {
      if (!active) return;
      syncLiveEdgeButton();
      if (position === null || media.paused || media.seeking) return;
      if (media.currentTime > position) {
        retryDelay = 2000;
        position = media.currentTime;
      }
    };
    const handlePause = () => {
      syncAudioControls();
      syncLiveEdgeButton();
    };
    const failed = () => {
      if (!active) return;
      dispose();
      scheduleRetry();
    };
    dispose = () => {
      active = false;
      activePlayer = null;
      media.removeEventListener("loadedmetadata", ready);
      media.removeEventListener("error", failed);
      media.removeEventListener("playing", rememberPosition);
      media.removeEventListener("seeked", rememberPosition);
      media.removeEventListener("pause", handlePause);
      media.removeEventListener("timeupdate", progress);
      player?.destroy();
      dispose = null;
    };
    media.addEventListener("playing", rememberPosition);
    media.addEventListener("seeked", rememberPosition);
    media.addEventListener("pause", handlePause);
    media.addEventListener("timeupdate", progress);

    if (window.Hls?.isSupported()) {
      player = new window.Hls({
        maxLiveSyncPlaybackRate: 1.5,
      });
      activePlayer = player;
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
    streamLoaded = false;
    if (startButton) {
      startButton.disabled = false;
    }
    showMessage(window.Hls ? media.dataset.unsupportedMessage : media.dataset.libraryMessage);
    syncAudioControls();
  };

  media.addEventListener("volumechange", () => {
    syncUnmuteOverlay();
    syncAudioControls();
  });

  if (unmuteButton) {
    unmuteButton.addEventListener("click", () => {
      media.muted = false;
      if (media.volume === 0) {
        media.volume = 1;
      }
      media.play().catch(() => {});
      syncUnmuteOverlay();
    });
    syncUnmuteOverlay();
  }

  if (liveEdgeButton) {
    liveEdgeButton.addEventListener("click", () => {
      const edge = getLiveEdgeTime();
      if (edge !== null) {
        media.currentTime = edge;
      }
      media.play().catch(() => {});
      syncLiveEdgeButton();
    });
  }

  if (volumeSlider) {
    volumeSlider.addEventListener("input", () => {
      const next = Number(volumeSlider.value);
      if (Number.isFinite(next)) {
        media.volume = Math.min(1, Math.max(0, next));
        media.muted = media.volume === 0;
        syncAudioControls();
      }
    });
  }

  if (muteButton) {
    muteButton.addEventListener("click", () => {
      if (media.muted || media.volume === 0) {
        media.muted = false;
        if (media.volume === 0) media.volume = 1;
      } else {
        media.muted = true;
      }
      syncAudioControls();
    });
  }

  window.addEventListener("pagehide", () => {
    suspended = true;
    window.clearTimeout(retryTimer);
    retryTimer = null;
    dispose?.();
    streamLoaded = false;
  });

  window.addEventListener("pageshow", (event) => {
    suspended = false;
    if (event.persisted && (media.autoplay || playbackRequested)) {
      loadStream();
    }
  });

  if (startButton) {
    startButton.addEventListener("click", () => {
      if (!streamLoaded) {
        startButton.disabled = true;
        playbackRequested = true;
        loadStream();
        return;
      }
      if (media.paused) {
        playbackRequested = true;
        const edge = getLiveEdgeTime();
        if (edge !== null && edge - media.currentTime > LIVE_LAG_THRESHOLD_SECONDS) {
          media.currentTime = edge;
        }
        media.play().catch(() => {});
      } else {
        playbackRequested = false;
        media.pause();
      }
      syncAudioControls();
    });
    syncAudioControls();
  } else {
    loadStream();
  }
})();

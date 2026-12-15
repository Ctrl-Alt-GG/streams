import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const playerSource = readFileSync(
  resolve(process.cwd(), "src/catalog/static/catalog/js/player.js"),
  "utf8",
);

function runScript(code) {
  window.eval(code);
}

function setupVideoDom({ hls = true, native = false } = {}) {
  document.body.innerHTML = `
    <video
      data-hls-player
      data-source="https://media.example/hls/live/main/index.m3u8"
      data-retry-message="retrying"
      data-unsupported-message="unsupported"
      data-library-message="library missing"
      autoplay muted playsinline
    ></video>
    <button type="button" data-unmute-button class="inline-flex">Muted</button>
    <button type="button" data-live-edge-button class="hidden">LIVE</button>
    <p data-player-message class="hidden"></p>
  `;
  const media = document.querySelector("[data-hls-player]");
  media.autoplay = true;
  media.muted = true;
  media.volume = 1;
  Object.defineProperty(media, "paused", { writable: true, value: true });
  media.canPlayType = vi.fn(() => (native ? "probably" : ""));
  media.play = vi.fn(() => {
    media.paused = false;
    media.dispatchEvent(new Event("playing"));
    return Promise.resolve();
  });
  media.pause = vi.fn(() => {
    media.paused = true;
    media.dispatchEvent(new Event("pause"));
  });

  const instances = [];
  if (hls) {
    class FakeHls {
      static Events = { ERROR: "error", MANIFEST_PARSED: "manifest" };
      static ErrorTypes = { MEDIA_ERROR: "media", NETWORK_ERROR: "network" };
      static isSupported() {
        return true;
      }
      constructor(config) {
        this.config = config;
        this.events = new Map();
        this.liveSyncPosition = 100;
        instances.push(this);
      }
      on(name, cb) {
        this.events.set(name, cb);
      }
      loadSource(src) {
        this.source = src;
      }
      attachMedia(el) {
        this.media = el;
      }
      destroy() {
        this.destroyed = true;
      }
    }
    window.Hls = FakeHls;
  } else {
    delete window.Hls;
  }

  runScript(playerSource);
  return {
    media,
    instances,
    message: document.querySelector("[data-player-message]"),
    unmuteButton: document.querySelector("[data-unmute-button]"),
    liveEdgeButton: document.querySelector("[data-live-edge-button]"),
  };
}

function setupAudioDom({ hls = false, native = true } = {}) {
  document.body.innerHTML = `
    <span data-audio-live-indicator data-playing="false"></span>
    <button type="button" data-audio-start data-play-label="Listen live" data-pause-label="Pause">
      <svg data-audio-icon="play"></svg>
      <svg data-audio-icon="pause" class="hidden"></svg>
      <span data-audio-label>Listen live</span>
    </button>
    <button type="button" data-audio-mute aria-pressed="false">
      <svg data-volume-icon="on"></svg>
      <svg data-volume-icon="off" class="hidden"></svg>
    </button>
    <input type="range" min="0" max="1" step="0.05" value="1" data-audio-volume>
    <audio
      data-hls-player
      data-source="https://media.example/hls/live/radio/index.m3u8"
      data-retry-message="retrying"
      data-unsupported-message="unsupported"
      data-library-message="library missing"
    ></audio>
    <p data-player-message class="hidden"></p>
  `;
  const media = document.querySelector("[data-hls-player]");
  media.autoplay = false;
  media.muted = false;
  media.volume = 1;
  Object.defineProperty(media, "paused", { writable: true, value: true });
  media.canPlayType = vi.fn(() => (native ? "probably" : ""));
  media.play = vi.fn(() => {
    media.paused = false;
    media.dispatchEvent(new Event("playing"));
    return Promise.resolve();
  });
  media.pause = vi.fn(() => {
    media.paused = true;
    media.dispatchEvent(new Event("pause"));
  });

  if (!hls) {
    delete window.Hls;
  }

  runScript(playerSource);
  return {
    media,
    startButton: document.querySelector("[data-audio-start]"),
    muteButton: document.querySelector("[data-audio-mute]"),
    volumeSlider: document.querySelector("[data-audio-volume]"),
    liveIndicator: document.querySelector("[data-audio-live-indicator]"),
    message: document.querySelector("[data-player-message]"),
  };
}

describe("player.js", () => {
  const registeredListeners = [];
  const originalAddEventListener = window.addEventListener.bind(window);

  beforeEach(() => {
    vi.useFakeTimers();
    vi.spyOn(window, "addEventListener").mockImplementation((type, listener, options) => {
      registeredListeners.push([type, listener, options]);
      return originalAddEventListener(type, listener, options);
    });
  });

  afterEach(() => {
    while (registeredListeners.length > 0) {
      const [type, listener, options] = registeredListeners.pop();
      window.removeEventListener(type, listener, options);
    }
    vi.restoreAllMocks();
    vi.useRealTimers();
    delete window.Hls;
    document.body.innerHTML = "";
  });

  it("loads HLS cleanly without cache-busting xhrSetup query params", () => {
    const { media, instances } = setupVideoDom({ hls: true });
    expect(instances).toHaveLength(1);
    expect(instances[0].source).toBe("https://media.example/hls/live/main/index.m3u8");
    expect(instances[0].config.xhrSetup).toBeUndefined();
    instances[0].events.get("manifest")();
    expect(media.play).toHaveBeenCalledTimes(1);
  });

  it("unmutes video and dismisses the overlay button on click", () => {
    const { media, unmuteButton } = setupVideoDom({ hls: true });
    expect(unmuteButton.classList.contains("hidden")).toBe(false);
    unmuteButton.click();
    expect(media.muted).toBe(false);
    expect(unmuteButton.classList.contains("hidden")).toBe(true);
  });

  it("shows jump-to-live button when lagging and seeks to liveSyncPosition on click", () => {
    const { media, instances, liveEdgeButton } = setupVideoDom({ hls: true });
    instances[0].events.get("manifest")();
    media.currentTime = 50;
    media.dispatchEvent(new Event("timeupdate"));
    expect(liveEdgeButton.classList.contains("hidden")).toBe(false);
    liveEdgeButton.click();
    expect(media.currentTime).toBe(100);
    expect(liveEdgeButton.classList.contains("hidden")).toBe(true);
  });

  it("re-enables the audio button if hls.js is missing instead of sticking disabled", () => {
    const { startButton, message } = setupAudioDom({ hls: false, native: false });
    startButton.click();
    expect(message.textContent).toBe("library missing");
    expect(startButton.disabled).toBe(false);
    // Clicking again retries cleanly rather than being locked by { once: true }.
    startButton.click();
    expect(message.textContent).toBe("library missing");
    expect(startButton.disabled).toBe(false);
  });

  it("toggles audio play/pause, volume, mute, and animates indicator only while playing", () => {
    const { media, startButton, muteButton, volumeSlider, liveIndicator } = setupAudioDom({
      hls: false,
      native: true,
    });
    expect(liveIndicator.dataset.playing).toBe("false");
    startButton.click();
    media.dispatchEvent(new Event("loadedmetadata"));
    expect(media.play).toHaveBeenCalledTimes(1);
    expect(liveIndicator.dataset.playing).toBe("true");
    expect(liveIndicator.classList.contains("animate-pulse")).toBe(true);

    // Pause stops the playing indicator.
    startButton.click();
    expect(media.pause).toHaveBeenCalledTimes(1);
    expect(liveIndicator.dataset.playing).toBe("false");
    expect(liveIndicator.classList.contains("animate-pulse")).toBe(false);

    // Volume slider and mute button control audio state.
    volumeSlider.value = "0.4";
    volumeSlider.dispatchEvent(new Event("input"));
    expect(media.volume).toBeCloseTo(0.4);
    muteButton.click();
    expect(media.muted).toBe(true);
    muteButton.click();
    expect(media.muted).toBe(false);
  });

  it("backs off exponentially on fatal errors and resumes after bfcache pageshow", () => {
    const { instances } = setupVideoDom({ hls: true });
    instances[0].events.get("error")(null, { fatal: true, type: "network" });
    expect(instances[0].destroyed).toBe(true);
    vi.advanceTimersByTime(1999);
    expect(instances).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(instances).toHaveLength(2);

    window.dispatchEvent(new Event("pagehide"));
    expect(instances[1].destroyed).toBe(true);
    const pageshow = new Event("pageshow");
    Object.defineProperty(pageshow, "persisted", { value: true });
    window.dispatchEvent(pageshow);
    expect(instances).toHaveLength(3);
  });

  it("falls back once to a video-only variant on fatal media errors", () => {
    const { instances } = setupVideoDom({ hls: true });
    instances[0].levels = [{ url: ["https://media.example/hls/live/main/video.m3u8"] }];
    instances[0].events.get("error")(null, { fatal: true, type: "media" });
    expect(instances).toHaveLength(2);
    expect(instances[1].source).toBe("https://media.example/hls/live/main/video.m3u8");
    // Second fatal media error schedules retry rather than looping fallback.
    instances[1].events.get("error")(null, { fatal: true, type: "media" });
    expect(instances).toHaveLength(2);
    vi.advanceTimersByTime(2000);
    expect(instances).toHaveLength(3);
  });
});

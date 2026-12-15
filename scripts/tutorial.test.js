import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const tutorialSource = readFileSync(
  resolve(process.cwd(), "src/catalog/static/catalog/js/tutorial.js"),
  "utf8",
);

function setupTutorialDom(clipboard) {
  document.body.innerHTML = `
    <section data-publish-builder data-server-url="rtmps://media.example" data-key-prefix="live/">
      <input type="text" data-builder-channel>
      <p data-builder-channel-error class="hidden">Invalid channel</p>
      <input type="text" data-builder-user>
      <input type="password" data-builder-pass>
      <button type="button" data-builder-toggle-pass data-show-label="Show" data-hide-label="Hide">
        <span data-toggle-label>Show</span>
      </button>
    </section>
    <dd id="publish-server">rtmps://media.example</dd>
    <dd id="publish-key">live/SOMETHING</dd>
    <code id="publish-command">ffmpeg -re -i INPUT -c:v libx264 -c:a aac -f flv "rtmps://media.example/live/SOMETHING?user=USERNAME&amp;pass=PASSWORD"</code>
    <button type="button" data-copy-kind="server" data-copy-target="publish-server" data-copy-status="obs-status" data-copied-message="Copied">
      <svg data-icon-copy></svg><svg data-icon-check class="hidden"></svg>
      <span data-copy-label>Copy server URL</span>
    </button>
    <button type="button" data-copy-kind="key" data-copy-target="publish-key" data-copy-status="obs-status" data-copied-message="Copied">
      <svg data-icon-copy></svg><svg data-icon-check class="hidden"></svg>
      <span data-copy-label>Copy stream key</span>
    </button>
    <button type="button" data-copy-kind="command" data-copy-target="publish-command" data-copy-status="ffmpeg-status" data-copied-message="Copied">
      <svg data-icon-copy></svg><svg data-icon-check class="hidden"></svg>
      <span data-copy-label>Copy command</span>
    </button>
    <p id="obs-status" data-message="Press Ctrl+C"></p>
    <p id="ffmpeg-status" data-message="Press Ctrl+C"></p>
  `;
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: clipboard,
  });
  window.eval(tutorialSource);
}

describe("tutorial.js", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
    document.body.innerHTML = "";
  });

  it("URL-encodes credentials, masks passwords on screen, and copies the real encoded key", async () => {
    const copied = [];
    setupTutorialDom({ writeText: vi.fn(async (text) => copied.push(text)) });

    const channel = document.querySelector("[data-builder-channel]");
    const user = document.querySelector("[data-builder-user]");
    const pass = document.querySelector("[data-builder-pass]");
    const keyNode = document.getElementById("publish-key");
    const cmdNode = document.getElementById("publish-command");

    channel.value = "finals-2026";
    channel.dispatchEvent(new Event("input"));
    user.value = "a&b";
    user.dispatchEvent(new Event("input"));
    pass.value = "p@ss/word?1";
    pass.dispatchEvent(new Event("input"));

    expect(keyNode.textContent).toBe("live/finals-2026?user=a%26b&pass=********");
    expect(cmdNode.textContent).toContain("live/finals-2026?user=a%26b&pass=********");

    const copyKeyButton = document.querySelector("[data-copy-kind='key']");
    copyKeyButton.click();
    await Promise.resolve();
    expect(copied).toEqual(["live/finals-2026?user=a%26b&pass=p%40ss%2Fword%3F1"]);
    expect(copyKeyButton.querySelector("[data-copy-label]").textContent).toBe("Copied");
    expect(copyKeyButton.querySelector("[data-icon-check]").classList.contains("hidden")).toBe(false);

    vi.advanceTimersByTime(2000);
    expect(copyKeyButton.querySelector("[data-copy-label]").textContent).toBe("Copy stream key");
    expect(copyKeyButton.querySelector("[data-icon-check]").classList.contains("hidden")).toBe(true);
  });

  it("rejects invalid channel names with an inline validation alert", () => {
    setupTutorialDom({ writeText: vi.fn() });
    const channel = document.querySelector("[data-builder-channel]");
    const error = document.querySelector("[data-builder-channel-error]");
    const keyNode = document.getElementById("publish-key");

    channel.value = "bad path/!";
    channel.dispatchEvent(new Event("input"));
    expect(error.classList.contains("hidden")).toBe(false);
    expect(channel.getAttribute("aria-invalid")).toBe("true");
    expect(keyNode.textContent).toBe("live/SOMETHING");
  });

  it("toggles password visibility on demand", () => {
    setupTutorialDom({ writeText: vi.fn() });
    const pass = document.querySelector("[data-builder-pass]");
    const toggle = document.querySelector("[data-builder-toggle-pass]");
    const keyNode = document.getElementById("publish-key");

    pass.value = "s3cr3t!";
    pass.dispatchEvent(new Event("input"));
    expect(keyNode.textContent).toContain("pass=********");

    toggle.click();
    expect(pass.type).toBe("text");
    expect(keyNode.textContent).toContain("pass=s3cr3t!");
    expect(toggle.querySelector("[data-toggle-label]").textContent).toBe("Hide");
  });

  it("falls back to selecting the unmasked text when clipboard access fails", async () => {
    setupTutorialDom({ writeText: vi.fn(async () => { throw new Error("denied"); }) });
    const copyServer = document.querySelector("[data-copy-kind='server']");
    copyServer.click();
    await Promise.resolve();
    await Promise.resolve();
    expect(document.getElementById("obs-status").textContent).toBe("Press Ctrl+C");
  });
});

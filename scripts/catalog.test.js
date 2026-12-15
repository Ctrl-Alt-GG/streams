import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const catalogSource = readFileSync(
  resolve(process.cwd(), "src/catalog/static/catalog/js/catalog.js"),
  "utf8",
);

describe("catalog.js", () => {
  const docListeners = [];
  const winListeners = [];
  const origDocAdd = document.addEventListener.bind(document);
  const origWinAdd = window.addEventListener.bind(window);

  beforeEach(() => {
    vi.spyOn(document, "addEventListener").mockImplementation((type, listener, options) => {
      docListeners.push([type, listener, options]);
      return origDocAdd(type, listener, options);
    });
    vi.spyOn(window, "addEventListener").mockImplementation((type, listener, options) => {
      winListeners.push([type, listener, options]);
      return origWinAdd(type, listener, options);
    });
  });

  afterEach(() => {
    while (docListeners.length > 0) {
      const [type, listener, options] = docListeners.pop();
      document.removeEventListener(type, listener, options);
    }
    while (winListeners.length > 0) {
      const [type, listener, options] = winListeners.pop();
      window.removeEventListener(type, listener, options);
    }
    vi.restoreAllMocks();
    delete window.htmx;
    document.body.innerHTML = "";
    Object.defineProperty(document, "hidden", { configurable: true, value: false });
  });

  it("cancels HTMX polling requests while the document is hidden", () => {
    document.body.innerHTML = `<div id="stream-catalog" data-poll-visible></div>`;
    window.eval(catalogSource);

    const elt = document.getElementById("stream-catalog");
    Object.defineProperty(document, "hidden", { configurable: true, value: true });
    const event = new CustomEvent("htmx:beforeRequest", {
      cancelable: true,
      detail: { elt },
    });
    document.dispatchEvent(event);
    expect(event.defaultPrevented).toBe(true);
  });

  it("syncs document.title and player aria-label after OOB swap", () => {
    document.title = "Old | Streams";
    document.body.innerHTML = `
      <div id="stream-page-title" data-page-title="Finals | Streams" data-stream-name="Finals"></div>
      <video data-stream-name-label="Player" aria-label="Player: Old"></video>
    `;
    window.eval(catalogSource);

    document.dispatchEvent(new Event("htmx:oobAfterSwap"));
    expect(document.title).toBe("Finals | Streams");
    expect(document.querySelector("video").getAttribute("aria-label")).toBe("Player: Finals");
  });

  it("triggers immediate refresh when restored from bfcache", () => {
    document.body.innerHTML = `<div id="stream-catalog" data-poll-visible></div>`;
    const trigger = vi.fn();
    window.htmx = { trigger };
    window.eval(catalogSource);

    const event = new Event("pageshow");
    Object.defineProperty(event, "persisted", { value: true });
    window.dispatchEvent(event);
    expect(trigger).toHaveBeenCalledWith(
      document.getElementById("stream-catalog"),
      "catalog:refresh",
    );
  });
});

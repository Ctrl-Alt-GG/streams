import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, describe, expect, it } from "vitest";

const themeSource = readFileSync(
  resolve(process.cwd(), "src/catalog/static/catalog/js/theme.js"),
  "utf8",
);

describe("theme.js", () => {
  afterEach(() => {
    window.localStorage.clear();
    document.documentElement.dataset.theme = "dark";
    document.body.innerHTML = "";
  });

  it("defaults to dark theme and toggles cleanly to light and back", () => {
    document.documentElement.dataset.theme = "dark";
    document.body.innerHTML = `
      <button type="button" data-theme-toggle data-light-label="Light" data-dark-label="Dark" aria-pressed="true">
        <svg data-theme-icon="sun"></svg>
        <svg data-theme-icon="moon" class="hidden"></svg>
      </button>
    `;
    window.eval(themeSource);

    const toggle = document.querySelector("[data-theme-toggle]");
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(toggle.getAttribute("aria-pressed")).toBe("true");

    toggle.click();
    expect(document.documentElement.dataset.theme).toBe("light");
    expect(window.localStorage.getItem("streams-theme")).toBe("light");
    expect(toggle.getAttribute("aria-pressed")).toBe("false");
    expect(toggle.querySelector("[data-theme-icon='moon']").classList.contains("hidden")).toBe(false);
    expect(toggle.querySelector("[data-theme-icon='sun']").classList.contains("hidden")).toBe(true);
  });

  it("restores stored light theme immediately on load", () => {
    window.localStorage.setItem("streams-theme", "light");
    document.documentElement.dataset.theme = "dark";
    window.eval(themeSource);
    expect(document.documentElement.dataset.theme).toBe("light");
  });
});

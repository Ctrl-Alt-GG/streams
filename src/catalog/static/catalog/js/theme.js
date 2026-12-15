(() => {
  const STORAGE_KEY = "streams-theme";
  const root = document.documentElement;

  const readStoredTheme = () => {
    try {
      const value = window.localStorage.getItem(STORAGE_KEY);
      return value === "light" || value === "dark" ? value : null;
    } catch {
      return null;
    }
  };

  const applyTheme = (theme) => {
    const resolved = theme === "light" ? "light" : "dark";
    root.dataset.theme = resolved;
    const toggle = document.querySelector("[data-theme-toggle]");
    if (toggle) {
      const isDark = resolved === "dark";
      toggle.setAttribute("aria-pressed", String(isDark));
      toggle.setAttribute(
        "aria-label",
        isDark ? toggle.dataset.lightLabel || "Switch to light theme" : toggle.dataset.darkLabel || "Switch to dark theme",
      );
      toggle.setAttribute(
        "title",
        isDark ? toggle.dataset.lightLabel || "Switch to light theme" : toggle.dataset.darkLabel || "Switch to dark theme",
      );
      toggle.querySelector("[data-theme-icon='sun']")?.classList.toggle("hidden", !isDark);
      toggle.querySelector("[data-theme-icon='moon']")?.classList.toggle("hidden", isDark);
    }
    return resolved;
  };

  const initial = readStoredTheme() || root.dataset.theme || "dark";
  applyTheme(initial);

  const wireToggle = () => {
    const toggle = document.querySelector("[data-theme-toggle]");
    if (!toggle) return;
    applyTheme(root.dataset.theme || "dark");
    toggle.addEventListener("click", () => {
      const next = root.dataset.theme === "light" ? "dark" : "light";
      applyTheme(next);
      try {
        window.localStorage.setItem(STORAGE_KEY, next);
      } catch {
        // Ignore storage errors in restricted browsing contexts.
      }
    });
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", wireToggle, { once: true });
  } else {
    wireToggle();
  }
})();

(() => {
  // Pause background HTMX polling while the tab is hidden; resume immediately on return.
  document.addEventListener("htmx:beforeRequest", (event) => {
    const elt = event.detail?.elt;
    if (document.hidden && elt?.hasAttribute("data-poll-visible")) {
      event.preventDefault();
    }
  });

  const syncDocumentTitle = () => {
    const titleMarker = document.getElementById("stream-page-title");
    if (!titleMarker) return;
    const nextTitle = titleMarker.dataset.pageTitle;
    if (nextTitle && document.title !== nextTitle) {
      document.title = nextTitle;
    }
    const streamName = titleMarker.dataset.streamName;
    if (streamName) {
      document.querySelectorAll("[data-stream-name-label]").forEach((element) => {
        element.setAttribute("aria-label", `${element.dataset.streamNameLabel}: ${streamName}`);
      });
    }
  };

  document.addEventListener("htmx:afterSettle", syncDocumentTitle);
  document.addEventListener("htmx:oobAfterSwap", syncDocumentTitle);

  const refreshVisible = () => {
    if (document.hidden || !window.htmx) return;
    document.querySelectorAll("[data-poll-visible]").forEach((elt) => {
      window.htmx.trigger(elt, "catalog:refresh");
    });
  };

  document.addEventListener("visibilitychange", refreshVisible);
  window.addEventListener("pageshow", (event) => {
    if (event.persisted) refreshVisible();
  });
})();

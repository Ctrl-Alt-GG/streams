(() => {
  const CHANNEL_PATTERN = /^[a-zA-Z0-9_-]+$/;

  const builder = document.querySelector("[data-publish-builder]");
  const channelInput = document.querySelector("[data-builder-channel]");
  const userInput = document.querySelector("[data-builder-user]");
  const passInput = document.querySelector("[data-builder-pass]");
  const passToggle = document.querySelector("[data-builder-toggle-pass]");
  const channelError = document.querySelector("[data-builder-channel-error]");

  const serverNode = document.getElementById("publish-server");
  const keyNode = document.getElementById("publish-key");
  const commandNode = document.getElementById("publish-command");

  const serverUrl = (builder?.dataset.serverUrl || serverNode?.textContent || "").trim();
  const keyPrefix = builder?.dataset.keyPrefix || "live/";
  const defaultChannel = "SOMETHING";

  const copyValues = {
    server: serverUrl,
    key: keyNode?.textContent?.trim() || `${keyPrefix}${defaultChannel}`,
    command: commandNode?.textContent?.trim() || "",
  };

  let passwordVisible = false;

  const buildOutputs = () => {
    const rawChannel = (channelInput?.value || "").trim();
    const channelValid = rawChannel === "" || CHANNEL_PATTERN.test(rawChannel);
    if (channelError) {
      channelError.classList.toggle("hidden", channelValid);
    }
    if (channelInput) {
      channelInput.setAttribute("aria-invalid", String(!channelValid));
    }

    const channel = rawChannel && channelValid ? rawChannel : defaultChannel;
    const rawUser = userInput?.value || "";
    const rawPass = passInput?.value || "";
    const hasCredentials = rawUser.length > 0 || rawPass.length > 0;

    const encodedUser = rawUser ? encodeURIComponent(rawUser) : "USERNAME";
    const encodedPass = rawPass ? encodeURIComponent(rawPass) : "PASSWORD";
    const maskedPass = rawPass && !passwordVisible ? "********" : encodedPass;

    const baseKey = `${keyPrefix}${channel}`;
    const realKey = hasCredentials
      ? `${baseKey}?user=${encodedUser}&pass=${encodedPass}`
      : baseKey;
    const displayKey = hasCredentials
      ? `${baseKey}?user=${encodedUser}&pass=${maskedPass}`
      : baseKey;

    const realCommand = `ffmpeg -re -i INPUT -c:v libx264 -c:a aac -f flv "${serverUrl}/${baseKey}?user=${encodedUser}&pass=${encodedPass}"`;
    const displayCommand = `ffmpeg -re -i INPUT -c:v libx264 -c:a aac -f flv "${serverUrl}/${baseKey}?user=${encodedUser}&pass=${maskedPass}"`;

    copyValues.server = serverUrl;
    copyValues.key = realKey;
    copyValues.command = realCommand;

    if (keyNode) keyNode.textContent = displayKey;
    if (commandNode) commandNode.textContent = displayCommand;
  };

  if (builder) {
    for (const input of [channelInput, userInput, passInput]) {
      input?.addEventListener("input", buildOutputs);
    }
    passToggle?.addEventListener("click", () => {
      passwordVisible = !passwordVisible;
      if (passInput) {
        passInput.type = passwordVisible ? "text" : "password";
      }
      passToggle.setAttribute("aria-pressed", String(passwordVisible));
      const labelNode = passToggle.querySelector("[data-toggle-label]");
      if (labelNode) {
        labelNode.textContent = passwordVisible
          ? passToggle.dataset.hideLabel || "Hide"
          : passToggle.dataset.showLabel || "Show";
      }
      buildOutputs();
    });
    buildOutputs();
  }

  document.querySelectorAll("[data-copy-kind], [data-copy-target]").forEach((button) => {
    const labelNode = button.querySelector("[data-copy-label]") || button;
    const originalLabel = labelNode.textContent;
    const copyIcon = button.querySelector("[data-icon-copy]");
    const checkIcon = button.querySelector("[data-icon-check]");
    const status = document.getElementById(button.dataset.copyStatus);
    let timer;

    button.addEventListener("click", async () => {
      const kind = button.dataset.copyKind;
      const target = document.getElementById(button.dataset.copyTarget);
      const value = kind && copyValues[kind] ? copyValues[kind] : target?.textContent?.trim();
      if (!value) return;
      window.clearTimeout(timer);

      try {
        await navigator.clipboard.writeText(value);
        labelNode.textContent = button.dataset.copiedMessage || "Copied";
        copyIcon?.classList.add("hidden");
        checkIcon?.classList.remove("hidden");
        if (status) status.textContent = "";
        timer = window.setTimeout(() => {
          labelNode.textContent = originalLabel;
          copyIcon?.classList.remove("hidden");
          checkIcon?.classList.add("hidden");
        }, 2000);
      } catch {
        // Without clipboard API access (for example on plain HTTP), reveal the real value
        // on the target node and select it so the visitor can press Ctrl+C.
        if (target) {
          target.textContent = value;
          const selection = window.getSelection();
          const range = document.createRange();
          range.selectNodeContents(target);
          selection.removeAllRanges();
          selection.addRange(range);
        }
        if (status) status.textContent = status.dataset.message || "";
      }
    });
  });
})();

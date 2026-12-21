// Visual effects that need JavaScript. The looks themselves live in effects.css; this file only feeds them
// numbers (pointer position, counting) or builds an element (the shutter). Nothing here is required:
// if the script fails to load, every page still works and simply stands still.
(function () {
  const calm = window.matchMedia("(prefers-reduced-motion: reduce)");
  const finePointer = window.matchMedia("(hover: hover) and (pointer: fine)");

  // --- Gallery cards tilt toward the pointer, and a soft light follows it ----------------------
  function tilt(card) {
    card.addEventListener("pointermove", (event) => {
      if (calm.matches || !finePointer.matches) return;
      const box = card.getBoundingClientRect();
      const x = (event.clientX - box.left) / box.width;   // 0 at the left edge, 1 at the right
      const y = (event.clientY - box.top) / box.height;   // 0 at the top, 1 at the bottom
      card.style.setProperty("--ry", `${(x - 0.5) * 9}deg`);
      card.style.setProperty("--rx", `${(0.5 - y) * 9}deg`);
      card.style.setProperty("--gx", `${x * 100}%`);
      card.style.setProperty("--gy", `${y * 100}%`);
    });
    card.addEventListener("pointerleave", () => {
      for (const name of ["--rx", "--ry", "--gx", "--gy"]) card.style.removeProperty(name);
    });
  }
  document.querySelectorAll(".gallery .card").forEach(tilt);

  // --- Log-in brand panel: a spotlight follows the pointer ---------------------------------------
  document.querySelectorAll(".brand-panel").forEach((panel) => {
    panel.addEventListener("pointermove", (event) => {
      const box = panel.getBoundingClientRect();
      panel.style.setProperty("--mx", `${event.clientX - box.left}px`);
      panel.style.setProperty("--my", `${event.clientY - box.top}px`);
    });
  });

  // --- Monitoring figures count up from zero ------------------------------------------------------
  // "$0.02", "7.4 s", "100%", "12": the number is animated, the text around it is kept as it is.
  function countUp(tile) {
    // Only the first piece of text is animated, so markup after it (like a smaller " / 5") is kept.
    const element = tile.firstChild;
    if (!element || element.nodeType !== Node.TEXT_NODE) return;
    const match = element.textContent.trim().match(/^(\D*?)(\d[\d,]*(?:\.\d+)?)(.*)$/s);
    if (!match) return;
    const [, before, digits, after] = match;
    const target = Number(digits.replace(/,/g, ""));
    const decimals = (digits.split(".")[1] || "").length;
    if (!target) return;
    const duration = 900;
    const start = performance.now();
    const frame = (now) => {
      const t = Math.min(1, (now - start) / duration);
      const eased = 1 - (1 - t) ** 3;  // fast at first, gently settling on the real value
      element.textContent = before + (target * eased).toFixed(decimals) + after;
      if (t < 1) requestAnimationFrame(frame);
      else element.textContent = before + digits + after;  // finish on the exact original text
    };
    requestAnimationFrame(frame);
  }
  if (!calm.matches) document.querySelectorAll(".kpi-value").forEach(countUp);

  // --- The camera shutter ----------------------------------------------------------------------------
  // lensShutter() closes the iris over the page and resolves when it is shut (used after an upload).
  // lensShutter({ reopen: true }) fires the flash, closes, and opens again (a whole "click").
  function wait(ms) { return new Promise((resolve) => setTimeout(resolve, ms)); }

  window.lensShutter = async function ({ reopen = false } = {}) {
    if (calm.matches) return;
    const shutter = document.createElement("div");
    shutter.className = "shutter";
    shutter.setAttribute("aria-hidden", "true");
    for (let i = 0; i < 6; i += 1) {
      const blade = document.createElement("span");
      blade.className = "shutter-blade";
      blade.style.setProperty("--i", i);
      shutter.append(blade);
    }
    document.body.append(shutter);
    shutter.getBoundingClientRect();  // make the browser draw it open first, so closing animates
    if (reopen) shutter.classList.add("is-flash");
    shutter.classList.add("is-closed");
    await wait(470);
    if (!reopen) return;
    shutter.classList.remove("is-closed");
    await wait(500);
    shutter.remove();
  };

  // Going Back after an upload can restore the page exactly as it was left, shutter closed. Open it.
  window.addEventListener("pageshow", (event) => {
    if (event.persisted) document.querySelectorAll(".shutter").forEach((shutter) => shutter.remove());
  });
})();

// AI feedback panel on the photo page.
// - A photo without feedback starts its analysis automatically (the "Get feedback" form submits itself).
//   Without JavaScript, the same form is a normal button that posts and reloads the page.
// - While the server analyses the photo, the panel shows a spinner and the seconds elapsed.
// - If another tab already started the analysis, the panel checks back every few seconds.
// The server decides everything that costs money (app/critique_service.py); this script only displays it.
(function () {
  const POLL_EVERY_MS = 3000;
  const GIVE_UP_AFTER_MS = 5 * 60 * 1000;

  function panel() {
    return document.querySelector("[data-feedback]");
  }

  function replacePanel(html) {
    const current = panel();
    const template = document.createElement("template");
    template.innerHTML = html.trim();
    const next = template.content.firstElementChild;
    next.classList.add("is-fresh");  // effects.css animates feedback that arrives while you watch
    current.replaceWith(next);
    wire(next);
  }

  function showAnalysing(section) {
    section.className = "panel feedback state-running";
    section.querySelector("form")?.remove();
    section.insertAdjacentHTML("beforeend",
      '<div class="analysing"><span class="spinner" aria-hidden="true"></span><div>' +
      '<p><strong>Analysing your photo<span data-elapsed></span></strong></p>' +
      '<p class="muted small">This usually takes 10 to 30 seconds.</p></div></div>');
    section.querySelectorAll(":scope > p").forEach((p) => p.remove());
    startClock(section);
  }

  function startClock(section) {
    const label = section.querySelector("[data-elapsed]");
    if (!label) return;
    const started = Date.now();
    const timer = setInterval(() => {
      if (!label.isConnected) return clearInterval(timer);
      label.textContent = `… ${Math.round((Date.now() - started) / 1000)} s`;
    }, 1000);
  }

  async function send(form) {
    const section = panel();
    showAnalysing(section);
    try {
      const response = await fetch(form.action, {
        method: "POST",
        body: new FormData(form),
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      });
      const reply = await response.json();
      replacePanel(reply.html);
    } catch (error) {
      // Network trouble between the browser and our server: fall back to a normal page load.
      form.submit();
    }
  }

  function poll(section) {
    const url = section.dataset.statusUrl;
    const started = Date.now();
    const check = async () => {
      if (!section.isConnected) return;
      try {
        const response = await fetch(url, { headers: { Accept: "application/json" }, credentials: "same-origin" });
        const reply = await response.json();
        if (reply.status !== "running") return replacePanel(reply.html);
      } catch (error) { /* try again on the next tick */ }
      if (Date.now() - started < GIVE_UP_AFTER_MS) setTimeout(check, POLL_EVERY_MS);
    };
    setTimeout(check, POLL_EVERY_MS);
  }

  function wire(section) {
    section.querySelectorAll("[data-critique-form]").forEach((form) => {
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        send(form);
      });
    });
    if (section.hasAttribute("data-poll")) {
      startClock(section);
      poll(section);
    }
    const autostart = section.querySelector("[data-autostart]");
    if (autostart) send(autostart);
  }

  const section = panel();
  if (section) wire(section);
})();

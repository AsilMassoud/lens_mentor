// Light/dark toggle. With no saved choice the site follows the operating system setting.
// Choosing the opposite of the system saves it; switching back to match the system forgets it,
// so the site follows the system again.
(function () {
  const root = document.documentElement;
  const button = document.querySelector("[data-theme-toggle]");
  if (!button) return;
  const systemDark = window.matchMedia("(prefers-color-scheme: dark)");

  const active = () => root.dataset.theme || (systemDark.matches ? "dark" : "light");

  function updateLabel() {
    const label = active() === "dark" ? "Switch to light mode" : "Switch to dark mode";
    button.setAttribute("aria-label", label);
    button.title = label;
  }

  button.addEventListener("click", () => {
    const next = active() === "dark" ? "light" : "dark";
    const system = systemDark.matches ? "dark" : "light";
    try {
      if (next === system) {
        delete root.dataset.theme;
        localStorage.removeItem("theme");
      } else {
        root.dataset.theme = next;
        localStorage.setItem("theme", next);
      }
    } catch (error) {
      root.dataset.theme = next;  // storage blocked: still switch for this page
    }
    updateLabel();
  });

  systemDark.addEventListener("change", updateLabel);
  button.hidden = false;  // the button only appears when this script runs
  updateLabel();
})();

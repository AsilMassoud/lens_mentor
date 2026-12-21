// Hidden extras. None of them is needed to use Lens Mentor; they reward curious photographers.
//
//   1. Darkroom mode  - the Konami code (↑ ↑ ↓ ↓ ← → ← → B A) or typing "darkroom" turns on a red safelight.
//   2. Say cheese     - typing "cheese" fires the flash and the shutter, with a shutter click.
//   3. Grids          - on a photo page, G cycles a rule-of-thirds grid, a golden-ratio grid, and off.
//   4. Out of focus   - the 404 page's blurry number sharpens as the pointer gets closer.
//   5. Console note   - open the browser's developer console.
//
// Typing never triggers anything inside a text field, and keys with Ctrl, Alt or Cmd are ignored.
(function () {
  const root = document.documentElement;

  function isTyping(event) {
    const target = event.target;
    return target instanceof Element && Boolean(target.closest("input, textarea, select, [contenteditable]"));
  }

  // --- A small message at the bottom of the screen ---------------------------------------------
  let toast = null;
  let toastTimer = null;
  function say(message) {
    toast?.remove();
    toast = document.createElement("p");
    toast.className = "egg-toast";
    toast.setAttribute("role", "status");
    toast.textContent = message;
    document.body.append(toast);
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toast?.remove(), 3600);
  }

  // --- 1. Darkroom mode ------------------------------------------------------------------------------
  // Remembered for this browser tab only (sessionStorage), so it goes away when the tab closes.
  // The small script in base.html's <head> re-applies it before each page is drawn.
  function setDarkroom(on) {
    if (on) {
      root.dataset.darkroom = "";
      root.classList.add("darkroom-switching");
      setTimeout(() => root.classList.remove("darkroom-switching"), 1000);
      say("Darkroom mode: safelight on. Enter the code again, or press the theme button, to turn the lights back on.");
    } else {
      delete root.dataset.darkroom;
      say("Lights on.");
    }
    try {
      if (on) sessionStorage.setItem("darkroom", "1");
      else sessionStorage.removeItem("darkroom");
    } catch (error) { /* storage blocked: the mode still works on this page */ }
  }
  const darkroomOn = () => "darkroom" in root.dataset;

  // While in the darkroom, the theme button turns the lights on instead of switching light/dark.
  // This listens in the capture phase, so it runs before theme.js and can stop it.
  document.addEventListener("click", (event) => {
    if (darkroomOn() && event.target instanceof Element && event.target.closest("[data-theme-toggle]")) {
      event.stopPropagation();
      setDarkroom(false);
    }
  }, true);

  // The Konami code. On a photo page ← and → also move between photos (photo.js), so once the code
  // has started, those keys are marked as used (preventDefault) and photo.js leaves them alone.
  const KONAMI = ["arrowup", "arrowup", "arrowdown", "arrowdown", "arrowleft", "arrowright", "arrowleft", "arrowright", "b", "a"];
  let konami = 0;

  // The last few letters typed, to spot secret words.
  let typed = "";

  document.addEventListener("keydown", (event) => {
    if (isTyping(event) || event.ctrlKey || event.altKey || event.metaKey) return;
    const key = event.key.toLowerCase();

    if (key === KONAMI[konami]) {
      konami += 1;
      if (konami >= 4 && key.startsWith("arrow")) event.preventDefault();
      if (konami === KONAMI.length) {
        konami = 0;
        setDarkroom(!darkroomOn());
      }
    } else {
      konami = key === KONAMI[0] ? 1 : 0;
    }

    if (key.length !== 1) return;
    typed = (typed + key).slice(-12);
    if (typed.endsWith("darkroom")) { typed = ""; setDarkroom(!darkroomOn()); }
    else if (typed.endsWith("cheese")) { typed = ""; cheese(); }
    else if (key === "g") cycleGrid();
  });

  // --- 2. Say cheese -------------------------------------------------------------------------------
  // The click is made on the spot with the Web Audio API (no sound file): two very short bursts of
  // filtered noise, like a mirror flipping up and the shutter closing.
  function shutterSound() {
    const AudioContext = window.AudioContext || window.webkitAudioContext;
    if (!AudioContext) return;
    const audio = new AudioContext();
    const length = Math.floor(audio.sampleRate * 0.05);
    const noise = audio.createBuffer(1, length, audio.sampleRate);
    const samples = noise.getChannelData(0);
    for (let i = 0; i < length; i += 1) samples[i] = (Math.random() * 2 - 1) * (1 - i / length) ** 3;
    [0, 0.09].forEach((delay, index) => {
      const source = audio.createBufferSource();
      source.buffer = noise;
      const filter = audio.createBiquadFilter();
      filter.type = "bandpass";
      filter.frequency.value = index ? 2400 : 1500;
      const volume = audio.createGain();
      volume.gain.value = 0.35;
      source.connect(filter).connect(volume).connect(audio.destination);
      source.start(audio.currentTime + delay);
    });
    setTimeout(() => audio.close(), 600);
  }

  function cheese() {
    shutterSound();
    if (window.lensShutter) window.lensShutter({ reopen: true });
    say("Click! Nice shot.");
  }

  // --- 3. Composition grids on the photo page ------------------------------------------------------
  // The rule of thirds splits the frame into 3 × 3; the golden ratio puts the lines at 38.2% and 61.8%.
  // The grid is laid over the photo itself, not the grey box around it, so it is measured each time.
  const GRIDS = [
    null,
    { name: "Rule of thirds", lines: [100 / 3, 200 / 3], next: "press G for the golden ratio" },
    { name: "Golden ratio", lines: [38.2, 61.8], next: "press G to hide" },
  ];
  let gridIndex = 0;
  let overlay = null;

  function placeOverlay() {
    const photo = document.querySelector(".viewer-photo");
    if (!overlay || !photo || !photo.naturalWidth) return;
    // The photo is drawn with object-fit: contain, so it may be narrower or shorter than its box.
    const box = photo.getBoundingClientRect();
    const viewerBox = photo.parentElement.getBoundingClientRect();
    const scale = Math.min(box.width / photo.naturalWidth, box.height / photo.naturalHeight);
    const width = photo.naturalWidth * scale;
    const height = photo.naturalHeight * scale;
    overlay.style.left = `${box.left - viewerBox.left + (box.width - width) / 2}px`;
    overlay.style.top = `${box.top - viewerBox.top + (box.height - height) / 2}px`;
    overlay.style.width = `${width}px`;
    overlay.style.height = `${height}px`;
  }

  function cycleGrid() {
    const viewer = document.querySelector(".viewer");
    if (!viewer) return;
    gridIndex = (gridIndex + 1) % GRIDS.length;
    overlay?.remove();
    overlay = null;
    const grid = GRIDS[gridIndex];
    if (!grid) { say("Grid hidden."); return; }

    const SVG = "http://www.w3.org/2000/svg";
    overlay = document.createElement("div");
    overlay.className = "composition-grid";
    overlay.setAttribute("aria-hidden", "true");
    const svg = document.createElementNS(SVG, "svg");
    svg.setAttribute("viewBox", "0 0 100 100");
    svg.setAttribute("preserveAspectRatio", "none");
    for (const kind of ["shade", "rule"]) {  // a dark line under a white one shows on any photo
      for (const at of grid.lines) {
        for (const [x1, y1, x2, y2] of [[at, 0, at, 100], [0, at, 100, at]]) {
          const line = document.createElementNS(SVG, "line");
          Object.entries({ x1, y1, x2, y2, class: kind }).forEach(([name, value]) => line.setAttribute(name, value));
          svg.append(line);
        }
      }
    }
    const label = document.createElement("span");
    label.className = "composition-grid-label";
    label.textContent = grid.name;
    overlay.append(svg, label);
    viewer.append(overlay);
    placeOverlay();
    say(`${grid.name}: ${grid.next}.`);
  }
  window.addEventListener("resize", placeOverlay);

  // --- 4. The 404 page pulls focus -----------------------------------------------------------------
  // The closer the pointer is to the blurry "404", the sharper it gets, like turning a focus ring.
  document.querySelectorAll("[data-focus-pull]").forEach((number) => {
    number.dataset.tracking = "";
    const pull = (event) => {
      const box = number.getBoundingClientRect();
      const distance = Math.hypot(event.clientX - (box.left + box.width / 2), event.clientY - (box.top + box.height / 2));
      number.style.setProperty("--blur", `${Math.min(12, Math.max(0, (distance - 60) / 30)).toFixed(1)}px`);
    };
    window.addEventListener("pointermove", pull);
    window.addEventListener("pointerdown", pull);  // a tap on a touch screen focuses too
  });

  // --- 5. A note for whoever opens the developer console -------------------------------------------
  console.log(
    "%c◉ Lens Mentor%c\nYou found the console, so you're the curious kind. A few things are hidden here:\n" +
    "  • Gamers know the code that opens the darkroom.\n" +
    "  • Every portrait session needs someone to say it.\n" +
    "  • On a photo page, check your composition: G.\n" +
    "  • And every lost page is just out of focus.",
    "font: 700 18px system-ui; color: #5B3FFF;", "font: 13px/1.6 system-ui;",
  );
})();

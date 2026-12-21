// Upload page enhancements: drag-and-drop, image preview, and early checks. counter.js adds the character counter.
// The server still validates every upload (app/forms.py). These checks only give faster feedback.
(function () {
  const form = document.querySelector("[data-upload-form]");
  if (!form) return;

  const zone = form.querySelector("[data-dropzone]");
  const input = zone.querySelector("input[type=file]");
  const preview = zone.querySelector("[data-preview]");
  const previewImage = zone.querySelector("[data-preview-image]");
  const previewName = zone.querySelector("[data-preview-name]");
  const previewSize = zone.querySelector("[data-preview-size]");
  const errorBox = form.querySelector("[data-image-error]");
  const maxBytes = Number(input.dataset.maxBytes);
  const previewNote = zone.querySelector("[data-preview-note]");
  // Check by extension: browsers report RAW files with an empty or vendor-specific type.
  const allowedExtensions = input.dataset.extensions.split(" ");
  // Browsers can draw these directly. RAW files and (outside Safari) HEIC cannot, so the server makes the preview.
  const previewable = [".jpg", ".jpeg", ".png", ".webp"];
  const extensionOf = (name) => (name.match(/\.[^.]+$/) || [""])[0].toLowerCase();
  let previewUrl = null;

  // The input stays in the page, stretched invisibly over the drop zone. Clicking, keyboard focus,
  // and dropping a file all reach the real input, so it keeps working with assistive technology.
  zone.classList.add("is-enhanced");

  function formatSize(bytes) {
    // Binary units, matching the server limit in app/forms.py.
    return bytes < 1024 * 1024 ? `${Math.round(bytes / 1024)} KiB` : `${(bytes / 1024 / 1024).toFixed(1)} MiB`;
  }

  function showError(message) {
    errorBox.textContent = message;
    errorBox.hidden = !message;
    input.setCustomValidity(message);  // stops the form submitting until the user picks another file
  }

  function update() {
    const file = input.files[0];
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = null;
    showError("");
    if (!file) {
      preview.hidden = true;
      zone.classList.remove("has-file");
      return;
    }
    const extension = extensionOf(file.name);
    if (!allowedExtensions.includes(extension)) {
      showError("Choose a JPEG, PNG, HEIC, WebP, or camera RAW file (ARW, CR3, NEF, RAF, DNG and more).");
    } else if (maxBytes && file.size > maxBytes) {
      showError(`This photo is ${formatSize(file.size)}. Choose one of ${formatSize(maxBytes)} or less.`);
    }
    // Only preview files that passed the checks. A file that fails to decode hides its preview too.
    const canPreview = previewable.includes(extension);
    previewImage.hidden = Boolean(errorBox.textContent) || !canPreview;
    previewNote.hidden = Boolean(errorBox.textContent) || canPreview;
    if (!previewImage.hidden) {
      previewUrl = URL.createObjectURL(file);
      previewImage.src = previewUrl;
    }
    previewName.textContent = file.name;
    previewSize.textContent = `· ${formatSize(file.size)}`;
    preview.hidden = false;
    zone.classList.add("has-file");
  }

  input.addEventListener("change", update);
  previewImage.addEventListener("error", () => { previewImage.hidden = true; });

  // Highlight the zone while a file is dragged over it. The browser itself drops the file into the input.
  let depth = 0;
  zone.addEventListener("dragenter", () => { depth += 1; zone.classList.add("is-dragging"); });
  zone.addEventListener("dragleave", () => { depth -= 1; if (depth <= 0) { depth = 0; zone.classList.remove("is-dragging"); } });
  zone.addEventListener("drop", () => { depth = 0; zone.classList.remove("is-dragging"); });
  // A file dropped beside the zone would make the browser leave the page and open the photo.
  window.addEventListener("dragover", (event) => { if (!zone.contains(event.target)) event.preventDefault(); });
  window.addEventListener("drop", (event) => { if (!zone.contains(event.target)) event.preventDefault(); });

  // --- Upload with progress -------------------------------------------------------------------
  // Camera files can be 50 MB or more, so send the form in the background and show progress.
  // The server answers with JSON: {"redirect": url} on success, {"errors": {...}} with status 400.
  const button = form.querySelector("[data-submit]");
  const progress = form.querySelector("[data-progress]");
  const bar = form.querySelector("[data-progress-bar]");
  const status = form.querySelector("[data-progress-text]");
  const cancel = form.querySelector("[data-progress-cancel]");
  let request = null;

  function setBusy(busy) {
    button.disabled = busy;
    button.hidden = busy;
    progress.hidden = !busy;
    form.classList.toggle("is-uploading", busy);
  }

  function showStage(fraction, text) {
    progress.classList.toggle("is-processing", fraction === null);
    bar.style.width = fraction === null ? "100%" : `${Math.round(fraction * 100)}%`;
    status.textContent = text;
  }

  function timeLeft(seconds) {
    if (!isFinite(seconds) || seconds < 1) return "";
    return seconds < 60 ? ` · about ${Math.ceil(seconds)} s left` : ` · about ${Math.ceil(seconds / 60)} min left`;
  }

  form.addEventListener("submit", (event) => {
    if (!window.FormData || !window.XMLHttpRequest) return;  // very old browsers: normal form post
    event.preventDefault();
    const started = Date.now();
    request = new XMLHttpRequest();
    request.open("POST", form.action || window.location.href);
    request.setRequestHeader("Accept", "application/json");
    request.upload.addEventListener("progress", (e) => {
      if (!e.lengthComputable) return;
      const rate = e.loaded / ((Date.now() - started) / 1000);
      showStage(e.loaded / e.total,
        `Uploading ${Math.round((e.loaded / e.total) * 100)}% · ${formatSize(e.loaded)} of ${formatSize(e.total)}${timeLeft((e.total - e.loaded) / rate)}`);
    });
    request.upload.addEventListener("load", () => {
      const file = input.files[0];
      const raw = file && !previewable.includes(extensionOf(file.name));
      showStage(null, raw ? "Developing your photo…" : "Processing your photo…");
      cancel.hidden = true;  // the file has arrived; the server finishes on its own
    });
    request.addEventListener("load", () => {
      let reply = {};
      try { reply = JSON.parse(request.responseText); } catch (error) { /* not JSON: handled below */ }
      if (reply.redirect) {
        // The photo is saved: close the camera shutter (effects.js), then open the photo page.
        const shutter = window.lensShutter ? window.lensShutter() : Promise.resolve();
        shutter.then(() => window.location.assign(reply.redirect));
        return;
      }
      setBusy(false);
      if (reply.errors) {
        showError(Object.values(reply.errors).flat().join(" "));
        errorBox.scrollIntoView({ block: "center", behavior: "smooth" });
      } else {
        showError(`Something went wrong on the server (error ${request.status}). Please try again.`);
        input.setCustomValidity("");  // not the file's fault, so allow another try
      }
    });
    request.addEventListener("error", () => {
      setBusy(false);
      showError("The upload stopped. Check your connection and try again.");
      input.setCustomValidity("");
    });
    request.addEventListener("abort", () => setBusy(false));
    setBusy(true);
    cancel.hidden = false;
    showStage(0, "Starting upload…");
    request.send(new FormData(form));
  });

  cancel.addEventListener("click", () => request && request.abort());

  // If the browser restores the page from history, reset the form state and preview.
  window.addEventListener("pageshow", () => {
    setBusy(false);
    update();
  });
})();

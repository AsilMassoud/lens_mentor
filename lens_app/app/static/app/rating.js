// Rating the AI feedback (Milestone 4). The form is in templates/app/_rating.html.
// - Choosing stars saves them straight away, then reveals the optional "which part / what would help" details.
// - Choosing a "most useful" chip saves at once too; the comment is saved with its "Save comment" button.
//   Each save sends the whole form; the server keeps one rating per critique and updates it.
// - The listeners sit on the document (event delegation) because feedback.js can replace the whole
//   feedback panel, rating form included, when new feedback arrives.
// Without JavaScript the form still works: its button posts it and the page reloads.
(function () {
  const STAR_DELAY_MS = 450;  // wait for the last arrow-key press before saving, so keyboard users don't send five requests
  let timer = null;

  async function send(form) {
    const response = await fetch(form.action, {
      method: "POST",
      body: new FormData(form),
      headers: { Accept: "application/json" },
      credentials: "same-origin",
    });
    if (!response.ok) throw new Error(`Status ${response.status}`);
    return response.json();
  }

  function parts(form) {
    return {
      caption: form.querySelector("[data-rating-caption]"),
      more: form.querySelector("[data-rating-more]"),
      save: form.querySelector("[data-rating-save]"),
      status: form.querySelector("[data-rating-status]"),
    };
  }

  async function saveStars(form) {
    const { caption, more } = parts(form);
    try {
      const reply = await send(form);
      form.classList.add("is-rated");
      caption.textContent = `${reply.label} · saved`;
      form.dataset.savedLabel = reply.label;
      more.hidden = false;
    } catch (error) {
      caption.textContent = "Couldn’t save your rating. Please try again.";
    }
  }

  document.addEventListener("change", (event) => {
    const input = event.target;
    if (!(input instanceof HTMLInputElement)) return;
    const form = input.closest("[data-rating]");
    if (!form) return;
    if (input.name === "most_useful") {
      // A chip saves on its own too, so a choice is never lost by leaving without pressing Save.
      saveChip(form);
      return;
    }
    if (input.name !== "helpful") return;
    parts(form).caption.textContent = input.dataset.label;
    clearTimeout(timer);
    timer = setTimeout(() => saveStars(form), STAR_DELAY_MS);
  });

  document.addEventListener("submit", (event) => {
    const form = event.target.closest?.("[data-rating]");
    if (!form) return;
    event.preventDefault();
    saveDetails(form);
  });

  async function saveChip(form) {
    const { caption } = parts(form);
    const label = form.dataset.savedLabel || form.querySelector("input[name=helpful]:checked")?.dataset.label || "";
    try {
      await send(form);
      caption.textContent = `${label} · saved`;
    } catch (error) {
      caption.textContent = "Couldn’t save. Please try again.";
    }
  }

  async function saveDetails(form) {
    const { status, save } = parts(form);
    save.disabled = true;
    status.textContent = "Saving…";
    try {
      await send(form);
      status.textContent = "Saved. Thank you!";
    } catch (error) {
      status.textContent = "Couldn’t save. Please try again.";
    }
    save.disabled = false;
  }

  // Hovering a star previews its meaning in the caption; leaving shows the saved choice again.
  document.addEventListener("pointerover", (event) => {
    const label = event.target instanceof Element && event.target.closest(".stars label");
    if (!label) return;
    const form = label.closest("[data-rating]");
    const input = form.querySelector(`#${CSS.escape(label.htmlFor)}`);
    parts(form).caption.textContent = input.dataset.label;
  });
  document.addEventListener("pointerout", (event) => {
    const stars = event.target instanceof Element && event.target.closest(".stars");
    if (!stars || stars.contains(event.relatedTarget)) return;
    const form = stars.closest("[data-rating]");
    const checked = form.querySelector("input[name=helpful]:checked");
    parts(form).caption.textContent = checked ? (form.dataset.savedLabel || checked.dataset.label) : "";
  });
})();

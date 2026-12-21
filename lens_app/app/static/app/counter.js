// Live character counter for any field with a maxlength, e.g. the photographer's intention.
// Markup: <span class="counter" hidden data-counter-for="<field id>"></span>
document.querySelectorAll("[data-counter-for]").forEach((counter) => {
  const field = document.getElementById(counter.dataset.counterFor);
  const limit = Number(field && field.getAttribute("maxlength"));
  if (!limit) return;
  const render = () => {
    counter.textContent = `${field.value.length} / ${limit}`;
    counter.classList.toggle("is-near-limit", field.value.length >= limit * 0.9);
  };
  counter.hidden = false;
  field.addEventListener("input", render);
  render();
});

// Photo page: the left and right arrow keys move to the newer and older photo,
// the same as the "Newer" and "Older" links. Ignored while typing or with modifier keys held.
document.addEventListener("keydown", (event) => {
  if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
  const target = event.target;
  if (target instanceof Element && target.closest("input, textarea, select, [contenteditable]")) return;
  const step = { ArrowLeft: "prev", ArrowRight: "next" }[event.key];
  const link = step && document.querySelector(`[data-step="${step}"]`);
  if (link) link.click();
});

// Survey page: counts the answered questions ("7 of 11 answered") and marks each answered card.
// Not required: without JavaScript the browser and the server still insist on every answer.
(function () {
  const form = document.querySelector("[data-survey]");
  if (!form) return;
  const questions = [...form.querySelectorAll("[data-question]")];
  const progress = form.querySelector("[data-survey-progress]");

  function update() {
    let answered = 0;
    for (const question of questions) {
      const done = Boolean(question.querySelector("input:checked"));
      question.classList.toggle("is-answered", done);
      if (done) question.classList.remove("has-error");
      answered += done;
    }
    progress.textContent = answered === questions.length
      ? "All answered, thank you"
      : `${answered} of ${questions.length} answered`;
  }

  form.addEventListener("change", update);
  update();
})();

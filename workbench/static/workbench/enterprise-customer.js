document.getElementById("customer-detail-page")?.addEventListener("submit", event => {
  const prompt = event.submitter?.dataset.confirm;
  if (prompt && !window.confirm(prompt)) event.preventDefault();
});

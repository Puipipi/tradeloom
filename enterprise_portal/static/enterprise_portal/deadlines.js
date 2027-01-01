const worksheet = document.getElementById("worksheet-draft");
if (worksheet) {
  const review = worksheet.elements.namedItem("reviewed");
  const resetReview = event => {
    if (event.target !== review) review.checked = false;
  };
  worksheet.addEventListener("input", resetReview);
  worksheet.addEventListener("change", resetReview);
  window.addEventListener("pageshow", resetReview);
}
const preview = document.getElementById("exhibition-preview") || document.getElementById("worksheet-preview");
if (preview) {
  const form = preview.closest("form");
  const status = form.querySelector("[data-preview-status]");
  const inputs = [...form.querySelectorAll('input:not([type="hidden"]):not([type="checkbox"]), textarea')];
  const checkPreview = () => {
    const changed = inputs.some(field => field.validity.badInput || field.value !== field.defaultValue);
    preview.hidden = changed;
    const message = changed ? (worksheet ? "草稿已更改，请重新预览核对稿。" : "内容已更改，请重新预览提醒日期。") : "";
    if (status.textContent !== message) status.textContent = message;
  };
  form.addEventListener("input", checkPreview);
  form.addEventListener("change", checkPreview);
  window.addEventListener("pageshow", checkPreview);
  checkPreview();
}

const day = document.querySelector(".dates [data-beijing-day]");
const applied = document.getElementById("date-applied");
if (day) {
  const due = document.getElementById("id_due");
  const clear = () => { applied.textContent = ""; };
  due.addEventListener("input", clear);
  due.addEventListener("change", clear);
  window.addEventListener("pageshow", clear);
}

for (const button of document.querySelectorAll(".dates [data-target][data-day]")) {
  button.addEventListener("click", () => {
    // Keep the server's dates. Never overwrite manual input with a stale shortcut.
    if (day) {
      const parts = new Intl.DateTimeFormat("en", {
        timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit"
      }).formatToParts(new Date());
      const date = Object.fromEntries(parts.map(({type, value}) => [type, value]));
      if ([date.year, date.month, date.day].join("-") !== day.dataset.beijingDay) {
        applied.textContent = "页面日期与当前北京时间不一致，请手动填写或重新打开后再试。";
        return;
      }
    }
    const field = document.getElementById(button.dataset.target);
    field.value = button.dataset.day;
    field.dispatchEvent(new Event("change", {bubbles: true}));
    applied.textContent =
      field.labels[0].firstChild.textContent.split("（")[0] + "已填 " + field.value;
  });
}

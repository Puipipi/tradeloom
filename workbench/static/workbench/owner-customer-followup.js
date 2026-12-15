(() => {
  const form = document.getElementById("owner-followup-refresh");
  if (!form) return;
  const status = document.getElementById("owner-followup-refresh-status");
  const refreshButton = form.querySelector('button[type="submit"]');
  const actionRows = document.getElementById("owner-followup-actions");
  const predictionRows = document.getElementById("owner-followup-predictions");
  const csrfToken = form.querySelector('[name="csrfmiddlewaretoken"]')?.value || "";
  const addCell = (row, value, className = "") => {
    const cell = document.createElement("td");
    if (className) cell.className = className;
    cell.textContent = value || "—";
    row.append(cell);
  };
  const appendAction = (result) => {
    if (!result.action || result.action_status !== "suggested" || actionRows.querySelector(`[data-owner-action="${CSS.escape(result.action)}"]`)) return;
    actionRows.querySelector("[data-empty-owner-followup]")?.remove();
    const row = document.createElement("article");
    row.className = "customer-action-card";
    row.dataset.ownerAction = result.action;
    const chip = document.createElement("span");
    chip.className = "status-pill suggested";
    chip.textContent = "待负责人确认";
    const title = document.createElement("h3");
    title.textContent = result.suggestion;
    const info = document.createElement("p");
    info.textContent = '建议日期 ' + result.predicted_on + ' · 截止 ' + (result.due_on || '—') + ' · 规则 ' + result.rule_version;
    row.append(chip, title, info);
    const decisionForm = document.createElement("form");
    decisionForm.className = "customer-action-form crm-contact";
    decisionForm.method = "post";
    const note = document.createElement("input");
    note.name = "note";
    note.maxLength = 500;
    note.placeholder = "处理备注（可选）";
    note.setAttribute("aria-label", "处理备注");
    decisionForm.append(note);
    decisionForm.action = form.action;
    for (const [name, value] of Object.entries({
      csrfmiddlewaretoken: csrfToken, operation: "owner_followup_action", action_id: result.action,
      expected_status: result.action_status, request_key: `${result.action}-${result.action_status}-${result.predicted_on.replaceAll("-", "")}`,
    })) {
      const input = document.createElement("input"); input.type = "hidden"; input.name = name; input.value = value;
      decisionForm.append(input);
    }
    for (const [decision, label] of [["accept", "采纳"], ["dismiss", "放弃"]]) {
      const button = document.createElement("button");
      button.type = "submit"; button.name = "decision"; button.value = decision;
      button.className = decision === "accept" ? "button primary" : "button secondary";
      button.textContent = label; decisionForm.append(button);
    }
    row.append(decisionForm);
    actionRows.prepend(row);
    const badge = document.querySelector('[data-testid="customer-tab-overview"] .tab-badge');
    if (badge) {
      badge.textContent = String(Number(badge.textContent) + 1);
      badge.parentElement.classList.add("is-attention");
    }
  };
  const submit = async () => {
    refreshButton.disabled = true;
    status.textContent = "正在核对负责人可访问的来源并刷新建议…";
    try {
      const response = await fetch(form.action, {
        method: "POST", body: new FormData(form), credentials: "same-origin",
        headers: { "Accept": "application/json", "X-Requested-With": "XMLHttpRequest" },
      });
      const result = await response.json();
      if (!response.ok || !result.ok) throw new Error("refresh failed");
      const labels = { recommended: "有一项待负责人复核的建议", not_recommended: "当前暂不建议跟进", insufficient_data: "可核实订单数据不足" };
      status.textContent = `${labels[result.result] || "评估已保存"}。`;
      appendAction(result);
      if (predictionRows) {
        const old = predictionRows.querySelector(`[data-owner-prediction="${CSS.escape(result.prediction)}"]`);
        if (!old) {
          predictionRows.querySelector("[data-empty-owner-prediction]")?.remove();
          const row = document.createElement("tr"); row.dataset.ownerPrediction = result.prediction;
          addCell(row, result.predicted_on, "mono");
          addCell(row, labels[result.result] || "评估已保存");
          addCell(row, `${result.silence_days || "—"} / ${result.threshold_days || "—"}`, "mono");
          addCell(row, "等待观察"); addCell(row, `${result.rule_id} · ${result.rule_version}`, "mono");
          predictionRows.prepend(row);
        }
      }
    } catch (_error) {
      status.textContent = "自动刷新未完成，可使用按钮重试。";
    } finally {
      refreshButton.disabled = false;
    }
  };
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    submit();
  });
  if (!form.closest("[hidden]")) submit();
})();

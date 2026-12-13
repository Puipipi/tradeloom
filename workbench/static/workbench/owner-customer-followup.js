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
    if (!result.action || actionRows.querySelector(`[data-owner-action="${CSS.escape(result.action)}"]`)) return;
    actionRows.querySelector("[data-empty-owner-followup]")?.remove();
    const row = document.createElement("tr");
    row.dataset.ownerAction = result.action;
    addCell(row, result.suggestion);
    addCell(row, "待负责人确认");
    addCell(row, result.due_on, "mono");
    const control = document.createElement("td");
    const decisionForm = document.createElement("form");
    decisionForm.method = "post";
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
    control.append(decisionForm); row.append(control); actionRows.prepend(row);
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
  submit();
})();

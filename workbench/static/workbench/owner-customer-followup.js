(() => {
  const form = document.getElementById("owner-followup-refresh");
  if (!form) return;
  const status = document.getElementById("owner-followup-refresh-status");
  const refreshButton = form.querySelector('button[type="submit"]');
  const actionRows = document.getElementById("owner-followup-actions");
  const predictionRows = document.getElementById("owner-followup-predictions");
  const csrfToken = form.querySelector('[name="csrfmiddlewaretoken"]')?.value || "";
  const ruleLabel = result => result.rule_id === "customer_silence_followup" && result.rule_version === "v1"
    ? "订单沉默期 · v1" : "—";
  const days = value => /^[0-9]+(?:\.[0-9]+)?$/.test(String(value)) ? String(value) : "—";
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
    info.textContent = '建议日期 ' + result.predicted_on + ' · 截止 ' + (result.due_on || '—') + ' · 规则 ' + ruleLabel(result);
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
      // Preserve any typed note, but do not present a reassigned source as a live task.
      for (const id of result.reassigned_actions || []) {
        const card = actionRows.querySelector(`[data-owner-action="${CSS.escape(id)}"]`);
        const chip = card?.querySelector(".status-pill.accepted, .status-pill.suggested");
        if (!chip) continue;
        chip.textContent = "历史建议（" + chip.textContent + "）· 原订单别名已改派";
        chip.className = "status-pill historical";
        card.querySelectorAll("button").forEach(button => { button.disabled = true; });
        const badge = document.querySelector('[data-testid="customer-tab-overview"] .tab-badge');
        if (badge) {
          badge.textContent = String(Math.max(0, Number(badge.textContent) - 1));
          if (badge.textContent === "0") badge.parentElement.classList.remove("is-attention");
        }
        const link = document.querySelector('#followups select[name="resolves"]');
        const option = link && Array.from(link.options).find(item => item.value === id);
        if (option) {
          option.textContent = "历史建议（原订单别名已改派）· " + option.textContent;
          if (option.selected) {
            link.setCustomValidity("原订单别名已改派，请重新选择或改为不关联。");
            link.addEventListener("change", () => {
              option.disabled = true;
              link.setCustomValidity("");
            }, { once: true });
          } else {
            option.disabled = true;
          }
        }
      }
      // A suggestion refresh does not replace the original editor or its revision.
      const editor = document.querySelector("#followups [data-followup-editor]");
      const revision = editor?.elements.namedItem("revision")?.value;
      if (result.followup_paused || (revision && result.profile_revision && result.profile_revision !== revision)) {
        status.textContent = result.followup_paused
          ? "已暂停主动联系。本页保留原记录，请保留未保存的内容并重新打开档案核对。"
          : "档案或沟通记录已变化。请保留未保存的内容，重新打开档案核对联系人及下次跟进日期。";
        for (const date of document.querySelectorAll("#followups [data-current-due]")) {
          date.classList.remove("followup-next");
          date.textContent = (result.followup_paused ? "原计划（已暂停） " : "原计划（待核对） ") + date.dataset.currentDue;
        }
        const draft = document.getElementById("update-draft");
        if (draft) {
          draft.querySelector("summary").textContent = "原页面草稿 · 使用前需重新核对联系人及联系设置";
          draft.querySelector('button[type="submit"]').disabled = true;
        }
        if (result.followup_paused) {
          for (const button of actionRows.querySelectorAll('button[value="accept"]')) button.disabled = true;
          const badge = document.querySelector('[data-testid="customer-tab-overview"] .tab-badge');
          if (badge) {
            badge.textContent = "0";
            badge.parentElement.classList.remove("is-attention");
          }
        }
        return;
      }
      const labels = { recommended: "有一项待负责人复核的建议", not_recommended: "当前暂不建议跟进", insufficient_data: "可核实订单数据不足" };
      const actionLabels = { accepted: "本次建议已采纳", completed: "本次建议已完成", dismissed: "本次建议已放弃" };
      const message = result.result === "recommended" && result.action_status !== "suggested"
        ? actionLabels[result.action_status] || "评估已保存，暂无新建议"
        : labels[result.result] || "评估已保存";
      const pending = result.action && ["suggested", "accepted"].includes(result.action_status)
        && actionRows.querySelector(`[data-owner-action="${CSS.escape(result.action)}"]`);
      if (pending) {
        status.textContent = result.action_status === "accepted"
          ? "这条跟进建议已采纳，未重复创建。" : "已有待确认的跟进建议，未重复创建。";
      } else {
        status.textContent = message + "。";
        appendAction(result);
      }
      if (actionRows.querySelector(".status-pill.historical")) {
        status.textContent += " 原订单别名已改派，历史建议仅供核对。";
      }
      if (predictionRows) {
        const old = predictionRows.querySelector(`[data-owner-prediction="${CSS.escape(result.prediction)}"]`);
        if (!old) {
          predictionRows.querySelector("[data-empty-owner-prediction]")?.remove();
          const row = document.createElement("tr"); row.dataset.ownerPrediction = result.prediction;
          addCell(row, result.predicted_on, "mono");
          addCell(row, labels[result.result] || "评估已保存");
          addCell(row, ruleLabel(result) === "—" ? "— / —" : `${days(result.silence_days)} / ${days(result.threshold_days)}`, "mono");
          addCell(row, "等待观察"); addCell(row, ruleLabel(result), "mono");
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

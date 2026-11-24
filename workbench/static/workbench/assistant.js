// 中心助手页面：连接 CRUD / 测试连接 / 事件查看 / 总览刷新。
(() => {
  const root = document.querySelector('[data-testid="assistant-workbench"]');
  if (!root) return;
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || "";
  const businessUrl = globalThis.TradeLoomBusiness?.businessUrl || (value => value);
  const connectionsUrl = root.dataset.connectionsEndpoint;
  const overviewUrl = root.dataset.overviewEndpoint;
  const suggestionsUrl = root.dataset.suggestionsEndpoint;
  const processUrl = root.dataset.processEndpoint;

  const statusLabels = { active: "正常", disabled: "停用", error: "异常" };
  const dispatchStatusLabels = { queued: "已排队", claimed: "执行中", acknowledged: "已确认", completed: "已完成", failed: "已失败" };
  const eventLabels = {
    "email.new_message": "新邮件", "email.sent": "邮件已发出", "dns.changed": "DNS 变更",
    "sitemap.changed": "站点地图变更", "connection.error": "连接异常",
  };
  const configFieldSpecs = {
    email: [
      { name: "config.host", label: "POP3 服务器", type: "text", placeholder: "pop.example.com" },
      { name: "config.port", label: "POP3 端口", type: "number", placeholder: "995" },
      { name: "config.use_ssl", label: "使用 SSL", type: "checkbox", checked: true },
      { name: "config.username", label: "邮箱账号", type: "text", placeholder: "user@example.com" },
      { name: "config.smtp_host", label: "SMTP 服务器", type: "text", placeholder: "smtp.example.com" },
      { name: "config.smtp_port", label: "SMTP 端口", type: "number", placeholder: "465" },
      { name: "credentials.password", label: "邮箱密码/授权码", type: "password" },
    ],
    cloudflare: [
      { name: "credentials.api_token", label: "API Token（Zone.Read）", type: "password" },
    ],
    sitemap: [
      { name: "config.site_url", label: "站点地址", type: "text", placeholder: "https://example.com" },
    ],
  };

  const node = (tag, className, text) => {
    const item = document.createElement(tag);
    if (className) item.className = className;
    if (text !== undefined) item.textContent = text;
    return item;
  };

  async function request(url, options = {}) {
    const response = await fetch(businessUrl(url), { credentials: "same-origin", ...options,
      headers: { "X-CSRFToken": csrf, ...(options.headers || {}) } });
    const body = (response.headers.get("content-type") || "").includes("application/json")
      ? await response.json() : null;
    if (!response.ok) {
      const error = new Error(body?.detail || `请求失败（HTTP ${response.status}）`);
      error.status = response.status;
      error.code = body?.code || "unavailable";
      throw error;
    }
    return body;
  }

  function announce(message, error = false) {
    const notice = root.querySelector("#assistant-form-notice");
    const failure = root.querySelector("#assistant-form-error");
    if (notice) { notice.hidden = error || !message; notice.textContent = error ? "" : message; }
    if (failure) { failure.hidden = !error; failure.textContent = error ? message : ""; }
  }

  function pathValue(data, path) {
    return path.split(".").reduce((carry, key) => (carry == null ? carry : carry[key]), data);
  }

  function setPathValue(data, path, value) {
    const keys = path.split(".");
    const last = keys.pop();
    const target = keys.reduce((carry, key) => {
      if (typeof carry[key] !== "object" || carry[key] === null) carry[key] = {};
      return carry[key];
    }, data);
    target[last] = value;
  }

  function renderConfigFields(connectorType) {
    const container = root.querySelector("#assistant-config-fields");
    container.replaceChildren();
    for (const spec of configFieldSpecs[connectorType] || []) {
      const field = node("div", "field");
      const label = node("label", "", spec.label);
      label.htmlFor = `assistant-field-${spec.name.replace(/\./g, "-")}`;
      field.append(label);
      let input;
      if (spec.type === "checkbox") {
        input = node("input");
        input.type = "checkbox";
        input.checked = Boolean(spec.checked);
      } else {
        input = node("input");
        input.type = spec.type;
        input.placeholder = spec.placeholder || "";
        if (spec.type === "number") { input.min = "1"; input.max = "65535"; }
        if (spec.type === "password") input.autocomplete = "new-password";
      }
      input.id = `assistant-field-${spec.name.replace(/\./g, "-")}`;
      input.dataset.fieldPath = spec.name;
      field.append(input);
      container.append(field);
    }
  }

  function collectFormData() {
    const typeSelect = root.querySelector("#assistant-connector-type");
    const data = { connector_type: typeSelect.value, config: {} };
    const name = root.querySelector("#assistant-connection-name").value.trim();
    if (!name) throw new Error("请填写连接名称");
    data.name = name;
    const intervalRaw = root.querySelector("#assistant-poll-interval").value.trim();
    if (intervalRaw) {
      const interval = Number(intervalRaw);
      if (!Number.isInteger(interval) || interval < 30 || interval > 86400) {
        throw new Error("轮询间隔必须是 30 到 86400 的整数秒");
      }
      data.poll_interval_seconds = interval;
    }
    for (const input of root.querySelectorAll("#assistant-config-fields [data-field-path]")) {
      const value = input.type === "checkbox" ? input.checked
        : (input.type === "number" ? Number(input.value) : input.value.trim());
      if (input.type !== "checkbox" && (value === "" || Number.isNaN(value))) {
        if (input.type === "number") throw new Error(`${input.placeholder || "数字"} 字段需要数字`);
        continue;
      }
      setPathValue(data, input.dataset.fieldPath, value);
    }
    return data;
  }

  function renderConnectionRow(connection) {
    const row = node("article", "compact-row");
    row.dataset.connectionId = connection.id;
    const title = node("strong", "", connection.name);
    const meta = node("span", "", `${connection.connector_type_label} · `);
    const pill = node("span", `status-pill ${connection.status}`, statusLabels[connection.status] || connection.status);
    meta.append(pill);
    const interval = node("span", "muted-text", `每 ${connection.poll_interval_seconds} 秒轮询`);
    const actions = node("span", "assistant-connection-actions");
    const testButton = node("button", "button secondary small", "测试连接");
    testButton.type = "button";
    testButton.addEventListener("click", async () => {
      testButton.disabled = true;
      try {
        const body = await request(`${connectionsUrl}/${encodeURIComponent(connection.id)}/test`, { method: "POST" });
        announce(body.test.ok
          ? `「${connection.name}」连接正常：${JSON.stringify(body.test.summary)}`
          : `「${connection.name}」连接失败：${body.test.message}`, !body.test.ok);
      } catch (requestError) {
        announce(`测试请求失败：${requestError.message}`, true);
      } finally {
        testButton.disabled = false;
      }
    });
    const eventsButton = node("button", "button secondary small", "查看事件");
    eventsButton.type = "button";
    eventsButton.addEventListener("click", async () => {
      eventsButton.disabled = true;
      try {
        const body = await request(`${connectionsUrl}/${encodeURIComponent(connection.id)}/events?limit=20`);
        announce(body.events.length
          ? `「${connection.name}」最近事件：${body.events.map(event => `${event.created_at.slice(0, 16).replace("T", " ")} ${event.event_type}`).join("；")}`
          : `「${connection.name}」暂无事件。`);
      } catch (requestError) {
        announce(`事件读取失败：${requestError.message}`, true);
      } finally {
        eventsButton.disabled = false;
      }
    });
    const toggleButton = node("button", "button secondary small",
      connection.status === "disabled" ? "启用" : "停用");
    toggleButton.type = "button";
    toggleButton.addEventListener("click", async () => {
      toggleButton.disabled = true;
      try {
        await request(`${connectionsUrl}/${encodeURIComponent(connection.id)}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ status: connection.status === "disabled" ? "active" : "disabled" }),
        });
        await refreshOverview();
      } catch (requestError) {
        announce(`状态切换失败：${requestError.message}`, true);
      } finally {
        toggleButton.disabled = false;
      }
    });
    const deleteButton = node("button", "button secondary small", "删除");
    deleteButton.type = "button";
    deleteButton.addEventListener("click", async () => {
      if (!window.confirm(`删除连接「${connection.name}」？事件会一并删除。`)) return;
      deleteButton.disabled = true;
      try {
        await request(`${connectionsUrl}/${encodeURIComponent(connection.id)}`, { method: "DELETE" });
        await refreshOverview();
      } catch (requestError) {
        announce(`删除失败：${requestError.message}`, true);
      } finally {
        deleteButton.disabled = false;
      }
    });
    const pollButton = node("button", "button secondary small", "立即轮询");
    pollButton.type = "button";
    pollButton.addEventListener("click", async () => {
      pollButton.disabled = true;
      try {
        const body = await request(`${connectionsUrl}/${encodeURIComponent(connection.id)}/poll`, { method: "POST" });
        announce(body.poll.ok
          ? `「${connection.name}」轮询完成：新增 ${body.poll.events_created} 个事件（读取 ${body.poll.message_count} 项）`
          : `「${connection.name}」轮询失败：${body.poll.message}`, !body.poll.ok);
        await refreshOverview();
      } catch (requestError) {
        announce(`轮询请求失败：${requestError.message}`, true);
      } finally {
        pollButton.disabled = false;
      }
    });
    actions.append(testButton, pollButton, eventsButton, toggleButton, deleteButton);
    if (connection.last_error && connection.last_error.code) {
      const errorNote = node("span", "muted-text", `错误：${connection.last_error.code}`);
      row.append(title, meta, interval, errorNote, actions);
    } else {
      row.append(title, meta, interval, actions);
    }
    return row;
  }

  function recipientFromForm() {
    const preset = root.querySelector("#assistant-recipient-preset")?.value || "tradeloom-center";
    const agentId = root.querySelector("#assistant-recipient-agent")?.value.trim() || "tradeloom-workbench";
    const sessionId = root.querySelector("#assistant-recipient-session")?.value.trim() || "local-workbench";
    return { agent_id: agentId, session_id: sessionId, agent_preset: preset };
  }

  function renderSuggestionRow(suggestion) {
    const row = node("article", "compact-row assistant-suggestion-row");
    row.dataset.suggestionId = suggestion.id;
    const eventInfo = suggestion.event || {};
    const title = node("strong", "", suggestion.title);
    const meta = node("span", "",
      `${eventLabels[eventInfo.event_type] || eventInfo.event_type || ""} · 规则 ${suggestion.rule_id}`);
    const summary = node("span", "muted-text", suggestion.summary);
    const actions = node("span", "assistant-suggestion-actions");
    const acceptButton = node("button", "button primary small", "接受并派发");
    acceptButton.type = "button";
    acceptButton.addEventListener("click", async () => {
      const recipient = recipientFromForm();
      if (!window.confirm(
        `接受建议「${suggestion.title}」并派发到 ${recipient.agent_preset} / ${recipient.agent_id} / ${recipient.session_id}？接受后不可撤销。`
      )) return;
      acceptButton.disabled = true;
      try {
        const body = await request(`${suggestionsUrl}/${encodeURIComponent(suggestion.id)}/accept`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ recipient }),
        });
        announce(`已派发（${body.dispatch_status}），派发 ID：${body.dispatch_id}`);
        await refreshOverview();
      } catch (requestError) {
        announce(`派发失败：${requestError.message}`, true);
      } finally {
        acceptButton.disabled = false;
      }
    });
    const ignoreButton = node("button", "button secondary small", "忽略");
    ignoreButton.type = "button";
    ignoreButton.addEventListener("click", async () => {
      if (!window.confirm(`忽略建议「${suggestion.title}」？`)) return;
      ignoreButton.disabled = true;
      try {
        await request(`${suggestionsUrl}/${encodeURIComponent(suggestion.id)}/ignore`, { method: "POST" });
        await refreshOverview();
      } catch (requestError) {
        announce(`忽略失败：${requestError.message}`, true);
      } finally {
        ignoreButton.disabled = false;
      }
    });
    actions.append(acceptButton, ignoreButton);
    row.append(title, meta, summary, actions);
    return row;
  }

  function renderDispatchRow(item) {
    const row = node("article", "compact-row");
    const title = node("strong", "", item.source);
    const meta = node("span", "", `→ ${item.recipient_preset} / ${item.recipient_agent_id} / ${item.recipient_session_id}`);
    const status = node("span", "", dispatchStatusLabels[item.status] || item.status);
    const time = node("span", "muted-text", (item.created_at || "").slice(0, 16).replace("T", " "));
    const detail = node("span", "muted-text mono", item.id);
    row.append(title, meta, status, time, detail);
    return row;
  }

  async function refreshOverview() {
    const body = await request(overviewUrl);
    const list = root.querySelector("#assistant-connection-list");
    list.replaceChildren(...body.connections.map(renderConnectionRow));
    if (!body.connections.length) {
      const empty = node("div", "empty-state compact");
      empty.append(node("h3", "", "还没有外部连接"));
      empty.append(node("p", "", "添加邮箱、Cloudflare 或站点地图连接后，事件与建议会出现在这里。"));
      list.append(empty);
    }
    root.querySelector('[data-testid="assistant-connection-count"]').textContent = body.counts.connections;
    root.querySelector('[data-testid="assistant-active-count"]').textContent = body.counts.connections_active;
    root.querySelector('[data-testid="assistant-pending-count"]').textContent = body.counts.pending_suggestions;
    root.querySelector('[data-testid="assistant-list-count"]').textContent = body.counts.connections;
    const daemonTag = root.querySelector('[data-testid="assistant-daemon-state"]');
    daemonTag.textContent = body.daemon.pid == null ? "守护进程未启动"
      : body.daemon.fresh ? `守护进程在线 · PID ${body.daemon.pid}` : "守护进程心跳过期";
    const suggestionList = root.querySelector("#assistant-suggestion-list");
    if (suggestionList) {
      suggestionList.replaceChildren(...body.suggestions.map(renderSuggestionRow));
      if (!body.suggestions.length) {
        const empty = node("div", "empty-state compact");
        empty.append(node("h3", "", "暂无待处理建议"));
        empty.append(node("p", "", "连接启用并产生事件后，建议会出现在这里。"));
        suggestionList.append(empty);
      }
      const badge = root.querySelector('[data-testid="assistant-suggestion-count"]');
      if (badge) badge.textContent = body.counts.pending_suggestions;
    }
    const dispatchList = root.querySelector("#assistant-dispatch-list");
    if (dispatchList) {
      dispatchList.replaceChildren(...body.dispatches.map(renderDispatchRow));
      if (!body.dispatches.length) {
        const empty = node("div", "empty-state compact");
        empty.append(node("h3", "", "暂无派发记录"));
        empty.append(node("p", "", "接受建议后会在这里看到派发去向与执行回执。"));
        dispatchList.append(empty);
      }
    }
    return body;
  }

  async function runRulesEngine() {
    const body = await request(processUrl, { method: "POST" });
    announce(`规则引擎完成：新增 ${body.created} 条建议。`);
    await refreshOverview();
  }

  const processButton = root.querySelector("#assistant-run-rules");
  if (processButton) {
    processButton.addEventListener("click", async () => {
      processButton.disabled = true;
      try { await runRulesEngine(); }
      catch (requestError) { announce(`规则引擎执行失败：${requestError.message}`, true); }
      finally { processButton.disabled = false; }
    });
  }

  renderConfigFields(root.querySelector("#assistant-connector-type").value);
  root.querySelector("#assistant-connector-type").addEventListener("change", event => {
    renderConfigFields(event.target.value);
  });

  root.querySelector("#assistant-connection-form").addEventListener("submit", async event => {
    event.preventDefault();
    try {
      const payload = collectFormData();
      await request(connectionsUrl, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      event.target.reset();
      renderConfigFields(root.querySelector("#assistant-connector-type").value);
      await refreshOverview();
      announce("连接已保存（停用状态）；测试通过后可启用。");
    } catch (requestError) {
      announce(requestError.message, true);
    }
  });

  refreshOverview().catch(() => {
    announce("总览加载失败；请确认工作台服务在运行。", true);
  });
})();

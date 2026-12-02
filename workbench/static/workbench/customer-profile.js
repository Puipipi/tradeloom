(() => {
  const root = document.querySelector("#customer-profile");
  if (!root) return;
  const $ = (sel, parent = root) => parent.querySelector(sel);
  const control = name => $('[data-testid="profile-' + name + '"]');
  const customer = root.dataset.customer;
  const base = "/api/customers/" + encodeURIComponent(customer) + "/profile";
  const url = path => globalThis.TradeLoomBusiness?.businessUrl(path) || path;
  const kinds = {explicit:"客户明确表达", pattern:"多次互动规律", order_feedback:"单笔订单反馈", commitment:"跟进约定"};
  const sentiments = {positive:"正面", negative:"负面", mixed:"褒贬并存", neutral:"中性"};
  const roles = {buyer:"买方联系人", staff:"我方人员", other:"其他 / 待确认"};
  const statuses = {suggested:"待处理", accepted:"进行中", completed:"已完成", dismissed:"已放弃"};
  const reviews = {pending:"待核对", proposed:"待核对", verified:"已核实", rejected:"已驳回"};
  const errors = {
    contradictory_contact:"所选联系人与原文发言人不符。",
    contradictory_interaction_date:"发言日期与引用原文不符。",
    contradictory_order_reference:"原文中出现的订单号与所选订单不符，请缩小引用行范围或重新选单。",
    contradictory_commitment_date:"回访日期与原文中的约定不符。",
    missing_selected_source:"请保留至少一处来自所选聊天的引用。",
    erpnext_not_configured:"尚未配置 ERPNext，无法核对订单。",
    erpnext_customer_conflict:"该 ERPNext 客户与现有公司档案关联冲突，请检查公司和订单。",
    erpnext_order_conflict:"该 ERPNext 订单与已有归属冲突。",
    invalid_line_range:"请核对原文的起止行号。", speaker_review_required:"请标明发言人并选择对应买方联系人。", contradictory_speaker_label:"发言人与原文署名不符，请重新核对。", buyer_evidence_required:"此类观察需要买方本人的发言。", multiple_interactions_required:"请补充另一次互动的引用，或改为单次表达。", order_selection_required:"请为本条订单反馈选择同一笔订单。", commitment_date_required:"请填写约定日期。", mixed_contact_evidence:"请将不同联系人的观察分开核对。", invalid_buyer_attribution:"只有买方发言可以关联买方联系人。", contact_reference_conflict:"此标识已用于其他联系人。", followup_already_closed:"此任务已关闭。"};
  let state, passage, refreshing = false;
  let selectedSource = new URL(location.href).searchParams.get("source") || "";
  const message = value => { $("#profile-message").textContent = value; };
  const escape = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  function options(rows, selected) {
    return rows.map(([value,label]) => '<option value="' + escape(value) + '"' + (value === selected ? " selected" : "") + ">" + escape(label) + "</option>").join("");
  }
  const select = (label,key,rows,value) => '<label>' + label + '<select name="' + key + '">' + options(rows,value) + '</select></label>';
  const input = (label,key,value,type="text",extra="") => '<label>' + label + '<input type="' + type + '" name="' + key + '" value="' + escape(value) + '" ' + extra + '></label>';
  const text = (label,key,value) => '<label>' + label + '<textarea name="' + key + '">' + escape(value) + '</textarea></label>';
  function button(label, attrs="") {return '<button type="button" class="button secondary small' + (attrs.includes("data-excerpt") ? " profile-excerpt" : "") + '" ' + attrs + '>' + label + '</button>';}
  async function request(path, data, native=false) {
    const headers = {"Accept":"application/json"};
    const init = {credentials:"same-origin",headers};
    if (data !== undefined) {
      init.method = "POST";
      headers["X-CSRFToken"] = document.querySelector('meta[name="csrf-token"]')?.content || "";
      if (data instanceof FormData) init.body = data;
      else { headers["Content-Type"] = "application/json"; init.body = JSON.stringify(data); }
    }
    const res = await fetch(native ? path : url(base + path), init);
    const body = await res.json().catch(() => null);
    if (!res.ok || !body) throw Error(errors[body?.error_code] || body?.error?.message || body?.error || body?.error_code || "服务不可用（HTTP " + res.status + "）");
    return body;
  }
  const contactLabel = c => c.name + " · " + (c.reference || c.id.slice(-8));
  const orderLabel = o => (o.reference || "订单 " + o.id.slice(-8)) + " · " + o.occurred_on;
  const sourceLabel = s => s.display_name + " · " + s.line_count + " 行 · " + s.id.slice(-6);
  function citationForm(c) {
    return '<fieldset class="profile-citation"><legend>引用与归属</legend>' +
      select("原文来源","source_id",state.sources.map(s=>[s.id,sourceLabel(s)]),c.source_id) +
      input("起始行","start",c.start,"number",'min="1" required') + input("结束行","end",c.end,"number",'min="1" required') +
      input("原文发言人","speaker",c.speaker) + select("身份","role",Object.entries(roles),c.role) +
      select("对应联系人","contact_id",[["","待确认 / 无"] ,...state.contacts.map(v=>[v.id,contactLabel(v)])],c.contact_id) +
      select("所属订单","order_id",[["","未指定"],...state.orders.map(v=>[v.id,orderLabel(v)])],c.order_id) +
      input("发言日期","date",c.date,"date") + button("打开原文",'data-excerpt') +
      button("移除此引用",'data-remove') + '</fieldset>';
  }
  function evidence(c) {
    const source = state.sources.find(s=>s.id === c.source_id);
    const who = state.contacts.find(v=>v.id === c.contact_id);
    const order = state.orders.find(v=>v.id === c.order_id);
    const caption = [source?.display_name, "第 " + c.start + "–" + c.end + " 行", c.speaker, who && contactLabel(who), order && orderLabel(order), c.date].filter(Boolean).join(" · ");
    return '<button type="button" class="button secondary small profile-excerpt" data-source="' + escape(c.source_id) + '" data-start="' + escape(c.start) + '" data-end="' + escape(c.end) + '">' + escape(caption) + '</button>';
  }
  const scopes = {utterance:"本次表达", order_only:"仅限本单", future:"未来安排"};
  let markOffset = 0, nextMarkOffset = null, markRequest = 0;
  function quoteReference(turn, label) {
    const attrs = 'data-source="' + escape(turn.source_id) + '" data-start="' + escape(turn.line) +
      '" data-end="' + escape(turn.line) + '" data-from="' + escape(turn.start) + '" data-to="' + escape(turn.end) + '"';
    return '<p><strong>' + escape(label) + '</strong> ' + escape(turn.speaker || "发言人未定") + ' · ' +
      '<q>' + escape(turn.quote) + '</q> ' + button('查看第 ' + escape(turn.line) + ' 行',attrs) + '</p>';
  }
  const detailLabels = {dimension_label:"维度", basis_label:"判断依据", options:"可选项", aspect:"比较方面",
    direction:"偏好方向",condition:"适用条件",confound:"选择限制",owner:"要求提出方",target:"评价对象",opinion:"表达内容",polarity:"评价方向",
    reported:"转述", criteria:"比较条件", quantity:"数量", required:"必备条件",
    choices:"给出的选项", choice:"选中内容", action:"动作", resolved:"已对应到选项", sentiment:"反馈方向", topic:"涉及事项"};
  function markDetails(details) {
    return Object.entries(details || {}).flatMap(([key,value]) => {
      if (!(key in detailLabels) || value == null || value === "") return [];
      const format = item => typeof item === "boolean" ? (item ? "是" : "否")
        : typeof item === "object" ? Object.values(item).map(format).join(" · ") : (sentiments[item] || String(item));
      return ["<p>" + detailLabels[key] + " · " + escape(format(value)) + "</p>"];
    }).join("");
  }
  function markCard(mark, allowProposal) {
    const order = state.orders.find(o=>o.id === mark.order_id);
    const association = order ? orderLabel(order) : mark.order_reference ? mark.order_reference + "（档案订单待匹配）" : "未确定具体订单";
    const linked = allowProposal && state.observations.find(o=>o.mark_ids?.includes(mark.id));
    return '<article class="alias-resolve-card" data-mark="' + escape(mark.id) + '"><strong>' + escape(mark.meaning) + '</strong>' +
      '<p>' + escape(scopes[mark.scope] || "适用范围待核对") + ' · ' + escape(roles[mark.role] || "身份待确认") + ' · ' + escape(association) + '</p>' +
      quoteReference(mark.evidence,"标注原话") + (mark.related || []).map(turn=>quoteReference(turn,"关联上下文")).join("") +
      markDetails(mark.details) +
      (mark.decision_maker ? '<p>话中提及的决策人 · ' + escape(mark.decision_maker) + '</p>' : "") +
      (mark.uncertainty ? '<p>待核对 · ' + escape(mark.uncertainty) + '</p>' : "") +
      (linked ? '<a href="#profile-observation-' + escape(linked.id) + '">查看关联观察（' + escape(reviews[linked.status] || linked.status) + '）</a>' :
        allowProposal ? button("生成待复核观察",'data-propose-mark="' + escape(mark.id) + '"') : "") + '</article>';
  }
  async function loadMarks(offset=0) {
    const sequence = ++markRequest, source = selectedSource;
    const list = $("#profile-mark-list");
    $("#profile-marks-prev").disabled = $("#profile-marks-next").disabled = true;
    list.textContent = "";
    if (!$("#profile-marks").open) return;
    if (!source) { list.textContent = "请先选择聊天记录。"; return; }
    list.textContent = "正在读取标注…";
    try {
      const page = await request("/sources/" + encodeURIComponent(source) + "/marks?offset=" + offset + "&limit=20");
      if (sequence !== markRequest || source !== selectedSource) return;
      markOffset = page.offset;
      nextMarkOffset = page.next_offset;
      list.innerHTML = page.items.length ? '<p>第 ' + (page.offset+1) + '–' + (page.offset+page.items.length) + ' 条，共 ' + page.total +
        ' 条</p>' + page.items.map(mark=>markCard(mark,true)).join("") : '<p>这份聊天尚无匹配标注。</p>';
      $("#profile-marks-prev").disabled = markOffset === 0;
      $("#profile-marks-next").disabled = nextMarkOffset == null;
    } catch (error) { if (sequence === markRequest) list.textContent = error.message; }
  }
  function observation(o) {
    return '<article class="customer-action-card" id="profile-observation-' + escape(o.id) + '"><span class="status-pill">' + escape(reviews[o.status] || o.status) + '</span><h4>' + escape(o.aspect) + ' · ' + escape(sentiments[o.sentiment]) + '</h4><p>' + escape(kinds[o.kind]) + ' · ' + escape(o.statement) + '</p>' +
      (o.uncertainty ? '<p>待确认事项 · ' + escape(o.uncertainty) + '</p>' : '') +
      (o.recommendation ? '<p>下次联系建议 · ' + escape(o.recommendation) + '</p>' : '') +
      o.citations.map(evidence).join(" ") + '<details><summary>核对、修正与确认</summary><form class="identity-operation-form" data-observation="' + escape(o.id) + '" data-testid="profile-observation-' + escape(o.id) + '">' +
      (o.marks || []).map(mark=>'<fieldset><legend>关联规则证据</legend>' + markCard(mark,false) +
        '<label><input type="checkbox" name="mark_id" value="' + escape(mark.id) + '" checked>保留此证据关联</label></fieldset>').join("") +
      select("依据类型","kind",Object.entries(kinds),o.kind) + input("方面","aspect",o.aspect,"text","required") + text("观察","statement",o.statement) +
      select("反馈方向","sentiment",Object.entries(sentiments),o.sentiment) + text("下一步建议","recommendation",o.recommendation) + text("不确定或冲突之处","uncertainty",o.uncertainty) +
      input("约定回访日期","due_on",o.due_on,"date") + '<label><input type="checkbox" name="outstanding" ' + (o.outstanding ? "checked" : "") + '>订单反馈尚待跟进</label><div data-citations>' +
      o.citations.map(citationForm).join("") + '</div>' + button("添加其他证据",'data-add') +
      '<div class="button-row"><button class="button primary" value="verified">确认入档</button><button class="button secondary" value="rejected" formnovalidate>驳回</button></div></form></details></article>';
  }
  const dimensions = [
    ["price","价格、比价与溢价条件"], ["information","信息格式与选品分工"],
    ["tradeoff","取舍条件与实际选择"], ["decision_evidence","决策人与所需凭证"],
    ["experience","产品、条款、流程与合作体验"],
  ];
  const bases = {customer_stated:"客户明说", observed_choice:"实际选择", assistant_inferred:"助手推断"};
  function findingCorrection(id) {
    return button("核对与修正观察",'data-edit-observation="' + escape(id) + '"');
  }
  function renderDimensions(contact, order) {
    const profile = state.profile_dimensions || {};
    const byId = new Map(state.observations.map(o=>[o.id,o]));
    const orderName = id => {
      const row = state.orders.find(o=>o.id === id);
      return row ? orderLabel(row) : "订单未确定";
    };
    const person = id => {
      const row = state.contacts.find(c=>c.id === id);
      return row ? contactLabel(row) : "联系人待确认";
    };
    const findings = (profile.findings || []).filter(f=>(!contact || f.contact_id === contact) && (!order || f.order_id === order));
    const renderFinding = f => {
      const obs = byId.get(f.observation_id);
      return '<article class="customer-action-card" data-profile-finding="' + escape(f.observation_id) + '"><p><strong>' +
        escape(f.basis_label || bases[f.basis] || "依据待核对") + '</strong> · ' + escape(person(f.contact_id)) +
        (f.order_id ? ' · ' + escape(orderName(f.order_id)) : '') + '</p><p>' + escape(f.statement) + '</p>' +
        markDetails(f.details) + (obs?.uncertainty ? '<p>待确认或存在分歧 · ' + escape(obs.uncertainty) + '</p>' : '') +
        (f.citations || []).map(evidence).join(" ") +
        (obs?.marks?.length ? '<details><summary>原句与关联发言</summary>' + obs.marks.map(m=>markCard(m,false)).join("") + '</details>' : '') +
        (f.recommendation ? '<p>下次联系 · ' + escape(f.recommendation) + '</p>' : '') +
        findingCorrection(f.observation_id) + '</article>';
    };
    $("#profile-dimension-findings").innerHTML = dimensions.map(([key,title])=>{
      const rows = findings.filter(f=>f.dimension === key);
      return '<section data-dimension="' + key + '"><h4>' + title + '</h4>' +
        (rows.length ? rows.map(renderFinding).join("") : '<p>当前范围暂无已复核依据。</p>') + '</section>';
    }).join("");
    const allOrders = sequence => [...sequence.support,...sequence.contrary];
    const sequences = (profile.sequences || []).filter(s=>(!contact || s.contact_id === contact) &&
      (!order || allOrders(s).some(o=>o.order_id === order)));
    function examples(records, title) {
      if (!records.length) return '<p>' + title + ' · 暂无已复核记录。</p>';
      return '<details><summary>' + title + '（' + new Set(records.map(r=>r.order_id)).size + ' 笔订单）</summary>' +
        records.map(r=>'<p>' + escape(orderName(r.order_id)) + (r.order_id === order ? ' · 当前所选' : '') +
          '</p>' + r.citations.map(evidence).join(" ")).join("") + '</details>';
    }
    $("#profile-sequences").innerHTML = sequences.map(s=>{
      const supportingIds = new Set(s.support.flatMap(r=>r.observation_ids));
      const advice = findings.find(f=>f.contact_id === s.contact_id && supportingIds.has(f.observation_id) && f.recommendation)
        || (profile.findings || []).find(f=>f.contact_id === s.contact_id && supportingIds.has(f.observation_id) && f.recommendation);
      return '<article data-sequence-contact="' + escape(s.contact_id) + '" class="customer-action-card"><strong>' +
        escape(person(s.contact_id)) + ' · ' + escape(s.steps.join(" → ")) + '</strong><p>该顺序有 ' + escape(s.order_count) +
        ' 笔独立订单支持。</p>' + examples(s.support,"支持此顺序") + examples(s.contrary,"相反例证") +
        (advice ? '<p>下次联系 · ' + escape(advice.recommendation) + '</p>' + advice.citations.map(evidence).join(" ") : '') + '</article>';
    }).join("") || '<p>当前范围尚无可确认的跨订单重复步骤。</p>';
  }
  function renderObservations() {
    const contact = $("#profile-filter-contact").value, order = $("#profile-filter-order").value;
    renderDimensions(contact, order);
    const rows = state.observations.filter(o => !contact && !order || o.citations.some(c =>
      (!contact || c.contact_id === contact) && (!order || c.order_id === order)));
    $("#profile-observations").innerHTML = rows.map(observation).join("") ||
      (contact || order ? "<p>该联系人或订单暂无匹配观察。</p>" : "<p>尚无聊天观察。导入聊天并提交分析后，可在这里复核结果。</p>");
  }
  function task(row) {
    const id = escape(row.id);
    const order = state.orders.find(o => o.id === row.order_event_id);
    const orderEvidence = order ? '<p>最近订单 · ' + escape(orderLabel(order)) + '</p>' : '';
    return '<article class="customer-action-card" data-task-card="' + id + '"><strong>' + escape(row.suggestion) + '</strong><p>依据 · ' + escape(row.reason) + '</p>' + orderEvidence +
      row.citations.map(evidence).join(" ") + '<form class="identity-operation-form" data-task="' + id + '" data-testid="profile-task-' + id + '">' +
      input("负责人","owner",row.owner) + input("截止日期","due_on",row.due_on,"date") + select("状态","status",row.allowed_statuses.map(status=>[status,statuses[status]]),row.status) +
      text("跟进结果","outcome",row.outcome) + '<button class="button secondary small">保存任务</button></form></article>';
  }
  function renderTasks(rows, keepDrafts) {
    const list = $("#profile-tasks");
    if (!keepDrafts) list.replaceChildren();
    for (const row of rows) {
      const card = [...list.children].find(el=>el.dataset.taskCard === row.id);
      if (card && (card.dataset.dirty || card.contains(document.activeElement))) continue;
      if (card) card.outerHTML = task(row);
      else list.insertAdjacentHTML("beforeend",task(row));
    }
    list.querySelector("[data-empty]")?.remove();
    if (!rows.length) list.innerHTML = '<p data-empty>暂无回访任务。</p>';
  }
  let monitoredSession = null;
  async function monitorAnalysis(sessionId, source) {
    monitoredSession = sessionId;
    const path = "/tradeloom/customer-analysis?" + new URLSearchParams({
      session_id:sessionId, customer_id:customer, source_id:source});
    const label = $("#profile-run");
    for (let attempt=0; attempt<120; attempt++) {
      await new Promise(resolve=>setTimeout(resolve, attempt < 8 ? 1000 : 5000));
      if (monitoredSession !== sessionId || selectedSource !== source) return;
      let run;
      try { run = await request(path, undefined, true); }
      catch { label.textContent = "暂时无法查询分析进度，可刷新档案查看已生成的观察。会话 " + sessionId; return; }
      if (monitoredSession !== sessionId || selectedSource !== source) return;
      if (run.status === "failed" || run.status === "completed") {
        const editing = root.querySelector("form[data-observation][data-dirty], [data-task-card][data-dirty], details[open] form[data-observation]");
        const complete = run.status === "completed";
        label.textContent = (complete ? "分析完成" : "分析未完成，请检查客户助手后重试") +
          "，成功提交观察 " + run.proposals + " 次。" + (editing ? "保存当前编辑后可刷新档案。" : "") + " 会话 " + sessionId;
        if (!editing) await refresh();
        return;
      }
      label.textContent = "客户助手正在分析。会话 " + sessionId;
    }
    label.textContent = "客户助手仍在处理，可刷新档案查看结果。会话 " + sessionId;
  }
  function selectSource(value) {
    if (value !== selectedSource) {
      monitoredSession = null;
      markOffset = 0;
      $("#profile-run").textContent = "";
    }
    selectedSource = value;
    inquiryPanel?.setSource(state?.sources.find(s=>s.id === value));
    const loc = new URL(location.href);
    if (value) loc.searchParams.set("source", value); else loc.searchParams.delete("source");
    history.replaceState(history.state, "", loc);
  }
  async function refresh(tasksOnly=false) {
    if (tasksOnly && refreshing) return;
    refreshing = true;
    try {
      const next = await request("");
      if (!tasksOnly || !state) {
        state = next;
        $("#profile-contacts").innerHTML = state.contacts.map(v=>"<li>" + escape(contactLabel(v)) + "</li>").join("") || "<li>尚无联系人</li>";
        $("#profile-orders").innerHTML = state.orders.map(o=>"<li>" + escape(orderLabel(o)) + ' ' + (Object.keys(o.erpnext || {}).length ? escape([o.erpnext.customer?.name,o.erpnext.sales_order?.name].filter(Boolean).join(" · ")) : button("核对 ERPNext",'data-order="' + escape(o.id) + '"')) + "</li>").join("") || "<li>尚无已入账订单</li>";
        control("source").innerHTML = options(state.sources.map(s=>[s.id,sourceLabel(s)]), selectedSource);
        selectedSource = control("source").value;
        inquiryPanel?.setSource(state.sources.find(s=>s.id === selectedSource));
        $("#profile-preview").disabled = control("analyze").disabled = !selectedSource;
        const contactFilter = $("#profile-filter-contact"), orderFilter = $("#profile-filter-order");
        contactFilter.innerHTML = options([["","所有联系人"],...state.contacts.map(c=>[c.id,contactLabel(c)])],contactFilter.value);
        orderFilter.innerHTML = options([["","所有订单"],...state.orders.map(o=>[o.id,orderLabel(o)])],orderFilter.value);
        renderObservations();
        loadMarks(markOffset);
      }
      renderTasks(next.tasks, tasksOnly);
    } finally { refreshing = false; }
  }
  async function openPassage(id,start,end,from=null,to=null) {
    const source = state.sources.find(s=>s.id === id);
    if (!source) throw Error("请选择聊天来源。");
    const lines = await request("/sources/" + encodeURIComponent(id) + "/excerpt?start=" + start + "&end=" + end);
    passage = {id,start,end,total:source.line_count};
    $("#profile-passage-label").textContent = sourceLabel(source);
    $("#profile-lines").textContent = lines.map(line=>line.line + "  " + line.text).join("\n");
    if (lines.length === 1 && Number.isInteger(from) && Number.isInteger(to) && from >= 0 && to > from) {
      const chars = Array.from(lines[0].text);
      if (to <= chars.length) {
        const highlight = document.createElement("mark");
        highlight.textContent = chars.slice(from,to).join("");
        $("#profile-lines").replaceChildren(start + "  " + chars.slice(0,from).join(""),highlight,chars.slice(to).join(""));
      }
    }
    $("#profile-prev").disabled = start <= 1;
    $("#profile-next").disabled = end >= source.line_count;
    if (!$("#profile-passage").open) $("#profile-passage").showModal();
  }
  const inquiryPanel = globalThis.TradeLoomCustomerInquiry?.({
    root:$("#customer-inquiry"), customer, request, openPassage,
    refreshTasks:()=>refresh(true), contacts:()=>state?.contacts || []
  });
  const readFields = form => Object.fromEntries(new FormData(form));
  root.addEventListener("input", ev => {
    const card = ev.target.closest("[data-task-card]");
    if (card) card.dataset.dirty = "true";
    const observationForm = ev.target.closest("form[data-observation]");
    if (observationForm) observationForm.dataset.dirty = "true";
  });
  $("#profile-filter-contact").addEventListener("change",renderObservations);
  $("#profile-filter-order").addEventListener("change",renderObservations);
  $("#profile-marks").addEventListener("toggle",()=>loadMarks());
  control("source").addEventListener("change", ev=>{ selectSource(ev.target.value); loadMarks(); });
  root.addEventListener("submit", async ev => {
    const form = ev.target;
    if (form.method === "dialog") return;
    ev.preventDefault();
    const submit = ev.submitter;
    if (submit) submit.disabled = true;
    try {
      if (form === control("contact")) {
        await request("/contacts",readFields(form)); form.reset();
      } else if (form === control("upload")) {
        const result = await request("/sources",new FormData(form));
        selectSource(result.source_id); form.reset();
      } else if (form.dataset.task) {
        await request("/tasks/" + form.dataset.task,readFields(form));
        delete form.closest("[data-task-card]").dataset.dirty;
      } else if (form.dataset.observation) {
        const data = {status:submit.value};
        if (data.status === "verified") {
          for (const key of ["kind","aspect","statement","sentiment","recommendation","uncertainty","due_on"]) data[key] = form.elements.namedItem(key).value;
          const original = state.observations.find(o=>o.id === form.dataset.observation);
          if (original?.mark_ids?.length) {
            const removed = new Set([...form.querySelectorAll('[name="mark_id"]:not(:checked)')].map(el=>el.value));
            data.mark_ids = original.mark_ids.filter(id=>!removed.has(id));
          }
          data.outstanding = form.elements.outstanding.checked;
          data.citations = [...form.querySelectorAll(".profile-citation")].map(el=>{
            const c = Object.fromEntries([...el.querySelectorAll("[name]")].map(f=>[f.name,f.value]));
            c.start = Number(c.start); c.end = Number(c.end); return c;
          });
        }
        await request("/observations/" + form.dataset.observation,data);
      }
      await refresh(); message("已保存。");
    } catch (err) { message(err.message); }
    finally { if (submit) submit.disabled = false; }
  });
  root.addEventListener("click", async ev => {
    const b = ev.target.closest("button");
    if (!b || b.type !== "button") return;
    try {
      if (b === control("refresh")) { await refresh(); message("档案已刷新。"); }
      else if (b === control("analyze")) {
        b.disabled = true;
        const source = selectedSource;
        const run = await request("/tradeloom/customer-analysis",{customer_id:customer,source_id:source},true);
        if (source !== selectedSource) return;
        if (!run.sessionId || run.status !== "submitted") throw Error("未收到客户助手的提交回执。");
        $("#profile-run").textContent = "已提交给客户助手。会话 " + run.sessionId;
        monitorAnalysis(run.sessionId, source).catch(err=>message(err.message));
      } else if (b === $("#profile-marks-prev")) await loadMarks(Math.max(0,markOffset-20));
      else if (b === $("#profile-marks-next")) await loadMarks(nextMarkOffset);
      else if (b.dataset.proposeMark) {
        const source = selectedSource;
        b.disabled = true;
        try {
          await request("/sources/" + encodeURIComponent(source) + "/marks/" + encodeURIComponent(b.dataset.proposeMark) + "/propose",{});
          if (source === selectedSource) { await refresh(); message("已生成待复核观察，请核对后确认。"); }
        } finally { b.disabled = false; }
      } else if (b.dataset.editObservation) {
        const card = document.getElementById("profile-observation-" + b.dataset.editObservation);
        const form = card?.querySelector("form[data-observation]");
        if (form) {
          form.closest("details").open = true;
          form.querySelector("[name=statement]").focus();
        }
      } else if (b.dataset.order) {
        await request("/orders/" + b.dataset.order + "/erpnext",{}); await refresh(); message("已核对 ERPNext 订单。");
      } else if (b === $("#profile-preview")) {
        const s = state.sources.find(v=>v.id === selectedSource);
        await openPassage(s.id,1,Math.min(30,s.line_count));
      } else if (b === $("#profile-prev")) await openPassage(passage.id,Math.max(1,passage.start-30),passage.start-1);
      else if (b === $("#profile-next")) await openPassage(passage.id,passage.end+1,Math.min(passage.total,passage.end+30));
      else if (b.dataset.source) await openPassage(b.dataset.source,Number(b.dataset.start),Number(b.dataset.end),Number(b.dataset.from),Number(b.dataset.to));
      else if (b.hasAttribute("data-excerpt")) {
        const c = b.closest("fieldset");
        await openPassage($("[name=source_id]",c).value,Number($("[name=start]",c).value),Number($("[name=end]",c).value));
      } else if (b.hasAttribute("data-remove")) b.closest("fieldset").remove();
      else if (b.hasAttribute("data-add")) $("[data-citations]",b.form).insertAdjacentHTML("beforeend",citationForm({source_id:selectedSource,start:1,end:1,role:"other"}));
    } catch (err) { message(err.message); }
    finally { if (b === control("analyze")) b.disabled = !selectedSource; }
  });
  const tick = () => { if (!document.hidden && state) refresh(true).catch(err=>message(err.message)); };
  document.addEventListener("visibilitychange",tick);
  setInterval(tick,60000);
  refresh().catch(err=>message(err.message));
})();

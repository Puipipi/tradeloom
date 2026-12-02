/* Staff inquiry assessment in the context of one explicitly selected conversation. */
globalThis.TradeLoomCustomerInquiry = function ({root, customer, request, openPassage, refreshTasks, contacts}) {
  if (!root) return;
  const get = id => root.querySelector("#inquiry-" + id);
  const speakerPrefix = /^\s*(?:\[?\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?\]?\s*)?([^：:\n]{1,60})[：:]\s*/;
  const sellerName = /^(?:我方|销售|客服|业务员|staff|seller|sales)(?:$|小|[-_·(（])/i;
  let source, generation = 0, range, speakers = [];
  const node = (tag, value="") => Object.assign(document.createElement(tag), {textContent:value});
  const say = text => { get("status").textContent = text; };
  const path = suffix => "/sources/" + encodeURIComponent(source.id) + suffix;
  function clearResult() {
    generation++;
    get("result").replaceChildren();
    get("native-status").textContent = "";
    say("");
  }
  function setSource(next) {
    if (next?.id === source?.id) return;
    source = next;
    clearResult();
    speakers = [];
    range = null;
    get("buyer").replaceChildren(); renderStaff();
    get("lines").textContent = "";
    get("topic").value = "";
    get("start").value = next ? 1 : "";
    get("end").value = next ? Math.min(next.line_count,40) : "";
    for (const name of ["start","end"]) get(name).max = next?.line_count || 1;
    if (root.open) readRange().catch(error=>say(error.message));
  }
  function renderStaff(previous) {
    const group = get("staff");
    group.replaceChildren(node("legend","我方发言人（可多选）"));
    for (const name of speakers.filter(s=>s !== get("buyer").value)) {
      const label = node("label");
      const checkbox = node("input");
      checkbox.type = "checkbox"; checkbox.value = name;
      checkbox.checked = previous ? previous.includes(name) : sellerName.test(name);
      label.append(checkbox, name); group.append(label);
    }
  }
  function bounds() {
    if (!source) throw Error("请先导入并选择一份聊天记录。");
    const start = Number(get("start").value), end = Number(get("end").value);
    if (!Number.isInteger(start) || !Number.isInteger(end) || start < 1 || end < start || end > source.line_count || end-start >= 200)
      throw Error("请选择来源内连续的 1 至 200 行。");
    return {start,end};
  }
  async function readRange() {
    clearResult();
    range = null;
    get("lines").textContent = "";
    speakers = []; get("buyer").replaceChildren(); renderStaff();
    const {start,end} = bounds();
    const revision = generation;
    const rows = await request(path("/excerpt?start=" + start + "&end=" + end));
    if (revision !== generation) return;
    range = {start,end};
    get("lines").textContent = rows.map(row=>row.line + "  " + row.text).join("\n");
    speakers = [...new Set(rows.map(row=>row.text.match(speakerPrefix)?.[1]?.trim()).filter(Boolean))];
    const known = contacts();
    get("buyer").append(new Option("请选择买方发言人",""));
    for (const name of speakers) {
      const matched = known.filter(c=>c.name === name);
      const label = matched.length === 1 && matched[0].reference ? name + " · " + matched[0].reference : name;
      get("buyer").append(new Option(label,name));
    }
    const candidates = speakers.filter(name=>known.some(c=>c.name === name) || /^(买方|客户|buyer)$/i.test(name));
    if (candidates.length === 1) get("buyer").value = candidates[0];
    renderStaff();
    if (!speakers.length) say("所选范围没有可识别的发言人，请检查行号及原文署名。");
  }
  function selection() {
    const {start,end} = bounds();
    if (range?.start !== start || range?.end !== end) throw Error("行号已变化，请先读取这段原文。");
    const buyer = get("buyer").value;
    if (!buyer) throw Error("请选择本次询盘的买方发言人。");
    const staff = [...get("staff").querySelectorAll("input:checked")].map(el=>el.value);
    const topic = get("topic").value.trim();
    return {start,end,buyer,staff,...(topic ? {topic} : {})};
  }
  function cite(container, citations) {
    for (const c of citations || []) {
      if (c.source_id !== source.id || !c.line) continue;
      const b = node("button","第 " + c.line + " 行 · " + (c.speaker || "发言人待核对") + " · " + c.quote);
      b.type = "button"; b.className = "button secondary small";
      b.addEventListener("click",()=>openPassage(c.source_id,c.line,c.line,c.start,c.end).catch(error=>say(error.message)));
      container.append(b);
    }
  }
  function unknowns(container, values) {
    if (!values?.length) return;
    const line = node("p","待确认 · " + values.join("；")); container.append(line);
  }
  function display(data) {
    const out = get("result"); out.replaceChildren();
    for (const [key,title] of [["project","项目需求"],["fit","与书面供货条件的匹配"],["progress","双方推进情况"]]) {
      const axis = data.axes[key];
      const section = node("section"); section.append(node("h4",title + (axis.status_label ? " · " + axis.status_label : "")),node("p",axis.summary));
      for (const f of axis.findings) {
        const line = node("p",f.label + " · " + f.value); section.append(line); cite(section,f.citations);
        if (f.catalog_ref) {
          const ref = f.catalog_ref;
          section.append(node("p","商品依据 · " + ref.sku + " · " + ref.field + " · " + (ref.revision_id || ref.product_id)));
        }
      }
      unknowns(section,axis.unknowns); out.append(section);
    }
    unknowns(out,data.unknowns);
    const a = data.action;
    const next = node("section");
    next.append(node("h4","下一步 · " + a.label),node("p",a.reason));
    cite(next,a.citations);
    if (a.question) next.append(node("p",(a.question.endsWith("？") ? "建议先问 · " : "建议任务 · ") + a.question));
    if (a.window || a.due_on) next.append(node("p","联系时间 · " + [a.window,a.due_on].filter(Boolean).join(" · ")));
    if (a.followup_allowed && a.kind !== "stop_quote") {
      const button = node("button","建立内部跟进任务");
      button.type="button"; button.className="button secondary"; next.append(button);
      button.addEventListener("click",async()=>{
        const revision = generation;
        button.disabled = true;
        try {
          await request(path("/inquiries/" + encodeURIComponent(data.id) + "/followup"),{});
          if (revision !== generation) return;
          button.textContent="已建立内部任务"; await refreshTasks();
        } catch (error) { if (revision === generation) {say(error.message); button.disabled=false;} }
      });
    }
    out.append(next);
  }
  async function assess(native) {
    const selected = selection();
    const revision = ++generation;
    const sourceId = source.id;
    const data = await request(path("/inquiries/assess"),selected);
    if (revision !== generation) return;
    display(data);
    say("已按所选原文评估。");
    if (!native) return;
    const label = get("native-status");
    label.textContent = "正在提交给客户助手…";
    const run = await request("/tradeloom/customer-analysis",{customer_id:customer,source_id:sourceId,inquiry:selected},true);
    if (revision !== generation) return;
    if (run.status !== "submitted" || !run.sessionId) throw Error("未收到客户助手回执。");
    label.textContent = "客户助手已收到所选询盘。";
    const query = new URLSearchParams({session_id:run.sessionId,customer_id:customer,source_id:sourceId});
    for (let i=0;i<120;i++) {
      await new Promise(resolve=>setTimeout(resolve,i<8 ? 1000 : 5000));
      if (revision !== generation) return;
      const result = await request("/tradeloom/customer-analysis?" + query,undefined,true);
      if (revision !== generation) return;
      if (result.status === "completed" || result.status === "failed") {
        label.textContent = result.status === "completed" ? "客户助手分析完成。" : "客户助手分析未完成，仍可查看原文评估。";
        if (result.assessment?.id === data.id && result.assessment?.axes && result.status === "completed") {
          display(result.assessment);
          label.textContent = "客户助手已读取所选询盘的证据评估。";
        }
        return;
      }
    }
    label.textContent = "客户助手仍在处理。会话 " + run.sessionId;
  }
  root.addEventListener("toggle",()=>{ if (root.open && !range) readRange().catch(error=>say(error.message)); });
  get("read").addEventListener("click",()=>readRange().catch(error=>say(error.message)));
  get("buyer").addEventListener("change",()=>{clearResult();renderStaff();});
  for (const id of ["start","end","topic","staff"]) get(id).addEventListener("input",clearResult);
  for (const id of ["assess","native"]) get(id).addEventListener("click",()=>{
    assess(id === "native").catch(error=>{say(error.message);get("native-status").textContent="";});
  });
  return {setSource};
};

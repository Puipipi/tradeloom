"use strict";
(() => {
  const box = document.querySelector("[data-expense-preview]");
  const form = document.getElementById("step-form");
  if (!box || !form) return;
  const currency = box.dataset.currency;
  const {direction, day, amount, ref, expense_lines: lines} = form.elements;
  if (!/^[A-Z]{3}$/.test(currency) || !direction || !day || !amount || !ref || !lines) return;

  const source = box.querySelector("textarea");
  const list = box.querySelector("ol");
  const status = box.querySelector("[role=status]");
  const review = box.querySelector("[data-review]");
  const confirm = review.querySelector("input");
  const fill = review.querySelector("button");
  const scale = 1000000n;
  const maximum = 999999999n * scale;

  // Use the same positive, six-place amounts as the payment form.
  function units(value) {
    const [whole, fraction = ""] = value.replaceAll(",", "").split(".");
    return BigInt(whole) * scale + BigInt(fraction.padEnd(6, "0"));
  }
  function display(value) {
    const fraction = String(value % scale).padStart(6, "0").replace(/0+$/, "");
    return String(value / scale) + (fraction ? "." + fraction : "");
  }

  function parse(text) {
    if (!text.trim() || text.length > 1200) throw Error("请粘贴一笔杂费，最多 1200 字。");
    let rest = text.trim().replace(/[０-９Ａ-Ｚａ-ｚ＋＝，．：（）]/g,
      c => String.fromCharCode(c.charCodeAt(0) - 0xfee0));
    // Only this narrow date annotation is recognized. Never copy payment status or reference.
    const stamp = rest.match(/\(\s*(\d{1,2})月(\d{1,2})日\s*(?:付清微信|微信付清|微信支付)?\s*\)$/);
    if (stamp) rest = rest.slice(0, stamp.index).trim();
    const items = [];
    const seen = new Set();
    let declared = null;
    let marked = false;
    function readAmount() {
      const match = rest.match(/^(人民币|美元|欧元|[a-z]{3})?\s*(\d{1,3}(?:,\d{3}){1,2}|\d{1,9})(\.\d{1,6})?\s*(人民币|美元|欧元|元|[a-z]{3})?/i);
      if (!match) throw Error("每项请写费用名称和正数金额。币种请用 RMB、CNY 或本单的三字母代码标明。");
      for (const code of [match[1], match[4]].filter(Boolean)) {
        const key = code.toUpperCase();
        const actual = ({人民币: "CNY", 元: "CNY", RMB: "CNY", 美元: "USD", 欧元: "EUR"})[key] || key;
        if (actual !== currency) throw Error("币种与本单 " + currency + " 不一致，请分开核对。");
        marked = true;
      }
      const value = units(match[2] + (match[3] || ""));
      if (value <= 0n || value > maximum) throw Error("金额必须大于零且不超过 999999999。");
      rest = rest.slice(match[0].length).trimStart();
      return value;
    }

    while (rest) {
      const total = rest.match(/^(?:=|(?:总计|合计|共计)\s*[:=]?)\s*/);
      if (total) {
        rest = rest.slice(total[0].length);
        declared = readAmount();
        if (rest) throw Error("仅支持末尾一个合计，请将不同凭证、日期或多笔合计分开。");
        break;
      }
      const separator = items.length && rest.match(/^([+、,])\s*/);
      if (separator) rest = rest.slice(separator[0].length);
      const heading = rest.match(/^(货代费?|拖车费?|过磅费?|报关费?|装柜(?:劳务费?|费)|工资|包材费?|银行费用|银行手续费)\s*:?\s*/);
      let label;
      if (heading) {
        label = heading[1];
        const key = label.replace(/费$/, "").replace("装柜劳务", "装柜");
        if (seen.has(key)) throw Error("同名费用出现多次，请核对是否重复粘贴。装柜劳务可用加号拆分。");
        seen.add(key);
        rest = rest.slice(heading[0].length);
      } else if (separator && separator[1] === "+" && items.at(-1).label.startsWith("装柜")) {
        label = items.at(-1).label;
      } else {
        throw Error("有无法核对的内容。请检查金额、标点、日期或流水号，只保留同一笔的分项和合计。");
      }
      items.push({label, value: readAmount()});
    }
    if (!items.length) throw Error("请补充费用分项，不能只填合计。");
    if (/[\r\n]/.test(text.trim()) && items.length > 1 && declared === null) {
      throw Error("多行分项请在末尾写明同一笔的合计，不同凭证请分开。");
    }
    const sum = items.reduce((total, item) => total + item.value, 0n);
    return {items, sum, declared, marked, stamp};
  }

  const comparison = box.querySelector("[data-expense-comparison]");
  const {expense_type: category, container_no: container} = form.elements;
  let ledger;
  try {
    ledger = JSON.parse(box.querySelector("#expense-ledger")?.textContent || "null");
  } catch { /* An unavailable comparison must not break the local preview. */ }

  function fee(label) {
    if (label === "银行手续费") return "银行费用";
    if (label.startsWith("装柜")) return "装柜劳务";
    return label.replace(/费$/, "");
  }
  const money = value => /^\d{1,9}(?:\.\d{1,6})?$/.test(value) ? units(String(value)) : null;
  const signature = (value, label) => String(value) + "|" + fee(label);
  function compare({sum, marked, items}) {
    if (!Array.isArray(ledger)) return "本次未取得比对资料，请重新打开订单核对。";
    if (!marked) return "原文没有标明币种，暂不比对。请按凭证补充币种。";
    if (!day.value || !day.validity.valid) return "缺完整记账日，暂不比对。";
    const reference = ref.value.trim();
    const same = ledger.filter(row => !row.supplier && row.day === day.value && money(row.amount) === sum);
    const hint = same.length ? "同日同额有 " + same.length + " 笔，不能仅凭金额和日期认定。" : "";
    if (!reference) return hint + "请按原件填写下方银行流水或凭证编号后重新预览。";
    const matches = ledger.filter(row => row.ref.toLowerCase() === reference.toLowerCase());
    if (matches.length > 1) return "编号重复，无法唯一比对，请核对原始流水。";
    if (!matches.length || matches[0].ref !== reference)
      return hint + "本单没有完全相同的支出编号，请核对大小写和原始凭证。";
    const [row] = matches;
    if (row.supplier) return row.supplier === "withdrawn" ?
      "该编号曾关联采购付款，现已撤回。请到供应商账期核对用途。" :
      "该编号已关联采购付款。请到供应商账期核对，勿作杂费重复录入。";
    if (!row.day || money(row.amount) === null) return "同编号记录缺少有效日期或金额，请查原始流水。";
    if (row.day !== day.value || money(row.amount) !== sum)
      return "同编号记录的记账日或金额不同，请核对原始流水。";
    if (row.container !== (container?.value.trim() || ""))
      return "同编号记录的柜号或装运批号不一致或仅一方填写，请核对。";
    const types = new Set(items.map(item => fee(item.label)));
    if (category?.value && row.category && category.value !== row.category)
      return "表单与同编号记录的费用类别不同，请人工核对。";
    for (const type of [category?.value, row.category]) {
      if (type && type !== "其他" && !types.has(type)) return "费用类别与分项不符，请核对原始流水。";
    }
    if (row.lines !== null) {
      const saved = row.lines.map(([value, label]) => signature(money(value), label)).sort();
      const parsed = items.map(item => signature(item.value, item.label)).sort();
      if (!saved.length || saved.length !== parsed.length || saved.some((line, i) => line !== parsed[i]))
        return "同编号记录的分项不同或含自由文字，请人工对照明细。";
    } else if (!row.category || row.category === "其他" || types.size !== 1) {
      return "同编号记录缺少可核对的费用类别或完整分项，暂不列为候选。";
    }
    if (!confirm.checked) return "同编号记录待核实。请核对下方记账日（含年份）和币种后勾选确认。";
    return "待核对候选 · " + reference + " · " + day.value + " · " + currency + " " + display(sum) +
      (row.lines ? " · 分项一致。" : " · 费用类别一致，原流水未列分项。") + "请查看已记录明细，勿重复登记。";
  }
  function showComparison() {
    if (!comparison) return;
    comparison.querySelector("p").textContent = proposal ? compare(proposal.parsed) : "";
    comparison.hidden = !proposal;
  }

  let proposal;
  const current = () => [source, direction, day, ref, amount, lines, category, container]
    .filter(Boolean).map(field => field.value);
  function reset(message) {
    proposal = null;
    showComparison();
    list.replaceChildren();
    list.hidden = review.hidden = fill.disabled = true;
    confirm.checked = false;
    status.textContent = message;
  }
  function invalidate() {
    if (list.childElementCount || status.textContent) reset("内容已改变，请重新预览。");
  }
  source.addEventListener("input", invalidate);
  form.addEventListener("input", invalidate);
  form.addEventListener("change", invalidate);
  box.querySelector("[data-preview]").addEventListener("click", () => {
    reset("");
    let result;
    try {
      result = parse(source.value);
    } catch (error) {
      status.textContent = error.message;
      return;
    }
    const {items, sum, declared, marked, stamp} = result;
    const proposed = items.map(item => display(item.value) + " " + item.label);
    for (const line of proposed) {
      const row = document.createElement("li");
      row.textContent = line;
      list.append(row);
    }
    list.hidden = false;
    const text = proposed.join("\n");
    const notes = ["分项合计 " + display(sum) + (marked ? " " + currency : "（原文未标币种，请核对）") + "。"];
    if (declared !== null) notes.push("原文合计 " + display(declared) + "。");
    const issues = [];
    if (declared !== null && declared !== sum) issues.push("原文合计与分项不一致。");
    if (sum > maximum || text.length > lines.maxLength) issues.push("合计或分项超出表单范围。");
    if (stamp) {
      const date = stamp[1].padStart(2, "0") + "-" + stamp[2].padStart(2, "0");
      notes.push("原文尾注日期 " + date + "，请另核年份及付款凭证。");
      if (!day.value.endsWith("-" + date)) issues.push("尾注与记账日不一致。");
    }
    if (direction.value !== "实际支出") issues.push("请先在下方选择「实际支出」。");
    if (amount.validity.badInput || (amount.value &&
        (!/^\d{1,9}(?:\.\d{1,6})?$/.test(amount.value) || units(amount.value) !== sum))) {
      issues.push("表单金额与分项不一致，请核对原值。");
    }
    if (lines.value) issues.push("已填写分项，保留原文不覆盖。");
    status.textContent = [...notes, ...issues].join(" ");
    if (issues.length) return;
    proposal = {values: current(), amount: display(sum), lines: text, parsed: result};
    showComparison();
    review.hidden = false;
  });
  confirm.addEventListener("change", () => {
    if (proposal && current().some((value, i) => value !== proposal.values[i])) {
      reset("表单已改变，请重新预览。");
      return;
    }
    showComparison();
    fill.disabled = !proposal || !confirm.checked;
  });
  fill.addEventListener("click", () => {
    if (!proposal || !confirm.checked) return;
    if (current().some((value, i) => value !== proposal.values[i]) ||
        amount.validity.badInput || amount.disabled || lines.disabled || amount.readOnly || lines.readOnly) {
      reset("表单已改变或无法编辑，请重新预览。");
      return;
    }
    const data = proposal;
    if (!amount.value) amount.value = data.amount;
    lines.value = data.lines;
    const details = lines.closest("details");
    if (details) details.open = true;
    lines.dispatchEvent(new Event("input", {bubbles: true}));
    reset("已填入下方表单，尚未保存。请核对分项、日期、凭证编号与用途，预算按原始依据另填。");
  });
  box.hidden = false;
})();

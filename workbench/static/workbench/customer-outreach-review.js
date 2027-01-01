// Review only the temporary English copy. No model, network, persistence or form submission.
(() => {
  const panel = document.querySelector('[data-outreach-review]')
  if (!panel) return
  const input = panel.querySelector('[data-review-text]')
  const note = panel.querySelector('[data-review-note]')
  const results = panel.querySelector('[data-review-results]')

  // https://www.trade.gov/know-your-incoterms
  // https://www.trade.gov/pro-forma-invoice
  function review(text) {
    const hints = []
    const suggest = (reason, words) => hints.push({ reason, words })
    // Only flag a bare term or one immediately followed by a price or edition.
    const bare = /\b(FOB|FAS|CFR|CIF|EXW|FCA|CPT|CIP|DAP|DPU|DDP)\b(?=[ \t]*(?:$|[.,;:!?$€£¥]|\d|(?:price|terms|Incoterms|USD|EUR|GBP|CNY)\b))/gim
    const terms = new Set(Array.from(text.matchAll(bare), match => match[1].toUpperCase()))
    for (const term of terms) {
      const [where, point] = ['FOB', 'FAS'].includes(term) ? ['装运港', 'port of loading']
        : ['CFR', 'CIF'].includes(term) ? ['目的港', 'port of destination']
        : ['EXW', 'FCA'].includes(term) ? ['交货地点', 'place of delivery']
        : ['目的地', 'place of destination']
      suggest(term + ' 附近请核对' + where + '和双方采用的规则版本。',
        'For ' + term + ', could you confirm the ' + point + ' and the Incoterms edition?')
    }
    const dollarCode = /^(?:USD|CAD|AUD|NZD|HKD|SGD|TWD)$/i
    const bareDollar = match => {
      const start = match.index
      const end = start + match[0].length
      const before = text.slice(Math.max(0, start - 12), start).trimEnd()
      const after = text.slice(end, end + 12).trimStart()
      return !/\b(?:US|CA|AU|NZ|HK|SG|NT)$/i.test(before)
        && !dollarCode.test(before.slice(-3)) && !dollarCode.test(after.slice(0, 3))
    }
    if (Array.from(text.matchAll(/\$[ \t]*\d+(?:[.,]\d+)*/g)).some(bareDollar)) {
      suggest('单独的 $ 可能指不同币种。核对币种和计价单位。',
        'Could you confirm the currency and the unit used for this price?')
    }
    if (/\bMOQ[ \t]*(?:is|[:=])?[ \t]*\d+(?:[,.]\d+)*(?=[ \t]*(?:$|[;!?]|[.,](?!\d)))/im.test(text)) {
      suggest('MOQ 后只有数量时，补充单位并说明起订量适用范围。',
        'Could you confirm the minimum order quantity and unit? Is that per colour or per style?')
    }
    if (/\blead[ -]?time[ \t]*(?:is|[:=])?[ \t]*\d+[ \t]*(?:days?|weeks?)(?=[ \t]*(?:$|[.,;!?]))/im.test(text)) {
      suggest('交期只有时长时，确认从何时起算，以及终点是发货还是到货。',
        'When does the lead time start, and does it end at dispatch or arrival?')
    }
    // https://www.archives.gov/open/plain-writing/10-principles.html
    if (/\brevert back\b/i.test(text)) {
      suggest('如果是请对方回信，可以直接用 reply。',
        'Could you please reply with your comments?')
    }
    if (/\bASAP\b/i.test(text)) {
      suggest('ASAP 没有说明具体时间。可以先问对方何时能答复。',
        'Could you let me know when you expect to reply?')
    }
    // https://dictionary.cambridge.org/us/grammar/british-grammar/look-forward-to
    const closing = text.match(/\b(I|we) look forward to hear from you\b/i)
    if (closing) {
      const sender = closing[1].toLowerCase() === 'we' ? 'We' : 'I'
      suggest('look forward to 后接动词时用 -ing 形式。',
        sender + ' look forward to hearing from you.')
    }
    if (/Would you like updated specifications or sample information for /i.test(text)) {
      suggest('若上一句已点明产品，可以让客户选择所需资料。',
        'Would you like the latest specifications, sample details or both?')
    }
    if (/\bribbons?\b/i.test(text) && /Which sizes or colours would you like to see\?/i.test(text)) {
      suggest('如果要了解织带宽度，可把 sizes 换成更具体的 widths。',
        'Which ribbon widths and colours would you like to see?')
    }
    return hints
  }

  function reset() {
    results.replaceChildren()
    note.textContent = ''
  }
  input.addEventListener('input', reset)
  window.addEventListener('pagehide', () => {
    input.value = ''
    reset()
  })
  panel.querySelector('[data-review-check]').addEventListener('click', () => {
    reset()
    if (!input.value.trim() || input.value.length > 4000) {
      note.textContent = '请填写英文正文，超过 4000 字符时请分段检查。'
      return
    }
    const hints = review(input.value)
    note.textContent = hints.length
      ? '共 ' + hints.length + ' 条建议。点选合适的英文句子后按 Ctrl+C 复制。'
      : '本地规则未发现可提示的表达，仍需人工核对。'
    for (const { reason, words } of hints) {
      const row = document.createElement('div')
      const label = document.createElement('label')
      label.textContent = reason
      const copy = document.createElement('textarea')
      copy.readOnly = true
      copy.lang = 'en'
      copy.rows = 2
      copy.value = words
      copy.addEventListener('focus', () => copy.select())
      copy.addEventListener('click', () => copy.select())
      label.append(copy)
      row.append(label)
      results.append(row)
    }
  })
  panel.hidden = false
})()

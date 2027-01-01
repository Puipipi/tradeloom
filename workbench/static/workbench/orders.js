(() => {
  const form = document.querySelector('#order-followup-form')
  const input = document.querySelector('#order-key')
  const status = document.querySelector('#order-followup-status')
  const results = document.querySelector('#order-followup-results')
  if (!form || !input || !status || !results) return

  const labels = {
    requirements: '生产要求与 PMC 核料',
    purchase_plans: '采购计划',
    material_receipts: '物料到料',
    production_handoff: '生产交接',
    shipment_payments: '出货与回款记录',
  }
  const sourceLabels = new Map([
    ['commercial_source', '商业来源'], ['product_identity', '产品识别'], ['production_instruction', '生产指令'],
    ['labor_analysis', '工时分析'], ['material_master', '物料资料'], ['production_instruction_line', '生产指令明细'],
    ['purchase_plan_line', '采购计划明细'], ['stock_receipt_line', '到料明细'], ['shipment_payment_line', '出货与回款明细'],
  ])
  const stateLabel = value => ({
    missing: '缺失', needs_confirmation: '待人工确认', confirmed: '已有确认记录',
    exact_match: '编号精确匹配', suggested: '候选待确认',
    draft: '草稿', passed: '已通过', blocked: '未通过', rejected: '已否决', unconfirmed: '未确认',
  }[value] || '状态未知')
  const erpStatus = new Map([
    ['not_configured', ['未配置', '上方显示本地查询结果。企业尚未配置 ERPNext，未查询外部销售订单。']],
    ['invalid_configuration', ['配置有误', '本地查询已完成。请联系管理员检查 ERPNext 配置后重新查询。']],
    ['unavailable', ['暂时无法读取', '本地查询已完成。暂时无法核实外部销售订单，请稍后重试。']],
    ['no_exact_record', ['未找到匹配的销售订单', 'ERPNext 没有返回编号完全相同的销售订单，请核对订单编号。']],
    ['matched', ['已匹配外部单据', '下方单据与查询编号相同，请核对单据类型。']],
  ])
  const node = (tag, text, className) => {
    const element = document.createElement(tag)
    if (text !== undefined) element.textContent = text
    if (className) element.className = className
    return element
  }
  const showOrder = (order, localOrderUrl) => {
    results.replaceChildren()
    results.classList.add('has-order-results')
    const summary = node('header', undefined, 'order-result-head')
    const local = order.match_status === 'missing' && !order.candidates.length && localOrderUrl
    const match = local ? '导入来源：未匹配' : `来源匹配：${stateLabel(order.match_status)}`
    summary.append(node('h3', `订单 ${order.order_key}`), node('span', match, 'order-match'))
    results.append(summary)
    const candidates = node('section', undefined, 'order-section order-source-section')
    candidates.append(node('h4', local ? '本机订单' : '来源候选'))
    if (local) {
      const link = node('a', `打开本机订单 ${order.order_key}`)
      link.href = localOrderUrl
      const line = node('p')
      line.append(link)
      candidates.append(line)
    } else if (!order.candidates.length) candidates.append(node('p', '没有精确匹配的来源候选。'))
    else {
      const list = node('ul')
      for (const candidate of order.candidates) {
        const source = sourceLabels.get(candidate.candidate_type) || '其他来源'
        list.append(node('li', `${source} · ${stateLabel(candidate.relation)} · ${stateLabel(candidate.review_status)}`))
      }
      candidates.append(list)
    }
    results.append(candidates)
    const inquirySection = node('section', undefined, 'order-section order-source-section')
    inquirySection.append(node('h4', '询报价与商业来源'))
    if (!order.inquiries.length) inquirySection.append(node('p', '暂无匹配的商业来源记录。'))
    else {
      const list = node('ul')
      for (const inquiry of order.inquiries) {
        list.append(node('li', `${inquiry.document_reference || '无来源编号'} · ${inquiry.party || '未记录往来方'} · ${inquiry.item_description || '未记录品名'} · ${inquiry.quantity || '数量缺失'} ${inquiry.unit || ''} · ${stateLabel(inquiry.review_status)}`))
      }
      inquirySection.append(list)
    }
    results.append(inquirySection)
    for (const [key, label] of Object.entries(labels)) {
      const group = order[key]
      const section = node('section', undefined, `order-section order-stage-${key}`)
      section.append(node('h4', `${label} · ${stateLabel(group.status)}`))
      if (!group.records.length) section.append(node('p', '暂无记录。'))
      else {
        const list = node('ul')
        for (const row of group.records) {
          if (key === 'requirements') {
            const check = row.pmc_material_check
            list.append(node('li', `版本 ${row.revision} · ${stateLabel(row.status)} · PMC ${stateLabel(check?.state)}`))
          } else if (key === 'purchase_plans') list.append(node('li', `${row.material} · ${row.quantity} ${row.unit} · ${stateLabel(row.status)}`))
          else if (key === 'material_receipts') list.append(node('li', `${row.material} · ${row.quantity} ${row.unit} · ${row.received_on || '未记录日期'} · ${stateLabel(row.status)}`))
          else list.append(node('li', `${row.kind === 'payment' ? '回款' : '出货'} · ${row.reference || '未填写关联编号'} · ${row.amount} ${row.currency} · ${stateLabel(row.status)}`))
        }
        section.append(list)
      }
      results.append(section)
    }
    const erp = order.erpnext
    const erpSection = node('section', undefined, 'order-section order-erp-section')
    const [heading, description] = erpStatus.get(erp.status) ||
      ['状态未知', '本地查询已完成，暂时无法确认外部销售订单的状态。']
    erpSection.append(node('h4', `ERPNext · ${heading}`), node('p', description))
    erpSection.append(node('p', '本页不按同名关联采购单，也不提供工单、送货单或付款单的跳转链接。'))
    for (const record of erp.records) {
      if (record.name !== order.order_key || !['Sales Order', 'Purchase Order'].includes(record.doctype)) continue
      const link = node('a', `${record.doctype === 'Sales Order' ? '销售订单' : '采购订单'} · ${record.name}`)
      link.href = record.url
      link.target = '_blank'
      link.rel = 'noopener noreferrer'
      erpSection.append(link)
    }
    results.append(erpSection)
  }
  let latestSearch = 0
  const search = async key => {
    const sequence = ++latestSearch
    status.textContent = '正在读取订单跟进记录…'
    results.replaceChildren()
    try {
      const query = `?order_key=${encodeURIComponent(key)}`
      const apiUrl = form.dataset.apiUrl
        ? `${form.dataset.apiUrl}${query}`
        : globalThis.TradeLoomBusiness?.businessUrl(`/api/orders${query}`) || `/api/orders${query}`
      const response = await fetch(apiUrl, { headers: { Accept: 'application/json' }, credentials: 'same-origin', cache: 'no-store' })
      const body = await response.json()
      if (sequence !== latestSearch) return
      if (!response.ok || body.ok !== true || body.order?.order_key !== key) {
        status.textContent = ({
          enterprise_session_required: '登录已失效，请重新登录后查询。',
          permission_denied: '当前账号没有查看订单的权限。',
          invalid_arguments: '请核对完整订单编号后再查询。',
        })[body.error_code] || '暂时无法读取订单跟进记录，请稍后重试。'
        return
      }
      showOrder(body.order, body.local_order_url)
      status.textContent = '订单跟进读取完成。'
      history.replaceState(null, '', `${form.dataset.historyPath || '/business/orders'}?order_key=${encodeURIComponent(key)}`)
    } catch {
      if (sequence === latestSearch) status.textContent = '暂时无法读取订单跟进记录，请稍后重试。'
    }
  }
  form.addEventListener('submit', event => {
    event.preventDefault()
    const key = input.value
    if (key && key.length <= 140 && key === key.trim()) search(key)
    else status.textContent = '请输入 1 至 140 个字符的完整订单编号，不要在编号前后添加空格。'
  })
  const initial = new URLSearchParams(location.search).get('order_key')
  if (initial) {
    input.value = initial
    search(initial)
  }
})()

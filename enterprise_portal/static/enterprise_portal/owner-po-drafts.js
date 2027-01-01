(() => {
  // Replace only this tab. Native form submission remains the no-script fallback.
  const history = document.getElementById("recent-heading")
  history?.addEventListener("submit", async event => {
    const form = event.target
    if (!form.matches("[data-history-pager]") || !event.submitter) return
    event.preventDefault()
    if (history.hasAttribute("aria-busy")) return
    const body = new FormData(form, event.submitter)
    const status = form.querySelector('[role="status"]')
    history.setAttribute("aria-busy", "true")
    status.textContent = "正在读取本账号的草稿记录…"
    try {
      const response = await fetch(form.getAttribute("action"), {method: "POST", body, mode: "same-origin", redirect: "error"})
      if (!response.ok) throw new Error()
      const page = new DOMParser().parseFromString(await response.text(), "text/html")
      const section = page.getElementById("recent-heading")
      if (!section) throw new Error()
      history.replaceChildren(...section.childNodes)
      if (!history.hidden) history.querySelector("h2").focus()
    } catch {
      status.textContent = "未能翻页，原记录已保留。请检查登录状态后重试。"
    } finally {
      history.removeAttribute("aria-busy")
    }
  })

  // A rejected submission can return checked DELETE boxes. Show that
  // pending state on every render and keep the original fields for undo.
  function showRow(row) {
    const deleted = row.querySelector('input[name$="-DELETE"]').checked
    const code = row.querySelector('input[name$="-item_code"]').value.trim()
    const note = row.querySelector("[data-removal-note]")
    const button = row.querySelector("[data-remove-item]")
    row.querySelector("[data-delete-fallback]").hidden = true
    row.querySelectorAll(".erpnext-field").forEach(field => { field.hidden = deleted })
    note.textContent = deleted ? (code || "此明细") + " 将在保存时移除" : ""
    note.hidden = !deleted
    button.textContent = deleted ? "撤销移除" : "移除此行"
    button.hidden = false
  }

  for (const list of document.querySelectorAll("[data-item-list]")) {
    const form = list.closest("form")
    const total = form.elements.namedItem(list.dataset.formsetPrefix + "-TOTAL_FORMS")
    const add = form.querySelector("[data-add-item]")
    const limit = form.querySelector("[data-item-limit]")
    const max = Number(list.dataset.maxForms)
    function updateLimit() {
      add.disabled = Number(total.value) >= max
      limit.hidden = !add.disabled
    }

    list.querySelectorAll("[data-item-row]").forEach(showRow)
    updateLimit()
    list.addEventListener("click", event => {
      const button = event.target.closest("[data-remove-item]")
      if (!button) return
      const row = button.closest("[data-item-row]")
      const checkbox = row.querySelector('input[name$="-DELETE"]')
      checkbox.checked = !checkbox.checked
      showRow(row)
      if (!checkbox.checked) row.querySelector('input[name$="-item_code"]').focus()
    })

    add.addEventListener("click", () => {
      const index = Number(total.value)
      if (!Number.isInteger(index) || index < 0 || index >= max) return
      const row = list.querySelector("template").content.firstElementChild.cloneNode(true)
      for (const element of row.querySelectorAll("[name], [id], label[for], [aria-describedby]")) {
        for (const attr of ["name", "id", "for", "aria-describedby"]) {
          if (element.hasAttribute(attr)) {
            element.setAttribute(attr, element.getAttribute(attr).replaceAll("__prefix__", String(index)))
          }
        }
      }
      showRow(row)
      list.append(row)
      total.value = String(index + 1)
      updateLimit()
      row.querySelector('input[name$="-item_code"]').focus()
    })
  }
})()

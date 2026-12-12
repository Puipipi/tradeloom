(() => {
  const rowPattern = (prefix) => new RegExp(`${prefix.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}-\\d+-`, "g")

  document.addEventListener("click", event => {
    const add = event.target.closest("[data-add-item]")
    if (add) {
      const prefix = add.dataset.addItem
      const list = document.querySelector(`[data-item-list][data-formset-prefix="${CSS.escape(prefix)}"]`)
      const total = document.querySelector(`input[name="${prefix}-TOTAL_FORMS"]`)
      if (!list || !total) return
      const count = Number.parseInt(total.value, 10)
      const max = Number.parseInt(list.dataset.maxForms || "100", 10)
      if (!Number.isFinite(count)) return
      const removed = [...list.querySelectorAll("[data-item-row][hidden]")].find(row => {
        return row.querySelector('input[type="checkbox"][name$="-DELETE"]')?.checked
      })
      if (removed) {
        removed.querySelectorAll("input, select, textarea").forEach(field => {
          if (field.name.endsWith("-DELETE")) field.checked = false
          else if (field.type === "checkbox" || field.type === "radio") field.checked = false
          else field.value = ""
        })
        removed.hidden = false
        return
      }
      if (count >= max) return
      const template = list.querySelector("[data-item-row]")
      if (!template) return
      const row = template.cloneNode(true)
      const pattern = rowPattern(prefix)
      row.querySelectorAll("[name], [id], label[for]").forEach(element => {
        for (const attribute of ["name", "id", "for"]) {
          if (!element.hasAttribute(attribute)) continue
          element.setAttribute(attribute, element.getAttribute(attribute).replace(pattern, `${prefix}-${count}-`))
        }
      })
      row.querySelectorAll("input, select, textarea").forEach(field => {
        if (field.type === "checkbox" || field.type === "radio") field.checked = false
        else field.value = ""
      })
      row.querySelectorAll(".errorlist, .erpnext-errors").forEach(error => error.remove())
      row.hidden = false
      list.append(row)
      total.value = String(count + 1)
      return
    }

    const remove = event.target.closest("[data-remove-item]")
    if (!remove) return
    const row = remove.closest("[data-item-row]")
    const checkbox = row?.querySelector('input[type="checkbox"][name$="-DELETE"]')
    if (row && checkbox) {
      const moveFocus = document.activeElement === remove
      checkbox.checked = true
      row.hidden = true
      if (moveFocus) remove.closest("form")?.querySelector("[data-add-item]")?.focus()
    }
  })

  document.querySelectorAll("[data-item-row]").forEach(row => {
    const fallback = row.querySelector("[data-delete-fallback]")
    const remove = row.querySelector("[data-remove-item]")
    if (!fallback || !remove) return
    fallback.hidden = true
    remove.hidden = false
  })
})()

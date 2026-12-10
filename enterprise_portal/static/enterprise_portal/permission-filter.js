"use strict";
(() => {
  for (const matrix of document.querySelectorAll("[data-permission-matrix]")) {
    const input = matrix.querySelector("[data-permission-filter]");
    const count = matrix.querySelector("[data-permission-count]");
    const empty = matrix.querySelector("[data-permission-empty]");
    const rows = [...matrix.querySelectorAll("[data-permission-row]")];
    if (!input || !count || !empty) continue;
    const total = rows.length;
    const categories = [...matrix.querySelectorAll("[data-permission-category]")];
    function filter() {
      const term = input.value.trim().toLocaleLowerCase("zh-CN");
      let visible = 0;
      for (const row of rows) {
        const text = (row.dataset.searchText || row.textContent).toLocaleLowerCase("zh-CN");
        const matches = !term || text.includes(term);
        row.hidden = !matches;
        if (matches) visible++;
      }
      for (const category of categories) {
        category.hidden = !category.querySelector("[data-permission-row]:not([hidden])");
      }
      empty.hidden = visible !== 0;
      count.textContent = term ? `显示 ${visible} / ${total} 项权限` : `${total} 项权限`;
    }
    input.addEventListener("input", filter);
    filter();
  }
})();

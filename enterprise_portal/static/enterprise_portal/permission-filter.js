"use strict";
(() => {
  for (const matrix of document.querySelectorAll("[data-permission-matrix]")) {
    const input = matrix.querySelector("[data-permission-filter]");
    const categoryFilter = matrix.querySelector("[data-permission-category-filter]");
    const count = matrix.querySelector("[data-permission-count]");
    const empty = matrix.querySelector("[data-permission-empty]");
    const rows = [...matrix.querySelectorAll("[data-permission-row]")];
    if (!input || !count || !empty) continue;
    const categories = [...matrix.querySelectorAll("[data-permission-category]")];
    function filter() {
      const term = input.value.trim().toLocaleLowerCase("zh-CN");
      const selectedCategory = categoryFilter?.value || "";
      let visible = 0;
      let scopeTotal = 0;
      for (const row of rows) {
        const text = (row.dataset.searchText || row.textContent).toLocaleLowerCase("zh-CN");
        const matchesCategory = !selectedCategory || row.dataset.categoryId === selectedCategory;
        if (matchesCategory) scopeTotal++;
        const matches = matchesCategory && (!term || text.includes(term));
        row.hidden = !matches;
        if (matches) visible++;
      }
      for (const category of categories) {
        category.hidden = (selectedCategory && category.dataset.categoryId !== selectedCategory)
          || !category.querySelector("[data-permission-row]:not([hidden])");
      }
      empty.hidden = visible !== 0;
      count.textContent = term ? `显示 ${visible} / ${scopeTotal} 项权限` : `${scopeTotal} 项权限`;
    }
    input.addEventListener("input", filter);
    categoryFilter?.addEventListener("change", filter);
    filter();
  }
})();

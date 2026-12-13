"use strict";
(() => {
  for (const matrix of document.querySelectorAll("[data-permission-matrix]")) {
    const input = matrix.querySelector("[data-permission-filter]");
    const categoryButtons = [...matrix.querySelectorAll("[data-permission-category-button]")];
    const count = matrix.querySelector("[data-permission-count]");
    const empty = matrix.querySelector("[data-permission-empty]");
    const rows = [...matrix.querySelectorAll("[data-permission-row]")];
    if (!input || !count || !empty) continue;
    const categories = [...matrix.querySelectorAll("[data-permission-category]")];
    let selectedCategory = "";
    function filter() {
      const term = input.value.trim().toLocaleLowerCase("zh-CN");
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
      for (const button of categoryButtons) {
        button.setAttribute("aria-pressed", String((button.dataset.categoryId || "") === selectedCategory));
      }
      empty.hidden = visible !== 0;
      count.textContent = term ? `显示 ${visible} / ${scopeTotal} 项权限` : `${scopeTotal} 项权限`;
    }
    input.addEventListener("input", filter);
    for (const button of categoryButtons) {
      button.addEventListener("click", () => {
        selectedCategory = button.dataset.categoryId || "";
        filter();
      });
    }
    filter();
  }
})();

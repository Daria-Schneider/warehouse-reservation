document.addEventListener("submit", (event) => {
    const form = event.target;
    if (form.dataset.confirm && !window.confirm(form.dataset.confirm)) {
        event.preventDefault();
    }
});

for (const editor of document.querySelectorAll("[data-product-editor]")) {
    const search = editor.querySelector("[data-product-search]");
    const choices = editor.querySelector("[data-product-option]");
    const lines = editor.querySelector("[data-product-lines]");
    const message = editor.querySelector("[data-picker-message]");

    editor.querySelector("[data-product-find]").addEventListener("click", async () => {
        const query = new URLSearchParams({store: editor.dataset.store, q: search.value});
        try {
            const response = await fetch("/products/options?" + query);
            if (!response.ok || response.redirected) throw new Error();
            const products = await response.json();
            choices.replaceChildren(new Option("Выберите товар", ""));
            for (const product of products) {
                const item = new Option(
                    product.sku + " · " + product.name + " · доступно " + product.available,
                    product.id_product
                );
                item.dataset.sku = product.sku;
                item.dataset.name = product.name;
                choices.add(item);
            }
            message.textContent = products.length ? "Показано товаров: " + products.length : "Товары не найдены.";
        } catch {
            message.textContent = "Не удалось загрузить товары. Обновите страницу и повторите поиск.";
        }
    });

    search.addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
            event.preventDefault();
            editor.querySelector("[data-product-find]").click();
        }
    });

    editor.querySelector("[data-product-add]").addEventListener("click", () => {
        const option = choices.selectedOptions[0];
        if (!option.value) {
            message.textContent = "Выберите товар.";
            return;
        }
        const existing = Array.from(lines.rows).find((row) => row.dataset.productId === option.value);
        if (existing) {
            message.textContent = "Этот товар уже добавлен.";
            existing.querySelector("input").focus();
            return;
        }
        lines.querySelector("[data-no-positions]")?.remove();
        const row = lines.insertRow();
        row.dataset.productId = option.value;
        row.insertCell().textContent = option.dataset.sku;
        row.insertCell().textContent = option.dataset.name;
        const quantity = document.createElement("input");
        quantity.type = "number";
        quantity.min = "1";
        quantity.max = "2147483647";
        quantity.required = true;
        quantity.value = "1";
        quantity.name = "qty_" + option.value;
        quantity.setAttribute("aria-label", "Количество " + option.dataset.sku);
        row.insertCell().append(quantity);
        const remove = document.createElement("button");
        remove.className = "sec";
        remove.type = "button";
        remove.dataset.productRemove = "";
        remove.textContent = "Убрать";
        row.insertCell().append(remove);
        message.textContent = "";
        quantity.focus();
    });

    lines.addEventListener("click", (event) => {
        const remove = event.target.closest("[data-product-remove]");
        if (remove) {
            remove.closest("tr").remove();
            if (!lines.rows.length) message.textContent = "Добавьте хотя бы одну позицию.";
            choices.focus();
        }
    });
}

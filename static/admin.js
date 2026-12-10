(() => {
  const csrfToken = window.CAFE_CSRF;
  const currency = new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: 2,
  });
  const products = new Map();
  let charts = [];
  let toastTimer;

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  async function api(url, options = {}) {
    const response = await fetch(url, {
      ...options,
      headers: { "X-CSRF-Token": csrfToken, ...(options.headers || {}) },
    });
    const body = await response.json();
    if (!response.ok) throw new Error(body.error || "Something went wrong.");
    return body;
  }

  function notify(message, error = false) {
    const toast = document.getElementById("toast");
    toast.textContent = message;
    toast.classList.toggle("toast-error", error);
    toast.classList.add("toast-visible");
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => toast.classList.remove("toast-visible"), 3200);
  }

  function cell(row, text, className = "") {
    const node = element("td", className, text);
    row.append(node);
    return node;
  }

  function setEmptyRow(body, columns, message) {
    body.replaceChildren();
    const row = element("tr");
    const empty = element("td", "table-empty", message);
    empty.colSpan = columns;
    row.append(empty);
    body.append(row);
  }

  function setMetric(id, value) {
    document.getElementById(id).textContent = currency.format(value);
  }

  function localDateValue() {
    const now = new Date();
    return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
  }

  function renderCharts(data) {
    if (!window.Chart) {
      document.querySelectorAll(".chart-wrap").forEach((wrap) => {
        wrap.replaceChildren(element("p", "chart-unavailable", "Charts need an internet connection to load."));
      });
      return;
    }
    charts.forEach((chart) => chart.destroy());
    charts = [];
    const styles = getComputedStyle(document.documentElement);
    const textColor = styles.getPropertyValue("--muted").trim();
    const gridColor = styles.getPropertyValue("--line").trim();
    const green = styles.getPropertyValue("--accent").trim();
    const gold = styles.getPropertyValue("--gold").trim();
    const shared = {
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { labels: { color: textColor, usePointStyle: true, boxWidth: 7, font: { family: "DM Sans" } } } },
      scales: {
        x: { ticks: { color: textColor }, grid: { display: false } },
        y: { beginAtZero: true, ticks: { color: textColor }, grid: { color: gridColor } },
      },
    };
    charts.push(new Chart(document.getElementById("revenue-chart"), {
      type: "line",
      data: {
        labels: data.labels,
        datasets: [
          { label: "Revenue", data: data.revenue, borderColor: green, backgroundColor: `${green}22`, fill: true, tension: 0.36, pointRadius: 3 },
          { label: "Gross profit", data: data.gross_profit, borderColor: gold, backgroundColor: "transparent", tension: 0.36, pointRadius: 3 },
        ],
      },
      options: shared,
    }));
    charts.push(new Chart(document.getElementById("product-chart"), {
      type: "doughnut",
      data: {
        labels: data.products.length ? data.products.map((item) => item.name) : ["No sales yet"],
        datasets: [{ data: data.products.length ? data.products.map((item) => item.revenue) : [1], backgroundColor: [green, gold, "#b985d2", "#db795f", "#7bb5c7", "#d0bd9b"], borderWidth: 0, hoverOffset: 5 }],
      },
      options: { responsive: true, maintainAspectRatio: false, cutout: "68%", plugins: { legend: { position: "bottom", labels: { color: textColor, usePointStyle: true, boxWidth: 7, padding: 14, font: { family: "DM Sans" } } } } },
    }));
    charts.push(new Chart(document.getElementById("expense-chart"), {
      type: "bar",
      data: { labels: data.labels, datasets: [{ label: "Expenses", data: data.expenses, backgroundColor: `${gold}bb`, borderRadius: 5, maxBarThickness: 26 }] },
      options: { ...shared, plugins: { legend: { display: false } } },
    }));
  }

  async function loadDashboard() {
    const data = await api("/api/admin/dashboard");
    const metrics = data.metrics;
    document.getElementById("reporting-period").textContent = data.period.year + " · year to date";
    document.getElementById("today-label").textContent = new Date().toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short", year: "numeric" });
    setMetric("metric-month-revenue", metrics.monthly_revenue);
    setMetric("metric-year-revenue", metrics.year_revenue);
    setMetric("metric-gross", metrics.year_gross_profit);
    setMetric("metric-net", metrics.year_net_profit);
    setMetric("metric-expenses", metrics.year_expenses);
    document.getElementById("metric-month-orders").textContent = `${metrics.monthly_orders} orders this month`;
    document.getElementById("metric-month-expenses").textContent = `${currency.format(metrics.monthly_expenses)} this month`;
    renderCharts(data.charts);
  }

  function renderProducts(items) {
    const body = document.getElementById("products-table");
    products.clear();
    items.forEach((item) => products.set(item.id, item));
    document.getElementById("inventory-count").textContent = `${items.filter((item) => item.active).length} active`;
    if (!items.length) return setEmptyRow(body, 6, "No menu items yet.");
    body.replaceChildren();
    items.forEach((item) => {
      const row = element("tr", item.active ? "" : "row-inactive");
      const nameCell = element("td", "product-name-cell");
      if (item.image) {
        const image = element("img", "table-thumb");
        image.src = item.image;
        image.alt = "";
        image.onerror = () => image.remove();
        nameCell.append(image);
      }
      const nameInfo = element("span", "product-name-info");
      nameInfo.append(element("strong", "", item.name), element("small", "", item.category));
      nameCell.append(nameInfo);
      row.append(nameCell);
      cell(row, currency.format(item.price));
      cell(row, currency.format(item.cost));
      cell(row, String(item.stock), item.stock < 5 ? "stock-low" : "");
      const state = element("td");
      state.append(element("span", `state-pill ${item.active ? "state-active" : "state-archived"}`, item.active ? "Active" : "Archived"));
      row.append(state);
      const actions = element("td", "table-actions");
      if (item.active) {
        const edit = element("button", "text-button", "Edit");
        edit.type = "button";
        edit.addEventListener("click", () => editProduct(item.id));
        const archive = element("button", "text-button text-danger", "Archive");
        archive.type = "button";
        archive.addEventListener("click", () => archiveProduct(item.id));
        actions.append(edit, archive);
      } else {
        const restore = element("button", "text-button", "Unarchive");
        restore.type = "button";
        restore.addEventListener("click", () => restoreProduct(item.id));
        actions.append(restore);
      }
      const remove = element("button", "text-button text-danger", "Remove");
      remove.type = "button";
      remove.addEventListener("click", () => removeProduct(item.id));
      actions.append(remove);
      row.append(actions);
      body.append(row);
    });
  }

  function editProduct(id) {
    const item = products.get(id);
    if (!item) return;
    document.getElementById("product-id").value = String(item.id);
    document.getElementById("product-name").value = item.name;
    document.getElementById("product-category").value = item.category;
    document.getElementById("product-stock").value = item.stock;
    document.getElementById("product-price").value = item.price;
    document.getElementById("product-cost").value = item.cost;
    document.getElementById("product-description").value = item.description;
    document.getElementById("product-image").value = "";
    const preview = document.getElementById("image-preview");
    if (item.image) {
      preview.src = item.image;
      preview.hidden = false;
    } else {
      preview.hidden = true;
    }
    document.getElementById("editor-title").textContent = `Edit ${item.name}`;
    document.getElementById("editor-eyebrow").textContent = "UPDATE YOUR MENU";
    document.getElementById("save-product").innerHTML = "Save changes <span>↗</span>";
    document.getElementById("cancel-edit").hidden = false;
    document.getElementById("product-form").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function resetProductForm() {
    const form = document.getElementById("product-form");
    form.reset();
    document.getElementById("product-id").value = "";
    document.getElementById("editor-title").textContent = "New menu item";
    document.getElementById("editor-eyebrow").textContent = "ADD SOMETHING GOOD";
    document.getElementById("save-product").innerHTML = "Save menu item <span>↗</span>";
    document.getElementById("cancel-edit").hidden = true;
    document.getElementById("image-preview").hidden = true;
  }

  async function archiveProduct(id) {
    const item = products.get(id);
    if (!item || !window.confirm(`Archive ${item.name} from the live menu?`)) return;
    try {
      await api(`/api/admin/products/${id}`, { method: "DELETE" });
      await Promise.all([loadProducts(), loadDashboard()]);
      notify(`${item.name} archived.`);
    } catch (error) {
      notify(error.message, true);
    }
  }

  async function restoreProduct(id) {
    const item = products.get(id);
    if (!item || !window.confirm(`Return ${item.name} to the live menu?`)) return;
    try {
      await api(`/api/admin/products/${id}/restore`, { method: "POST" });
      await loadProducts();
      notify(`${item.name} unarchived.`);
    } catch (error) {
      notify(error.message, true);
    }
  }

  async function removeProduct(id) {
    const item = products.get(id);
    if (!item || !window.confirm(`Permanently remove ${item.name}? Historical sale records will be kept.`)) return;
    try {
      await api(`/api/admin/products/${id}/remove`, { method: "POST" });
      await loadProducts();
      notify(`${item.name} removed.`);
    } catch (error) {
      notify(error.message, true);
    }
  }

  async function loadProducts() {
    const { items } = await api("/api/admin/products");
    renderProducts(items);
  }

  async function loadSales() {
    const { items } = await api("/api/admin/sales");
    const body = document.getElementById("sales-table");
    if (!items.length) return setEmptyRow(body, 6, "Sales will show up here after the first order.");
    body.replaceChildren();
    items.forEach((sale) => {
      const row = element("tr");
      cell(row, `#${sale.id}`, "order-id");
      cell(row, sale.customer);
      cell(row, String(sale.item_count));
      cell(row, sale.username || "—");
      cell(row, new Date(sale.created_at).toLocaleString());
      cell(row, currency.format(sale.total), "amount-cell");
      body.append(row);
    });
  }

  async function loadPendingPayments() {
    const { items } = await api("/api/admin/payments/pending");
    const body = document.getElementById("pending-payments-table");
    if (!items.length) return setEmptyRow(body, 7, "No UPI payments are waiting for verification.");
    body.replaceChildren();
    items.forEach((payment) => {
      const row = element("tr");
      const orderCell = element("td", "pending-payment-item");
      orderCell.append(
        element("strong", "", `#${payment.id.slice(0, 10).toUpperCase()} · ${payment.customer}`),
        element(
          "small",
          payment.status === "expired" ? "payment-expired-label" : "",
          payment.status === "expired"
            ? "EXPIRED · check for late payment / refund"
            : `Expires ${new Date(payment.expires_at * 1000).toLocaleTimeString()}`,
        ),
      );
      row.append(orderCell);
      cell(row, `${payment.username} · ${payment.email}`);
      cell(row, payment.items.map((item) => `${item.item_name} × ${item.quantity}`).join(", "), "pending-payment-item");
      cell(row, currency.format(payment.amount), "amount-cell");
      cell(row, new Date(payment.created_at).toLocaleString());
      const reference = document.createElement("td");
      const input = element("input", "payment-ref-input");
      input.id = `payment-ref-${payment.id}`;
      input.maxLength = 80;
      input.autocomplete = "off";
      input.placeholder = "UPI / UTR reference";
      input.setAttribute("aria-label", `UPI transaction reference for order ${payment.id.slice(0, 8)}`);
      reference.append(input);
      row.append(reference);
      const actions = element("td", "payment-verify-actions");
      const verify = element("button", "button button-primary payment-verify-button", "Verify & record sale");
      verify.type = "button";
      verify.addEventListener("click", async () => {
        const transactionRef = input.value.trim();
        if (!transactionRef) {
          notify("Enter the transaction reference after checking your UPI account.", true);
          input.focus();
          return;
        }
        const latePaymentNote = payment.status === "expired"
          ? " This QR expired; if paid, confirm items remain in stock. If stock is unavailable, refund manually instead."
          : "";
        if (!window.confirm(`Confirm ₹${Number(payment.amount).toFixed(2)} was received for ${payment.customer}? Verify the amount and UTR in your UPI/bank app first.${latePaymentNote}`)) return;
        verify.disabled = true;
        try {
          await api(`/api/admin/payments/${encodeURIComponent(payment.id)}/verify`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ transaction_ref: transactionRef }),
          });
          await Promise.all([loadPendingPayments(), loadSales(), loadDashboard()]);
          notify("Payment verified and sale recorded.");
        } catch (error) {
          notify(error.message, true);
          verify.disabled = false;
        }
      });
      actions.append(verify);
      if (payment.status === "expired") {
        const close = element("button", "button button-quiet payment-verify-button", "Close unpaid");
        close.type = "button";
        close.addEventListener("click", async () => {
          if (!window.confirm("Close this expired order only after checking that no payment arrived. If money arrived, verify it or arrange a manual refund.")) return;
          close.disabled = true;
          try {
            await api(`/api/admin/payments/${encodeURIComponent(payment.id)}/close-expired`, {
              method: "POST",
            });
            await loadPendingPayments();
            notify("Expired unpaid order closed.");
          } catch (error) {
            notify(error.message, true);
            close.disabled = false;
          }
        });
        actions.append(close);
      }
      row.append(actions);
      body.append(row);
    });
  }

  async function loadExpenses() {
    const { items } = await api("/api/admin/expenses");
    const body = document.getElementById("expenses-table");
    if (!items.length) return setEmptyRow(body, 5, "No expenses recorded yet.");
    body.replaceChildren();
    items.forEach((expense) => {
      const row = element("tr");
      cell(row, new Date(`${expense.expense_date}T00:00:00`).toLocaleDateString());
      cell(row, expense.category);
      cell(row, expense.description || "—");
      cell(row, currency.format(expense.amount), "amount-cell");
      const actions = element("td", "table-actions");
      const remove = element("button", "text-button text-danger", "Delete");
      remove.type = "button";
      remove.addEventListener("click", async () => {
        if (!window.confirm(`Delete the ${currency.format(expense.amount)} ${expense.category} expense? This changes the profit reports.`)) return;
        remove.disabled = true;
        try {
          await api(`/api/admin/expenses/${expense.id}`, { method: "DELETE" });
          await Promise.all([loadExpenses(), loadDashboard()]);
          notify("Expense deleted.");
        } catch (error) {
          notify(error.message, true);
          remove.disabled = false;
        }
      });
      actions.append(remove);
      row.append(actions);
      body.append(row);
    });
  }

  async function loadUsers() {
    const { items } = await api("/api/admin/users");
    const body = document.getElementById("users-table");
    if (!items.length) return setEmptyRow(body, 6, "No accounts created yet.");
    body.replaceChildren();
    items.forEach((user) => {
      const row = element("tr");
      cell(row, user.username);
      cell(row, user.email);
      const account = element("td");
      account.append(element("span", `state-pill ${user.role === "admin" ? "state-admin" : "state-active"}`, user.role));
      row.append(account);
      cell(row, String(user.orders));
      cell(row, currency.format(user.spend));
      cell(row, new Date(user.created_at).toLocaleDateString());
      body.append(row);
    });
  }

  function renderCustomerLookup(data) {
    const results = document.getElementById("customer-search-results");
    results.replaceChildren();
    results.hidden = false;

    const profile = element("div", "customer-profile");
    const identity = element("div", "customer-identity");
    identity.append(
      element("h4", "", data.user.username),
      element("span", "", data.user.email),
    );
    const stats = element("div", "customer-stats");
    [
      ["ACCOUNT", data.user.role],
      ["ORDERS", String(data.user.orders)],
      ["TOTAL SPEND", currency.format(data.user.spend)],
      ["JOINED", new Date(data.user.created_at).toLocaleDateString()],
    ].forEach(([label, value]) => {
      const stat = element("div", "customer-stat");
      stat.append(element("small", "", label), element("strong", "", value));
      stats.append(stat);
    });
    profile.append(identity, stats);

    const history = element("div", "customer-order-history");
    history.append(element("h4", "", "Order history"));
    if (!data.orders.length) {
      history.append(element("p", "muted", "This account has no orders yet."));
    } else {
      const wrapper = element("div", "table-scroll");
      const table = document.createElement("table");
      const head = document.createElement("thead");
      const heading = document.createElement("tr");
      ["ORDER", "DATE", "ITEMS", "TOTAL"].forEach((label) => {
        heading.append(element("th", "", label));
      });
      head.append(heading);
      const body = document.createElement("tbody");
      data.orders.forEach((order) => {
        const row = document.createElement("tr");
        cell(row, `#${order.id}`, "order-id");
        cell(row, new Date(order.created_at).toLocaleString());
        cell(row, order.items.map((item) => `${item.item_name} × ${item.quantity}`).join(", ") || "No item details");
        cell(row, currency.format(order.total), "amount-cell");
        body.append(row);
      });
      table.append(head, body);
      wrapper.append(table);
      history.append(wrapper);
    }
    results.append(profile, history);
  }

  document.getElementById("customer-search-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    try {
      const email = document.getElementById("customer-email").value.trim();
      const result = await api(`/api/admin/users?email=${encodeURIComponent(email)}`);
      renderCustomerLookup(result);
    } catch (error) {
      const results = document.getElementById("customer-search-results");
      results.replaceChildren(element("p", "lookup-error", error.message));
      results.hidden = false;
    } finally {
      button.disabled = false;
    }
  });

  document.getElementById("product-image").addEventListener("change", (event) => {
    const file = event.target.files[0];
    const preview = document.getElementById("image-preview");
    if (!file) {
      preview.hidden = true;
      return;
    }
    preview.src = URL.createObjectURL(file);
    preview.hidden = false;
  });

  document.getElementById("product-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const id = document.getElementById("product-id").value;
    const data = new FormData(form);
    data.delete("product_id");
    try {
      await api(id ? `/api/admin/products/${id}` : "/api/admin/products", {
        method: id ? "PUT" : "POST",
        body: data,
      });
      resetProductForm();
      await Promise.all([loadProducts(), loadDashboard()]);
      notify(id ? "Menu item updated." : "Menu item added.");
    } catch (error) {
      notify(error.message, true);
    }
  });

  document.getElementById("cancel-edit").addEventListener("click", resetProductForm);
  document.getElementById("expense-date").value = localDateValue();
  document.getElementById("expense-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const payload = {
      category: document.getElementById("expense-category").value.trim(),
      description: document.getElementById("expense-description").value.trim(),
      amount: document.getElementById("expense-amount").value,
      expense_date: document.getElementById("expense-date").value,
    };
    try {
      await api("/api/admin/expenses", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      event.currentTarget.reset();
      document.getElementById("expense-date").value = localDateValue();
      await Promise.all([loadExpenses(), loadDashboard()]);
      notify("Expense recorded.");
    } catch (error) {
      notify(error.message, true);
    }
  });

  document.querySelectorAll(".side-link").forEach((link) => {
    link.addEventListener("click", () => {
      document.querySelectorAll(".side-link").forEach((item) => item.classList.remove("active"));
      link.classList.add("active");
    });
  });

  Promise.all([loadDashboard(), loadProducts(), loadSales(), loadPendingPayments(), loadExpenses(), loadUsers()])
    .catch((error) => notify(error.message, true));

  document.documentElement.addEventListener("themechange", () => {
    if (charts.length) loadDashboard().catch((error) => notify(error.message, true));
  });
})();

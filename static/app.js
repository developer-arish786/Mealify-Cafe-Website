(() => {
  const root = document.documentElement;
  const currency = new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: 2,
  });

  document.querySelectorAll("[data-theme-toggle]").forEach((button) => {
    button.addEventListener("click", () => {
      const nextTheme = root.dataset.theme === "dark" ? "light" : "dark";
      root.dataset.theme = nextTheme;
      localStorage.setItem("cafe-theme", nextTheme);
      root.dispatchEvent(new Event("themechange"));
    });
  });

  const toast = document.getElementById("toast");
  let toastTimer;
  window.showToast = (message, isError = false) => {
    if (!toast) return;
    toast.textContent = message;
    toast.classList.toggle("toast-error", isError);
    toast.classList.add("toast-visible");
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => toast.classList.remove("toast-visible"), 3200);
  };

  const menu = document.getElementById("menu-grid");
  if (!menu) return;

  const cart = new Map();
  const menuItems = new Map();
  const cartItems = document.getElementById("cart-items");
  const count = document.getElementById("cart-count");
  const total = document.getElementById("cart-total");
  const menuCount = document.getElementById("menu-count");
  const checkout = document.getElementById("checkout-button");
  const receipt = document.getElementById("receipt");
  const paymentSection = document.getElementById("payment-checkout");
  const paymentStatus = document.getElementById("payment-status");
  const paymentConfigNote = document.getElementById("payment-config-note");
  const csrfToken = window.CAFE_CSRF;
  let paymentEnabled = false;
  let activePaymentId = null;
  let paymentPollTimer = null;

  function makeElement(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  }

  async function requestJson(url, options = {}) {
    const response = await fetch(url, {
      ...options,
      headers: { "X-CSRF-Token": csrfToken, ...(options.headers || {}) },
    });
    const body = await response.json();
    if (!response.ok) throw new Error(body.error || "Something went wrong.");
    return body;
  }

  function renderCart() {
    let itemCount = 0;
    let sum = 0;
    cartItems.replaceChildren();
    if (!cart.size) {
      const empty = makeElement("div", "empty-cart");
      empty.append(makeElement("span", "", "+"));
      const message = makeElement("p");
      message.append("Your next favorite", document.createElement("br"), "starts here.");
      empty.append(message, makeElement("small", "", "Add a little something from the menu."));
      cartItems.append(empty);
    }

    cart.forEach((quantity, id) => {
      const item = menuItems.get(id);
      if (!item) return;
      itemCount += quantity;
      sum += item.price * quantity;
      const row = makeElement("div", "cart-row");
      const info = makeElement("div", "cart-row-info");
      info.append(
        makeElement("strong", "", item.name),
        makeElement("small", "", `${currency.format(item.price)} each`),
      );
      const controls = makeElement("div", "quantity-control");
      const minus = makeElement("button", "", "−");
      minus.type = "button";
      minus.setAttribute("aria-label", `Remove one ${item.name}`);
      minus.addEventListener("click", () => {
        if (quantity <= 1) cart.delete(id);
        else cart.set(id, quantity - 1);
        renderCart();
      });
      controls.append(minus, makeElement("span", "", String(quantity)));
      const plus = makeElement("button", "", "+");
      plus.type = "button";
      plus.setAttribute("aria-label", `Add one ${item.name}`);
      plus.addEventListener("click", () => {
        if (quantity >= item.stock) {
          window.showToast("That's all the stock we have right now.", true);
          return;
        }
        cart.set(id, quantity + 1);
        renderCart();
      });
      controls.append(plus);
      row.append(info, controls, makeElement("strong", "cart-row-sum", currency.format(item.price * quantity)));
      cartItems.append(row);
    });

    count.textContent = String(itemCount);
    total.textContent = currency.format(sum);
    checkout.disabled = !cart.size || !paymentEnabled || Boolean(activePaymentId);
  }

  function renderMenu(items) {
    menu.replaceChildren();
    menuCount.textContent = `${items.length} good things`;
    if (!items.length) {
      menu.append(makeElement("div", "loading-card", "The menu is having a quiet moment. Check back soon."));
      return;
    }
    items.forEach((item) => {
      menuItems.set(item.id, item);
      const card = makeElement("article", "menu-card");
      const imageFrame = makeElement("div", "menu-image-frame");
      const image = document.createElement("img");
      image.src = item.image || "";
      image.alt = item.name;
      image.loading = "lazy";
      image.onerror = () => {
        image.removeAttribute("src");
        imageFrame.classList.add("image-fallback");
        imageFrame.textContent = "m.";
      };
      imageFrame.append(image);
      imageFrame.append(makeElement("span", "category-tag", item.category));
      const details = makeElement("div", "menu-card-body");
      details.append(
        makeElement("h3", "", item.name),
        makeElement("p", "menu-description", item.description || "Made fresh, just for you."),
      );
      const footer = makeElement("div", "menu-card-footer");
      footer.append(makeElement("strong", "menu-price", currency.format(item.price)));
      const button = makeElement("button", "add-button", "Add +");
      button.type = "button";
      button.disabled = item.stock < 1;
      button.textContent = item.stock < 1 ? "Sold out" : "Add +";
      button.addEventListener("click", () => {
        const quantity = cart.get(item.id) || 0;
        if (quantity >= item.stock) {
          window.showToast("That's all the stock we have right now.", true);
          return;
        }
        cart.set(item.id, quantity + 1);
        renderCart();
      });
      footer.append(button);
      details.append(footer);
      card.append(imageFrame, details);
      menu.append(card);
    });
  }

  function renderReceipt(sale) {
    receipt.replaceChildren();
    const heading = makeElement("div", "receipt-heading");
    heading.append(
      makeElement("span", "eyebrow", "ORDER CONFIRMED"),
      makeElement("h3", "", `You're all set, ${sale.customer}.`),
      makeElement("small", "", `Order #${sale.id} · ${new Date(sale.created_at).toLocaleString()}`),
    );
    const items = makeElement("div", "receipt-items");
    sale.items.forEach((item) => {
      const row = makeElement("div", "receipt-row");
      row.append(
        makeElement("span", "", `${item.name} × ${item.quantity}`),
        makeElement("strong", "", currency.format(item.price * item.quantity)),
      );
      items.append(row);
    });
    const sum = makeElement("div", "receipt-total");
    sum.append(makeElement("span", "", "Total paid"), makeElement("strong", "", currency.format(sale.total)));
    const print = makeElement("button", "button button-quiet button-wide", "Print receipt");
    print.type = "button";
    print.addEventListener("click", () => window.print());
    receipt.append(heading, items, sum, print);
    receipt.hidden = false;
    receipt.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  async function refreshMenu() {
    const refreshed = await requestJson("/api/products");
    menuItems.clear();
    renderMenu(refreshed.items);
  }

  function stopPaymentPolling() {
    if (paymentPollTimer) {
      window.clearInterval(paymentPollTimer);
      paymentPollTimer = null;
    }
  }

  function clearActivePayment() {
    stopPaymentPolling();
    activePaymentId = null;
    localStorage.removeItem("mealify-pending-payment");
    paymentSection.hidden = true;
    checkout.innerHTML = 'Pay with UPI <span>↗</span>';
    checkout.disabled = !cart.size || !paymentEnabled;
  }

  function showPaymentOrder(order) {
    activePaymentId = order.id;
    localStorage.setItem("mealify-pending-payment", order.id);
    paymentSection.hidden = false;
    document.getElementById("payment-qr").src = order.qr_data_uri;
    document.getElementById("payment-amount").textContent = currency.format(order.amount);
    document.getElementById("payment-vpa").textContent = order.upi_id;
    const openLink = document.getElementById("upi-open-link");
    openLink.href = order.upi_uri;
    openLink.hidden = !/Android|iPhone|iPad|iPod/i.test(navigator.userAgent);
    paymentStatus.classList.remove("payment-confirmed");
    paymentStatus.textContent = "Waiting for your UPI payment. Only pay once; the cafe confirms it after checking the transfer.";
    checkout.disabled = true;
    checkout.textContent = "UPI payment pending";
    stopPaymentPolling();
    paymentPollTimer = window.setInterval(checkPaymentStatus, 5000);
  }

  async function handlePaymentStatus(order) {
    if (order.status === "paid" && order.sale) {
      clearActivePayment();
      cart.clear();
      renderCart();
      renderReceipt(order.sale);
      window.showToast("UPI payment verified. Order confirmed!");
      try {
        await refreshMenu();
      } catch (error) {
        window.showToast(`Order confirmed. ${error.message}`, true);
      }
      return;
    }
    if (order.status === "expired" || order.status === "cancelled") {
      clearActivePayment();
      await refreshMenu();
      paymentConfigNote.textContent = order.status === "expired"
        ? "This payment QR expired. If you already paid, contact the cafe to reconcile the transfer."
        : "This payment order was cancelled. You can start a new order.";
      window.showToast(
        order.status === "expired"
          ? "Payment QR expired. Contact the cafe if you already paid."
          : "Payment order cancelled.",
        order.status === "expired",
      );
      return;
    }
    if (paymentStatus) paymentStatus.textContent = "Payment is still pending. The cafe verifies UPI transfers manually.";
  }

  async function checkPaymentStatus() {
    if (!activePaymentId) return;
    try {
      const { order } = await requestJson(`/api/payments/upi/orders/${encodeURIComponent(activePaymentId)}`);
      await handlePaymentStatus(order);
    } catch (error) {
      window.showToast(error.message, true);
    }
  }

  document.getElementById("check-payment").addEventListener("click", checkPaymentStatus);

  document.getElementById("cancel-payment").addEventListener("click", async () => {
    if (!activePaymentId || !window.confirm("Cancel this payment order and release its reserved items?")) return;
    try {
      await requestJson(`/api/payments/upi/orders/${encodeURIComponent(activePaymentId)}/cancel`, {
        method: "POST",
      });
      clearActivePayment();
      await refreshMenu();
      window.showToast("Payment order cancelled.");
    } catch (error) {
      window.showToast(error.message, true);
      await checkPaymentStatus();
    }
  });

  checkout.addEventListener("click", async () => {
    const customer = document.getElementById("customer-name").value.trim();
    if (!customer) {
      window.showToast("Add a name for your order.", true);
      return;
    }
    checkout.disabled = true;
    checkout.textContent = "Preparing UPI checkout…";
    let result;
    try {
      result = await requestJson("/api/payments/upi/orders", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          customer,
          items: Array.from(cart, ([product_id, quantity]) => ({ product_id, quantity })),
        }),
      });
    } catch (error) {
      window.showToast(error.message, true);
      checkout.innerHTML = 'Pay with UPI <span>↗</span>';
      checkout.disabled = !cart.size || !paymentEnabled;
      return;
    }

    showPaymentOrder(result.order);
    paymentConfigNote.textContent = "Stock is reserved for 15 minutes. Payment is confirmed by the cafe after checking its UPI account.";
    await refreshMenu().catch((error) => window.showToast(error.message, true));
  });

  Promise.all([
    requestJson("/api/products"),
    requestJson("/api/payments/config"),
  ])
    .then(async ([productData, config]) => {
      renderMenu(productData.items);
      paymentEnabled = config.upi_enabled;
      if (!paymentEnabled) {
        paymentConfigNote.textContent = "UPI is not configured yet. Ask the cafe owner to set its merchant UPI ID.";
        checkout.disabled = true;
      } else {
        paymentConfigNote.textContent = "Free direct UPI QR · payment is manually verified by the cafe.";
        checkout.disabled = !cart.size;
      }
      if (paymentEnabled) {
        const pending = await requestJson("/api/payments/upi/pending");
        if (pending.order) {
          if (pending.order.status === "pending") {
            showPaymentOrder(pending.order);
          } else {
            await handlePaymentStatus(pending.order);
          }
        } else {
          const savedPaymentId = localStorage.getItem("mealify-pending-payment");
          if (savedPaymentId) {
            try {
              const status = await requestJson(
                `/api/payments/upi/orders/${encodeURIComponent(savedPaymentId)}`,
              );
              await handlePaymentStatus(status.order);
            } catch (error) {
              localStorage.removeItem("mealify-pending-payment");
              paymentConfigNote.textContent = error.message;
            }
          }
        }
      }
    })
    .catch((error) => {
      menu.replaceChildren(makeElement("div", "loading-card", error.message));
      menuCount.textContent = "Menu unavailable";
      paymentConfigNote.textContent = "Payment setup could not be loaded.";
    });
  renderCart();
})();

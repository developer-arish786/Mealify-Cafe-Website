# Mealify Cafe Billing

A Flask and SQLite cafe billing app with customer accounts, stock-aware checkout, and a role-protected admin studio for menu, sales, expense, and profit reporting.

## Run locally

1. Install Python 3.10+ and install dependencies:

   ```powershell
   python -m pip install -r requirements.txt
   ```

2. Create the first admin account (passwords must be at least 12 characters):

   ```powershell
   python app.py --create-admin
   ```

3. Start the website:

   ```powershell
   python app.py
   ```

4. Open `http://127.0.0.1:5000`. Customers can register on the sign-in page. Administrators sign in at `/admin` or `/admin/login`; admin accounts are created only with the command above.

The admin dashboard's customer lookup searches by email and shows account details and order history. It never exposes passwords or signs in as the customer. `/admin/register` explains the owner-only setup process; administrator accounts cannot be self-registered.

Admins can archive or unarchive menu items, or permanently remove them; historical sale snapshots are retained, and removal is blocked while an open or expired UPI order refers to the item. Individual expense records can be deleted from the expense ledger, which recalculates the profit reports.

## Free direct UPI QR payments

This app can create a UPI intent QR locally without a payment gateway. It has no gateway integration or gateway processing fee; UPI/bank charges, if any, depend on the merchant account and provider. Direct UPI cannot report payment success to this app automatically, so an administrator must verify the exact amount and UPI/UTR reference in the cafe's bank or UPI app before recording a sale.

Set or update the cafe's real merchant UPI ID once from PowerShell:

```powershell
python app.py --set-upi-id "your-merchant-id@bank" --merchant-name "Mealify"
```

The ID and merchant name are saved in `cafe.db`, so they remain configured when you launch `python app.py` again. To change either, run the command again; if `--merchant-name` is omitted, the current merchant name is kept. The `MEALIFY_UPI_ID` and `MEALIFY_MERCHANT_NAME` environment variables are still supported when no saved UPI ID exists.

Do not use a sample or another person's UPI ID. The QR contains the configured VPA and exact order amount; customers can scan it with a compatible UPI app. Pending payments reserve stock for 15 minutes. Expired payments are shown in the admin panel for reconciliation; if money arrived after expiry but stock is unavailable, refund it manually rather than recording a sale.

Card payments are intentionally not enabled: collecting card numbers or CVV in this app is unsafe, and card processing requires a compliant payment provider which may charge transaction fees. This direct-QR mode never asks for or stores card details.

The database is created as `cafe.db` on first launch and the initial sample menu is added automatically. Set `SECRET_KEY` to a persistent random value before deployment. `CAFE_DATABASE`, `HOST`, `PORT`, and `COOKIE_SECURE=1` can also be set through environment variables. Serve the app behind an HTTPS-capable production WSGI server for deployment; Flask's development server is intended for local use only.

Profit reports use the recorded sales and item cost snapshots: gross profit is sales revenue less cost of goods sold, and net profit is gross profit less recorded expenses. Chart.js and the web fonts load from CDNs.

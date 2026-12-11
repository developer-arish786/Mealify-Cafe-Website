import base64
import io
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from unittest.mock import patch

import app as cafe


class CafeAppTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "test-cafe.db"
        self.database_patch = patch.object(cafe, "DATABASE", self.database_path)
        self.database_patch.start()
        self.upload_path = Path(self.temp_dir.name) / "uploads"
        self.upload_patch = patch.object(cafe, "UPLOAD_FOLDER", self.upload_path)
        self.upload_patch.start()
        self.upi_patch = patch.dict(
            os.environ,
            {
                "MEALIFY_UPI_ID": "mealify.test@upi",
                "MEALIFY_MERCHANT_NAME": "Mealify Test Cafe",
            },
        )
        self.upi_patch.start()
        cafe.initialize_database()
        cafe.create_admin("owner@example.com", "strong-admin-password")
        cafe.app.config.update(TESTING=True, SECRET_KEY="test-secret")
        self.client = cafe.app.test_client()
        self.admin_client = cafe.app.test_client()

    def tearDown(self):
        self.upi_patch.stop()
        self.upload_patch.stop()
        self.database_patch.stop()
        self.temp_dir.cleanup()

    def csrf_token(self, client=None):
        active_client = client or self.client
        with active_client.session_transaction() as session:
            if "csrf_token" not in session:
                session["csrf_token"] = "test-csrf-token"
            return session["csrf_token"]

    def login(self, email, password, client=None):
        active_client = client or self.client
        token = self.csrf_token(active_client)
        return active_client.post(
            "/login",
            data={"email": email, "password": password, "csrf_token": token},
            follow_redirects=False,
        )

    def test_customer_can_register_place_order_and_is_denied_admin_data(self):
        token = self.csrf_token()
        response = self.client.post(
            "/register",
            data={
                "username": "Sam",
                "email": "sam@example.com",
                "password": "customer-password",
                "csrf_token": token,
            },
        )
        self.assertEqual(response.status_code, 302)
        menu = self.client.get("/api/products").get_json()["items"]
        first, second = menu[:2]
        token = self.csrf_token()
        payment = self.client.post(
            "/api/payments/upi/orders",
            json={
                "customer": "Sam",
                "items": [
                    {"product_id": first["id"], "quantity": 2},
                    {"product_id": second["id"], "quantity": 1},
                ],
            },
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(payment.status_code, 201)
        order = payment.get_json()["order"]
        expected_total = first["price"] * 2 + second["price"]
        self.assertEqual(order["amount"], expected_total)
        self.assertTrue(order["qr_data_uri"].startswith("data:image/svg+xml;base64,"))
        qr_svg = base64.b64decode(order["qr_data_uri"].split(",", 1)[1]).decode()
        self.assertIn("<svg", qr_svg)
        qr_payload = parse_qs(urlparse(order["upi_uri"]).query)
        self.assertEqual(qr_payload["pa"], ["mealify.test@upi"])
        self.assertEqual(qr_payload["am"], [f"{expected_total:.2f}"])
        self.assertEqual(self.client.get("/api/admin/dashboard").status_code, 403)
        self.assertEqual(self.client.get("/api/admin/users?email=sam%40example.com").status_code, 403)
        unpaid_sale = self.client.post(
            "/api/sales",
            json={"customer": "Sam", "items": [{"product_id": first["id"], "quantity": 1}]},
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(unpaid_sale.status_code, 410)
        with cafe.database() as db:
            remaining = db.execute(
                "SELECT stock FROM products WHERE id = ?", (first["id"],)
            ).fetchone()["stock"]
            lines = db.execute("SELECT COUNT(*) FROM sale_items").fetchone()[0]
        self.assertEqual(remaining, first["stock"] - 2)
        self.assertEqual(lines, 0)

        self.login("owner@example.com", "strong-admin-password", self.admin_client)
        pending = self.admin_client.get("/api/admin/payments/pending").get_json()["items"]
        self.assertEqual(len(pending), 1)
        token = self.csrf_token(self.admin_client)
        verified = self.admin_client.post(
            f"/api/admin/payments/{order['id']}/verify",
            json={"transaction_ref": "upi1234567890"},
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(verified.status_code, 200)
        self.assertEqual(verified.get_json()["sale"]["total"], expected_total)
        duplicate = self.admin_client.post(
            f"/api/admin/payments/{order['id']}/verify",
            json={"transaction_ref": "UPI1234567890"},
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(duplicate.status_code, 409)
        status = self.client.get(f"/api/payments/upi/orders/{order['id']}")
        self.assertEqual(status.get_json()["order"]["status"], "paid")
        self.assertEqual(len(status.get_json()["order"]["sale"]["items"]), 2)
        with cafe.database() as db:
            lines = db.execute("SELECT COUNT(*) FROM sale_items").fetchone()[0]
        self.assertEqual(lines, 2)

    def test_admin_profit_uses_sale_items_and_expenses(self):
        self.login("owner@example.com", "strong-admin-password")
        self.login("owner@example.com", "strong-admin-password", self.admin_client)
        dashboard_page = self.client.get("/admin")
        self.assertEqual(dashboard_page.status_code, 200)
        self.assertIn(b"Mealify", dashboard_page.data)
        self.assertIn(b"brand-mark", dashboard_page.data)
        self.assertIn(b'id="customer-search-form"', dashboard_page.data)
        self.assertIn(b'id="revenue-chart"', dashboard_page.data)
        self.assertIn(b'id="product-chart"', dashboard_page.data)
        self.assertIn(b'id="expense-chart"', dashboard_page.data)
        token = self.csrf_token()
        menu = self.client.get("/api/products").get_json()["items"]
        first, second = menu[:2]
        with cafe.database() as db:
            costs = {
                row["id"]: row["cost"]
                for row in db.execute("SELECT id, cost FROM products WHERE id IN (?, ?)", (first["id"], second["id"]))
            }
        payment = self.client.post(
            "/api/payments/upi/orders",
            json={
                "customer": "Walk-in",
                "items": [
                    {"product_id": first["id"], "quantity": 2},
                    {"product_id": second["id"], "quantity": 1},
                ],
            },
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(payment.status_code, 201)
        order = payment.get_json()["order"]
        admin_token = self.csrf_token(self.admin_client)
        sale = self.admin_client.post(
            f"/api/admin/payments/{order['id']}/verify",
            json={"transaction_ref": "profit123456789"},
            headers={"X-CSRF-Token": admin_token},
        )
        self.assertEqual(sale.status_code, 200)
        lookup = self.admin_client.get("/api/admin/users?email=OWNER%40EXAMPLE.COM")
        self.assertEqual(lookup.status_code, 200)
        lookup_data = lookup.get_json()
        self.assertEqual(lookup_data["user"]["email"], "owner@example.com")
        self.assertNotIn("password_hash", lookup_data["user"])
        self.assertEqual(len(lookup_data["orders"]), 1)
        self.assertEqual(
            lookup_data["orders"][0]["items"][0]["item_name"],
            first["name"],
        )
        expense = self.admin_client.post(
            "/api/admin/expenses",
            json={
                "category": "Supplies",
                "description": "Beans",
                "amount": 10,
                "expense_date": date.today().isoformat(),
            },
            headers={"X-CSRF-Token": admin_token},
        )
        self.assertEqual(expense.status_code, 201)
        metrics = self.admin_client.get("/api/admin/dashboard").get_json()["metrics"]
        expected_revenue = first["price"] * 2 + second["price"]
        expected_cost = costs[first["id"]] * 2 + costs[second["id"]]
        self.assertEqual(metrics["year_revenue"], expected_revenue)
        self.assertEqual(metrics["year_gross_profit"], expected_revenue - expected_cost)
        self.assertEqual(metrics["year_net_profit"], expected_revenue - expected_cost - 10)

    def test_upi_order_cancellation_releases_reserved_stock_and_missing_vpa_fails_closed(self):
        token = self.csrf_token()
        self.client.post(
            "/register",
            data={
                "username": "Sam",
                "email": "sam@example.com",
                "password": "customer-password",
                "csrf_token": token,
            },
        )
        item = self.client.get("/api/products").get_json()["items"][0]
        token = self.csrf_token()
        fractional_quantity = self.client.post(
            "/api/payments/upi/orders",
            json={
                "customer": "Sam",
                "items": [{"product_id": item["id"], "quantity": 1.5}],
            },
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(fractional_quantity.status_code, 400)
        created = self.client.post(
            "/api/payments/upi/orders",
            json={
                "customer": "Sam",
                "items": [{"product_id": item["id"], "quantity": 1}],
            },
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(created.status_code, 201)
        order_id = created.get_json()["order"]["id"]
        with cafe.database() as db:
            reserved_stock = db.execute(
                "SELECT stock FROM products WHERE id = ?", (item["id"],)
            ).fetchone()["stock"]
        self.assertEqual(reserved_stock, item["stock"] - 1)

        self.login("owner@example.com", "strong-admin-password", self.admin_client)
        remove_pending_item = self.admin_client.delete(
            f"/api/admin/products/{item['id']}/remove",
            headers={"X-CSRF-Token": self.csrf_token(self.admin_client)},
        )
        self.assertEqual(remove_pending_item.status_code, 405)
        remove_pending_item = self.admin_client.post(
            f"/api/admin/products/{item['id']}/remove",
            headers={"X-CSRF-Token": self.csrf_token(self.admin_client)},
        )
        self.assertEqual(remove_pending_item.status_code, 409)

        cancelled = self.client.post(
            f"/api/payments/upi/orders/{order_id}/cancel",
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(cancelled.status_code, 200)
        with cafe.database() as db:
            restored_stock = db.execute(
                "SELECT stock FROM products WHERE id = ?", (item["id"],)
            ).fetchone()["stock"]
        self.assertEqual(restored_stock, item["stock"])
        removed = self.admin_client.post(
            f"/api/admin/products/{item['id']}/remove",
            headers={"X-CSRF-Token": self.csrf_token(self.admin_client)},
        )
        self.assertEqual(removed.status_code, 200)

        with patch.dict(os.environ, {"MEALIFY_UPI_ID": ""}):
            config = self.client.get("/api/payments/config").get_json()
            self.assertFalse(config["upi_enabled"])
            self.assertFalse(config["card_payments_enabled"])
            unavailable = self.client.post(
                "/api/payments/upi/orders",
                json={
                    "customer": "Sam",
                    "items": [{"product_id": item["id"], "quantity": 1}],
                },
                headers={"X-CSRF-Token": token},
            )
        self.assertEqual(unavailable.status_code, 503)

    def test_upi_configuration_persists_and_can_be_updated(self):
        cafe.save_upi_configuration("first.cafe@upi", "First Cafe")
        with patch.dict(os.environ, {"MEALIFY_UPI_ID": "", "MEALIFY_MERCHANT_NAME": ""}):
            self.assertEqual(
                cafe.upi_configuration(),
                {"upi_id": "first.cafe@upi", "merchant_name": "First Cafe"},
            )

        cafe.save_upi_configuration("updated.cafe@upi", "Updated Cafe")
        self.assertEqual(
            cafe.upi_configuration(),
            {"upi_id": "updated.cafe@upi", "merchant_name": "Updated Cafe"},
        )
        with self.assertRaises(ValueError):
            cafe.save_upi_configuration("not-a-valid-upi-id")

    def test_expired_upi_order_releases_stock_and_late_payment_re_reserves_it(self):
        token = self.csrf_token()
        self.client.post(
            "/register",
            data={
                "username": "Sam",
                "email": "sam@example.com",
                "password": "customer-password",
                "csrf_token": token,
            },
        )
        item = self.client.get("/api/products").get_json()["items"][0]
        token = self.csrf_token()
        created = self.client.post(
            "/api/payments/upi/orders",
            json={
                "customer": "Sam",
                "items": [{"product_id": item["id"], "quantity": 1}],
            },
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(created.status_code, 201)
        order_id = created.get_json()["order"]["id"]
        with cafe.database() as db:
            db.execute(
                "UPDATE payment_orders SET expires_at = 0 WHERE id = ?",
                (order_id,),
            )
            reserved_stock = db.execute(
                "SELECT stock FROM products WHERE id = ?", (item["id"],)
            ).fetchone()["stock"]
        self.assertEqual(reserved_stock, item["stock"] - 1)

        self.login("owner@example.com", "strong-admin-password", self.admin_client)
        pending = self.admin_client.get("/api/admin/payments/pending").get_json()["items"]
        self.assertEqual(pending[0]["status"], "expired")
        with cafe.database() as db:
            released_stock = db.execute(
                "SELECT stock FROM products WHERE id = ?", (item["id"],)
            ).fetchone()["stock"]
        self.assertEqual(released_stock, item["stock"])

        admin_token = self.csrf_token(self.admin_client)
        verified = self.admin_client.post(
            f"/api/admin/payments/{order_id}/verify",
            json={"transaction_ref": "late123456789"},
            headers={"X-CSRF-Token": admin_token},
        )
        self.assertEqual(verified.status_code, 200)
        with cafe.database() as db:
            final_stock = db.execute(
                "SELECT stock FROM products WHERE id = ?", (item["id"],)
            ).fetchone()["stock"]
            sale_count = db.execute("SELECT COUNT(*) FROM sales").fetchone()[0]
        self.assertEqual(final_stock, item["stock"] - 1)
        self.assertEqual(sale_count, 1)

    def test_admin_route_has_separate_login_and_only_admin_can_sign_in(self):
        response = self.client.get("/admin")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/admin/login"))
        self.assertEqual(self.client.get("/admin/login").status_code, 200)
        registration = self.client.get("/admin/register")
        self.assertEqual(registration.status_code, 302)
        self.assertTrue(registration.headers["Location"].endswith("/admin/login"))

        token = self.csrf_token()
        self.client.post(
            "/register",
            data={
                "username": "Sam",
                "email": "sam@example.com",
                "password": "customer-password",
                "csrf_token": token,
            },
        )
        token = self.csrf_token()
        customer_login = self.client.post(
            "/admin/login",
            data={
                "email": "sam@example.com",
                "password": "customer-password",
                "csrf_token": token,
            },
        )
        self.assertEqual(customer_login.status_code, 200)
        self.assertIn(b"Admin email or password was not recognized.", customer_login.data)

        token = self.csrf_token()
        admin_login = self.client.post(
            "/admin/login",
            data={
                "email": "owner@example.com",
                "password": "strong-admin-password",
                "csrf_token": token,
            },
        )
        self.assertEqual(admin_login.status_code, 302)
        self.assertTrue(admin_login.headers["Location"].endswith("/admin"))
        self.assertEqual(self.client.get("/admin").status_code, 200)
        token = self.csrf_token()
        logout = self.client.post("/logout", data={"csrf_token": token})
        self.assertEqual(logout.status_code, 302)
        self.assertTrue(logout.headers["Location"].endswith("/admin/login"))

    def test_admin_can_replace_archive_restore_and_remove_an_item(self):
        self.login("owner@example.com", "strong-admin-password")
        token = self.csrf_token()
        created = self.client.post(
            "/api/admin/products",
            data={
                "name": "Seasonal special",
                "category": "Kitchen",
                "description": "A test item",
                "price": "95",
                "cost": "35",
                "stock": "6",
                "image": (io.BytesIO(b"\x89PNG\r\n\x1a\nfirst"), "special.png"),
            },
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(created.status_code, 200)
        item = created.get_json()["item"]
        first_image = self.upload_path / item["image"].rsplit("/", 1)[-1]
        self.assertTrue(first_image.is_file())

        updated = self.client.put(
            f"/api/admin/products/{item['id']}",
            data={
                "name": "Seasonal special",
                "category": "Kitchen",
                "description": "New display image",
                "price": "95",
                "cost": "35",
                "stock": "6",
                "image": (io.BytesIO(b"\x89PNG\r\n\x1a\nsecond"), "replacement.png"),
            },
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(updated.status_code, 200)
        self.assertNotEqual(updated.get_json()["item"]["image"], item["image"])
        self.assertFalse(first_image.exists())
        archived = self.client.delete(
            f"/api/admin/products/{item['id']}",
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(archived.status_code, 200)
        visible_ids = [row["id"] for row in self.client.get("/api/products").get_json()["items"]]
        self.assertNotIn(item["id"], visible_ids)
        restored = self.client.post(
            f"/api/admin/products/{item['id']}/restore",
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(restored.status_code, 200)
        visible_ids = [row["id"] for row in self.client.get("/api/products").get_json()["items"]]
        self.assertIn(item["id"], visible_ids)

        archived_again = self.client.delete(
            f"/api/admin/products/{item['id']}",
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(archived_again.status_code, 200)
        removed = self.client.post(
            f"/api/admin/products/{item['id']}/remove",
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(removed.status_code, 200)
        self.assertFalse((self.upload_path / updated.get_json()["item"]["image"].rsplit("/", 1)[-1]).exists())
        remaining_ids = [row["id"] for row in self.client.get("/api/admin/products").get_json()["items"]]
        self.assertNotIn(item["id"], remaining_ids)

    def test_admin_can_delete_an_expense_and_refresh_profit_totals(self):
        self.login("owner@example.com", "strong-admin-password", self.admin_client)
        token = self.csrf_token(self.admin_client)
        created = self.admin_client.post(
            "/api/admin/expenses",
            json={
                "category": "Supplies",
                "description": "Coffee beans",
                "amount": 25,
                "expense_date": date.today().isoformat(),
            },
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(created.status_code, 201)
        expense_id = created.get_json()["item"]["id"]
        self.assertEqual(
            self.admin_client.get("/api/admin/dashboard").get_json()["metrics"]["year_expenses"],
            25,
        )

        removed = self.admin_client.delete(
            f"/api/admin/expenses/{expense_id}",
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(self.admin_client.get("/api/admin/expenses").get_json()["items"], [])
        self.assertEqual(
            self.admin_client.get("/api/admin/dashboard").get_json()["metrics"]["year_expenses"],
            0,
        )
        missing = self.admin_client.delete(
            f"/api/admin/expenses/{expense_id}",
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(missing.status_code, 404)


if __name__ == "__main__":
    unittest.main()

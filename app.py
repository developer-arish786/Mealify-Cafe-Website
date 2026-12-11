import argparse
import base64
import os
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import date, datetime
from functools import wraps
from getpass import getpass
from pathlib import Path
from urllib.parse import urlencode

from flask import (
    Flask,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename
import qrcode
from qrcode.image.svg import SvgPathImage


BASE_DIR = Path(__file__).resolve().parent
DATABASE = Path(os.environ.get("CAFE_DATABASE", BASE_DIR / "cafe.db"))
UPLOAD_FOLDER = BASE_DIR / "static" / "uploads"
ALLOWED_IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "webp"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024
UPI_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,256}@[A-Za-z0-9.-]{2,64}$")
PAYMENT_ORDER_TTL_SECONDS = 15 * 60

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
    MAX_CONTENT_LENGTH=MAX_IMAGE_BYTES + 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE") == "1",
)


@contextmanager
def database():
    DATABASE.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATABASE)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize_database():
    with database() as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user'
                    CHECK (role IN ('user', 'admin')),
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'Cafe',
                description TEXT NOT NULL DEFAULT '',
                price REAL NOT NULL CHECK (price >= 0),
                cost REAL NOT NULL DEFAULT 0 CHECK (cost >= 0),
                stock INTEGER NOT NULL DEFAULT 0 CHECK (stock >= 0),
                image TEXT NOT NULL DEFAULT '',
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sales (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
                customer TEXT NOT NULL,
                total REAL NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sale_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sale_id INTEGER NOT NULL REFERENCES sales(id),
                product_id INTEGER REFERENCES products(id) ON DELETE SET NULL,
                item_name TEXT NOT NULL,
                price REAL NOT NULL,
                cost REAL NOT NULL,
                quantity INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS payment_orders (
                id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id),
                customer TEXT NOT NULL,
                amount_paise INTEGER NOT NULL CHECK (amount_paise > 0),
                upi_id TEXT NOT NULL,
                merchant_name TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'paid', 'expired', 'cancelled')),
                created_at TEXT NOT NULL,
                expires_at INTEGER NOT NULL,
                paid_at TEXT,
                transaction_ref TEXT UNIQUE,
                sale_id INTEGER UNIQUE REFERENCES sales(id)
            );
            CREATE TABLE IF NOT EXISTS payment_order_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                payment_order_id TEXT NOT NULL REFERENCES payment_orders(id) ON DELETE CASCADE,
                product_id INTEGER REFERENCES products(id) ON DELETE SET NULL,
                item_name TEXT NOT NULL,
                price REAL NOT NULL,
                cost REAL NOT NULL,
                quantity INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS expenses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                amount REAL NOT NULL CHECK (amount > 0),
                expense_date TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        db.execute(
            """CREATE INDEX IF NOT EXISTS idx_payment_orders_user_status
               ON payment_orders (user_id, status, expires_at)"""
        )
        if db.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0:
            now = datetime.now().astimezone().isoformat(timespec="seconds")
            seed_items = [
                ("Masala Chai", "Coffee & Tea", "Spiced tea, brewed fresh.", 35, 12, 40, "https://images.unsplash.com/photo-1571934811356-5cc061b6821f?w=720"),
                ("Velvet Cappuccino", "Coffee & Tea", "Double espresso with silky foam.", 120, 42, 30, "https://images.unsplash.com/photo-1509042239860-f550ce710b93?w=720"),
                ("Classic Burger", "Kitchen", "House patty, greens and toasted brioche.", 180, 78, 24, "https://images.unsplash.com/photo-1568901346375-23c9450c58cd?w=720"),
                ("Garden Pizza", "Kitchen", "Stone-baked with garden vegetables.", 240, 110, 18, "https://images.unsplash.com/photo-1513104890138-7c749659a591?w=720"),
                ("Paneer Sandwich", "Kitchen", "Grilled paneer with a mint finish.", 145, 62, 22, "https://images.unsplash.com/photo-1528735602780-2552fd46c7af?w=720"),
                ("Golden Samosa", "Quick bites", "Crisp pastry with a spiced filling.", 30, 11, 50, "https://images.unsplash.com/photo-1601050690597-df0568f70950?w=720"),
            ]
            db.executemany(
                """INSERT INTO products
                   (name, category, description, price, cost, stock, image, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                [(*item, now) for item in seed_items],
            )


def upi_configuration():
    with database() as db:
        settings = {
            row["key"]: row["value"]
            for row in db.execute(
                "SELECT key, value FROM app_settings WHERE key IN ('upi_id', 'merchant_name')"
            )
        }
    upi_id = settings.get("upi_id", os.environ.get("MEALIFY_UPI_ID", "")).strip()
    if not UPI_ID_PATTERN.fullmatch(upi_id):
        return None
    merchant_name = settings.get(
        "merchant_name", os.environ.get("MEALIFY_MERCHANT_NAME", "Mealify")
    ).strip() or "Mealify"
    return {"upi_id": upi_id, "merchant_name": merchant_name[:80]}


def save_upi_configuration(upi_id, merchant_name=None):
    upi_id = upi_id.strip()
    if not UPI_ID_PATTERN.fullmatch(upi_id):
        raise ValueError("Enter a valid merchant UPI ID.")
    if merchant_name is None:
        existing = upi_configuration()
        merchant_name = existing["merchant_name"] if existing else "Mealify"
    merchant_name = merchant_name.strip() or "Mealify"
    with database() as db:
        db.executemany(
            """INSERT INTO app_settings (key, value) VALUES (?, ?)
               ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
            (("upi_id", upi_id), ("merchant_name", merchant_name[:80])),
        )


def build_upi_uri(order):
    config = upi_configuration()
    if "upi_id" in order.keys():
        upi_id = order["upi_id"]
        merchant_name = order["merchant_name"]
    elif config is not None:
        upi_id = config["upi_id"]
        merchant_name = config["merchant_name"]
    else:
        raise ValueError("UPI is not configured. Set MEALIFY_UPI_ID to your merchant UPI ID.")
    amount = f"{order['amount_paise'] // 100}.{order['amount_paise'] % 100:02d}"
    reference = f"MF{order['id'][:20]}"
    query = urlencode(
        {
            "pa": upi_id,
            "pn": merchant_name,
            "am": amount,
            "cu": "INR",
            "tn": f"Mealify order {order['id'][:12]}",
            "tr": reference,
        }
    )
    return f"upi://pay?{query}"


def build_qr_data_uri(payload):
    qr = qrcode.QRCode(
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=6,
        border=4,
    )
    qr.add_data(payload)
    qr.make(fit=True)
    image = qr.make_image(
        image_factory=SvgPathImage,
        fill_color="#111111",
        back_color="#ffffff",
    )
    svg = image.to_string()
    if isinstance(svg, str):
        svg = svg.encode("utf-8")
    encoded = base64.b64encode(svg).decode("ascii")
    return f"data:image/svg+xml;base64,{encoded}"


def release_payment_order_inventory(db, payment_order_id):
    items = db.execute(
        """SELECT product_id, quantity FROM payment_order_items
           WHERE payment_order_id = ? AND product_id IS NOT NULL""",
        (payment_order_id,),
    ).fetchall()
    for item in items:
        db.execute(
            "UPDATE products SET stock = stock + ? WHERE id = ?",
            (item["quantity"], item["product_id"]),
        )


def expire_pending_payment_orders(db, now=None):
    current_time = int(time.time()) if now is None else now
    expired = db.execute(
        """SELECT id FROM payment_orders
           WHERE status = 'pending' AND expires_at <= ?""",
        (current_time,),
    ).fetchall()
    for order in expired:
        release_payment_order_inventory(db, order["id"])
        db.execute(
            """UPDATE payment_orders SET status = 'expired'
               WHERE id = ? AND status = 'pending'""",
            (order["id"],),
        )


def payment_order_details(db, order):
    items = db.execute(
        """SELECT item_name, price, quantity
           FROM payment_order_items WHERE payment_order_id = ? ORDER BY id""",
        (order["id"],),
    ).fetchall()
    uri = build_upi_uri(order)
    return {
        "id": order["id"],
        "customer": order["customer"],
        "amount": order["amount_paise"] / 100,
        "status": order["status"],
        "created_at": order["created_at"],
        "expires_at": order["expires_at"],
        "upi_id": order["upi_id"],
        "upi_uri": uri,
        "qr_data_uri": build_qr_data_uri(uri),
        "items": [dict(item) for item in items],
    }


def current_user():
    if "user_id" not in session:
        return None
    if getattr(g, "current_user", None) is None:
        with database() as db:
            g.current_user = db.execute(
                "SELECT id, username, email, role FROM users WHERE id = ?",
                (session["user_id"],),
            ).fetchone()
    return g.current_user


def require_api_user(admin=False):
    def decorator(function):
        @wraps(function)
        def wrapped(*args, **kwargs):
            user = current_user()
            if user is None:
                return jsonify(error="Please sign in to continue."), 401
            if admin and user["role"] != "admin":
                return jsonify(error="Administrator access is required."), 403
            return function(*args, **kwargs)

        return wrapped

    return decorator


def admin_page(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        user = current_user()
        if user is None:
            return redirect(url_for("admin_login"))
        if user["role"] != "admin":
            return redirect(url_for("admin_login"))
        return function(*args, **kwargs)

    return wrapped


def json_error(message, status=400):
    return jsonify(error=message), status


def parse_positive_number(value, label, allow_zero=False):
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} must be a valid number.")
    if number < 0 or (number == 0 and not allow_zero):
        raise ValueError(f"{label} must be greater than zero.")
    return round(number, 2)


def parse_stock(value):
    try:
        stock = int(value)
    except (TypeError, ValueError):
        raise ValueError("Quantity must be a whole number.")
    if stock < 0:
        raise ValueError("Quantity cannot be negative.")
    return stock


def save_product_image(file):
    if not file or not file.filename:
        return None
    original_name = secure_filename(file.filename)
    extension = original_name.rsplit(".", 1)[-1].lower() if "." in original_name else ""
    if extension not in ALLOWED_IMAGE_EXTENSIONS:
        raise ValueError("Choose a JPG, PNG, or WebP image.")
    file.stream.seek(0, os.SEEK_END)
    file_size = file.stream.tell()
    file.stream.seek(0)
    if file_size > MAX_IMAGE_BYTES:
        raise ValueError("Images must be 5 MB or smaller.")
    header = file.stream.read(12)
    file.stream.seek(0)
    signatures = {
        "jpg": header.startswith(b"\xff\xd8\xff"),
        "jpeg": header.startswith(b"\xff\xd8\xff"),
        "png": header.startswith(b"\x89PNG\r\n\x1a\n"),
        "webp": header.startswith(b"RIFF") and header[8:12] == b"WEBP",
    }
    if not signatures[extension]:
        raise ValueError("The selected file does not match its image format.")
    UPLOAD_FOLDER.mkdir(parents=True, exist_ok=True)
    filename = f"{secrets.token_hex(16)}.{extension}"
    file.save(UPLOAD_FOLDER / filename)
    return f"/static/uploads/{filename}"


def remove_uploaded_image(image_path):
    if not image_path.startswith("/static/uploads/"):
        return
    image_file = (UPLOAD_FOLDER / Path(image_path).name).resolve()
    if image_file.parent == UPLOAD_FOLDER.resolve() and image_file.is_file():
        image_file.unlink()


@app.before_request
def enforce_csrf():
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        expected = session.get("csrf_token")
        supplied = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token")
        if not expected or not supplied or not secrets.compare_digest(expected, supplied):
            if request.path.startswith("/api/"):
                return json_error("Your session token expired. Refresh and try again.", 400)
            abort(400, description="Your session token expired. Refresh and try again.")


@app.context_processor
def template_context():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    return {
        "csrf_token": session["csrf_token"],
        "signed_in_user": current_user(),
    }


@app.after_request
def add_security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


@app.errorhandler(413)
def upload_too_large(_error):
    if request.path.startswith("/api/"):
        return json_error("The uploaded file is too large.", 413)
    flash("The uploaded file is too large.", "error")
    return redirect(request.referrer or url_for("admin_dashboard"))


@app.get("/")
def home():
    user = current_user()
    if user is None:
        return redirect(url_for("login"))
    if user["role"] == "admin":
        return redirect(url_for("admin_dashboard"))
    return render_template("index.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user():
        return redirect(url_for("home"))
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        with database() as db:
            user = db.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if user and check_password_hash(user["password_hash"], password):
            session.clear()
            session["user_id"] = user["id"]
            session["csrf_token"] = secrets.token_urlsafe(32)
            return redirect(url_for("home"))
        flash("That email and password combination was not recognized.", "error")
    return render_template("login.html", mode="login")


@app.route("/register", methods=["GET", "POST"])
def register():
    if current_user():
        return redirect(url_for("home"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        if not username or len(username) > 80:
            flash("Enter a name of 1–80 characters.", "error")
        elif "@" not in email or len(email) > 254:
            flash("Enter a valid email address.", "error")
        elif len(password) < 8:
            flash("Use a password with at least 8 characters.", "error")
        else:
            try:
                with database() as db:
                    cursor = db.execute(
                        """INSERT INTO users (username, email, password_hash, created_at)
                           VALUES (?, ?, ?, ?)""",
                        (
                            username,
                            email,
                            generate_password_hash(password),
                            datetime.now().astimezone().isoformat(timespec="seconds"),
                        ),
                    )
                    user_id = cursor.lastrowid
                session.clear()
                session["user_id"] = user_id
                session["csrf_token"] = secrets.token_urlsafe(32)
                return redirect(url_for("home"))
            except sqlite3.IntegrityError:
                flash("An account with that email already exists.", "error")
    return render_template("login.html", mode="register")


@app.post("/logout")
def logout():
    user = current_user()
    destination = "admin_login" if user and user["role"] == "admin" else "login"
    session.clear()
    return redirect(url_for(destination))


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    user = current_user()
    if user and user["role"] == "admin":
        return redirect(url_for("admin_dashboard"))
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        with database() as db:
            user = db.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if user and user["role"] == "admin" and check_password_hash(user["password_hash"], password):
            session.clear()
            session["user_id"] = user["id"]
            session["csrf_token"] = secrets.token_urlsafe(32)
            return redirect(url_for("admin_dashboard"))
        flash("Admin email or password was not recognized.", "error")
    return render_template("admin_login.html")


@app.get("/admin/register")
def admin_register():
    flash("Admin accounts are created by the site owner using the setup command.", "info")
    return redirect(url_for("admin_login"))


@app.get("/admin")
@admin_page
def admin_dashboard():
    return render_template("admin.html")


@app.get("/api/products")
@require_api_user()
def products():
    with database() as db:
        rows = db.execute(
            """SELECT id, name, category, description, price, stock, image
               FROM products WHERE active = 1 ORDER BY category, name"""
        ).fetchall()
    return jsonify(items=[dict(row) for row in rows])


@app.post("/api/sales")
@require_api_user()
def create_sale():
    return json_error("Unpaid orders cannot be recorded as sales. Use UPI checkout.", 410)


@app.get("/api/payments/config")
@require_api_user()
def payment_config():
    config = upi_configuration()
    return jsonify(
        upi_enabled=config is not None,
        upi_id=config["upi_id"] if config else None,
        merchant_name=config["merchant_name"] if config else None,
        card_payments_enabled=False,
    )


@app.post("/api/payments/upi/orders")
@require_api_user()
def create_upi_order():
    if upi_configuration() is None:
        return json_error(
            "UPI payments are not configured. The cafe owner must set MEALIFY_UPI_ID.",
            503,
        )
    payload = request.get_json(silent=True) or {}
    customer = str(payload.get("customer", "")).strip()
    items = payload.get("items")
    if not customer or len(customer) > 100:
        return json_error("Enter a customer name (up to 100 characters).")
    if not isinstance(items, list) or not items or len(items) > 100:
        return json_error("Add at least one menu item.")
    quantities = {}
    try:
        for item in items:
            raw_product_id = str(item["product_id"]).strip()
            raw_quantity = str(item["quantity"]).strip()
            if not raw_product_id.isdecimal() or not raw_quantity.isdecimal():
                raise ValueError
            product_id = int(raw_product_id)
            quantity = int(raw_quantity)
            if product_id < 1 or quantity < 1 or quantity > 100:
                raise ValueError
            quantities[product_id] = quantities.get(product_id, 0) + quantity
            if quantities[product_id] > 100:
                raise ValueError
    except (KeyError, TypeError, ValueError):
        return json_error("One or more order quantities are invalid.")

    now = datetime.now().astimezone()
    created_at = now.isoformat(timespec="seconds")
    expires_at = int(time.time()) + PAYMENT_ORDER_TTL_SECONDS
    payment_order_id = uuid.uuid4().hex
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        expire_pending_payment_orders(db)
        pending = db.execute(
            """SELECT id FROM payment_orders
               WHERE user_id = ? AND status = 'pending' LIMIT 1""",
            (current_user()["id"],),
        ).fetchone()
        if pending:
            return json_error(
                "You already have a pending UPI order. Resume or cancel it before starting another.",
                409,
            )

        product_rows = {}
        for product_id, quantity in quantities.items():
            product = db.execute(
                "SELECT * FROM products WHERE id = ? AND active = 1",
                (product_id,),
            ).fetchone()
            if product is None:
                return json_error("A menu item is no longer available.")
            if product["stock"] < quantity:
                return json_error(f"Not enough stock for {product['name']}.")
            product_rows[product_id] = product

        amount_paise = sum(
            int(round(product_rows[product_id]["price"] * 100)) * quantity
            for product_id, quantity in quantities.items()
        )
        if amount_paise < 100:
            return json_error("The minimum UPI order amount is ₹1.00.")
        db.execute(
            """INSERT INTO payment_orders
               (id, user_id, customer, amount_paise, upi_id, merchant_name,
                status, created_at, expires_at)
               VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)""",
            (
                payment_order_id,
                current_user()["id"],
                customer,
                amount_paise,
                upi_configuration()["upi_id"],
                upi_configuration()["merchant_name"],
                created_at,
                expires_at,
            ),
        )
        for product_id, quantity in quantities.items():
            product = product_rows[product_id]
            db.execute(
                """INSERT INTO payment_order_items
                   (payment_order_id, product_id, item_name, price, cost, quantity)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    payment_order_id,
                    product_id,
                    product["name"],
                    product["price"],
                    product["cost"],
                    quantity,
                ),
            )
            db.execute(
                "UPDATE products SET stock = stock - ? WHERE id = ?",
                (quantity, product_id),
            )
        order = db.execute(
            "SELECT * FROM payment_orders WHERE id = ?",
            (payment_order_id,),
        ).fetchone()
        details = payment_order_details(db, order)
    return jsonify(order=details), 201


@app.get("/api/payments/upi/pending")
@require_api_user()
def current_upi_order():
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        expire_pending_payment_orders(db)
        order = db.execute(
            """SELECT * FROM payment_orders
               WHERE user_id = ? AND status = 'pending'
               ORDER BY created_at DESC LIMIT 1""",
            (current_user()["id"],),
        ).fetchone()
        if order is None:
            return jsonify(order=None)
        return jsonify(order=payment_order_details(db, order))


@app.get("/api/payments/upi/orders/<payment_order_id>")
@require_api_user()
def get_upi_order_status(payment_order_id):
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        expire_pending_payment_orders(db)
        order = db.execute(
            "SELECT * FROM payment_orders WHERE id = ?",
            (payment_order_id,),
        ).fetchone()
        if order is None:
            return json_error("Payment order not found.", 404)
        if order["user_id"] != current_user()["id"]:
            return json_error("This payment order does not belong to your account.", 403)
        result = {
            "id": order["id"],
            "status": order["status"],
            "expires_at": order["expires_at"],
        }
        if order["status"] == "paid" and order["sale_id"]:
            sale = db.execute(
                """SELECT id, customer, total, created_at
                   FROM sales WHERE id = ?""",
                (order["sale_id"],),
            ).fetchone()
            sale_items = db.execute(
                """SELECT item_name AS name, price, quantity
                   FROM sale_items WHERE sale_id = ? ORDER BY id""",
                (order["sale_id"],),
            ).fetchall()
            result["sale"] = {**dict(sale), "items": [dict(item) for item in sale_items]}
        return jsonify(order=result)


@app.post("/api/payments/upi/orders/<payment_order_id>/cancel")
@require_api_user()
def cancel_upi_order(payment_order_id):
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        expire_pending_payment_orders(db)
        order = db.execute(
            "SELECT * FROM payment_orders WHERE id = ?",
            (payment_order_id,),
        ).fetchone()
        if order is None:
            return json_error("Payment order not found.", 404)
        if order["user_id"] != current_user()["id"]:
            return json_error("This payment order does not belong to your account.", 403)
        if order["status"] != "pending":
            return json_error(f"This payment order is already {order['status']}.", 409)
        release_payment_order_inventory(db, payment_order_id)
        db.execute(
            """UPDATE payment_orders SET status = 'cancelled'
               WHERE id = ? AND status = 'pending'""",
            (payment_order_id,),
        )
    return jsonify(status="cancelled")


@app.get("/api/admin/dashboard")
@require_api_user(admin=True)
def dashboard_data():
    today = date.today()
    month_prefix = today.strftime("%Y-%m")
    year_prefix = today.strftime("%Y")
    with database() as db:
        month = db.execute(
            """SELECT COUNT(*) AS orders, COALESCE(SUM(total), 0) AS revenue
               FROM sales WHERE substr(created_at, 1, 7) = ?""",
            (month_prefix,),
        ).fetchone()
        year_sales = db.execute(
            """SELECT
                   (SELECT COALESCE(SUM(total), 0) FROM sales
                    WHERE substr(created_at, 1, 4) = ?) AS revenue,
                   (SELECT COALESCE(SUM(si.quantity * si.cost), 0)
                    FROM sale_items si JOIN sales s ON s.id = si.sale_id
                    WHERE substr(s.created_at, 1, 4) = ?) AS cogs""",
            (year_prefix, year_prefix),
        ).fetchone()
        year_expenses = db.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM expenses WHERE substr(expense_date, 1, 4) = ?",
            (year_prefix,),
        ).fetchone()[0]
        month_expenses = db.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM expenses WHERE substr(expense_date, 1, 7) = ?",
            (month_prefix,),
        ).fetchone()[0]
        monthly = db.execute(
            """SELECT substr(s.created_at, 1, 7) AS month,
                      SUM(s.total) AS revenue,
                      SUM(si.quantity * si.cost) AS cogs
               FROM sales s LEFT JOIN sale_items si ON si.sale_id = s.id
               WHERE substr(s.created_at, 1, 4) = ?
               GROUP BY s.id""",
            (year_prefix,),
        ).fetchall()
        expenses_by_month = db.execute(
            """SELECT substr(expense_date, 1, 7) AS month, SUM(amount) AS total
               FROM expenses WHERE substr(expense_date, 1, 4) = ?
               GROUP BY substr(expense_date, 1, 7)""",
            (year_prefix,),
        ).fetchall()
        categories = db.execute(
            """SELECT si.item_name AS name, SUM(si.quantity * si.price) AS revenue
               FROM sale_items si JOIN sales s ON s.id = si.sale_id
               WHERE substr(s.created_at, 1, 4) = ?
               GROUP BY si.item_name ORDER BY revenue DESC LIMIT 6""",
            (year_prefix,),
        ).fetchall()
    revenue_by_month = {f"{year_prefix}-{month:02d}": 0.0 for month in range(1, 13)}
    cogs_by_month = revenue_by_month.copy()
    expenses_monthly = revenue_by_month.copy()
    for row in monthly:
        revenue_by_month[row["month"]] = revenue_by_month.get(row["month"], 0) + row["revenue"]
        cogs_by_month[row["month"]] = cogs_by_month.get(row["month"], 0) + (row["cogs"] or 0)
    for row in expenses_by_month:
        expenses_monthly[row["month"]] = row["total"]
    revenue = year_sales["revenue"]
    gross_profit = revenue - year_sales["cogs"]
    net_profit = gross_profit - year_expenses
    return jsonify(
        period={"month": today.strftime("%B %Y"), "year": year_prefix},
        metrics={
            "monthly_orders": month["orders"],
            "monthly_revenue": round(month["revenue"], 2),
            "monthly_expenses": round(month_expenses, 2),
            "year_revenue": round(revenue, 2),
            "year_cogs": round(year_sales["cogs"], 2),
            "year_gross_profit": round(gross_profit, 2),
            "year_expenses": round(year_expenses, 2),
            "year_net_profit": round(net_profit, 2),
        },
        charts={
            "labels": [date(today.year, month, 1).strftime("%b") for month in range(1, 13)],
            "revenue": [round(revenue_by_month[f"{year_prefix}-{month:02d}"], 2) for month in range(1, 13)],
            "gross_profit": [
                round(
                    revenue_by_month[f"{year_prefix}-{month:02d}"]
                    - cogs_by_month[f"{year_prefix}-{month:02d}"],
                    2,
                )
                for month in range(1, 13)
            ],
            "expenses": [round(expenses_monthly[f"{year_prefix}-{month:02d}"], 2) for month in range(1, 13)],
            "products": [dict(row) for row in categories],
        },
    )


@app.get("/api/admin/products")
@require_api_user(admin=True)
def admin_products():
    with database() as db:
        rows = db.execute("SELECT * FROM products ORDER BY active DESC, name").fetchall()
    return jsonify(items=[dict(row) for row in rows])


@app.post("/api/admin/products")
@require_api_user(admin=True)
def create_product():
    return save_product()


@app.put("/api/admin/products/<int:product_id>")
@require_api_user(admin=True)
def update_product(product_id):
    return save_product(product_id)


def save_product(product_id=None):
    payload = request.form if request.form else (request.get_json(silent=True) or {})
    name = str(payload.get("name", "")).strip()
    category = str(payload.get("category", "Cafe")).strip()
    description = str(payload.get("description", "")).strip()
    if not name or len(name) > 100:
        return json_error("Item name is required and must be 100 characters or fewer.")
    if not category or len(category) > 60:
        return json_error("Enter a category of 1–60 characters.")
    try:
        price = parse_positive_number(payload.get("price"), "Price", allow_zero=True)
        cost = parse_positive_number(payload.get("cost", 0), "Unit cost", allow_zero=True)
        stock = parse_stock(payload.get("stock"))
        new_image = save_product_image(request.files.get("image"))
    except ValueError as error:
        return json_error(str(error))

    with database() as db:
        existing = db.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone() if product_id else None
        if product_id and existing is None:
            return json_error("Menu item not found.", 404)
        image = new_image or (existing["image"] if existing else "")
        if product_id:
            db.execute(
                """UPDATE products SET name = ?, category = ?, description = ?,
                   price = ?, cost = ?, stock = ?, image = ? WHERE id = ?""",
                (name, category, description, price, cost, stock, image, product_id),
            )
        else:
            cursor = db.execute(
                """INSERT INTO products
                   (name, category, description, price, cost, stock, image, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    name,
                    category,
                    description,
                    price,
                    cost,
                    stock,
                    image,
                    datetime.now().astimezone().isoformat(timespec="seconds"),
                ),
            )
            product_id = cursor.lastrowid
        item = db.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    if new_image and existing and existing["image"] != new_image:
        remove_uploaded_image(existing["image"])
    return jsonify(item=dict(item))


@app.delete("/api/admin/products/<int:product_id>")
@require_api_user(admin=True)
def archive_product(product_id):
    with database() as db:
        cursor = db.execute("UPDATE products SET active = 0 WHERE id = ?", (product_id,))
        if cursor.rowcount == 0:
            return json_error("Menu item not found.", 404)
    return jsonify(ok=True)


@app.post("/api/admin/products/<int:product_id>/restore")
@require_api_user(admin=True)
def restore_product(product_id):
    with database() as db:
        cursor = db.execute("UPDATE products SET active = 1 WHERE id = ?", (product_id,))
        if cursor.rowcount == 0:
            return json_error("Menu item not found.", 404)
    return jsonify(ok=True)


@app.post("/api/admin/products/<int:product_id>/remove")
@require_api_user(admin=True)
def remove_product(product_id):
    with database() as db:
        product = db.execute(
            "SELECT image FROM products WHERE id = ?",
            (product_id,),
        ).fetchone()
        if product is None:
            return json_error("Menu item not found.", 404)
        pending_order = db.execute(
            """SELECT 1 FROM payment_order_items poi
               JOIN payment_orders po ON po.id = poi.payment_order_id
               WHERE poi.product_id = ? AND po.status IN ('pending', 'expired')
               LIMIT 1""",
            (product_id,),
        ).fetchone()
        if pending_order:
            return json_error(
                "This item is part of an open or expired UPI order. Resolve that payment before removing it.",
                409,
            )
        db.execute("DELETE FROM products WHERE id = ?", (product_id,))
    remove_uploaded_image(product["image"])
    return jsonify(ok=True)


@app.get("/api/admin/sales")
@require_api_user(admin=True)
def admin_sales():
    with database() as db:
        sales = db.execute(
            """SELECT s.id, s.customer, s.total, s.created_at, u.username,
                      COALESCE(SUM(si.quantity), 0) AS item_count
               FROM sales s LEFT JOIN users u ON u.id = s.user_id
               LEFT JOIN sale_items si ON si.sale_id = s.id
               GROUP BY s.id ORDER BY s.id DESC LIMIT 100"""
        ).fetchall()
    return jsonify(items=[dict(row) for row in sales])


@app.get("/api/admin/payments/pending")
@require_api_user(admin=True)
def admin_pending_payments():
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        expire_pending_payment_orders(db)
        orders = db.execute(
            """SELECT p.id, p.customer, p.amount_paise, p.created_at, p.expires_at,
                      p.status, u.email, u.username
               FROM payment_orders p JOIN users u ON u.id = p.user_id
               WHERE p.status IN ('pending', 'expired')
               ORDER BY p.created_at"""
        ).fetchall()
        result = []
        for order in orders:
            items = db.execute(
                """SELECT item_name, quantity FROM payment_order_items
                   WHERE payment_order_id = ? ORDER BY id""",
                (order["id"],),
            ).fetchall()
            result.append(
                {
                    **dict(order),
                    "amount": order["amount_paise"] / 100,
                    "items": [dict(item) for item in items],
                }
            )
    return jsonify(items=result)


@app.post("/api/admin/payments/<payment_order_id>/verify")
@require_api_user(admin=True)
def verify_upi_payment(payment_order_id):
    payload = request.get_json(silent=True) or {}
    transaction_ref = str(payload.get("transaction_ref", "")).strip().upper()
    if not re.fullmatch(r"[A-Za-z0-9._/-]{6,80}", transaction_ref):
        return json_error("Enter a valid UPI transaction reference (6–80 letters or digits).")

    now = datetime.now().astimezone().isoformat(timespec="seconds")
    try:
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            expire_pending_payment_orders(db)
            order = db.execute(
                "SELECT * FROM payment_orders WHERE id = ?",
                (payment_order_id,),
            ).fetchone()
            if order is None:
                return json_error("Payment order not found.", 404)
            if order["status"] not in {"pending", "expired"}:
                return json_error(f"This payment order is already {order['status']}.", 409)

            items = db.execute(
                """SELECT product_id, item_name, price, cost, quantity
                   FROM payment_order_items
                   WHERE payment_order_id = ? ORDER BY id""",
                (payment_order_id,),
            ).fetchall()
            was_expired = order["status"] == "expired"
            if was_expired:
                for item in items:
                    if item["product_id"] is None:
                        continue
                    product = db.execute(
                        "SELECT stock FROM products WHERE id = ?",
                        (item["product_id"],),
                    ).fetchone()
                    if product is None or product["stock"] < item["quantity"]:
                        return json_error(
                            "This QR order expired and its items are no longer in stock. "
                            "Refund the UPI transfer manually instead of recording a sale.",
                            409,
                        )
                for item in items:
                    if item["product_id"] is not None:
                        db.execute(
                            "UPDATE products SET stock = stock - ? WHERE id = ?",
                            (item["quantity"], item["product_id"]),
                        )
            total = order["amount_paise"] / 100
            cursor = db.execute(
                """INSERT INTO sales (user_id, customer, total, created_at)
                   VALUES (?, ?, ?, ?)""",
                (order["user_id"], order["customer"], total, now),
            )
            sale_id = cursor.lastrowid
            db.executemany(
                """INSERT INTO sale_items
                   (sale_id, product_id, item_name, price, cost, quantity)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                [
                    (
                        sale_id,
                        item["product_id"],
                        item["item_name"],
                        item["price"],
                        item["cost"],
                        item["quantity"],
                    )
                    for item in items
                ],
            )
            db.execute(
                """UPDATE payment_orders
                   SET status = 'paid', transaction_ref = ?, paid_at = ?, sale_id = ?
                   WHERE id = ? AND status IN ('pending', 'expired')""",
                (transaction_ref, now, sale_id, payment_order_id),
            )
            sale = {
                "id": sale_id,
                "customer": order["customer"],
                "total": total,
                "created_at": now,
                "items": [
                    {
                        "name": item["item_name"],
                        "price": item["price"],
                        "quantity": item["quantity"],
                    }
                    for item in items
                ],
            }
    except sqlite3.IntegrityError:
        return json_error("That UPI transaction reference has already been used.", 409)
    return jsonify(status="paid", sale=sale)


@app.post("/api/admin/payments/<payment_order_id>/close-expired")
@require_api_user(admin=True)
def close_expired_upi_order(payment_order_id):
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        expire_pending_payment_orders(db)
        cursor = db.execute(
            """UPDATE payment_orders SET status = 'cancelled'
               WHERE id = ? AND status = 'expired'""",
            (payment_order_id,),
        )
        if cursor.rowcount == 0:
            return json_error("Only an expired, unverified payment can be closed.", 409)
    return jsonify(status="cancelled")


@app.route("/api/admin/expenses", methods=["GET", "POST"])
@require_api_user(admin=True)
def admin_expenses():
    if request.method == "GET":
        with database() as db:
            rows = db.execute(
                "SELECT * FROM expenses ORDER BY expense_date DESC, id DESC LIMIT 100"
            ).fetchall()
        return jsonify(items=[dict(row) for row in rows])
    payload = request.get_json(silent=True) or {}
    category = str(payload.get("category", "")).strip()
    description = str(payload.get("description", "")).strip()
    try:
        amount = parse_positive_number(payload.get("amount"), "Expense amount")
        expense_date = date.fromisoformat(str(payload.get("expense_date", ""))).isoformat()
    except (ValueError, TypeError):
        return json_error("Enter a valid expense amount and date.")
    if not category or len(category) > 60:
        return json_error("Enter an expense category of 1–60 characters.")
    with database() as db:
        cursor = db.execute(
            """INSERT INTO expenses (category, description, amount, expense_date, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (
                category,
                description[:200],
                amount,
                expense_date,
                datetime.now().astimezone().isoformat(timespec="seconds"),
            ),
        )
        expense = db.execute("SELECT * FROM expenses WHERE id = ?", (cursor.lastrowid,)).fetchone()
    return jsonify(item=dict(expense)), 201


@app.delete("/api/admin/expenses/<int:expense_id>")
@require_api_user(admin=True)
def delete_expense(expense_id):
    with database() as db:
        cursor = db.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))
        if cursor.rowcount == 0:
            return json_error("Expense record not found.", 404)
    return jsonify(ok=True)


@app.get("/api/admin/users")
@require_api_user(admin=True)
def admin_users():
    with database() as db:
        email = request.args.get("email", "").strip().lower()
        if email:
            user = db.execute(
                """SELECT id, username, email, role, created_at
                   FROM users WHERE email = ? COLLATE NOCASE""",
                (email,),
            ).fetchone()
            if user is None:
                return json_error("No account found for that email address.", 404)
            orders = db.execute(
                """SELECT id, customer, total, created_at
                   FROM sales WHERE user_id = ? ORDER BY id DESC""",
                (user["id"],),
            ).fetchall()
            order_records = []
            for order in orders:
                items = db.execute(
                    """SELECT item_name, price, quantity
                       FROM sale_items WHERE sale_id = ? ORDER BY id""",
                    (order["id"],),
                ).fetchall()
                order_records.append({**dict(order), "items": [dict(item) for item in items]})
            return jsonify(
                user={
                    **dict(user),
                    "orders": len(order_records),
                    "spend": round(sum(order["total"] for order in orders), 2),
                },
                orders=order_records,
            )
        users = db.execute(
            """SELECT u.id, u.username, u.email, u.role, u.created_at,
                      COUNT(s.id) AS orders, COALESCE(SUM(s.total), 0) AS spend
               FROM users u LEFT JOIN sales s ON s.user_id = u.id
               GROUP BY u.id ORDER BY u.created_at DESC"""
        ).fetchall()
    return jsonify(items=[dict(row) for row in users])


def create_admin(email, password, username="Cafe Admin"):
    if len(password) < 12:
        raise ValueError("Admin password must contain at least 12 characters.")
    email = email.strip().lower()
    if "@" not in email or len(email) > 254:
        raise ValueError("Enter a valid admin email address.")
    with database() as db:
        db.execute(
            """INSERT INTO users (username, email, password_hash, role, created_at)
               VALUES (?, ?, ?, 'admin', ?)""",
            (
                username,
                email,
                generate_password_hash(password),
                datetime.now().astimezone().isoformat(timespec="seconds"),
            ),
        )


def main():
    parser = argparse.ArgumentParser(description="Run the cafe billing application.")
    commands = parser.add_mutually_exclusive_group()
    commands.add_argument("--create-admin", action="store_true", help="Create the first administrator account.")
    commands.add_argument("--set-upi-id", metavar="UPI_ID", help="Save or update the merchant UPI ID.")
    parser.add_argument("--merchant-name", help="Merchant name to show in UPI payment details.")
    args = parser.parse_args()
    if args.merchant_name and not args.set_upi_id:
        parser.error("--merchant-name can only be used with --set-upi-id.")
    initialize_database()
    if args.set_upi_id:
        try:
            save_upi_configuration(args.set_upi_id, args.merchant_name)
        except ValueError as error:
            raise SystemExit(f"Could not save UPI configuration: {error}") from error
        print("Merchant UPI configuration saved.")
        return
    if args.create_admin:
        email = input("Admin email: ").strip().lower()
        password = getpass("Admin password (12+ characters): ")
        confirm = getpass("Confirm password: ")
        if password != confirm:
            raise SystemExit("Passwords do not match.")
        try:
            create_admin(email, password)
        except (ValueError, sqlite3.IntegrityError) as error:
            raise SystemExit(f"Could not create admin: {error}") from error
        print(f"Administrator account created for {email}.")
        return
    app.run(
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "5000")),
        debug=os.environ.get("FLASK_DEBUG") == "1",
    )


if __name__ == "__main__":
    main()

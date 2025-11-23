from flask import (
    Flask, render_template, request,
    redirect, url_for, session, g, flash, send_from_directory
)
import sqlite3
from pathlib import Path
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
import requests
import os
from functools import wraps

# ------------------------
# Sozlamalar
# ------------------------
BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "avipublish.db"

app = Flask(
    __name__,
    static_folder="static",
    template_folder="templates"
)
app.config["SECRET_KEY"] = "bu_yerni_uzun_va_maxfiy_qiling"

# Yuklanadigan fayllar (kvitansiya va hokazo) uchun papka
UPLOAD_FOLDER = BASE_DIR / "uploads"
UPLOAD_FOLDER.mkdir(exist_ok=True)
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER

ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "pdf"}

# Telegram sozlamalari (o'zingizning bot token va chat_id ni yozing)
TELEGRAM_BOT_TOKEN = ""          # masalan: "123456789:ABCDEF..."
TELEGRAM_CHAT_ID = ""            # masalan: "-1001234567890" (gruppa) yoki "123456789" (user)


def allowed_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def send_telegram_message(text: str) -> None:
    """Yangi buyurtma / to'lov va hokazo haqida Telegramga xabar yuborish."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        # Sozlanmagan bo'lsa, shunchaki e'tiborsiz qoldiramiz
        print("Telegram sozlanmagan, xabar yuborilmadi:", text)
        return
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": text}, timeout=5)
    except Exception as e:
        print("Telegram error:", e)


# Buyurtma turlari va narxlari (tanga = so'm)
ORDER_TYPES = {
    "book": {"label": "Ilmiy kitob", "price": 3_000_000},
    "article": {"label": "Ilmiy maqola", "price": 100_000},
    "thesis": {"label": "Tezis", "price": 50_000},
    "presentation": {"label": "Taqdimot", "price": 50_000},
}

# ------------------------
# Ma'lumotlar bazasi
# ------------------------


def get_db():
    """Har bir so'rov uchun SQLite ulanishi."""
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(exception=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    """Tablitsalarni yaratish (yangi loyiha uchun)."""
    db = get_db()
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            is_admin INTEGER NOT NULL DEFAULT 0,
            balance INTEGER NOT NULL DEFAULT 0,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );

        -- Yangiliklar (postlar)
        CREATE TABLE IF NOT EXISTS posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            author_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            media_path TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (author_id) REFERENCES users(id)
        );

        -- Buyurtmalar
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            order_type TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            price INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'new', -- new / in_progress / completed / revision_requested / cancelled
            result_path TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(id)
        );

        -- To'lovlar (tanga to'ldirish so'rovlari)
        CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            receipt_path TEXT,
            status TEXT NOT NULL DEFAULT 'pending', -- pending / approved / rejected
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(id)
        );
        """
    )
    db.commit()

    # Default superadmin yaratib qo'yamiz (email/parolni keyin o'zgartirasiz)
    admin_email = "admin@avipublish.uz"
    admin_password = "admin123"  # bu parolni keyin almashtirish shart

    existing = db.execute(
        "SELECT id FROM users WHERE email = ?",
        (admin_email,),
    ).fetchone()

    if existing is None:
        db.execute(
            "INSERT INTO users (name, email, password_hash, is_admin, balance) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                "Super Admin",
                admin_email,
                generate_password_hash(admin_password),
                1,
                0,
            ),
        )
        db.commit()
        print("Superadmin yaratildi:")
        print(f"  Email: {admin_email}")
        print(f"  Parol: {admin_password}")


# Baza yo'q bo'lsa, yaratib olamiz
if not DB_PATH.exists():
    with app.app_context():
        init_db()


# ------------------------
# Foydalanuvchi sessiyasi
# ------------------------
@app.before_request
def load_logged_in_user():
    user_id = session.get("user_id")
    if user_id is None:
        g.user = None
    else:
        db = get_db()
        user = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        g.user = user


def login_required(view_func):
    """Oddiy login tekshiruvi dekoratori."""

    @wraps(view_func)
    def wrapped_view(**kwargs):
        if g.user is None:
            flash("Avval tizimga kiring.", "warning")
            return redirect(url_for("login"))
        return view_func(**kwargs)

    return wrapped_view


def admin_required(view_func):
    """Faqat superadmin uchun."""

    @wraps(view_func)
    def wrapped_view(**kwargs):
        if g.user is None or not g.user["is_admin"]:
            flash("Bu bo'lim faqat superadmin uchun.", "danger")
            return redirect(url_for("index"))
        return view_func(**kwargs)

    return wrapped_view


# ------------------------
# Bosh sahifa + auth
# ------------------------


@app.route("/")
def index():
    """Bosh sahifa – marketing qismi."""
    db = get_db()
    # Oxirgi 3 ta yangilikni ko'rsatish mumkin
    posts = db.execute(
        "SELECT p.title, p.content, p.created_at "
        "FROM posts p ORDER BY p.created_at DESC LIMIT 3"
    ).fetchall()
    return render_template("index.html", posts=posts)


@app.route("/register", methods=["GET", "POST"])
def register():
    """E-pochta orqali ro'yxatdan o'tish."""
    if g.user:
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm", "")

        error = None

        if not name or not email or not password or not confirm:
            error = "Barcha maydonlarni to'ldiring."
        elif len(password) < 6:
            error = "Parol kamida 6 ta belgidan iborat bo'lishi kerak."
        elif password != confirm:
            error = "Parollar mos kelmadi."

        if error is None:
            db = get_db()
            try:
                db.execute(
                    "INSERT INTO users (name, email, password_hash) VALUES (?, ?, ?)",
                    (name, email, generate_password_hash(password)),
                )
                db.commit()
            except sqlite3.IntegrityError:
                error = "Bu e-pochta bilan allaqachon ro'yxatdan o'tilgan."
            else:
                flash("Muvaffaqiyatli ro'yxatdan o'tdingiz! Endi tizimga kiring.", "success")
                return redirect(url_for("login"))

        flash(error, "danger")

    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    """E-pochta + parol bilan kirish."""
    if g.user:
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        db = get_db()
        user = db.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()

        error = None
        if user is None or not check_password_hash(user["password_hash"], password):
            error = "Email yoki parol noto'g'ri."

        if error is None:
            session.clear()
            session["user_id"] = user["id"]
            flash("Tizimga muvaffaqiyatli kirdingiz.", "success")
            return redirect(url_for("dashboard"))

        flash(error, "danger")

    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("Tizimdan chiqdingiz.", "info")
    return redirect(url_for("index"))


# ------------------------
# Shaxsiy akkaunt (foydalanuvchi)
# ------------------------


@app.route("/dashboard")
@login_required
def dashboard():
    """Akkaunt bosh ekrani: balans + yangiliklar."""
    db = get_db()
    posts = db.execute(
        "SELECT p.title, p.content, p.created_at "
        "FROM posts p ORDER BY p.created_at DESC LIMIT 5"
    ).fetchall()

    orders_count = db.execute(
        "SELECT COUNT(*) AS c FROM orders WHERE user_id = ?", (g.user["id"],)
    ).fetchone()["c"]

    return render_template(
        "dashboard.html",
        posts=posts,
        order_types=ORDER_TYPES,
        orders_count=orders_count,
    )


@app.route("/dashboard/orders", methods=["GET", "POST"])
@login_required
def dashboard_orders():
    """
    Buyurtmalar bo'limi:
    - GET: buyurtmalar ro'yxati + yangi buyurtma formasi
    - POST: yangi buyurtma yaratish
    """
    db = get_db()

    if request.method == "POST":
        order_type = request.form.get("order_type")
        title = request.form.get("title", "").strip()
        description = request.form.get("description", "").strip()

        if order_type not in ORDER_TYPES:
            flash("Buyurtma turi noto'g'ri tanlangan.", "danger")
            return redirect(url_for("dashboard_orders"))

        price = ORDER_TYPES[order_type]["price"]

        if not title or not description:
            flash("Sarlavha va izohni to'liq yozing.", "danger")
            return redirect(url_for("dashboard_orders"))

        # Balans tekshirish
        if g.user["balance"] < price:
            flash(
                f"Hisobingizda yetarli tanga yo'q. Kerakli summa: {price}, "
                f"hisobingiz: {g.user['balance']}. Avval to'lov bo'limida hisobni to'ldiring.",
                "warning",
            )
            return redirect(url_for("dashboard_payments"))

        # Tangani yechamiz va buyurtmani yozamiz
        db.execute(
            "UPDATE users SET balance = balance - ? WHERE id = ?",
            (price, g.user["id"]),
        )
        db.execute(
            "INSERT INTO orders (user_id, order_type, title, description, price) "
            "VALUES (?, ?, ?, ?, ?)",
            (g.user["id"], order_type, title, description, price),
        )
        db.commit()

        # Telegramga xabar
        msg = (
            "YANGI BUYURTMA 🚀\n"
            f"Foydalanuvchi: {g.user['name']} ({g.user['email']})\n"
            f"Turi: {ORDER_TYPES[order_type]['label']}\n"
            f"Sarlavha: {title}\n"
            f"Narx: {price} tanga\n"
            f"Izoh: {description}"
        )
        send_telegram_message(msg)

        flash("Buyurtma qabul qilindi. Ma'lumotlar Telegram botga ham yuborildi.", "success")
        return redirect(url_for("dashboard_orders"))

    # GET – foydalanuvchi buyurtmalari
    orders = db.execute(
        "SELECT * FROM orders WHERE user_id = ? ORDER BY created_at DESC",
        (g.user["id"],),
    ).fetchall()

    return render_template(
        "orders.html",
        orders=orders,
        order_types=ORDER_TYPES,
    )


@app.route("/dashboard/orders/<int:order_id>/revision", methods=["POST"])
@login_required
def request_revision(order_id):
    """Foydalanuvchi buyurtmasi yoqmasa, o'zgartirish (revision) so'rashi."""
    db = get_db()
    comment = request.form.get("comment", "").strip()

    order = db.execute(
        "SELECT * FROM orders WHERE id = ? AND user_id = ?",
        (order_id, g.user["id"]),
    ).fetchone()

    if order is None:
        flash("Buyurtma topilmadi.", "danger")
        return redirect(url_for("dashboard_orders"))

    db.execute(
        "UPDATE orders SET status = ? WHERE id = ?",
        ("revision_requested", order_id),
    )
    db.commit()

    msg = (
        "O'ZGARTIRISH SO'ROVI ✏️\n"
        f"Foydalanuvchi: {g.user['name']} ({g.user['email']})\n"
        f"Buyurtma ID: {order_id}\n"
        f"Sarlavha: {order['title']}\n"
        f"Izoh: {comment or 'Izoh berilmagan'}"
    )
    send_telegram_message(msg)

    flash("O'zgartirish so'rovi yuborildi.", "info")
    return redirect(url_for("dashboard_orders"))


@app.route("/dashboard/payments", methods=["GET", "POST"])
@login_required
def dashboard_payments():
    """
    To'lov bo'limi: tanga hisobini to'ldirish.
    - foydalanuvchi summa kiritadi, kvitansiya skrinshotini yuklaydi
    - superadmin tasdiqlagach, balansga tanga qo'shiladi
    """
    db = get_db()

    if request.method == "POST":
        amount_raw = request.form.get("amount", "").strip()
        receipt = request.files.get("receipt")

        try:
            amount = int(amount_raw)
        except ValueError:
            amount = 0

        if amount <= 0:
            flash("Summani to'g'ri kiriting (butun son).", "danger")
            return redirect(url_for("dashboard_payments"))

        if not receipt or receipt.filename == "":
            flash("To'lov kvitansiyasi skrinshotini yuklang.", "danger")
            return redirect(url_for("dashboard_payments"))

        if not allowed_file(receipt.filename):
            flash("Ruxsat etilgan fayl turlari: png, jpg, jpeg, pdf.", "danger")
            return redirect(url_for("dashboard_payments"))

        filename = secure_filename(receipt.filename)
        save_name = f"pay_{g.user['id']}_{filename}"
        save_path = UPLOAD_FOLDER / save_name
        receipt.save(save_path)

        db.execute(
            "INSERT INTO payments (user_id, amount, receipt_path) VALUES (?, ?, ?)",
            (g.user["id"], amount, save_name),
        )
        db.commit()

        msg = (
            "YANGI TO'LOV SO'ROVI 💳\n"
            f"Foydalanuvchi: {g.user['name']} ({g.user['email']})\n"
            f"Summa: {amount} tanga (1 so'm = 1 tanga)\n"
            "Admin paneldan tekshirib tasdiqlang."
        )
        send_telegram_message(msg)

        flash("To'lov so'rovi yuborildi. Superadmin tasdiqlagach, tanga hisobda ko'rinadi.", "success")
        return redirect(url_for("dashboard_payments"))

    # GET – foydalanuvchining to'lovlari
    payments = db.execute(
        "SELECT * FROM payments WHERE user_id = ? ORDER BY created_at DESC",
        (g.user["id"],),
    ).fetchall()

    return render_template("payments.html", payments=payments)


@app.route("/uploads/<path:filename>")
@login_required
def uploaded_file(filename):
    """Yuklangan fayllarni (kvitansiya va hokazo) ko'rish/ko'chirish."""
    return send_from_directory(app.config["UPLOAD_FOLDER"], filename)


@app.route("/dashboard/settings", methods=["GET", "POST"])
@login_required
def dashboard_settings():
    """Shaxsiy akkaunt sozlamalari (ism, parolni o'zgartirish)."""
    db = get_db()

    if request.method == "POST":
        action = request.form.get("action")

        if action == "profile":
            name = request.form.get("name", "").strip()
            if not name:
                flash("Ism bo'sh bo'lmasligi kerak.", "danger")
            else:
                db.execute("UPDATE users SET name = ? WHERE id = ?", (name, g.user["id"]))
                db.commit()
                flash("Profil ma'lumotlari yangilandi.", "success")
                return redirect(url_for("dashboard_settings"))

        elif action == "password":
            current = request.form.get("current_password", "")
            new = request.form.get("new_password", "")
            confirm = request.form.get("confirm_password", "")

            if not check_password_hash(g.user["password_hash"], current):
                flash("Joriy parol noto'g'ri.", "danger")
            elif len(new) < 6:
                flash("Yangi parol kamida 6 ta belgidan iborat bo'lishi kerak.", "danger")
            elif new != confirm:
                flash("Yangi parollar mos kelmadi.", "danger")
            else:
                db.execute(
                    "UPDATE users SET password_hash = ? WHERE id = ?",
                    (generate_password_hash(new), g.user["id"]),
                )
                db.commit()
                flash("Parol muvaffaqiyatli o'zgartirildi.", "success")
                return redirect(url_for("dashboard_settings"))

    return render_template("settings.html")


# ------------------------
# Superadmin paneli
# ------------------------


@app.route("/admin")
@admin_required
def admin_dashboard():
    db = get_db()

    users_count = db.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
    orders_count = db.execute("SELECT COUNT(*) AS c FROM orders").fetchone()["c"]
    payments_pending = db.execute(
        "SELECT COUNT(*) AS c FROM payments WHERE status = 'pending'"
    ).fetchone()["c"]

    recent_orders = db.execute(
        "SELECT o.id, o.title, o.status, o.created_at, u.name AS user_name "
        "FROM orders o JOIN users u ON u.id = o.user_id "
        "ORDER BY o.created_at DESC LIMIT 5"
    ).fetchall()

    return render_template(
        "admin.html",
        users_count=users_count,
        orders_count=orders_count,
        payments_pending=payments_pending,
        recent_orders=recent_orders,
        order_types=ORDER_TYPES,
    )


@app.route("/admin/posts", methods=["GET", "POST"])
@admin_required
def admin_posts():
    db = get_db()

    if request.method == "POST":
        title = request.form.get("title", "").strip()
        content = request.form.get("content", "").strip()

        if not title or not content:
            flash("Sarlavha va matn bo'sh bo'lmasligi kerak.", "danger")
            return redirect(url_for("admin_posts"))

        db.execute(
            "INSERT INTO posts (author_id, title, content) VALUES (?, ?, ?)",
            (g.user["id"], title, content),
        )
        db.commit()
        flash("Yangilik qo'shildi.", "success")
        return redirect(url_for("admin_posts"))

    posts = db.execute(
        "SELECT p.id, p.title, p.created_at, u.name AS author_name "
        "FROM posts p JOIN users u ON u.id = p.author_id "
        "ORDER BY p.created_at DESC"
    ).fetchall()

    return render_template("admin_posts.html", posts=posts)


@app.route("/admin/posts/<int:post_id>/delete", methods=["POST"])
@admin_required
def admin_delete_post(post_id):
    db = get_db()
    db.execute("DELETE FROM posts WHERE id = ?", (post_id,))
    db.commit()
    flash("Post o'chirildi.", "info")
    return redirect(url_for("admin_posts"))


@app.route("/admin/orders", methods=["GET", "POST"])
@admin_required
def admin_orders():
    db = get_db()

    if request.method == "POST":
        order_id = request.form.get("order_id")
        new_status = request.form.get("status")
        result_text = request.form.get("result_text", "").strip()

        if not order_id:
            flash("Buyurtma ID topilmadi.", "danger")
            return redirect(url_for("admin_orders"))

        db.execute(
            "UPDATE orders SET status = ?, result_path = ? WHERE id = ?",
            (new_status, result_text or None, order_id),
        )
        db.commit()

        # Mijozga jo'natilganini Telegramga yozish mumkin
        order = db.execute(
            "SELECT o.title, u.email, u.name FROM orders o "
            "JOIN users u ON u.id = o.user_id WHERE o.id = ?",
            (order_id,),
        ).fetchone()

        if order:
            msg = (
                "BUYURTMA HOLATI YANGILANDI 📌\n"
                f"Foydalanuvchi: {order['name']} ({order['email']})\n"
                f"Sarlavha: {order['title']}\n"
                f"Yangi status: {new_status}\n"
                f"Natija/link: {result_text or '-'}"
            )
            send_telegram_message(msg)

        flash("Buyurtma yangilandi.", "success")
        return redirect(url_for("admin_orders"))

    orders = db.execute(
        "SELECT o.*, u.name AS user_name, u.email AS user_email "
        "FROM orders o JOIN users u ON u.id = o.user_id "
        "ORDER BY o.created_at DESC"
    ).fetchall()

    return render_template("admin_orders.html", orders=orders, order_types=ORDER_TYPES)


@app.route("/admin/payments", methods=["GET", "POST"])
@admin_required
def admin_payments():
    db = get_db()

    if request.method == "POST":
        payment_id = request.form.get("payment_id")
        action = request.form.get("action")  # approve / reject

        payment = db.execute(
            "SELECT * FROM payments WHERE id = ?", (payment_id,)
        ).fetchone()
        if payment is None:
            flash("To'lov topilmadi.", "danger")
            return redirect(url_for("admin_payments"))

        user = db.execute(
            "SELECT * FROM users WHERE id = ?", (payment["user_id"],)
        ).fetchone()

        if action == "approve":
            # Balansga tanga qo'shamiz
            db.execute(
                "UPDATE users SET balance = balance + ? WHERE id = ?",
                (payment["amount"], payment["user_id"]),
            )
            db.execute(
                "UPDATE payments SET status = 'approved' WHERE id = ?",
                (payment_id,),
            )
            db.commit()
            flash("To'lov tasdiqlandi va balansga tanga qo'shildi.", "success")

            msg = (
                "TO'LOV TASDIQLANDI ✅\n"
                f"Foydalanuvchi: {user['name']} ({user['email']})\n"
                f"Summa: {payment['amount']} tanga\n"
                "Balans yangilandi."
            )
            send_telegram_message(msg)

        elif action == "reject":
            db.execute(
                "UPDATE payments SET status = 'rejected' WHERE id = ?",
                (payment_id,),
            )
            db.commit()
            flash("To'lov rad etildi.", "info")

            msg = (
                "TO'LOV RAD ETILDI ⛔\n"
                f"Foydalanuvchi: {user['name']} ({user['email']})\n"
                f"Summa: {payment['amount']} tanga"
            )
            send_telegram_message(msg)

        return redirect(url_for("admin_payments"))

    payments = db.execute(
        "SELECT p.*, u.name AS user_name, u.email AS user_email "
        "FROM payments p JOIN users u ON u.id = p.user_id "
        "ORDER BY p.created_at DESC"
    ).fetchall()

    return render_template("admin_payments.html", payments=payments)


if __name__ == "__main__":
    # Lokal test uchun:
    # python app.py
    app.run(debug=True)

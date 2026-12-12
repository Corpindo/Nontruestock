import os
import io
import re
import json
import time
import random
import string
import zipfile
from datetime import datetime, date
from functools import wraps
from werkzeug.utils import secure_filename
from flask import Flask, request, session, redirect, url_for, flash, render_template_string, jsonify, send_file
import psycopg2
from psycopg2.extras import RealDictCursor

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "nontruestock-secret-key-2026")

DATABASE_URL = os.environ.get("DATABASE_URL", "")
ADMIN_PIN = os.environ.get("ADMIN_PIN", "123456")
ADMIN_KEY = os.environ.get("ADMIN_KEY", "nontrue-admin-key")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
CODE_CHARS = string.ascii_uppercase + string.digits
_RATE_LIMIT_STORE = {}


def get_client_ip():
    fwd = request.headers.get("X-Forwarded-For", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.remote_addr or "127.0.0.1"


def is_rate_limited(key, limit=10, window_sec=60):
    now = time.time()
    bucket = [t for t in _RATE_LIMIT_STORE.get(key, []) if now - t < window_sec]
    if len(bucket) >= limit:
        _RATE_LIMIT_STORE[key] = bucket
        return True
    bucket.append(now)
    _RATE_LIMIT_STORE[key] = bucket
    return False


def get_db():
    dsn = DATABASE_URL
    if dsn.startswith("postgres://"):
        dsn = "postgresql://" + dsn[len("postgres://"):]
    return psycopg2.connect(dsn, cursor_factory=RealDictCursor)


def init_db():
    if not DATABASE_URL:
        return
    conn = get_db()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id SERIAL PRIMARY KEY,
            username VARCHAR(80) UNIQUE NOT NULL,
            password VARCHAR(120) NOT NULL,
            whatsapp VARCHAR(40) DEFAULT '',
            is_admin BOOLEAN DEFAULT FALSE,
            last_pw_change VARCHAR(30) DEFAULT '',
            created_at VARCHAR(30) DEFAULT ''
        );
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS variant_configs (
            slug VARCHAR(80) PRIMARY KEY,
            name VARCHAR(120) NOT NULL,
            badge VARCHAR(60) DEFAULT 'STOCK',
            price INTEGER NOT NULL DEFAULT 0,
            lines_text VARCHAR(120) DEFAULT '100 Data / File (.txt)',
            description TEXT DEFAULT '',
            sort_order INTEGER DEFAULT 0
        );
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS stock_files (
            id SERIAL PRIMARY KEY,
            variant VARCHAR(80) NOT NULL,
            filename VARCHAR(180) NOT NULL,
            content TEXT NOT NULL,
            status VARCHAR(30) DEFAULT 'AVAILABLE',
            reserved_invoice VARCHAR(60),
            created_at VARCHAR(30) DEFAULT ''
        );
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS orders (
            id SERIAL PRIMARY KEY,
            invoice VARCHAR(60) UNIQUE NOT NULL,
            user_id INTEGER NOT NULL,
            username VARCHAR(80) NOT NULL,
            whatsapp VARCHAR(40) DEFAULT '',
            variant VARCHAR(80) NOT NULL,
            qty INTEGER NOT NULL DEFAULT 1,
            base_total INTEGER NOT NULL DEFAULT 0,
            unique_code INTEGER NOT NULL DEFAULT 0,
            final_total INTEGER NOT NULL DEFAULT 0,
            status VARCHAR(30) DEFAULT 'PENDING',
            proof_file VARCHAR(180),
            proof_data BYTEA,
            proof_mime VARCHAR(60),
            delivery_txt VARCHAR(180),
            delivery_content TEXT,
            delivery_files_json TEXT,
            created_at VARCHAR(30) DEFAULT '',
            approved_at VARCHAR(30)
        );
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS order_notifications (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            invoice VARCHAR(60),
            variant_name VARCHAR(120),
            qty INTEGER DEFAULT 1,
            notif_type VARCHAR(40) DEFAULT 'APPROVED',
            message TEXT NOT NULL,
            created_at VARCHAR(30) DEFAULT ''
        );
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS cs_tickets (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            username VARCHAR(80) NOT NULL,
            invoice VARCHAR(60) NOT NULL,
            reason TEXT NOT NULL,
            admin_reply TEXT,
            status VARCHAR(30) DEFAULT 'OPEN',
            created_at VARCHAR(30) DEFAULT '',
            replied_at VARCHAR(30)
        );
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS refund_requests (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            username VARCHAR(80) NOT NULL,
            invoice VARCHAR(60) NOT NULL,
            amount INTEGER DEFAULT 0,
            payment_number VARCHAR(100),
            qris_file VARCHAR(180),
            qris_data BYTEA,
            qris_mime VARCHAR(60),
            reason TEXT NOT NULL,
            status VARCHAR(30) DEFAULT 'PENDING',
            created_at VARCHAR(30) DEFAULT '',
            reviewed_at VARCHAR(30)
        );
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS password_reset_requests (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            username VARCHAR(80) NOT NULL,
            whatsapp VARCHAR(40) DEFAULT '',
            temp_password VARCHAR(80),
            status VARCHAR(30) DEFAULT 'PENDING',
            created_at VARCHAR(30) DEFAULT '',
            processed_at VARCHAR(30)
        );
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS password_logs (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            username VARCHAR(80) NOT NULL,
            old_password VARCHAR(120),
            new_password VARCHAR(120),
            changed_at VARCHAR(30) DEFAULT ''
        );
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS bug_reports (
            id SERIAL PRIMARY KEY,
            reporter VARCHAR(80) NOT NULL,
            page_url VARCHAR(200) DEFAULT '',
            description TEXT NOT NULL,
            created_at VARCHAR(30) DEFAULT ''
        );
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS tutorial_sections (
            id SERIAL PRIMARY KEY,
            title VARCHAR(160) NOT NULL,
            content TEXT NOT NULL,
            drive_url TEXT NOT NULL,
            sort_order INTEGER DEFAULT 0,
            created_at VARCHAR(30) DEFAULT ''
        );
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS tutorial_emails (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            username VARCHAR(80) NOT NULL,
            email_address VARCHAR(160) NOT NULL,
            method_title VARCHAR(160) NOT NULL,
            created_at VARCHAR(30) DEFAULT ''
        );
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS web_views (
            id SERIAL PRIMARY KEY,
            path VARCHAR(160) NOT NULL,
            view_date VARCHAR(20) NOT NULL,
            created_at VARCHAR(30) DEFAULT ''
        );
    """)

    cur.execute("SELECT COUNT(*) AS cnt FROM variant_configs")
    if (cur.fetchone() or {}).get("cnt", 0) == 0:
        cur.execute("""
            INSERT INTO variant_configs (slug, name, badge, price, lines_text, description, sort_order)
            VALUES
            ('reguler', 'Ress Fresh Reguler', 'BEST SELLER', 5000, '100 Data / File (.txt)', 'Stok fresh anti-dupe siap pakai.', 0),
            ('premium', 'Ress Fresh VIP', 'HIGH QUALITY', 10000, '100 Data / File (.txt)', 'Kualitas pilihan dengan tingkat hit tinggi.', 1)
        """)

    cur.execute("SELECT COUNT(*) AS cnt FROM users WHERE is_admin = TRUE")
    if (cur.fetchone() or {}).get("cnt", 0) == 0:
        cur.execute(
            "INSERT INTO users (username, password, whatsapp, is_admin, created_at) VALUES (%s, %s, %s, TRUE, %s) ON CONFLICT (username) DO NOTHING",
            ("admin", os.environ.get("DEFAULT_ADMIN_PW", "admin123"), "08000000000", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        )

    conn.commit()
    cur.close()
    conn.close()


try:
    init_db()
except Exception:
    pass


def format_rp(val):
    try:
        n = int(val or 0)
    except (ValueError, TypeError):
        n = 0
    return "Rp " + f"{n:,}".replace(",", ".")


app.jinja_env.filters["rp"] = format_rp


def admin_unlocked():
    return bool(session.get("user_id") and session.get("is_admin") and session.get("admin_pin_ok"))


def slugify_variant_key(text):
    s = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")
    return s[:40] or f"var_{random.randint(100, 999)}"


def generate_psn_code(cur):
    while True:
        part1 = "".join(random.choices(CODE_CHARS, k=4))
        part2 = "".join(random.choices(CODE_CHARS, k=4))
        part3 = "".join(random.choices(CODE_CHARS, k=4))
        code = f"PSN-{part1}-{part2}-{part3}"
        cur.execute("SELECT 1 FROM orders WHERE invoice = %s", (code,))
        if not cur.fetchone():
            return code


def get_variants(cur):
    cur.execute("SELECT * FROM variant_configs ORDER BY sort_order ASC, slug ASC")
    rows = cur.fetchall()
    out = {}
    for r in rows:
        out[r["slug"]] = {
            "slug": r["slug"],
            "name": r["name"],
            "badge": r["badge"],
            "price": int(r["price"] or 0),
            "lines": r["lines_text"],
            "desc": r["description"],
        }
    return out


def get_stock_counts(cur, variants):
    cur.execute("SELECT variant, COUNT(*) AS cnt FROM stock_files WHERE status = 'AVAILABLE' GROUP BY variant")
    counts = {r["variant"]: int(r["cnt"]) for r in cur.fetchall()}
    return {k: counts.get(k, 0) for k in variants}


def parse_delivery_files(order):
    raw = order.get("delivery_files_json")
    if raw:
        try:
            arr = json.loads(raw)
            if isinstance(arr, list) and arr:
                return arr
        except Exception:
            pass
    content = order.get("delivery_content") or ""
    if content:
        return [{"index": 1, "filename": order.get("delivery_txt") or f"{order['invoice']}-1.txt", "content": content}]
    return []


def user_has_method_access(cur, user_id):
    if admin_unlocked():
        return True
    if not user_id:
        return False
    cur.execute(
        "SELECT COALESCE(SUM(qty), 0) AS total_qty FROM orders WHERE user_id = %s AND variant = 'reguler' AND status = 'APPROVED'",
        (user_id,)
    )
    row = cur.fetchone() or {}
    return int(row.get("total_qty") or 0) >= 2


def get_admin_snapshot(cur):
    variants = get_variants(cur)
    stocks = get_stock_counts(cur, variants)
    total_stock = sum(stocks.values())

    cur.execute("SELECT id, variant, filename, created_at FROM stock_files WHERE status = 'AVAILABLE' ORDER BY id DESC LIMIT 300")
    available_stock_files = [dict(r) for r in cur.fetchall()]

    cur.execute("""
        SELECT id, invoice, user_id, username, whatsapp, variant, qty, base_total, unique_code,
               final_total, status, proof_file, delivery_txt, created_at, approved_at
        FROM orders ORDER BY id DESC LIMIT 200
    """)
    orders = []
    for r in cur.fetchall():
        d = dict(r)
        d["final_total_rp"] = format_rp(d["final_total"])
        orders.append(d)

    cur.execute("SELECT id, username, password, whatsapp, is_admin, created_at FROM users ORDER BY id DESC LIMIT 200")
    users = [dict(r) for r in cur.fetchall()]

    cur.execute("SELECT id, user_id, username, old_password, new_password, changed_at FROM password_logs ORDER BY id DESC LIMIT 150")
    pw_logs = [dict(r) for r in cur.fetchall()]

    cur.execute("SELECT id, user_id, username, whatsapp, temp_password, status, created_at, processed_at FROM password_reset_requests ORDER BY id DESC LIMIT 150")
    reset_requests = [dict(r) for r in cur.fetchall()]

    cur.execute("SELECT id, reporter, page_url, description, created_at FROM bug_reports ORDER BY id DESC LIMIT 150")
    bugs = [dict(r) for r in cur.fetchall()]

    cur.execute("SELECT id, user_id, username, invoice, amount, payment_number, qris_file, reason, status, created_at, reviewed_at FROM refund_requests ORDER BY id DESC LIMIT 150")
    refunds = []
    for r in cur.fetchall():
        d = dict(r)
        d["amount_rp"] = format_rp(d["amount"])
        refunds.append(d)

    cur.execute("SELECT id, user_id, username, invoice, reason, admin_reply, status, created_at, replied_at FROM cs_tickets ORDER BY id DESC LIMIT 150")
    cs_tickets = [dict(r) for r in cur.fetchall()]

    cur.execute("SELECT id, user_id, username, email_address, method_title, created_at FROM tutorial_emails ORDER BY id DESC LIMIT 150")
    tutorial_emails = [dict(r) for r in cur.fetchall()]

    cur.execute("SELECT COUNT(*) AS cnt FROM users")
    total_users = int((cur.fetchone() or {}).get("cnt") or 0)

    cur.execute("SELECT COUNT(*) AS cnt FROM orders")
    total_orders = int((cur.fetchone() or {}).get("cnt") or 0)

    cur.execute("SELECT COALESCE(SUM(final_total), 0) AS total FROM orders WHERE status = 'APPROVED'")
    total_revenue = int((cur.fetchone() or {}).get("total") or 0)

    cur.execute("SELECT COUNT(*) AS cnt FROM web_views")
    total_web_views = int((cur.fetchone() or {}).get("cnt") or 0)

    today_str = date.today().strftime("%Y-%m-%d")
    cur.execute("SELECT COUNT(*) AS cnt FROM web_views WHERE view_date = %s", (today_str,))
    today_web_views = int((cur.fetchone() or {}).get("cnt") or 0)

    cur.execute("SELECT path, COUNT(*) AS views FROM web_views GROUP BY path ORDER BY views DESC LIMIT 50")
    web_views_by_path = [dict(r) for r in cur.fetchall()]

    return {
        "variants": variants,
        "stocks": stocks,
        "total_stock": total_stock,
        "available_stock_files": available_stock_files,
        "orders": orders,
        "users": users,
        "pw_logs": pw_logs,
        "reset_requests": reset_requests,
        "bugs": bugs,
        "refunds": refunds,
        "cs_tickets": cs_tickets,
        "tutorial_emails": tutorial_emails,
        "total_users": total_users,
        "total_orders": total_orders,
        "total_revenue": total_revenue,
        "total_revenue_rp": format_rp(total_revenue),
        "total_web_views": total_web_views,
        "today_web_views": today_web_views,
        "web_views_by_path": web_views_by_path,
    }


@app.before_request
def track_web_views():
    if request.method != "GET":
        return
    p = request.path or "/"
    if p.startswith("/static") or p.startswith("/api/") or p.startswith("/proof/") or p.startswith("/refund-qris/"):
        return
    if not DATABASE_URL:
        return
    try:
        conn = get_db()
        cur = conn.cursor()
        now = datetime.now()
        cur.execute(
            "INSERT INTO web_views (path, view_date, created_at) VALUES (%s, %s, %s)",
            (p[:150], now.strftime("%Y-%m-%d"), now.strftime("%Y-%m-%d %H:%M:%S"))
        )
        conn.commit()
        cur.close()
        conn.close()
    except Exception:
        pass


BASE_LAYOUT = """<!DOCTYPE html>
<html lang="id">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>NONTRUESTOCK — Auto Stock Store</title>
    <style>
        :root {
            --bg-main: #060b19;
            --bg-card: rgba(13, 22, 44, 0.92);
            --blue-soft: rgba(18, 32, 62, 0.85);
            --navy: #f8fafc;
            --text-main: #e2e8f0;
            --text-muted: #94a3b8;
            --cyan: #38bdf8;
            --green: #10b981;
            --danger: #ef4444;
        }
        * { box-sizing: border-box; margin: 0; padding: 0; font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif; }
        body {
            background: radial-gradient(circle at top right, #0f2147 0%, #060b19 55%, #040711 100%);
            color: var(--text-main);
            min-height: 100vh;
            display: flex;
            flex-direction: column;
        }
        a { color: inherit; }
        .navbar {
            background: rgba(8, 14, 30, 0.94);
            backdrop-filter: blur(12px);
            border-bottom: 1px solid rgba(125, 211, 252, 0.18);
            padding: 12px 20px;
            position: sticky;
            top: 0;
            z-index: 50;
        }
        .nav-inner {
            max-width: 1260px;
            margin: 0 auto;
            display: flex;
            justify-content: space-between;
            align-items: center;
            gap: 12px;
            flex-wrap: wrap;
        }
        .brand {
            font-weight: 900;
            font-size: 1.15rem;
            letter-spacing: 0.05em;
            color: #38bdf8;
            text-decoration: none;
        }
        .nav-links {
            display: flex;
            align-items: center;
            gap: 8px;
            flex-wrap: wrap;
        }
        .nav-link {
            text-decoration: none;
            font-size: 0.83rem;
            font-weight: 600;
            color: #cbd5e1;
            padding: 6px 11px;
            border-radius: 9px;
            border: 1px solid transparent;
            transition: 0.15s;
        }
        .nav-link:hover {
            background: rgba(56, 189, 248, 0.12);
            color: #ffffff;
        }
        .nav-link.admin-pill {
            background: rgba(16, 185, 129, 0.16);
            border-color: rgba(52, 211, 153, 0.4);
            color: #6ee7b7;
        }
        .container {
            max-width: 1260px;
            width: 100%;
            margin: 22px auto;
            padding: 0 18px;
            flex: 1;
        }
        .card {
            background: var(--bg-card);
            border: 1px solid rgba(125, 211, 252, 0.2);
            border-radius: 16px;
            padding: 20px;
            box-shadow: 0 12px 32px rgba(0, 0, 0, 0.35);
            margin-bottom: 18px;
        }
        .badge {
            display: inline-block;
            font-size: 0.72rem;
            font-weight: 800;
            padding: 4px 10px;
            border-radius: 999px;
            background: rgba(56, 189, 248, 0.16);
            color: #7dd3fc;
            border: 1px solid rgba(56, 189, 248, 0.32);
            margin-bottom: 8px;
        }
        .section-heading { font-weight: 800; color: #ffffff; margin-bottom: 4px; }
        .section-sub { font-size: 0.84rem; color: var(--text-muted); }
        .admin-green { color: #34d399; }
        .admin-green-soft { color: #6ee7b7; }
        .grid-4 {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
            gap: 14px;
            margin-bottom: 18px;
        }
        .grid-2 {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
            gap: 14px;
        }
        .stat-card {
            background: var(--bg-card);
            border: 1px solid rgba(125, 211, 252, 0.2);
            border-radius: 14px;
            padding: 15px 18px;
        }
        .stat-label { font-size: 0.78rem; font-weight: 700; color: var(--text-muted); text-transform: uppercase; }
        .stat-val { font-size: 1.35rem; font-weight: 800; color: #ffffff; margin-top: 4px; }
        .form-group { margin-bottom: 13px; }
        label { display: block; font-size: 0.82rem; font-weight: 700; color: #cbd5e1; margin-bottom: 5px; }
        input[type="text"], input[type="password"], input[type="number"], input[type="email"], input[type="file"], select, textarea {
            width: 100%;
            background: rgba(7, 13, 28, 0.9);
            border: 1px solid rgba(125, 211, 252, 0.26);
            color: #f8fafc;
            padding: 9px 12px;
            border-radius: 10px;
            font-size: 0.88rem;
            outline: none;
        }
        input:focus, select:focus, textarea:focus { border-color: #38bdf8; }
        .btn {
            display: inline-flex;
            align-items: center;
            gap: 6px;
            padding: 9px 15px;
            border-radius: 10px;
            font-size: 0.84rem;
            font-weight: 700;
            border: 1px solid transparent;
            cursor: pointer;
            text-decoration: none;
            transition: 0.15s;
        }
        .btn-primary { background: linear-gradient(135deg, #0284c7, #2563eb); color: #ffffff; }
        .btn-primary:hover { filter: brightness(1.1); }
        .btn-success, .admin-btn-key { background: linear-gradient(135deg, #059669, #10b981); color: #ffffff; }
        .btn-success:hover, .admin-btn-key:hover { filter: brightness(1.1); }
        .btn-danger { background: rgba(239, 68, 68, 0.18); border-color: rgba(239, 68, 68, 0.45); color: #fca5a5; }
        .btn-danger:hover { background: rgba(239, 68, 68, 0.3); color: #ffffff; }
        .btn-outline { background: rgba(56, 189, 248, 0.1); border-color: rgba(56, 189, 248, 0.32); color: #7dd3fc; }
        .btn-outline:hover { background: rgba(56, 189, 248, 0.2); color: #ffffff; }
        .table-wrap {
            width: 100%;
            overflow-x: auto;
            border: 1px solid rgba(125, 211, 252, 0.18);
            border-radius: 12px;
            background: rgba(7, 13, 28, 0.72);
        }
        table { width: 100%; border-collapse: collapse; font-size: 0.84rem; }
        th, td { padding: 10px 12px; text-align: left; border-bottom: 1px solid rgba(125, 211, 252, 0.12); vertical-align: middle; }
        th { background: rgba(15, 27, 54, 0.96); color: #7dd3fc; font-weight: 800; font-size: 0.77rem; text-transform: uppercase; }
        tr:hover td { background: rgba(56, 189, 248, 0.05); }
        .status-pill {
            display: inline-block;
            padding: 3px 9px;
            border-radius: 999px;
            font-size: 0.72rem;
            font-weight: 800;
        }
        .st-PENDING, .st-VERIFYING, .st-OPEN { background: rgba(245, 158, 11, 0.2); color: #fcd34d; border: 1px solid rgba(245, 158, 11, 0.4); }
        .st-APPROVED, .st-REPLIED { background: rgba(16, 185, 129, 0.2); color: #6ee7b7; border: 1px solid rgba(16, 185, 129, 0.4); }
        .st-REJECTED { background: rgba(239, 68, 68, 0.2); color: #fca5a5; border: 1px solid rgba(239, 68, 68, 0.4); }
        .pass-box {
            background: rgba(15, 23, 42, 0.9);
            border: 1px solid rgba(125, 211, 252, 0.22);
            padding: 2px 7px;
            border-radius: 6px;
            font-size: 0.78rem;
        }
        .flash-box {
            background: rgba(16, 185, 129, 0.16);
            border: 1px solid rgba(52, 211, 153, 0.4);
            color: #a7f3d0;
            padding: 11px 15px;
            border-radius: 12px;
            margin-bottom: 16px;
            font-size: 0.86rem;
            font-weight: 600;
        }
        .notif-wrap { position: relative; }
        .notif-btn {
            background: rgba(56, 189, 248, 0.14);
            border: 1px solid rgba(56, 189, 248, 0.35);
            color: #e0f2fe;
            padding: 6px 11px;
            border-radius: 10px;
            cursor: pointer;
            font-size: 0.82rem;
            font-weight: 700;
        }
        .notif-dropdown {
            display: none;
            position: absolute;
            right: 0;
            top: 40px;
            width: 320px;
            max-height: 360px;
            overflow-y: auto;
            background: #0b1328;
            border: 1px solid rgba(125, 211, 252, 0.28);
            border-radius: 14px;
            padding: 10px;
            z-index: 80;
            box-shadow: 0 16px 36px rgba(0, 0, 0, 0.55);
        }
        .notif-dropdown.open { display: block; }
        .notif-item {
            padding: 9px 10px;
            border-radius: 10px;
            background: rgba(18, 32, 62, 0.65);
            margin-bottom: 7px;
            font-size: 0.8rem;
            line-height: 1.4;
        }
        .qris-stage {
            position: relative;
            display: inline-block;
            border-radius: 12px;
            overflow: hidden;
            margin: 0 auto;
        }
        .qris-paid-overlay {
            position: absolute;
            inset: 0;
            background: rgba(6, 11, 25, 0.88);
            display: flex;
            flex-direction: column;
            align-items: center;
            justify-content: center;
            padding: 14px;
            text-align: center;
        }
        .qris-paid-badge {
            background: #10b981;
            color: #042f2e;
            font-weight: 900;
            font-size: 0.78rem;
            padding: 4px 10px;
            border-radius: 999px;
            margin-bottom: 8px;
        }
        .qris-paid-text { font-size: 0.76rem; color: #e2e8f0; line-height: 1.4; }
        .cara-bayar-box {
            margin-top: 12px;
            text-align: left;
            background: rgba(7, 13, 28, 0.75);
            border: 1px solid rgba(125, 211, 252, 0.2);
            border-radius: 11px;
            padding: 10px 12px;
        }
        .cara-bayar-title { font-size: 0.8rem; font-weight: 800; color: #7dd3fc; margin-bottom: 5px; }
        .cara-bayar-list { list-style: none; font-size: 0.77rem; color: #cbd5e1; line-height: 1.55; }
        .cara-bayar-note { font-size: 0.74rem; color: #fcd34d; margin-top: 7px; line-height: 1.4; }
        .upload-simple-box {
            background: var(--blue-soft);
            border: 1px solid rgba(125, 211, 252, 0.24);
            border-radius: 14px;
            padding: 14px;
        }
        .upload-simple-row { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; }
        .approved-notif-box {
            background: rgba(16, 185, 129, 0.14);
            border: 1px solid rgba(52, 211, 153, 0.42);
            border-radius: 14px;
            padding: 15px;
            margin-bottom: 18px;
        }
        .approved-notif-title { font-weight: 800; color: #6ee7b7; font-size: 0.98rem; margin-bottom: 4px; }
        .approved-notif-sub { font-size: 0.82rem; color: #d1fae5; margin-bottom: 10px; }
        .dl-file-chip {
            display: inline-flex;
            align-items: center;
            gap: 6px;
            padding: 6px 11px;
            border-radius: 9px;
            background: rgba(6, 78, 59, 0.75);
            border: 1px solid rgba(52, 211, 153, 0.5);
            color: #ecfdf5;
            text-decoration: none;
            font-size: 0.8rem;
            font-weight: 700;
        }
        .config-grid {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(290px, 1fr));
            gap: 16px;
        }
        .config-box {
            background: var(--blue-soft);
            border: 1px solid rgba(125, 211, 252, 0.22);
            border-radius: 14px;
            padding: 15px;
        }

        /* ADMIN LEFT SIDEBAR + SCROLLABLE TABLES */
        .admin-workspace {
            display: grid;
            grid-template-columns: 245px minmax(0, 1fr);
            gap: 18px;
            align-items: start;
            margin-bottom: 20px;
        }
        .admin-sidebar {
            background: linear-gradient(180deg, rgba(15, 23, 42, 0.96), rgba(9, 13, 28, 0.98));
            border: 1px solid rgba(125, 211, 252, 0.22);
            border-radius: 16px;
            padding: 14px 12px;
            position: sticky;
            top: 72px;
        }
        .admin-sidebar-head {
            padding: 4px 6px 12px;
            border-bottom: 1px solid rgba(125, 211, 252, 0.16);
            margin-bottom: 10px;
        }
        .admin-sidebar-title {
            font-size: 0.92rem;
            font-weight: 800;
            color: #ffffff;
            letter-spacing: 0.04em;
        }
        .admin-sidebar-sub {
            font-size: 0.74rem;
            color: var(--text-muted);
            margin-top: 2px;
        }
        .admin-menu-list {
            display: flex;
            flex-direction: column;
            gap: 5px;
            max-height: 62vh;
            overflow-y: auto;
            padding-right: 2px;
        }
        .admin-menu-btn {
            width: 100%;
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 8px;
            padding: 9px 11px;
            border-radius: 10px;
            border: 1px solid transparent;
            background: transparent;
            color: #cbd5e1;
            font-size: 0.82rem;
            font-weight: 600;
            text-align: left;
            cursor: pointer;
            transition: all 0.15s ease;
        }
        .admin-menu-btn:hover {
            background: rgba(56, 189, 248, 0.10);
            color: #ffffff;
        }
        .admin-menu-btn.active {
            background: linear-gradient(90deg, rgba(16, 185, 129, 0.22), rgba(56, 189, 248, 0.14));
            border-color: rgba(52, 211, 153, 0.45);
            color: #ffffff;
            font-weight: 700;
        }
        .admin-menu-count {
            font-size: 0.72rem;
            padding: 2px 7px;
            border-radius: 999px;
            background: rgba(148, 163, 184, 0.16);
            color: #e2e8f0;
        }
        .admin-sidebar-footer {
            margin-top: 12px;
            padding-top: 10px;
            border-top: 1px solid rgba(125, 211, 252, 0.16);
        }
        .admin-main-pane {
            display: flex;
            flex-direction: column;
            gap: 16px;
            min-width: 0;
        }
        .admin-section-panel { display: none; }
        .admin-section-panel.active { display: block; }
        .admin-panel-head {
            display: flex;
            justify-content: space-between;
            align-items: center;
            flex-wrap: wrap;
            gap: 8px;
            margin-bottom: 10px;
        }
        .admin-panel-title { font-size: 1.02rem; font-weight: 800; color: #ffffff; }
        .admin-panel-hint { font-size: 0.75rem; color: var(--text-muted); }
        .admin-scroll-table {
            max-height: 340px;
            overflow-y: auto;
            border-radius: 12px;
        }
        .admin-scroll-table thead th {
            position: sticky;
            top: 0;
            z-index: 2;
        }
        @media (max-width: 860px) {
            .admin-workspace { grid-template-columns: 1fr; }
            .admin-sidebar { position: static; }
            .admin-menu-list { max-height: none; }
        }
        @media print {
            .navbar, .no-print { display: none !important; }
            body { background: #ffffff; color: #000000; }
        }
    </style>
</head>
<body>
    <nav class="navbar">
        <div class="nav-inner">
            <a href="/" class="brand">NONTRUESTOCK</a>
            <div class="nav-links">
                <a href="/" class="nav-link">Stok</a>
                <a href="/tutorial-method" class="nav-link">Tutorial Method</a>
                {% if session.get('user_id') %}
                    <a href="/dashboard" class="nav-link">Pesanan Saya</a>
                    <a href="/cs-chat" class="nav-link">Kontak CS</a>
                    <a href="/refund" class="nav-link">Reffund</a>
                    <a href="/bug-report" class="nav-link">Bug Report</a>
                    <a href="/profile" class="nav-link">Profile</a>
                    {% if session.get('is_admin') %}
                        <a href="/admin" class="nav-link admin-pill">Admin Panel</a>
                    {% endif %}
                    <div class="notif-wrap">
                        <button type="button" class="notif-btn" id="notifToggleBtn">Notifikasi (<span id="notifBadgeCnt">0</span>)</button>
                        <div class="notif-dropdown" id="notifDropdown">
                            <div style="font-size:0.78rem; color:var(--text-muted); padding:8px; text-align:center;">Memuat notifikasi...</div>
                        </div>
                    </div>
                    <a href="/logout" class="nav-link" style="color:#fca5a5;">Logout</a>
                {% else %}
                    <a href="/bug-report" class="nav-link">Bug Report</a>
                    <a href="/login" class="nav-link">Login</a>
                    <a href="/register" class="btn btn-primary" style="padding:6px 12px; font-size:0.8rem;">Daftar</a>
                {% endif %}
            </div>
        </div>
    </nav>

    <div class="container">
        {% with messages = get_flashed_messages() %}
            {% if messages %}
                {% for m in messages %}
                    <div class="flash-box">{{ m }}</div>
                {% endfor %}
            {% endif %}
        {% endwith %}
        <div id="instantAlertWrap"></div>
        {{ content | safe }}
    </div>

    <script>
        window.pushInstantAlert = function(msg) {
            const wrap = document.getElementById('instantAlertWrap');
            if (!wrap) return;
            const el = document.createElement('div');
            el.className = 'flash-box';
            el.textContent = msg;
            wrap.prepend(el);
            setTimeout(() => { el.remove(); }, 5000);
        };

        (function() {
            const btn = document.getElementById('notifToggleBtn');
            const dd = document.getElementById('notifDropdown');
            const badge = document.getElementById('notifBadgeCnt');
            if (!btn || !dd) return;

            btn.addEventListener('click', function(e) {
                e.stopPropagation();
                dd.classList.toggle('open');
            });
            document.addEventListener('click', function() {
                dd.classList.remove('open');
            });
            dd.addEventListener('click', function(e) { e.stopPropagation(); });

            function esc(v) {
                const d = document.createElement('div');
                d.textContent = v == null ? '' : String(v);
                return d.innerHTML;
            }

            async function loadNotifs() {
                try {
                    const res = await fetch('/api/notifications', { cache: 'no-store' });
                    if (!res.ok) return;
                    const data = await res.json();
                    const list = data.notifications || [];
                    if (badge) badge.textContent = list.length;
                    if (!list.length) {
                        dd.innerHTML = '<div style="font-size:0.78rem; color:var(--text-muted); padding:10px; text-align:center;">Belum ada notifikasi.</div>';
                        return;
                    }
                    dd.innerHTML = list.map(n => {
                        const dl = n.download_url ? `<div style="margin-top:6px;"><a href="${esc(n.download_url)}" class="dl-file-chip" style="font-size:0.74rem; padding:4px 8px;">Download TXT</a></div>` : '';
                        return `<div class="notif-item"><div>${esc(n.message)}</div><small style="color:var(--text-muted);">${esc(n.created_at)}</small>${dl}</div>`;
                    }).join('');
                } catch (e) {}
            }
            loadNotifs();
            setInterval(loadNotifs, 15000);
        })();
    </script>
</body>
</html>"""


def render_page(inner_html, **ctx):
    rendered_inner = render_template_string(inner_html, **ctx)
    return render_template_string(BASE_LAYOUT, content=rendered_inner)


@app.route("/")
def index():
    conn = get_db()
    cur = conn.cursor()
    variants = get_variants(cur)
    stocks = get_stock_counts(cur, variants)
    cur.close()
    conn.close()

    html = """
    <div class="card" style="background: linear-gradient(135deg, rgba(14, 116, 144, 0.24), rgba(13, 22, 44, 0.95));">
        <span class="badge">AUTO STOCK • ANTI DUPE • GARANSI 100%</span>
        <h1 style="font-size:1.75rem; font-weight:900; color:#ffffff; margin-bottom:8px;">NONTRUESTOCK — Storefront Data Akun Roblox (.txt)</h1>
        <p style="font-size:0.9rem; color:#cbd5e1; max-width:740px; line-height:1.55;">
            Pilih paket varian di bawah, scan QRIS, dan kirim bukti pembayaran. Stok otomatis terkunci saat bukti dikirim dan langsung siap diunduh dalam format <b>.txt</b> setelah diverifikasi admin (SLA maks 1x24 jam atau refund penuh).
        </p>
    </div>

    <div style="display:grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap:18px; margin-bottom:20px;">
        {% for slug, v in variants.items() %}
        <div class="card" style="margin-bottom:0; display:flex; flex-direction:column; justify-content:space-between;">
            <div>
                <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:6px;">
                    <span class="badge" style="margin-bottom:0;">{{ v.badge }}</span>
                    <span style="font-size:0.8rem; font-weight:800; color:{% if stocks[slug] > 0 %}#34d399{% else %}#fca5a5{% endif %};">
                        Stok: {{ stocks[slug] }} File
                    </span>
                </div>
                <h3 style="font-size:1.22rem; font-weight:800; color:#ffffff; margin-bottom:4px;">{{ v.name }}</h3>
                <div style="font-size:0.82rem; color:#7dd3fc; font-weight:700; margin-bottom:8px;">{{ v.lines }}</div>
                <p style="font-size:0.84rem; color:var(--text-muted); line-height:1.45; margin-bottom:14px;">{{ v.desc }}</p>
            </div>
            <div>
                <div style="font-size:1.35rem; font-weight:900; color:#38bdf8; margin-bottom:12px;">{{ v.price | rp }} <small style="font-size:0.75rem; color:var(--text-muted); font-weight:600;">/ file</small></div>
                {% if stocks[slug] > 0 %}
                <form action="/checkout" method="POST" style="display:flex; gap:8px;">
                    <input type="hidden" name="variant" value="{{ slug }}">
                    <input type="number" name="qty" value="1" min="1" max="{{ stocks[slug] if stocks[slug] < 100 else 100 }}" style="width:85px;" required>
                    <button type="submit" class="btn btn-primary" style="flex:1; justify-content:center;">Beli Sekarang</button>
                </form>
                {% else %}
                <button type="button" class="btn btn-outline" disabled style="width:100%; justify-content:center; opacity:0.55; cursor:not-allowed;">Stok Habis</button>
                {% endif %}
            </div>
        </div>
        {% endfor %}
    </div>
    """
    return render_page(html, variants=variants, stocks=stocks)


@app.route("/register", methods=["GET", "POST"])
def register():
    ip = get_client_ip()
    if is_rate_limited(f"reg:{ip}", limit=8, window_sec=60):
        flash("Terlalu banyak percobaan daftar. Tunggu 1 menit.")
        return redirect(url_for("register"))

    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        whatsapp = (request.form.get("whatsapp") or "").strip()
        if len(username) < 3 or len(password) < 4:
            flash("Username minimal 3 karakter dan password minimal 4 karakter.")
            return redirect(url_for("register"))

        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM users WHERE username = %s", (username,))
        if cur.fetchone():
            cur.close()
            conn.close()
            flash("Username sudah digunakan.")
            return redirect(url_for("register"))

        cur.execute(
            "INSERT INTO users (username, password, whatsapp, is_admin, created_at) VALUES (%s, %s, %s, FALSE, %s)",
            (username, password, whatsapp, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        )
        conn.commit()
        cur.close()
        conn.close()
        flash("Pendaftaran berhasil! Silakan login.")
        return redirect(url_for("login"))

    html = """
    <div style="max-width:430px; margin:32px auto;" class="card">
        <h2 style="font-size:1.45rem; font-weight:800; margin-bottom:14px; color:var(--navy);">Daftar Akun NONTRUESTOCK</h2>
        <form method="POST">
            <div class="form-group"><label>Username</label><input type="text" name="username" required></div>
            <div class="form-group"><label>Nomor WhatsApp</label><input type="text" name="whatsapp" placeholder="08xxxxxxxxxx" required></div>
            <div class="form-group"><label>Password</label><input type="password" name="password" required></div>
            <button type="submit" class="btn btn-primary" style="width:100%; justify-content:center; padding:11px;">Buat Akun</button>
        </form>
        <p style="margin-top:12px; font-size:0.85rem; text-align:center; color:var(--text-muted);">Sudah punya akun? <a href="/login" style="color:#38bdf8; font-weight:700;">Login di sini</a></p>
    </div>
    """
    return render_page(html)


@app.route("/login", methods=["GET", "POST"])
def login():
    ip = get_client_ip()
    if is_rate_limited(f"login:{ip}", limit=10, window_sec=60):
        flash("Terlalu banyak percobaan login. Coba lagi 1 menit lagi.")
        return redirect(url_for("login"))

    if request.method == "POST":
        username = request.form["username"].strip()
        password = request.form["password"]
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT * FROM users WHERE username = %s", (username,))
        user = cur.fetchone()
        cur.close()
        conn.close()
        if user and user["password"] == password:
            session.clear()
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            session["whatsapp"] = user["whatsapp"]
            session["is_admin"] = bool(user["is_admin"])
            session["admin_pin_ok"] = False
            if user["is_admin"]:
                return redirect(url_for("admin_pin_verify"))
            flash(f"Selamat datang, {user['username']}!")
            return redirect(url_for("index"))
        flash("Username atau password salah.")

    html = """
    <div style="max-width:430px; margin:32px auto;" class="card">
        <h2 style="font-size:1.45rem; font-weight:800; margin-bottom:14px; color:var(--navy);">Login ke NONTRUESTOCK</h2>
        <form method="POST">
            <div class="form-group"><label>Username</label><input type="text" name="username" required></div>
            <div class="form-group"><label>Password</label><input type="password" name="password" required></div>
            <button type="submit" class="btn btn-primary" style="width:100%; justify-content:center; padding:11px;">Login</button>
        </form>
        <p style="margin-top:12px; font-size:0.83rem; text-align:center;"><a href="/reset-password" style="color:#7dd3fc; font-weight:700; text-decoration:none;">Lupa / Reset Password?</a></p>
        <p style="margin-top:10px; font-size:0.85rem; text-align:center; color:var(--text-muted);">Belum punya akun? <a href="/register" style="color:#38bdf8; font-weight:700;">Daftar sekarang</a></p>
    </div>
    """
    return render_page(html)


@app.route("/admin/pin", methods=["GET", "POST"])
def admin_pin_verify():
    if not session.get("user_id"):
        flash("Silakan login terlebih dahulu.")
        return redirect(url_for("login"))
    if not session.get("is_admin"):
        flash("Akun ini tidak memiliki akses admin.")
        return redirect(url_for("index"))
    if is_rate_limited(f"pin:{get_client_ip()}", limit=10, window_sec=120):
        flash("Terlalu banyak percobaan. Tunggu 2 menit.")
        return redirect(url_for("index"))

    if request.method == "POST":
        input_pin = (request.form.get("pin") or "").strip()
        input_key = (request.form.get("admin_key") or "").strip()
        if input_pin == ADMIN_PIN and input_key == ADMIN_KEY:
            session["admin_pin_ok"] = True
            flash("Verifikasi admin berhasil.")
            return redirect(url_for("admin_panel"))
        flash("PIN Admin atau Admin Key salah.")

    html = """
    <div style="max-width:420px; margin:40px auto;" class="card">
        <span class="badge">KEAMANAN ADMIN</span>
        <h2 style="font-size:1.4rem; font-weight:800; margin-bottom:14px; color:var(--navy);">Verifikasi Akses Admin</h2>
        <form method="POST">
            <div class="form-group"><label>Kode PIN Admin</label><input type="password" name="pin" autocomplete="one-time-code" required></div>
            <div class="form-group"><label>Admin Key</label><input type="password" name="admin_key" required></div>
            <button type="submit" class="btn btn-primary" style="width:100%; justify-content:center; padding:11px;">Buka Panel Admin</button>
        </form>
    </div>
    """
    return render_page(html)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


@app.route("/profile", methods=["GET", "POST"])
def profile():
    if not session.get("user_id"):
        return redirect(url_for("login"))

    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM users WHERE id = %s", (session["user_id"],))
    user = cur.fetchone()

    if request.method == "POST":
        old_pw = request.form.get("old_password") or ""
        new_pw = request.form.get("new_password") or ""
        if not user or user["password"] != old_pw:
            flash("Password lama tidak sesuai.")
        elif len(new_pw) < 4:
            flash("Password baru minimal 4 karakter.")
        else:
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            cur.execute("UPDATE users SET password = %s, last_pw_change = %s WHERE id = %s", (new_pw, now_str, user["id"]))
            cur.execute(
                "INSERT INTO password_logs (user_id, username, old_password, new_password, changed_at) VALUES (%s, %s, %s, %s, %s)",
                (user["id"], user["username"], old_pw, new_pw, now_str)
            )
            conn.commit()
            flash("Password berhasil diperbarui.")
            cur.close()
            conn.close()
            return redirect(url_for("profile"))

    cur.close()
    conn.close()
    html = """
    <div style="max-width:520px; margin:20px auto;" class="card">
        <h2 style="font-size:1.4rem; font-weight:800; margin-bottom:12px;">Profil Akun</h2>
        <div style="background:var(--blue-soft); padding:14px; border-radius:12px; margin-bottom:16px; font-size:0.88rem; line-height:1.7;">
            <div>Username: <b>{{ user.username }}</b></div>
            <div>WhatsApp: <b>{{ user.whatsapp or '-' }}</b></div>
            <div>Role: <b>{{ 'ADMIN' if user.is_admin else 'BUYER' }}</b></div>
        </div>
        <h3 style="font-size:1rem; font-weight:800; margin-bottom:10px;">Ganti Password</h3>
        <form method="POST">
            <div class="form-group"><label>Password Lama</label><input type="password" name="old_password" required></div>
            <div class="form-group"><label>Password Baru</label><input type="password" name="new_password" required></div>
            <button type="submit" class="btn btn-primary">Simpan Password Baru</button>
        </form>
    </div>
    """
    return render_page(html, user=user)


@app.route("/reset-password", methods=["GET", "POST"])
def reset_password_request():
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        whatsapp = (request.form.get("whatsapp") or "").strip()
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT id, username, whatsapp FROM users WHERE username = %s", (username,))
        u = cur.fetchone()
        if not u:
            cur.close()
            conn.close()
            flash("Username tidak ditemukan.")
            return redirect(url_for("reset_password_request"))
        cur.execute(
            "INSERT INTO password_reset_requests (user_id, username, whatsapp, status, created_at) VALUES (%s, %s, %s, 'PENDING', %s)",
            (u["id"], u["username"], whatsapp or u["whatsapp"], datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        )
        conn.commit()
        cur.close()
        conn.close()
        flash("Permintaan reset password terkirim. Tunggu konfirmasi admin.")
        return redirect(url_for("login"))

    html = """
    <div style="max-width:430px; margin:32px auto;" class="card">
        <h2 style="font-size:1.35rem; font-weight:800; margin-bottom:12px;">Ajukan Reset Password</h2>
        <form method="POST">
            <div class="form-group"><label>Username Akun</label><input type="text" name="username" required></div>
            <div class="form-group"><label>Nomor WhatsApp Terdaftar</label><input type="text" name="whatsapp" required></div>
            <button type="submit" class="btn btn-primary" style="width:100%; justify-content:center;">Kirim Permintaan</button>
        </form>
    </div>
    """
    return render_page(html)


@app.route("/cs-chat", methods=["GET", "POST"])
def cs_chat():
    if not session.get("user_id"):
        return redirect(url_for("login"))

    conn = get_db()
    cur = conn.cursor()
    if request.method == "POST":
        invoice = (request.form.get("invoice") or "").strip().upper()
        reason = (request.form.get("reason") or "").strip()
        if invoice and reason:
            cur.execute(
                "INSERT INTO cs_tickets (user_id, username, invoice, reason, status, created_at) VALUES (%s, %s, %s, %s, 'OPEN', %s)",
                (session["user_id"], session["username"], invoice, reason, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            )
            conn.commit()
            flash("Tiket CS berhasil dikirim.")
            cur.close()
            conn.close()
            return redirect(url_for("cs_chat"))

    cur.execute("SELECT * FROM cs_tickets WHERE user_id = %s ORDER BY id DESC", (session["user_id"],))
    tickets = cur.fetchall()
    cur.close()
    conn.close()

    html = """
    <div style="max-width:760px; margin:0 auto;">
        <div class="card">
            <h2 style="font-size:1.35rem; font-weight:800; margin-bottom:12px;">Kontak CS / Chat</h2>
            <form method="POST">
                <div class="form-group"><label>Kode Invoice</label><input type="text" name="invoice" placeholder="PSN-XXXX-XXXX-XXXX" required></div>
                <div class="form-group"><label>Kendala / Pesan</label><textarea name="reason" rows="3" required></textarea></div>
                <button type="submit" class="btn btn-primary">Kirim ke CS</button>
            </form>
        </div>
        <div class="table-wrap">
            <table>
                <thead><tr><th>Invoice</th><th>Pesan</th><th>Balasan Admin</th><th>Status</th></tr></thead>
                <tbody>
                    {% for t in tickets %}
                    <tr>
                        <td><b>{{ t.invoice }}</b><br><small style="color:var(--text-muted);">{{ t.created_at }}</small></td>
                        <td>{{ t.reason }}</td>
                        <td>{{ t.admin_reply or 'Menunggu balasan...' }}</td>
                        <td><span class="status-pill st-{{ t.status }}">{{ t.status }}</span></td>
                    </tr>
                    {% else %}
                    <tr><td colspan="4" style="text-align:center; padding:20px; color:var(--text-muted);">Belum ada riwayat chat CS.</td></tr>
                    {% endfor %}
                </tbody>
            </table>
        </div>
    </div>
    """
    return render_page(html, tickets=tickets)


@app.route("/refund", methods=["GET", "POST"])
def refund_page():
    if not session.get("user_id"):
        return redirect(url_for("login"))

    conn = get_db()
    cur = conn.cursor()
    if request.method == "POST":
        invoice = (request.form.get("invoice") or "").strip().upper()
        payment_number = (request.form.get("payment_number") or "").strip()
        reason = (request.form.get("reason") or "").strip()
        cur.execute("SELECT final_total FROM orders WHERE invoice = %s AND user_id = %s", (invoice, session["user_id"]))
        ord_row = cur.fetchone()
        amount = int(ord_row["final_total"]) if ord_row else 0

        qris_obj = request.files.get("qris_file")
        qris_name, qris_bytes, qris_mime = None, None, None
        if qris_obj and qris_obj.filename:
            ext = os.path.splitext(qris_obj.filename)[1].lower()
            if ext in IMAGE_EXTS:
                qris_name = secure_filename(f"rf_{invoice}{ext}")
                qris_bytes = qris_obj.read()
                qris_mime = qris_obj.mimetype or "image/png"

        cur.execute("""
            INSERT INTO refund_requests (user_id, username, invoice, amount, payment_number, qris_file, qris_data, qris_mime, reason, status, created_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'PENDING', %s)
        """, (session["user_id"], session["username"], invoice, amount, payment_number, qris_name,
              bytes(qris_bytes) if qris_bytes else None, qris_mime, reason, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        conn.commit()
        flash("Pengajuan reffund saldo dikirim.")
        cur.close()
        conn.close()
        return redirect(url_for("refund_page"))

    cur.execute("SELECT * FROM refund_requests WHERE user_id = %s ORDER BY id DESC", (session["user_id"],))
    my_refunds = cur.fetchall()
    cur.close()
    conn.close()

    html = """
    <div style="max-width:760px; margin:0 auto;">
        <div class="card">
            <h2 style="font-size:1.35rem; font-weight:800; margin-bottom:12px;">Ajukan Reffund Saldo</h2>
            <form method="POST" enctype="multipart/form-data">
                <div class="form-group"><label>Kode Invoice</label><input type="text" name="invoice" placeholder="PSN-XXXX-XXXX-XXXX" required></div>
                <div class="form-group"><label>Nomor E-Wallet / Rekening Tujuan</label><input type="text" name="payment_number" placeholder="DANA / OVO / GoPay / Bank" required></div>
                <div class="form-group"><label>Upload QRIS Tujuan (Opsional)</label><input type="file" name="qris_file" accept="image/*"></div>
                <div class="form-group"><label>Alasan Reffund</label><textarea name="reason" rows="3" required></textarea></div>
                <button type="submit" class="btn btn-primary">Kirim Pengajuan Reffund</button>
            </form>
        </div>
        <div class="table-wrap">
            <table>
                <thead><tr><th>Invoice</th><th>Nominal</th><th>Tujuan</th><th>Status</th></tr></thead>
                <tbody>
                    {% for r in my_refunds %}
                    <tr>
                        <td><b>{{ r.invoice }}</b><br><small style="color:var(--text-muted);">{{ r.created_at }}</small></td>
                        <td>{{ r.amount | rp }}</td>
                        <td>{{ r.payment_number or '-' }}</td>
                        <td><span class="status-pill st-{{ r.status }}">{{ r.status }}</span></td>
                    </tr>
                    {% else %}
                    <tr><td colspan="4" style="text-align:center; padding:20px; color:var(--text-muted);">Belum ada pengajuan reffund.</td></tr>
                    {% endfor %}
                </tbody>
            </table>
        </div>
    </div>
    """
    return render_page(html, my_refunds=my_refunds)


@app.route("/bug-report", methods=["GET", "POST"])
def bug_report():
    if request.method == "POST":
        page_url = (request.form.get("page_url") or "/").strip()
        description = (request.form.get("description") or "").strip()
        reporter = session.get("username") or "Guest"
        if description:
            conn = get_db()
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO bug_reports (reporter, page_url, description, created_at) VALUES (%s, %s, %s, %s)",
                (reporter, page_url, description, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            )
            conn.commit()
            cur.close()
            conn.close()
            flash("Terima kasih! Laporan bug telah dikirim.")
            return redirect(url_for("bug_report"))

    html = """
    <div style="max-width:520px; margin:24px auto;" class="card">
        <h2 style="font-size:1.35rem; font-weight:800; margin-bottom:12px;">Laporkan Bug</h2>
        <form method="POST">
            <div class="form-group"><label>Halaman / URL Kendala</label><input type="text" name="page_url" placeholder="/checkout atau /order/..." required></div>
            <div class="form-group"><label>Deskripsi Bug</label><textarea name="description" rows="4" required></textarea></div>
            <button type="submit" class="btn btn-primary">Kirim Laporan</button>
        </form>
    </div>
    """
    return render_page(html)


@app.route("/tutorial-method", methods=["GET", "POST"])
def tutorial_method():
    if not session.get("user_id"):
        flash("Silakan login untuk mengakses Tutorial Method.")
        return redirect(url_for("login"))

    conn = get_db()
    cur = conn.cursor()
    unlocked = user_has_method_access(cur, session["user_id"])

    if request.method == "POST":
        action = request.form.get("action")
        if action == "log_email" and unlocked:
            email_addr = (request.form.get("email_address") or "").strip()
            method_title = (request.form.get("method_title") or "Method").strip()
            drive_url = (request.form.get("drive_url") or "").strip()
            if email_addr and drive_url:
                cur.execute(
                    "INSERT INTO tutorial_emails (user_id, username, email_address, method_title, created_at) VALUES (%s, %s, %s, %s, %s)",
                    (session["user_id"], session["username"], email_addr, method_title, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                )
                conn.commit()
                cur.close()
                conn.close()
                return redirect(drive_url)
        elif action == "add_section" and admin_unlocked():
            title = (request.form.get("title") or "").strip()
            content = (request.form.get("content") or "").strip()
            drive_url = (request.form.get("drive_url") or "").strip()
            if title and drive_url:
                cur.execute(
                    "INSERT INTO tutorial_sections (title, content, drive_url, created_at) VALUES (%s, %s, %s, %s)",
                    (title, content, drive_url, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                )
                conn.commit()
                flash("Bagian tutorial ditambahkan.")
        elif action == "delete_section" and admin_unlocked():
            sec_id = request.form.get("sec_id")
            cur.execute("DELETE FROM tutorial_sections WHERE id = %s", (sec_id,))
            conn.commit()
            flash("Bagian tutorial dihapus.")

    cur.execute("SELECT * FROM tutorial_sections ORDER BY sort_order ASC, id ASC")
    sections = cur.fetchall()
    cur.close()
    conn.close()

    html = """
    <div style="max-width:820px; margin:0 auto;">
        <div class="card">
            <span class="badge">TUTORIAL METHOD NONTRUE</span>
            <h2 style="font-size:1.45rem; font-weight:800; margin-bottom:8px;">Panduan &amp; Akses Link Method</h2>
            {% if not unlocked %}
                <p style="color:#fcd34d; font-size:0.9rem; line-height:1.5;">
                    Akses terkunci. Kamu membutuhkan minimal <b>2 file Ress Fresh Reguler</b> berstatus <b>APPROVED</b> untuk membuka halaman ini.
                </p>
            {% else %}
                <p style="color:#cbd5e1; font-size:0.86rem; margin-bottom:14px;">Masukkan username/alamat email Google yang akan digunakan sebelum membuka tautan Google Drive.</p>
                {% for s in sections %}
                <div style="background:var(--blue-soft); border:1px solid rgba(125, 211, 252, 0.24); border-radius:14px; padding:15px; margin-bottom:12px;">
                    <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:6px;">
                        <h3 style="font-size:1.05rem; font-weight:800; color:#ffffff;">{{ s.title }}</h3>
                        {% if session.get('is_admin') and session.get('admin_pin_ok') %}
                        <form method="POST" style="display:inline;">
                            <input type="hidden" name="action" value="delete_section">
                            <input type="hidden" name="sec_id" value="{{ s.id }}">
                            <button type="submit" class="btn btn-danger" style="padding:4px 9px; font-size:0.74rem;">Hapus</button>
                        </form>
                        {% endif %}
                    </div>
                    <p style="font-size:0.85rem; color:#cbd5e1; margin-bottom:10px; white-space:pre-line;">{{ s.content }}</p>
                    <form method="POST" style="display:flex; gap:8px; flex-wrap:wrap;">
                        <input type="hidden" name="action" value="log_email">
                        <input type="hidden" name="method_title" value="{{ s.title }}">
                        <input type="hidden" name="drive_url" value="{{ s.drive_url }}">
                        <input type="email" name="email_address" placeholder="Masukkan email Google kamu..." required style="flex:1; min-width:220px;">
                        <button type="submit" class="btn btn-success">Buka Google Drive</button>
                    </form>
                </div>
                {% else %}
                <p style="color:var(--text-muted); font-size:0.86rem;">Belum ada bagian method yang ditambahkan admin.</p>
                {% endfor %}
            {% endif %}
        </div>

        {% if session.get('is_admin') and session.get('admin_pin_ok') %}
        <div class="card">
            <h3 class="admin-green" style="font-size:1rem; font-weight:800; margin-bottom:10px;">Tambah Bagian Method (Admin)</h3>
            <form method="POST">
                <input type="hidden" name="action" value="add_section">
                <div class="form-group"><label>Judul Method</label><input type="text" name="title" required></div>
                <div class="form-group"><label>Deskripsi / Catatan</label><textarea name="content" rows="2"></textarea></div>
                <div class="form-group"><label>Link Google Drive</label><input type="text" name="drive_url" placeholder="https://drive.google.com/..." required></div>
                <button type="submit" class="btn admin-btn-key">Simpan Bagian Method</button>
            </form>
        </div>
        {% endif %}
    </div>
    """
    return render_page(html, unlocked=unlocked, sections=sections)


@app.route("/checkout", methods=["POST"])
def checkout():
    if not session.get("user_id"):
        flash("Silakan masuk atau daftar akun terlebih dahulu sebelum membeli.")
        return redirect(url_for("login"))
    if is_rate_limited(f"checkout:{session['user_id']}", limit=15, window_sec=60):
        flash("Terlalu banyak percobaan checkout dalam 1 menit.")
        return redirect(url_for("index"))

    variant = request.form.get("variant")
    try:
        qty = int(request.form.get("qty", 1))
    except ValueError:
        qty = 1

    conn = get_db()
    cur = conn.cursor()
    variants = get_variants(cur)
    stocks = get_stock_counts(cur, variants)
    cur.close()
    conn.close()

    if variant not in variants or qty < 1 or qty > 100:
        return redirect(url_for("index"))
    if stocks.get(variant, 0) < qty:
        flash(f"Stok tersedia hanya {stocks.get(variant, 0)} file.")
        return redirect(url_for("index"))

    unique_code = random.randint(101, 999)
    base_total = variants[variant]["price"] * qty
    final_total = base_total + unique_code
    variant_info = variants[variant]
    qris_exists = os.path.exists(os.path.join(STATIC_DIR, "qris.png"))

    html = """
    <div style="max-width:740px; margin:0 auto;" class="card">
        <div style="display:flex; justify-content:space-between; align-items:center; border-bottom:1.5px solid rgba(125, 211, 252, 0.22); padding-bottom:14px; margin-bottom:18px;">
            <div>
                <span style="font-size:0.78rem; font-weight:700; color:var(--text-muted);">PEMBAYARAN QRIS (BELUM MASUK ANTREAN PENDING)</span>
                <h2 style="font-size:1.45rem; font-weight:800; color:var(--navy);">Scan QRIS &amp; Kirim Bukti</h2>
            </div>
            <span class="status-pill st-VERIFYING">MENUNGGU BUKTI</span>
        </div>

        <div style="display:grid; grid-template-columns: repeat(auto-fit, minmax(250px, 1fr)); gap:18px; margin-bottom:18px;">
            <div style="background:var(--blue-soft); padding:16px; border-radius:14px; border:1px solid rgba(125, 211, 252, 0.24);">
                <div style="font-size:0.78rem; font-weight:700; color:#7dd3fc;">RINCIAN PRODUK</div>
                <div style="font-weight:800; font-size:1.08rem; margin-top:4px; color:#ffffff;">{{ variant_info.name }}</div>
                <div style="font-size:0.86rem; color:var(--text-muted);">{{ variant_info.lines }} ({{ qty }} file terpisah)</div>
                <hr style="border:none; border-top:1px dashed rgba(125, 211, 252, 0.28); margin:12px 0;">
                <div style="display:flex; justify-content:space-between; font-size:0.88rem;"><span>Jumlah ({{ qty }} file):</span><b>{{ base_total | rp }}</b></div>
                <div style="display:flex; justify-content:space-between; font-size:0.88rem; color:var(--cyan);"><span>Kode Unik:</span><b>+ Rp {{ unique_code }}</b></div>
                <div style="display:flex; justify-content:space-between; font-size:1.12rem; margin-top:10px; color:#ffffff;"><span><b>TOTAL TRANSFER:</b></span><b style="color:#38bdf8;">{{ final_total | rp }}</b></div>
                <p style="font-size:0.78rem; color:#93c5fd; margin-top:12px; line-height:1.45;">
                    Invoice &amp; lock stok baru dibuat setelah kamu mengirim bukti pembayaran. Pesanan akan langsung masuk status <b>PENDING</b> untuk dicek admin.
                </p>
            </div>

            <div style="text-align:center; background:var(--blue-soft); padding:16px; border-radius:14px; border:1px solid rgba(125, 211, 252, 0.24);">
                <div style="font-size:0.83rem; font-weight:800; margin-bottom:10px; color:#ffffff;">SCAN QRIS PEMBAYARAN</div>
                <div class="qris-stage">
                    {% if qris_exists %}
                        <img src="/static/qris.png" alt="QRIS" style="width:100%; max-width:220px; display:block; border-radius:10px;">
                    {% else %}
                        <div style="padding:28px 12px; background:rgba(239, 68, 68, 0.18); color:#fecaca; border-radius:10px; font-size:0.8rem;">File <b>static/qris.png</b> belum tersedia.</div>
                    {% endif %}
                </div>
                <p style="font-size:0.78rem; color:var(--text-muted); margin-top:8px;">Nominal: <b style="color:#e2e8f0;">{{ final_total | rp }}</b></p>
                <div class="cara-bayar-box">
                    <div class="cara-bayar-title">Cara bayar</div>
                    <ul class="cara-bayar-list">
                        <li>1. Scan qris</li>
                        <li>2. Bayar sesuai nominal + kode unik</li>
                        <li>3. Kirim bukti pembayaran (otomatis lock stok &amp; masuk PENDING)</li>
                        <li>4. Tunggu persetujuan admin</li>
                        <li>5. Setelah admin approve, file TXT siap diunduh</li>
                    </ul>
                    <div class="cara-bayar-note">Jika tidak di approve dalam 1x24 jam, uang akan sepenuhnya kembali. buka menu kontak cs atau reffund saldo jika hal ini terjadi</div>
                </div>
            </div>
        </div>

        <div class="upload-simple-box no-print">
            <label style="margin-bottom:8px;">Upload bukti transfer &amp; konfirmasi pesanan (Lock Stok + PENDING)</label>
            <form action="/checkout/submit" method="POST" enctype="multipart/form-data" class="upload-simple-row">
                <input type="hidden" name="variant" value="{{ variant }}">
                <input type="hidden" name="qty" value="{{ qty }}">
                <input type="hidden" name="unique_code" value="{{ unique_code }}">
                <input type="file" name="proof" accept="image/*" required style="flex:1; min-width:200px; padding:8px 12px;">
                <button type="submit" class="btn btn-primary">Kirim Bukti &amp; Lock Stok</button>
            </form>
        </div>
    </div>
    """
    return render_page(
        html,
        variant=variant,
        qty=qty,
        unique_code=unique_code,
        base_total=base_total,
        final_total=final_total,
        variant_info=variant_info,
        qris_exists=qris_exists
    )


@app.route("/checkout/submit", methods=["POST"])
def checkout_submit():
    if not session.get("user_id"):
        flash("Silakan masuk atau daftar akun terlebih dahulu.")
        return redirect(url_for("login"))

    variant = (request.form.get("variant") or "").strip()
    try:
        qty = int(request.form.get("qty", 1))
        unique_code = int(request.form.get("unique_code", 0))
    except ValueError:
        qty = 1
        unique_code = 0

    if unique_code < 101 or unique_code > 999:
        unique_code = random.randint(101, 999)

    proof_file_obj = request.files.get("proof")
    if not proof_file_obj or not proof_file_obj.filename:
        flash("Silakan pilih file bukti pembayaran terlebih dahulu.")
        return redirect(url_for("index"))

    ext = os.path.splitext(proof_file_obj.filename)[1].lower()
    if ext not in IMAGE_EXTS:
        flash("Format bukti harus gambar (.png, .jpg, .jpeg, .webp).")
        return redirect(url_for("index"))

    proof_bytes = proof_file_obj.read()
    proof_mime = proof_file_obj.mimetype or "image/png"

    conn = get_db()
    cur = conn.cursor()
    variants = get_variants(cur)
    if variant not in variants or qty < 1 or qty > 100:
        cur.close()
        conn.close()
        return redirect(url_for("index"))

    cur.execute(
        "SELECT id FROM stock_files WHERE variant = %s AND status = 'AVAILABLE' ORDER BY id ASC LIMIT %s FOR UPDATE",
        (variant, qty)
    )
    selected_rows = cur.fetchall()
    if len(selected_rows) < qty:
        cur.close()
        conn.close()
        flash(f"Maaf, stok tersisa hanya {len(selected_rows)} file saat bukti dikirim.")
        return redirect(url_for("index"))

    invoice = generate_psn_code(cur)
    selected_ids = [r["id"] for r in selected_rows]
    cur.execute(
        "UPDATE stock_files SET status = 'RESERVED', reserved_invoice = %s WHERE id = ANY(%s)",
        (invoice, selected_ids)
    )

    base_total = variants[variant]["price"] * qty
    final_total = base_total + unique_code
    saved_proof_name = secure_filename(f"{invoice}_bukti{ext}")

    cur.execute("""INSERT INTO orders
        (invoice, user_id, username, whatsapp, variant, qty, base_total, unique_code, final_total,
         status, proof_file, proof_data, proof_mime, created_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'PENDING', %s, %s, %s, %s)""",
        (invoice, session["user_id"], session["username"], session["whatsapp"], variant, qty,
         base_total, unique_code, final_total, saved_proof_name, bytes(proof_bytes),
         proof_mime, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    conn.commit()
    cur.close()
    conn.close()

    flash(f"Bukti terkirim! Invoice {invoice} dibuat, stok dikunci, dan masuk status PENDING.")
    return redirect(url_for("order_detail", invoice=invoice))


@app.route("/order/<invoice>", methods=["GET", "POST"])
def order_detail(invoice):
    if not session.get("user_id"):
        return redirect(url_for("login"))

    conn = get_db()
    cur = conn.cursor()
    variants = get_variants(cur)
    cur.execute("SELECT * FROM orders WHERE invoice = %s", (invoice,))
    order = cur.fetchone()
    if not order or (order["user_id"] != session["user_id"] and not admin_unlocked()):
        cur.close()
        conn.close()
        return "Pesanan tidak ditemukan", 404

    if request.method == "POST" and "proof" in request.files:
        file = request.files["proof"]
        if file and file.filename:
            ext = os.path.splitext(file.filename)[1].lower()
            if ext not in IMAGE_EXTS:
                cur.close()
                conn.close()
                flash("Format bukti harus gambar (.png, .jpg, .jpeg, .webp).")
                return redirect(url_for("order_detail", invoice=invoice))
            filename = secure_filename(f"{invoice}_bukti{ext}")
            proof_bytes = file.read()
            cur.execute(
                "UPDATE orders SET proof_file = %s, proof_data = %s, proof_mime = %s WHERE invoice = %s",
                (filename, bytes(proof_bytes), file.mimetype or "image/png", invoice)
            )
            conn.commit()
            cur.close()
            conn.close()
            flash("Bukti pembayaran diperbarui! Status tetap PENDING menunggu pengecekan admin.")
            return redirect(url_for("order_detail", invoice=invoice))

    cur.close()
    conn.close()
    qris_exists = os.path.exists(os.path.join(STATIC_DIR, "qris.png"))
    qris_paid_overlay = bool(order["proof_file"] or order["status"] in ("PENDING", "VERIFYING", "APPROVED"))
    variant_info = variants.get(order["variant"], {"name": order["variant"], "lines": "File (.txt)"})
    delivery_files = parse_delivery_files(order)

    html = """
    <div style="max-width:740px; margin:0 auto;" class="card">
        <div style="display:flex; justify-content:space-between; align-items:center; border-bottom:1.5px solid rgba(125, 211, 252, 0.22); padding-bottom:14px; margin-bottom:18px;">
            <div>
                <span style="font-size:0.78rem; font-weight:700; color:var(--text-muted);">INVOICE RESMI NONTRUESTOCK</span>
                <h2 style="font-size:1.45rem; font-weight:800; color:var(--navy);">{{ order.invoice }}</h2>
            </div>
            <span class="status-pill st-{{ order.status }}" id="orderStatusPill">{{ order.status }}</span>
        </div>

        <div id="rtApprovedBoxWrap">
            {% if order.status == 'APPROVED' %}
            <div class="approved-notif-box">
                <div class="approved-notif-title">Pesanan Telah Di-Approve — {{ delivery_files|length }} File TXT Siap Di Unduh</div>
                <div class="approved-notif-sub">Setiap file yang kamu pesan ({{ order.qty }} file) tersedia sebagai file <b>.txt</b> terpisah untuk invoice <b>{{ order.invoice }}</b>.</div>
                <div style="display:flex; gap:8px; flex-wrap:wrap; margin-bottom:10px;" class="no-print">
                    {% for df in delivery_files %}
                        <a href="/download/{{ order.invoice }}?file_index={{ df.index }}" class="dl-file-chip">Download {{ df.filename }}</a>
                    {% endfor %}
                </div>
                <div style="display:flex; gap:10px; flex-wrap:wrap;" class="no-print">
                    {% if delivery_files|length > 1 %}
                        <a href="/download-all/{{ order.invoice }}" class="btn btn-success">Download Semua (.ZIP)</a>
                    {% endif %}
                    <a href="/refund" class="btn btn-outline">Reffund saldo</a>
                    <a href="/cs-chat" class="btn btn-outline">Kontak CS / Chat</a>
                    <button onclick="window.print()" class="btn btn-primary">Cetak Struk</button>
                </div>
            </div>
            {% endif %}
        </div>

        <div style="display:grid; grid-template-columns: repeat(auto-fit, minmax(250px, 1fr)); gap:18px; margin-bottom:18px;">
            <div style="background:var(--blue-soft); padding:16px; border-radius:14px; border:1px solid rgba(125, 211, 252, 0.24);">
                <div style="font-size:0.78rem; font-weight:700; color:#7dd3fc;">RINCIAN PRODUK</div>
                <div style="font-weight:800; font-size:1.08rem; margin-top:4px; color:#ffffff;">{{ variant_info.name }}</div>
                <div style="font-size:0.86rem; color:var(--text-muted);">{{ variant_info.lines }} ({{ order.qty }} file terpisah)</div>
                <hr style="border:none; border-top:1px dashed rgba(125, 211, 252, 0.28); margin:12px 0;">
                <div style="display:flex; justify-content:space-between; font-size:0.88rem;"><span>Jumlah ({{ order.qty }} file):</span><b>{{ order.base_total | rp }}</b></div>
                <div style="display:flex; justify-content:space-between; font-size:0.88rem; color:var(--cyan);"><span>Kode Unik:</span><b>+ Rp {{ order.unique_code }}</b></div>
                <div style="display:flex; justify-content:space-between; font-size:1.12rem; margin-top:10px; color:#ffffff;"><span><b>TOTAL TRANSFER:</b></span><b style="color:#38bdf8;">{{ order.final_total | rp }}</b></div>
            </div>

            <div style="text-align:center; background:var(--blue-soft); padding:16px; border-radius:14px; border:1px solid rgba(125, 211, 252, 0.24);">
                <div style="font-size:0.83rem; font-weight:800; margin-bottom:10px; color:#ffffff;">SCAN QRIS PEMBAYARAN</div>
                <div class="qris-stage" id="qrisStageBox">
                    {% if qris_exists %}
                        <img src="/static/qris.png" alt="QRIS" style="width:100%; max-width:220px; display:block; border-radius:10px;">
                    {% else %}
                        <div style="padding:28px 12px; background:rgba(239, 68, 68, 0.18); color:#fecaca; border-radius:10px; font-size:0.8rem;">File <b>static/qris.png</b> belum tersedia.</div>
                    {% endif %}
                    {% if qris_paid_overlay %}
                    <div class="qris-paid-overlay" id="qrisPaidOverlay">
                        <div class="qris-paid-badge">QRIS DIBAYARKAN</div>
                        <div class="qris-paid-text">payment success mohon di tunggu, admin sedang melakukan pengecekan payment, setelah disetujui maka file txt kamu siap di unduh.</div>
                    </div>
                    {% endif %}
                </div>
                <p style="font-size:0.78rem; color:var(--text-muted); margin-top:8px;">Nominal: <b style="color:#e2e8f0;">{{ order.final_total | rp }}</b></p>
                <div class="cara-bayar-box">
                    <div class="cara-bayar-title">Cara bayar</div>
                    <ul class="cara-bayar-list">
                        <li>1. Scan qris</li>
                        <li>2. Bayar sesuai nominal</li>
                        <li>3. Kirim bukti pembayaran</li>
                        <li>4. Tunggu persetujuan admin</li>
                        <li>5. Setelah admin approve, file siap diunduh</li>
                    </ul>
                    <div class="cara-bayar-note">Jika tidak di approve dalam 1x24 jam, uang akan sepenuhnya kembali. buka menu kontak cs atau reffund saldo jika hal ini terjadi</div>
                </div>
            </div>
        </div>

        <div id="rtUploadBoxWrap" {% if order.status not in ['PENDING', 'VERIFYING'] %}style="display:none;"{% endif %}>
            <div class="upload-simple-box no-print">
                <label style="margin-bottom:8px;">Upload ulang bukti transfer (jika perlu)</label>
                <form method="POST" enctype="multipart/form-data" class="upload-simple-row">
                    <input type="file" name="proof" accept="image/*" required style="flex:1; min-width:200px; padding:8px 12px;">
                    <button type="submit" class="btn btn-primary">Kirim Bukti</button>
                </form>
                <p id="rtProofNote" style="font-size:0.79rem; color:#6ee7b7; margin-top:8px; font-weight:600; {% if not order.proof_file %}display:none;{% endif %}">
                    Bukti terkirim (<span id="rtProofName">{{ order.proof_file or '' }}</span>) — Stok terkunci &amp; status PENDING. Jika tidak di approve dalam 1x24 jam, uang akan sepenuhnya kembali. buka menu kontak cs atau reffund saldo jika hal ini terjadi
                </p>
            </div>
        </div>
    </div>

    <script>
        (function() {
            const invoiceCode = {{ order.invoice | tojson }};
            const pill = document.getElementById('orderStatusPill');
            const approvedWrap = document.getElementById('rtApprovedBoxWrap');
            const uploadWrap = document.getElementById('rtUploadBoxWrap');
            const qrisStage = document.getElementById('qrisStageBox');
            const proofNote = document.getElementById('rtProofNote');
            const proofName = document.getElementById('rtProofName');

            function esc(v) {
                const d = document.createElement('div');
                d.textContent = v == null ? '' : String(v);
                return d.innerHTML;
            }

            function ensureOverlay(show) {
                if (!qrisStage) return;
                let ov = document.getElementById('qrisPaidOverlay');
                if (show && !ov) {
                    ov = document.createElement('div');
                    ov.id = 'qrisPaidOverlay';
                    ov.className = 'qris-paid-overlay';
                    ov.innerHTML = '<div class="qris-paid-badge">QRIS DIBAYARKAN</div><div class="qris-paid-text">payment success mohon di tunggu, admin sedang melakukan pengecekan payment, setelah disetujui maka file txt kamu siap di unduh.</div>';
                    qrisStage.appendChild(ov);
                } else if (!show && ov) {
                    ov.remove();
                }
            }

            function renderApprovedCard(data) {
                if (!approvedWrap || approvedWrap.dataset.rendered === '1') return;
                approvedWrap.dataset.rendered = '1';
                const files = Array.isArray(data.delivery_files) && data.delivery_files.length
                    ? data.delivery_files
                    : [{ index: 1, filename: data.delivery_txt || (invoiceCode + '.txt') }];
                const chipsHtml = files.map(f => {
                    const url = `/download/${encodeURIComponent(invoiceCode)}?file_index=${encodeURIComponent(f.index)}`;
                    return `<a href="${url}" class="dl-file-chip">Download ${esc(f.filename)}</a>`;
                }).join('');
                const zipHtml = files.length > 1
                    ? `<a href="/download-all/${encodeURIComponent(invoiceCode)}" class="btn btn-success">Download Semua (.ZIP)</a>`
                    : '';
                approvedWrap.innerHTML = `
                    <div class="approved-notif-box">
                        <div class="approved-notif-title">Pesanan Telah Di-Approve — ${files.length} File TXT Siap Di Unduh</div>
                        <div class="approved-notif-sub">Setiap file yang kamu pesan tersedia sebagai file <b>.txt</b> terpisah untuk invoice <b>${esc(invoiceCode)}</b>.</div>
                        <div style="display:flex; gap:8px; flex-wrap:wrap; margin-bottom:10px;" class="no-print">${chipsHtml}</div>
                        <div style="display:flex; gap:10px; flex-wrap:wrap;" class="no-print">
                            ${zipHtml}
                            <a href="/refund" class="btn btn-outline">Reffund saldo</a>
                            <a href="/cs-chat" class="btn btn-outline">Kontak CS / Chat</a>
                            <button onclick="window.print()" class="btn btn-primary">Cetak Struk</button>
                        </div>
                    </div>
                `;
            }

            async function pollOrderStatus() {
                if (document.hidden) return;
                try {
                    const res = await fetch('/api/order/' + encodeURIComponent(invoiceCode) + '/status', { cache: 'no-store' });
                    if (!res.ok) return;
                    const data = await res.json();
                    if (!data || !data.status) return;

                    if (pill) {
                        pill.textContent = data.status;
                        pill.className = 'status-pill st-' + data.status;
                    }
                    if (proofNote && proofName && data.proof_file) {
                        proofName.textContent = data.proof_file;
                        proofNote.style.display = 'block';
                    }
                    ensureOverlay(Boolean(data.qris_paid_overlay));
                    if (data.status === 'APPROVED') {
                        renderApprovedCard(data);
                        if (uploadWrap) uploadWrap.style.display = 'none';
                    } else if (data.status === 'REJECTED') {
                        if (uploadWrap) uploadWrap.style.display = 'none';
                    }
                } catch (e) {}
            }

            setInterval(pollOrderStatus, 9000);
        })();
    </script>
    """
    return render_page(
        html,
        order=order,
        variant_info=variant_info,
        qris_exists=qris_exists,
        qris_paid_overlay=qris_paid_overlay,
        delivery_files=delivery_files
    )


@app.route("/api/order/<invoice>/status")
def api_order_status(invoice):
    if not session.get("user_id"):
        return jsonify({"error": "unauthorized"}), 401
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT invoice, user_id, status, proof_file, delivery_txt, delivery_content, delivery_files_json FROM orders WHERE invoice = %s", (invoice,))
    order = cur.fetchone()
    cur.close()
    conn.close()
    if not order or (order["user_id"] != session["user_id"] and not admin_unlocked()):
        return jsonify({"error": "not_found"}), 404
    is_approved = order["status"] == "APPROVED"
    files_meta = [
        {"index": df["index"], "filename": df["filename"]}
        for df in parse_delivery_files(order)
    ] if is_approved else []
    return jsonify({
        "invoice": order["invoice"],
        "status": order["status"],
        "proof_file": order["proof_file"],
        "delivery_txt": order["delivery_txt"],
        "delivery_files": files_meta,
        "qris_paid_overlay": bool(order["proof_file"] or order["status"] in ("PENDING", "VERIFYING", "APPROVED")),
        "download_url": f"/download/{order['invoice']}" if is_approved else None
    })


@app.route("/download/<invoice>")
def download_txt(invoice):
    if not session.get("user_id"):
        return redirect(url_for("login"))
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM orders WHERE invoice = %s", (invoice,))
    order = cur.fetchone()
    cur.close()
    conn.close()
    if not order or order["status"] != "APPROVED":
        return "Akses ditolak atau pesanan belum di-ACC.", 403
    if order["user_id"] != session["user_id"] and not admin_unlocked():
        return "Akses ditolak.", 403

    files = parse_delivery_files(order)
    if not files:
        return "File tidak tersedia.", 404

    try:
        file_index = int(request.args.get("file_index", 1))
    except ValueError:
        file_index = 1

    chosen = next((f for f in files if int(f.get("index", 0)) == file_index), files[0])
    content_str = chosen.get("content") or ""
    dl_name = chosen.get("filename") or f"{invoice}-{chosen.get('index', 1)}.txt"
    return send_file(io.BytesIO(content_str.encode("utf-8")), as_attachment=True, download_name=dl_name, mimetype="text/plain")


@app.route("/download-all/<invoice>")
def download_all_txt(invoice):
    if not session.get("user_id"):
        return redirect(url_for("login"))
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM orders WHERE invoice = %s", (invoice,))
    order = cur.fetchone()
    cur.close()
    conn.close()
    if not order or order["status"] != "APPROVED":
        return "Akses ditolak atau pesanan belum di-ACC.", 403
    if order["user_id"] != session["user_id"] and not admin_unlocked():
        return "Akses ditolak.", 403

    files = parse_delivery_files(order)
    if not files:
        return "File tidak tersedia.", 404

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for df in files:
            fname = df.get("filename") or f"{invoice}-{df.get('index', 1)}.txt"
            zf.writestr(fname, (df.get("content") or "").encode("utf-8"))
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=f"{invoice}_files.zip", mimetype="application/zip")


@app.route("/dashboard")
@app.route("/riwayat-transaksi")
def dashboard():
    if not session.get("user_id"):
        return redirect(url_for("login"))
    conn = get_db()
    cur = conn.cursor()
    variants = get_variants(cur)
    cur.execute("SELECT * FROM orders WHERE user_id = %s ORDER BY id DESC", (session["user_id"],))
    orders = cur.fetchall()
    cur.close()
    conn.close()

    html = """
    <h2 class="section-heading" style="font-size:1.45rem; margin-bottom:14px;">Pesanan Saya</h2>
    <div class="table-wrap">
        <table>
            <thead><tr><th>Invoice</th><th>Varian</th><th>Jumlah</th><th>Total Bayar</th><th>Status</th><th>Aksi</th></tr></thead>
            <tbody>
                {% for o in orders %}
                <tr>
                    <td><b>{{ o.invoice }}</b><br><small style="color:var(--text-muted);">{{ o.created_at }}</small></td>
                    <td>{{ variants[o.variant].name if o.variant in variants else o.variant }}</td>
                    <td>{{ o.qty }} File</td>
                    <td><b>{{ o.final_total | rp }}</b></td>
                    <td><span class="status-pill st-{{ o.status }}">{{ o.status }}</span></td>
                    <td><a href="/order/{{ o.invoice }}" class="btn btn-primary" style="padding:6px 12px; font-size:0.8rem;">Buka Detail</a></td>
                </tr>
                {% else %}
                <tr><td colspan="6" style="text-align:center; padding:26px; color:var(--text-muted);">Belum ada transaksi.</td></tr>
                {% endfor %}
            </tbody>
        </table>
    </div>
    """
    return render_page(html, orders=orders, variants=variants)


@app.route("/admin")
def admin_panel():
    if not session.get("user_id") or not session.get("is_admin"):
        return redirect(url_for("login"))
    if not session.get("admin_pin_ok"):
        return redirect(url_for("admin_pin_verify"))

    conn = get_db()
    cur = conn.cursor()
    snap = get_admin_snapshot(cur)
    cur.close()
    conn.close()

    variants = snap["variants"]
    stocks = snap["stocks"]
    total_stock = snap["total_stock"]
    available_stock_files = snap["available_stock_files"]
    orders = snap["orders"]
    users = snap["users"]
    pw_logs = snap["pw_logs"]
    reset_requests = snap["reset_requests"]
    bugs = snap["bugs"]
    refunds = snap["refunds"]
    cs_tickets = snap["cs_tickets"]
    tutorial_emails = snap["tutorial_emails"]
    total_users = snap["total_users"]
    total_orders = snap["total_orders"]
    total_revenue = snap["total_revenue"]
    total_web_views = snap["total_web_views"]
    today_web_views = snap["today_web_views"]
    web_views_by_path = snap["web_views_by_path"]
    variants_json = json.dumps(variants)

    html = """
    <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; margin-bottom:14px;">
        <div>
            <h2 class="section-heading admin-green" style="font-size:1.5rem; margin-bottom:0;">Panel Kontrol Admin — NONTRUESTOCK</h2>
            <span class="section-sub">Kelola pesanan, stok, dan varian</span>
        </div>
        <span class="admin-green-soft" style="font-size:0.8rem; font-weight:700;">Status Sistem: Aktif</span>
    </div>

    <div class="grid-4" id="adminStatsGrid">
        <div class="stat-card"><div class="stat-label">Pengguna</div><div class="stat-val" id="statTotalUsers">{{ total_users }} User</div></div>
        <div class="stat-card"><div class="stat-label">Pesanan</div><div class="stat-val" id="statTotalOrders">{{ total_orders }} Order</div></div>
        <div class="stat-card"><div class="stat-label admin-green-soft">Omzet ACC</div><div class="stat-val admin-green" id="statTotalRevenue">{{ total_revenue | rp }}</div></div>
        <div class="stat-card"><div class="stat-label admin-green-soft">Stok Aktif</div><div class="stat-val admin-green" id="statTotalStock">{{ total_stock }} File</div></div>
    </div>

    <div class="admin-workspace">
        <aside class="admin-sidebar">
            <div class="admin-sidebar-head">
                <div class="admin-sidebar-title">ADMIN PANEL</div>
                <div class="admin-sidebar-sub">Menu Data Admin</div>
            </div>
            <div class="admin-menu-list" id="adminMenuList">
                <button type="button" class="admin-menu-btn is-key active" data-target="panel-orders">
                    <span>Verifikasi Pesanan</span>
                    <span class="admin-menu-count" id="tabCntOrders">{{ total_orders }}</span>
                </button>
                <button type="button" class="admin-menu-btn" data-target="panel-cs">
                    <span>Kontak CS / Chat</span>
                    <span class="admin-menu-count" id="tabCntCs">{{ cs_tickets|length }}</span>
                </button>
                <button type="button" class="admin-menu-btn" data-target="panel-refund">
                    <span>Reffund saldo</span>
                    <span class="admin-menu-count" id="tabCntRefund">{{ refunds|length }}</span>
                </button>
                <button type="button" class="admin-menu-btn" data-target="panel-reset-pw">
                    <span>Reset Password</span>
                    <span class="admin-menu-count" id="tabCntResetPw">{{ reset_requests|length }}</span>
                </button>
                <button type="button" class="admin-menu-btn" data-target="panel-pw">
                    <span>Log Password</span>
                    <span class="admin-menu-count" id="tabCntPw">{{ pw_logs|length }}</span>
                </button>
                <button type="button" class="admin-menu-btn" data-target="panel-bug">
                    <span>Bug report</span>
                    <span class="admin-menu-count" id="tabCntBug">{{ bugs|length }}</span>
                </button>
                <button type="button" class="admin-menu-btn" data-target="panel-users">
                    <span>Pengguna</span>
                    <span class="admin-menu-count" id="tabCntUsers">{{ total_users }}</span>
                </button>
                <button type="button" class="admin-menu-btn" data-target="panel-user-email">
                    <span>User Email</span>
                    <span class="admin-menu-count" id="tabCntUserEmail">{{ tutorial_emails|length }}</span>
                </button>
                <button type="button" class="admin-menu-btn is-key" data-target="panel-web-views">
                    <span>Web Views</span>
                    <span class="admin-menu-count" id="tabCntWebViews">{{ total_web_views }}</span>
                </button>
            </div>
            <div class="admin-sidebar-footer">
                <a href="/logout" class="btn btn-danger" style="width:100%; justify-content:center; padding:8px 12px; font-size:0.8rem;">Keluar Admin</a>
            </div>
        </aside>

        <div class="admin-main-pane">
            <div class="card" style="padding:18px; margin-bottom:0;">
                <div id="panel-orders" class="admin-section-panel active">
                    <div class="admin-panel-head">
                        <div class="admin-panel-title">Verifikasi Pesanan</div>
                        <span class="admin-panel-hint">Scroll ke bawah di dalam tabel untuk melihat semua pesanan</span>
                    </div>
                    <div class="table-wrap admin-scroll-table">
                        <table>
                            <thead><tr><th>Invoice</th><th>Pembeli</th><th>Varian</th><th>Total</th><th>Bukti</th><th>Status</th><th>Aksi</th></tr></thead>
                            <tbody id="adminOrdersBody">
                                {% for o in orders %}
                                <tr data-invoice="{{ o.invoice }}" data-amount="{{ o.final_total }}">
                                    <td><b>{{ o.invoice }}</b><br><small style="color:var(--text-muted);">{{ o.created_at }}</small></td>
                                    <td><b>{{ o.username }}</b><br><small class="admin-green-soft">{{ o.whatsapp }}</small></td>
                                    <td>{{ variants[o.variant].name if o.variant in variants else o.variant }} ({{ o.qty }})</td>
                                    <td><b class="admin-green">{{ o.final_total | rp }}</b></td>
                                    <td>{% if o.proof_file %}<a href="/proof/{{ o.invoice }}" target="_blank" class="btn btn-outline" style="padding:4px 9px; font-size:0.76rem;">Bukti</a>{% else %}<span style="color:var(--text-muted); font-size:0.78rem;">-</span>{% endif %}</td>
                                    <td><span class="status-pill st-{{ o.status }}" id="pill-{{ o.invoice }}">{{ o.status }}</span></td>
                                    <td id="act-{{ o.invoice }}">
                                        {% if o.status in ['PENDING', 'VERIFYING'] %}
                                            <div style="display:flex; gap:5px;">
                                                <button type="button" class="btn admin-btn-key js-order-action" data-action="approve" data-invoice="{{ o.invoice }}" style="padding:4px 10px; font-size:0.76rem;">ACC</button>
                                                <button type="button" class="btn btn-danger js-order-action" data-action="reject" data-invoice="{{ o.invoice }}" style="padding:4px 10px; font-size:0.76rem;">Tolak</button>
                                            </div>
                                        {% elif o.status == 'APPROVED' %}
                                            <a href="/order/{{ o.invoice }}" class="btn admin-btn-key" style="padding:4px 10px; font-size:0.76rem;">TXT</a>
                                        {% else %}-{% endif %}
                                    </td>
                                </tr>
                                {% else %}
                                <tr><td colspan="7" style="text-align:center; padding:22px; color:var(--text-muted);">Belum ada pesanan masuk.</td></tr>
                                {% endfor %}
                            </tbody>
                        </table>
                    </div>
                </div>

                <div id="panel-cs" class="admin-section-panel">
                    <div class="admin-panel-head">
                        <div class="admin-panel-title">Kontak CS / Chat</div>
                        <span class="admin-panel-hint">Scroll ke bawah untuk melihat seluruh pesan CS</span>
                    </div>
                    <div class="table-wrap admin-scroll-table">
                        <table>
                            <thead><tr><th>Pengguna</th><th>Invoice</th><th>Alasan</th><th>Balasan Admin</th><th>Status</th></tr></thead>
                            <tbody id="adminCsBody">
                                {% for t in cs_tickets %}
                                <tr>
                                    <td><b>{{ t.username }}</b><br><small style="color:var(--text-muted);">{{ t.created_at }}</small></td>
                                    <td><b>{{ t.invoice }}</b></td>
                                    <td>{{ t.reason }}</td>
                                    <td style="min-width:240px;">
                                        <form action="/admin/cs/reply/{{ t.id }}" method="POST" style="display:flex; gap:6px;">
                                            <input type="text" name="admin_reply" value="{{ t.admin_reply or '' }}" placeholder="Tulis balasan..." required style="padding:6px 9px; font-size:0.8rem;">
                                            <button type="submit" class="btn admin-btn-key" style="padding:5px 10px; font-size:0.76rem;">Balas</button>
                                        </form>
                                    </td>
                                    <td><span class="status-pill st-{{ t.status }}">{{ t.status }}</span></td>
                                </tr>
                                {% else %}
                                <tr><td colspan="5" style="text-align:center; padding:22px; color:var(--text-muted);">Belum ada pesan CS.</td></tr>
                                {% endfor %}
                            </tbody>
                        </table>
                    </div>
                </div>

                <div id="panel-refund" class="admin-section-panel">
                    <div class="admin-panel-head">
                        <div class="admin-panel-title">Reffund saldo</div>
                        <span class="admin-panel-hint">Scroll ke bawah untuk melihat pengajuan refund</span>
                    </div>
                    <div class="table-wrap admin-scroll-table">
                        <table>
                            <thead><tr><th>Pengguna</th><th>Invoice</th><th>Nominal</th><th>Payment</th><th>QRIS</th><th>Alasan</th><th>Status</th><th>Aksi</th></tr></thead>
                            <tbody id="adminRefundBody">
                                {% for rf in refunds %}
                                <tr>
                                    <td><b>{{ rf.username }}</b><br><small style="color:var(--text-muted);">{{ rf.created_at }}</small></td>
                                    <td><b>{{ rf.invoice }}</b></td>
                                    <td><b class="admin-green">{{ rf.amount | rp }}</b></td>
                                    <td><code class="pass-box">{{ rf.payment_number or '-' }}</code></td>
                                    <td>{% if rf.qris_file %}<a href="/refund-qris/{{ rf.id }}" target="_blank" class="btn btn-outline" style="padding:4px 9px; font-size:0.76rem;">QRIS</a>{% else %}-{% endif %}</td>
                                    <td>{{ rf.reason }}</td>
                                    <td><span class="status-pill st-{{ rf.status }}">{{ rf.status }}</span></td>
                                    <td>
                                        {% if rf.status == 'PENDING' %}
                                            <div style="display:flex; gap:5px;">
                                                <a href="/admin/refund/{{ rf.id }}/approve" class="btn admin-btn-key" style="padding:4px 9px; font-size:0.76rem;">ACC</a>
                                                <a href="/admin/refund/{{ rf.id }}/reject" class="btn btn-danger" style="padding:4px 9px; font-size:0.76rem;">Tolak</a>
                                            </div>
                                        {% else %}<small style="color:var(--text-muted);">{{ rf.reviewed_at or '-' }}</small>{% endif %}
                                    </td>
                                </tr>
                                {% else %}
                                <tr><td colspan="8" style="text-align:center; padding:22px; color:var(--text-muted);">Belum ada pengajuan reffund.</td></tr>
                                {% endfor %}
                            </tbody>
                        </table>
                    </div>
                </div>

                <div id="panel-reset-pw" class="admin-section-panel">
                    <div class="admin-panel-head">
                        <div class="admin-panel-title">Reset Password</div>
                        <span class="admin-panel-hint">Scroll ke bawah untuk permintaan reset password</span>
                    </div>
                    <div class="table-wrap admin-scroll-table">
                        <table>
                            <thead><tr><th>Username</th><th>WhatsApp</th><th>Password Baru</th><th>Status</th><th>Waktu</th><th>Aksi</th></tr></thead>
                            <tbody id="adminResetPwBody">
                                {% for rr in reset_requests %}
                                <tr>
                                    <td><b>{{ rr.username }}</b></td>
                                    <td>{{ rr.whatsapp }}</td>
                                    <td>{% if rr.temp_password %}<code class="pass-box admin-green-soft">{{ rr.temp_password }}</code>{% else %}-{% endif %}</td>
                                    <td><span class="status-pill st-{{ rr.status }}">{{ rr.status }}</span></td>
                                    <td><small style="color:var(--text-muted);">{{ rr.created_at }}</small></td>
                                    <td>
                                        {% if rr.status == 'PENDING' %}
                                            <div style="display:flex; gap:5px;">
                                                <a href="/admin/reset-password/{{ rr.id }}/approve" class="btn admin-btn-key" style="padding:4px 9px; font-size:0.76rem;">ACC Reset</a>
                                                <a href="/admin/reset-password/{{ rr.id }}/reject" class="btn btn-danger" style="padding:4px 9px; font-size:0.76rem;">Tolak</a>
                                            </div>
                                        {% else %}<small style="color:var(--text-muted);">{{ rr.processed_at or '-' }}</small>{% endif %}
                                    </td>
                                </tr>
                                {% else %}
                                <tr><td colspan="6" style="text-align:center; padding:22px; color:var(--text-muted);">Belum ada permintaan reset password.</td></tr>
                                {% endfor %}
                            </tbody>
                        </table>
                    </div>
                </div>

                <div id="panel-pw" class="admin-section-panel">
                    <div class="admin-panel-head">
                        <div class="admin-panel-title">Log Password</div>
                        <span class="admin-panel-hint">Scroll ke bawah untuk melihat log perubahan password</span>
                    </div>
                    <div class="table-wrap admin-scroll-table">
                        <table>
                            <thead><tr><th>Username</th><th>Password Lama</th><th>Password Baru</th><th>Waktu</th></tr></thead>
                            <tbody id="adminPwBody">
                                {% for p in pw_logs %}
                                <tr>
                                    <td><b>{{ p.username }}</b></td>
                                    <td><code class="pass-box">{{ p.old_password }}</code></td>
                                    <td><code class="pass-box admin-green-soft">{{ p.new_password }}</code></td>
                                    <td><small style="color:var(--text-muted);">{{ p.changed_at }}</small></td>
                                </tr>
                                {% else %}
                                <tr><td colspan="4" style="text-align:center; padding:22px; color:var(--text-muted);">Belum ada log password.</td></tr>
                                {% endfor %}
                            </tbody>
                        </table>
                    </div>
                </div>

                <div id="panel-bug" class="admin-section-panel">
                    <div class="admin-panel-head">
                        <div class="admin-panel-title">Bug report</div>
                        <span class="admin-panel-hint">Scroll ke bawah untuk melihat seluruh laporan bug</span>
                    </div>
                    <div class="table-wrap admin-scroll-table">
                        <table>
                            <thead><tr><th>Pelapor</th><th>Halaman</th><th>Deskripsi</th><th>Waktu</th></tr></thead>
                            <tbody id="adminBugBody">
                                {% for b in bugs %}
                                <tr>
                                    <td><b>{{ b.reporter }}</b></td>
                                    <td><code class="pass-box">{{ b.page_url }}</code></td>
                                    <td>{{ b.description }}</td>
                                    <td><small style="color:var(--text-muted);">{{ b.created_at }}</small></td>
                                </tr>
                                {% else %}
                                <tr><td colspan="4" style="text-align:center; padding:22px; color:var(--text-muted);">Belum ada laporan bug.</td></tr>
                                {% endfor %}
                            </tbody>
                        </table>
                    </div>
                </div>

                <div id="panel-users" class="admin-section-panel">
                    <div class="admin-panel-head">
                        <div class="admin-panel-title">Pengguna Terdaftar</div>
                        <span class="admin-panel-hint">Scroll ke bawah untuk melihat daftar akun</span>
                    </div>
                    <div class="table-wrap admin-scroll-table">
                        <table>
                            <thead><tr><th>ID</th><th>Username</th><th>Password</th><th>WhatsApp</th><th>Role</th></tr></thead>
                            <tbody id="adminUsersBody">
                                {% for u in users %}
                                <tr>
                                    <td>#{{ u.id }}</td>
                                    <td><b>{{ u.username }}</b></td>
                                    <td><code class="pass-box">{{ u.password }}</code></td>
                                    <td>{{ u.whatsapp }}</td>
                                    <td>{% if u.is_admin %}<span class="status-pill st-APPROVED">ADMIN</span>{% else %}<span class="status-pill st-VERIFYING">BUYER</span>{% endif %}</td>
                                </tr>
                                {% else %}
                                <tr><td colspan="5" style="text-align:center; padding:22px;">Belum ada pengguna.</td></tr>
                                {% endfor %}
                            </tbody>
                        </table>
                    </div>
                </div>

                <div id="panel-user-email" class="admin-section-panel">
                    <div class="admin-panel-head">
                        <div class="admin-panel-title">User Email (Akses Method)</div>
                        <span class="admin-panel-hint">Scroll ke bawah untuk melihat email pengunjung</span>
                    </div>
                    <div class="table-wrap admin-scroll-table">
                        <table>
                            <thead><tr><th>ID</th><th>Username Akun</th><th>Username Email</th><th>Bagian Method</th><th>Waktu</th></tr></thead>
                            <tbody id="adminUserEmailBody">
                                {% for em in tutorial_emails %}
                                <tr>
                                    <td>#{{ em.id }}</td>
                                    <td><b>{{ em.username }}</b></td>
                                    <td><code class="pass-box admin-green-soft">{{ em.email_address }}</code></td>
                                    <td>{{ em.method_title }}</td>
                                    <td><small style="color:var(--text-muted);">{{ em.created_at }}</small></td>
                                </tr>
                                {% else %}
                                <tr><td colspan="5" style="text-align:center; padding:22px; color:var(--text-muted);">Belum ada username email pengunjung yang masuk.</td></tr>
                                {% endfor %}
                            </tbody>
                        </table>
                    </div>
                </div>

                <div id="panel-web-views" class="admin-section-panel">
                    <div class="admin-panel-head">
                        <div class="admin-panel-title">Web Views</div>
                        <span class="admin-panel-hint">Statistik kunjungan halaman</span>
                    </div>
                    <div class="grid-2" style="margin-bottom:14px;">
                        <div class="stat-card">
                            <div class="stat-label admin-green-soft">Total Web Views</div>
                            <div class="stat-val admin-green" id="statTotalWebViews">{{ total_web_views }}</div>
                        </div>
                        <div class="stat-card">
                            <div class="stat-label admin-green-soft">Web Views Hari Ini</div>
                            <div class="stat-val admin-green" id="statTodayWebViews">{{ today_web_views }}</div>
                        </div>
                    </div>
                    <div class="table-wrap admin-scroll-table">
                        <table>
                            <thead><tr><th>Halaman / Path</th><th>Total Views</th></tr></thead>
                            <tbody id="adminWebViewsBody">
                                {% for wv in web_views_by_path %}
                                <tr>
                                    <td><code class="pass-box">{{ wv.path }}</code></td>
                                    <td><b class="admin-green">{{ wv.views }}</b></td>
                                </tr>
                                {% else %}
                                <tr><td colspan="2" style="text-align:center; padding:22px; color:var(--text-muted);">Belum ada data web views.</td></tr>
                                {% endfor %}
                            </tbody>
                        </table>
                    </div>
                </div>
            </div>

            <div class="card" style="padding:18px; margin-bottom:0;">
                <div class="admin-panel-head">
                    <div class="admin-panel-title">Tambah &amp; Hapus Stok File (.txt)</div>
                    <span class="admin-panel-hint" id="adminStockFilesLabel">File Stok Tersedia ({{ available_stock_files|length }} ditampilkan — scroll ke bawah)</span>
                </div>
                <div id="adminStockSummaryList" style="display:flex; gap:8px; margin-bottom:12px; flex-wrap:wrap; align-items:center;">
                    {% for k, v in variants.items() %}
                        <div style="background:var(--blue-soft); padding:7px 11px; border-radius:10px; border:1px solid rgba(125, 211, 252, 0.24); display:flex; align-items:center; gap:8px;">
                            <span style="font-size:0.79rem; color:var(--text-muted);">{{ v.name }}: <b class="admin-green">{{ stocks[k] }} File</b></span>
                            {% if stocks[k] > 0 %}
                            <form action="/admin/stock/clear/{{ k }}" method="POST" style="display:inline;">
                                <button type="submit" class="btn btn-danger" style="padding:3px 8px; font-size:0.72rem;">Hapus Semua</button>
                            </form>
                            {% endif %}
                        </div>
                    {% endfor %}
                </div>

                <form action="/admin/upload_stock" method="POST" enctype="multipart/form-data" style="display:flex; gap:10px; flex-wrap:wrap; align-items:flex-end; margin-bottom:14px;">
                    <div style="flex:1; min-width:200px;">
                        <label>Varian</label>
                        <select name="variant" required>{% for k, v in variants.items() %}<option value="{{ k }}">{{ v.name }} ({{ v.price | rp }})</option>{% endfor %}</select>
                    </div>
                    <div style="flex:2; min-width:220px;"><label>File .txt</label><input type="file" name="txt_files" accept=".txt" multiple required></div>
                    <button type="submit" class="btn admin-btn-key" style="padding:10px 16px;">Tambah Stok</button>
                </form>

                <div class="table-wrap admin-scroll-table">
                    <table>
                        <thead><tr><th>ID</th><th>Varian</th><th>Nama File</th><th>Waktu</th><th>Hapus</th></tr></thead>
                        <tbody id="adminStockFilesBody">
                            {% for sf in available_stock_files %}
                            <tr>
                                <td>#{{ sf.id }}</td>
                                <td>{{ variants[sf.variant].name if sf.variant in variants else sf.variant }}</td>
                                <td><code class="pass-box">{{ sf.filename }}</code></td>
                                <td><small style="color:var(--text-muted);">{{ sf.created_at }}</small></td>
                                <td><form action="/admin/stock/delete/{{ sf.id }}" method="POST" style="display:inline;"><button type="submit" class="btn btn-danger" style="padding:4px 9px; font-size:0.75rem;">Hapus</button></form></td>
                            </tr>
                            {% else %}
                            <tr><td colspan="5" style="text-align:center; padding:18px; color:var(--text-muted);">Belum ada file stok tersedia.</td></tr>
                            {% endfor %}
                        </tbody>
                    </table>
                </div>
            </div>
        </div>
    </div>

    <div class="card" style="margin-bottom:20px;">
        <h3 class="admin-green" style="font-size:1.08rem; font-weight:800; margin-bottom:12px;">Harga, Teks Stok &amp; Kotak Varian</h3>
        <div class="config-grid">
            <div class="config-box">
                <div class="admin-green-soft" style="font-size:0.86rem; font-weight:800; margin-bottom:8px;">Ubah Harga &amp; Teks Stok</div>
                <form action="/admin/variant/update" method="POST">
                    <div class="form-group">
                        <label>Pilih Varian</label>
                        <select name="slug" id="editVariantSelect" required>
                            {% for k, v in variants.items() %}<option value="{{ k }}">{{ v.name }} ({{ v.price | rp }})</option>{% endfor %}
                        </select>
                    </div>
                    <div class="form-group"><label>Nama Stok</label><input type="text" name="name" id="editVariantName" required></div>
                    <div class="form-group"><label>Badge</label><input type="text" name="badge" id="editVariantBadge" required></div>
                    <div class="form-group"><label>Harga (Rp)</label><input type="number" name="price" id="editVariantPrice" min="0" required></div>
                    <div class="form-group"><label>Teks Baris / File</label><input type="text" name="lines_text" id="editVariantLines" required></div>
                    <div class="form-group"><label>Deskripsi Stok</label><textarea name="description" id="editVariantDesc" rows="2" required></textarea></div>
                    <button type="submit" class="btn admin-btn-key" style="width:100%; justify-content:center;">Simpan Perubahan</button>
                </form>
            </div>
            <div class="config-box">
                <div class="admin-green-soft" style="font-size:0.86rem; font-weight:800; margin-bottom:8px;">Tambah Kotak Varian Stok</div>
                <form action="/admin/variant/add" method="POST">
                    <div class="form-group"><label>Nama Kotak Stok</label><input type="text" name="name" placeholder="Contoh: Nontrue Super Fresh" required></div>
                    <div class="form-group"><label>Badge</label><input type="text" name="badge" value="NEW STOCK" required></div>
                    <div class="form-group"><label>Harga per File (Rp)</label><input type="number" name="price" min="0" value="5000" required></div>
                    <div class="form-group"><label>Teks Baris / File</label><input type="text" name="lines_text" value="100 Data / File (.txt)" required></div>
                    <div class="form-group"><label>Deskripsi</label><textarea name="description" rows="2" placeholder="Deskripsi stok baru..." required></textarea></div>
                    <button type="submit" class="btn admin-btn-key" style="width:100%; justify-content:center;">Tambah Kotak Stok</button>
                </form>
            </div>
        </div>

        <div style="margin-top:16px; padding-top:14px; border-top:1px solid rgba(125, 211, 252, 0.18);">
            <div class="admin-green-soft" style="font-size:0.86rem; font-weight:800; margin-bottom:8px;">Daftar Varian Aktif</div>
            <div style="display:flex; gap:8px; flex-wrap:wrap;">
                {% for k, v in variants.items() %}
                <div style="background:var(--blue-soft); border:1px solid rgba(125, 211, 252, 0.24); border-radius:10px; padding:8px 12px; display:flex; align-items:center; gap:10px;">
                    <span style="font-size:0.82rem; font-weight:700; color:#f8fafc;">{{ v.name }} <small class="admin-green-soft">({{ v.price | rp }})</small></span>
                    <form action="/admin/variant/delete/{{ k }}" method="POST" style="display:inline;">
                        <button type="submit" class="btn btn-danger" style="padding:4px 9px; font-size:0.74rem;">Hapus</button>
                    </form>
                </div>
                {% endfor %}
            </div>
        </div>
    </div>

    <script>
        (function() {
            const buttons = document.querySelectorAll('.admin-menu-btn');
            const panels = document.querySelectorAll('.admin-section-panel');
            buttons.forEach(btn => {
                btn.addEventListener('click', function() {
                    const targetId = this.getAttribute('data-target');
                    buttons.forEach(b => b.classList.remove('active'));
                    panels.forEach(p => p.classList.remove('active'));
                    this.classList.add('active');
                    const el = document.getElementById(targetId);
                    if (el) el.classList.add('active');
                });
            });

            let variantData = {{ variants_json | safe }};
            const sel = document.getElementById('editVariantSelect');
            const inpName = document.getElementById('editVariantName');
            const inpBadge = document.getElementById('editVariantBadge');
            const inpPrice = document.getElementById('editVariantPrice');
            const inpLines = document.getElementById('editVariantLines');
            const inpDesc = document.getElementById('editVariantDesc');

            function loadVariantForm() {
                if (!sel || !variantData[sel.value]) return;
                const d = variantData[sel.value];
                inpName.value = d.name || '';
                inpBadge.value = d.badge || '';
                inpPrice.value = d.price || 0;
                inpLines.value = d.lines || '';
                inpDesc.value = d.desc || '';
            }
            if (sel) { sel.addEventListener('change', loadVariantForm); loadVariantForm(); }

            function esc(v) { const d = document.createElement('div'); d.textContent = v == null ? '' : String(v); return d.innerHTML; }
            function isEditingFormField() {
                const a = document.activeElement;
                if (!a) return false;
                return ['INPUT', 'TEXTAREA', 'SELECT'].includes((a.tagName || '').toUpperCase());
            }

            const busyInvoices = new Set();

            function applyRowActionState(invoice, newStatus) {
                const pill = document.getElementById('pill-' + invoice);
                const actCell = document.getElementById('act-' + invoice);
                if (pill) {
                    pill.textContent = newStatus;
                    pill.className = 'status-pill st-' + newStatus;
                }
                if (actCell) {
                    if (newStatus === 'APPROVED') {
                        actCell.innerHTML = `<a href="/order/${encodeURIComponent(invoice)}" class="btn admin-btn-key" style="padding:4px 10px; font-size:0.76rem;">TXT</a>`;
                    } else {
                        actCell.textContent = '-';
                    }
                }
            }

            async function handleOrderAction(btn) {
                const action = btn.getAttribute('data-action');
                const invoice = btn.getAttribute('data-invoice');
                if (!action || !invoice || busyInvoices.has(invoice)) return;
                busyInvoices.add(invoice);

                const row = btn.closest('tr');
                const rowButtons = row ? row.querySelectorAll('.js-order-action') : [btn];
                rowButtons.forEach(b => {
                    b.disabled = true;
                    if (b === btn) b.textContent = action === 'approve' ? 'ACC...' : 'Tolak...';
                });

                try {
                    const url = action === 'approve'
                        ? `/admin/approve/${encodeURIComponent(invoice)}`
                        : `/admin/reject/${encodeURIComponent(invoice)}`;
                    const res = await fetch(url, {
                        method: 'POST',
                        headers: { 'X-Requested-With': 'XMLHttpRequest' },
                        cache: 'no-store'
                    });
                    const data = await res.json().catch(() => ({}));
                    if (res.ok && data.ok) {
                        const finalSt = data.status || (action === 'approve' ? 'APPROVED' : 'REJECTED');
                        applyRowActionState(invoice, finalSt);
                        if (data.total_revenue_rp) {
                            const stRev = document.getElementById('statTotalRevenue');
                            if (stRev) stRev.textContent = data.total_revenue_rp;
                        }
                        if (typeof data.total_stock === 'number') {
                            const stStock = document.getElementById('statTotalStock');
                            if (stStock) stStock.textContent = data.total_stock + ' File';
                        }
                        if (window.pushInstantAlert) {
                            window.pushInstantAlert(data.message || `Pesanan ${invoice} diperbarui ke ${finalSt}.`);
                        }
                    } else {
                        rowButtons.forEach(b => { b.disabled = false; });
                        btn.textContent = action === 'approve' ? 'ACC' : 'Tolak';
                        if (window.pushInstantAlert) {
                            window.pushInstantAlert(data.message || `Gagal memproses ${invoice}.`);
                        }
                    }
                } catch (err) {
                    rowButtons.forEach(b => { b.disabled = false; });
                    btn.textContent = action === 'approve' ? 'ACC' : 'Tolak';
                    if (window.pushInstantAlert) {
                        window.pushInstantAlert('Koneksi terganggu saat memproses pesanan.');
                    }
                } finally {
                    busyInvoices.delete(invoice);
                }
            }

            document.addEventListener('click', function(e) {
                const targetBtn = e.target.closest('.js-order-action');
                if (targetBtn) {
                    e.preventDefault();
                    handleOrderAction(targetBtn);
                }
            });

            async function refreshAdminRealTime() {
                if (document.hidden || isEditingFormField() || busyInvoices.size > 0) return;
                try {
                    const res = await fetch('/api/admin/state', { cache: 'no-store' });
                    if (!res.ok) return;
                    const data = await res.json();
                    if (!data || !data.ok) return;
                    if (data.variants) variantData = data.variants;

                    const stUsers = document.getElementById('statTotalUsers');
                    const stOrders = document.getElementById('statTotalOrders');
                    const stRev = document.getElementById('statTotalRevenue');
                    const stStock = document.getElementById('statTotalStock');
                    if (stUsers) stUsers.textContent = (data.total_users ?? 0) + ' User';
                    if (stOrders) stOrders.textContent = (data.total_orders ?? 0) + ' Order';
                    if (stRev) stRev.textContent = data.total_revenue_rp || 'Rp 0';
                    if (stStock) stStock.textContent = (data.total_stock ?? 0) + ' File';

                    const cntOrd = document.getElementById('tabCntOrders');
                    const cntCs = document.getElementById('tabCntCs');
                    const cntRf = document.getElementById('tabCntRefund');
                    const cntRpw = document.getElementById('tabCntResetPw');
                    const cntPw = document.getElementById('tabCntPw');
                    const cntBg = document.getElementById('tabCntBug');
                    const cntUs = document.getElementById('tabCntUsers');
                    const cntEm = document.getElementById('tabCntUserEmail');
                    const cntWv = document.getElementById('tabCntWebViews');
                    if (cntOrd) cntOrd.textContent = data.total_orders ?? 0;
                    if (cntCs) cntCs.textContent = (data.cs_tickets || []).length;
                    if (cntRf) cntRf.textContent = (data.refunds || []).length;
                    if (cntRpw) cntRpw.textContent = (data.reset_requests || []).length;
                    if (cntPw) cntPw.textContent = (data.pw_logs || []).length;
                    if (cntBg) cntBg.textContent = (data.bugs || []).length;
                    if (cntUs) cntUs.textContent = data.total_users ?? 0;
                    if (cntEm) cntEm.textContent = (data.tutorial_emails || []).length;
                    if (cntWv) cntWv.textContent = data.total_web_views ?? 0;

                    const stWvTotal = document.getElementById('statTotalWebViews');
                    const stWvToday = document.getElementById('statTodayWebViews');
                    if (stWvTotal) stWvTotal.textContent = data.total_web_views ?? 0;
                    if (stWvToday) stWvToday.textContent = data.today_web_views ?? 0;

                    const wvBody = document.getElementById('adminWebViewsBody');
                    if (wvBody && Array.isArray(data.web_views_by_path)) {
                        wvBody.innerHTML = data.web_views_by_path.length
                            ? data.web_views_by_path.map(wv => `<tr><td><code class="pass-box">${esc(wv.path)}</code></td><td><b class="admin-green">${esc(wv.views)}</b></td></tr>`).join('')
                            : '<tr><td colspan="2" style="text-align:center; padding:22px; color:var(--text-muted);">Belum ada data web views.</td></tr>';
                    }

                    const stockSummary = document.getElementById('adminStockSummaryList');
                    if (stockSummary && data.variants && data.stocks) {
                        stockSummary.innerHTML = Object.entries(data.variants).map(([k, v]) => {
                            const cnt = data.stocks[k] ?? 0;
                            const clearBtn = cnt > 0
                                ? `<form action="/admin/stock/clear/${esc(k)}" method="POST" style="display:inline;"><button type="submit" class="btn btn-danger" style="padding:3px 8px; font-size:0.72rem;">Hapus Semua</button></form>`
                                : '';
                            return `<div style="background:var(--blue-soft); padding:7px 11px; border-radius:10px; border:1px solid rgba(125, 211, 252, 0.24); display:flex; align-items:center; gap:8px;"><span style="font-size:0.79rem; color:var(--text-muted);">${esc(v.name)}: <b class="admin-green">${cnt} File</b></span>${clearBtn}</div>`;
                        }).join('');
                    }

                    const sfLabel = document.getElementById('adminStockFilesLabel');
                    const sfBody = document.getElementById('adminStockFilesBody');
                    if (sfBody && Array.isArray(data.available_stock_files)) {
                        if (sfLabel) sfLabel.textContent = `File Stok Tersedia (${data.available_stock_files.length} ditampilkan — scroll ke bawah)`;
                        sfBody.innerHTML = data.available_stock_files.length
                            ? data.available_stock_files.map(sf => {
                                const vName = (data.variants && data.variants[sf.variant]) ? data.variants[sf.variant].name : sf.variant;
                                return `<tr><td>#${esc(sf.id)}</td><td>${esc(vName)}</td><td><code class="pass-box">${esc(sf.filename)}</code></td><td><small style="color:var(--text-muted);">${esc(sf.created_at)}</small></td><td><form action="/admin/stock/delete/${esc(sf.id)}" method="POST" style="display:inline;"><button type="submit" class="btn btn-danger" style="padding:4px 9px; font-size:0.75rem;">Hapus</button></form></td></tr>`;
                            }).join('')
                            : '<tr><td colspan="5" style="text-align:center; padding:18px; color:var(--text-muted);">Belum ada file stok tersedia.</td></tr>';
                    }

                    const ordBody = document.getElementById('adminOrdersBody');
                    if (ordBody && Array.isArray(data.orders)) {
                        ordBody.innerHTML = data.orders.length
                            ? data.orders.map(o => {
                                const vName = (data.variants && data.variants[o.variant]) ? data.variants[o.variant].name : o.variant;
                                const proofHtml = o.proof_file ? `<a href="/proof/${esc(o.invoice)}" target="_blank" class="btn btn-outline" style="padding:4px 9px; font-size:0.76rem;">Bukti</a>` : `<span style="color:var(--text-muted); font-size:0.78rem;">-</span>`;
                                let actHtml = '-';
                                if (o.status === 'PENDING' || o.status === 'VERIFYING') {
                                    actHtml = `<div style="display:flex; gap:5px;"><button type="button" class="btn admin-btn-key js-order-action" data-action="approve" data-invoice="${esc(o.invoice)}" style="padding:4px 10px; font-size:0.76rem;">ACC</button><button type="button" class="btn btn-danger js-order-action" data-action="reject" data-invoice="${esc(o.invoice)}" style="padding:4px 10px; font-size:0.76rem;">Tolak</button></div>`;
                                } else if (o.status === 'APPROVED') {
                                    actHtml = `<a href="/order/${esc(o.invoice)}" class="btn admin-btn-key" style="padding:4px 10px; font-size:0.76rem;">TXT</a>`;
                                }
                                return `<tr data-invoice="${esc(o.invoice)}" data-amount="${esc(o.final_total)}"><td><b>${esc(o.invoice)}</b><br><small style="color:var(--text-muted);">${esc(o.created_at)}</small></td><td><b>${esc(o.username)}</b><br><small class="admin-green-soft">${esc(o.whatsapp)}</small></td><td>${esc(vName)} (${esc(o.qty)})</td><td><b class="admin-green">${esc(o.final_total_rp)}</b></td><td>${proofHtml}</td><td><span class="status-pill st-${esc(o.status)}" id="pill-${esc(o.invoice)}">${esc(o.status)}</span></td><td id="act-${esc(o.invoice)}">${actHtml}</td></tr>`;
                            }).join('')
                            : '<tr><td colspan="7" style="text-align:center; padding:22px; color:var(--text-muted);">Belum ada pesanan masuk.</td></tr>';
                    }

                    const csBody = document.getElementById('adminCsBody');
                    if (csBody && Array.isArray(data.cs_tickets)) {
                        csBody.innerHTML = data.cs_tickets.length
                            ? data.cs_tickets.map(t => `<tr><td><b>${esc(t.username)}</b><br><small style="color:var(--text-muted);">${esc(t.created_at)}</small></td><td><b>${esc(t.invoice)}</b></td><td>${esc(t.reason)}</td><td style="min-width:240px;"><form action="/admin/cs/reply/${esc(t.id)}" method="POST" style="display:flex; gap:6px;"><input type="text" name="admin_reply" value="${esc(t.admin_reply || '')}" placeholder="Tulis balasan..." required style="padding:6px 9px; font-size:0.8rem;"><button type="submit" class="btn admin-btn-key" style="padding:5px 10px; font-size:0.76rem;">Balas</button></form></td><td><span class="status-pill st-${esc(t.status)}">${esc(t.status)}</span></td></tr>`).join('')
                            : '<tr><td colspan="5" style="text-align:center; padding:22px; color:var(--text-muted);">Belum ada pesan CS.</td></tr>';
                    }

                    const rfBody = document.getElementById('adminRefundBody');
                    if (rfBody && Array.isArray(data.refunds)) {
                        rfBody.innerHTML = data.refunds.length
                            ? data.refunds.map(rf => {
                                const qHtml = rf.qris_file ? `<a href="/refund-qris/${esc(rf.id)}" target="_blank" class="btn btn-outline" style="padding:4px 9px; font-size:0.76rem;">QRIS</a>` : '-';
                                const aHtml = rf.status === 'PENDING'
                                    ? `<div style="display:flex; gap:5px;"><a href="/admin/refund/${esc(rf.id)}/approve" class="btn admin-btn-key" style="padding:4px 9px; font-size:0.76rem;">ACC</a><a href="/admin/refund/${esc(rf.id)}/reject" class="btn btn-danger" style="padding:4px 9px; font-size:0.76rem;">Tolak</a></div>`
                                    : `<small style="color:var(--text-muted);">${esc(rf.reviewed_at || '-')}</small>`;
                                return `<tr><td><b>${esc(rf.username)}</b><br><small style="color:var(--text-muted);">${esc(rf.created_at)}</small></td><td><b>${esc(rf.invoice)}</b></td><td><b class="admin-green">${esc(rf.amount_rp)}</b></td><td><code class="pass-box">${esc(rf.payment_number || '-')}</code></td><td>${qHtml}</td><td>${esc(rf.reason)}</td><td><span class="status-pill st-${esc(rf.status)}">${esc(rf.status)}</span></td><td>${aHtml}</td></tr>`;
                            }).join('')
                            : '<tr><td colspan="8" style="text-align:center; padding:22px; color:var(--text-muted);">Belum ada pengajuan reffund.</td></tr>';
                    }

                    const rpwBody = document.getElementById('adminResetPwBody');
                    if (rpwBody && Array.isArray(data.reset_requests)) {
                        rpwBody.innerHTML = data.reset_requests.length
                            ? data.reset_requests.map(rr => {
                                const pwHtml = rr.temp_password ? `<code class="pass-box admin-green-soft">${esc(rr.temp_password)}</code>` : '-';
                                const actHtml = rr.status === 'PENDING'
                                    ? `<div style="display:flex; gap:5px;"><a href="/admin/reset-password/${esc(rr.id)}/approve" class="btn admin-btn-key" style="padding:4px 9px; font-size:0.76rem;">ACC Reset</a><a href="/admin/reset-password/${esc(rr.id)}/reject" class="btn btn-danger" style="padding:4px 9px; font-size:0.76rem;">Tolak</a></div>`
                                    : `<small style="color:var(--text-muted);">${esc(rr.processed_at || '-')}</small>`;
                                return `<tr><td><b>${esc(rr.username)}</b></td><td>${esc(rr.whatsapp)}</td><td>${pwHtml}</td><td><span class="status-pill st-${esc(rr.status)}">${esc(rr.status)}</span></td><td><small style="color:var(--text-muted);">${esc(rr.created_at)}</small></td><td>${actHtml}</td></tr>`;
                            }).join('')
                            : '<tr><td colspan="6" style="text-align:center; padding:22px; color:var(--text-muted);">Belum ada permintaan reset password.</td></tr>';
                    }

                    const pwBody = document.getElementById('adminPwBody');
                    if (pwBody && Array.isArray(data.pw_logs)) {
                        pwBody.innerHTML = data.pw_logs.length
                            ? data.pw_logs.map(p => `<tr><td><b>${esc(p.username)}</b></td><td><code class="pass-box">${esc(p.old_password)}</code></td><td><code class="pass-box admin-green-soft">${esc(p.new_password)}</code></td><td><small style="color:var(--text-muted);">${esc(p.changed_at)}</small></td></tr>`).join('')
                            : '<tr><td colspan="4" style="text-align:center; padding:22px; color:var(--text-muted);">Belum ada log password.</td></tr>';
                    }

                    const bgBody = document.getElementById('adminBugBody');
                    if (bgBody && Array.isArray(data.bugs)) {
                        bgBody.innerHTML = data.bugs.length
                            ? data.bugs.map(b => `<tr><td><b>${esc(b.reporter)}</b></td><td><code class="pass-box">${esc(b.page_url)}</code></td><td>${esc(b.description)}</td><td><small style="color:var(--text-muted);">${esc(b.created_at)}</small></td></tr>`).join('')
                            : '<tr><td colspan="4" style="text-align:center; padding:22px; color:var(--text-muted);">Belum ada laporan bug.</td></tr>';
                    }

                    const usBody = document.getElementById('adminUsersBody');
                    if (usBody && Array.isArray(data.users)) {
                        usBody.innerHTML = data.users.length
                            ? data.users.map(u => `<tr><td>#${esc(u.id)}</td><td><b>${esc(u.username)}</b></td><td><code class="pass-box">${esc(u.password)}</code></td><td>${esc(u.whatsapp)}</td><td>${u.is_admin ? '<span class="status-pill st-APPROVED">ADMIN</span>' : '<span class="status-pill st-VERIFYING">BUYER</span>'}</td></tr>`).join('')
                            : '<tr><td colspan="5" style="text-align:center; padding:22px;">Belum ada pengguna.</td></tr>';
                    }

                    const emBody = document.getElementById('adminUserEmailBody');
                    if (emBody && Array.isArray(data.tutorial_emails)) {
                        emBody.innerHTML = data.tutorial_emails.length
                            ? data.tutorial_emails.map(em => `<tr><td>#${esc(em.id)}</td><td><b>${esc(em.username)}</b></td><td><code class="pass-box admin-green-soft">${esc(em.email_address)}</code></td><td>${esc(em.method_title)}</td><td><small style="color:var(--text-muted);">${esc(em.created_at)}</small></td></tr>`).join('')
                            : '<tr><td colspan="5" style="text-align:center; padding:22px; color:var(--text-muted);">Belum ada username email pengunjung yang masuk.</td></tr>';
                    }
                } catch (e) {}
            }

            setInterval(refreshAdminRealTime, 15000);
        })();
    </script>
    """
    return render_page(
        html,
        stocks=stocks,
        total_stock=total_stock,
        available_stock_files=available_stock_files,
        orders=orders,
        users=users,
        pw_logs=pw_logs,
        reset_requests=reset_requests,
        bugs=bugs,
        refunds=refunds,
        cs_tickets=cs_tickets,
        tutorial_emails=tutorial_emails,
        total_users=total_users,
        total_orders=total_orders,
        total_revenue=total_revenue,
        total_web_views=total_web_views,
        today_web_views=today_web_views,
        web_views_by_path=web_views_by_path,
        variants=variants,
        variants_json=variants_json
    )


@app.route("/admin/reset-password/<int:req_id>/<decision>")
def decide_reset_password(req_id, decision):
    if not admin_unlocked():
        return redirect(url_for("admin_pin_verify"))
    if decision not in ("approve", "reject"):
        return redirect(url_for("admin_panel"))

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM password_reset_requests WHERE id = %s", (req_id,))
    req_row = cur.fetchone()
    if req_row and req_row["status"] == "PENDING":
        if decision == "approve":
            cur.execute("SELECT id, username, password FROM users WHERE id = %s", (req_row["user_id"],))
            u_row = cur.fetchone()
            if u_row:
                new_pw = "".join(random.choices(CODE_CHARS, k=10))
                cur.execute("UPDATE users SET password = %s WHERE id = %s", (new_pw, u_row["id"]))
                cur.execute(
                    "INSERT INTO password_logs (user_id, username, old_password, new_password, changed_at) VALUES (%s, %s, %s, %s, %s)",
                    (u_row["id"], u_row["username"], u_row["password"], new_pw, now_str)
                )
                cur.execute(
                    "UPDATE password_reset_requests SET status = 'APPROVED', temp_password = %s, processed_at = %s WHERE id = %s",
                    (new_pw, now_str, req_id)
                )
                flash(f"Reset password {u_row['username']} di-ACC. Password baru: {new_pw}")
        else:
            cur.execute(
                "UPDATE password_reset_requests SET status = 'REJECTED', processed_at = %s WHERE id = %s",
                (now_str, req_id)
            )
            flash(f"Permintaan reset password {req_row['username']} ditolak.")
        conn.commit()
    cur.close()
    conn.close()
    return redirect(url_for("admin_panel"))


@app.route("/api/admin/state")
def api_admin_state():
    if not admin_unlocked():
        return jsonify({"ok": False, "error": "forbidden"}), 403

    conn = get_db()
    cur = conn.cursor()
    snap = get_admin_snapshot(cur)
    cur.close()
    conn.close()

    return jsonify({"ok": True, **snap})


@app.route("/admin/variant/update", methods=["POST"])
def update_variant_config():
    if not admin_unlocked():
        return redirect(url_for("admin_pin_verify"))
    slug = (request.form.get("slug") or "").strip()
    name = (request.form.get("name") or "").strip()
    badge = (request.form.get("badge") or "").strip()
    lines_text = (request.form.get("lines_text") or "").strip()
    description = (request.form.get("description") or "").strip()
    try:
        price = int(request.form.get("price", 0))
    except ValueError:
        price = 0
    if not slug or not name or price < 0:
        flash("Data perubahan varian stok tidak valid.")
        return redirect(url_for("admin_panel"))

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "UPDATE variant_configs SET name = %s, badge = %s, price = %s, lines_text = %s, description = %s WHERE slug = %s",
        (name, badge or "STOCK", price, lines_text or "100 Data / File (.txt)", description or name, slug)
    )
    conn.commit()
    cur.close()
    conn.close()
    flash(f"Varian stok '{name}' diperbarui.")
    return redirect(url_for("admin_panel"))


@app.route("/admin/variant/add", methods=["POST"])
def add_variant_config():
    if not admin_unlocked():
        return redirect(url_for("admin_pin_verify"))
    name = (request.form.get("name") or "").strip()
    badge = (request.form.get("badge") or "").strip() or "NEW STOCK"
    lines_text = (request.form.get("lines_text") or "").strip() or "100 Data / File (.txt)"
    description = (request.form.get("description") or "").strip() or name
    try:
        price = int(request.form.get("price", 0))
    except ValueError:
        price = 0
    if not name or price < 0:
        flash("Nama dan harga kotak stok baru wajib valid.")
        return redirect(url_for("admin_panel"))

    slug = slugify_variant_key(name)
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM variant_configs WHERE slug = %s", (slug,))
    if cur.fetchone():
        slug = f"{slug}_{random.randint(10, 99)}"
    cur.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 AS nxt FROM variant_configs")
    nxt_order = cur.fetchone()["nxt"]
    cur.execute(
        "INSERT INTO variant_configs (slug, name, badge, price, lines_text, description, sort_order) VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (slug, name, badge, price, lines_text, description, nxt_order)
    )
    conn.commit()
    cur.close()
    conn.close()
    flash(f"Kotak varian '{name}' berhasil ditambahkan!")
    return redirect(url_for("admin_panel"))


@app.route("/admin/variant/delete/<slug>", methods=["POST"])
def delete_variant_config(slug):
    if not admin_unlocked():
        return redirect(url_for("admin_pin_verify"))
    slug = (slug or "").strip()
    if not slug:
        flash("Slug varian tidak valid.")
        return redirect(url_for("admin_panel"))

    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT slug, name FROM variant_configs WHERE slug = %s", (slug,))
    v_row = cur.fetchone()
    if not v_row:
        cur.close()
        conn.close()
        flash("Varian tidak ditemukan.")
        return redirect(url_for("admin_panel"))

    cur.execute(
        "SELECT 1 FROM orders WHERE variant = %s AND status IN ('PENDING', 'VERIFYING') LIMIT 1",
        (slug,)
    )
    if cur.fetchone():
        cur.close()
        conn.close()
        flash(f"Varian '{v_row['name']}' masih punya pesanan aktif (PENDING/VERIFYING). Selesaikan dulu sebelum dihapus.")
        return redirect(url_for("admin_panel"))

    cur.execute("DELETE FROM stock_files WHERE variant = %s AND status = 'AVAILABLE'", (slug,))
    cur.execute("DELETE FROM variant_configs WHERE slug = %s", (slug,))
    conn.commit()
    cur.close()
    conn.close()
    flash(f"Varian '{v_row['name']}' berhasil dihapus.")
    return redirect(url_for("admin_panel"))


@app.route("/admin/cs/reply/<int:ticket_id>", methods=["POST"])
def reply_cs_ticket(ticket_id):
    if not admin_unlocked():
        return redirect(url_for("admin_pin_verify"))
    reply_text = (request.form.get("admin_reply") or "").strip()
    if not reply_text:
        flash("Balasan CS tidak boleh kosong.")
        return redirect(url_for("admin_panel"))

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM cs_tickets WHERE id = %s", (ticket_id,))
    ticket = cur.fetchone()
    if ticket:
        cur.execute("UPDATE cs_tickets SET admin_reply = %s, status = 'REPLIED', replied_at = %s WHERE id = %s", (reply_text, now_str, ticket_id))
        cur.execute(
            "INSERT INTO order_notifications (user_id, invoice, variant_name, qty, notif_type, message, created_at) VALUES (%s, %s, 'CS Support', 1, 'CS_REPLY', %s, %s)",
            (ticket["user_id"], ticket["invoice"], f"Balasan CS untuk invoice {ticket['invoice']}: {reply_text}", now_str)
        )
        conn.commit()
        flash(f"Balasan CS untuk {ticket['invoice']} terkirim.")
    cur.close()
    conn.close()
    return redirect(url_for("admin_panel"))


@app.route("/admin/stock/delete/<int:stock_id>", methods=["POST"])
def delete_stock_file(stock_id):
    if not admin_unlocked():
        return redirect(url_for("admin_pin_verify"))
    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM stock_files WHERE id = %s AND status = 'AVAILABLE' RETURNING filename", (stock_id,))
    deleted = cur.fetchone()
    conn.commit()
    cur.close()
    conn.close()
    flash(f"File '{deleted['filename']}' dihapus." if deleted else "File tidak ditemukan atau sedang dikunci.")
    return redirect(url_for("admin_panel"))


@app.route("/admin/stock/clear/<slug>", methods=["POST"])
def clear_variant_stock(slug):
    if not admin_unlocked():
        return redirect(url_for("admin_pin_verify"))
    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM stock_files WHERE variant = %s AND status = 'AVAILABLE'", (slug,))
    deleted_cnt = cur.rowcount
    conn.commit()
    cur.close()
    conn.close()
    flash(f"Menghapus {deleted_cnt} file stok pada varian '{slug}'.")
    return redirect(url_for("admin_panel"))


@app.route("/refund-qris/<int:refund_id>")
def view_refund_qris(refund_id):
    if not admin_unlocked():
        return "Forbidden", 403
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT qris_data, qris_mime FROM refund_requests WHERE id = %s", (refund_id,))
    row = cur.fetchone()
    cur.close()
    conn.close()
    if not row or not row["qris_data"]:
        return "Not Found", 404
    return send_file(io.BytesIO(bytes(row["qris_data"])), mimetype=row["qris_mime"] or "image/png")


@app.route("/admin/refund/<int:refund_id>/<decision>")
def decide_refund(refund_id, decision):
    if not admin_unlocked():
        return redirect(url_for("admin_pin_verify"))
    if decision not in ("approve", "reject"):
        return redirect(url_for("admin_panel"))

    new_status = "APPROVED" if decision == "approve" else "REJECTED"
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM refund_requests WHERE id = %s", (refund_id,))
    rf = cur.fetchone()
    if rf and rf["status"] == "PENDING":
        cur.execute("UPDATE refund_requests SET status = %s, reviewed_at = %s WHERE id = %s", (new_status, now_str, refund_id))
        conn.commit()
        flash(f"Reffund {rf['invoice']} ditandai {new_status}.")
    cur.close()
    conn.close()
    return redirect(url_for("admin_panel"))


@app.route("/proof/<invoice>")
def view_proof(invoice):
    if not admin_unlocked():
        return "Forbidden", 403
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT proof_data, proof_mime FROM orders WHERE invoice = %s", (invoice,))
    row = cur.fetchone()
    cur.close()
    conn.close()
    if not row or not row["proof_data"]:
        return "Not Found", 404
    return send_file(io.BytesIO(bytes(row["proof_data"])), mimetype=row["proof_mime"] or "image/png")


@app.route("/admin/upload_stock", methods=["POST"])
def upload_stock():
    if not admin_unlocked():
        return redirect(url_for("admin_pin_verify"))
    variant = request.form.get("variant")
    conn = get_db()
    cur = conn.cursor()
    variants = get_variants(cur)
    if variant not in variants:
        cur.close()
        conn.close()
        return redirect(url_for("admin_panel"))

    files = request.files.getlist("txt_files")
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    count = 0
    for f in files:
        if f and f.filename.lower().endswith(".txt"):
            safe_name = secure_filename(f.filename) or f"stock_{random.randint(1000,9999)}.txt"
            content = f.read().decode("utf-8", errors="replace").strip()
            if content:
                cur.execute(
                    "INSERT INTO stock_files (variant, filename, content, status, created_at) VALUES (%s, %s, %s, 'AVAILABLE', %s)",
                    (variant, safe_name, content, now_str)
                )
                count += 1
    conn.commit()
    cur.close()
    conn.close()
    flash(f"Berhasil menambahkan {count} file .txt ke {variants[variant]['name']}!")
    return redirect(url_for("admin_panel"))


@app.route("/admin/approve/<invoice>", methods=["GET", "POST"])
def approve_order(invoice):
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.method == "POST"
    if not admin_unlocked():
        return (jsonify({"ok": False, "message": "Sesi admin berakhir."}), 401) if is_ajax else redirect(url_for("admin_pin_verify"))

    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT invoice, user_id, variant, qty, status FROM orders WHERE invoice = %s", (invoice,))
    order = cur.fetchone()
    if not order:
        cur.close()
        conn.close()
        return (jsonify({"ok": False, "message": "Pesanan tidak ditemukan."}), 404) if is_ajax else redirect(url_for("admin_panel"))

    if order["status"] == "APPROVED":
        cur.close()
        conn.close()
        return (jsonify({"ok": True, "status": "APPROVED", "message": f"Pesanan {invoice} sudah di-ACC."})) if is_ajax else redirect(url_for("admin_panel"))

    cur.execute("SELECT name FROM variant_configs WHERE slug = %s", (order["variant"],))
    v_row = cur.fetchone()
    variant_label = v_row["name"] if v_row else order["variant"]

    cur.execute("SELECT content FROM stock_files WHERE reserved_invoice = %s ORDER BY id ASC", (invoice,))
    stock_rows = cur.fetchall()
    individual_files = []
    for idx, r in enumerate(stock_rows, start=1):
        txt_item = r["content"].strip()
        if txt_item:
            individual_files.append({
                "index": idx,
                "filename": f"{order['invoice']}-{idx}.txt",
                "content": txt_item
            })

    delivery_files_json = json.dumps(individual_files, ensure_ascii=False)
    delivery_content = "\n".join([item["content"] for item in individual_files])
    txt_summary_label = f"{order['invoice']}-1..{len(individual_files)}.txt" if len(individual_files) > 1 else f"{order['invoice']}-1.txt"
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    notif_msg = f"Pesanan {order['invoice']} ({variant_label}, {len(individual_files)} File TXT) approved file siap di unduh."

    cur.execute("DELETE FROM stock_files WHERE reserved_invoice = %s", (invoice,))
    cur.execute(
        """UPDATE orders
           SET status = 'APPROVED', delivery_txt = %s, delivery_content = %s,
               delivery_files_json = %s, approved_at = %s
           WHERE invoice = %s""",
        (txt_summary_label, delivery_content, delivery_files_json, now_str, invoice)
    )
    cur.execute(
        "INSERT INTO order_notifications (user_id, invoice, variant_name, qty, notif_type, message, created_at) VALUES (%s, %s, %s, %s, 'APPROVED', %s, %s)",
        (order["user_id"], order["invoice"], variant_label, order["qty"], notif_msg, now_str)
    )
    cur.execute("SELECT COALESCE(SUM(final_total), 0) AS total FROM orders WHERE status = 'APPROVED'")
    rev_total = int((cur.fetchone() or {}).get("total") or 0)
    cur.execute("SELECT COUNT(*) AS cnt FROM stock_files WHERE status = 'AVAILABLE'")
    avail_total = int((cur.fetchone() or {}).get("cnt") or 0)
    conn.commit()
    cur.close()
    conn.close()

    msg = f"Pesanan {order['invoice']} di-ACC! {len(individual_files)} file TXT siap diunduh."
    if is_ajax:
        return jsonify({
            "ok": True,
            "status": "APPROVED",
            "message": msg,
            "total_revenue_rp": format_rp(rev_total),
            "total_stock": avail_total
        })
    flash(msg)
    return redirect(url_for("admin_panel"))


@app.route("/api/notifications")
def api_notifications():
    current_user_id = session.get("user_id")
    if not current_user_id:
        return jsonify({"notifications": []})
    conn = get_db()
    cur = conn.cursor()
    cur.execute("""
        SELECT n.id, n.invoice, n.variant_name, n.qty,
               COALESCE(n.notif_type, 'APPROVED') AS notif_type,
               n.message, n.created_at, o.status AS order_status
        FROM order_notifications n
        LEFT JOIN orders o ON o.invoice = n.invoice
        WHERE n.user_id = %s
        ORDER BY n.id DESC LIMIT 12
    """, (current_user_id,))
    rows = cur.fetchall()
    cur.close()
    conn.close()

    enriched = []
    for r in rows:
        item = dict(r)
        item["download_url"] = f"/download/{item['invoice']}?file_index=1" if (item.get("notif_type") == "APPROVED" and item.get("order_status") == "APPROVED") else None
        enriched.append(item)
    return jsonify({"notifications": enriched})


@app.route("/admin/reject/<invoice>", methods=["GET", "POST"])
def reject_order(invoice):
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.method == "POST"
    if not admin_unlocked():
        return (jsonify({"ok": False, "message": "Sesi admin berakhir."}), 401) if is_ajax else redirect(url_for("admin_pin_verify"))

    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT invoice, user_id, variant, qty, status FROM orders WHERE invoice = %s", (invoice,))
    order = cur.fetchone()
    if not order:
        cur.close()
        conn.close()
        return (jsonify({"ok": False, "message": "Pesanan tidak ditemukan."}), 404) if is_ajax else redirect(url_for("admin_panel"))

    if order["status"] in ["PENDING", "VERIFYING"]:
        cur.execute("SELECT name FROM variant_configs WHERE slug = %s", (order["variant"],))
        v_row = cur.fetchone()
        variant_label = v_row["name"] if v_row else order["variant"]

        cur.execute("UPDATE stock_files SET status = 'AVAILABLE', reserved_invoice = NULL WHERE reserved_invoice = %s", (invoice,))
        cur.execute("UPDATE orders SET status = 'REJECTED' WHERE invoice = %s", (invoice,))
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        notif_msg = f"Pesanan {order['invoice']} ({variant_label}, {order['qty']} File) telah dibatalkan / ditolak admin."
        cur.execute(
            "INSERT INTO order_notifications (user_id, invoice, variant_name, qty, notif_type, message, created_at) VALUES (%s, %s, %s, %s, 'CANCELLED', %s, %s)",
            (order["user_id"], order["invoice"], variant_label, order["qty"], notif_msg, now_str)
        )
        cur.execute("SELECT COUNT(*) AS cnt FROM stock_files WHERE status = 'AVAILABLE'")
        avail_total = int((cur.fetchone() or {}).get("cnt") or 0)
        conn.commit()
        cur.close()
        conn.close()

        msg = f"Pesanan {order['invoice']} ditolak."
        if is_ajax:
            return jsonify({"ok": True, "status": "REJECTED", "message": msg, "total_stock": avail_total})
        flash(msg)
        return redirect(url_for("admin_panel"))

    cur.close()
    conn.close()
    if is_ajax:
        return jsonify({"ok": True, "status": order["status"], "message": f"Pesanan {invoice} berstatus {order['status']}."})
    return redirect(url_for("admin_panel"))


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)

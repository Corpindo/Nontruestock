import os
import re
import io
import time
import json
import random
import zipfile
from collections import defaultdict
from datetime import datetime, timedelta
from urllib.parse import urlparse
from flask import Flask, request, redirect, url_for, session, send_file, render_template_string, flash, jsonify
from werkzeug.utils import secure_filename
import psycopg
from psycopg.rows import dict_row

app = Flask(__name__)
app.secret_key = os.environ.get('NONTRUE_SECRET_KEY') or 'nontruestock-secret-key-2026-change-me'
app.config['MAX_CONTENT_LENGTH'] = 10 * 1024 * 1024

ADMIN_USER = (os.environ.get('NONTRUE_ADMIN_USER') or 'corpindoshop').strip()
ADMIN_DEFAULT_PASS = (os.environ.get('NONTRUE_ADMIN_PASS') or 'AdminPass123').strip()
ADMIN_PIN = (os.environ.get('NONTRUE_ADMIN_PIN') or '123456').strip()
ADMIN_KEY = (os.environ.get('NONTRUE_ADMIN_KEY') or 'NONTRUEADMINKEY').strip()
DATABASE_URL = (os.environ.get('DATABASE_URL') or '').strip()

REQUIRED_FRESH_FILES = 2
PASSWORD_COOLDOWN_DAYS = 7
ALNUM_8_PATTERN = re.compile(r'^[A-Za-z0-9]{8,}$')
IMAGE_EXTS = {'.png', '.jpg', '.jpeg', '.webp'}
IGNORED_VIEW_PREFIXES = ('/static/', '/api/', '/admin', '/proof/', '/refund-qris/', '/download', '/download-all', '/logout')

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
STATIC_DIR = os.path.join(BASE_DIR, 'static')

DEFAULT_VARIANTS = {
    'reguler': {
        'name': 'Nontrue Standar (Fresh)',
        'badge': 'BEST SELLER',
        'price': 4000,
        'lines': '100 Data / File (.txt)',
        'desc': 'Nontrue fresh, 1 file berisi 100 baris data akun. (Tidak valid 100%)'
    },
    'old': {
        'name': 'Nontrue Old (Non Fresh)',
        'badge': 'HEMAT PACK',
        'price': 1000,
        'lines': '100 Data / File (.txt)',
        'desc': 'Nontrue non fresh, 1 file berisi 100 data akun. (Tidak 100% valid)'
    },
    'valid': {
        'name': 'Nontrue all valid (100% valid)',
        'badge': 'PREMIUM CHECKED',
        'price': 8000,
        'lines': '100 Data / File (.txt)',
        'desc': 'Nontrue valid, 1 file berisi 100 data akun. (100% Valid)'
    }
}

CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_rate_buckets = defaultdict(list)

def is_rate_limited(bucket_key, limit=12, window_sec=60):
    now = time.time()
    timestamps = [t for t in _rate_buckets[bucket_key] if now - t < window_sec]
    _rate_buckets[bucket_key] = timestamps
    if len(timestamps) >= limit:
        return True
    timestamps.append(now)
    return False

def get_client_ip():
    forwarded = request.headers.get('X-Forwarded-For', '')
    if forwarded:
        return forwarded.split(',')[0].strip()
    return request.remote_addr or 'unknown'

def get_db():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL belum diatur di Environment Variables.")
    return psycopg.connect(DATABASE_URL, row_factory=dict_row, connect_timeout=4)

def generate_psn_code(cur):
    while True:
        blocks = [''.join(random.choices(CODE_CHARS, k=4)) for _ in range(3)]
        code = f"PSN-{blocks[0]}-{blocks[1]}-{blocks[2]}"
        cur.execute("SELECT 1 FROM orders WHERE invoice = %s", (code,))
        if not cur.fetchone():
            return code

def slugify_variant_key(text):
    slug = re.sub(r'[^a-z0-9]+', '_', (text or '').lower()).strip('_')
    return slug[:32] or f"stok_{random.randint(1000, 9999)}"

def sanitize_gdrive_url(raw_url):
    url = (raw_url or '').strip()
    if not url:
        return ''
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https'):
        return ''
    host = (parsed.netloc or '').lower()
    if host.startswith('www.'):
        host = host[4:]
    if host in ('drive.google.com', 'docs.google.com'):
        return url
    return ''

_db_initialized = False

def init_db():
    global _db_initialized
    if _db_initialized or not DATABASE_URL:
        return
    conn = get_db()
    try:
        cur = conn.cursor()
        cur.execute('''CREATE TABLE IF NOT EXISTS users (
            id SERIAL PRIMARY KEY,
            username TEXT UNIQUE NOT NULL,
            password TEXT NOT NULL,
            whatsapp TEXT NOT NULL,
            is_admin INTEGER DEFAULT 0,
            last_pw_change TEXT
        )''')
        cur.execute('''CREATE TABLE IF NOT EXISTS variant_configs (
            slug TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            badge TEXT NOT NULL,
            price INTEGER NOT NULL,
            lines_text TEXT NOT NULL,
            description TEXT NOT NULL,
            sort_order INTEGER DEFAULT 0
        )''')
        cur.execute('''CREATE TABLE IF NOT EXISTS stock_files (
            id SERIAL PRIMARY KEY,
            variant TEXT NOT NULL,
            filename TEXT NOT NULL,
            content TEXT NOT NULL,
            status TEXT DEFAULT 'AVAILABLE',
            reserved_invoice TEXT,
            created_at TEXT NOT NULL
        )''')
        cur.execute('''CREATE TABLE IF NOT EXISTS orders (
            id SERIAL PRIMARY KEY,
            invoice TEXT UNIQUE NOT NULL,
            user_id INTEGER NOT NULL,
            username TEXT NOT NULL,
            whatsapp TEXT NOT NULL,
            variant TEXT NOT NULL,
            qty INTEGER NOT NULL,
            base_total INTEGER NOT NULL,
            unique_code INTEGER NOT NULL,
            final_total INTEGER NOT NULL,
            status TEXT DEFAULT 'PENDING',
            proof_file TEXT,
            proof_data BYTEA,
            proof_mime TEXT,
            delivery_txt TEXT,
            delivery_content TEXT,
            delivery_files_json TEXT,
            created_at TEXT NOT NULL,
            approved_at TEXT
        )''')
        cur.execute("ALTER TABLE orders ADD COLUMN IF NOT EXISTS delivery_files_json TEXT")
        cur.execute('''CREATE TABLE IF NOT EXISTS password_logs (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            username TEXT NOT NULL,
            old_password TEXT NOT NULL,
            new_password TEXT NOT NULL,
            changed_at TEXT NOT NULL
        )''')
        cur.execute('''CREATE TABLE IF NOT EXISTS password_reset_requests (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            username TEXT NOT NULL,
            whatsapp TEXT NOT NULL,
            status TEXT DEFAULT 'PENDING',
            temp_password TEXT,
            created_at TEXT NOT NULL,
            processed_at TEXT
        )''')
        cur.execute('''CREATE TABLE IF NOT EXISTS bug_reports (
            id SERIAL PRIMARY KEY,
            reporter TEXT NOT NULL,
            page_url TEXT NOT NULL,
            description TEXT NOT NULL,
            created_at TEXT NOT NULL
        )''')
        cur.execute('''CREATE TABLE IF NOT EXISTS refund_requests (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            username TEXT NOT NULL,
            invoice TEXT NOT NULL,
            amount INTEGER DEFAULT 0,
            payment_number TEXT NOT NULL,
            qris_file TEXT,
            qris_data BYTEA,
            qris_mime TEXT,
            reason TEXT NOT NULL,
            status TEXT DEFAULT 'PENDING',
            created_at TEXT NOT NULL,
            reviewed_at TEXT
        )''')
        cur.execute('''CREATE TABLE IF NOT EXISTS order_notifications (
            id SERIAL PRIMARY KEY,
            user_id INTEGER,
            invoice TEXT NOT NULL,
            variant_name TEXT NOT NULL,
            qty INTEGER NOT NULL,
            notif_type TEXT DEFAULT 'APPROVED',
            message TEXT NOT NULL,
            created_at TEXT NOT NULL
        )''')
        cur.execute('''CREATE TABLE IF NOT EXISTS cs_tickets (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            username TEXT NOT NULL,
            invoice TEXT NOT NULL,
            reason TEXT NOT NULL,
            admin_reply TEXT,
            status TEXT DEFAULT 'OPEN',
            created_at TEXT NOT NULL,
            replied_at TEXT
        )''')
        cur.execute('''CREATE TABLE IF NOT EXISTS support_messages (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            sender_role TEXT NOT NULL CHECK (sender_role IN ('ADMIN', 'USER')),
            body TEXT DEFAULT '',
            file_name TEXT,
            file_data BYTEA,
            file_mime TEXT,
            created_at TEXT NOT NULL,
            read_at TEXT
        )''')
        cur.execute("CREATE INDEX IF NOT EXISTS idx_support_messages_user_id ON support_messages(user_id, id DESC)")
        cur.execute('''CREATE TABLE IF NOT EXISTS tutorial_methods (
            id SERIAL PRIMARY KEY,
            title TEXT NOT NULL,
            body_text TEXT NOT NULL,
            gdrive_url TEXT,
            sort_order INTEGER DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )''')
        cur.execute("ALTER TABLE tutorial_methods ADD COLUMN IF NOT EXISTS gdrive_url TEXT")
        cur.execute('''CREATE TABLE IF NOT EXISTS tutorial_email_submissions (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            username TEXT NOT NULL,
            method_id INTEGER,
            method_title TEXT NOT NULL,
            email_address TEXT NOT NULL,
            created_at TEXT NOT NULL
        )''')
        cur.execute('''CREATE TABLE IF NOT EXISTS page_views (
            path TEXT NOT NULL,
            view_date TEXT NOT NULL,
            total_views INTEGER DEFAULT 0,
            PRIMARY KEY (path, view_date)
        )''')

        for idx, (slug, item) in enumerate(DEFAULT_VARIANTS.items()):
            cur.execute('''
                INSERT INTO variant_configs (slug, name, badge, price, lines_text, description, sort_order)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (slug) DO NOTHING
            ''', (slug, item['name'], item['badge'], item['price'], item['lines'], item['desc'], idx))

        old_cfg = DEFAULT_VARIANTS['old']
        cur.execute('''
            UPDATE variant_configs
            SET name = %s, badge = %s, price = %s, lines_text = %s, description = %s
            WHERE slug = 'old' AND (price = 10000 OR lines_text = '1.000 Data / File (.txt)')
        ''', (old_cfg['name'], old_cfg['badge'], old_cfg['price'], old_cfg['lines'], old_cfg['desc']))

        now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        cur.execute("SELECT id, is_admin FROM users WHERE username = %s", (ADMIN_USER,))
        existing_admin = cur.fetchone()
        if not existing_admin:
            cur.execute(
                "INSERT INTO users (username, password, whatsapp, is_admin, last_pw_change) VALUES (%s, %s, %s, 1, %s)",
                (ADMIN_USER, ADMIN_DEFAULT_PASS, '089626392529', now_str)
            )
        elif not existing_admin.get('is_admin'):
            cur.execute("UPDATE users SET is_admin = 1 WHERE id = %s", (existing_admin['id'],))

        conn.commit()
        cur.close()
        _db_initialized = True
    finally:
        conn.close()

@app.before_request
def ensure_db():
    if not _db_initialized:
        init_db()

@app.errorhandler(413)
def handle_file_too_large(e):
    flash("Ukuran file upload terlalu besar (batas maksimal 10 MB).")
    return redirect(request.referrer or url_for('index'))

def admin_unlocked():
    return bool(session.get('user_id') and session.get('is_admin') and session.get('admin_pin_ok'))

def record_web_view():
    if request.method != 'GET':
        return
    if not DATABASE_URL or not _db_initialized:
        return
    if admin_unlocked():
        return
    path = request.path or '/'
    if any(path == p or path.startswith(p) for p in IGNORED_VIEW_PREFIXES):
        return

    today_str = datetime.now().strftime('%Y-%m-%d')
    try:
        conn = get_db()
        cur = conn.cursor()
        cur.execute('''
            INSERT INTO page_views (path, view_date, total_views)
            VALUES (%s, %s, 1)
            ON CONFLICT (path, view_date)
            DO UPDATE SET total_views = page_views.total_views + 1
        ''', (path, today_str))
        conn.commit()
        cur.close()
        conn.close()
    except Exception:
        pass

@app.after_request
def track_web_view_after_request(response):
    if response.status_code < 400:
        record_web_view()
    return response

def get_fresh_approved_files(cur, user_id):
    if not user_id:
        return 0
    cur.execute(
        "SELECT COALESCE(SUM(qty), 0) AS total_qty FROM orders WHERE user_id = %s AND variant = 'reguler' AND status = 'APPROVED'",
        (user_id,)
    )
    row = cur.fetchone()
    return int((row or {}).get('total_qty') or 0)

def can_access_tutorial(cur):
    if admin_unlocked():
        return True, REQUIRED_FRESH_FILES, True
    user_id = session.get('user_id')
    if not user_id:
        return False, 0, False
    fresh_qty = get_fresh_approved_files(cur, user_id)
    return fresh_qty >= REQUIRED_FRESH_FILES, fresh_qty, False

def get_variants(cur):
    cur.execute("SELECT slug, name, badge, price, lines_text, description FROM variant_configs ORDER BY sort_order ASC, slug ASC")
    rows = cur.fetchall()
    return {
        r['slug']: {
            'name': r['name'],
            'badge': r['badge'],
            'price': int(r['price']),
            'lines': r['lines_text'],
            'desc': r['description']
        }
        for r in rows
    }

def get_stock_counts(cur, variants):
    counts = {k: 0 for k in variants.keys()}
    cur.execute("SELECT variant, COUNT(*) AS cnt FROM stock_files WHERE status = 'AVAILABLE' GROUP BY variant")
    for row in cur.fetchall():
        if row['variant'] in counts:
            counts[row['variant']] = row['cnt']
    return counts

def format_rp(val):
    return f"Rp {val:,.0f}".replace(',', '.')

app.jinja_env.filters['rp'] = format_rp

def parse_delivery_files(order):
    raw_json = order.get('delivery_files_json')
    if raw_json:
        try:
            parsed = json.loads(raw_json)
            if isinstance(parsed, list) and parsed:
                return parsed
        except Exception:
            pass
    if order.get('delivery_content'):
        return [{
            'index': 1,
            'filename': order.get('delivery_txt') or f"{order.get('invoice', 'order')}.txt",
            'content': order['delivery_content']
        }]
    return []

def get_password_cooldown_status(last_pw_change_str):
    if not last_pw_change_str:
        return True, "Bisa diganti sekarang"
    try:
        last_dt = datetime.strptime(last_pw_change_str, '%Y-%m-%d %H:%M:%S')
    except ValueError:
        return True, "Bisa diganti sekarang"
    next_dt = last_dt + timedelta(days=PASSWORD_COOLDOWN_DAYS)
    now_dt = datetime.now()
    if now_dt >= next_dt:
        return True, "Bisa diganti sekarang"
    rem = next_dt - now_dt
    days = rem.days
    hours = rem.seconds // 3600
    minutes = (rem.seconds % 3600) // 60
    return False, f"Tersisa {days} hari {hours} jam {minutes} menit (tersedia {next_dt.strftime('%Y-%m-%d %H:%M')})"

def get_admin_snapshot(cur):
    variants = get_variants(cur)
    stocks = get_stock_counts(cur, variants)
    total_stock = sum(stocks.values())

    cur.execute("SELECT id, variant, filename, status, reserved_invoice, created_at FROM stock_files WHERE status = 'AVAILABLE' ORDER BY id DESC LIMIT 100")
    available_stock_files = cur.fetchall()
    cur.execute("SELECT id, invoice, user_id, username, whatsapp, variant, qty, base_total, unique_code, final_total, status, proof_file, delivery_txt, created_at FROM orders ORDER BY id DESC LIMIT 100")
    orders_raw = cur.fetchall()
    cur.execute("SELECT * FROM users ORDER BY id DESC LIMIT 100")
    users = cur.fetchall()
    cur.execute("SELECT * FROM password_logs ORDER BY id DESC LIMIT 50")
    pw_logs = cur.fetchall()
    cur.execute("SELECT * FROM password_reset_requests ORDER BY id DESC LIMIT 50")
    reset_requests = cur.fetchall()
    cur.execute("SELECT * FROM bug_reports ORDER BY id DESC LIMIT 50")
    bugs = cur.fetchall()
    cur.execute("SELECT id, user_id, username, invoice, amount, payment_number, qris_file, reason, status, created_at, reviewed_at FROM refund_requests ORDER BY id DESC LIMIT 50")
    refunds_raw = cur.fetchall()
    cur.execute("SELECT * FROM cs_tickets ORDER BY id DESC LIMIT 60")
    cs_tickets = cur.fetchall()
    cur.execute("SELECT id, user_id, username, method_title, email_address, created_at FROM tutorial_email_submissions ORDER BY id DESC LIMIT 100")
    tutorial_emails = cur.fetchall()
    cur.execute("SELECT COALESCE(SUM(final_total), 0) AS total FROM orders WHERE status = 'APPROVED'")
    revenue_row = cur.fetchone()

    today_str = datetime.now().strftime('%Y-%m-%d')
    cur.execute("SELECT COALESCE(SUM(total_views), 0) AS total FROM page_views")
    total_web_views = int((cur.fetchone() or {}).get('total') or 0)
    cur.execute("SELECT COALESCE(SUM(total_views), 0) AS total FROM page_views WHERE view_date = %s", (today_str,))
    today_web_views = int((cur.fetchone() or {}).get('total') or 0)
    cur.execute('''
        SELECT path, COALESCE(SUM(total_views), 0) AS views
        FROM page_views
        GROUP BY path
        ORDER BY views DESC, path ASC
        LIMIT 20
    ''')
    web_views_by_path = cur.fetchall()

    total_revenue = int(revenue_row['total']) if revenue_row else 0
    orders = [dict(o, final_total_rp=format_rp(o['final_total'])) for o in orders_raw]
    refunds = [dict(rf, amount_rp=format_rp(rf['amount'] or 0)) for rf in refunds_raw]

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
        "total_users": len(users),
        "total_orders": len(orders),
        "total_revenue": total_revenue,
        "total_revenue_rp": format_rp(total_revenue),
        "total_web_views": total_web_views,
        "today_web_views": today_web_views,
        "web_views_by_path": web_views_by_path
    }

BASE_HTML = '''
<!DOCTYPE html>
<html lang="id">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>NONTRUESTOCK — NONTRUE LOG DATA AKUN ROBLOX</title>
    <link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&display=swap" rel="stylesheet">
    <style>
        :root {
            --bg: #050f21;
            --bg-grad: radial-gradient(circle at top, #0b1f42 0%, #050f21 65%, #030914 100%);
            --surface: linear-gradient(145deg, rgba(9, 24, 52, 0.96) 0%, rgba(13, 36, 76, 0.95) 100%);
            --navy: #f8fafc;
            --blue-primary: #2563eb;
            --blue-hover: #1d4ed8;
            --blue-soft: rgba(5, 15, 34, 0.65);
            --cyan: #38bdf8;
            --text-main: #f1f5f9;
            --text-muted: #94a3b8;
            --text-on-dark: #f8fafc;
            --muted-on-dark: #93c5fd;
            --success: #10b981;
            --danger: #ef4444;
        }
        * { box-sizing: border-box; margin: 0; padding: 0; font-family: 'Plus Jakarta Sans', sans-serif; }
        body {
            background: var(--bg-grad);
            color: var(--text-main);
            line-height: 1.55;
            min-height: 100vh;
        }
        .navbar {
            background: rgba(4, 12, 28, 0.97);
            color: white;
            padding: 13px 5%;
            display: flex;
            justify-content: space-between;
            align-items: center;
            position: sticky;
            top: 0;
            z-index: 100;
            border-bottom: 1px solid rgba(125, 211, 252, 0.18);
            gap: 12px;
        }
        .brand {
            font-size: 1.32rem;
            font-weight: 800;
            letter-spacing: 0.4px;
            color: #fff;
            text-decoration: none;
            display: flex;
            align-items: center;
            gap: 10px;
            text-transform: uppercase;
        }
        .brand span {
            background: linear-gradient(135deg, #38bdf8, #60a5fa);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
        }
        .nav-right { display: flex; align-items: center; gap: 10px; }
        .bell-wrap { position: relative; }
        .bell-btn {
            height: 40px;
            padding: 0 12px;
            border-radius: 10px;
            background: rgba(9, 24, 52, 0.9);
            border: 1.5px solid rgba(125, 211, 252, 0.3);
            color: #f8fafc;
            display: inline-flex;
            align-items: center;
            gap: 7px;
            cursor: pointer;
            font-size: 0.85rem;
            font-weight: 700;
            position: relative;
        }
        .bell-btn:hover { border-color: #38bdf8; color: #38bdf8; }
        .bell-icon-box { position: relative; display: inline-flex; align-items: center; justify-content: center; font-size: 1.02rem; line-height: 1; }
        .exclaim-badge {
            display: none;
            position: absolute;
            top: -7px;
            right: -8px;
            min-width: 16px;
            height: 16px;
            padding: 0 3px;
            border-radius: 99px;
            background: #ef4444;
            color: #ffffff;
            font-size: 0.7rem;
            font-weight: 900;
            align-items: center;
            justify-content: center;
            border: 1.5px solid #040c1c;
        }
        .exclaim-badge.has-alert { display: inline-flex; }
        .bell-panel {
            display: none;
            position: fixed;
            right: 5%;
            top: 64px;
            width: min(370px, calc(100vw - 24px));
            max-height: 420px;
            overflow-y: auto;
            background: rgba(6, 18, 42, 0.99);
            border: 1.5px solid rgba(125, 211, 252, 0.32);
            border-radius: 14px;
            padding: 12px;
            box-shadow: 0 16px 34px rgba(2, 8, 20, 0.82);
            z-index: 250;
        }
        .bell-panel.open { display: block; }
        .bell-panel-head {
            display: flex;
            justify-content: space-between;
            align-items: center;
            padding-bottom: 8px;
            margin-bottom: 10px;
            border-bottom: 1px solid rgba(125, 211, 252, 0.18);
            font-size: 0.88rem;
            font-weight: 800;
            color: #ffffff;
        }
        .notif-card-item {
            background: rgba(11, 29, 62, 0.85);
            border: 1px solid rgba(125, 211, 252, 0.22);
            border-left: 4px solid #10b981;
            border-radius: 10px;
            padding: 10px 12px;
            margin-bottom: 8px;
            font-size: 0.82rem;
        }
        .notif-card-item.cancelled { border-left-color: #ef4444; }
        .notif-card-item.cs-reply { border-left-color: #38bdf8; }
        .notif-card-title { font-weight: 800; color: #ffffff; margin-bottom: 2px; }
        .notif-card-msg { color: #e2e8f0; line-height: 1.4; }
        .notif-card-meta { display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-top: 6px; font-size: 0.73rem; color: #93c5fd; }
        .notif-dl-link { color: #6ee7b7; font-weight: 800; text-decoration: none; }

        .hamburger-wrap { position: relative; }
        .hamburger-btn {
            width: 40px;
            height: 40px;
            border-radius: 10px;
            background: rgba(9, 24, 52, 0.9);
            border: 1.5px solid rgba(125, 211, 252, 0.3);
            color: #f8fafc;
            display: inline-flex;
            align-items: center;
            justify-content: center;
            cursor: pointer;
        }
        .hamburger-btn:hover { border-color: #38bdf8; color: #38bdf8; }
        .hamburger-lines { display: flex; flex-direction: column; gap: 4px; width: 18px; }
        .hamburger-lines span { display: block; height: 2px; width: 100%; border-radius: 99px; background: currentColor; }
        .hamburger-menu {
            display: none;
            position: absolute;
            right: 0;
            top: calc(100% + 8px);
            min-width: 235px;
            background: rgba(6, 18, 42, 0.99);
            border: 1.5px solid rgba(125, 211, 252, 0.28);
            border-radius: 14px;
            padding: 8px;
            box-shadow: 0 14px 30px rgba(2, 8, 20, 0.75);
            flex-direction: column;
            gap: 4px;
            z-index: 200;
        }
        .hamburger-menu.open { display: flex; }
        .menu-item {
            padding: 9px 12px;
            border-radius: 9px;
            color: #e2e8f0;
            text-decoration: none;
            font-size: 0.88rem;
            font-weight: 600;
            display: flex;
            align-items: center;
            justify-content: flex-start;
        }
        .menu-item:hover { background: rgba(37, 99, 235, 0.24); color: #ffffff; }
        .menu-divider { height: 1px; background: rgba(125, 211, 252, 0.16); margin: 4px 0; }
        .menu-item.accent { color: #7dd3fc; }
        .menu-item.danger { color: #fca5a5; }
        .menu-item.danger:hover { background: rgba(239, 68, 68, 0.2); color: #fecaca; }

        .btn {
            padding: 8px 15px;
            border-radius: 10px;
            font-weight: 600;
            font-size: 0.86rem;
            text-decoration: none;
            cursor: pointer;
            border: none;
            display: inline-flex;
            align-items: center;
            gap: 6px;
        }
        .btn:disabled { opacity: 0.6; cursor: not-allowed; }
        .btn-primary { background: var(--blue-primary); color: white; }
        .btn-primary:hover { background: var(--blue-hover); }
        .btn-outline { background: rgba(9, 24, 52, 0.78); border: 1.5px solid rgba(125, 211, 252, 0.28); color: #e2e8f0; }
        .btn-outline:hover { border-color: #38bdf8; color: #38bdf8; }
        .btn-success { background: var(--success); color: white; }
        .btn-danger { background: var(--danger); color: white; }
        .container { max-width: 1140px; margin: 26px auto; padding: 0 18px; }

        .section-heading { color: var(--text-on-dark); font-size: 1.22rem; font-weight: 800; }
        .section-sub { color: var(--muted-on-dark); font-size: 0.83rem; }

        .hero {
            background: linear-gradient(135deg, #071630 0%, #102a5c 55%, #0b3b75 100%);
            border-radius: 20px;
            padding: 32px;
            color: white;
            margin-bottom: 24px;
            border: 1px solid rgba(125, 211, 252, 0.28);
        }
        .hero-header { margin-bottom: 18px; }
        .hero h1 { font-size: 2rem; font-weight: 800; line-height: 1.2; margin-bottom: 8px; }
        .hero p { color: #cbd5e1; max-width: 720px; font-size: 0.96rem; }
        .hero-steps { display: flex; gap: 10px; margin-top: 16px; flex-wrap: wrap; }
        .step-pill {
            background: rgba(5, 15, 34, 0.65);
            padding: 7px 13px;
            border-radius: 99px;
            font-size: 0.8rem;
            font-weight: 600;
            border: 1px solid rgba(125, 211, 252, 0.25);
        }
        .hero-boxes-3 { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 14px; align-items: stretch; }
        .dupe-box {
            background: rgba(5, 15, 34, 0.68);
            padding: 16px 18px;
            border-radius: 14px;
            border: 1px solid rgba(125, 211, 252, 0.28);
            display: flex;
            flex-direction: column;
            height: 100%;
        }
        .refund-lead { font-weight: 800; font-size: 1.05rem; color: #ffffff; }
        .refund-desc { font-weight: 400; font-size: 0.9rem; color: #e2e8f0; }
        .sla-banner {
            margin-top: 14px;
            background: rgba(5, 15, 34, 0.78);
            border: 1px solid rgba(125, 211, 252, 0.32);
            color: #e0f2fe;
            padding: 10px 14px;
            border-radius: 12px;
            font-size: 0.83rem;
            font-weight: 600;
        }
        .sys-tags {
            margin-top: 16px;
            padding-top: 14px;
            border-top: 1px solid rgba(125, 211, 252, 0.2);
            display: flex;
            align-items: center;
            gap: 10px;
            flex-wrap: wrap;
        }
        .sys-tag {
            background: rgba(5, 15, 34, 0.75);
            border: 1px solid rgba(125, 211, 252, 0.32);
            color: #e0f2fe;
            padding: 7px 13px;
            border-radius: 10px;
            font-size: 0.76rem;
            font-weight: 700;
            white-space: nowrap;
        }

        .grid-3 { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 20px; margin-bottom: 26px; align-items: stretch; }
        .grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 20px; margin-bottom: 28px; align-items: stretch; }
        .grid-4 { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 14px; margin-bottom: 20px; }
        .stat-card {
            background: var(--surface);
            border: 1.5px solid rgba(125, 211, 252, 0.24);
            border-radius: 14px;
            padding: 14px 16px;
        }
        .stat-label { font-size: 0.73rem; font-weight: 700; color: var(--muted-on-dark); text-transform: uppercase; }
        .stat-val { font-size: 1.32rem; font-weight: 800; color: var(--navy); margin-top: 2px; }
        .card {
            background: var(--surface);
            border-radius: 16px;
            padding: 22px;
            border: 1.5px solid rgba(125, 211, 252, 0.24);
            display: flex;
            flex-direction: column;
            justify-content: space-between;
            color: var(--text-main);
        }
        .card:hover { border-color: rgba(56, 189, 248, 0.5); }
        .badge {
            display: inline-block;
            padding: 4px 10px;
            border-radius: 6px;
            font-size: 0.72rem;
            font-weight: 800;
            background: rgba(5, 15, 34, 0.75);
            border: 1px solid rgba(125, 211, 252, 0.32);
            color: #7dd3fc;
            margin-bottom: 10px;
            width: fit-content;
        }
        .price-tag { font-size: 1.8rem; font-weight: 800; color: #ffffff; margin: 10px 0 4px; }
        .stock-box {
            background: var(--blue-soft);
            border: 1px solid rgba(125, 211, 252, 0.24);
            padding: 10px 14px;
            border-radius: 12px;
            display: flex;
            justify-content: space-between;
            align-items: center;
            margin: 14px 0;
            font-size: 0.88rem;
            font-weight: 600;
            color: #e2e8f0;
        }
        .stock-num { font-size: 1.12rem; font-weight: 800; color: #38bdf8; }
        .form-group { margin-bottom: 13px; }
        label { display: block; font-size: 0.83rem; font-weight: 700; margin-bottom: 5px; color: #e2e8f0; }
        input, select, textarea {
            width: 100%;
            padding: 10px 13px;
            border-radius: 10px;
            border: 1.5px solid rgba(125, 211, 252, 0.28);
            font-size: 0.9rem;
            outline: none;
            background: rgba(5, 15, 34, 0.82);
            color: #f8fafc;
        }
        input:focus, select:focus, textarea:focus { border-color: #38bdf8; }

        .qris-stage { position: relative; display: inline-block; border-radius: 12px; overflow: hidden; max-width: 220px; width: 100%; }
        .qris-paid-overlay {
            position: absolute;
            inset: 0;
            background: rgba(6, 120, 72, 0.97);
            color: #ffffff;
            display: flex;
            flex-direction: column;
            align-items: center;
            justify-content: center;
            text-align: center;
            padding: 14px;
            border: 1.5px solid rgba(134, 239, 172, 0.85);
            border-radius: 12px;
            z-index: 5;
        }
        .qris-paid-badge {
            background: rgba(255, 255, 255, 0.18);
            border: 1px solid rgba(255, 255, 255, 0.45);
            padding: 3px 10px;
            border-radius: 99px;
            font-size: 0.72rem;
            font-weight: 800;
            text-transform: uppercase;
            margin-bottom: 8px;
        }
        .qris-paid-text { font-size: 0.8rem; font-weight: 700; line-height: 1.45; color: #f8fafc; }
        .cara-bayar-box {
            margin-top: 12px;
            text-align: left;
            background: rgba(6, 78, 59, 0.94);
            border: 1px solid rgba(125, 211, 252, 0.24);
            border-radius: 12px;
            padding: 12px 14px;
            font-size: 0.82rem;
            color: #e2e8f0;
        }
        .cara-bayar-title { font-size: 0.82rem; font-weight: 800; color: #7dd3fc; margin-bottom: 6px; }
        .cara-bayar-list { list-style: none; padding: 0; margin: 0; display: flex; flex-direction: column; gap: 3px; }
        .cara-bayar-note {
            margin-top: 8px;
            padding-top: 8px;
            border-top: 1px dashed rgba(125, 211, 252, 0.25);
            font-size: 0.77rem;
            color: #93c5fd;
            font-weight: 600;
        }
        .upload-simple-box { background: var(--blue-soft); padding: 15px 17px; border-radius: 14px; border: 1px solid rgba(125, 211, 252, 0.28); }
        .upload-simple-row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
        .approved-notif-box {
            background: rgba(16, 185, 129, 0.16);
            border: 1.5px solid rgba(110, 231, 183, 0.5);
            border-left: 5px solid #10b981;
            padding: 18px;
            border-radius: 14px;
            margin-bottom: 18px;
        }
        .approved-notif-title { color: #6ee7b7; font-weight: 800; font-size: 1.05rem; margin-bottom: 4px; }
        .approved-notif-sub { font-size: 0.86rem; color: #d1fae5; margin-bottom: 12px; }
        .dl-file-chip {
            background: rgba(5, 15, 34, 0.72);
            border: 1px solid rgba(110, 231, 183, 0.35);
            color: #ecfdf5;
            padding: 6px 11px;
            border-radius: 9px;
            font-size: 0.79rem;
            font-weight: 700;
            text-decoration: none;
            display: inline-flex;
            align-items: center;
            gap: 5px;
        }
        .dl-file-chip:hover { border-color: #6ee7b7; background: rgba(16, 185, 129, 0.22); }

        .admin-green { color: #22c55e !important; }
        .admin-green-soft { color: #4ade80 !important; }
        /* Admin dashboard: sidebar tetap, area isi memiliki scroll sendiri. */
        .admin-layout { display:grid; grid-template-columns:245px minmax(0, 1fr); gap:18px; align-items:start; }
        .admin-sidebar { position:sticky; top:14px; height:calc(100vh - 28px); min-height:420px; display:flex; flex-direction:column; overflow:hidden; padding:16px 10px; border:1px solid rgba(125,211,252,.22); border-radius:16px; background:rgba(4,12,28,.96); box-shadow:0 12px 30px rgba(0,0,0,.22); }
        .admin-sidebar-brand { padding:4px 10px 16px; margin-bottom:10px; border-bottom:1px solid rgba(125,211,252,.16); }
        .admin-menu-list { display:flex; flex-direction:column; gap:5px; overflow-y:auto; overflow-x:hidden; padding:2px 4px 10px; scrollbar-width:thin; scrollbar-color:rgba(56,189,248,.5) transparent; }
        .admin-menu-btn { width:100%; display:flex; align-items:center; gap:10px; text-align:left; padding:10px 11px; border-radius:9px; background:transparent; border:1px solid transparent; color:#cbd5e1; font-size:.82rem; font-weight:600; cursor:pointer; transition:background .18s,border-color .18s,color .18s; }
        .admin-menu-btn:hover { background:rgba(37,99,235,.15); border-color:rgba(56,189,248,.24); color:#fff; }
        .admin-menu-btn.is-key { color:#7dd3fc; }
        .admin-menu-btn.active { background:rgba(37,99,235,.22); border-color:rgba(56,189,248,.55); color:#7dd3fc; font-weight:800; }
        .admin-menu-btn .menu-icon { width:20px; flex:0 0 20px; text-align:center; font-size:1rem; }
        .admin-content { min-width:0; }
        .admin-content-head { display:flex; justify-content:space-between; align-items:center; gap:12px; padding:15px 18px; margin-bottom:14px; border:1px solid rgba(125,211,252,.2); border-radius:14px; background:var(--surface); }
        .admin-section-panel { display:none; max-height:calc(100vh - 245px); min-height:260px; overflow:auto; padding:2px 3px 12px 0; scrollbar-width:thin; scrollbar-color:rgba(56,189,248,.5) transparent; }
        .admin-section-panel.active { display:block; }
        .admin-section-panel > .card { margin-bottom:0 !important; }
        .admin-section-panel .table-wrap { max-height:calc(100vh - 340px); overflow:auto; }
        .admin-section-panel .table-wrap thead th { position:sticky; top:0; z-index:2; }
        @media (max-width: 850px) {
            .admin-layout { grid-template-columns:1fr; }
            .admin-sidebar { position:relative; top:auto; height:auto; min-height:0; }
            .admin-menu-list { flex-direction:row; overflow-x:auto; overflow-y:hidden; padding-bottom:8px; }
            .admin-menu-btn { width:auto; min-width:max-content; }
            .admin-section-panel { max-height:none; overflow:visible; }
            .admin-section-panel .table-wrap { max-height:65vh; }
        }
        .admin-btn-key {
            background: #22c55e;
            color: #052e16;
            font-weight: 700;
        }
        .admin-btn-key:hover { background: #16a34a; color: #ffffff; }

        .config-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 16px; }
        .config-box { background: var(--blue-soft); border: 1px solid rgba(125, 211, 252, 0.22); border-radius: 14px; padding: 15px; }

        .pw-card { max-width: 580px; padding: 26px 28px; justify-content: flex-start; }
        .pw-card-header { border-bottom: 1px solid rgba(125, 211, 252, 0.18); padding-bottom: 14px; margin-bottom: 18px; }

        .method-tabs {
            display: flex;
            gap: 8px;
            flex-wrap: wrap;
            margin-bottom: 14px;
        }
        .method-tab-btn {
            padding: 8px 14px;
            border-radius: 10px;
            background: rgba(9, 24, 52, 0.88);
            border: 1.5px solid rgba(125, 211, 252, 0.24);
            color: #cbd5e1;
            font-size: 0.84rem;
            font-weight: 700;
            cursor: pointer;
        }
        .method-tab-btn:hover { border-color: #38bdf8; color: #ffffff; }
        .method-tab-btn.active {
            background: var(--blue-primary);
            border-color: #60a5fa;
            color: #ffffff;
        }
        .method-slider-viewport {
            overflow: hidden;
            border-radius: 16px;
            border: 1.5px solid rgba(125, 211, 252, 0.28);
            background: var(--surface);
            touch-action: pan-y;
        }
        .method-slider-track {
            display: flex;
            transition: transform 0.32s cubic-bezier(0.22, 1, 0.36, 1);
            will-change: transform;
        }
        .method-slide {
            min-width: 100%;
            padding: 24px;
        }
        .no-copy-zone,
        .no-copy-zone * {
            -webkit-user-select: none !important;
            -moz-user-select: none !important;
            -ms-user-select: none !important;
            user-select: none !important;
            -webkit-user-drag: none !important;
        }
        .drive-action-box {
            margin-top: 16px;
            padding: 16px;
            border-radius: 12px;
            background: var(--blue-soft);
            border: 1px solid rgba(125, 211, 252, 0.24);
        }
        .drive-email-form {
            display: flex;
            gap: 10px;
            align-items: flex-end;
            flex-wrap: wrap;
            margin-top: 12px;
        }
        .slider-controls {
            display: flex;
            justify-content: space-between;
            align-items: center;
            gap: 12px;
            flex-wrap: wrap;
            margin-top: 14px;
        }
        .slider-dots {
            display: flex;
            gap: 7px;
            align-items: center;
            flex-wrap: wrap;
        }
        .slider-dot {
            width: 10px;
            height: 10px;
            border-radius: 99px;
            border: none;
            background: rgba(148, 163, 184, 0.38);
            cursor: pointer;
            padding: 0;
        }
        .slider-dot.active {
            width: 24px;
            background: #38bdf8;
        }
        .lock-box {
            max-width: 660px;
            margin: 24px auto;
            text-align: center;
            padding: 32px 24px;
        }
        .lock-progress-track {
            width: 100%;
            height: 12px;
            border-radius: 99px;
            background: rgba(5, 15, 34, 0.85);
            border: 1px solid rgba(125, 211, 252, 0.28);
            overflow: hidden;
            margin: 16px 0 10px;
        }
        .lock-progress-fill {
            height: 100%;
            background: linear-gradient(90deg, #2563eb, #38bdf8);
            transition: width 0.25s ease;
        }

        .alert {
            padding: 12px 16px;
            border-radius: 12px;
            margin-bottom: 18px;
            font-weight: 600;
            font-size: 0.88rem;
            background: rgba(11, 35, 76, 0.95);
            color: #e0f2fe;
            border: 1px solid rgba(125, 211, 252, 0.35);
            border-left: 5px solid #38bdf8;
        }
        .info-list { list-style: none; display: flex; flex-direction: column; gap: 10px; margin-top: 12px; }
        .info-list li {
            background: var(--blue-soft);
            border: 1px solid rgba(125, 211, 252, 0.22);
            padding: 11px 14px;
            border-radius: 12px;
            font-size: 0.87rem;
            color: #cbd5e1;
        }
        .info-list li b { color: #ffffff; display: block; margin-bottom: 2px; }
        .info-list code { background: rgba(15, 38, 78, 0.9); color: #7dd3fc; padding: 1px 6px; border-radius: 5px; }
        .table-wrap {
            overflow-x: auto;
            background: var(--surface);
            border-radius: 14px;
            border: 1.5px solid rgba(125, 211, 252, 0.24);
            margin-bottom: 22px;
        }
        table { width: 100%; border-collapse: collapse; font-size: 0.87rem; color: #e2e8f0; }
        th { background: rgba(5, 15, 34, 0.88); text-align: left; padding: 11px 13px; font-weight: 700; color: #93c5fd; border-bottom: 1.5px solid rgba(125, 211, 252, 0.22); white-space: nowrap; }
        td { padding: 11px 13px; border-bottom: 1px solid rgba(125, 211, 252, 0.12); vertical-align: middle; }
        code.pass-box {
            background: rgba(5, 15, 34, 0.85);
            border: 1px solid rgba(125, 211, 252, 0.28);
            padding: 2px 7px;
            border-radius: 6px;
            font-family: monospace;
            font-size: 0.83rem;
            color: #7dd3fc;
        }
        .status-pill { padding: 4px 10px; border-radius: 99px; font-size: 0.75rem; font-weight: 700; }
        .st-PENDING, .st-OPEN { background: rgba(245, 158, 11, 0.2); color: #fcd34d; border: 1px solid rgba(252, 211, 77, 0.35); }
        .st-VERIFYING { background: rgba(56, 189, 248, 0.2); color: #7dd3fc; border: 1px solid rgba(125, 211, 252, 0.35); }
        .st-APPROVED, .st-REPLIED { background: rgba(16, 185, 129, 0.2); color: #4ade80; border: 1px solid rgba(34, 197, 94, 0.45); }
        .st-REJECTED { background: rgba(239, 68, 68, 0.2); color: #fca5a5; border: 1px solid rgba(252, 165, 165, 0.35); }

        .notif-toast-wrap {
            position: fixed;
            right: 18px;
            bottom: 18px;
            z-index: 300;
            display: flex;
            flex-direction: column;
            gap: 10px;
            max-width: 360px;
            width: calc(100% - 36px);
            pointer-events: none;
        }
        .notif-toast {
            pointer-events: auto;
            background: rgba(6, 20, 46, 0.98);
            border: 1px solid rgba(56, 189, 248, 0.45);
            border-left: 4px solid #10b981;
            color: #f8fafc;
            padding: 12px 14px;
            border-radius: 12px;
            font-size: 0.84rem;
            line-height: 1.45;
        }
        .notif-toast.is-cancelled { border-left-color: #ef4444; border-color: rgba(248, 113, 113, 0.45); }
        .notif-toast.is-cs { border-left-color: #38bdf8; }
        .notif-toast small { display: block; color: #93c5fd; font-size: 0.73rem; margin-top: 4px; }
        .notif-toast.is-cancelled small { color: #fca5a5; }

        @media print {
            .no-print { display: none !important; }
            body { background: white; color: black; }
            .card { border: 1px solid #ccc; background: white; color: black; }
        }
        @media (max-width: 640px) {
            .bell-label { display: none; }
            .badge, .pill, .tag, .status-pill, .chip, [class*="badge"], [class*="pill"], [class*="tag"], [class*="chip"] {
                white-space: normal !important;
                max-width: 100% !important;
                width: auto !important;
                min-width: 0 !important;
                box-sizing: border-box !important;
                height: auto !important;
                line-height: 1.35 !important;
                text-align: center;
                overflow-wrap: break-word;
                word-break: break-word;
            }
        }
    </style>
</head>
<body>
    <nav class="navbar no-print">
        <a href="/" class="brand">🔷 NONTRUE<span>STOCK</span></a>
        <div class="nav-right">
            {% if session.get('user_id') %}
            <div class="bell-wrap" id="bellWrap">
                <button type="button" class="bell-btn" id="bellBtn" aria-label="Notifikasi" aria-expanded="false">
                    <span class="bell-icon-box">
                        🔔
                        <span class="exclaim-badge" id="bellExclaim">!</span>
                    </span>
                    <span class="bell-label">Notifikasi</span>
                </button>
                <div class="bell-panel" id="bellPanel">
                    <div class="bell-panel-head">
                        <span>🔔 Notifikasi Akun ({{ session.get('username') }})</span>
                        <button type="button" class="btn btn-outline" id="markReadBtn" style="padding:4px 9px; font-size:0.74rem;">Tandai Dibaca</button>
                    </div>
                    <div id="bellList">
                        <div style="color:#94a3b8; font-size:0.82rem; padding:10px 4px;">Memuat notifikasi...</div>
                    </div>
                </div>
            </div>
            {% endif %}

            <div class="hamburger-wrap" id="hamburgerWrap">
                <button type="button" class="hamburger-btn" id="hamburgerBtn" aria-label="Buka Menu" aria-expanded="false">
                    <span class="hamburger-lines">
                        <span></span>
                        <span></span>
                        <span></span>
                    </span>
                </button>
                <div class="hamburger-menu" id="hamburgerMenu">
                    <a href="/" class="menu-item">Halaman Utama</a>
                    <a href="/tutorial-method" class="menu-item accent">Tutorial Method Nontrue</a>
                    {% if session.get('user_id') %}
                        <a href="/riwayat-pesanan" class="menu-item">Riwayat Pesanan</a>
                    {% endif %}
                    {% if session.get('user_id') %}<a href="/messages" class="menu-item">Chat Admin</a>{% endif %}
                    <a href="/refund" class="menu-item">Reffund saldo</a>
                    <a href="/bug-report" class="menu-item">Bug report</a>
                    {% if session.get('user_id') %}
                        <div class="menu-divider"></div>
                        <a href="/profile" class="menu-item">Profile</a>
                        {% if session.get('is_admin') %}
                            <a href="/admin" class="menu-item accent">Panel Admin</a>
                        {% endif %}
                        <div class="menu-divider"></div>
                        <a href="/logout" class="menu-item danger">Keluar</a>
                    {% else %}
                        <div class="menu-divider"></div>
                        <a href="/login" class="menu-item">Login</a>
                        <a href="/register" class="menu-item accent">Daftar Akun</a>
                    {% endif %}
                </div>
            </div>
        </div>
    </nav>

    <div class="container">
        <div id="rtFlashContainer"></div>
        {% with messages = get_flashed_messages() %}
            {% if messages %}
                {% for m in messages %}
                    <div class="alert no-print">{{ m }}</div>
                {% endfor %}
            {% endif %}
        {% endwith %}
        {{ content | safe }}
    </div>

    <div class="notif-toast-wrap no-print" id="notifToastWrap"></div>

    <script>
        window.pushInstantAlert = function(msg) {
            const box = document.getElementById('rtFlashContainer');
            if (!box || !msg) return;
            const el = document.createElement('div');
            el.className = 'alert no-print';
            el.textContent = msg;
            box.prepend(el);
            setTimeout(() => el.remove(), 4500);
        };

        (function() {
            const btn = document.getElementById('hamburgerBtn');
            const menu = document.getElementById('hamburgerMenu');
            const wrap = document.getElementById('hamburgerWrap');
            if (btn && menu && wrap) {
                btn.addEventListener('click', function(e) {
                    e.stopPropagation();
                    const isOpen = menu.classList.toggle('open');
                    btn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
                });
                document.addEventListener('click', function(e) {
                    if (!wrap.contains(e.target)) {
                        menu.classList.remove('open');
                        btn.setAttribute('aria-expanded', 'false');
                    }
                });
                document.addEventListener('keydown', function(e) {
                    if (e.key === 'Escape') {
                        menu.classList.remove('open');
                        btn.setAttribute('aria-expanded', 'false');
                    }
                });
            }
        })();

        (function() {
            const wrap = document.getElementById('notifToastWrap');
            const bellBtn = document.getElementById('bellBtn');
            const bellPanel = document.getElementById('bellPanel');
            const bellWrap = document.getElementById('bellWrap');
            const bellList = document.getElementById('bellList');
            const bellExclaim = document.getElementById('bellExclaim');
            const markReadBtn = document.getElementById('markReadBtn');

            const USER_ID = '{{ session.get("user_id") or "" }}';
            if (!USER_ID) return;

            const TOAST_KEY = 'nts_last_seen_notif_id_u' + USER_ID;
            const READ_KEY = 'nts_notif_read_id_u' + USER_ID;

            let lastSeenId = parseInt(localStorage.getItem(TOAST_KEY) || '0', 10) || 0;
            let lastReadId = parseInt(localStorage.getItem(READ_KEY) || '0', 10) || 0;
            let initialized = false;
            let latestItems = [];

            function escapeHtml(text) {
                const div = document.createElement('div');
                div.textContent = text == null ? '' : String(text);
                return div.innerHTML;
            }

            function updateExclaim(items) {
                if (!bellExclaim) return;
                const hasUnread = items.some(n => n.id > lastReadId);
                bellExclaim.classList.toggle('has-alert', hasUnread);
            }

            function renderBellPanel(items) {
                if (!bellList) return;
                if (!items.length) {
                    bellList.innerHTML = '<div style="color:#94a3b8; font-size:0.82rem; padding:12px 6px; text-align:center;">Belum ada notifikasi untuk akunmu.</div>';
                    return;
                }
                bellList.innerHTML = items.map(item => {
                    const nType = (item.notif_type || 'APPROVED').toUpperCase();
                    const isCancelled = nType === 'CANCELLED';
                    const isCs = nType === 'CS_REPLY';
                    const isAdminMessage = nType === 'ADMIN_MESSAGE';
                    let title = '✅ Approved — File TXT Siap Di Unduh';
                    let cls = '';
                    if (isCancelled) { title = '❌ Pesanan Dibatalkan / Ditolak'; cls = 'cancelled'; }
                    else if (isCs) { title = '💬 Balasan CS / Admin'; cls = 'cs-reply'; }
                    else if (isAdminMessage) { title = '📨 Pesan Baru dari Admin'; cls = 'cs-reply'; }
                    const dlHtml = (!isCancelled && !isCs && item.download_url)
                        ? `<a href="${escapeHtml(item.download_url)}" class="notif-dl-link">⬇ Download TXT</a>`
                        : '';
                    const msgLink = isAdminMessage ? '<div style="margin-top:6px;"><a class="notif-dl-link" href="/messages">Buka Chat Admin</a></div>' : '';
                    return `<div class="notif-card-item ${cls}"><div class="notif-card-title">${title}</div><div class="notif-card-msg">${escapeHtml(item.message)}</div><div class="notif-card-meta"><span>${escapeHtml(item.created_at)}</span>${dlHtml}</div>${msgLink}</div>`;
                }).join('');
            }

            if (bellBtn && bellPanel && bellWrap) {
                bellBtn.addEventListener('click', function(e) {
                    e.stopPropagation();
                    const isOpen = bellPanel.classList.toggle('open');
                    bellBtn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
                    if (isOpen && latestItems.length) {
                        lastReadId = Math.max(lastReadId, Math.max(...latestItems.map(i => i.id)));
                        localStorage.setItem(READ_KEY, String(lastReadId));
                        updateExclaim(latestItems);
                    }
                });
                if (markReadBtn) {
                    markReadBtn.addEventListener('click', function() {
                        if (latestItems.length) {
                            lastReadId = Math.max(lastReadId, Math.max(...latestItems.map(i => i.id)));
                            localStorage.setItem(READ_KEY, String(lastReadId));
                            updateExclaim(latestItems);
                        }
                    });
                }
                document.addEventListener('click', function(e) {
                    if (!bellWrap.contains(e.target)) {
                        bellPanel.classList.remove('open');
                        bellBtn.setAttribute('aria-expanded', 'false');
                    }
                });
            }

            function showToast(item) {
                if (!wrap) return;
                const nType = (item.notif_type || 'APPROVED').toUpperCase();
                const isCancelled = nType === 'CANCELLED';
                const isCs = nType === 'CS_REPLY';
                const isAdminMessage = nType === 'ADMIN_MESSAGE';
                let symbol = '✅', title = 'Approved — File TXT Siap Di Unduh', cls = 'notif-toast';
                if (isCancelled) { symbol = '❌'; title = 'Pesanan Dibatalkan / Ditolak'; cls = 'notif-toast is-cancelled'; }
                else if (isCs) { symbol = '💬'; title = 'Balasan CS / Admin'; cls = 'notif-toast is-cs'; }
                else if (isAdminMessage) { symbol = '📨'; title = 'Pesan Baru dari Admin'; cls = 'notif-toast is-cs'; }
                const dlHtml = (!isCancelled && !isCs && item.download_url)
                    ? `<div style="margin-top:6px;"><a href="${escapeHtml(item.download_url)}" style="color:#6ee7b7; font-weight:800; text-decoration:underline;">⬇ Download File TXT</a></div>`
                    : '';
                const msgLink = isAdminMessage ? '<div style="margin-top:6px;"><a href="/messages" style="color:#7dd3fc;font-weight:800;">Buka Pesan</a></div>' : '';
                const toast = document.createElement('div');
                toast.className = cls;
                toast.innerHTML = `<strong>${symbol} ${escapeHtml(title)}</strong><div>${escapeHtml(item.message)}</div>${dlHtml}${msgLink}<small>${escapeHtml(item.created_at)}</small>`;
                wrap.appendChild(toast);
                setTimeout(() => { toast.remove(); }, 6000);
            }

            async function pollNotifications() {
                if (document.hidden) return;
                try {
                    const res = await fetch('/api/notifications', { cache: 'no-store' });
                    if (!res.ok) return;
                    const data = await res.json();
                    const list = Array.isArray(data.notifications) ? data.notifications : [];
                    latestItems = list;
                    updateExclaim(list);
                    renderBellPanel(list);
                    if (!list.length) return;
                    const orderedAsc = [...list].sort((a, b) => a.id - b.id);
                    const maxId = orderedAsc[orderedAsc.length - 1].id;
                    if (!initialized) {
                        initialized = true;
                        if (lastSeenId === 0) {
                            lastSeenId = maxId;
                            localStorage.setItem(TOAST_KEY, String(lastSeenId));
                            return;
                        }
                    }
                    const newItems = orderedAsc.filter(n => n.id > lastSeenId);
                    for (const item of newItems) {
                        showToast(item);
                        if (item.id > lastSeenId) lastSeenId = item.id;
                    }
                    localStorage.setItem(TOAST_KEY, String(lastSeenId));
                } catch (err) {}
            }

            setTimeout(pollNotifications, 1500);
            setInterval(pollNotifications, 12000);
        })();
    </script>
</body>
</html>
'''

def render_page(content_html, **kwargs):
    full = render_template_string(content_html, **kwargs)
    return render_template_string(BASE_HTML, content=full)

@app.route('/')
def index():
    conn = get_db()
    cur = conn.cursor()
    variants = get_variants(cur)
    stocks = get_stock_counts(cur, variants)
    cur.close()
    conn.close()

    html = """
    <style>
        .home-redesign { display:flex; flex-direction:column; gap:18px; }
        .home-redesign .hero {
            position:relative; overflow:hidden; padding:clamp(20px, 4vw, 34px);
            border-radius:22px; margin-bottom:0;
            background:linear-gradient(135deg,#071630 0%,#102a5c 58%,#063b78 100%);
        }
        .home-redesign .hero:after {
            content:""; position:absolute; width:260px; height:260px; right:-95px; top:-105px;
            border-radius:50%; border:1px solid rgba(56,189,248,.18);
            box-shadow:0 0 0 28px rgba(56,189,248,.035),0 0 0 58px rgba(56,189,248,.025);
            pointer-events:none;
        }
        .home-redesign .hero-header, .home-redesign .hero-boxes-3,
        .home-redesign .sla-banner, .home-redesign .sys-tags { position:relative; z-index:1; }
        .home-redesign .hero h1 { font-size:clamp(1.45rem,3.5vw,2rem); }
        .home-redesign .hero p { max-width:760px; line-height:1.65; }
        .home-redesign .hero-steps { gap:8px; }
        .home-redesign .step-pill { font-size:.76rem; }
        .home-redesign .hero-boxes-3 { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:12px; margin-top:22px; }
        .home-redesign .dupe-box { min-width:0; }
        .home-redesign .sla-banner { line-height:1.55; }
        .home-redesign .sys-tags { display:flex; flex-wrap:wrap; gap:8px; }
        .home-redesign .sys-tag { max-width:100%; }
        .home-redesign .stock-accordion {
            overflow:hidden; border:1px solid rgba(56,189,248,.25); border-radius:19px;
            background:linear-gradient(145deg,rgba(9,29,62,.98),rgba(4,17,39,.99));
            box-shadow:0 12px 30px rgba(0,0,0,.14);
        }
        .home-redesign .stock-accordion-heading {
            display:flex; align-items:center; justify-content:space-between; gap:12px;
            padding:17px 19px 13px;
        }
        .home-redesign .stock-accordion-heading h2 { margin:0; font-size:1.12rem; font-weight:850; }
        .home-redesign .stock-accordion-heading p { margin:4px 0 0; color:#9fb8d7; font-size:.82rem; }
        .home-redesign .stock-tabs {
            display:flex; gap:8px; padding:0 16px 13px; overflow-x:auto;
            scrollbar-width:thin; scrollbar-color:#2876b8 transparent;
            border-bottom:1px solid rgba(56,189,248,.18);
        }
        .home-redesign .stock-tab {
            flex:1 0 auto; min-width:125px; max-width:230px; border:1px solid rgba(56,189,248,.22);
            border-radius:11px; padding:11px 14px; color:#c9d9ee; background:rgba(9,25,51,.8);
            text-align:left; cursor:pointer; font:inherit; transition:all .18s ease;
        }
        .home-redesign .stock-tab:hover { background:rgba(30,105,190,.2); }
        .home-redesign .stock-tab[aria-selected="true"] {
            color:#fff; border-color:#38bdf8; background:linear-gradient(135deg,#14518a,#0c376b);
            box-shadow:inset 0 -2px 0 #38bdf8,0 4px 14px rgba(14,165,233,.13);
        }
        .home-redesign .stock-tab-name { display:block; font-size:.88rem; font-weight:850; }
        .home-redesign .stock-tab-count { display:block; margin-top:4px; color:#9fc8e9; font-size:.75rem; }
        .home-redesign .stock-panel { padding:17px 19px 20px; }
        .home-redesign .stock-panel[hidden] { display:none !important; }
        .home-redesign .stock-panel .product-card {
            display:flex; flex-direction:column; justify-content:space-between; gap:18px;
            min-width:0; padding:0; border:0; background:transparent; border-radius:0; box-shadow:none;
        }
        .home-redesign .stock-panel .product-card h2 { margin-top:10px; }
        .home-redesign .stock-panel .product-card .price-tag { margin-top:14px; }
        .home-redesign .stock-panel .product-card .stock-box { margin-top:12px; }
        .home-redesign .stock-panel .product-card form { margin-top:18px; }
        .home-redesign .stock-panel .product-card .form-group { margin-bottom:12px; }
        .home-redesign .info-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:16px; }
        .home-redesign .info-card { min-width:0; }
        .home-redesign .info-list { padding-left:19px; }
        .home-redesign .info-list li { line-height:1.6; margin-bottom:12px; }
        @media (max-width:700px) {
            .home-redesign { gap:14px; }
            .home-redesign .hero { padding:21px 18px; border-radius:17px; }
            .home-redesign .hero-boxes-3 { grid-template-columns:1fr; gap:10px; margin-top:16px; }
            .home-redesign .dupe-box { padding:14px 15px; }
            .home-redesign .stock-accordion-heading { padding:15px 15px 12px; }
            .home-redesign .stock-tabs { padding:0 12px 12px; gap:7px; }
            .home-redesign .stock-tab { min-width:118px; max-width:170px; padding:10px 12px; }
            .home-redesign .stock-panel { padding:15px; }
            .home-redesign .info-grid { grid-template-columns:1fr; gap:12px; }
            .home-redesign .hero-steps { display:grid; grid-template-columns:1fr; }
            .home-redesign .step-pill { width:100%; }
            .home-redesign .sys-tags { flex-direction:column; }
            .home-redesign .sys-tag { width:100%; }
        }
    </style>

    <div class="home-redesign">
        <section class="hero">
            <div class="hero-header">
                <h1>NONTRUE LOG DATA AKUN ROBLOX.<br>Cepat, Aman &amp; Otomatis</h1>
                <p>Pilih varian stok file (.txt), scan QRIS &amp; kirim bukti pembayaran untuk mengunci stok dan masuk antrean PENDING, lalu unduh file TXT otomatis setelah di-ACC admin.</p>
                <div class="hero-steps">
                    <div class="step-pill">01. Pilih Varian &amp; Scan QRIS</div>
                    <div class="step-pill">02. Kirim Bukti &amp; Lock Stok (PENDING)</div>
                    <div class="step-pill">03. ACC Admin &amp; Unduh File TXT</div>
                </div>
            </div>

            <div class="hero-boxes-3">
                <div class="dupe-box">
                    <div style="font-size:0.78rem; color:#93c5fd; font-weight:800;">ANTI DUPE FILE</div>
                    <div style="font-size:1.08rem; font-weight:800; margin-top:4px;">Tidak akan dupe file dengan pembeli lain</div>
                    <div style="font-size:0.84rem; color:#e2e8f0; margin-top:6px;">File stok dikunci saat bukti pembayaran dikirim dan dihapus dari stok tersedia setelah di-ACC.</div>
                </div>
                <div class="dupe-box">
                    <div style="font-size:0.78rem; color:#93c5fd; font-weight:800;">AKSES AKUN</div>
                    <div style="font-size:1.08rem; font-weight:800; margin-top:4px;">login / daftar untuk checkout</div>
                    <div style="font-size:0.84rem; color:#e2e8f0; margin-top:6px;">Masuk atau daftar akun terlebih dahulu sebelum melakukan pembelian stok dan mengunduh file.</div>
                </div>
                <div class="dupe-box">
                    <div style="font-size:0.78rem; color:#93c5fd; font-weight:800;">GARANSI LAYANAN</div>
                    <div style="margin-top:4px; line-height:1.45;">
                        <strong class="refund-lead">reffund saldo?</strong>
                        <span class="refund-desc">jika ada kendala atau masalah setelah membeli ressult, maka akan di reffund 100% oleh admin.</span>
                    </div>
                </div>
            </div>

            <div class="sla-banner">
                Jika pembayaran tidak disetujui dalam 1x24 jam, uang akan sepenuhnya dikembalikan. Hubungi admin melalui menu Chat Admin atau ajukan refund saldo jika diperlukan.
            </div>

            <div class="sys-tags">
                <div class="sys-tag">DATA RESS NONTRUE FORMAT TEXT PER LINE</div>
                <div class="sys-tag">OTOMATIS TERKIRIM SETELAH DI ACC DAN DI PERIKSA ADMIN</div>
            </div>
        </section>

        <section class="stock-accordion" aria-label="Daftar stok produk" data-stock-tabs>
            <div class="stock-accordion-heading">
                <div>
                    <h2>Stok Produk</h2>
                    <p>Pilih kategori untuk melihat detail dan stok yang tersedia.</p>
                </div>
                <span class="badge">{{ variants|length }} Kategori</span>
            </div>

            <div class="stock-tabs" role="tablist" aria-label="Kategori stok">
                {% for key, item in variants.items() %}
                <button
                    type="button"
                    class="stock-tab"
                    id="stock-tab-{{ loop.index0 }}"
                    role="tab"
                    aria-controls="stock-panel-{{ loop.index0 }}"
                    aria-selected="{{ 'true' if loop.first else 'false' }}"
                    tabindex="{{ '0' if loop.first else '-1' }}"
                    data-stock-tab="{{ loop.index0 }}">
                    <span class="stock-tab-name">{{ item.name }}</span>
                    <span class="stock-tab-count">{{ stocks[key] }} File</span>
                </button>
                {% endfor %}
            </div>

            {% for key, item in variants.items() %}
            <div
                class="stock-panel"
                id="stock-panel-{{ loop.index0 }}"
                role="tabpanel"
                aria-labelledby="stock-tab-{{ loop.index0 }}"
                data-stock-panel="{{ loop.index0 }}"
                {% if not loop.first %}hidden{% endif %}>
                <div class="product-card">
                    <div>
                        <span class="badge">{{ item.badge }}</span>
                        <h2 style="font-size:1.28rem; font-weight:800; color:var(--navy);">{{ item.name }}</h2>
                        <p style="font-size:0.87rem; color:var(--text-muted); margin-top:6px;">{{ item.desc }}</p>
                        <div class="price-tag">{{ item.price | rp }}</div>
                        <div style="font-size:0.8rem; font-weight:700; color:var(--cyan);">{{ item.lines }}</div>
                        <div class="stock-box">
                            <span>Stok Tersedia:</span>
                            <span class="stock-num">{{ stocks[key] }} File</span>
                        </div>
                    </div>

                    <form action="/checkout" method="POST">
                        <input type="hidden" name="variant" value="{{ key }}">
                        <div class="form-group">
                            <label>Jumlah Beli (File .txt)</label>
                            <input type="number" name="qty" min="1" max="{{ stocks[key] if stocks[key] > 0 else 1 }}" value="1" required {% if stocks[key] == 0 %}disabled{% endif %}>
                        </div>
                        {% if stocks[key] > 0 %}
                            <button type="submit" class="btn btn-primary" style="width:100%; justify-content:center; padding:12px;">Beli Sekarang →</button>
                        {% else %}
                            <button type="button" class="btn" style="width:100%; justify-content:center; background:rgba(15, 23, 42, 0.7); color:#94a3b8; cursor:not-allowed;" disabled>Stok Habis</button>
                        {% endif %}
                    </form>
                </div>
            </div>
            {% endfor %}
        </section>

        <script>
        (function () {
            const roots = document.querySelectorAll('[data-stock-tabs]');
            roots.forEach(function (root) {
                const tabs = Array.from(root.querySelectorAll('[data-stock-tab]'));
                const panels = Array.from(root.querySelectorAll('[data-stock-panel]'));

                function activate(index, moveFocus) {
                    tabs.forEach(function (tab, i) {
                        const selected = i === index;
                        tab.setAttribute('aria-selected', selected ? 'true' : 'false');
                        tab.tabIndex = selected ? 0 : -1;
                    });
                    panels.forEach(function (panel, i) {
                        panel.hidden = i !== index;
                    });
                    if (moveFocus && tabs[index]) tabs[index].focus();
                }

                tabs.forEach(function (tab, index) {
                    tab.addEventListener('click', function () { activate(index, false); });
                    tab.addEventListener('keydown', function (event) {
                        let next = index;
                        if (event.key === 'ArrowRight') next = (index + 1) % tabs.length;
                        else if (event.key === 'ArrowLeft') next = (index - 1 + tabs.length) % tabs.length;
                        else if (event.key === 'Home') next = 0;
                        else if (event.key === 'End') next = tabs.length - 1;
                        else return;
                        event.preventDefault();
                        activate(next, true);
                    });
                });

                if (tabs.length) activate(0, false);
            });
        })();
        </script>
        <section class="info-grid">
            <div class="card info-card" style="justify-content:flex-start;">
                <span class="badge">PANDUAN SINGKAT</span>
                <h3 style="font-size:1.2rem; font-weight:800; color:var(--navy);">Penjelasan Umum Ress Nontrue</h3>
                <ul class="info-list">
                    <li><b>Apa itu Data Ress Nontrue?</b>Kumpulan log data akun Roblox yang disusun rapi dalam format teks per baris di dalam file <code>.txt</code> sesuai paket variannya.</li>
                    <li><b>Lock Stok Setelah Bukti Dikirim</b>Saat kamu scan QRIS dan mengirim bukti bayar, invoice dibuat dan stok langsung dikunci otomatis ke status <code>PENDING</code> agar tidak terserobot pembeli lain.</li>
                    <li><b>1 File Pesanan = 1 File .txt</b>Jika pesan 5 file, kamu akan menerima 5 file <code>.txt</code> terpisah (masing-masing sesuai isi file paketnya).</li>
                </ul>
            </div>
            <div class="card info-card" style="justify-content:flex-start;">
                <span class="badge">KEAMANAN TRANSAKSI</span>
                <h3 style="font-size:1.2rem; font-weight:800; color:var(--navy);">Verified Payment &amp; Bug report</h3>
                <ul class="info-list">
                    <li><b>Wajib ACC Admin Terlebih Dahulu</b>Admin akan mengecek kesesuaian nominal dan bukti transfer sebelum membuka akses unduhan file.</li>
                    <li><b>File TXT Per Item (PSN-Kode-1.txt, dst.)</b>Begitu di-ACC, setiap file yang kamu pesan siap diunduh satu per satu maupun sekaligus.</li>
                    <li><b>Bug report &amp; Chat Admin</b>Jika menemukan bug atau kendala, buka menu <a href="/bug-report" style="color:#38bdf8; font-weight:700;">Bug report</a> atau <a href="/messages" style="color:#38bdf8; font-weight:700;">Chat Admin</a>.</li>
                </ul>
            </div>
        </section>
    </div>
    """
    return render_page(html, variants=variants, stocks=stocks)

@app.route('/tutorial-method')
def tutorial_method():
    conn = get_db()
    cur = conn.cursor()
    allowed, fresh_qty, is_admin_view = can_access_tutorial(cur)
    if not allowed:
        cur.close()
        conn.close()
        pct = min(100, int((fresh_qty / REQUIRED_FRESH_FILES) * 100))
        html = '''
        <div class="card lock-box">
            <span class="badge" style="margin:0 auto 12px;">AKSES TERKUNCI</span>
            <h2 style="font-size:1.5rem; font-weight:800; color:var(--navy);">Tutorial Method Nontrue</h2>
            <p style="color:var(--text-muted); margin-top:8px; font-size:0.92rem;">
                Menu ini terkunci untuk pengunjung maupun buyer yang belum memenuhi syarat.
                Untuk membuka bagian method nontrue, minimal harus membeli <b>{{ required_files }} file Ress Fresh (Nontrue Standar / reguler)</b> yang sudah berstatus <b>APPROVED</b>.
            </p>
            <div class="lock-progress-track">
                <div class="lock-progress-fill" style="width:{{ pct }}%;"></div>
            </div>
            <div style="font-size:0.86rem; font-weight:700; color:#7dd3fc;">
                Progres Ress Fresh (APPROVED): {{ fresh_qty }} / {{ required_files }} File
            </div>
            <div style="display:flex; gap:10px; justify-content:center; flex-wrap:wrap; margin-top:20px;">
                {% if not session.get('user_id') %}
                    <a href="/login" class="btn btn-primary">Login Akun</a>
                    <a href="/register" class="btn btn-outline">Daftar Akun</a>
                {% else %}
                    <a href="/" class="btn btn-primary">Beli Ress Fresh</a>
                    <a href="/riwayat-pesanan" class="btn btn-outline">Cek Riwayat Pesanan</a>
                {% endif %}
            </div>
        </div>
        '''
        return render_page(html, fresh_qty=fresh_qty, required_files=REQUIRED_FRESH_FILES, pct=pct)

    cur.execute("SELECT id, title, body_text, gdrive_url, sort_order, created_at, updated_at FROM tutorial_methods ORDER BY sort_order ASC, id ASC")
    methods = cur.fetchall()
    cur.close()
    conn.close()

    html = '''
    <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px; margin-bottom:16px;">
        <div>
            <h2 class="section-heading" style="font-size:1.5rem;">Tutorial Method Nontrue</h2>
            <span class="section-sub">
                {% if is_admin_view %}
                    Mode Admin — Tambah, edit, dan hapus bagian (teks &amp; link Google Drive)
                {% else %}
                    Geser / slide setiap bagian satu per satu ({{ methods|length }} bagian tersedia)
                {% endif %}
            </span>
        </div>
        <a href="/" class="btn btn-outline">← Halaman Utama</a>
    </div>

    {% if methods %}
        <div class="method-tabs" id="methodTabs">
            {% for m in methods %}
            <button type="button" class="method-tab-btn {% if loop.first %}active{% endif %}" data-index="{{ loop.index0 }}">
                {{ m.title }}
            </button>
            {% endfor %}
        </div>

        <div class="method-slider-viewport no-copy-zone" id="methodViewport">
            <div class="method-slider-track" id="methodTrack">
                {% for m in methods %}
                <div class="method-slide">
                    <div style="display:flex; justify-content:space-between; align-items:center; gap:10px; flex-wrap:wrap; margin-bottom:10px;">
                        <span class="badge" style="margin-bottom:0;">BAGIAN {{ loop.index }} DARI {{ methods|length }}</span>
                        <small style="color:var(--text-muted);">Diperbarui: {{ m.updated_at }}</small>
                    </div>
                    <h3 style="font-size:1.35rem; font-weight:800; color:var(--navy); margin-bottom:10px;">{{ m.title }}</h3>
                    <div style="font-size:0.93rem; color:#e2e8f0; white-space:pre-line; background:var(--blue-soft); padding:15px 17px; border-radius:12px; border:1px solid rgba(125, 211, 252, 0.2);">{{ m.body_text }}</div>

                    {% if m.gdrive_url %}
                    <div class="drive-action-box">
                        <div>
                            <div style="font-size:0.8rem; font-weight:800; color:#7dd3fc;">AKSES LINK GOOGLE DRIVE</div>
                            <div style="font-size:0.84rem; color:#cbd5e1;">Wajib isi username email kamu terlebih dahulu untuk langsung masuk ke tujuan Google Drive.</div>
                        </div>
                        <form action="/tutorial-method/access/{{ m.id }}" method="POST" target="_blank" class="drive-email-form">
                            <div style="flex:1; min-width:220px;">
                                <label for="email_user_{{ m.id }}">Username Email (Wajib Diisi)</label>
                                <input id="email_user_{{ m.id }}" type="text" name="email_username" placeholder="Contoh: namauser@gmail.com atau username_email" required>
                            </div>
                            <button type="submit" draggable="false" class="btn btn-primary js-drive-link" style="padding:10px 18px;">
                                Buka Google Drive →
                            </button>
                        </form>
                    </div>
                    {% endif %}
                </div>
                {% endfor %}
            </div>
        </div>

        <div class="slider-controls">
            <button type="button" class="btn btn-outline" id="prevMethodBtn">← Sebelumnya</button>
            <div class="slider-dots" id="methodDots">
                {% for m in methods %}
                <button type="button" class="slider-dot {% if loop.first %}active{% endif %}" data-index="{{ loop.index0 }}" aria-label="Ke bagian {{ loop.index }}"></button>
                {% endfor %}
            </div>
            <button type="button" class="btn btn-primary" id="nextMethodBtn">Berikutnya →</button>
        </div>
    {% else %}
        <div class="card" style="text-align:center; padding:28px; margin-bottom:20px;">
            <p style="color:var(--text-muted);">Belum ada bagian method nontrue yang ditambahkan admin.</p>
        </div>
    {% endif %}

    {% if is_admin_view %}
    <div class="card" style="margin-top:26px;">
        <span class="badge">PANEL KELOLA METHOD (KHUSUS ADMIN)</span>
        <h3 style="font-size:1.15rem; font-weight:800; color:var(--navy); margin-bottom:14px;">Tambah Bagian Method Nontrue Baru</h3>
        <form action="/tutorial-method/add" method="POST">
            <div class="grid-2" style="margin-bottom:0; gap:14px;">
                <div class="form-group">
                    <label>Judul Bagian / Kolom</label>
                    <input type="text" name="title" placeholder="Contoh: Method nontrue 1" required>
                </div>
                <div class="form-group">
                    <label>Urutan Slide (Angka)</label>
                    <input type="number" name="sort_order" value="{{ (methods|length) + 1 }}" min="0">
                </div>
            </div>
            <div class="form-group">
                <label>Link Google Drive</label>
                <input type="url" name="gdrive_url" placeholder="https://drive.google.com/..." required>
            </div>
            <div class="form-group">
                <label>Teks Penjelasan / Catatan</label>
                <textarea name="body_text" rows="3" placeholder="Tulis penjelasan method di sini..." required></textarea>
            </div>
            <button type="submit" class="btn btn-success" style="padding:10px 18px;">+ Simpan Bagian Method</button>
        </form>

        {% if methods %}
        <div style="margin-top:24px; padding-top:18px; border-top:1px solid rgba(125, 211, 252, 0.18);">
            <h4 style="font-size:1rem; font-weight:800; color:#7dd3fc; margin-bottom:12px;">Edit / Hapus Bagian yang Sudah Ada</h4>
            {% for m in methods %}
            <div class="config-box" style="margin-bottom:14px;">
                <div style="display:flex; justify-content:space-between; align-items:center; gap:10px; flex-wrap:wrap; margin-bottom:10px;">
                    <b style="color:#ffffff;">#{{ loop.index }} — {{ m.title }}</b>
                    <form action="/tutorial-method/delete/{{ m.id }}" method="POST" style="display:inline;">
                        <button type="submit" class="btn btn-danger" style="padding:5px 11px; font-size:0.78rem;">Hapus Bagian</button>
                    </form>
                </div>
                <form action="/tutorial-method/edit/{{ m.id }}" method="POST">
                    <div class="grid-2" style="margin-bottom:0; gap:12px;">
                        <div class="form-group">
                            <label>Judul Bagian</label>
                            <input type="text" name="title" value="{{ m.title }}" required>
                        </div>
                        <div class="form-group">
                            <label>Urutan Slide</label>
                            <input type="number" name="sort_order" value="{{ m.sort_order }}" min="0">
                        </div>
                    </div>
                    <div class="form-group">
                        <label>Link Google Drive</label>
                        <input type="url" name="gdrive_url" value="{{ m.gdrive_url or '' }}" placeholder="https://drive.google.com/..." required>
                    </div>
                    <div class="form-group">
                        <label>Teks</label>
                        <textarea name="body_text" rows="3" required>{{ m.body_text }}</textarea>
                    </div>
                    <button type="submit" class="btn btn-primary" style="padding:8px 15px; font-size:0.82rem;">Simpan Perubahan Bagian</button>
                </form>
            </div>
            {% endfor %}
        </div>
        {% endif %}
    </div>
    {% endif %}

    <script>
        (function() {
            const track = document.getElementById('methodTrack');
            const viewport = document.getElementById('methodViewport');
            if (!track || !viewport) return;

            const slides = Array.from(track.children);
            const total = slides.length;
            if (!total) return;

            const tabs = Array.from(document.querySelectorAll('.method-tab-btn'));
            const dots = Array.from(document.querySelectorAll('.slider-dot'));
            const prevBtn = document.getElementById('prevMethodBtn');
            const nextBtn = document.getElementById('nextMethodBtn');

            let current = 0;

            function goToSlide(idx) {
                current = ((idx % total) + total) % total;
                track.style.transform = `translateX(-${current * 100}%)`;
                tabs.forEach((t, i) => t.classList.toggle('active', i === current));
                dots.forEach((d, i) => d.classList.toggle('active', i === current));
            }

            tabs.forEach(t => t.addEventListener('click', () => goToSlide(parseInt(t.dataset.index, 10) || 0)));
            dots.forEach(d => d.addEventListener('click', () => goToSlide(parseInt(d.dataset.index, 10) || 0)));
            if (prevBtn) prevBtn.addEventListener('click', () => goToSlide(current - 1));
            if (nextBtn) nextBtn.addEventListener('click', () => goToSlide(current + 1));

            let startX = 0;
            let isDragging = false;
            viewport.addEventListener('touchstart', (e) => {
                if (!e.touches || !e.touches.length) return;
                startX = e.touches[0].clientX;
                isDragging = true;
            }, { passive: true });
            viewport.addEventListener('touchend', (e) => {
                if (!isDragging || !e.changedTouches || !e.changedTouches.length) return;
                const diffX = e.changedTouches[0].clientX - startX;
                isDragging = false;
                if (Math.abs(diffX) > 45) {
                    if (diffX < 0) goToSlide(current + 1);
                    else goToSlide(current - 1);
                }
            }, { passive: true });

            viewport.addEventListener('copy', (e) => {
                if (['INPUT', 'TEXTAREA'].includes((e.target.tagName || '').toUpperCase())) return;
                e.preventDefault();
            });
            viewport.addEventListener('cut', (e) => {
                if (['INPUT', 'TEXTAREA'].includes((e.target.tagName || '').toUpperCase())) return;
                e.preventDefault();
            });
            viewport.addEventListener('contextmenu', (e) => {
                if (['INPUT', 'TEXTAREA'].includes((e.target.tagName || '').toUpperCase())) return;
                e.preventDefault();
            });
            viewport.addEventListener('dragstart', (e) => e.preventDefault());
            document.addEventListener('keydown', (e) => {
                const active = document.activeElement;
                if (active && ['INPUT', 'TEXTAREA'].includes((active.tagName || '').toUpperCase())) return;
                if (!viewport.contains(active) && !window.getSelection()?.toString()) return;
                if ((e.ctrlKey || e.metaKey) && ['c', 'C', 'x', 'X', 'u', 'U'].includes(e.key)) {
                    e.preventDefault();
                }
            });

            goToSlide(0);
        })();
    </script>
    '''
    return render_page(html, methods=methods, is_admin_view=is_admin_view)

@app.route('/tutorial-method/access/<int:method_id>', methods=['POST'])
def tutorial_method_access(method_id):
    conn = get_db()
    cur = conn.cursor()
    allowed, _, _ = can_access_tutorial(cur)
    if not allowed:
        cur.close()
        conn.close()
        flash("Kamu belum memenuhi syarat minimal 2 file Ress Fresh (APPROVED).")
        return redirect(url_for('tutorial_method'))

    email_username = (request.form.get('email_username') or '').strip()
    if not email_username:
        cur.close()
        conn.close()
        flash("Username email wajib diisi sebelum membuka link Google Drive.")
        return redirect(url_for('tutorial_method'))

    cur.execute("SELECT id, title, gdrive_url FROM tutorial_methods WHERE id = %s", (method_id,))
    row = cur.fetchone()
    if not row:
        cur.close()
        conn.close()
        flash("Bagian method tidak ditemukan.")
        return redirect(url_for('tutorial_method'))

    safe_url = sanitize_gdrive_url(row.get('gdrive_url'))
    if not safe_url:
        cur.close()
        conn.close()
        flash("Link Google Drive tidak valid atau belum diatur.")
        return redirect(url_for('tutorial_method'))

    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    actor_id = int(session.get('user_id') or 0)
    actor_name = session.get('username') or 'Admin'
    cur.execute('''INSERT INTO tutorial_email_submissions
        (user_id, username, method_id, method_title, email_address, created_at)
        VALUES (%s, %s, %s, %s, %s, %s)''',
        (actor_id, actor_name, row['id'], row['title'], email_username, now_str))
    conn.commit()
    cur.close()
    conn.close()
    return redirect(safe_url)

@app.route('/tutorial-method/go/<int:method_id>')
def tutorial_method_go(method_id):
    conn = get_db()
    cur = conn.cursor()
    allowed, _, _ = can_access_tutorial(cur)
    if not allowed:
        cur.close()
        conn.close()
        flash("Kamu belum memenuhi syarat minimal 2 file Ress Fresh (APPROVED).")
        return redirect(url_for('tutorial_method'))

    cur.execute("SELECT gdrive_url FROM tutorial_methods WHERE id = %s", (method_id,))
    row = cur.fetchone()
    cur.close()
    conn.close()

    safe_url = sanitize_gdrive_url((row or {}).get('gdrive_url'))
    if not safe_url:
        flash("Link Google Drive tidak valid atau belum diatur.")
        return redirect(url_for('tutorial_method'))
    return redirect(safe_url)

@app.route('/tutorial-method/add', methods=['POST'])
def add_tutorial_method():
    if not admin_unlocked():
        return redirect(url_for('admin_pin_verify'))
    title = request.form.get('title', '').strip()
    body_text = request.form.get('body_text', '').strip()
    gdrive_url = sanitize_gdrive_url(request.form.get('gdrive_url', ''))
    try:
        sort_order = int(request.form.get('sort_order', 0))
    except ValueError:
        sort_order = 0

    if not title or not body_text:
        flash("Judul dan teks bagian method wajib diisi.")
        return redirect(url_for('tutorial_method'))
    if not gdrive_url:
        flash("Link Google Drive harus valid (drive.google.com atau docs.google.com).")
        return redirect(url_for('tutorial_method'))

    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    conn = get_db()
    cur = conn.cursor()
    cur.execute('''INSERT INTO tutorial_methods
        (title, body_text, gdrive_url, sort_order, created_at, updated_at)
        VALUES (%s, %s, %s, %s, %s, %s)''',
        (title, body_text, gdrive_url, sort_order, now_str, now_str))
    conn.commit()
    cur.close()
    conn.close()
    flash(f"Bagian '{title}' berhasil ditambahkan ke Tutorial Method Nontrue.")
    return redirect(url_for('tutorial_method'))

@app.route('/tutorial-method/edit/<int:method_id>', methods=['POST'])
def edit_tutorial_method(method_id):
    if not admin_unlocked():
        return redirect(url_for('admin_pin_verify'))
    title = request.form.get('title', '').strip()
    body_text = request.form.get('body_text', '').strip()
    gdrive_url = sanitize_gdrive_url(request.form.get('gdrive_url', ''))
    try:
        sort_order = int(request.form.get('sort_order', 0))
    except ValueError:
        sort_order = 0

    if not title or not body_text:
        flash("Judul dan teks bagian method wajib diisi.")
        return redirect(url_for('tutorial_method'))
    if not gdrive_url:
        flash("Link Google Drive harus valid (drive.google.com atau docs.google.com).")
        return redirect(url_for('tutorial_method'))

    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "UPDATE tutorial_methods SET title = %s, body_text = %s, gdrive_url = %s, sort_order = %s, updated_at = %s WHERE id = %s",
        (title, body_text, gdrive_url, sort_order, now_str, method_id)
    )
    conn.commit()
    cur.close()
    conn.close()
    flash(f"Bagian '{title}' berhasil diperbarui.")
    return redirect(url_for('tutorial_method'))

@app.route('/tutorial-method/delete/<int:method_id>', methods=['POST'])
def delete_tutorial_method(method_id):
    if not admin_unlocked():
        return redirect(url_for('admin_pin_verify'))
    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM tutorial_methods WHERE id = %s RETURNING title", (method_id,))
    deleted = cur.fetchone()
    conn.commit()
    cur.close()
    conn.close()
    flash(f"Bagian '{deleted['title']}' dihapus." if deleted else "Bagian tidak ditemukan.")
    return redirect(url_for('tutorial_method'))

@app.route('/riwayat-pesanan')
def riwayat_transaksi():
    if not session.get('user_id'):
        flash("Silakan masuk terlebih dahulu untuk melihat riwayat transaksi.")
        return redirect(url_for('login'))

    conn = get_db()
    cur = conn.cursor()
    variants = get_variants(cur)
    cur.execute("SELECT invoice, variant, qty, final_total, status, created_at FROM orders WHERE user_id = %s ORDER BY id DESC", (session['user_id'],))
    my_orders = cur.fetchall()
    cur.close()
    conn.close()

    html = '''
    <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px; margin-bottom:16px;">
        <div>
            <h2 class="section-heading" style="font-size:1.5rem;">Riwayat Pesanan</h2>
            <span class="section-sub">Seluruh riwayat transaksi milik akun {{ session.get('username') }}</span>
        </div>
        <a href="/" class="btn btn-outline">← Halaman Utama</a>
    </div>
    <div class="table-wrap">
        <table>
            <thead>
                <tr><th>Invoice</th><th>Varian</th><th>Jumlah</th><th>Total Bayar</th><th>Status</th><th>Waktu</th><th>Aksi</th></tr>
            </thead>
            <tbody>
                {% for r in my_orders %}
                <tr>
                    <td><b>{{ r.invoice }}</b></td>
                    <td>{{ variants[r.variant].name if r.variant in variants else r.variant }}</td>
                    <td><b>{{ r.qty }} File</b></td>
                    <td><b>{{ r.final_total | rp }}</b></td>
                    <td><span class="status-pill st-{{ r.status }}">{{ r.status }}</span></td>
                    <td><small style="color:var(--text-muted);">{{ r.created_at }}</small></td>
                    <td><a href="/order/{{ r.invoice }}" class="btn btn-primary" style="padding:6px 12px; font-size:0.8rem;">Buka Detail</a></td>
                </tr>
                {% else %}
                <tr><td colspan="7" style="text-align:center; padding:24px; color:var(--text-muted);">Kamu belum memiliki riwayat transaksi.</td></tr>
                {% endfor %}
            </tbody>
        </table>
    </div>
    '''
    return render_page(html, my_orders=my_orders, variants=variants)

@app.route('/cs-chat', methods=['GET', 'POST'])
def cs_chat_legacy():
    return redirect(url_for('user_messages'))

@app.route('/refund', methods=['GET', 'POST'])
def refund_page():
    if not session.get('user_id'):
        flash("Silakan masuk terlebih dahulu untuk mengajukan reffund saldo.")
        return redirect(url_for('login'))

    conn = get_db()
    cur = conn.cursor()
    if request.method == 'POST':
        invoice = request.form.get('invoice', '').strip().upper()
        payment_number = request.form.get('payment_number', '').strip()
        reason = request.form.get('reason', '').strip()
        qris_file_obj = request.files.get('refund_qris')

        if not invoice or not payment_number or not reason:
            flash("Kode invoice, nomor payment, dan alasan reffund wajib diisi.")
            cur.close()
            conn.close()
            return redirect(url_for('refund_page'))

        cur.execute("SELECT * FROM orders WHERE invoice = %s AND user_id = %s", (invoice, session['user_id']))
        order_row = cur.fetchone()
        if not order_row:
            flash("Kode invoice tidak ditemukan pada akunmu.")
            cur.close()
            conn.close()
            return redirect(url_for('refund_page'))

        cur.execute("SELECT id FROM refund_requests WHERE invoice = %s AND user_id = %s AND status = 'PENDING'", (invoice, session['user_id']))
        if cur.fetchone():
            flash(f"Pengajuan reffund untuk invoice {invoice} sudah ada dan sedang diproses.")
            cur.close()
            conn.close()
            return redirect(url_for('refund_page'))

        saved_qris = qris_bytes = qris_mime = None
        if qris_file_obj and qris_file_obj.filename:
            ext = os.path.splitext(qris_file_obj.filename)[1].lower()
            if ext not in IMAGE_EXTS:
                flash("Format QRIS harus gambar (.png, .jpg, .jpeg, .webp).")
                cur.close()
                conn.close()
                return redirect(url_for('refund_page'))
            saved_qris = secure_filename(f"{invoice}_refund_qris_{random.randint(1000,9999)}{ext}")
            qris_bytes = qris_file_obj.read()
            qris_mime = qris_file_obj.mimetype or 'image/png'

        cur.execute('''INSERT INTO refund_requests
            (user_id, username, invoice, amount, payment_number, qris_file, qris_data, qris_mime, reason, status, created_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'PENDING', %s)''',
            (session['user_id'], session['username'], invoice, order_row['final_total'],
             payment_number, saved_qris, bytes(qris_bytes) if qris_bytes else None,
             qris_mime, reason, datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
        conn.commit()
        cur.close()
        conn.close()
        flash(f"Pengajuan reffund saldo untuk invoice {invoice} berhasil dikirim.")
        return redirect(url_for('refund_page'))

    cur.execute("SELECT * FROM refund_requests WHERE user_id = %s ORDER BY id DESC", (session['user_id'],))
    my_refunds = cur.fetchall()
    cur.close()
    conn.close()

    html = '''
    <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px; margin-bottom:18px;">
        <div>
            <h2 class="section-heading" style="font-size:1.5rem;">Reffund saldo</h2>
            <span class="section-sub">Ajukan reffund saldo dengan nomor payment + QRIS (jika ada)</span>
        </div>
        <a href="/" class="btn btn-outline">← Halaman Utama</a>
    </div>
    <div style="max-width:600px; margin-bottom:24px;" class="card">
        <form method="POST" enctype="multipart/form-data">
            <div class="form-group"><label>Kode invoice yg ingin di reffund</label><input type="text" name="invoice" placeholder="Contoh: PSN-XXXX-XXXX-XXXX" required></div>
            <div class="form-group"><label>Nomor payment (DANA / OVO / GoPay / Rekening)</label><input type="text" name="payment_number" placeholder="Contoh: DANA 08xxxxxxxxxx" required></div>
            <div class="form-group"><label>QRIS tujuan reffund (jika ada)</label><input type="file" name="refund_qris" accept="image/*"></div>
            <div class="form-group"><label>Alasan reffund</label><textarea name="reason" rows="3" placeholder="Jelaskan kendala..." required></textarea></div>
            <button type="submit" class="btn btn-primary" style="width:100%; justify-content:center; padding:11px;">Ajukan Reffund saldo</button>
        </form>
    </div>
    <h3 class="section-heading" style="margin-bottom:10px;">Riwayat Pengajuan Reffund saldo</h3>
    <div class="table-wrap">
        <table>
            <thead>
                <tr><th>Kode invoice</th><th>Nominal</th><th>Nomor payment</th><th>QRIS</th><th>Alasan</th><th>Status</th><th>Waktu</th></tr>
            </thead>
            <tbody>
                {% for r in my_refunds %}
                <tr>
                    <td><b>{{ r.invoice }}</b></td>
                    <td><b>{{ r.amount | rp }}</b></td>
                    <td><code class="pass-box">{{ r.payment_number }}</code></td>
                    <td>{% if r.qris_file %}<span style="color:#6ee7b7; font-size:0.78rem; font-weight:700;">Ada</span>{% else %}-{% endif %}</td>
                    <td>{{ r.reason }}</td>
                    <td><span class="status-pill st-{{ r.status }}">{{ r.status }}</span></td>
                    <td><small style="color:var(--text-muted);">{{ r.created_at }}</small></td>
                </tr>
                {% else %}
                <tr><td colspan="7" style="text-align:center; padding:24px; color:var(--text-muted);">Belum ada pengajuan reffund saldo.</td></tr>
                {% endfor %}
            </tbody>
        </table>
    </div>
    '''
    return render_page(html, my_refunds=my_refunds)

@app.route('/bug-report', methods=['GET', 'POST'])
def bug_report():
    if request.method == 'POST':
        reporter = (session.get('username') or request.form.get('reporter') or 'Guest').strip()
        page_url = request.form.get('page_url', '/').strip()
        description = request.form.get('description', '').strip()
        if not description:
            flash("Silakan tulis detail bug terlebih dahulu.")
            return redirect(url_for('bug_report'))

        conn = get_db()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO bug_reports (reporter, page_url, description, created_at) VALUES (%s, %s, %s, %s)",
            (reporter, page_url, description, datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
        )
        conn.commit()
        cur.close()
        conn.close()
        flash("Laporan bug berhasil dikirim.")
        return redirect(url_for('bug_report'))

    html = '''
    <div style="max-width:600px; margin:16px auto;" class="card">
        <span class="badge">LAPORAN MASALAH</span>
        <h2 style="font-size:1.45rem; font-weight:800; color:var(--navy); margin-bottom:14px;">Bug report</h2>
        <form method="POST">
            {% if not session.get('user_id') %}
            <div class="form-group"><label>Nama / Username</label><input type="text" name="reporter" placeholder="Minimal 8 huruf/angka" required></div>
            {% endif %}
            <div class="form-group"><label>Halaman / Fitur</label><input type="text" name="page_url" value="/" required></div>
            <div class="form-group"><label>Deskripsi Bug</label><textarea name="description" rows="4" placeholder="Jelaskan kendala..." required></textarea></div>
            <button type="submit" class="btn btn-primary" style="padding:10px 18px;">Kirim Bug report</button>
        </form>
    </div>
    '''
    return render_page(html)

@app.route('/profile', methods=['GET', 'POST'])
def profile():
    if not session.get('user_id'):
        flash("Silakan masuk terlebih dahulu untuk membuka Profile.")
        return redirect(url_for('login'))

    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM users WHERE id = %s", (session['user_id'],))
    user = cur.fetchone()
    if not user:
        cur.close()
        conn.close()
        session.clear()
        return redirect(url_for('login'))

    if request.method == 'POST':
        old_pw = request.form.get('old_password', '')
        new_pw = request.form.get('new_password', '')
        confirm_pw = request.form.get('confirm_password', '')
        can_change, cd_msg = get_password_cooldown_status(user['last_pw_change'])
        if not can_change:
            flash(f"Belum bisa ganti password: {cd_msg}.")
        elif old_pw != user['password']:
            flash("Password lama tidak sesuai.")
        elif not ALNUM_8_PATTERN.match(new_pw):
            flash("Password baru minimal 8 huruf/angka.")
        elif new_pw != confirm_pw:
            flash("Konfirmasi password baru tidak cocok.")
        else:
            now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            cur.execute("UPDATE users SET password = %s, last_pw_change = %s WHERE id = %s", (new_pw, now_str, user['id']))
            cur.execute("INSERT INTO password_logs (user_id, username, old_password, new_password, changed_at) VALUES (%s, %s, %s, %s, %s)",
                        (user['id'], user['username'], user['password'], new_pw, now_str))
            conn.commit()
            flash("Password berhasil diperbarui!")
            cur.execute("SELECT * FROM users WHERE id = %s", (session['user_id'],))
            user = cur.fetchone()

    cur.close()
    conn.close()
    can_change_pw, pw_cooldown_text = get_password_cooldown_status(user['last_pw_change'])

    html = '''
    <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px; margin-bottom:18px;">
        <div>
            <h2 class="section-heading" style="font-size:1.5rem;">Profile — {{ user.username }}</h2>
            <span class="section-sub">Pengaturan akun &amp; ganti password (cooldown 7 hari)</span>
        </div>
        <a href="/" class="btn btn-outline">← Halaman Utama</a>
    </div>
    <div class="grid-3">
        <div class="stat-card"><div class="stat-label">Username</div><div class="stat-val" style="font-size:1.2rem;">{{ user.username }}</div></div>
        <div class="stat-card"><div class="stat-label">WhatsApp</div><div class="stat-val" style="font-size:1.2rem;">{{ user.whatsapp }}</div></div>
        <div class="stat-card"><div class="stat-label">Cooldown Password</div><div class="stat-val" style="font-size:0.92rem; color:{% if can_change_pw %}#6ee7b7{% else %}#fcd34d{% endif %};">{{ pw_cooldown_text }}</div></div>
    </div>
    <div class="card pw-card">
        <div class="pw-card-header"><h3 style="font-size:1.15rem; font-weight:800; color:var(--navy);">Ganti Password</h3></div>
        <form method="POST">
            <div class="form-group"><label>Password Saat Ini</label><input type="password" name="old_password" required></div>
            <div class="form-group"><label>Password Baru (Min. 8 Huruf/Angka)</label><input type="password" name="new_password" pattern="[A-Za-z0-9]{8,}" minlength="8" required></div>
            <div class="form-group"><label>Konfirmasi Password Baru</label><input type="password" name="confirm_password" pattern="[A-Za-z0-9]{8,}" minlength="8" required></div>
            {% if can_change_pw %}
                <button type="submit" class="btn btn-primary" style="width:100%; justify-content:center; padding:11px;">Simpan Password Baru</button>
            {% else %}
                <button type="button" class="btn" style="width:100%; justify-content:center; padding:11px; background:rgba(15,23,42,0.75); color:#94a3b8; cursor:not-allowed;" disabled>Menunggu Cooldown 7 Hari</button>
            {% endif %}
        </form>
    </div>
    '''
    return render_page(html, user=user, can_change_pw=can_change_pw, pw_cooldown_text=pw_cooldown_text)

@app.route('/reset-password', methods=['GET', 'POST'])
def reset_password_request():
    if is_rate_limited(f"resetpw:{get_client_ip()}", limit=8, window_sec=60):
        flash("Terlalu banyak permintaan reset password. Coba lagi 1 menit lagi.")
        return redirect(url_for('reset_password_request'))

    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        whatsapp = request.form.get('whatsapp', '').strip()
        if not username or not whatsapp:
            flash("Username dan nomor WhatsApp wajib diisi.")
            return redirect(url_for('reset_password_request'))

        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT id, username, whatsapp FROM users WHERE username = %s AND whatsapp = %s", (username, whatsapp))
        user = cur.fetchone()
        if not user:
            cur.close()
            conn.close()
            flash("Kombinasi username dan nomor WhatsApp tidak ditemukan.")
            return redirect(url_for('reset_password_request'))

        cur.execute("SELECT id FROM password_reset_requests WHERE user_id = %s AND status = 'PENDING'", (user['id'],))
        if cur.fetchone():
            cur.close()
            conn.close()
            flash("Permintaan reset password untuk akun ini sudah berstatus PENDING. Tunggu proses admin.")
            return redirect(url_for('reset_password_request'))

        now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        cur.execute(
            "INSERT INTO password_reset_requests (user_id, username, whatsapp, status, created_at) VALUES (%s, %s, %s, 'PENDING', %s)",
            (user['id'], user['username'], user['whatsapp'], now_str)
        )
        conn.commit()
        cur.close()
        conn.close()
        flash("Permintaan reset password berhasil dikirim. Menunggu persetujuan admin.")
        return redirect(url_for('login'))

    html = '''
    <div style="max-width:430px; margin:32px auto;" class="card">
        <span class="badge">AKUN</span>
        <h2 style="font-size:1.45rem; font-weight:800; margin-bottom:10px; color:var(--navy);">Reset Password</h2>
        <p style="font-size:0.84rem; color:var(--text-muted); margin-bottom:14px;">Masukkan username dan nomor WhatsApp terdaftar untuk mengajukan reset password ke admin.</p>
        <form method="POST">
            <div class="form-group"><label>Username</label><input type="text" name="username" required></div>
            <div class="form-group"><label>Nomor WhatsApp Terdaftar</label><input type="text" name="whatsapp" placeholder="08xxxxxxxxxx" required></div>
            <button type="submit" class="btn btn-primary" style="width:100%; justify-content:center; padding:11px;">Ajukan Reset Password</button>
        </form>
        <p style="margin-top:14px; font-size:0.85rem; text-align:center; color:var(--text-muted);"><a href="/login" style="color:#38bdf8; font-weight:700;">← Kembali ke Login</a></p>
    </div>
    '''
    return render_page(html)

@app.route('/register', methods=['GET', 'POST'])
def register():
    if is_rate_limited(f"reg:{get_client_ip()}", limit=8, window_sec=60):
        flash("Terlalu banyak percobaan pendaftaran.")
        return redirect(url_for('register'))

    if request.method == 'POST':
        username = request.form['username'].strip()
        password = request.form['password']
        whatsapp = request.form['whatsapp'].strip()
        if not ALNUM_8_PATTERN.match(username) or not ALNUM_8_PATTERN.match(password):
            flash("Username dan password minimal 8 huruf/angka.")
            return redirect(url_for('register'))
        conn = get_db()
        cur = conn.cursor()
        try:
            now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            cur.execute("INSERT INTO users (username, password, whatsapp, last_pw_change) VALUES (%s, %s, %s, %s)",
                        (username, password, whatsapp, now_str))
            conn.commit()
            flash("Pendaftaran berhasil! Silakan login.")
            return redirect(url_for('login'))
        except psycopg.IntegrityError:
            conn.rollback()
            flash("Username sudah dipakai.")
        finally:
            cur.close()
            conn.close()

    html = '''
    <div style="max-width:430px; margin:32px auto;" class="card">
        <h2 style="font-size:1.45rem; font-weight:800; margin-bottom:14px; color:var(--navy);">Daftar Akun Baru</h2>
        <form method="POST">
            <div class="form-group"><label>Username (Min. 8 Huruf/Angka)</label><input type="text" name="username" pattern="[A-Za-z0-9]{8,}" minlength="8" required></div>
            <div class="form-group"><label>Password (Min. 8 Huruf/Angka)</label><input type="password" name="password" pattern="[A-Za-z0-9]{8,}" minlength="8" required></div>
            <div class="form-group"><label>Nomor WhatsApp</label><input type="text" name="whatsapp" placeholder="08xxxxxxxxxx" required></div>
            <button type="submit" class="btn btn-primary" style="width:100%; justify-content:center; padding:11px;">Buat Akun</button>
        </form>
        <p style="margin-top:14px; font-size:0.85rem; text-align:center; color:var(--text-muted);">Sudah punya akun? <a href="/login" style="color:#38bdf8; font-weight:700;">Login di sini</a></p>
    </div>
    '''
    return render_page(html)

@app.route('/login', methods=['GET', 'POST'])
def login():
    ip = get_client_ip()
    if is_rate_limited(f"login:{ip}", limit=10, window_sec=60):
        flash("Terlalu banyak percobaan login. Coba lagi 1 menit lagi.")
        return redirect(url_for('login'))

    if request.method == 'POST':
        username = request.form['username'].strip()
        password = request.form['password']
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT * FROM users WHERE username = %s", (username,))
        user = cur.fetchone()
        cur.close()
        conn.close()
        if user and user['password'] == password:
            session.clear()
            session['user_id'] = user['id']
            session['username'] = user['username']
            session['whatsapp'] = user['whatsapp']
            session['is_admin'] = bool(user['is_admin'])
            session['admin_pin_ok'] = False
            if user['is_admin']:
                return redirect(url_for('admin_pin_verify'))
            flash(f"Selamat datang, {user['username']}!")
            return redirect(url_for('index'))
        flash("Username atau password salah.")

    html = '''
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
    '''
    return render_page(html)

@app.route('/admin/pin', methods=['GET', 'POST'])
def admin_pin_verify():
    if not session.get('user_id'):
        flash("Silakan login terlebih dahulu.")
        return redirect(url_for('login'))
    if not session.get('is_admin'):
        flash("Akun ini tidak memiliki akses admin.")
        return redirect(url_for('index'))
    if is_rate_limited(f"pin:{get_client_ip()}", limit=10, window_sec=120):
        flash("Terlalu banyak percobaan. Tunggu 2 menit.")
        return redirect(url_for('index'))

    if request.method == 'POST':
        input_pin = (request.form.get('pin') or '').strip()
        input_key = (request.form.get('admin_key') or '').strip()
        if input_pin == ADMIN_PIN and input_key == ADMIN_KEY:
            session['admin_pin_ok'] = True
            flash("Verifikasi admin berhasil.")
            return redirect(url_for('admin_panel'))
        flash("PIN Admin atau Admin Key salah.")

    html = '''
    <div style="max-width:420px; margin:40px auto;" class="card">
        <span class="badge">KEAMANAN ADMIN</span>
        <h2 style="font-size:1.4rem; font-weight:800; margin-bottom:14px; color:var(--navy);">Verifikasi Akses Admin</h2>
        <form method="POST">
            <div class="form-group"><label>Kode PIN Admin</label><input type="password" name="pin" autocomplete="one-time-code" required></div>
            <div class="form-group"><label>Admin Key</label><input type="password" name="admin_key" required></div>
            <button type="submit" class="btn btn-primary" style="width:100%; justify-content:center; padding:11px;">Buka Panel Admin</button>
        </form>
    </div>
    '''
    return render_page(html)

@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('index'))

@app.route('/checkout', methods=['POST'])
def checkout():
    if not session.get('user_id'):
        flash("Silakan masuk atau daftar akun terlebih dahulu sebelum membeli.")
        return redirect(url_for('login'))
    if is_rate_limited(f"checkout:{session['user_id']}", limit=15, window_sec=60):
        flash("Terlalu banyak percobaan checkout dalam 1 menit.")
        return redirect(url_for('index'))

    variant = request.form.get('variant')
    try:
        qty = int(request.form.get('qty', 1))
    except ValueError:
        qty = 1

    conn = get_db()
    cur = conn.cursor()
    variants = get_variants(cur)
    stocks = get_stock_counts(cur, variants)
    cur.close()
    conn.close()

    if variant not in variants or qty < 1 or qty > 100:
        return redirect(url_for('index'))
    if stocks.get(variant, 0) < qty:
        flash(f"Stok tersedia hanya {stocks.get(variant, 0)} file.")
        return redirect(url_for('index'))

    unique_code = random.randint(101, 999)
    base_total = variants[variant]['price'] * qty
    final_total = base_total + unique_code
    variant_info = variants[variant]
    qris_exists = os.path.exists(os.path.join(STATIC_DIR, 'qris.png'))

    html = '''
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
                    <div class="cara-bayar-note">Jika pembayaran tidak disetujui dalam 1x24 jam, uang akan sepenuhnya dikembalikan. Hubungi admin melalui menu Chat Admin atau ajukan refund saldo jika diperlukan.</div>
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
    '''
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

@app.route('/checkout/submit', methods=['POST'])
def checkout_submit():
    if not session.get('user_id'):
        flash("Silakan masuk atau daftar akun terlebih dahulu.")
        return redirect(url_for('login'))

    variant = request.form.get('variant', '').strip()
    try:
        qty = int(request.form.get('qty', 1))
        unique_code = int(request.form.get('unique_code', 0))
    except ValueError:
        qty = 1
        unique_code = 0

    if unique_code < 101 or unique_code > 999:
        unique_code = random.randint(101, 999)

    proof_file_obj = request.files.get('proof')
    if not proof_file_obj or not proof_file_obj.filename:
        flash("Silakan pilih file bukti pembayaran terlebih dahulu.")
        return redirect(url_for('index'))

    ext = os.path.splitext(proof_file_obj.filename)[1].lower()
    if ext not in IMAGE_EXTS:
        flash("Format bukti harus gambar (.png, .jpg, .jpeg, .webp).")
        return redirect(url_for('index'))

    proof_bytes = proof_file_obj.read()
    proof_mime = proof_file_obj.mimetype or 'image/png'

    conn = get_db()
    cur = conn.cursor()
    variants = get_variants(cur)
    if variant not in variants or qty < 1 or qty > 100:
        cur.close()
        conn.close()
        return redirect(url_for('index'))

    cur.execute(
        "SELECT id FROM stock_files WHERE variant = %s AND status = 'AVAILABLE' ORDER BY id ASC LIMIT %s FOR UPDATE",
        (variant, qty)
    )
    selected_rows = cur.fetchall()
    if len(selected_rows) < qty:
        cur.close()
        conn.close()
        flash(f"Maaf, stok tersisa hanya {len(selected_rows)} file saat bukti dikirim.")
        return redirect(url_for('index'))

    invoice = generate_psn_code(cur)
    selected_ids = [r['id'] for r in selected_rows]
    cur.execute(
        "UPDATE stock_files SET status = 'RESERVED', reserved_invoice = %s WHERE id = ANY(%s)",
        (invoice, selected_ids)
    )

    base_total = variants[variant]['price'] * qty
    final_total = base_total + unique_code
    saved_proof_name = secure_filename(f"{invoice}_bukti{ext}")

    cur.execute('''INSERT INTO orders
        (invoice, user_id, username, whatsapp, variant, qty, base_total, unique_code, final_total,
         status, proof_file, proof_data, proof_mime, created_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'PENDING', %s, %s, %s, %s)''',
        (invoice, session['user_id'], session['username'], session['whatsapp'], variant, qty,
         base_total, unique_code, final_total, saved_proof_name, bytes(proof_bytes),
         proof_mime, datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
    conn.commit()
    cur.close()
    conn.close()

    flash(f"Bukti terkirim! Invoice {invoice} dibuat, stok dikunci, dan masuk status PENDING.")
    return redirect(url_for('order_detail', invoice=invoice))

@app.route('/order/<invoice>', methods=['GET', 'POST'])
def order_detail(invoice):
    if not session.get('user_id'):
        return redirect(url_for('login'))

    conn = get_db()
    cur = conn.cursor()
    variants = get_variants(cur)
    cur.execute("SELECT * FROM orders WHERE invoice = %s", (invoice,))
    order = cur.fetchone()
    if not order or (order['user_id'] != session['user_id'] and not admin_unlocked()):
        cur.close()
        conn.close()
        return "Pesanan tidak ditemukan", 404

    if request.method == 'POST' and 'proof' in request.files:
        file = request.files['proof']
        if order['proof_file']:
            cur.close()
            conn.close()
            flash("Bukti pembayaran untuk invoice ini sudah pernah dikirim dan tidak dapat diganti.")
            return redirect(url_for('order_detail', invoice=invoice))
        if file and file.filename:
            ext = os.path.splitext(file.filename)[1].lower()
            if ext not in IMAGE_EXTS:
                cur.close()
                conn.close()
                flash("Format bukti harus gambar (.png, .jpg, .jpeg, .webp).")
                return redirect(url_for('order_detail', invoice=invoice))
            filename = secure_filename(f"{invoice}_bukti{ext}")
            proof_bytes = file.read()
            cur.execute(
                "UPDATE orders SET proof_file = %s, proof_data = %s, proof_mime = %s WHERE invoice = %s AND proof_file IS NULL",
                (filename, bytes(proof_bytes), file.mimetype or 'image/png', invoice)
            )
            updated = cur.rowcount
            conn.commit()
            cur.close()
            conn.close()
            if not updated:
                flash("Bukti pembayaran untuk invoice ini sudah pernah dikirim dan tidak dapat diganti.")
            else:
                flash("Bukti pembayaran berhasil dikirim. Bukti hanya dapat dikirim satu kali untuk setiap invoice.")
            return redirect(url_for('order_detail', invoice=invoice))

    cur.close()
    conn.close()
    qris_exists = os.path.exists(os.path.join(STATIC_DIR, 'qris.png'))
    qris_paid_overlay = bool(order['proof_file'] or order['status'] in ('PENDING', 'VERIFYING', 'APPROVED'))
    variant_info = variants.get(order['variant'], {'name': order['variant'], 'lines': 'File (.txt)'})
    delivery_files = parse_delivery_files(order)

    html = '''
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
                <div class="approved-notif-title">✅ Pesanan Telah Di-Approve — {{ delivery_files|length }} File TXT Siap Di Unduh</div>
                <div class="approved-notif-sub">Setiap file yang kamu pesan ({{ order.qty }} file) tersedia sebagai file <b>.txt</b> terpisah untuk invoice <b>{{ order.invoice }}</b>.</div>
                <div style="display:flex; gap:8px; flex-wrap:wrap; margin-bottom:10px;" class="no-print">
                    {% for df in delivery_files %}
                        <a href="/download/{{ order.invoice }}?file_index={{ df.index }}" class="dl-file-chip">⬇ Download TXT</a>
                    {% endfor %}
                </div>
                <div style="display:flex; gap:10px; flex-wrap:wrap;" class="no-print">
                    {% if delivery_files|length > 1 %}
                        <a href="/download-all/{{ order.invoice }}" class="btn btn-success">📦 Download Semua (.ZIP)</a>
                    {% endif %}
                    <a href="/refund" class="btn btn-outline">Reffund saldo</a>
                    <a href="/messages" class="btn btn-outline">Chat Admin</a>
                    <button onclick="window.print()" class="btn btn-primary">🖨 Cetak Struk</button>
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
                    <div class="cara-bayar-note">Jika pembayaran tidak disetujui dalam 1x24 jam, uang akan sepenuhnya dikembalikan. Hubungi admin melalui menu Chat Admin atau ajukan refund saldo jika diperlukan.</div>
                </div>
            </div>
        </div>

        {% if order.proof_file %}
        <div class="upload-simple-box" style="margin-bottom:14px;">
            <div style="color:#6ee7b7;font-weight:700;">Bukti pembayaran sudah diterima.</div>
            <div style="font-size:0.82rem;color:var(--text-muted);margin-top:4px;">Bukti hanya dapat dikirim satu kali untuk invoice ini dan tidak dapat diganti.</div>
        </div>
        {% endif %}
        <div id="rtUploadBoxWrap" {% if order.status not in ['PENDING', 'VERIFYING'] or order.proof_file %}style="display:none;"{% endif %}>
            <div class="upload-simple-box no-print">
                <label style="margin-bottom:8px;">Upload bukti transfer</label>
                <form method="POST" enctype="multipart/form-data" class="upload-simple-row">
                    <input type="file" name="proof" accept="image/*" required style="flex:1; min-width:200px; padding:8px 12px;">
                    <button type="submit" class="btn btn-primary">Kirim Bukti</button>
                </form>
                <p id="rtProofNote" style="font-size:0.79rem; color:#6ee7b7; margin-top:8px; font-weight:600; {% if not order.proof_file %}display:none;{% endif %}">
                    ✓ Bukti terkirim (<span id="rtProofName">{{ order.proof_file or '' }}</span>) — Stok terkunci &amp; status PENDING. Jika pembayaran tidak disetujui dalam 1x24 jam, uang akan sepenuhnya dikembalikan. Hubungi admin melalui menu Chat Admin atau ajukan refund saldo jika diperlukan.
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
                    return `<a href="${url}" class="dl-file-chip">⬇ Download TXT</a>`;
                }).join('');
                const zipHtml = files.length > 1
                    ? `<a href="/download-all/${encodeURIComponent(invoiceCode)}" class="btn btn-success">📦 Download Semua (.ZIP)</a>`
                    : '';
                approvedWrap.innerHTML = `
                    <div class="approved-notif-box">
                        <div class="approved-notif-title">✅ Pesanan Telah Di-Approve — ${files.length} File TXT Siap Di Unduh</div>
                        <div class="approved-notif-sub">Setiap file yang kamu pesan tersedia sebagai file <b>.txt</b> terpisah untuk invoice <b>${esc(invoiceCode)}</b>.</div>
                        <div style="display:flex; gap:8px; flex-wrap:wrap; margin-bottom:10px;" class="no-print">${chipsHtml}</div>
                        <div style="display:flex; gap:10px; flex-wrap:wrap;" class="no-print">
                            ${zipHtml}
                            <a href="/refund" class="btn btn-outline">Reffund saldo</a>
                            <a href="/messages" class="btn btn-outline">Chat Admin</a>
                            <button onclick="window.print()" class="btn btn-primary">🖨 Cetak Struk</button>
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
    '''
    return render_page(
        html,
        order=order,
        variant_info=variant_info,
        qris_exists=qris_exists,
        qris_paid_overlay=qris_paid_overlay,
        delivery_files=delivery_files
    )

@app.route('/api/order/<invoice>/status')
def api_order_status(invoice):
    if not session.get('user_id'):
        return jsonify({"error": "unauthorized"}), 401
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT invoice, user_id, status, proof_file, delivery_txt, delivery_content, delivery_files_json FROM orders WHERE invoice = %s", (invoice,))
    order = cur.fetchone()
    cur.close()
    conn.close()
    if not order or (order['user_id'] != session['user_id'] and not admin_unlocked()):
        return jsonify({"error": "not_found"}), 404
    is_approved = order['status'] == 'APPROVED'
    files_meta = [
        {'index': df['index'], 'filename': df['filename']}
        for df in parse_delivery_files(order)
    ] if is_approved else []
    return jsonify({
        "invoice": order['invoice'],
        "status": order['status'],
        "proof_file": order['proof_file'],
        "delivery_txt": order['delivery_txt'],
        "delivery_files": files_meta,
        "qris_paid_overlay": bool(order['proof_file'] or order['status'] in ('PENDING', 'VERIFYING', 'APPROVED')),
        "download_url": f"/download/{order['invoice']}" if is_approved else None
    })

@app.route('/download/<invoice>')
def download_txt(invoice):
    if not session.get('user_id'):
        return redirect(url_for('login'))
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM orders WHERE invoice = %s", (invoice,))
    order = cur.fetchone()
    cur.close()
    conn.close()
    if not order or order['status'] != 'APPROVED':
        return "Akses ditolak atau pesanan belum di-ACC.", 403
    if order['user_id'] != session['user_id'] and not admin_unlocked():
        return "Akses ditolak.", 403

    files = parse_delivery_files(order)
    if not files:
        return "File tidak tersedia.", 404

    try:
        file_index = int(request.args.get('file_index', 1))
    except ValueError:
        file_index = 1

    chosen = next((f for f in files if int(f.get('index', 0)) == file_index), files[0])
    content_str = chosen.get('content') or ''
    dl_name = chosen.get('filename') or f"{invoice}-{chosen.get('index', 1)}.txt"
    return send_file(io.BytesIO(content_str.encode('utf-8')), as_attachment=True, download_name=dl_name, mimetype='text/plain')

@app.route('/download-all/<invoice>')
def download_all_txt(invoice):
    if not session.get('user_id'):
        return redirect(url_for('login'))
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM orders WHERE invoice = %s", (invoice,))
    order = cur.fetchone()
    cur.close()
    conn.close()
    if not order or order['status'] != 'APPROVED':
        return "Akses ditolak atau pesanan belum di-ACC.", 403
    if order['user_id'] != session['user_id'] and not admin_unlocked():
        return "Akses ditolak.", 403

    files = parse_delivery_files(order)
    if not files:
        return "File tidak tersedia.", 404

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode='w', compression=zipfile.ZIP_DEFLATED) as zf:
        for df in files:
            fname = df.get('filename') or f"{invoice}-{df.get('index', 1)}.txt"
            zf.writestr(fname, (df.get('content') or '').encode('utf-8'))
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=f"{invoice}_files.zip", mimetype='application/zip')

@app.route('/dashboard')
def dashboard():
    return redirect(url_for('riwayat_transaksi'))

@app.route('/riwayat-transaksi')
def riwayat_transaksi_legacy():
    return redirect(url_for('riwayat_transaksi'))

@app.route('/messages', methods=['GET', 'POST'])
def user_messages():
    if not session.get('user_id'):
        flash("Silakan masuk terlebih dahulu untuk membuka pesan.")
        return redirect(url_for('login'))
    user_id = int(session['user_id'])
    conn = get_db()
    cur = conn.cursor()
    if request.method == 'POST':
        body = (request.form.get('body') or '').strip()
        upload = request.files.get('attachment')
        if not body and not (upload and upload.filename):
            flash("Isi pesan atau pilih file terlebih dahulu.")
            cur.close(); conn.close()
            return redirect(url_for('user_messages'))
        file_name = file_data = file_mime = None
        if upload and upload.filename:
            file_name = secure_filename(upload.filename)[:180]
            file_data = upload.read()
            file_mime = upload.mimetype or 'application/octet-stream'
            if len(file_data) > 8 * 1024 * 1024:
                flash("Ukuran lampiran maksimal 8 MB.")
                cur.close(); conn.close()
                return redirect(url_for('user_messages'))
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        cur.execute("INSERT INTO support_messages (user_id, sender_role, body, file_name, file_data, file_mime, created_at) VALUES (%s, 'USER', %s, %s, %s, %s, %s)",
                    (user_id, body, file_name, file_data, file_mime, now))
        conn.commit()
        flash("Pesan berhasil dikirim ke admin.")
        cur.close(); conn.close()
        return redirect(url_for('user_messages'))
    cur.execute("UPDATE support_messages SET read_at = %s WHERE user_id = %s AND sender_role = 'ADMIN' AND read_at IS NULL",
                (datetime.now().strftime('%Y-%m-%d %H:%M:%S'), user_id))
    cur.execute("SELECT id, sender_role, body, file_name, created_at FROM support_messages WHERE user_id = %s ORDER BY id ASC LIMIT 200", (user_id,))
    messages = cur.fetchall()
    conn.commit(); cur.close(); conn.close()
    html = '''
    <div style="max-width:900px;margin:0 auto;">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:16px;">
        <div><h2 class="section-heading" style="font-size:1.5rem;">Chat Admin</h2><span class="section-sub">Gunakan halaman ini untuk menyampaikan keluhan, pertanyaan, atau meminta bantuan terkait pesanan. Kamu juga bisa mengirim dan menerima file melalui chat ini.</span></div>
        <a href="/" class="btn btn-outline">← Kembali</a>
      </div>
      <div class="card" style="margin-bottom:14px;">
        <div style="max-height:55vh;overflow:auto;display:flex;flex-direction:column;gap:10px;padding:4px;">
          {% for m in messages %}
          <div style="align-self:{{ 'flex-end' if m.sender_role == 'USER' else 'flex-start' }};max-width:85%;background:{{ 'rgba(37,99,235,.22)' if m.sender_role == 'USER' else 'rgba(15,23,42,.8)' }};border:1px solid rgba(125,211,252,.2);padding:11px 13px;border-radius:13px;">
            <b style="font-size:.78rem;color:{{ '#7dd3fc' if m.sender_role == 'USER' else '#6ee7b7' }};">{{ 'Kamu' if m.sender_role == 'USER' else 'Admin / Owner' }}</b>
            {% if m.body %}<div style="white-space:pre-wrap;overflow-wrap:anywhere;margin-top:5px;">{{ m.body }}</div>{% endif %}
            {% if m.file_name %}<div style="margin-top:8px;"><a class="btn btn-outline" style="padding:5px 9px;font-size:.78rem;" href="/message-file/{{ m.id }}">{{ m.file_name }} — Unduh</a></div>{% endif %}
            <small style="display:block;color:var(--text-muted);margin-top:7px;">{{ m.created_at }}</small>
          </div>
          {% else %}<div style="text-align:center;color:var(--text-muted);padding:30px;">Belum ada pesan. Kamu bisa mengirim pesan ke admin melalui kolom di bawah.</div>{% endfor %}
        </div>
      </div>
      <div class="card">
        <form method="POST" enctype="multipart/form-data">
          <div class="form-group"><label>Tulis pesan</label><textarea name="body" rows="4" placeholder="Ceritakan kendala atau tulis pesan untuk admin..."></textarea></div>
          <div class="form-group"><label>Lampiran (opsional, maksimal 8 MB)</label><input type="file" name="attachment"></div>
          <button type="submit" class="btn btn-primary" style="width:100%;justify-content:center;">Kirim Pesan</button>
        </form>
      </div>
    </div>'''
    return render_page(html, messages=messages)

@app.route('/message-file/<int:message_id>')
def support_message_file(message_id):
    if not session.get('user_id'):
        return redirect(url_for('login'))
    conn = get_db(); cur = conn.cursor()
    cur.execute("SELECT user_id, sender_role, file_name, file_data, file_mime FROM support_messages WHERE id = %s", (message_id,))
    row = cur.fetchone(); cur.close(); conn.close()
    if not row or (row['user_id'] != session.get('user_id') and not admin_unlocked()):
        return "File tidak ditemukan atau akses ditolak.", 404
    if not row['file_data']:
        return "Lampiran tidak tersedia.", 404
    return send_file(io.BytesIO(bytes(row['file_data'])), mimetype=row['file_mime'] or 'application/octet-stream',
                     as_attachment=True, download_name=row['file_name'] or 'lampiran')

@app.route('/admin/messages/send', methods=['POST'])
def admin_send_message():
    if not admin_unlocked():
        return redirect(url_for('admin_pin_verify'))
    try:
        user_id = int(request.form.get('user_id') or 0)
    except (TypeError, ValueError):
        user_id = 0
    body = (request.form.get('body') or '').strip()
    upload = request.files.get('attachment')
    if not user_id or (not body and not (upload and upload.filename)):
        flash("Pilih pengguna dan isi pesan atau lampirkan file.")
        return redirect(url_for('admin_panel'))
    file_name = file_data = file_mime = None
    if upload and upload.filename:
        file_name = secure_filename(upload.filename)[:180]
        file_data = upload.read()
        file_mime = upload.mimetype or 'application/octet-stream'
        if len(file_data) > 8 * 1024 * 1024:
            flash("Ukuran lampiran maksimal 8 MB.")
            return redirect(url_for('admin_panel'))
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    conn = get_db(); cur = conn.cursor()
    cur.execute("SELECT id, username FROM users WHERE id = %s", (user_id,))
    target = cur.fetchone()
    if not target:
        cur.close(); conn.close(); flash("Pengguna tidak ditemukan."); return redirect(url_for('admin_panel'))
    cur.execute("INSERT INTO support_messages (user_id, sender_role, body, file_name, file_data, file_mime, created_at) VALUES (%s, 'ADMIN', %s, %s, %s, %s, %s)",
                (user_id, body, file_name, file_data, file_mime, now))
    cur.execute("INSERT INTO order_notifications (user_id, invoice, variant_name, qty, notif_type, message, created_at) VALUES (%s, 'ADMIN-MSG', 'Chat Admin', 1, 'ADMIN_MESSAGE', %s, %s)",
                (user_id, f"Admin mengirim pesan baru. Buka menu Chat Admin untuk melihatnya.", now))
    conn.commit(); cur.close(); conn.close()
    flash(f"Pesan berhasil dikirim ke @{target['username']}.")
    return redirect(url_for('admin_panel'))

@app.route('/admin')
def admin_panel():
    if not session.get('user_id') or not session.get('is_admin'):
        return redirect(url_for('login'))
    if not session.get('admin_pin_ok'):
        return redirect(url_for('admin_pin_verify'))

    conn = get_db()
    cur = conn.cursor()
    snap = get_admin_snapshot(cur)
    cur.execute("SELECT id, username FROM users ORDER BY username ASC")
    message_users = cur.fetchall()
    cur.execute("SELECT m.id, m.user_id, u.username, m.sender_role, m.body, m.file_name, m.created_at, m.read_at FROM support_messages m JOIN users u ON u.id = m.user_id ORDER BY m.id DESC LIMIT 100")
    support_messages = cur.fetchall()
    cur.execute("SELECT COUNT(*) AS total FROM support_messages WHERE sender_role = 'USER' AND read_at IS NULL")
    unread_user_messages = int((cur.fetchone() or {}).get('total') or 0)
    cur.close()
    conn.close()

    variants = snap['variants']
    stocks = snap['stocks']
    total_stock = snap['total_stock']
    available_stock_files = snap['available_stock_files']
    orders = snap['orders']
    users = snap['users']
    pw_logs = snap['pw_logs']
    reset_requests = snap['reset_requests']
    bugs = snap['bugs']
    refunds = snap['refunds']
    cs_tickets = snap['cs_tickets']
    tutorial_emails = snap['tutorial_emails']
    total_users = snap['total_users']
    total_orders = snap['total_orders']
    total_revenue = snap['total_revenue']
    total_web_views = snap['total_web_views']
    today_web_views = snap['today_web_views']
    web_views_by_path = snap['web_views_by_path']
    variants_json = json.dumps(variants)

    html = '''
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

    <div class="admin-layout">
      <aside class="admin-sidebar">
        <div class="admin-sidebar-brand">
          <div style="font-size:1.05rem;font-weight:900;letter-spacing:.3px;color:#fff;">🔷 ADMIN</div>
          <div class="section-sub" style="font-size:.72rem;margin-top:3px;">NONTRUESTOCK Control Panel</div>
        </div>
        <div class="admin-menu-list" id="adminMenuList">
            <button type="button" class="admin-menu-btn is-key active" data-target="panel-orders" id="tabBtnOrders"><span class="menu-icon">🧾</span>Verifikasi Pesanan ({{ total_orders }})</button>
            <button type="button" class="admin-menu-btn" data-target="panel-messages" id="tabBtnMessages"><span class="menu-icon">📨</span>Pesan Pengguna ({{ unread_user_messages }} baru)</button>
            <button type="button" class="admin-menu-btn" data-target="panel-refund" id="tabBtnRefund"><span class="menu-icon">💳</span>Reffund saldo ({{ refunds|length }})</button>
            <button type="button" class="admin-menu-btn" data-target="panel-reset-pw" id="tabBtnResetPw"><span class="menu-icon">🔑</span>Reset Password ({{ reset_requests|length }})</button>
            <button type="button" class="admin-menu-btn" data-target="panel-pw" id="tabBtnPw"><span class="menu-icon">📜</span>Log Password ({{ pw_logs|length }})</button>
            <button type="button" class="admin-menu-btn" data-target="panel-bug" id="tabBtnBug"><span class="menu-icon">🐞</span>Bug report ({{ bugs|length }})</button>
            <button type="button" class="admin-menu-btn" data-target="panel-users" id="tabBtnUsers"><span class="menu-icon">👥</span>Pengguna ({{ total_users }})</button>
            <button type="button" class="admin-menu-btn" data-target="panel-user-email" id="tabBtnUserEmail"><span class="menu-icon">✉️</span>User Email ({{ tutorial_emails|length }})</button>
            <button type="button" class="admin-menu-btn is-key" data-target="panel-web-views" id="tabBtnWebViews"><span class="menu-icon">📊</span>Web Views ({{ total_web_views }})</button>
            <button type="button" class="admin-menu-btn" data-target="panel-variants" id="tabBtnVariants"><span class="menu-icon">⚙️</span>Harga &amp; Varian Stok</button>
            <button type="button" class="admin-menu-btn" data-target="panel-stock" id="tabBtnStock"><span class="menu-icon">📁</span>File Stok Tersedia</button>
        </div>
      </aside>
      <main class="admin-content">
        <div class="admin-content-head">
          <div><h2 class="section-heading admin-green" style="font-size:1.12rem;margin:0;">Menu Data Admin</h2><span class="section-sub">Pilih bagian yang ingin dikelola</span></div>
          <span class="admin-green-soft" style="font-size:.78rem;font-weight:700;white-space:nowrap;">● Sistem Aktif</span>
        </div>

        <div id="panel-orders" class="admin-section-panel active">
            <div class="table-wrap" style="margin-bottom:0;">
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

        <div id="panel-messages" class="admin-section-panel">
          <div class="card" style="margin-bottom:14px;">
            <h3 class="admin-green" style="margin-bottom:12px;">📨 Kirim Pesan ke Pengguna</h3>
            <form action="/admin/messages/send" method="POST" enctype="multipart/form-data">
              <div class="form-group"><label>Pilih pengguna terdaftar</label>
                <select name="user_id" required><option value="">-- Pilih pengguna --</option>{% for u in message_users %}<option value="{{ u.id }}">{{ u.username }} (ID: {{ u.id }})</option>{% endfor %}</select>
              </div>
              <div class="form-group"><label>Pesan teks</label><textarea name="body" rows="4" placeholder="Tulis pesan untuk pelanggan..."></textarea></div>
              <div class="form-group"><label>Lampiran (opsional, maksimal 8 MB)</label><input type="file" name="attachment"></div>
              <button type="submit" class="btn admin-btn-key">Kirim Pesan</button>
            </form>
          </div>
          <div class="card">
            <h3 class="admin-green" style="margin-bottom:10px;">Riwayat Pesan Terbaru</h3>
            <div class="table-wrap" style="max-height:48vh;overflow:auto;">
              <table><thead><tr><th>Pengguna</th><th>Pengirim</th><th>Pesan</th><th>Lampiran</th><th>Waktu</th><th>Status</th></tr></thead>
                <tbody>{% for m in support_messages %}<tr>
                  <td><b>{{ m.username }}</b></td><td>{{ 'Admin' if m.sender_role == 'ADMIN' else 'User' }}</td>
                  <td style="white-space:pre-wrap;min-width:180px;">{{ m.body or '—' }}</td>
                  <td>{% if m.file_name %}<a href="/message-file/{{ m.id }}">{{ m.file_name }}</a>{% else %}—{% endif %}</td>
                  <td><small>{{ m.created_at }}</small></td><td>{{ 'Dibaca' if m.read_at else ('Belum dibaca' if m.sender_role == 'ADMIN' else 'Pesan masuk') }}</td>
                </tr>{% else %}<tr><td colspan="6" style="text-align:center;padding:20px;">Belum ada pesan.</td></tr>{% endfor %}</tbody>
              </table>
            </div>
          </div>
        </div>

        <div id="panel-refund" class="admin-section-panel">
            <div class="table-wrap" style="margin-bottom:0;">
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
            <div class="table-wrap" style="margin-bottom:0;">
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
            <div class="table-wrap" style="margin-bottom:0;">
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
            <div class="table-wrap" style="margin-bottom:0;">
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
            <div class="table-wrap" style="margin-bottom:0;">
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
            <div class="table-wrap" style="margin-bottom:0;">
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
            <div class="table-wrap" style="margin-bottom:0;">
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

        <div id="panel-variants" class="admin-section-panel">
    <div class="card" style="margin-bottom:18px;">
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
        </div>

        <div id="panel-stock" class="admin-section-panel">
    <div class="card" style="margin-bottom:20px;">
        <h3 class="admin-green" style="font-size:1.08rem; font-weight:800; margin-bottom:10px;">Tambah &amp; Hapus Stok File (.txt)</h3>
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

        <div id="adminStockFilesLabel" class="admin-green-soft" style="font-size:0.82rem; font-weight:700; margin-bottom:8px;">File Stok Tersedia ({{ available_stock_files|length }} ditampilkan)</div>
        <div class="table-wrap" style="margin-bottom:0;">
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
      </main>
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

                    const tabOrd = document.getElementById('tabBtnOrders');
                    const tabCs = document.getElementById('tabBtnCs');
                    const tabRf = document.getElementById('tabBtnRefund');
                    const tabRpw = document.getElementById('tabBtnResetPw');
                    const tabPw = document.getElementById('tabBtnPw');
                    const tabBg = document.getElementById('tabBtnBug');
                    const tabUs = document.getElementById('tabBtnUsers');
                    const tabEm = document.getElementById('tabBtnUserEmail');
                    const tabWv = document.getElementById('tabBtnWebViews');
                    if (tabOrd) tabOrd.textContent = `Verifikasi Pesanan (${data.total_orders ?? 0})`;
                    if (tabCs) tabCs.textContent = '';
                    if (tabRf) tabRf.textContent = `Reffund saldo (${(data.refunds || []).length})`;
                    if (tabRpw) tabRpw.textContent = `Reset Password (${(data.reset_requests || []).length})`;
                    if (tabPw) tabPw.textContent = `Log Password (${(data.pw_logs || []).length})`;
                    if (tabBg) tabBg.textContent = `Bug report (${(data.bugs || []).length})`;
                    if (tabUs) tabUs.textContent = `Pengguna (${data.total_users ?? 0})`;
                    if (tabEm) tabEm.textContent = `User Email (${(data.tutorial_emails || []).length})`;
                    if (tabWv) tabWv.textContent = `Web Views (${data.total_web_views ?? 0})`;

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
                        if (sfLabel) sfLabel.textContent = `File Stok Tersedia (${data.available_stock_files.length} ditampilkan)`;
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
    '''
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
        variants_json=variants_json,
        message_users=message_users, support_messages=support_messages,
        unread_user_messages=unread_user_messages
    )

@app.route('/admin/reset-password/<int:req_id>/<decision>')
def decide_reset_password(req_id, decision):
    if not admin_unlocked():
        return redirect(url_for('admin_pin_verify'))
    if decision not in ('approve', 'reject'):
        return redirect(url_for('admin_panel'))

    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM password_reset_requests WHERE id = %s", (req_id,))
    req_row = cur.fetchone()
    if req_row and req_row['status'] == 'PENDING':
        if decision == 'approve':
            cur.execute("SELECT id, username, password FROM users WHERE id = %s", (req_row['user_id'],))
            u_row = cur.fetchone()
            if u_row:
                new_pw = ''.join(random.choices(CODE_CHARS, k=10))
                cur.execute("UPDATE users SET password = %s WHERE id = %s", (new_pw, u_row['id']))
                cur.execute(
                    "INSERT INTO password_logs (user_id, username, old_password, new_password, changed_at) VALUES (%s, %s, %s, %s, %s)",
                    (u_row['id'], u_row['username'], u_row['password'], new_pw, now_str)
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
    return redirect(url_for('admin_panel'))

@app.route('/api/admin/state')
def api_admin_state():
    if not admin_unlocked():
        return jsonify({"ok": False, "error": "forbidden"}), 403

    conn = get_db()
    cur = conn.cursor()
    snap = get_admin_snapshot(cur)
    cur.close()
    conn.close()

    return jsonify({
        "ok": True,
        **snap
    })

@app.route('/admin/variant/update', methods=['POST'])
def update_variant_config():
    if not admin_unlocked():
        return redirect(url_for('admin_pin_verify'))
    slug = request.form.get('slug', '').strip()
    name = request.form.get('name', '').strip()
    badge = request.form.get('badge', '').strip()
    lines_text = request.form.get('lines_text', '').strip()
    description = request.form.get('description', '').strip()
    try:
        price = int(request.form.get('price', 0))
    except ValueError:
        price = 0
    if not slug or not name or price < 0:
        flash("Data perubahan varian stok tidak valid.")
        return redirect(url_for('admin_panel'))

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "UPDATE variant_configs SET name = %s, badge = %s, price = %s, lines_text = %s, description = %s WHERE slug = %s",
        (name, badge or 'STOCK', price, lines_text or '100 Data / File (.txt)', description or name, slug)
    )
    conn.commit()
    cur.close()
    conn.close()
    flash(f"Varian stok '{name}' diperbarui.")
    return redirect(url_for('admin_panel'))

@app.route('/admin/variant/add', methods=['POST'])
def add_variant_config():
    if not admin_unlocked():
        return redirect(url_for('admin_pin_verify'))
    name = request.form.get('name', '').strip()
    badge = request.form.get('badge', '').strip() or 'NEW STOCK'
    lines_text = request.form.get('lines_text', '').strip() or '100 Data / File (.txt)'
    description = request.form.get('description', '').strip() or name
    try:
        price = int(request.form.get('price', 0))
    except ValueError:
        price = 0
    if not name or price < 0:
        flash("Nama dan harga kotak stok baru wajib valid.")
        return redirect(url_for('admin_panel'))

    slug = slugify_variant_key(name)
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM variant_configs WHERE slug = %s", (slug,))
    if cur.fetchone():
        slug = f"{slug}_{random.randint(10, 99)}"
    cur.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 AS nxt FROM variant_configs")
    nxt_order = cur.fetchone()['nxt']
    cur.execute(
        "INSERT INTO variant_configs (slug, name, badge, price, lines_text, description, sort_order) VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (slug, name, badge, price, lines_text, description, nxt_order)
    )
    conn.commit()
    cur.close()
    conn.close()
    flash(f"Kotak varian '{name}' berhasil ditambahkan!")
    return redirect(url_for('admin_panel'))

@app.route('/admin/variant/delete/<slug>', methods=['POST'])
def delete_variant_config(slug):
    if not admin_unlocked():
        return redirect(url_for('admin_pin_verify'))
    slug = (slug or '').strip()
    if not slug:
        flash("Slug varian tidak valid.")
        return redirect(url_for('admin_panel'))

    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT slug, name FROM variant_configs WHERE slug = %s", (slug,))
    v_row = cur.fetchone()
    if not v_row:
        cur.close()
        conn.close()
        flash("Varian tidak ditemukan.")
        return redirect(url_for('admin_panel'))

    cur.execute(
        "SELECT 1 FROM orders WHERE variant = %s AND status IN ('PENDING', 'VERIFYING') LIMIT 1",
        (slug,)
    )
    if cur.fetchone():
        cur.close()
        conn.close()
        flash(f"Varian '{v_row['name']}' masih punya pesanan aktif (PENDING/VERIFYING). Selesaikan dulu sebelum dihapus.")
        return redirect(url_for('admin_panel'))

    cur.execute("DELETE FROM stock_files WHERE variant = %s AND status = 'AVAILABLE'", (slug,))
    cur.execute("DELETE FROM variant_configs WHERE slug = %s", (slug,))
    conn.commit()
    cur.close()
    conn.close()
    flash(f"Varian '{v_row['name']}' berhasil dihapus.")
    return redirect(url_for('admin_panel'))

@app.route('/admin/cs/reply/<int:ticket_id>', methods=['POST'])
def reply_cs_ticket(ticket_id):
    if not admin_unlocked():
        return redirect(url_for('admin_pin_verify'))
    reply_text = request.form.get('admin_reply', '').strip()
    if not reply_text:
        flash("Balasan CS tidak boleh kosong.")
        return redirect(url_for('admin_panel'))

    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM cs_tickets WHERE id = %s", (ticket_id,))
    ticket = cur.fetchone()
    if ticket:
        cur.execute("UPDATE cs_tickets SET admin_reply = %s, status = 'REPLIED', replied_at = %s WHERE id = %s", (reply_text, now_str, ticket_id))
        cur.execute(
            "INSERT INTO order_notifications (user_id, invoice, variant_name, qty, notif_type, message, created_at) VALUES (%s, %s, 'CS Support', 1, 'CS_REPLY', %s, %s)",
            (ticket['user_id'], ticket['invoice'], f"Balasan CS untuk invoice {ticket['invoice']}: {reply_text}", now_str)
        )
        conn.commit()
        flash(f"Balasan CS untuk {ticket['invoice']} terkirim.")
    cur.close()
    conn.close()
    return redirect(url_for('admin_panel'))

@app.route('/admin/stock/delete/<int:stock_id>', methods=['POST'])
def delete_stock_file(stock_id):
    if not admin_unlocked():
        return redirect(url_for('admin_pin_verify'))
    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM stock_files WHERE id = %s AND status = 'AVAILABLE' RETURNING filename", (stock_id,))
    deleted = cur.fetchone()
    conn.commit()
    cur.close()
    conn.close()
    flash(f"File '{deleted['filename']}' dihapus." if deleted else "File tidak ditemukan atau sedang dikunci.")
    return redirect(url_for('admin_panel'))

@app.route('/admin/stock/clear/<slug>', methods=['POST'])
def clear_variant_stock(slug):
    if not admin_unlocked():
        return redirect(url_for('admin_pin_verify'))
    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM stock_files WHERE variant = %s AND status = 'AVAILABLE'", (slug,))
    deleted_cnt = cur.rowcount
    conn.commit()
    cur.close()
    conn.close()
    flash(f"Menghapus {deleted_cnt} file stok pada varian '{slug}'.")
    return redirect(url_for('admin_panel'))

@app.route('/refund-qris/<int:refund_id>')
def view_refund_qris(refund_id):
    if not admin_unlocked():
        return "Forbidden", 403
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT qris_data, qris_mime FROM refund_requests WHERE id = %s", (refund_id,))
    row = cur.fetchone()
    cur.close()
    conn.close()
    if not row or not row['qris_data']:
        return "Not Found", 404
    return send_file(io.BytesIO(bytes(row['qris_data'])), mimetype=row['qris_mime'] or 'image/png')

@app.route('/admin/refund/<int:refund_id>/<decision>')
def decide_refund(refund_id, decision):
    if not admin_unlocked():
        return redirect(url_for('admin_pin_verify'))
    if decision not in ('approve', 'reject'):
        return redirect(url_for('admin_panel'))

    new_status = 'APPROVED' if decision == 'approve' else 'REJECTED'
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM refund_requests WHERE id = %s", (refund_id,))
    rf = cur.fetchone()
    if rf and rf['status'] == 'PENDING':
        cur.execute("UPDATE refund_requests SET status = %s, reviewed_at = %s WHERE id = %s", (new_status, now_str, refund_id))
        conn.commit()
        flash(f"Reffund {rf['invoice']} ditandai {new_status}.")
    cur.close()
    conn.close()
    return redirect(url_for('admin_panel'))

@app.route('/proof/<invoice>')
def view_proof(invoice):
    if not admin_unlocked():
        return "Forbidden", 403
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT proof_data, proof_mime FROM orders WHERE invoice = %s", (invoice,))
    row = cur.fetchone()
    cur.close()
    conn.close()
    if not row or not row['proof_data']:
        return "Not Found", 404
    return send_file(io.BytesIO(bytes(row['proof_data'])), mimetype=row['proof_mime'] or 'image/png')

@app.route('/admin/upload_stock', methods=['POST'])
def upload_stock():
    if not admin_unlocked():
        return redirect(url_for('admin_pin_verify'))
    variant = request.form.get('variant')
    conn = get_db()
    cur = conn.cursor()
    variants = get_variants(cur)
    if variant not in variants:
        cur.close()
        conn.close()
        return redirect(url_for('admin_panel'))

    files = request.files.getlist('txt_files')
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    count = 0
    for f in files:
        if f and f.filename.lower().endswith('.txt'):
            safe_name = secure_filename(f.filename) or f"stock_{random.randint(1000,9999)}.txt"
            content = f.read().decode('utf-8', errors='replace').strip()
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
    return redirect(url_for('admin_panel'))

@app.route('/admin/approve/<invoice>', methods=['GET', 'POST'])
def approve_order(invoice):
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.method == 'POST'
    if not admin_unlocked():
        return (jsonify({"ok": False, "message": "Sesi admin berakhir."}), 401) if is_ajax else redirect(url_for('admin_pin_verify'))

    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT invoice, user_id, variant, qty, status FROM orders WHERE invoice = %s", (invoice,))
    order = cur.fetchone()
    if not order:
        cur.close()
        conn.close()
        return (jsonify({"ok": False, "message": "Pesanan tidak ditemukan."}), 404) if is_ajax else redirect(url_for('admin_panel'))

    if order['status'] == 'APPROVED':
        cur.close()
        conn.close()
        return (jsonify({"ok": True, "status": "APPROVED", "message": f"Pesanan {invoice} sudah di-ACC."})) if is_ajax else redirect(url_for('admin_panel'))

    cur.execute("SELECT name FROM variant_configs WHERE slug = %s", (order['variant'],))
    v_row = cur.fetchone()
    variant_label = v_row['name'] if v_row else order['variant']

    cur.execute("SELECT content FROM stock_files WHERE reserved_invoice = %s ORDER BY id ASC", (invoice,))
    stock_rows = cur.fetchall()
    individual_files = []
    for idx, r in enumerate(stock_rows, start=1):
        txt_item = r['content'].strip()
        if txt_item:
            individual_files.append({
                'index': idx,
                'filename': f"{order['invoice']}-{idx}.txt",
                'content': txt_item
            })

    delivery_files_json = json.dumps(individual_files, ensure_ascii=False)
    delivery_content = "\n".join([item['content'] for item in individual_files])
    txt_summary_label = f"{order['invoice']}-1..{len(individual_files)}.txt" if len(individual_files) > 1 else f"{order['invoice']}-1.txt"
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    notif_msg = f"Pesanan {order['invoice']} ({variant_label}, {len(individual_files)} File TXT) approved file siap di unduh."

    cur.execute("DELETE FROM stock_files WHERE reserved_invoice = %s", (invoice,))
    cur.execute(
        '''UPDATE orders
           SET status = 'APPROVED', delivery_txt = %s, delivery_content = %s,
               delivery_files_json = %s, approved_at = %s
           WHERE invoice = %s''',
        (txt_summary_label, delivery_content, delivery_files_json, now_str, invoice)
    )
    cur.execute(
        "INSERT INTO order_notifications (user_id, invoice, variant_name, qty, notif_type, message, created_at) VALUES (%s, %s, %s, %s, 'APPROVED', %s, %s)",
        (order['user_id'], order['invoice'], variant_label, order['qty'], notif_msg, now_str)
    )
    cur.execute("SELECT COALESCE(SUM(final_total), 0) AS total FROM orders WHERE status = 'APPROVED'")
    rev_total = int((cur.fetchone() or {}).get('total') or 0)
    cur.execute("SELECT COUNT(*) AS cnt FROM stock_files WHERE status = 'AVAILABLE'")
    avail_total = int((cur.fetchone() or {}).get('cnt') or 0)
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
    return redirect(url_for('admin_panel'))

@app.route('/api/notifications')
def api_notifications():
    current_user_id = session.get('user_id')
    if not current_user_id:
        return jsonify({"notifications": []})
    conn = get_db()
    cur = conn.cursor()
    cur.execute('''
        SELECT n.id, n.invoice, n.variant_name, n.qty,
               COALESCE(n.notif_type, 'APPROVED') AS notif_type,
               n.message, n.created_at, o.status AS order_status
        FROM order_notifications n
        LEFT JOIN orders o ON o.invoice = n.invoice
        WHERE n.user_id = %s
        ORDER BY n.id DESC LIMIT 12
    ''', (current_user_id,))
    rows = cur.fetchall()
    cur.close()
    conn.close()

    enriched = []
    for r in rows:
        item = dict(r)
        item['download_url'] = f"/download/{item['invoice']}?file_index=1" if (item.get('notif_type') == 'APPROVED' and item.get('order_status') == 'APPROVED') else None
        enriched.append(item)
    return jsonify({"notifications": enriched})

@app.route('/admin/reject/<invoice>', methods=['GET', 'POST'])
def reject_order(invoice):
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.method == 'POST'
    if not admin_unlocked():
        return (jsonify({"ok": False, "message": "Sesi admin berakhir."}), 401) if is_ajax else redirect(url_for('admin_pin_verify'))

    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT invoice, user_id, variant, qty, status FROM orders WHERE invoice = %s", (invoice,))
    order = cur.fetchone()
    if not order:
        cur.close()
        conn.close()
        return (jsonify({"ok": False, "message": "Pesanan tidak ditemukan."}), 404) if is_ajax else redirect(url_for('admin_panel'))

    if order['status'] in ['PENDING', 'VERIFYING']:
        cur.execute("SELECT name FROM variant_configs WHERE slug = %s", (order['variant'],))
        v_row = cur.fetchone()
        variant_label = v_row['name'] if v_row else order['variant']

        cur.execute("UPDATE stock_files SET status = 'AVAILABLE', reserved_invoice = NULL WHERE reserved_invoice = %s", (invoice,))
        cur.execute("UPDATE orders SET status = 'REJECTED' WHERE invoice = %s", (invoice,))
        now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        notif_msg = f"Pesanan {order['invoice']} ({variant_label}, {order['qty']} File) telah dibatalkan / ditolak admin."
        cur.execute(
            "INSERT INTO order_notifications (user_id, invoice, variant_name, qty, notif_type, message, created_at) VALUES (%s, %s, %s, %s, 'CANCELLED', %s, %s)",
            (order['user_id'], order['invoice'], variant_label, order['qty'], notif_msg, now_str)
        )
        cur.execute("SELECT COUNT(*) AS cnt FROM stock_files WHERE status = 'AVAILABLE'")
        avail_total = int((cur.fetchone() or {}).get('cnt') or 0)
        conn.commit()
        cur.close()
        conn.close()

        msg = f"Pesanan {order['invoice']} ditolak."
        if is_ajax:
            return jsonify({"ok": True, "status": "REJECTED", "message": msg, "total_stock": avail_total})
        flash(msg)
        return redirect(url_for('admin_panel'))

    cur.close()
    conn.close()
    if is_ajax:
        return jsonify({"ok": True, "status": order['status'], "message": f"Pesanan {invoice} berstatus {order['status']}."})
    return redirect(url_for('admin_panel'))

if __name__ == '__main__':
    app.run(host='127.0.0.1', port=5000, debug=False)

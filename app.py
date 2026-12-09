import os
import re
import io
import time
import random
from collections import defaultdict
from datetime import datetime, timedelta
from flask import Flask, request, redirect, url_for, session, send_file, render_template_string, flash, jsonify
from werkzeug.utils import secure_filename
import psycopg
from psycopg.rows import dict_row

app = Flask(__name__)
app.secret_key = os.environ.get('NONTRUE_SECRET_KEY', 'nts_corpindoshop_secret_key_2026_x9k4m2p7q8')
app.config['MAX_CONTENT_LENGTH'] = 10 * 1024 * 1024

ADMIN_USER = os.environ.get('NONTRUE_ADMIN_USER', 'corpindoshop')
ADMIN_DEFAULT_PASS = os.environ.get('NONTRUE_ADMIN_PASS', '089626392529050307')
ADMIN_PIN = os.environ.get('NONTRUE_ADMIN_PIN', '055033077')
ADMIN_KEY = os.environ.get('NONTRUE_ADMIN_KEY', '005500330077')

DATABASE_URL = os.environ.get(
    'DATABASE_URL',
    'postgresql://neondb_owner:npg_g8Qbzp6kDLsj@ep-restless-bread-biu0t5jc-pooler.c-5.ap-southeast-1.aws.neon.tech/neondb?sslmode=require&channel_binding=require'
)

PASSWORD_COOLDOWN_DAYS = 7
ALNUM_8_PATTERN = re.compile(r'^[A-Za-z0-9]{8,}$')

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
STATIC_DIR = os.path.join(BASE_DIR, 'static')

VARIANTS = {
    'reguler': {
        'name': 'Nontrue Standar (Fresh)',
        'badge': 'BEST SELLER',
        'price': 4000,
        'lines': '100 Data / File (.txt)',
        'desc': 'Nontrue fresh, 1 file berisi 100 baris data akun. (Tidak valid 100%)'
    },
    'old': {
        'name': 'Nontrue Old (Non Fresh)',
        'badge': 'BULK PACK',
        'price': 10000,
        'lines': '1.000 Data / File (.txt)',
        'desc': 'Nontrue non fresh, 1 file berisi 1000 data akun. (Tidak 100% valid)'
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
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)

def generate_psn_code(cur):
    while True:
        blocks = [''.join(random.choices(CODE_CHARS, k=4)) for _ in range(3)]
        code = f"PSN-{blocks[0]}-{blocks[1]}-{blocks[2]}"
        cur.execute("SELECT 1 FROM orders WHERE invoice = %s", (code,))
        if not cur.fetchone():
            return code

_db_initialized = False

def init_db():
    global _db_initialized
    if _db_initialized:
        return
    conn = get_db()
    cur = conn.cursor()
    cur.execute('''CREATE TABLE IF NOT EXISTS users (
        id SERIAL PRIMARY KEY,
        username TEXT UNIQUE NOT NULL,
        password TEXT NOT NULL,
        whatsapp TEXT NOT NULL,
        is_admin INTEGER DEFAULT 0,
        last_pw_change TEXT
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
        created_at TEXT NOT NULL,
        approved_at TEXT
    )''')
    cur.execute('''CREATE TABLE IF NOT EXISTS password_logs (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL,
        username TEXT NOT NULL,
        old_password TEXT NOT NULL,
        new_password TEXT NOT NULL,
        changed_at TEXT NOT NULL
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
        is_read INTEGER DEFAULT 0,
        created_at TEXT NOT NULL
    )''')
    cur.execute("ALTER TABLE order_notifications ADD COLUMN IF NOT EXISTS notif_type TEXT DEFAULT 'APPROVED'")
    cur.execute("ALTER TABLE order_notifications ADD COLUMN IF NOT EXISTS user_id INTEGER")
    cur.execute("ALTER TABLE order_notifications ADD COLUMN IF NOT EXISTS is_read INTEGER DEFAULT 0")

    cur.execute("SELECT 1 FROM users WHERE is_admin = 1 OR username = %s", (ADMIN_USER,))
    if not cur.fetchone():
        cur.execute(
            "INSERT INTO users (username, password, whatsapp, is_admin, last_pw_change) VALUES (%s, %s, %s, 1, %s)",
            (ADMIN_USER, ADMIN_DEFAULT_PASS, '089626392529', datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
        )
    conn.commit()
    cur.close()
    conn.close()
    _db_initialized = True

@app.before_request
def ensure_db_ready():
    init_db()

def get_stock_counts(cur):
    counts = {k: 0 for k in VARIANTS.keys()}
    cur.execute("SELECT variant, COUNT(*) AS cnt FROM stock_files WHERE status = 'AVAILABLE' GROUP BY variant")
    for row in cur.fetchall():
        if row['variant'] in counts:
            counts[row['variant']] = row['cnt']
    return counts

def format_rp(val):
    return f"Rp {val:,.0f}".replace(',', '.')

app.jinja_env.filters['rp'] = format_rp

def admin_unlocked():
    return bool(session.get('user_id') and session.get('is_admin') and session.get('admin_pin_ok'))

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

BASE_HTML = '''
<!DOCTYPE html>
<html lang="id">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>NONTRUESTOCK - NONTRUE LOG DATA AKUN ROBLOX</title>
    <link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&display=swap" rel="stylesheet">
    <style>
        :root {
            --bg: #050f21;
            --bg-grad: radial-gradient(circle at top, #0b1f42 0%, #050f21 65%, #030914 100%);
            --surface: linear-gradient(145deg, rgba(9, 24, 52, 0.94) 0%, rgba(13, 36, 76, 0.92) 100%);
            --navy: #f8fafc;
            --blue-primary: #2563eb;
            --blue-hover: #1d4ed8;
            --blue-soft: rgba(5, 15, 34, 0.62);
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
            background-attachment: fixed;
            color: var(--text-main);
            line-height: 1.6;
            min-height: 100vh;
        }
        .navbar {
            background: rgba(4, 12, 28, 0.94);
            backdrop-filter: blur(10px);
            color: white;
            padding: 14px 5%;
            display: flex;
            justify-content: space-between;
            align-items: center;
            position: sticky;
            top: 0;
            z-index: 100;
            border-bottom: 1px solid rgba(125, 211, 252, 0.18);
            box-shadow: 0 6px 24px rgba(2, 8, 20, 0.55);
            gap: 12px;
        }
        .brand {
            font-size: 1.35rem;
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
        .nav-right {
            display: flex;
            align-items: center;
            gap: 10px;
        }

        .notif-box-wrap { position: relative; }
        .notif-trigger-btn {
            background: rgba(9, 24, 52, 0.88);
            border: 1.5px solid rgba(125, 211, 252, 0.32);
            color: #f8fafc;
            border-radius: 10px;
            padding: 8px 13px;
            font-size: 0.86rem;
            font-weight: 700;
            display: inline-flex;
            align-items: center;
            gap: 7px;
            cursor: pointer;
            transition: all 0.2s;
            position: relative;
        }
        .notif-trigger-btn:hover {
            border-color: #38bdf8;
            color: #7dd3fc;
            background: rgba(13, 36, 76, 0.96);
        }
        .bell-icon-wrap {
            position: relative;
            display: inline-flex;
            align-items: center;
            justify-content: center;
            font-size: 1.05rem;
        }
        .notif-bang-badge {
            position: absolute;
            top: -7px;
            right: -8px;
            min-width: 16px;
            height: 16px;
            padding: 0 4px;
            border-radius: 999px;
            background: #ef4444;
            color: #ffffff;
            font-size: 0.72rem;
            font-weight: 800;
            line-height: 16px;
            text-align: center;
            box-shadow: 0 0 0 2px rgba(4, 12, 28, 0.95);
        }
        .notif-dropdown {
            display: none;
            position: absolute;
            right: 0;
            top: calc(100% + 8px);
            width: 340px;
            max-width: 92vw;
            background: rgba(6, 18, 42, 0.98);
            border: 1.5px solid rgba(125, 211, 252, 0.32);
            border-radius: 14px;
            box-shadow: 0 18px 38px rgba(2, 8, 20, 0.82);
            z-index: 220;
            overflow: hidden;
        }
        .notif-dropdown.open { display: block; }
        .notif-dd-head {
            padding: 12px 14px;
            border-bottom: 1px solid rgba(125, 211, 252, 0.18);
            display: flex;
            justify-content: space-between;
            align-items: center;
            font-size: 0.88rem;
            font-weight: 800;
            color: #ffffff;
        }
        .notif-mark-btn {
            background: rgba(37, 99, 235, 0.25);
            color: #7dd3fc;
            border: 1px solid rgba(125, 211, 252, 0.3);
            border-radius: 7px;
            padding: 4px 9px;
            font-size: 0.74rem;
            font-weight: 700;
            cursor: pointer;
        }
        .notif-mark-btn:hover { background: rgba(37, 99, 235, 0.42); color: #fff; }
        .notif-dd-body {
            max-height: 330px;
            overflow-y: auto;
            display: flex;
            flex-direction: column;
        }
        .notif-row-item {
            padding: 11px 14px;
            border-bottom: 1px solid rgba(125, 211, 252, 0.12);
            font-size: 0.82rem;
            color: #e2e8f0;
        }
        .notif-row-item.unread {
            background: rgba(37, 99, 235, 0.16);
        }
        .notif-row-item.cancelled {
            border-left: 3px solid #ef4444;
        }
        .notif-row-item.approved {
            border-left: 3px solid #10b981;
        }
        .notif-row-meta {
            display: flex;
            justify-content: space-between;
            align-items: center;
            font-size: 0.72rem;
            color: #93c5fd;
            margin-top: 5px;
        }
        .notif-dl-link {
            display: inline-block;
            margin-top: 7px;
            padding: 5px 10px;
            border-radius: 7px;
            background: #10b981;
            color: #ffffff;
            text-decoration: none;
            font-size: 0.76rem;
            font-weight: 700;
        }
        .notif-dl-link:hover { background: #059669; }

        .hamburger-wrap { position: relative; }
        .hamburger-btn {
            width: 42px;
            height: 42px;
            border-radius: 10px;
            background: rgba(9, 24, 52, 0.85);
            border: 1.5px solid rgba(125, 211, 252, 0.3);
            color: #f8fafc;
            display: inline-flex;
            align-items: center;
            justify-content: center;
            cursor: pointer;
            transition: all 0.2s;
        }
        .hamburger-btn:hover { border-color: #38bdf8; color: #38bdf8; background: rgba(13, 36, 76, 0.95); }
        .hamburger-lines { display: flex; flex-direction: column; gap: 4px; width: 18px; }
        .hamburger-lines span { display: block; height: 2px; width: 100%; border-radius: 99px; background: currentColor; }
        .hamburger-menu {
            display: none;
            position: absolute;
            right: 0;
            top: calc(100% + 8px);
            min-width: 215px;
            background: rgba(6, 18, 42, 0.98);
            border: 1.5px solid rgba(125, 211, 252, 0.28);
            border-radius: 14px;
            padding: 8px;
            box-shadow: 0 18px 38px rgba(2, 8, 20, 0.78);
            flex-direction: column;
            gap: 4px;
            z-index: 200;
        }
        .hamburger-menu.open { display: flex; }
        .menu-item {
            padding: 10px 13px;
            border-radius: 9px;
            color: #e2e8f0;
            text-decoration: none;
            font-size: 0.9rem;
            font-weight: 600;
            display: flex;
            align-items: center;
            justify-content: space-between;
            transition: background 0.15s, color 0.15s;
        }
        .menu-item:hover { background: rgba(37, 99, 235, 0.24); color: #ffffff; }
        .menu-divider { height: 1px; background: rgba(125, 211, 252, 0.16); margin: 4px 0; }
        .menu-item.accent { color: #7dd3fc; }
        .menu-item.danger { color: #fca5a5; }
        .menu-item.danger:hover { background: rgba(239, 68, 68, 0.2); color: #fecaca; }

        .btn {
            padding: 9px 16px;
            border-radius: 10px;
            font-weight: 600;
            font-size: 0.88rem;
            text-decoration: none;
            cursor: pointer;
            border: none;
            transition: all 0.2s;
            display: inline-flex;
            align-items: center;
            gap: 6px;
        }
        .btn-primary { background: var(--blue-primary); color: white; box-shadow: 0 4px 14px rgba(37, 99, 235, 0.35); }
        .btn-primary:hover { background: var(--blue-hover); transform: translateY(-1px); }
        .btn-outline { background: rgba(9, 24, 52, 0.72); border: 1.5px solid rgba(125, 211, 252, 0.28); color: #e2e8f0; }
        .btn-outline:hover { border-color: #38bdf8; color: #38bdf8; }
        .btn-success { background: var(--success); color: white; }
        .btn-danger { background: var(--danger); color: white; }
        .container { max-width: 1140px; margin: 32px auto; padding: 0 20px; }

        .section-heading { color: var(--text-on-dark); font-size: 1.25rem; font-weight: 800; letter-spacing: -0.2px; }
        .section-sub { color: var(--muted-on-dark); font-size: 0.84rem; }

        .hero {
            background: linear-gradient(135deg, #071630 0%, #102a5c 55%, #0b3b75 100%);
            border-radius: 22px;
            padding: 36px;
            color: white;
            margin-bottom: 28px;
            border: 1px solid rgba(125, 211, 252, 0.28);
            box-shadow: 0 16px 36px rgba(2, 10, 26, 0.6);
        }
        .hero-header { margin-bottom: 20px; }
        .hero h1 { font-size: 2.1rem; font-weight: 800; line-height: 1.2; margin-bottom: 10px; }
        .hero p { color: #cbd5e1; max-width: 720px; font-size: 0.98rem; }
        .hero-steps { display: flex; gap: 12px; margin-top: 18px; flex-wrap: wrap; }
        .step-pill {
            background: rgba(5, 15, 34, 0.55);
            backdrop-filter: blur(6px);
            padding: 8px 14px;
            border-radius: 99px;
            font-size: 0.82rem;
            font-weight: 600;
            border: 1px solid rgba(125, 211, 252, 0.25);
        }
        .hero-boxes-3 {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
            gap: 16px;
            align-items: stretch;
        }
        .dupe-box {
            background: rgba(5, 15, 34, 0.62);
            padding: 18px 20px;
            border-radius: 16px;
            border: 1px solid rgba(125, 211, 252, 0.3);
            display: flex;
            flex-direction: column;
            justify-content: flex-start;
            height: 100%;
        }
        .refund-lead { font-weight: 800; font-size: 1.08rem; color: #ffffff; }
        .refund-desc { font-weight: 400; font-size: 0.92rem; color: #e2e8f0; }
        .sys-tags {
            margin-top: 22px;
            padding-top: 18px;
            border-top: 1px solid rgba(125, 211, 252, 0.2);
            display: flex;
            align-items: center;
            justify-content: flex-start;
            gap: 12px;
            flex-wrap: wrap;
        }
        .sys-tag {
            background: rgba(5, 15, 34, 0.72);
            border: 1px solid rgba(125, 211, 252, 0.32);
            color: #e0f2fe;
            padding: 8px 14px;
            border-radius: 10px;
            font-size: 0.78rem;
            font-weight: 700;
            letter-spacing: 0.3px;
            white-space: nowrap;
        }

        .grid-3 { display: grid; grid-template-columns: repeat(auto-fit, minmax(310px, 1fr)); gap: 22px; margin-bottom: 30px; align-items: stretch; }
        .grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: 22px; margin-bottom: 32px; align-items: stretch; }
        .grid-4 { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 16px; margin-bottom: 24px; }
        .stat-card {
            background: var(--surface);
            border: 1.5px solid rgba(125, 211, 252, 0.24);
            border-radius: 16px;
            padding: 18px 20px;
            box-shadow: 0 12px 28px rgba(2, 10, 26, 0.45);
        }
        .stat-label { font-size: 0.78rem; font-weight: 700; color: var(--muted-on-dark); text-transform: uppercase; }
        .stat-val { font-size: 1.55rem; font-weight: 800; color: var(--navy); margin-top: 4px; }
        .card {
            background: var(--surface);
            border-radius: 18px;
            padding: 26px;
            border: 1.5px solid rgba(125, 211, 252, 0.24);
            box-shadow: 0 14px 32px rgba(2, 10, 26, 0.5);
            transition: all 0.2s;
            display: flex;
            flex-direction: column;
            justify-content: space-between;
            color: var(--text-main);
        }
        .card:hover { border-color: rgba(56, 189, 248, 0.55); transform: translateY(-2px); box-shadow: 0 18px 36px rgba(2, 10, 26, 0.65); }
        .badge {
            display: inline-block;
            padding: 4px 10px;
            border-radius: 6px;
            font-size: 0.72rem;
            font-weight: 800;
            background: rgba(5, 15, 34, 0.72);
            border: 1px solid rgba(125, 211, 252, 0.32);
            color: #7dd3fc;
            margin-bottom: 12px;
            width: fit-content;
        }
        .price-tag { font-size: 1.85rem; font-weight: 800; color: #ffffff; margin: 12px 0 4px; }
        .stock-box {
            background: var(--blue-soft);
            border: 1px solid rgba(125, 211, 252, 0.24);
            padding: 10px 14px;
            border-radius: 12px;
            display: flex;
            justify-content: space-between;
            align-items: center;
            margin: 16px 0;
            font-size: 0.88rem;
            font-weight: 600;
            color: #e2e8f0;
        }
        .stock-num { font-size: 1.15rem; font-weight: 800; color: #38bdf8; }
        .form-group { margin-bottom: 16px; }
        label { display: block; font-size: 0.85rem; font-weight: 700; margin-bottom: 6px; color: #e2e8f0; }
        input, select, textarea {
            width: 100%;
            padding: 11px 14px;
            border-radius: 10px;
            border: 1.5px solid rgba(125, 211, 252, 0.28);
            font-size: 0.95rem;
            outline: none;
            background: rgba(5, 15, 34, 0.78);
            color: #f8fafc;
        }
        input:focus, select:focus, textarea:focus { border-color: #38bdf8; box-shadow: 0 0 0 3px rgba(56, 189, 248, 0.16); }

        .pw-card { max-width: 580px; padding: 28px 30px; justify-content: flex-start; }
        .pw-card-header { border-bottom: 1px solid rgba(125, 211, 252, 0.18); padding-bottom: 14px; margin-bottom: 20px; }
        .pw-card .form-group { margin-bottom: 15px; }
        .pw-card .form-group:last-of-type { margin-bottom: 20px; }

        .alert {
            padding: 14px 18px;
            border-radius: 12px;
            margin-bottom: 20px;
            font-weight: 600;
            font-size: 0.9rem;
            background: rgba(11, 35, 76, 0.92);
            color: #e0f2fe;
            border: 1px solid rgba(125, 211, 252, 0.35);
            border-left: 5px solid #38bdf8;
            box-shadow: 0 10px 24px rgba(2, 10, 26, 0.45);
        }
        .info-list { list-style: none; display: flex; flex-direction: column; gap: 12px; margin-top: 14px; }
        .info-list li {
            background: var(--blue-soft);
            border: 1px solid rgba(125, 211, 252, 0.22);
            padding: 12px 14px;
            border-radius: 12px;
            font-size: 0.88rem;
            color: #cbd5e1;
        }
        .info-list li b { color: #ffffff; display: block; margin-bottom: 2px; }
        .info-list code {
            background: rgba(15, 38, 78, 0.9);
            color: #7dd3fc;
            padding: 1px 6px;
            border-radius: 5px;
            border: 1px solid rgba(125, 211, 252, 0.22);
        }
        .table-wrap {
            overflow-x: auto;
            background: var(--surface);
            border-radius: 16px;
            border: 1.5px solid rgba(125, 211, 252, 0.24);
            margin-bottom: 28px;
            box-shadow: 0 14px 32px rgba(2, 10, 26, 0.5);
        }
        table { width: 100%; border-collapse: collapse; font-size: 0.9rem; color: #e2e8f0; }
        th { background: rgba(5, 15, 34, 0.82); text-align: left; padding: 14px 16px; font-weight: 700; color: #93c5fd; border-bottom: 1.5px solid rgba(125, 211, 252, 0.22); }
        td { padding: 14px 16px; border-bottom: 1px solid rgba(125, 211, 252, 0.12); vertical-align: middle; }
        code.pass-box {
            background: rgba(5, 15, 34, 0.8);
            border: 1px solid rgba(125, 211, 252, 0.28);
            padding: 3px 8px;
            border-radius: 6px;
            font-family: monospace;
            font-size: 0.88rem;
            color: #7dd3fc;
        }
        .status-pill { padding: 4px 10px; border-radius: 99px; font-size: 0.78rem; font-weight: 700; }
        .st-PENDING { background: rgba(245, 158, 11, 0.2); color: #fcd34d; border: 1px solid rgba(252, 211, 77, 0.35); }
        .st-VERIFYING { background: rgba(56, 189, 248, 0.2); color: #7dd3fc; border: 1px solid rgba(125, 211, 252, 0.35); }
        .st-APPROVED { background: rgba(16, 185, 129, 0.2); color: #6ee7b7; border: 1px solid rgba(110, 231, 183, 0.35); }
        .st-REJECTED { background: rgba(239, 68, 68, 0.2); color: #fca5a5; border: 1px solid rgba(252, 165, 165, 0.35); }

        .qris-stage {
            position: relative;
            width: 220px;
            height: 220px;
            margin: 0 auto;
            border-radius: 12px;
            overflow: hidden;
            border: 1px solid rgba(125, 211, 252, 0.35);
            background: #ffffff;
            display: flex;
            align-items: center;
            justify-content: center;
        }
        .qris-stage img {
            width: 100%;
            height: 100%;
            object-fit: contain;
        }
        .qris-blue-screen {
            display: none;
            position: absolute;
            inset: 0;
            background: rgba(29, 78, 216, 0.96);
            color: #ffffff;
            padding: 16px;
            align-items: center;
            justify-content: center;
            text-align: center;
            z-index: 15;
            font-size: 0.82rem;
            font-weight: 700;
            line-height: 1.45;
        }
        .qris-blue-screen.active {
            display: flex;
        }

        .admin-list-layout {
            display: grid;
            grid-template-columns: 265px 1fr;
            gap: 20px;
            align-items: start;
        }
        .admin-menu-list {
            list-style: none;
            background: var(--surface);
            border: 1.5px solid rgba(125, 211, 252, 0.24);
            border-radius: 16px;
            padding: 10px;
            display: flex;
            flex-direction: column;
            gap: 6px;
            box-shadow: 0 12px 28px rgba(2, 10, 26, 0.45);
        }
        .admin-menu-btn {
            width: 100%;
            text-align: left;
            padding: 11px 14px;
            border-radius: 10px;
            border: 1px solid transparent;
            background: transparent;
            color: #e2e8f0;
            font-size: 0.9rem;
            font-weight: 700;
            cursor: pointer;
            display: flex;
            align-items: center;
            justify-content: space-between;
            transition: all 0.18s;
        }
        .admin-menu-btn:hover {
            background: rgba(37, 99, 235, 0.2);
            color: #ffffff;
        }
        .admin-menu-btn.active {
            background: #2563eb;
            color: #ffffff;
            border-color: rgba(125, 211, 252, 0.45);
            box-shadow: 0 6px 16px rgba(37, 99, 235, 0.35);
        }
        .admin-section-pane {
            display: none;
        }
        .admin-section-pane.active {
            display: block;
        }
        @media (max-width: 820px) {
            .admin-list-layout {
                grid-template-columns: 1fr;
            }
        }

        .notif-toast-wrap {
            position: fixed;
            right: 18px;
            bottom: 18px;
            z-index: 300;
            display: flex;
            flex-direction: column;
            gap: 10px;
            max-width: 350px;
            width: calc(100% - 36px);
            pointer-events: none;
        }
        .notif-toast {
            background: rgba(6, 20, 46, 0.96);
            border: 1px solid rgba(56, 189, 248, 0.45);
            border-left: 4px solid #10b981;
            color: #f8fafc;
            padding: 12px 14px;
            border-radius: 12px;
            box-shadow: 0 14px 30px rgba(2, 8, 20, 0.72);
            font-size: 0.85rem;
            line-height: 1.45;
            transition: opacity 0.25s ease, transform 0.25s ease;
        }
        .notif-toast.is-cancelled {
            border-left-color: #ef4444;
            border-color: rgba(248, 113, 113, 0.45);
        }
        .notif-toast small {
            display: block;
            color: #93c5fd;
            font-size: 0.74rem;
            margin-top: 4px;
        }
        .notif-toast.is-cancelled small {
            color: #fca5a5;
        }

        @media print {
            .no-print { display: none !important; }
            body { background: white; color: black; }
            .card { box-shadow: none; border: 1px solid #ccc; background: white; color: black; }
        }
        @media (max-width: 640px) {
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
            <div class="notif-box-wrap" id="notifBoxWrap">
                <button type="button" class="notif-trigger-btn" id="notifTriggerBtn" aria-expanded="false" aria-label="Notifikasi">
                    <span class="bell-icon-wrap">
                        <span>🔔</span>
                        <span class="notif-bang-badge" id="notifBangBadge" style="display:none;">!</span>
                    </span>
                    <span>Notifikasi</span>
                </button>
                <div class="notif-dropdown" id="notifDropdown">
                    <div class="notif-dd-head">
                        <span>🔔 Notifikasi</span>
                        <button type="button" class="notif-mark-btn" id="notifMarkReadBtn">Tandai Dibaca</button>
                    </div>
                    <div class="notif-dd-body" id="notifDropdownList">
                        <div class="notif-row-item">Memuat notifikasi...</div>
                    </div>
                </div>
            </div>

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
                    <a href="/refund" class="menu-item">Reffund saldo</a>
                    <a href="/bug-report" class="menu-item">Bug report</a>
                    {% if session.get('user_id') %}
                        <div class="menu-divider"></div>
                        <a href="/profile" class="menu-item">Profile</a>
                        {% if session.get('is_admin') %}
                            <a href="/admin" class="menu-item accent">Panel Admin</a>
                        {% else %}
                            <a href="/dashboard" class="menu-item">Pesanan Saya</a>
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
        (function() {
            const btn = document.getElementById('hamburgerBtn');
            const menu = document.getElementById('hamburgerMenu');
            const wrap = document.getElementById('hamburgerWrap');
            if (!btn || !menu || !wrap) return;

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
        })();

        (function() {
            const wrap = document.getElementById('notifToastWrap');
            const boxWrap = document.getElementById('notifBoxWrap');
            const triggerBtn = document.getElementById('notifTriggerBtn');
            const dropdown = document.getElementById('notifDropdown');
            const listEl = document.getElementById('notifDropdownList');
            const bangBadge = document.getElementById('notifBangBadge');
            const markBtn = document.getElementById('notifMarkReadBtn');
            if (!wrap) return;

            const STORAGE_KEY = 'nts_last_seen_notif_id';
            const READ_IDS_KEY = 'nts_read_notif_ids';
            let lastSeenId = parseInt(localStorage.getItem(STORAGE_KEY) || '0', 10) || 0;
            let readIds = new Set(JSON.parse(localStorage.getItem(READ_IDS_KEY) || '[]') || []);
            let latestItems = [];
            let initialized = false;

            function escapeHtml(text) {
                const div = document.createElement('div');
                div.textContent = text == null ? '' : String(text);
                return div.innerHTML;
            }

            function saveReadIds() {
                const arr = Array.from(readIds).slice(-200);
                readIds = new Set(arr);
                localStorage.setItem(READ_IDS_KEY, JSON.stringify(arr));
            }

            function renderDropdown(items) {
                if (!listEl || !bangBadge) return;
                const unreadCount = items.filter(n => !readIds.has(n.id)).length;
                bangBadge.style.display = unreadCount > 0 ? 'inline-block' : 'none';

                if (!items.length) {
                    listEl.innerHTML = '<div class="notif-row-item" style="color:#94a3b8;">Belum ada notifikasi pesanan.</div>';
                    return;
                }

                listEl.innerHTML = items.map(item => {
                    const isCancelled = (item.notif_type || '').toUpperCase() === 'CANCELLED';
                    const isUnread = !readIds.has(item.id);
                    const statusText = isCancelled ? 'Dibatalkan Admin' : 'Di-Approve Admin';
                    const dlBtn = (!isCancelled && item.invoice)
                        ? `<a href="/order/${encodeURIComponent(item.invoice)}" class="notif-dl-link">⬇ Download / Lihat Pesanan</a>`
                        : '';
                    return `
                        <div class="notif-row-item ${isCancelled ? 'cancelled' : 'approved'} ${isUnread ? 'unread' : ''}" data-notif-id="${item.id}">
                            <div><strong>${isCancelled ? '❌' : '✅'} ${escapeHtml(statusText)}</strong> - ${escapeHtml(item.message)}</div>
                            ${dlBtn}
                            <div class="notif-row-meta">
                                <span>${escapeHtml(item.invoice || '')}</span>
                                <span>${escapeHtml(item.created_at || '')}</span>
                            </div>
                        </div>
                    `;
                }).join('');

                listEl.querySelectorAll('[data-notif-id]').forEach(el => {
                    el.addEventListener('click', function() {
                        const idNum = parseInt(this.getAttribute('data-notif-id'), 10);
                        if (!isNaN(idNum)) {
                            readIds.add(idNum);
                            saveReadIds();
                            renderDropdown(latestItems);
                        }
                    });
                });
            }

            if (triggerBtn && dropdown && boxWrap) {
                triggerBtn.addEventListener('click', function(e) {
                    e.stopPropagation();
                    const isOpen = dropdown.classList.toggle('open');
                    triggerBtn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
                    if (isOpen && latestItems.length) {
                        latestItems.forEach(it => readIds.add(it.id));
                        saveReadIds();
                        renderDropdown(latestItems);
                    }
                });

                document.addEventListener('click', function(e) {
                    if (!boxWrap.contains(e.target)) {
                        dropdown.classList.remove('open');
                        triggerBtn.setAttribute('aria-expanded', 'false');
                    }
                });
            }

            if (markBtn) {
                markBtn.addEventListener('click', function(e) {
                    e.stopPropagation();
                    latestItems.forEach(it => readIds.add(it.id));
                    saveReadIds();
                    renderDropdown(latestItems);
                });
            }

            function showToast(item) {
                const isCancelled = (item.notif_type || '').toUpperCase() === 'CANCELLED';
                const symbol = isCancelled ? '❌' : '✅';
                const title = isCancelled ? 'Pesanan Dibatalkan / Ditolak' : 'Pesanan Di-ACC';
                const toast = document.createElement('div');
                toast.className = isCancelled ? 'notif-toast is-cancelled' : 'notif-toast';
                toast.innerHTML = `<strong>${symbol} ${escapeHtml(title)}</strong><div>${escapeHtml(item.message)}</div><small>${escapeHtml(item.created_at)}</small>`;
                wrap.appendChild(toast);

                setTimeout(() => {
                    toast.style.opacity = '0';
                    toast.style.transform = 'translateY(8px)';
                    setTimeout(() => toast.remove(), 260);
                }, 6000);
            }

            async function pollNotifications() {
                try {
                    const res = await fetch('/api/notifications', { cache: 'no-store' });
                    if (!res.ok) return;
                    const data = await res.json();
                    const list = Array.isArray(data.notifications) ? data.notifications : [];
                    latestItems = list;
                    renderDropdown(list);
                    if (!list.length) return;

                    const orderedAsc = [...list].sort((a, b) => a.id - b.id);
                    const maxId = orderedAsc[orderedAsc.length - 1].id;

                    if (!initialized) {
                        initialized = true;
                        if (lastSeenId === 0) {
                            lastSeenId = maxId;
                            localStorage.setItem(STORAGE_KEY, String(lastSeenId));
                            return;
                        }
                    }

                    const newItems = orderedAsc.filter(n => n.id > lastSeenId);
                    for (const item of newItems) {
                        showToast(item);
                        if (item.id > lastSeenId) {
                            lastSeenId = item.id;
                        }
                    }
                    localStorage.setItem(STORAGE_KEY, String(lastSeenId));
                } catch (err) {
                    // Abaikan error jaringan sementara
                }
            }

            pollNotifications();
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
    stocks = get_stock_counts(cur)
    my_orders = []
    logged_in_user = session.get('user_id')

    if logged_in_user:
        cur.execute('''
            SELECT invoice, variant, qty, final_total, status, created_at
            FROM orders
            WHERE user_id = %s
            ORDER BY id DESC
            LIMIT 10
        ''', (logged_in_user,))
        my_orders = cur.fetchall()

    cur.close()
    conn.close()

    html = '''
    <div class="hero">
        <div class="hero-header">
            <h1>NONTRUE LOG DATA AKUN ROBLOX.<br>Cepat, Aman &amp; Otomatis</h1>
            <p>Pilih varian stok file (.txt), bayar sesuai nominal + kode unik QRIS, dan unduh file TXT otomatis setelah di-ACC admin.</p>
            <div class="hero-steps">
                <div class="step-pill">01. Pilih Varian &amp; Lock Stok</div>
                <div class="step-pill">02. Scan QRIS + Kode Unik</div>
                <div class="step-pill">03. ACC Admin &amp; Unduh File TXT</div>
            </div>
        </div>

        <div class="hero-boxes-3">
            <div class="dupe-box">
                <div style="font-size:0.8rem; color:#93c5fd; font-weight:800; letter-spacing:0.4px;">ANTI DUPE FILE</div>
                <div style="font-size:1.1rem; font-weight:800; margin-top:4px;">Tidak akan dupe file dengan pembeli lain</div>
                <div style="font-size:0.85rem; color:#e2e8f0; margin-top:6px;">Setiap file stok langsung dikunci saat checkout dan dihapus dari stock setelah terjual.</div>
            </div>

            <div class="dupe-box">
                <div style="font-size:0.8rem; color:#93c5fd; font-weight:800; letter-spacing:0.4px;">AKSES AKUN</div>
                <div style="font-size:1.1rem; font-weight:800; margin-top:4px;">login / daftar untuk checkout</div>
                <div style="font-size:0.85rem; color:#e2e8f0; margin-top:6px;">Masuk atau daftar akun terlebih dahulu sebelum melakukan pembelian stok dan mengunduh file.</div>
            </div>

            <div class="dupe-box">
                <div style="font-size:0.8rem; color:#93c5fd; font-weight:800; letter-spacing:0.4px;">GARANSI LAYANAN</div>
                <div style="margin-top:4px; line-height:1.45;">
                    <strong class="refund-lead">reffund saldo?</strong>
                    <span class="refund-desc">jika ada kendala atau masalah setelah membeli ressult, maka akan di reffund 100% oleh admin.</span>
                </div>
            </div>
        </div>

        <div class="sys-tags">
            <div class="sys-tag">DATA RESS NONTRUE FORMAT TEXT PER LINE</div>
            <div class="sys-tag">OTOMATIS TERKIRIM SETELAH DI ACC DAN DI PERIKSA ADMIN</div>
        </div>
    </div>

    <div class="grid-3">
        {% for key, item in variants.items() %}
        <div class="card">
            <div>
                <span class="badge">{{ item.badge }}</span>
                <h2 style="font-size:1.3rem; font-weight:800; color:var(--navy);">{{ item.name }}</h2>
                <p style="font-size:0.88rem; color:var(--text-muted); margin-top:6px;">{{ item.desc }}</p>
                <div class="price-tag">{{ item.price | rp }}</div>
                <div style="font-size:0.82rem; font-weight:700; color:var(--cyan);">{{ item.lines }}</div>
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
                    <button type="submit" class="btn btn-primary" style="width:100%; justify-content:center; padding:12px;">
                        Beli Sekarang →
                    </button>
                {% else %}
                    <button type="button" class="btn" style="width:100%; justify-content:center; background:rgba(15, 23, 42, 0.7); color:#94a3b8; border:1px solid rgba(148, 163, 184, 0.25); cursor:not-allowed;" disabled>
                        Stok Habis
                    </button>
                {% endif %}
            </form>
        </div>
        {% endfor %}
    </div>

    <div class="grid-2">
        <div class="card" style="justify-content:flex-start;">
            <span class="badge">PANDUAN SINGKAT</span>
            <h3 style="font-size:1.25rem; font-weight:800; color:var(--navy);">Penjelasan Umum Ress Nontrue</h3>
            <ul class="info-list">
                <li>
                    <b>Apa itu Data Ress Nontrue?</b>
                    Kumpulan log data akun Roblox yang disusun rapi dalam format teks per baris (1 baris = 1 entri data) di dalam file <code>.txt</code> sesuai paket variannya.
                </li>
                <li>
                    <b>Sistem 1 File = 1 Pembeli (Anti Dupe)</b>
                    Begitu kamu checkout, file langsung dikunci pada invoice pesanan sehingga tidak terserobot antrean pembeli lain.
                </li>
                <li>
                    <b>Kode Unik 3 Digit</b>
                    Setiap invoice mendapat tambahan kode unik otomatis untuk memudahkan pencocokan mutasi pembayaran.
                </li>
            </ul>
        </div>

        <div class="card" style="justify-content:flex-start;">
            <span class="badge">KEAMANAN TRANSAKSI</span>
            <h3 style="font-size:1.25rem; font-weight:800; color:var(--navy);">Verified Payment &amp; Bug report</h3>
            <ul class="info-list">
                <li>
                    <b>Wajib ACC Admin Terlebih Dahulu</b>
                    Upload bukti transfer belum otomatis membuka file. Admin akan mengecek kesesuaian nominal dan bukti bayar terlebih dahulu sebelum melakukan ACC.
                </li>
                <li>
                    <b>Auto-Rename File TXT (PSN-Kode.txt)</b>
                    Begitu di-ACC, file stok otomatis diproses menjadi file <code>.txt</code> bernama sesuai kode invoice acak dan langsung siap diunduh.
                </li>
                <li>
                    <b>Bug report</b>
                    Jika menemukan bug atau kendala setelah membeli ressult, kirimkan laporan melalui menu <a href="/bug-report" style="color:#38bdf8; font-weight:700;">Bug report</a>.
                </li>
            </ul>
        </div>
    </div>

    <div style="margin-bottom:36px;">
        <div style="display:flex; justify-content:space-between; align-items:baseline; flex-wrap:wrap; gap:8px; margin-bottom:14px;">
            <h3 class="section-heading">Riwayat Transaksi Saya</h3>
            <span class="section-sub">Hanya menampilkan transaksi milik akunmu sendiri</span>
        </div>
        {% if logged_in_user %}
        <div class="table-wrap">
            <table>
                <thead>
                    <tr>
                        <th>Invoice</th>
                        <th>Varian</th>
                        <th>Jumlah</th>
                        <th>Total Bayar</th>
                        <th>Status</th>
                        <th>Waktu</th>
                        <th>Aksi</th>
                    </tr>
                </thead>
                <tbody>
                    {% for r in my_orders %}
                    <tr>
                        <td><b>{{ r.invoice }}</b></td>
                        <td>{{ variants[r.variant].name }}</td>
                        <td><b>{{ r.qty }} File</b></td>
                        <td><b>{{ r.final_total | rp }}</b></td>
                        <td><span class="status-pill st-{{ r.status }}">{{ r.status }}</span></td>
                        <td><small style="color:var(--text-muted);">{{ r.created_at }}</small></td>
                        <td><a href="/order/{{ r.invoice }}" class="btn btn-primary" style="padding:6px 12px; font-size:0.82rem;">Buka Detail</a></td>
                    </tr>
                    {% else %}
                    <tr><td colspan="7" style="text-align:center; padding:26px; color:var(--text-muted);">Kamu belum memiliki riwayat transaksi.</td></tr>
                    {% endfor %}
                </tbody>
            </table>
        </div>
        {% else %}
        <div class="card" style="text-align:center; padding:28px;">
            <p style="color:var(--text-muted); font-size:0.92rem; margin-bottom:14px;">Masuk atau daftar akun terlebih dahulu untuk melihat riwayat transaksi milikmu.</p>
            <div style="display:flex; gap:10px; justify-content:center; flex-wrap:wrap;">
                <a href="/login" class="btn btn-outline">Login</a>
                <a href="/register" class="btn btn-primary">Daftar Akun</a>
            </div>
        </div>
        {% endif %}
    </div>
    '''
    return render_page(
        html,
        variants=VARIANTS,
        stocks=stocks,
        my_orders=my_orders,
        logged_in_user=logged_in_user
    )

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

        cur.execute(
            "SELECT id FROM refund_requests WHERE invoice = %s AND user_id = %s AND status = 'PENDING'",
            (invoice, session['user_id'])
        )
        if cur.fetchone():
            flash(f"Pengajuan reffund untuk invoice {invoice} sudah ada dan sedang menunggu keputusan admin.")
            cur.close()
            conn.close()
            return redirect(url_for('refund_page'))

        saved_qris = None
        qris_bytes = None
        qris_mime = None
        if qris_file_obj and qris_file_obj.filename:
            ext = os.path.splitext(qris_file_obj.filename)[1].lower()
            allowed_exts = {'.png', '.jpg', '.jpeg', '.webp'}
            if ext not in allowed_exts:
                flash("Format QRIS harus berupa gambar (.png, .jpg, .jpeg, .webp).")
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
        flash(f"Pengajuan reffund saldo untuk invoice {invoice} berhasil dikirim dan menunggu keputusan admin.")
        return redirect(url_for('refund_page'))

    cur.execute("SELECT * FROM refund_requests WHERE user_id = %s ORDER BY id DESC", (session['user_id'],))
    my_refunds = cur.fetchall()
    cur.close()
    conn.close()

    html = '''
    <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px; margin-bottom:20px;">
        <div>
            <h2 class="section-heading" style="font-size:1.6rem;">Reffund saldo</h2>
            <span class="section-sub">Ajukan reffund saldo dengan nomor payment + QRIS (jika ada) serta alasan kendala</span>
        </div>
        <a href="/" class="btn btn-outline">← Halaman Utama</a>
    </div>

    <div style="max-width:620px; margin-bottom:28px;" class="card">
        <span class="badge">PENGAJUAN REFFUND</span>
        <h3 style="font-size:1.2rem; font-weight:800; color:var(--navy); margin-bottom:14px;">Form Reffund saldo</h3>
        <form method="POST" enctype="multipart/form-data">
            <div class="form-group">
                <label>Kode invoice yg ingin di reffund</label>
                <input type="text" name="invoice" placeholder="Contoh: PSN-XXXX-XXXX-XXXX" required>
            </div>
            <div class="form-group">
                <label>Nomor payment (DANA / OVO / GoPay / Rekening)</label>
                <input type="text" name="payment_number" placeholder="Contoh: DANA 08xxxxxxxxxx / BCA 1234567890" required>
            </div>
            <div class="form-group">
                <label>QRIS tujuan reffund (jika ada)</label>
                <input type="file" name="refund_qris" accept="image/*">
            </div>
            <div class="form-group">
                <label>Alasan reffund</label>
                <textarea name="reason" rows="4" placeholder="Jelaskan kendala atau masalah setelah membeli ressult..." required></textarea>
            </div>
            <button type="submit" class="btn btn-primary" style="width:100%; justify-content:center; padding:12px;">Ajukan Reffund saldo</button>
        </form>
    </div>

    <h3 class="section-heading" style="margin-bottom:12px;">Riwayat Pengajuan Reffund saldo</h3>
    <div class="table-wrap">
        <table>
            <thead>
                <tr>
                    <th>Kode invoice</th>
                    <th>Nominal</th>
                    <th>Nomor payment</th>
                    <th>QRIS</th>
                    <th>Alasan reffund</th>
                    <th>Status Admin</th>
                    <th>Waktu</th>
                </tr>
            </thead>
            <tbody>
                {% for r in my_refunds %}
                <tr>
                    <td><b>{{ r.invoice }}</b></td>
                    <td><b>{{ r.amount | rp }}</b></td>
                    <td><code class="pass-box">{{ r.payment_number }}</code></td>
                    <td>
                        {% if r.qris_file %}
                            <span style="color:#6ee7b7; font-size:0.8rem; font-weight:700;">Ada QRIS</span>
                        {% else %}
                            <span style="color:var(--text-muted); font-size:0.8rem;">-</span>
                        {% endif %}
                    </td>
                    <td>{{ r.reason }}</td>
                    <td><span class="status-pill st-{{ r.status }}">{{ r.status }}</span></td>
                    <td><small style="color:var(--text-muted);">{{ r.created_at }}</small></td>
                </tr>
                {% else %}
                <tr><td colspan="7" style="text-align:center; padding:26px; color:var(--text-muted);">Belum ada pengajuan reffund saldo.</td></tr>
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
            flash("Silakan tulis detail bug atau kendala terlebih dahulu.")
            return redirect(url_for('bug_report'))

        now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        conn = get_db()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO bug_reports (reporter, page_url, description, created_at) VALUES (%s, %s, %s, %s)",
            (reporter, page_url, description, now_str)
        )
        conn.commit()
        cur.close()
        conn.close()
        flash("Laporan bug berhasil dikirim dan tercatat di panel admin.")
        return redirect(url_for('bug_report'))

    html = '''
    <div style="max-width:620px; margin:20px auto;" class="card">
        <span class="badge">LAPORAN MASALAH</span>
        <h2 style="font-size:1.5rem; font-weight:800; color:var(--navy); margin-bottom:6px;">Bug report</h2>
        <p style="font-size:0.9rem; color:var(--text-muted); margin-bottom:18px;">
            Laporkan bug, error halaman, atau kendala transaksi agar segera diperiksa oleh admin.
        </p>

        <form method="POST">
            {% if not session.get('user_id') %}
            <div class="form-group">
                <label>Nama / Username Kamu</label>
                <input type="text" name="reporter" placeholder="Minimal 8 huruf/angka" required>
            </div>
            {% endif %}
            <div class="form-group">
                <label>Halaman / Fitur yang Bermasalah</label>
                <input type="text" name="page_url" value="/" placeholder="Contoh: /checkout atau /profile" required>
            </div>
            <div class="form-group">
                <label>Deskripsi Bug / Kendala</label>
                <textarea name="description" rows="4" placeholder="Jelaskan kronologi bug atau kendala yang dialami..." required></textarea>
            </div>
            <button type="submit" class="btn btn-primary" style="padding:11px 20px;">Kirim Bug report</button>
        </form>
    </div>
    '''
    return render_page(html)

@app.route('/profile', methods=['GET', 'POST'])
def profile():
    if not session.get('user_id'):
        flash("Silakan masuk terlebih dahulu untuk membuka halaman Profile.")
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
            flash("Password baru minimal 8 huruf/angka (A-Z/a-z/0-9).")
        elif new_pw != confirm_pw:
            flash("Konfirmasi password baru tidak cocok.")
        else:
            now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            cur.execute("UPDATE users SET password = %s, last_pw_change = %s WHERE id = %s",
                        (new_pw, now_str, user['id']))
            cur.execute('''INSERT INTO password_logs (user_id, username, old_password, new_password, changed_at)
                        VALUES (%s, %s, %s, %s, %s)''',
                        (user['id'], user['username'], user['password'], new_pw, now_str))
            conn.commit()
            flash("Password berhasil diperbarui!")
            cur.execute("SELECT * FROM users WHERE id = %s", (session['user_id'],))
            user = cur.fetchone()

    cur.close()
    conn.close()
    can_change_pw, pw_cooldown_text = get_password_cooldown_status(user['last_pw_change'])

    html = '''
    <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px; margin-bottom:20px;">
        <div>
            <h2 class="section-heading" style="font-size:1.6rem;">Profile Pengguna - {{ user.username }}</h2>
            <span class="section-sub">Kelola keamanan akun dan pengaturan ganti password (7 hari)</span>
        </div>
        <a href="/" class="btn btn-outline">← Halaman Utama</a>
    </div>

    <div class="grid-3">
        <div class="stat-card">
            <div class="stat-label">Username</div>
            <div class="stat-val" style="font-size:1.25rem;">{{ user.username }}</div>
        </div>
        <div class="stat-card">
            <div class="stat-label">Nomor WhatsApp</div>
            <div class="stat-val" style="font-size:1.25rem;">{{ user.whatsapp }}</div>
        </div>
        <div class="stat-card">
            <div class="stat-label">Status Ganti Password</div>
            <div class="stat-val" style="font-size:0.95rem; color:{% if can_change_pw %}#6ee7b7{% else %}#fcd34d{% endif %};">{{ pw_cooldown_text }}</div>
        </div>
    </div>

    <div class="card pw-card">
        <div class="pw-card-header">
            <span class="badge" style="margin-bottom:8px;">KEAMANAN AKUN</span>
            <h3 style="font-size:1.2rem; font-weight:800; color:var(--navy);">Ganti Password</h3>
        </div>
        <form method="POST">
            <div class="form-group">
                <label>Password Saat Ini</label>
                <input type="password" name="old_password" placeholder="Masukkan password saat ini" required>
            </div>
            <div class="form-group">
                <label>Password Baru (Min. 8 Huruf/Angka)</label>
                <input type="password" name="new_password" pattern="[A-Za-z0-9]{8,}" minlength="8" placeholder="Minimal 8 huruf/angka" required>
            </div>
            <div class="form-group">
                <label>Konfirmasi Password Baru</label>
                <input type="password" name="confirm_password" pattern="[A-Za-z0-9]{8,}" minlength="8" placeholder="Ulangi password baru" required>
            </div>
            {% if can_change_pw %}
                <button type="submit" class="btn btn-primary" style="width:100%; justify-content:center; padding:12px;">Simpan Password Baru</button>
            {% else %}
                <button type="button" class="btn" style="width:100%; justify-content:center; padding:12px; background:rgba(15,23,42,0.75); color:#94a3b8; cursor:not-allowed;" disabled>
                    Menunggu Cooldown 7 Hari
                </button>
            {% endif %}
        </form>
    </div>
    '''
    return render_page(html, user=user, can_change_pw=can_change_pw, pw_cooldown_text=pw_cooldown_text)

@app.route('/register', methods=['GET', 'POST'])
def register():
    if is_rate_limited(f"reg:{get_client_ip()}", limit=8, window_sec=60):
        flash("Terlalu banyak percobaan pendaftaran. Tunggu sebentar.")
        return redirect(url_for('register'))

    if request.method == 'POST':
        username = request.form['username'].strip()
        password = request.form['password']
        whatsapp = request.form['whatsapp'].strip()
        if not ALNUM_8_PATTERN.match(username):
            flash("Username minimal 8 huruf/angka (hanya huruf A-Z/a-z dan angka 0-9).")
            return redirect(url_for('register'))
        if not ALNUM_8_PATTERN.match(password):
            flash("Password minimal 8 huruf/angka (hanya huruf A-Z/a-z dan angka 0-9).")
            return redirect(url_for('register'))
        conn = get_db()
        cur = conn.cursor()
        try:
            now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            cur.execute("INSERT INTO users (username, password, whatsapp, last_pw_change) VALUES (%s, %s, %s, %s)",
                        (username, password, whatsapp, now_str))
            conn.commit()
            flash("Pendaftaran berhasil! Silakan masuk menggunakan akunmu.")
            return redirect(url_for('login'))
        except psycopg.IntegrityError:
            conn.rollback()
            flash("Username sudah dipakai, silakan pilih username lain.")
        finally:
            cur.close()
            conn.close()

    html = '''
    <div style="max-width:440px; margin:40px auto;" class="card">
        <h2 style="font-size:1.5rem; font-weight:800; margin-bottom:6px; color:var(--navy);">Daftar Akun Baru</h2>
        <p style="font-size:0.88rem; color:var(--text-muted); margin-bottom:20px;">Username dan password minimal 8 huruf/angka, serta nomor WhatsApp aktif.</p>
        <form method="POST">
            <div class="form-group">
                <label>Username (Min. 8 Huruf/Angka)</label>
                <input type="text" name="username" pattern="[A-Za-z0-9]{8,}" minlength="8" title="Minimal 8 karakter huruf atau angka" required>
            </div>
            <div class="form-group">
                <label>Password (Min. 8 Huruf/Angka)</label>
                <input type="password" name="password" pattern="[A-Za-z0-9]{8,}" minlength="8" title="Minimal 8 karakter huruf atau angka" required>
            </div>
            <div class="form-group">
                <label>Nomor WhatsApp</label>
                <input type="text" name="whatsapp" placeholder="08xxxxxxxxxx" required>
            </div>
            <button type="submit" class="btn btn-primary" style="width:100%; justify-content:center; padding:12px;">Buat Akun</button>
        </form>
        <p style="margin-top:16px; font-size:0.85rem; text-align:center; color:var(--text-muted);">Sudah punya akun? <a href="/login" style="color:#38bdf8; font-weight:700;">Login di sini</a></p>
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
                flash("Login admin berhasil. Masukkan PIN Admin & Admin Key untuk membuka Panel Admin.")
                return redirect(url_for('admin_pin_verify'))
            flash(f"Selamat datang kembali, {user['username']}!")
            return redirect(url_for('index'))
        flash("Username atau password salah.")

    html = '''
    <div style="max-width:440px; margin:40px auto;" class="card">
        <h2 style="font-size:1.5rem; font-weight:800; margin-bottom:6px; color:var(--navy);">Login ke NONTRUESTOCK</h2>
        <p style="font-size:0.88rem; color:var(--text-muted); margin-bottom:20px;">Login untuk membeli stok dan mengunduh file pesanan.</p>
        <form method="POST">
            <div class="form-group">
                <label>Username</label>
                <input type="text" name="username" required>
            </div>
            <div class="form-group">
                <label>Password</label>
                <input type="password" name="password" required>
            </div>
            <button type="submit" class="btn btn-primary" style="width:100%; justify-content:center; padding:12px;">Login</button>
        </form>
        <p style="margin-top:16px; font-size:0.85rem; text-align:center; color:var(--text-muted);">Belum punya akun? <a href="/register" style="color:#38bdf8; font-weight:700;">Daftar sekarang</a></p>
    </div>
    '''
    return render_page(html)

@app.route('/admin/pin', methods=['GET', 'POST'])
def admin_pin_verify():
    if not session.get('user_id') or not session.get('is_admin'):
        return redirect(url_for('login'))

    ip = get_client_ip()
    if is_rate_limited(f"pin:{ip}", limit=6, window_sec=120):
        flash("Terlalu banyak percobaan verifikasi admin. Tunggu 2 menit.")
        return redirect(url_for('index'))

    if request.method == 'POST':
        pin_input = request.form.get('pin', '').strip()
        key_input = request.form.get('admin_key', '').strip()
        if pin_input == ADMIN_PIN and key_input == ADMIN_KEY:
            session['admin_pin_ok'] = True
            flash("Verifikasi Admin berhasil. Selamat datang di Panel Admin.")
            return redirect(url_for('admin_panel'))
        flash("PIN Admin atau Admin Key salah.")

    html = '''
    <div style="max-width:430px; margin:48px auto;" class="card">
        <span class="badge">KEAMANAN ADMIN</span>
        <h2 style="font-size:1.45rem; font-weight:800; margin-bottom:6px; color:var(--navy);">Verifikasi Akses Admin</h2>
        <p style="font-size:0.88rem; color:var(--text-muted); margin-bottom:20px;">Masukkan PIN Admin dan Admin Key untuk mengakses Panel Kontrol.</p>
        <form method="POST">
            <div class="form-group">
                <label>Kode PIN Admin</label>
                <input type="password" name="pin" autocomplete="one-time-code" required>
            </div>
            <div class="form-group">
                <label>Admin Key</label>
                <input type="password" name="admin_key" required>
            </div>
            <button type="submit" class="btn btn-primary" style="width:100%; justify-content:center; padding:12px;">Buka Panel Admin</button>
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

    if is_rate_limited(f"checkout:{session['user_id']}", limit=10, window_sec=60):
        flash("Terlalu banyak checkout dalam 1 menit. Tunggu sebentar.")
        return redirect(url_for('index'))

    variant = request.form.get('variant')
    try:
        qty = int(request.form.get('qty', 1))
    except ValueError:
        qty = 1
    if variant not in VARIANTS or qty < 1 or qty > 100:
        return redirect(url_for('index'))

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "SELECT id FROM stock_files WHERE variant = %s AND status = 'AVAILABLE' ORDER BY id ASC LIMIT %s FOR UPDATE",
        (variant, qty)
    )
    selected_rows = cur.fetchall()
    if len(selected_rows) < qty:
        cur.close()
        conn.close()
        flash(f"Maaf, stok tersisa hanya {len(selected_rows)} file.")
        return redirect(url_for('index'))

    invoice = generate_psn_code(cur)
    selected_ids = [r['id'] for r in selected_rows]
    cur.execute(
        "UPDATE stock_files SET status = 'RESERVED', reserved_invoice = %s WHERE id = ANY(%s)",
        (invoice, selected_ids)
    )

    base_total = VARIANTS[variant]['price'] * qty
    unique_code = random.randint(101, 999)
    final_total = base_total + unique_code

    cur.execute('''INSERT INTO orders
        (invoice, user_id, username, whatsapp, variant, qty, base_total, unique_code, final_total, status, created_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'PENDING', %s)''',
        (invoice, session['user_id'], session['username'], session['whatsapp'], variant, qty,
         base_total, unique_code, final_total, datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
    conn.commit()
    cur.close()
    conn.close()

    flash(f"Stok berhasil dikunci untuk invoice {invoice}! Silakan bayar dan upload bukti transfer.")
    return redirect(url_for('order_detail', invoice=invoice))

@app.route('/order/<invoice>', methods=['GET', 'POST'])
def order_detail(invoice):
    if not session.get('user_id'):
        return redirect(url_for('login'))

    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM orders WHERE invoice = %s", (invoice,))
    order = cur.fetchone()
    if not order or (order['user_id'] != session['user_id'] and not admin_unlocked()):
        cur.close()
        conn.close()
        return "Pesanan tidak ditemukan", 404

    if request.method == 'POST' and 'proof' in request.files:
        file = request.files['proof']
        allowed_exts = {'.png', '.jpg', '.jpeg', '.webp'}
        if file and file.filename:
            ext = os.path.splitext(file.filename)[1].lower()
            if ext not in allowed_exts:
                cur.close()
                conn.close()
                flash("Format bukti harus berupa gambar (.png, .jpg, .jpeg, .webp).")
                return redirect(url_for('order_detail', invoice=invoice))
            filename = secure_filename(f"{invoice}_bukti{ext}")
            proof_bytes = file.read()
            proof_mime = file.mimetype or 'image/png'
            cur.execute(
                "UPDATE orders SET proof_file = %s, proof_data = %s, proof_mime = %s, status = 'VERIFYING' WHERE invoice = %s",
                (filename, bytes(proof_bytes), proof_mime, invoice)
            )
            conn.commit()
            cur.close()
            conn.close()
            flash("Bukti pembayaran berhasil dikirim! Mohon tunggu admin melakukan ACC.")
            return redirect(url_for('order_detail', invoice=invoice))

    cur.close()
    conn.close()
    qris_exists = os.path.exists(os.path.join(STATIC_DIR, 'qris.png'))
    qris_paid_overlay = order['status'] in ['VERIFYING', 'APPROVED']

    html = '''
    <div style="max-width:760px; margin:0 auto;" class="card">
        <div style="display:flex; justify-content:space-between; align-items:center; border-bottom:1.5px solid rgba(125, 211, 252, 0.22); padding-bottom:16px; margin-bottom:20px;">
            <div>
                <span style="font-size:0.8rem; font-weight:700; color:var(--text-muted);">INVOICE RESMI NONTRUESTOCK</span>
                <h2 style="font-size:1.5rem; font-weight:800; color:var(--navy);">{{ order.invoice }}</h2>
            </div>
            <span class="status-pill st-{{ order.status }}">{{ order.status }}</span>
        </div>

        <div style="display:grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap:20px; margin-bottom:24px;">
            <div style="background:var(--blue-soft); padding:18px; border-radius:14px; border:1px solid rgba(125, 211, 252, 0.24);">
                <div style="font-size:0.8rem; font-weight:700; color:#7dd3fc;">RINCIAN PRODUK</div>
                <div style="font-weight:800; font-size:1.1rem; margin-top:4px; color:#ffffff;">{{ variants[order.variant].name }}</div>
                <div style="font-size:0.88rem; color:var(--text-muted);">{{ variants[order.variant].lines }}</div>
                <hr style="border:none; border-top:1px dashed rgba(125, 211, 252, 0.28); margin:12px 0;">
                <div style="display:flex; justify-content:space-between; font-size:0.9rem;">
                    <span>Jumlah ({{ order.qty }} file):</span>
                    <b>{{ order.base_total | rp }}</b>
                </div>
                <div style="display:flex; justify-content:space-between; font-size:0.9rem; color:var(--cyan);">
                    <span>Kode Unik Mutasi:</span>
                    <b>+ Rp {{ order.unique_code }}</b>
                </div>
                <div style="display:flex; justify-content:space-between; font-size:1.15rem; margin-top:10px; color:#ffffff;">
                    <span><b>TOTAL TRANSFER:</b></span>
                    <b style="color:#38bdf8;">{{ order.final_total | rp }}</b>
                </div>
            </div>

            <div style="text-align:center; background:var(--blue-soft); padding:18px; border-radius:14px; border:1px solid rgba(125, 211, 252, 0.24);">
                <div style="font-size:0.85rem; font-weight:800; margin-bottom:10px; color:#ffffff;">SCAN QRIS PEMBAYARAN</div>
                <div class="qris-stage" id="qrisStage">
                    {% if qris_exists %}
                        <img src="/static/qris.png" alt="QRIS">
                    {% else %}
                        <div style="padding:24px 10px; background:rgba(239, 68, 68, 0.18); color:#7f1d1d; font-size:0.82rem; font-weight:700;">
                            File <b>static/qris.png</b> belum dimasukkan oleh Admin.
                        </div>
                    {% endif %}
                    <div class="qris-blue-screen {% if qris_paid_overlay %}active{% endif %}" id="qrisBlueScreen">
                        payment success mohon di tunggu, admin sedang melakukan pengecekan payment, setelah disetujui maka file txt kamu siap di unduh.
                    </div>
                </div>
                <p style="font-size:0.78rem; color:var(--text-muted); margin-top:8px;">Transfer persis hingga 3 digit terakhir: <b style="color:#e2e8f0;">{{ order.final_total | rp }}</b></p>
                {% if order.status == 'PENDING' %}
                    <button type="button" class="btn btn-outline" id="btnMarkQrisPaid" style="margin-top:8px; padding:6px 12px; font-size:0.78rem;">Saya Sudah Bayar QRIS</button>
                {% endif %}
            </div>
        </div>

        {% if order.status in ['PENDING', 'VERIFYING'] %}
        <div style="background:var(--blue-soft); padding:20px; border-radius:14px; border:1.5px dashed rgba(125, 211, 252, 0.35);" class="no-print">
            <h3 style="font-size:1rem; font-weight:800; margin-bottom:8px; color:#ffffff;">Upload Bukti Transfer</h3>
            <form method="POST" enctype="multipart/form-data" style="display:flex; gap:12px; flex-wrap:wrap;">
                <input type="file" id="proofFileInput" name="proof" accept="image/*" required style="flex:1;">
                <button type="submit" class="btn btn-primary">Kirim Bukti Pembayaran</button>
            </form>
            {% if order.proof_file %}
                <p style="font-size:0.82rem; color:#6ee7b7; margin-top:8px; font-weight:600;">✓ Bukti sudah diupload ({{ order.proof_file }}). Stok terkunci dan menunggu ACC admin.</p>
            {% endif %}
        </div>
        {% endif %}

        {% if order.status == 'APPROVED' %}
        <div style="background:rgba(16, 185, 129, 0.14); border:1.5px solid rgba(110, 231, 183, 0.45); padding:22px; border-radius:14px; text-align:center;">
            <h3 style="color:#6ee7b7; font-weight:800; font-size:1.2rem;">Pembayaran Disetujui (LUNAS)</h3>
            <p style="font-size:0.9rem; color:#d1fae5; margin:6px 0 16px;">File TXT kamu sudah siap dengan nama <b>{{ order.delivery_txt }}</b>.</p>
            <div style="display:flex; gap:12px; justify-content:center; flex-wrap:wrap;" class="no-print">
                <a href="/download/{{ order.invoice }}" class="btn btn-success" style="padding:12px 24px; font-size:1rem;">⬇ Download {{ order.delivery_txt }}</a>
                <a href="/refund" class="btn btn-outline">Reffund saldo</a>
                <button onclick="window.print()" class="btn btn-primary">🖨 Cetak / Simpan Struk PDF</button>
            </div>
        </div>
        {% endif %}
    </div>

    <script>
        (function() {
            const overlay = document.getElementById('qrisBlueScreen');
            const paidBtn = document.getElementById('btnMarkQrisPaid');
            const proofInput = document.getElementById('proofFileInput');

            function showBlueScreen() {
                if (overlay) overlay.classList.add('active');
            }

            if (paidBtn) {
                paidBtn.addEventListener('click', showBlueScreen);
            }
            if (proofInput) {
                proofInput.addEventListener('change', function() {
                    if (this.files && this.files.length > 0) {
                        showBlueScreen();
                    }
                });
            }
        })();
    </script>
    '''
    return render_page(html, order=order, variants=VARIANTS, qris_exists=qris_exists, qris_paid_overlay=qris_paid_overlay)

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
    if not order or order['status'] != 'APPROVED' or not order['delivery_content']:
        return "Akses ditolak atau pesanan belum di-ACC.", 403
    if order['user_id'] != session['user_id'] and not admin_unlocked():
        return "Akses ditolak.", 403

    buf = io.BytesIO(order['delivery_content'].encode('utf-8'))
    return send_file(buf, as_attachment=True, download_name=order['delivery_txt'], mimetype='text/plain')

@app.route('/dashboard')
def dashboard():
    if not session.get('user_id'):
        return redirect(url_for('login'))
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM orders WHERE user_id = %s ORDER BY id DESC", (session['user_id'],))
    orders = cur.fetchall()
    cur.close()
    conn.close()

    html = '''
    <h2 class="section-heading" style="font-size:1.5rem; margin-bottom:16px;">Pesanan Saya</h2>
    <div class="table-wrap">
        <table>
            <thead>
                <tr>
                    <th>Invoice</th>
                    <th>Varian</th>
                    <th>Jumlah</th>
                    <th>Total Bayar</th>
                    <th>Status</th>
                    <th>Aksi</th>
                </tr>
            </thead>
            <tbody>
                {% for o in orders %}
                <tr>
                    <td><b>{{ o.invoice }}</b><br><small style="color:var(--text-muted);">{{ o.created_at }}</small></td>
                    <td>{{ variants[o.variant].name }}</td>
                    <td>{{ o.qty }} File</td>
                    <td><b>{{ o.final_total | rp }}</b></td>
                    <td><span class="status-pill st-{{ o.status }}">{{ o.status }}</span></td>
                    <td><a href="/order/{{ o.invoice }}" class="btn btn-primary" style="padding:6px 12px; font-size:0.82rem;">Buka Detail</a></td>
                </tr>
                {% else %}
                <tr><td colspan="6" style="text-align:center; padding:30px; color:var(--text-muted);">Belum ada transaksi.</td></tr>
                {% endfor %}
            </tbody>
        </table>
    </div>
    '''
    return render_page(html, orders=orders, variants=VARIANTS)

@app.route('/admin')
def admin_panel():
    if not session.get('user_id') or not session.get('is_admin'):
        return redirect(url_for('login'))
    if not session.get('admin_pin_ok'):
        return redirect(url_for('admin_pin_verify'))

    conn = get_db()
    cur = conn.cursor()
    stocks = get_stock_counts(cur)
    total_stock = sum(stocks.values())

    cur.execute("SELECT id, variant, filename, status, reserved_invoice, created_at FROM stock_files ORDER BY id DESC LIMIT 100")
    stock_items = cur.fetchall()

    cur.execute("SELECT id, invoice, user_id, username, whatsapp, variant, qty, base_total, unique_code, final_total, status, proof_file, delivery_txt, created_at FROM orders ORDER BY id DESC")
    orders = cur.fetchall()

    cur.execute("SELECT * FROM users ORDER BY id DESC")
    users = cur.fetchall()

    cur.execute("SELECT * FROM password_logs ORDER BY id DESC LIMIT 50")
    pw_logs = cur.fetchall()

    cur.execute("SELECT * FROM bug_reports ORDER BY id DESC LIMIT 50")
    bugs = cur.fetchall()

    cur.execute("SELECT id, user_id, username, invoice, amount, payment_number, qris_file, reason, status, created_at, reviewed_at FROM refund_requests ORDER BY id DESC LIMIT 50")
    refunds = cur.fetchall()

    cur.execute("SELECT COALESCE(SUM(final_total), 0) AS total FROM orders WHERE status = 'APPROVED'")
    revenue_row = cur.fetchone()
    cur.close()
    conn.close()

    total_users = len(users)
    total_orders = len(orders)
    total_revenue = revenue_row['total'] if revenue_row else 0

    html = '''
    <h2 class="section-heading" style="font-size:1.6rem; margin-bottom:18px;">Panel Kontrol Admin - NONTRUESTOCK</h2>

    <div class="grid-4">
        <div class="stat-card">
            <div class="stat-label">Total Pengguna Terdaftar</div>
            <div class="stat-val">{{ total_users }} User</div>
        </div>
        <div class="stat-card">
            <div class="stat-label">Total Pesanan Masuk</div>
            <div class="stat-val">{{ total_orders }} Order</div>
        </div>
        <div class="stat-card">
            <div class="stat-label">Omzet Terverifikasi (ACC)</div>
            <div class="stat-val" style="color:#38bdf8;">{{ total_revenue | rp }}</div>
        </div>
        <div class="stat-card">
            <div class="stat-label">Total Stok Aktif</div>
            <div class="stat-val" style="color:#7dd3fc;">{{ total_stock }} File</div>
        </div>
    </div>

    <div class="admin-list-layout">
        <ul class="admin-menu-list" id="adminMenuNav">
            <li><button type="button" class="admin-menu-btn active" data-target="sec-stock"><span>📦 Kelola Stock (Tambah/Hapus)</span><span>→</span></button></li>
            <li><button type="button" class="admin-menu-btn" data-target="sec-orders"><span>💳 Verifikasi Pesanan</span><span>→</span></button></li>
            <li><button type="button" class="admin-menu-btn" data-target="sec-refund"><span>💸 Pengajuan Reffund Saldo</span><span>→</span></button></li>
            <li><button type="button" class="admin-menu-btn" data-target="sec-pwlog"><span>🔐 Log Ganti Password</span><span>→</span></button></li>
            <li><button type="button" class="admin-menu-btn" data-target="sec-buglog"><span>🐛 Log Bug Report</span><span>→</span></button></li>
            <li><button type="button" class="admin-menu-btn" data-target="sec-users"><span>👥 Daftar Pengguna Terdaftar</span><span>→</span></button></li>
        </ul>

        <div>
            <div class="admin-section-pane active" id="sec-stock">
                <div class="card" style="margin-bottom:20px;">
                    <h3 style="font-size:1.15rem; font-weight:800; margin-bottom:12px; color:#ffffff;">📦 Tambah / Upload Stok File (.txt)</h3>
                    <div style="display:flex; gap:12px; margin-bottom:16px; flex-wrap:wrap;">
                        {% for k, v in variants.items() %}
                            <div style="background:var(--blue-soft); padding:10px 14px; border-radius:10px; border:1px solid rgba(125, 211, 252, 0.24);">
                                <span style="font-size:0.8rem; color:var(--text-muted);">{{ v.name }}:</span>
                                <b style="color:#38bdf8; margin-left:6px;">{{ stocks[k] }} File</b>
                            </div>
                        {% endfor %}
                    </div>
                    <form action="/admin/upload_stock" method="POST" enctype="multipart/form-data" style="display:flex; gap:12px; flex-wrap:wrap; align-items:flex-end;">
                        <div style="flex:1; min-width:200px;">
                            <label>Pilih Kategori Varian</label>
                            <select name="variant" required>
                                {% for k, v in variants.items() %}
                                    <option value="{{ k }}">{{ v.name }} ({{ v.price | rp }})</option>
                                {% endfor %}
                            </select>
                        </div>
                        <div style="flex:2; min-width:230px;">
                            <label>Pilih File .txt (Bisa pilih banyak file sekaligus)</label>
                            <input type="file" name="txt_files" accept=".txt" multiple required>
                        </div>
                        <button type="submit" class="btn btn-primary" style="padding:12px 20px;">+ Tambah Stock</button>
                    </form>
                </div>

                <h3 class="section-heading" style="margin-bottom:12px;">Daftar Data Stock Tersimpan</h3>
                <div class="table-wrap">
                    <table>
                        <thead>
                            <tr>
                                <th>ID</th>
                                <th>Varian</th>
                                <th>Nama File</th>
                                <th>Status</th>
                                <th>Invoice Lock</th>
                                <th>Aksi</th>
                            </tr>
                        </thead>
                        <tbody>
                            {% for s in stock_items %}
                            <tr>
                                <td>#{{ s.id }}</td>
                                <td>{{ variants[s.variant].name if s.variant in variants else s.variant }}</td>
                                <td><code class="pass-box">{{ s.filename }}</code></td>
                                <td><span class="status-pill {% if s.status == 'AVAILABLE' %}st-APPROVED{% else %}st-PENDING{% endif %}">{{ s.status }}</span></td>
                                <td>{{ s.reserved_invoice or '-' }}</td>
                                <td>
                                    <form action="/admin/delete_stock/{{ s.id }}" method="POST" style="display:inline;" onsubmit="return confirm('Hapus data stock #{{ s.id }} ({{ s.filename }})?')">
                                        <button type="submit" class="btn btn-danger" style="padding:5px 11px; font-size:0.78rem;">Hapus</button>
                                    </form>
                                </td>
                            </tr>
                            {% else %}
                            <tr><td colspan="6" style="text-align:center; padding:24px; color:var(--text-muted);">Belum ada data stock tersimpan.</td></tr>
                            {% endfor %}
                        </tbody>
                    </table>
                </div>
            </div>

            <div class="admin-section-pane" id="sec-orders">
                <h3 class="section-heading" style="margin-bottom:12px;">💳 Verifikasi Pesanan &amp; Pembayaran</h3>
                <div class="table-wrap">
                    <table>
                        <thead>
                            <tr>
                                <th>Invoice &amp; Waktu</th>
                                <th>Pembeli &amp; WA</th>
                                <th>Pesanan</th>
                                <th>Total + Kode Unik</th>
                                <th>Bukti TF</th>
                                <th>Status</th>
                                <th>Aksi Admin</th>
                            </tr>
                        </thead>
                        <tbody>
                            {% for o in orders %}
                            <tr>
                                <td><b>{{ o.invoice }}</b><br><small style="color:var(--text-muted);">{{ o.created_at }}</small></td>
                                <td><b>{{ o.username }}</b><br><small style="color:#6ee7b7; font-weight:600;">{{ o.whatsapp }}</small></td>
                                <td>{{ variants[o.variant].name }}<br><b>{{ o.qty }} File</b></td>
                                <td><b style="color:#38bdf8; font-size:1rem;">{{ o.final_total | rp }}</b><br><small style="color:var(--text-muted);">Kode unik: {{ o.unique_code }}</small></td>
                                <td>
                                    {% if o.proof_file %}
                                        <a href="/proof/{{ o.invoice }}" target="_blank" class="btn btn-outline" style="padding:5px 10px; font-size:0.8rem;">Lihat Bukti</a>
                                    {% else %}
                                        <span style="color:var(--text-muted); font-size:0.8rem;">Belum upload</span>
                                    {% endif %}
                                </td>
                                <td><span class="status-pill st-{{ o.status }}">{{ o.status }}</span></td>
                                <td>
                                    {% if o.status in ['PENDING', 'VERIFYING'] %}
                                        <div style="display:flex; gap:6px;">
                                            <a href="/admin/approve/{{ o.invoice }}" class="btn btn-success" style="padding:6px 12px; font-size:0.8rem;">✓ ACC</a>
                                            <a href="/admin/reject/{{ o.invoice }}" class="btn btn-danger" style="padding:6px 12px; font-size:0.8rem;" onclick="return confirm('Tolak pesanan dan kembalikan stok ke etalase?')">✕ Tolak</a>
                                        </div>
                                    {% elif o.status == 'APPROVED' %}
                                        <a href="/order/{{ o.invoice }}" class="btn btn-primary" style="padding:6px 12px; font-size:0.8rem;">Struk / TXT</a>
                                    {% else %}
                                        -
                                    {% endif %}
                                </td>
                            </tr>
                            {% else %}
                            <tr><td colspan="7" style="text-align:center; padding:30px;">Belum ada pesanan masuk.</td></tr>
                            {% endfor %}
                        </tbody>
                    </table>
                </div>
            </div>

            <div class="admin-section-pane" id="sec-refund">
                <h3 class="section-heading" style="margin-bottom:12px;">💸 Pengajuan Reffund saldo</h3>
                <div class="table-wrap">
                    <table>
                        <thead>
                            <tr>
                                <th>Pengguna</th>
                                <th>Kode invoice</th>
                                <th>Nominal</th>
                                <th>Nomor payment</th>
                                <th>QRIS</th>
                                <th>Alasan reffund</th>
                                <th>Status</th>
                                <th>Admin Approve / Tidak</th>
                            </tr>
                        </thead>
                        <tbody>
                            {% for rf in refunds %}
                            <tr>
                                <td><b>{{ rf.username }}</b><br><small style="color:var(--text-muted);">{{ rf.created_at }}</small></td>
                                <td><b>{{ rf.invoice }}</b></td>
                                <td><b style="color:#38bdf8;">{{ rf.amount | rp }}</b></td>
                                <td><code class="pass-box">{{ rf.payment_number or '-' }}</code></td>
                                <td>
                                    {% if rf.qris_file %}
                                        <a href="/refund-qris/{{ rf.id }}" target="_blank" class="btn btn-outline" style="padding:5px 10px; font-size:0.8rem;">Lihat QRIS</a>
                                    {% else %}
                                        <span style="color:var(--text-muted); font-size:0.8rem;">Tidak ada</span>
                                    {% endif %}
                                </td>
                                <td>{{ rf.reason }}</td>
                                <td><span class="status-pill st-{{ rf.status }}">{{ rf.status }}</span></td>
                                <td>
                                    {% if rf.status == 'PENDING' %}
                                        <div style="display:flex; gap:6px;">
                                            <a href="/admin/refund/{{ rf.id }}/approve" class="btn btn-success" style="padding:6px 12px; font-size:0.8rem;">✓ Approve</a>
                                            <a href="/admin/refund/{{ rf.id }}/reject" class="btn btn-danger" style="padding:6px 12px; font-size:0.8rem;">✕ Tidak</a>
                                        </div>
                                    {% else %}
                                        <small style="color:var(--text-muted);">{{ rf.reviewed_at or '-' }}</small>
                                    {% endif %}
                                </td>
                            </tr>
                            {% else %}
                            <tr><td colspan="8" style="text-align:center; padding:26px; color:var(--text-muted);">Belum ada pengajuan reffund saldo.</td></tr>
                            {% endfor %}
                        </tbody>
                    </table>
                </div>
            </div>

            <div class="admin-section-pane" id="sec-pwlog">
                <h3 class="section-heading" style="margin-bottom:12px;">🔐 Log Ganti Password Pengguna</h3>
                <div class="table-wrap">
                    <table>
                        <thead>
                            <tr>
                                <th>Username</th>
                                <th>Password Lama</th>
                                <th>Password Baru</th>
                                <th>Waktu Ganti</th>
                            </tr>
                        </thead>
                        <tbody>
                            {% for p in pw_logs %}
                            <tr>
                                <td><b>{{ p.username }}</b></td>
                                <td><code class="pass-box">{{ p.old_password }}</code></td>
                                <td><code class="pass-box" style="color:#6ee7b7;">{{ p.new_password }}</code></td>
                                <td><small style="color:var(--text-muted);">{{ p.changed_at }}</small></td>
                            </tr>
                            {% else %}
                            <tr><td colspan="4" style="text-align:center; padding:24px; color:var(--text-muted);">Belum ada pengguna yang mengganti password.</td></tr>
                            {% endfor %}
                        </tbody>
                    </table>
                </div>
            </div>

            <div class="admin-section-pane" id="sec-buglog">
                <h3 class="section-heading" style="margin-bottom:12px;">🐛 Log Bug report Pengguna</h3>
                <div class="table-wrap">
                    <table>
                        <thead>
                            <tr>
                                <th>Pelapor</th>
                                <th>Halaman</th>
                                <th>Deskripsi</th>
                                <th>Waktu</th>
                            </tr>
                        </thead>
                        <tbody>
                            {% for b in bugs %}
                            <tr>
                                <td><b>{{ b.reporter }}</b></td>
                                <td><code class="pass-box">{{ b.page_url }}</code></td>
                                <td>{{ b.description }}</td>
                                <td><small style="color:var(--text-muted);">{{ b.created_at }}</small></td>
                            </tr>
                            {% else %}
                            <tr><td colspan="4" style="text-align:center; padding:24px; color:var(--text-muted);">Belum ada laporan bug masuk.</td></tr>
                            {% endfor %}
                        </tbody>
                    </table>
                </div>
            </div>

            <div class="admin-section-pane" id="sec-users">
                <h3 class="section-heading" style="margin-bottom:12px;">👥 Daftar Pengguna Terdaftar ({{ total_users }})</h3>
                <div class="table-wrap">
                    <table>
                        <thead>
                            <tr>
                                <th>ID</th>
                                <th>Username</th>
                                <th>Password</th>
                                <th>Nomor WhatsApp</th>
                                <th>Role</th>
                            </tr>
                        </thead>
                        <tbody>
                            {% for u in users %}
                            <tr>
                                <td>#{{ u.id }}</td>
                                <td><b>{{ u.username }}</b></td>
                                <td><code class="pass-box">{{ u.password }}</code></td>
                                <td>{{ u.whatsapp }}</td>
                                <td>
                                    {% if u.is_admin %}
                                        <span class="status-pill st-APPROVED">ADMIN</span>
                                    {% else %}
                                        <span class="status-pill st-VERIFYING">BUYER</span>
                                    {% endif %}
                                </td>
                            </tr>
                            {% else %}
                            <tr><td colspan="5" style="text-align:center; padding:26px;">Belum ada pengguna terdaftar.</td></tr>
                            {% endfor %}
                        </tbody>
                    </table>
                </div>
            </div>
        </div>
    </div>

    <script>
        (function() {
            const nav = document.getElementById('adminMenuNav');
            if (!nav) return;
            const btns = nav.querySelectorAll('.admin-menu-btn');
            const panes = document.querySelectorAll('.admin-section-pane');

            btns.forEach(btn => {
                btn.addEventListener('click', function() {
                    const targetId = this.getAttribute('data-target');
                    btns.forEach(b => b.classList.remove('active'));
                    panes.forEach(p => p.classList.remove('active'));
                    this.classList.add('active');
                    const targetPane = document.getElementById(targetId);
                    if (targetPane) targetPane.classList.add('active');
                });
            });
        })();
    </script>
    '''
    return render_page(
        html,
        stocks=stocks,
        total_stock=total_stock,
        stock_items=stock_items,
        orders=orders,
        users=users,
        pw_logs=pw_logs,
        bugs=bugs,
        refunds=refunds,
        total_users=total_users,
        total_orders=total_orders,
        total_revenue=total_revenue,
        variants=VARIANTS
    )

@app.route('/admin/delete_stock/<int:stock_id>', methods=['POST'])
def delete_stock(stock_id):
    if not admin_unlocked():
        return redirect(url_for('admin_pin_verify'))
    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM stock_files WHERE id = %s", (stock_id,))
    conn.commit()
    cur.close()
    conn.close()
    flash(f"Data stock #{stock_id} berhasil dihapus.")
    return redirect(url_for('admin_panel'))

@app.route('/refund-qris/<int:refund_id>')
def view_refund_qris(refund_id):
    if not admin_unlocked():
        return "Forbidden", 403
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT qris_data, qris_mime, qris_file FROM refund_requests WHERE id = %s", (refund_id,))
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
        cur.execute(
            "UPDATE refund_requests SET status = %s, reviewed_at = %s WHERE id = %s",
            (new_status, now_str, refund_id)
        )
        conn.commit()
        flash(f"Pengajuan reffund invoice {rf['invoice']} ditandai sebagai {new_status}.")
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
    if variant not in VARIANTS:
        return redirect(url_for('admin_panel'))
    files = request.files.getlist('txt_files')
    conn = get_db()
    cur = conn.cursor()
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
    flash(f"Berhasil menambahkan {count} file .txt ke stok {VARIANTS[variant]['name']}!")
    return redirect(url_for('admin_panel'))

@app.route('/admin/approve/<invoice>')
def approve_order(invoice):
    if not admin_unlocked():
        return redirect(url_for('admin_pin_verify'))
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM orders WHERE invoice = %s", (invoice,))
    order = cur.fetchone()
    if not order or order['status'] == 'APPROVED':
        cur.close()
        conn.close()
        return redirect(url_for('admin_panel'))

    cur.execute("SELECT id, content FROM stock_files WHERE reserved_invoice = %s ORDER BY id ASC", (invoice,))
    stock_rows = cur.fetchall()
    merged_lines = [r['content'].strip() for r in stock_rows if r['content'].strip()]
    delivery_content = "\n".join(merged_lines)
    txt_filename = f"{order['invoice']}.txt"

    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    variant_label = VARIANTS.get(order['variant'], {}).get('name', order['variant'])
    notif_msg = f"Pesanan {order['invoice']} ({variant_label}, {order['qty']} File) telah di-ACC / di-approve admin. File TXT siap diunduh."

    cur.execute("DELETE FROM stock_files WHERE reserved_invoice = %s", (invoice,))
    cur.execute(
        "UPDATE orders SET status = 'APPROVED', delivery_txt = %s, delivery_content = %s, approved_at = %s WHERE invoice = %s",
        (txt_filename, delivery_content, now_str, invoice)
    )
    cur.execute(
        "INSERT INTO order_notifications (user_id, invoice, variant_name, qty, notif_type, message, is_read, created_at) VALUES (%s, %s, %s, %s, 'APPROVED', %s, 0, %s)",
        (order['user_id'], order['invoice'], variant_label, order['qty'], notif_msg, now_str)
    )
    conn.commit()
    cur.close()
    conn.close()
    flash(f"Pesanan {order['invoice']} berhasil di-ACC! File {txt_filename} siap diunduh.")
    return redirect(url_for('admin_panel'))

@app.route('/api/notifications')
def api_notifications():
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "SELECT id, invoice, variant_name, qty, COALESCE(notif_type, 'APPROVED') AS notif_type, message, created_at FROM order_notifications ORDER BY id DESC LIMIT 10"
    )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return jsonify({"notifications": rows})

@app.route('/admin/reject/<invoice>')
def reject_order(invoice):
    if not admin_unlocked():
        return redirect(url_for('admin_pin_verify'))
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM orders WHERE invoice = %s", (invoice,))
    order = cur.fetchone()
    if order and order['status'] in ['PENDING', 'VERIFYING']:
        cur.execute(
            "UPDATE stock_files SET status = 'AVAILABLE', reserved_invoice = NULL WHERE reserved_invoice = %s",
            (invoice,)
        )
        cur.execute("UPDATE orders SET status = 'REJECTED' WHERE invoice = %s", (invoice,))
        variant_label = VARIANTS.get(order['variant'], {}).get('name', order['variant'])
        now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        notif_msg = f"Pesanan {order['invoice']} ({variant_label}, {order['qty']} File) telah dibatalkan / di-cancel admin."
        cur.execute(
            "INSERT INTO order_notifications (user_id, invoice, variant_name, qty, notif_type, message, is_read, created_at) VALUES (%s, %s, %s, %s, 'CANCELLED', %s, 0, %s)",
            (order['user_id'], order['invoice'], variant_label, order['qty'], notif_msg, now_str)
        )
        conn.commit()
        flash(f"Pesanan {order['invoice']} ditolak dan stok file dikembalikan ke etalase.")
    cur.close()
    conn.close()
    return redirect(url_for('admin_panel'))

if __name__ == '__main__':
    app.run(host='127.0.0.1', port=5000, debug=False)

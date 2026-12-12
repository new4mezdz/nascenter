"""NAS 管理端入口：创建应用、注册蓝图、建表，按配置启动 ngrok。"""
import logging
import os
import sqlite3
import subprocess
import time
from datetime import timedelta

import requests
from flask import Flask, jsonify, g, send_from_directory
from flask_cors import CORS

import config

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s [%(name)s] %(message)s',
    datefmt='%H:%M:%S',
)
logger = logging.getLogger(__name__)

ngrok_url_global = None

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONTEND_DIR = os.path.join(BASE_DIR, 'frontend')
AVATAR_DIR = os.path.join(FRONTEND_DIR, 'avatars')
os.makedirs(AVATAR_DIR, exist_ok=True)

app = Flask(__name__,
            static_folder=FRONTEND_DIR,
            static_url_path='')

CORS(app,
     supports_credentials=True,
     origins=config.CORS_ORIGINS,
     allow_headers=['Content-Type', 'Authorization'],
     methods=['GET', 'POST', 'PUT', 'DELETE', 'OPTIONS'])

app.secret_key = config.SECRET_KEY

app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_SECURE'] = False
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=7)
app.config['SESSION_COOKIE_PATH'] = '/'
app.config['SESSION_COOKIE_DOMAIN'] = None
app.config['SESSION_COOKIE_NAME'] = 'nas_session'

app.config['BASE_DIR'] = BASE_DIR
app.config['FRONTEND_DIR'] = FRONTEND_DIR
app.config['AVATAR_DIR'] = AVATAR_DIR


@app.teardown_appcontext
def close_connection(exception):
    db = getattr(g, '_database', None)
    if db is not None:
        db.close()


from auth_routes import auth_bp
from user_routes import user_bp
from node_routes import node_bp
from file_routes import file_bp
from encryption_routes import encryption_bp
from ec_routes import ec_bp, init_ec_tables
from proxy_routes import proxy_bp
from admin_routes import admin_bp
from cross_pool_routes import cross_pool_bp, init_cross_pool_tables

app.register_blueprint(auth_bp)
app.register_blueprint(user_bp)
app.register_blueprint(node_bp)
app.register_blueprint(file_bp)
app.register_blueprint(encryption_bp)
app.register_blueprint(ec_bp)
app.register_blueprint(proxy_bp)
app.register_blueprint(admin_bp)
app.register_blueprint(cross_pool_bp)


@app.errorhandler(404)
def not_found(error):
    return jsonify({"error": "资源不存在"}), 404


@app.errorhandler(500)
def internal_error(error):
    return jsonify({"error": "服务器内部错误"}), 500


def init_db():
    conn = sqlite3.connect(config.DATABASE_PATH)
    cursor = conn.cursor()

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL,
            file_permission TEXT DEFAULT 'readonly',
            email TEXT,
            node_access TEXT DEFAULT '{"type":"all","allowed_groups":[],"allowed_nodes":[],"denied_nodes":[]}',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            last_login TIMESTAMP,
            status TEXT DEFAULT 'active'
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS node_groups (
            group_id TEXT PRIMARY KEY,
            group_name TEXT NOT NULL,
            description TEXT,
            node_ids TEXT NOT NULL,
            color TEXT DEFAULT '#3b82f6',
            icon TEXT DEFAULT 'folder',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS node_policies (
            node_id TEXT PRIMARY KEY,
            policy TEXT NOT NULL DEFAULT 'all_users'
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS access_requests (
            request_id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            username TEXT NOT NULL,
            node_id TEXT NOT NULL,
            node_name TEXT NOT NULL,
            permission TEXT NOT NULL,
            status TEXT DEFAULT 'pending',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            approved_at TIMESTAMP,
            rejected_at TIMESTAMP,
            reject_reason TEXT,
            FOREIGN KEY (user_id) REFERENCES users(id)
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS disks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            node_id TEXT,
            mount TEXT,
            status TEXT,
            capacity_gb REAL,
            is_encrypted INTEGER DEFAULT 0,
            is_locked INTEGER DEFAULT 0
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS nodes (
            node_id TEXT PRIMARY KEY,
            ip TEXT NOT NULL,
            port INTEGER NOT NULL,
            status TEXT DEFAULT 'offline',
            last_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    cursor.execute('''
        INSERT OR IGNORE INTO users (username, password_hash, role, email)
        VALUES ('admin', ?, 'admin', 'admin@nas.local')
    ''', (config.DEFAULT_ADMIN_PASSWORD,))

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS node_group_members (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            group_id TEXT NOT NULL,
            node_id TEXT NOT NULL,
            FOREIGN KEY (group_id) REFERENCES node_groups(group_id),
            UNIQUE(group_id, node_id)
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS whitelist_users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL UNIQUE,
            added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(id)
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS node_disks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            node_id TEXT NOT NULL,
            mount TEXT NOT NULL,
            capacity_gb REAL,
            status TEXT DEFAULT 'online',
            is_encrypted INTEGER DEFAULT 0,
            is_locked INTEGER DEFAULT 0,
            UNIQUE(node_id, mount)
        )
    ''')

    # 旧库的 users 表没有 avatar 列
    cursor.execute("PRAGMA table_info(users)")
    columns = [col[1] for col in cursor.fetchall()]
    if 'avatar' not in columns:
        cursor.execute('ALTER TABLE users ADD COLUMN avatar TEXT DEFAULT ""')

    conn.commit()
    conn.close()


def _cleanup_old_ngrok():
    """结束上次遗留的 ngrok 进程。"""
    try:
        if os.name == 'nt':
            subprocess.run(['taskkill', '/F', '/IM', os.path.basename(config.NGROK_PATH)],
                           check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            subprocess.run(['killall', 'ngrok'],
                           check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def start_ngrok(silent=False):
    """启动 ngrok 并从它的本地接口读出 https 公网地址，返回 (url, 进程)。"""
    global ngrok_url_global

    if not os.path.exists(config.NGROK_PATH):
        if not silent:
            logger.error('未找到 ngrok: %s', config.NGROK_PATH)
        return None, None

    _cleanup_old_ngrok()

    proc = subprocess.Popen(
        [config.NGROK_PATH, 'http', str(config.PORT)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding='utf-8', errors='replace'
    )

    url = None
    for _ in range(15):
        time.sleep(1)
        if proc.poll() is not None:
            break
        try:
            r = requests.get(f'{config.NGROK_API_URL}/api/tunnels', timeout=2)
            r.raise_for_status()
            for t in r.json().get('tunnels', []):
                if t.get('proto') == 'https' and t.get('public_url'):
                    url = t['public_url']
                    break
            if url:
                break
        except:
            continue

    ngrok_url_global = url
    return url, proc


@app.route('/api/ngrok-url', methods=['GET'])
def get_ngrok_url():
    return jsonify({"url": ngrok_url_global})


@app.route('/images/<path:filename>')
def serve_custom_images(filename):
    image_folder = os.path.join(app.config['FRONTEND_DIR'], 'images')
    return send_from_directory(image_folder, filename)


if __name__ == '__main__':
    init_db()
    with app.app_context():
        init_ec_tables()
        init_cross_pool_tables()

    # 开启自动重载时会有父子两个进程，只在真正提供服务的子进程里启动 ngrok
    if not config.DEBUG or os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        public_url = None
        if config.NGROK_ENABLED:
            public_url, _ = start_ngrok(silent=True)
        logger.info('内网地址: http://127.0.0.1:%s', config.PORT)
        if public_url:
            logger.info('公网地址: %s', public_url)

    app.run(host=config.HOST, port=config.PORT, debug=config.DEBUG, use_reloader=config.DEBUG)

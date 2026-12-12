"""管理端配置。

所有可调整的配置都从这里读：先取下面的默认值，再用同目录 config.ini 里的同名项覆盖，
config.ini 的写法见 config.example.ini。

通信密钥可以在后台页面修改（见 save_shared_secret），所以其它模块用
config.NAS_SHARED_SECRET 读取，不要写成 from config import NAS_SHARED_SECRET，
否则改完密钥后那些模块拿到的还是旧值。
"""
import configparser
import os
import re

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
INI_PATH = os.path.join(BACKEND_DIR, 'config.ini')

_ini = configparser.ConfigParser(interpolation=None)
_ini.read(INI_PATH, encoding='utf-8')


def _get(section, key, default):
    """取 config.ini 中的一项，没写就用默认值，类型跟默认值一致。"""
    if not _ini.has_option(section, key):
        return default
    if isinstance(default, bool):
        return _ini.getboolean(section, key)
    if isinstance(default, int):
        return _ini.getint(section, key)
    return _ini.get(section, key).strip()


def _resolve(path):
    """相对路径按 backend 目录解析，和从哪个目录启动无关。"""
    return path if os.path.isabs(path) else os.path.join(BACKEND_DIR, path)


HOST = _get('server', 'host', '0.0.0.0')
PORT = _get('server', 'port', 8080)
DEBUG = _get('server', 'debug', True)
CORS_ORIGINS = [
    origin.strip() for origin in _get(
        'server', 'cors_origins',
        'http://127.0.0.1:8080, http://localhost:8080, http://127.0.0.1:5000, http://localhost:5000'
    ).split(',') if origin.strip()
]

SECRET_KEY = _get('security', 'secret_key', 'your-secret-key-change-this-in-production')
# 签发跳转到节点的访问令牌，节点用同一个密钥校验
ACCESS_TOKEN_SECRET = _get('security', 'access_token_secret', 'your-access-token-secret-key')
# 和节点互相调用时放在 X-NAS-Secret 头里
NAS_SHARED_SECRET = _get('security', 'shared_secret', 'your-shared-secret-key')

DATABASE_PATH = _resolve(_get('storage', 'database', 'nas_center.db'))

NGROK_ENABLED = _get('ngrok', 'enabled', True)
NGROK_PATH = _resolve(_get('ngrok', 'path', 'ngrok.exe'))
NGROK_API_URL = _get('ngrok', 'api_url', 'http://127.0.0.1:4040')

# 节点记录里没有端口时使用
DEFAULT_NODE_PORT = _get('node', 'default_port', 5000)

# 只在首次建库时用来创建 admin 账号
DEFAULT_ADMIN_PASSWORD = _get('admin', 'default_password', '123')


def _set_ini_value(section, key, value):
    """改写 config.ini 中的一项，文件里的其它内容和注释保持不动。"""
    lines = []
    if os.path.exists(INI_PATH):
        with open(INI_PATH, encoding='utf-8') as f:
            lines = f.read().splitlines()

    current = None
    insert_at = None
    for i, line in enumerate(lines):
        text = line.strip()
        if text.startswith('[') and text.endswith(']'):
            current = text[1:-1].strip()
            if current == section:
                insert_at = i + 1
            continue
        if current != section or not text or text.startswith((';', '#')):
            continue
        insert_at = i + 1
        name = re.split(r'[=:]', text, 1)[0].strip()
        if name.lower() == key.lower():
            lines[i] = f'{key} = {value}'
            break
    else:
        if insert_at is None:
            if lines and lines[-1].strip():
                lines.append('')
            lines += [f'[{section}]', f'{key} = {value}']
        else:
            lines.insert(insert_at, f'{key} = {value}')

    with open(INI_PATH, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')


def save_shared_secret(secret):
    """保存新的通信密钥，写入 config.ini 后立即生效。"""
    global NAS_SHARED_SECRET
    if '\n' in secret or '\r' in secret:
        raise ValueError('密钥不能包含换行')
    _set_ini_value('security', 'shared_secret', secret)
    NAS_SHARED_SECRET = secret

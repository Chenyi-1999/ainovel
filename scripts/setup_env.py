"""Create private runtime config; never commit generated credentials."""
import argparse
import hashlib
import os
import sys
import pathlib
import secrets

parser = argparse.ArgumentParser()
parser.add_argument('--key-file', help='Private API key file for environment configuration')
parser.add_argument('--web-provider', action='store_true', help='Enable the private loopback Compose overlay, initially without an API key')
parser.add_argument('--password-stdin', action='store_true', help='Read an application password from stdin. Do not create a login file.')
parser.add_argument('--base-url', default='https://ark.cn-beijing.volces.com/api/v3')
parser.add_argument('--public-url', default='http://localhost:18110', help='Public URL saved with the local login details')
parser.add_argument('--model', default='', help='Enabled Model ID or Endpoint ID for this account')
parser.add_argument('--transport', choices=['http', 'claude_cli'], default='http')
args = parser.parse_args()
root = pathlib.Path(__file__).resolve().parent.parent
target = root / '.env'
if target.exists():
    raise SystemExit('Existing .env preserved. Edit it explicitly for updates.')
if args.web_provider and (args.key_file or args.transport != 'http'):
    parser.error('--web-provider starts the private HTTP provider setup without a key file')
if not args.web_provider and (not args.key_file or not args.model):
    parser.error('Supply --web-provider or both --key-file and --model')
os.umask(0o077)
key = pathlib.Path(args.key_file).read_text().strip() if args.key_file else ''
password = sys.stdin.readline().rstrip('\n\r') if args.password_stdin else secrets.token_urlsafe(18)
if not 16 <= len(password) <= 1024:
    raise SystemExit('Supply an application password of 16 to 1024 characters.')
db_password = secrets.token_hex(24)
salt = secrets.token_hex(16)
digest = hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), 600_000).hex()
password_hash = f'pbkdf2_sha256$600000${salt}${digest}'
content = '\n'.join([
    'APP_PORT=18110', 'APP_BIND=127.0.0.1' if args.web_provider else 'APP_BIND=0.0.0.0', f'DB_PASSWORD={db_password}',
    f'DATABASE_URL=postgresql+psycopg://ainovel:{db_password}@db:5432/ainovel',
    'REDIS_URL=redis://redis:6379/0', f"ADMIN_PASSWORD_HASH='{password_hash}'",
    f'SESSION_SECRET={secrets.token_hex(32)}', 'COOKIE_SECURE=false',
    f'LLM_BASE_URL={args.base_url}', f'LLM_API_KEY={key}', f'LLM_MODEL={args.model}',
    f'LLM_TRANSPORT={args.transport}', 'NO_PROXY=localhost,127.0.0.1,db,redis', ''])
if args.web_provider:
    content += "LLM_PROVIDER_FILE=/private-provider/provider.json\nLLM_PROVIDER_TRUST_PROXY=true\n"
with target.open("x", encoding="utf-8") as stream:
    stream.write(content)
if args.password_stdin:
    print('Runtime config created. No login file was written.')
    raise SystemExit(0)
private = root / '.secrets'
private.mkdir(exist_ok=True)
(private / 'login.txt').write_text('纸间登录密码：' + password + '\n访问地址：' + args.public_url.rstrip('/') + '\n',encoding='utf-8')
print('Runtime configuration created. Login information is in .secrets/login.txt')

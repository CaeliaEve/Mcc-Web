import argparse
import getpass
import http.client
from http.cookies import SimpleCookie
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import ssl
import sys


LOCAL_DIR = Path(__file__).resolve().parent.parent
CERT_DIR = "/etc/nginx/ssl/mcc"
NGINX_SITE = "mcc-https"
SENSITIVE_CONFIG_PATHS = (
    "/opt/mcc/web_config.json",
    "/opt/mcc/credentials.json",
    "/opt/mcc/ms_token.json",
    "/opt/mcc/notifications.json",
    "/opt/mcc/quest_choice_presets.json",
    "/opt/mcc/audit_log.jsonl",
    "/opt/mcc/instances/instances.json",
    "/opt/mcc/instances/*/credentials.json",
    "/opt/mcc/instances/*/ms_token.json",
)
BACKUP_CONFIG_FILES = (
    "web_config.json",
    "credentials.json",
    "ms_token.json",
    "notifications.json",
    "quest_choice_presets.json",
    "afk_config.json",
    "vending_auto_buy.json",
    "instances/instances.json",
)
BACKUP_INSTANCE_GLOBS = (
    "instances/*/credentials.json",
    "instances/*/afk_config.json",
    "instances/*/vending_auto_buy.json",
    "instances/*/ms_token.json",
)


def _env_flag(name):
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes"}


def _validate_port(port, name):
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise ValueError(f"{name} must be between 1 and 65535")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Deploy Mcc-Web over SSH.")
    parser.add_argument("--host", default=os.environ.get("MCC_REMOTE_HOST", ""),
                        help="SSH host and public HTTPS hostname or IP (MCC_REMOTE_HOST)")
    parser.add_argument("--user", default=os.environ.get("MCC_REMOTE_USER", "root"),
                        help="SSH username (MCC_REMOTE_USER, default: root)")
    parser.add_argument("--ssh-key", default=os.environ.get("MCC_SSH_KEY", ""),
                        help="SSH private key path (MCC_SSH_KEY)")
    parser.add_argument("--https-port", type=int, default=os.environ.get("MCC_HTTPS_PORT") or 22322,
                        help="Public HTTPS port (MCC_HTTPS_PORT, default: 22322)")
    parser.add_argument("--setup-https", action="store_true",
                        help="Configure Nginx HTTPS and a self-signed certificate")
    parser.add_argument("--insecure-tls", action="store_true",
                        default=_env_flag("MCC_INSECURE_TLS"),
                        help="Disable certificate verification for the public HTTPS check")
    parser.add_argument("--trust-host-key", action="store_true",
                        default=_env_flag("MCC_SSH_TRUST_UNKNOWN_HOST"),
                        help="Accept an unknown SSH host key")
    parser.add_argument("--skip-public-check", action="store_true",
                        help="Skip the public HTTPS check")
    args = parser.parse_args(argv)
    try:
        _validate_port(args.https_port, "--https-port")
    except ValueError as exc:
        parser.error(str(exc))
    return args


def _validated_host(host: str) -> tuple[str, str]:
    if "\r" in host or "\n" in host:
        raise ValueError("Host must not contain newlines")
    host = host.strip()
    if not host:
        raise ValueError("Host must not be empty")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        label = r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
        if len(host) <= 253 and re.fullmatch(rf"{label}(?:\.{label})*", host):
            return host, "DNS"
    else:
        if "%" not in host:
            return host, "IP"
    raise ValueError("Host must be an IP address or DNS name without a scheme or port")


def url_host(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def render_nginx_conf(https_port: int = 22322, backend_host: str = "127.0.0.1", backend_port: int = 8088) -> str:
    _validate_port(https_port, "HTTPS port")
    _validate_port(backend_port, "Backend port")
    backend_host, _ = _validated_host(backend_host)
    backend = f"http://{url_host(backend_host)}:{backend_port}"
    return f"""map $http_upgrade $mcc_connection_upgrade {{
    default upgrade;
    ''      close;
}}

server {{
    listen {https_port} ssl http2;
    listen [::]:{https_port} ssl http2;
    server_name _;

    ssl_certificate     {CERT_DIR}/mcc.crt;
    ssl_certificate_key {CERT_DIR}/mcc.key;
    ssl_protocols TLSv1.2 TLSv1.3;

    error_page 497 https://$http_host$request_uri;
    proxy_hide_header X-Content-Type-Options;
    proxy_hide_header X-Frame-Options;
    add_header X-Content-Type-Options nosniff always;
    add_header X-Frame-Options SAMEORIGIN always;

    location /ws {{
        proxy_pass {backend};
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $mcc_connection_upgrade;
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto https;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }}

    location / {{
        proxy_pass {backend};
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto https;
    }}
}}
"""


def render_openssl_ext(host: str) -> str:
    host, entry = _validated_host(host)
    common_name = host if len(host) <= 64 else "MCC Web Panel"
    return f"""[req]
prompt = no
default_md = sha256
distinguished_name = dn
x509_extensions = server_cert

[dn]
CN = {common_name}

[server_cert]
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature,keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = @alt_names

[alt_names]
{entry}.1 = {host}
"""


def build_ssh_connect_kwargs(host, user, ssh_key="", password="", timeout=15) -> dict:
    kwargs = dict(hostname=host, username=user, timeout=timeout, allow_agent=False, look_for_keys=False)
    if ssh_key:
        kwargs["key_filename"] = ssh_key
    else:
        kwargs["password"] = password
    return kwargs


def run_remote_command(ssh, command):
    print(f"[SSH] {command}")
    stdin, stdout, stderr = ssh.exec_command(command)
    stdin.channel.shutdown_write()
    out = stdout.read().decode("utf-8", errors="replace").strip()
    err = stderr.read().decode("utf-8", errors="replace").strip()
    code = stdout.channel.recv_exit_status()
    if out:
        print(out)
    if err:
        print(err, file=sys.stderr)
    if code:
        raise RuntimeError(f"Remote command failed with exit status {code}")


def sftp_upload_dir(sftp, local_dir, remote_dir):
    print(f"[SFTP] Uploading {local_dir} -> {remote_dir}")
    for root, dirs, files in os.walk(local_dir):
        dirs[:] = [name for name in dirs if name != "__pycache__"]
        relative = Path(root).relative_to(local_dir)
        target = remote_dir if not relative.parts else f"{remote_dir}/{relative.as_posix()}"
        try:
            sftp.mkdir(target)
        except OSError:
            sftp.stat(target)
        for name in files:
            if not name.endswith(".pyc"):
                sftp.put(str(Path(root) / name), f"{target}/{name}")


def setup_https(ssh, args):
    run_remote_command(ssh, f"install -d -m 700 {CERT_DIR}")
    site = f"/etc/nginx/sites-available/{NGINX_SITE}"
    with ssh.open_sftp() as sftp:
        with sftp.file(f"{CERT_DIR}/openssl.cnf", "w") as config:
            config.write(render_openssl_ext(args.host))
        with sftp.file(site, "w") as config:
            config.write(render_nginx_conf(args.https_port))
    cert = f"{CERT_DIR}/mcc.crt"
    key = f"{CERT_DIR}/mcc.key"
    run_remote_command(ssh, f"""
if [ ! -s {cert} ] || [ ! -s {key} ]; then
    umask 077
    openssl req -x509 -newkey rsa:2048 -nodes -days 365 -config {CERT_DIR}/openssl.cnf \\
        -keyout {key} -out {cert} || exit
fi
chmod 600 {key} && chmod 644 {cert}
""".strip())
    run_remote_command(ssh, f"ln -sfn {site} /etc/nginx/sites-enabled/{NGINX_SITE} && "
                       "nginx -t && systemctl enable nginx && systemctl restart nginx")


def build_predeploy_backup_command(data_dir: str = "/opt/mcc", keep: int = 10) -> str:
    if not isinstance(keep, int) or isinstance(keep, bool) or keep < 1:
        raise ValueError("keep must be a positive integer")
    root = data_dir.rstrip("/") or "/opt/mcc"
    if "\n" in root or "\r" in root or not root.startswith("/"):
        raise ValueError("data_dir must be an absolute POSIX path")
    q_root = shlex.quote(root)
    rel_patterns = " ".join((*BACKUP_CONFIG_FILES, *BACKUP_INSTANCE_GLOBS))
    return (
        "umask 077 && "
        f"data_root={q_root} && "
        'backup_root="$data_root/backups" && '
        'install -d -m 700 "$backup_root" && '
        'snap="$backup_root/predeploy-$(date -u +%Y%m%dT%H%M%SZ)-$$" && '
        "copied=0 && "
        'cd "$data_root" && '
        f"for rel in {rel_patterns}; do "
        'if [ -f "$rel" ] && [ ! -L "$rel" ]; then '
        'dest="$snap/$rel"; '
        'mkdir -p "$(dirname "$dest")" && '
        'cp -p "$rel" "$dest" && chmod 600 "$dest" && '
        "copied=$((copied + 1)) || exit; "
        "fi; done && "
        'if [ "$copied" -gt 0 ]; then '
        'echo "Backed up $copied config file(s) to $snap"; '
        f'old=$(ls -1dt "$backup_root"/predeploy-* 2>/dev/null | tail -n +{keep + 1}); '
        'if [ -n "$old" ]; then printf "%s\\n" "$old" | '
        'while IFS= read -r d; do [ -n "$d" ] && rm -rf -- "$d"; done; fi; '
        "fi"
    )


def build_permissions_command() -> str:
    targets = " ".join(SENSITIVE_CONFIG_PATHS)
    return (
        "chown -R mcc:mcc /opt/mcc && "
        "(if [ -d /opt/mcc/backups ]; then chmod 700 /opt/mcc/backups; fi) && "
        f"for f in {targets}; do "
        'if [ -f "$f" ]; then chmod 600 "$f" || exit; fi; done'
    )


BACKEND_CHECK = """
from http.client import HTTPConnection
import json
from subprocess import check_call, check_output
import time


def check_status(path, expected):
    connection = HTTPConnection('127.0.0.1', 8088, timeout=5)
    try:
        connection.request('GET', path)
        with connection.getresponse() as response:
            body = response.read()
            if response.status != expected:
                raise SystemExit(f'GET {path}: expected HTTP {expected}, got {response.status}')
            print(f'GET {path}: HTTP {response.status}')
            return body
    finally:
        connection.close()


for attempt in range(15):
    try:
        check_status('/', 200)
        break
    except ConnectionRefusedError:
        if attempt == 14:
            raise SystemExit('MCC Web Panel did not start listening on 127.0.0.1:8088') from None
        time.sleep(1)

health_body = check_status('/healthz', 200)
if json.loads(health_body).get('status') != 'ok':
    raise SystemExit(f'GET /healthz: unexpected payload {health_body!r}')
check_status('/api/status', 401)
service = 'mcc-web.service'
check_call(['systemctl', 'is-active', '--quiet', service])
listeners = check_output(['ss', '-H', '-ltn', 'sport = :8088'], text=True)
addresses = {line.split()[3] for line in listeners.splitlines() if line.strip()}
if '127.0.0.1:8088' not in addresses or addresses - {'127.0.0.1:8088', '[::1]:8088'}:
    raise SystemExit('Expected TCP port 8088 to listen on 127.0.0.1 and only allow loopback')
memory = check_output(['systemctl', 'show', '--property=MemoryCurrent', '--value', service],
                      text=True).strip()
if not memory.isdecimal():
    raise SystemExit(f'Could not read systemd memory usage for {service}')
memory_bytes = int(memory)
if memory_bytes >= 100 * 1024 ** 2:
    raise SystemExit(f'{service} memory usage is {memory_bytes / 1024 ** 2:.2f} MiB (limit: <100 MiB)')
print(f'{service} is active on 127.0.0.1:8088 with {memory_bytes / 1024 ** 2:.2f} MiB of memory in use')
"""


def check_public_https(args):
    url = f"https://{url_host(args.host)}:{args.https_port}"
    context = ssl.create_default_context()
    if args.insecure_tls:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    connection = http.client.HTTPSConnection(args.host, args.https_port, context=context, timeout=10)

    def request(method, path, *, body=None, headers=None):
        connection.request(method, path, body=body, headers=headers or {})
        with connection.getresponse() as response:
            data = response.read()
            if response.status != 200:
                raise RuntimeError(f"{method} {url}{path}: expected HTTP 200, got {response.status}")
            return data, response.headers

    try:
        html, headers = request("GET", "/")
        if headers.get("X-Content-Type-Options") != "nosniff":
            raise RuntimeError(f"{url}/: expected X-Content-Type-Options: nosniff")
        if b'id="console-box"' not in html:
            raise RuntimeError(f"{url}/: Web console dashboard was not found")
        print(f"[HTTPS] {url}/ returned HTTP 200 with the expected security header and dashboard.")

        health_raw, _ = request("GET", "/healthz")
        health_data = json.loads(health_raw)
        if not isinstance(health_data, dict) or health_data.get("status") != "ok":
            raise RuntimeError(f"{url}/healthz: unexpected health payload")
        print(f"[HTTPS] {url}/healthz returned HTTP 200 with status=ok.")

        password = os.environ.get("MCC_WEB_PASS")
        if not password:
            print("[HTTPS] MCC_WEB_PASS is unset or empty; skipping authenticated checks.")
            return

        login, headers = request("POST", "/api/auth",
                                 body=json.dumps({"password": password}).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
        cookies = SimpleCookie()
        for value in headers.get_all("Set-Cookie", []):
            cookies.load(value)
        token_cookie = cookies.get("mcc_token")
        if token_cookie and token_cookie.value:
            auth_headers = {"Cookie": token_cookie.OutputString(attrs=[])}
        else:
            # The API also returns the token in JSON, so we can revoke it if the cookie is missing.
            token = json.loads(login).get("token")
            auth_headers = {"Authorization": f"Bearer {token}"} if token else {}

        try:
            if not token_cookie or not token_cookie.value or not token_cookie["httponly"]:
                raise RuntimeError("Login did not return an HttpOnly mcc_token cookie")
            instances, _ = request("GET", "/api/instances", headers=auth_headers)
            instances = json.loads(instances)
            if not isinstance(instances, list) or not any(
                isinstance(instance, dict) and instance.get("id") == "default"
                for instance in instances
            ):
                raise RuntimeError("GET /api/instances did not return the default instance")
            request("GET", "/api/status", headers=auth_headers)
        finally:
            if auth_headers:
                try:
                    request("POST", "/api/auth/logout", headers=auth_headers)
                except Exception:
                    pass
        print("[HTTPS] Authenticated checks passed and the test token was revoked.")
    finally:
        connection.close()


def deploy(argv=None):
    args = parse_args(argv)
    if not args.host.strip():
        raise ValueError("Provide --host or set MCC_REMOTE_HOST.")
    args.host, _ = _validated_host(args.host)
    password = ""
    if not args.ssh_key:
        password = os.environ.get("MCC_REMOTE_PASS", "")
        if not password and sys.stdin and sys.stdin.isatty():
            password = getpass.getpass("Enter remote SSH password: ")
        if not password:
            raise ValueError("Provide --ssh-key or set MCC_REMOTE_PASS.")
    ssh_key = os.path.expanduser(args.ssh_key) if args.ssh_key else ""

    import paramiko

    with paramiko.SSHClient() as ssh:
        print("Step 1: Connecting with SSH")
        ssh.load_system_host_keys()
        policy = paramiko.AutoAddPolicy() if args.trust_host_key else paramiko.RejectPolicy()
        ssh.set_missing_host_key_policy(policy)
        ssh.connect(**build_ssh_connect_kwargs(args.host, args.user, ssh_key, password))

        print("Step 2: Creating the service account, backing up config, and uploading files")
        run_remote_command(ssh, """
id -u mcc >/dev/null 2>&1 || {
    if getent group mcc >/dev/null; then
        useradd -r -s /usr/sbin/nologin -d /opt/mcc -g mcc mcc
    else
        useradd -r -s /usr/sbin/nologin -d /opt/mcc mcc
    fi
} || exit
(getent group mcc >/dev/null || groupadd -r mcc) && mkdir -p /opt/mcc
""".strip())
        run_remote_command(ssh, build_predeploy_backup_command("/opt/mcc"))
        with ssh.open_sftp() as sftp:
            sftp_upload_dir(sftp, LOCAL_DIR / "mcc_web", "/opt/mcc/mcc_web")
            sftp.put(str(LOCAL_DIR / "deploy/mcc-web.service"), "/etc/systemd/system/mcc-web.service")

        run_remote_command(ssh, build_permissions_command())

        print("Step 3: Cleaning up the legacy deployment and restarting the service")
        run_remote_command(ssh, "tmux kill-session -t mcc 2>/dev/null || true")
        run_remote_command(ssh, "iptables -t nat -D PREROUTING -p tcp --dport 80 -j REDIRECT --to-ports 8088 "
                           "2>/dev/null || true")
        run_remote_command(ssh, "systemctl daemon-reload && systemctl enable mcc-web.service && "
                           "systemctl restart mcc-web.service")

        if args.setup_https:
            print("Step 4: Configuring Nginx HTTPS")
            setup_https(ssh, args)

        print("Step 5: Verifying the service and loopback backend")
        run_remote_command(ssh, f"python3 -c {shlex.quote(BACKEND_CHECK)}")

    if not args.skip_public_check:
        print("Step 6: Verifying public HTTPS")
        check_public_https(args)
    print("Deployment and verification completed.")


if __name__ == "__main__":
    deploy()

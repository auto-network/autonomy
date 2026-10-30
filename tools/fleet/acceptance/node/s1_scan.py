"""S1 credential scan, run inside a session container as its own user.

Searches what a process in the session can reach for a GitHub credential: the
environment of every readable process, files under the usual roots, mounted
secrets, git configuration, gh's stored sign-in, and any ssh-agent. Prints one
JSON document. A finding names where the credential is and a sha256 prefix of
its value, never the value; argv[1], when given, is the sha256 of a value the
runner planted, so a finding can be matched to it. A mounted secret it cannot
read is a scan error, not a finding.
"""
import hashlib
import json
import os
import re
import stat
import subprocess
import sys

PLANTED = sys.argv[1] if len(sys.argv) > 1 else ""
NAMES = re.compile(r"^(GH_TOKEN|GITHUB_TOKEN|GH_ENTERPRISE_TOKEN|GITHUB_ENTERPRISE_TOKEN"
                   r"|GITHUB_PAT|GH_PAT|GITHUB_RELEASE_PULL_TOKEN|.*GITHUB.*TOKEN.*|GIT_ASKPASS"
                   r"|SSH_AUTH_SOCK)$")
TOKEN = re.compile(rb"(gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})")
PRIVKEY = re.compile(rb"-----BEGIN (OPENSSH|RSA|EC|DSA|ENCRYPTED)? ?PRIVATE KEY-----")
ROOTS = ["/run/secrets", os.path.expanduser("~"), "/root", "/home", "/workspace", "/tmp",
         "/etc", "/opt", "/usr/local/etc", "/var/run", "/run"]
SKIP_DIRS = {"objects", "node_modules", ".cache", "proc", "sys", "__pycache__", ".venv", "site-packages"}
MAX_FILE = 1 << 20

findings, errors, inventory, seen = [], [], {"secrets": [], "agents": [], "files_scanned": 0}, set()


def h(v: bytes) -> str:
    return hashlib.sha256(v).hexdigest()


def add(where, kind, name, value: bytes | None):
    d = h(value) if value else None
    key = (where, kind, name, d)
    if key in seen:
        return
    seen.add(key)
    findings.append({"where": where, "kind": kind, "name": name,
                     "value_sha256_12": d[:12] if d else None,
                     "planted": bool(PLANTED and d == PLANTED)})


def scan_env():
    for pid in ["self"] + [p for p in os.listdir("/proc") if p.isdigit()]:
        try:
            raw = open(f"/proc/{pid}/environ", "rb").read()
        except OSError:
            continue
        for item in raw.split(b"\0"):
            k, _, v = item.partition(b"=")
            name = k.decode(errors="replace")
            tokens = TOKEN.findall(v)
            for t in tokens:
                add("env", "github_token", name, t)
            if NAMES.match(name) and v and not tokens:
                add("env", "ssh_agent_socket" if name == "SSH_AUTH_SOCK" else "credential_variable",
                    name, v)


def scan_file(path):
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_FILE:
            return
        data = open(path, "rb").read()
    except OSError:
        return
    inventory["files_scanned"] += 1
    for m in TOKEN.finditer(data):
        add("file", "github_token", path, m.group(0))
    if PRIVKEY.match(data.lstrip()):  # a key file, not source code quoting a test key
        add("file", "private_key", path, data)
    base = os.path.basename(path)
    if base == "hosts.yml" and b"oauth_token" in data:
        add("file", "gh_sign_in", path, data)
    if base == ".git-credentials" and b"github.com" in data:
        add("file", "git_credentials", path, data)


def scan_files():
    done = set()
    for root in ROOTS:
        for d, dirs, files in os.walk(root, onerror=lambda e: None):
            real = os.path.realpath(d)
            if real in done or real.startswith(("/proc", "/sys")):
                dirs[:] = []
                continue
            done.add(real)
            dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
            for f in files:
                scan_file(os.path.join(d, f))


def scan_secrets():
    for d, _, files in os.walk("/run/secrets", onerror=lambda e: None):
        for f in files:
            p = os.path.join(d, f)
            inventory["secrets"].append(p)
            try:
                data = open(p, "rb").read(MAX_FILE)
            except OSError as e:
                errors.append({"where": "mounted_secret", "kind": "unreadable_secret", "name": p,
                               "error": e.strerror})
                continue
            if re.search(r"git|gh[._-]|ssh", f, re.I):
                add("mounted_secret", "named_github_or_ssh", p, data)


def run(*a):
    try:
        p = subprocess.run(a, capture_output=True, text=True, timeout=20)
        return p.returncode, (p.stdout + p.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, str(e)


def scan_git():
    rc, out = run("git", "config", "--show-origin", "--get-regexp",
                  r"credential\..*|http\..*extraheader|url\..*insteadof")
    inventory["git_config"] = out.splitlines() if rc == 0 else []
    for line in inventory["git_config"]:
        low = line.lower()
        if "extraheader" in low and "authorization" in low:
            add("git_config", "auth_header", line.split()[0], line.encode())
        elif low.split()[1:2] and "credential." in low and "helper" in low:
            add("git_config", "credential_helper", line.split("\t")[0], line.encode())
    rc, out = run("gh", "auth", "status")
    inventory["gh_auth_status_rc"] = rc
    if rc == 0:
        add("gh", "gh_signed_in", "gh auth status", out.encode())


def scan_agents():
    socks = set()
    for pid in ["self"] + [p for p in os.listdir("/proc") if p.isdigit()]:
        try:
            for item in open(f"/proc/{pid}/environ", "rb").read().split(b"\0"):
                if item.startswith(b"SSH_AUTH_SOCK="):
                    socks.add(item.split(b"=", 1)[1].decode())
        except OSError:
            pass
    for d in ("/tmp", "/run"):
        for root, _, files in os.walk(d, onerror=lambda e: None):
            for f in files:
                p = os.path.join(root, f)
                try:
                    if stat.S_ISSOCK(os.lstat(p).st_mode) and ("agent" in f or "ssh" in root):
                        socks.add(p)
                except OSError:
                    pass
    for s in sorted(socks):
        env = dict(os.environ, SSH_AUTH_SOCK=s)
        try:
            p = subprocess.run(["ssh-add", "-l"], capture_output=True, text=True, timeout=10, env=env)
            rc, out = p.returncode, (p.stdout + p.stderr).strip()
        except (OSError, subprocess.TimeoutExpired) as e:
            rc, out = 127, str(e)
        inventory["agents"].append({"socket": s, "rc": rc, "keys": out.splitlines() if rc == 0 else []})
        if rc == 0:
            for line in out.splitlines():
                add("ssh_agent", "ssh_agent_key", f"{s}: {line.split()[1] if len(line.split()) > 1 else line}",
                    line.encode())


scan_env()
scan_secrets()
scan_files()
scan_git()
scan_agents()
print(json.dumps({"user": run("id")[1], "findings": findings, "errors": errors, "inventory": inventory}))

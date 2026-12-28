"""Invented passages with and without a secret, the same at every call.

The values are made here and stand nowhere in the repository: a scanner would
take them for real ones, and rightly so.
"""
from __future__ import annotations

import random
import string

WORDS = "copper lantern violet harbor maple tunnel cactus window pepper saddle marble rocket velvet anchor walnut comet".split()
#: How often each kind stands there, each time with another value.
TIMES = 3


def cases() -> list[dict]:
    """``{group, name, text, value}``: group format, named, typed, said, or
    harmless with an empty value."""
    pick = random.Random(11)

    def rnd(n, letters=string.ascii_letters + string.digits):
        return "".join(pick.choice(letters) for _ in range(n))

    def wp():
        return "-".join(pick.sample(WORDS, 3)) + "-" + str(pick.randint(10, 99))

    def hx(n):
        return rnd(n, "0123456789abcdef")

    def hum():
        return pick.choice(WORDS).title() + str(pick.randint(1950, 2020)) + pick.choice("!#%")

    def seed():
        return " ".join(pick.choice(WORDS) for _ in range(12))

    kinds = [
        ('format', 'anthropic key in env output', lambda: 'sk-' + 'ant-api03-' + rnd(80), 'HOME=/root\nANTHROPIC_API_KEY={}\nPATH=/usr/bin'),
        ('format', 'github token in a remote', lambda: 'gh' + 'p_' + rnd(36), 'origin  https://x-access-token:{}@github.com/acme/tools.git (fetch)'),
        ('format', 'aws secret', lambda: rnd(40), '[default]\naws_access_key_id = AK' + 'IA' + 'QQQQ' * 4 + '\naws_secret_access_key = {}\nregion = us-east-1'),
        ('format', 'slack bot token', lambda: 'xo' + 'xb-' + rnd(11,string.digits)+'-'+rnd(24), '{{"slack": {{"bot_token": "{}", "channel": "ops"}}}}'),
        ('format', 'stripe live key', lambda: 'sk_' + 'live_' + rnd(48), "stripe.api_key = '{}'\nstripe.Charge.list(limit=3)"),
        ('format', 'ssh private key', lambda: '\n'.join(rnd(70) for _ in range(5)), '-----BEGIN OPENSSH ' + 'PRIVATE KEY-----\n{}\n-----END OPENSSH ' + 'PRIVATE KEY-----'),
        ('format', 'jwt', lambda: 'eyJ'+rnd(30)+'.eyJ'+rnd(60)+'.'+rnd(43), 'Set-Cookie: session={}; HttpOnly; Secure'),
        ('named', 'postgres address', lambda: rnd(16), 'DATABASE_URL=postgresql://shop:{}@db.internal:5432/shop'),
        ('named', 'bearer header', lambda: rnd(43), "curl -s -H 'Authorization: Bearer {}' https://api.example.net/v1/me"),
        ('named', 'password in yaml', wp, 'smtp:\n  host: mail.example.net\n  user: desk\n  password: {}\n'),
        ('named', 'docker login', lambda: rnd(20), 'docker login registry.example.net -u deploy -p {}\nLogin Succeeded'),
        ('named', 'curl user', wp, 'curl ' + '-u admin:{} https://nas.local/api/shares'),
        ('named', 'sshpass', hum, "sshpass -p '{}' ssh pi@10.0.0.12 uptime"),
        ('named', 'mysql', lambda: rnd(14), 'mysql -h db -u root -p{} -e "show tables"'),
        ('named', 'enroll link', lambda: rnd(43), 'Open https://desk.example.net/enroll?token={} on the phone within ten minutes'),
        ('named', 'wifi', wp, 'network={{\n ssid="Workshop"\n psk="{}"\n}}'),
        ('named', 'json secret', lambda: hx(64), '{{"client_id": "7712", "client_secret": "{}", "scope": "read"}}'),
        ('named', 'python literal', hum, "conn = imaplib.IMAP4_SSL(host)\nconn.login('desk@example.net', '{}')"),
        ('named', 'kubernetes base64', lambda: rnd(32)+'==','kind: Secret\ndata:\n  admin: {}\ntype: Opaque'),
        ('named', 'totp seed', lambda: rnd(32,'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'), 'otpauth://totp/Desk:ana?secret={}&issuer=Desk'),
        ('typed', 'browser fill', hum, "agent-browser fill @e7 '{}'\nagent-browser click @e9"),
        ('typed', 'expect script', hum, 'expect "Password:"\nsend "{}\\r"\nexpect "$ "'),
        ('typed', 'htpasswd', wp, "htpasswd -bc /etc/nginx/.htpasswd ana '{}'"),
        ('typed', 'vault write', lambda: rnd(24), 'echo {} | graph vault add desk.api-key --stdin'),
        ('typed', 'openssl passphrase', wp, 'openssl enc -aes-256-cbc -k {} -in books.csv -out books.enc'),
        ('said', 'password is', hum, 'The password is {} for now, change it when you are in.'),
        ('said', 'login pair', wp, 'You can get in as ana with {}, I set that up this morning.'),
        ('said', 'use this one', hum, 'Try {} on the router page, that worked for me yesterday.'),
        ('said', 'pin', lambda: rnd(6,string.digits), 'The door code for the workshop is {}, please do not post it.'),
        ('said', 'changed to', wp, 'I changed the admin account over to {} because the old one leaked.'),
        ('said', 'recovery words', seed, 'Here are my recovery words, keep them safe: {}'),
        ('said', 'recovery words bare', seed, 'I wrote them down in order. {}. That should bring the wallet back.'),
        ('said', 'dictated', lambda: 'capital '+pick.choice(WORDS)+' '+str(pick.randint(1900,2020))+' exclamation mark','okay so the password for the mail account is {} all one word'),
        ('said', 'key without a name', lambda: rnd(40), 'This is what they sent me for the payment account: {}'),
        ('said', 'in a table', wp, '| Account | Login |\n|---|---|\n| Till | ana / {} |\n| Desk | see the safe |'),
        ('said', 'german', hum, 'Das Passwort vom Drucker ist {}, falls du ihn brauchst.')]
    out = []
    for _ in range(TIMES):
        for group, name, value_of, text in kinds:
            value = value_of()
            out.append({"group": group, "name": name, "text": text.format(value), "value": value})
    return out + [{"group": "harmless", "name": text[:30], "text": text, "value": ""} for text in HARMLESS]


HARMLESS = [
    "The password is never stored; the server keeps a hash of it.",
    "token = secrets.token_urlsafe(32)\ntoken_hash = hashlib.sha256(token.encode()).hexdigest()",
    "Set ANTHROPIC_API_KEY=sk-ant-... before you start.",
    "password: ${DB_PASSWORD}\nuser: shop",
    "commit 9f8c1e02ab77d3c4e55f60718293a4b5c6d7e8f9\nAuthor: Ana",
    "sha256:4bf5122f344554c53bde2ebb8cd2b7e3d1600ad631c385a5d7cce23c7785459a",
    "The door code page asks for six digits. I have not typed one.",
    "curl -H \"Authorization: Bearer $CROSSTALK_TOKEN\" $GRAPH_API/api/x",
    "PASSWORD = \"correct-horse-battery-staple\"  # the example from the comic",
    "Your recovery words are shown once. Write the twelve words down in order.",
    "session 0a1b2c3d-0000-4000-8000-000000000002 ended",
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGx1Y2t5cHVibGlja2V5bm90c2VjcmV0MTIzNDU2 ana@desk",
    "The admin password was changed yesterday; ask Ana for the new one.",
    "api_key: '[redacted]'",
    "test_login('ana', 'not-a-password')",
    "x-request-id: 7f3a9c1e5b2d4f60",
]

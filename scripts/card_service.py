"""Optional WSGI interface for the public side of an agent identity.

This module never opens a Humanize home, starts a dashboard or writes a card.
The image contains only the rendering engine, fonts and HTTP runtime.
"""
import hmac
import json
import os
import re
import threading
import time
from collections import Counter
from http import HTTPStatus
from pathlib import Path
from urllib.parse import urlsplit

import card
import vcard

LIMITS = {"name": 100, "title": 100, "tagline": 160, "email": 128,
          "phone": 30, "website": 200}
MAX_BODY = 4096
# Leave threads available to answer probes and cheap vCard requests.
_pdf = threading.BoundedSemaphore(1)
_lock = threading.Lock()
_counts = Counter()
_latency = Counter()


def token():
    try:
        value = Path(os.environ.get("CARD_TOKEN_FILE", "/run/secrets/card_token")).read_bytes().strip()
    except OSError:
        return None
    return value if re.fullmatch(rb"[A-Za-z0-9_-]{32,128}", value) else None


def public_contact(raw):
    """Reject whole identity files and limit the work performed by the renderer."""
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict) or not data.get("name") or data.keys() - LIMITS.keys():
        raise ValueError
    for key, value in data.items():
        if (not isinstance(value, str) or not value.strip() or len(value) > LIMITS[key]
                or value != vcard.sanitize(value) or value.lower().startswith("secret:")):
            raise ValueError
        value.encode("utf-8")  # reject lone surrogate escapes
    if "website" in data:
        url = urlsplit(data["website"])
        if url.scheme != "https" or not url.hostname or url.username is not None:
            raise ValueError
    if "email" in data and not re.fullmatch(r"[^\s@]+@[^\s@]+", data["email"]):
        raise ValueError
    if "phone" in data and not re.fullmatch(r"\+[1-9][0-9]{6,14}", data["phone"]):
        raise ValueError
    return {
        "name": data["name"],
        "business_card": {k: data[k] for k in ("title", "tagline", "website") if k in data},
        "email": {"agentmail": {"address": data.get("email")}},
        "phone": {"agentphone": {"number": data.get("phone")}},
    }


def metrics():
    with _lock:
        lines = ["# TYPE humanize_card_requests_total counter"]
        for (fmt, status), n in sorted(_counts.items()):
            lines.append(f'humanize_card_requests_total{{format="{fmt}",status="{status}"}} {n}')
        lines.append("# TYPE humanize_card_duration_seconds_total counter")
        for fmt, seconds in sorted(_latency.items()):
            lines.append(f'humanize_card_duration_seconds_total{{format="{fmt}"}} {seconds:.6f}')
    return ("\n".join(lines) + "\n").encode()


TEXT = "text/plain; charset=utf-8"


def render(env, fmt):
    expected = token()
    if not expected:
        return 503, TEXT, b"credential unavailable\n"
    supplied = env.get("HTTP_AUTHORIZATION", "").encode("utf-8")
    if not hmac.compare_digest(supplied, b"Bearer " + expected):
        return 401, TEXT, b"unauthorized\n"
    if env.get("CONTENT_TYPE", "").split(";")[0].lower() != "application/json":
        return 415, TEXT, b"expected application/json\n"
    length = env.get("CONTENT_LENGTH", "")
    if not re.fullmatch("[0-9]{1,9}", length):
        return 411, TEXT, b"content length required\n"
    if int(length) > MAX_BODY:
        return 413, TEXT, b"body too large\n"
    try:
        identity = public_contact(env["wsgi.input"].read(int(length)))
    except (ValueError, RecursionError):
        return 400, TEXT, b"invalid public contact\n"
    if fmt == "vcf":
        return 200, "text/vcard; charset=utf-8", card.vcard_text(identity).encode()
    if not _pdf.acquire(blocking=False):
        return 429, TEXT, b"renderer busy\n"
    try:
        return 200, "application/pdf", card.pdf_bytes(identity)
    finally:
        _pdf.release()


def application(env, start_response):
    method, path = env["REQUEST_METHOD"], env["PATH_INFO"]
    status, media, body = 404, TEXT, b"not found\n"
    if method == "GET" and path == "/live":
        status, body = 200, b"ok\n"
    elif method == "GET" and path == "/ready":
        status, body = (200, b"ready\n") if token() and card.have_pillow() else (503, b"unavailable\n")
    elif method == "GET" and path == "/metrics":
        status, media, body = 200, "text/plain; version=0.0.4", metrics()
    elif method == "POST" and path in ("/v1/card.vcf", "/v1/card.pdf"):
        fmt = path[-3:]
        start = time.monotonic()
        try:
            status, media, body = render(env, fmt)
        except Exception:
            # A traceback from a font or decoder can contain the submitted text.
            status, media, body = 500, TEXT, b"render failed\n"
        elapsed = time.monotonic() - start
        with _lock:
            _counts[fmt, status] += 1
            _latency[fmt] += elapsed
        print(json.dumps({"format": fmt, "status": status, "elapsed_ms": round(1000 * elapsed, 2)}),
              flush=True)
    headers = [("Content-Type", media), ("Content-Length", str(len(body))),
               ("X-Content-Type-Options", "nosniff"), ("Cache-Control", "no-store")]
    if status == 429:
        headers.append(("Retry-After", "1"))
    if status == 401:
        headers.append(("WWW-Authenticate", "Bearer"))
    start_response(f"{status} {HTTPStatus(status).phrase}", headers)
    return [body]

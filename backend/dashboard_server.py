"""Zero-dependency LAN server for the palm-oil weather dashboard.

Static files are served only from the frontend/ folder; all data comes from
PostgreSQL through the /api/* and /inhouse/data/* endpoints.

Every page and endpoint except the sign-in page requires a signed-in user, and
each one belongs to a section (all_regions, inhouse, user_admin) that the
user's role must grant. Sessions are server-side; the browser holds only an
HttpOnly, SameSite=Strict cookie with a random token.
"""

from __future__ import annotations

import html
import json
import posixpath
import re
import signal
import socket
import sys
import threading
import time
from datetime import date
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse

import psycopg2
import psycopg2.errors

from backend import config, login_throttle, refresh_scheduler
from backend.all_regions import cumulative_rainfall_data
from backend.all_regions.cumulative_rainfall_data import build_cumulative_rainfall
from backend.all_regions.dashboard_payload import load_payload, payload_bytes
from backend.all_regions.forecast_changes import build_forecast_changes, build_last_week_accuracy
from backend.auth import service as auth
from backend.auth import sso
from backend.database import auth_repository, db, repository
from backend.serving_cache import ResponseCache


# In-house dashboard data files, kept at their original URLs so app.js is unchanged.
INHOUSE_DOCUMENTS = {
    "/inhouse/data/rainfall_daily.json": repository.rainfall_document,
    "/inhouse/data/plantations.json": repository.plantations_document,
    "/inhouse/data/forecast_14day.json": repository.forecast_document,
}
# Built data documents, rebuilt only when their data version (or the date) changes.
RESPONSES = ResponseCache()
# How often the background warmer checks for refreshed data and pre-builds documents.
CACHE_WARM_SECONDS = 60

PUBLIC_PATHS = {"/login.html", "/css/login.css", "/js/login.js", "/api/login", "/api/health", "/api/auth/check",
                "/api/sso/config", "/api/sso/login", "/api/sso/callback",
                # DWS Hub SDK: loaded on every page, the sign-in page included.
                "/js/hub_sdk.js", "/api/hub-sdk/config",
                # Load balancer probes (high availability).
                "/health/live", "/health/ready"}
ANY_SIGNED_IN = "signed_in"
ALL_REGIONS_APIS = {"/api/cumulative-rainfall", "/api/forecast-changes", "/api/last-week-forecast-accuracy"}
ADMIN_USER_PATH = re.compile(r"^/api/admin/users/(\d+)(/password)?$")
MAX_BODY_BYTES = 16 * 1024
# Marks one automatic restart of a Hub sign-in, so an unknown state cannot loop.
SSO_RESTART_COOKIE = "rainfall_sso_restart"

# Per-IP throttle on failed sign-ins, on top of the per-account lockout (shared by all
# backend nodes through Redis when REDIS_URL is set, see backend/login_throttle.py).
LOGIN_THROTTLE = login_throttle.from_config()
# Cleared on SIGTERM: /health/ready answers 503 so the load balancer stops sending requests.
READY = threading.Event()
READY.set()
# Paths a backend answers in API-only mode (BACKEND_API_ONLY); everything else is 404.
API_ONLY_PREFIXES = ("/api/", "/inhouse/data/", "/health/")


def session_token_from(cookie_header: str) -> str | None:
    """Find our session cookie in a Cookie header.

    Browsers send every localhost cookie to every port, so the header often holds
    cookies from other local apps. http.cookies.SimpleCookie drops all cookies
    after one it cannot parse (JSON values, spaces), so read ours directly.
    """
    for part in cookie_header.split(";"):
        name, _, value = part.strip().partition("=")
        if name == auth.SESSION_COOKIE and value:
            return value.strip().strip('"')
    return None


def canonical_path(raw_path: str) -> str:
    """Decode and normalise a URL path the way the file server will, lower-cased.

    Access is decided on this form so that "/js/../admin/x", "%61dmin" or "/ADMIN/"
    (Windows file names ignore case) cannot reach a page under a different rule.
    """
    path = posixpath.normpath(unquote(raw_path).replace("\\", "/"))
    if raw_path.endswith("/") and path != "/":
        path += "/"
    return path.lower()


def required_sections(path: str) -> tuple[str, ...] | None:
    """Sections that grant access to a path (any one is enough); None means public."""
    path = canonical_path(path)
    if path in PUBLIC_PATHS:
        return None
    if path.startswith("/admin/") or path == "/admin" or path.startswith("/api/admin/"):
        return ("user_admin",)
    if path.startswith("/inhouse/") or path == "/inhouse":
        return ("inhouse",)
    if path == "/api/data":  # the in-house seasonality page also compares with All Regions data
        return ("all_regions", "inhouse")
    if path in ALL_REGIONS_APIS:
        return ("all_regions",)
    if path == "/" or (path.endswith(".html") and path.count("/") == 1):
        return ("all_regions",)
    return (ANY_SIGNED_IN,)  # shared CSS/JS, /api/me, /api/logout


def hub_sdk_config(user: dict | None) -> dict:
    """Settings for frontend/js/hub_sdk.js (DWS Hub SDK); the app key is publishable by design.

    The signed-in user is reported with their Hub user id (OIDC sub) when the account is
    linked to the Hub, otherwise by email only (shown as "Not a Hub account" in the Hub).
    """
    if not (config.HUB_SDK_SCRIPT_URL and config.HUB_SDK_APP_KEY):
        return {"enabled": False}
    identity = None
    if user:
        identity = {"email": user["email"]}
        if user.get("sso_subject"):
            identity["id"] = user["sso_subject"]
    return {"enabled": True, "scriptUrl": config.HUB_SDK_SCRIPT_URL, "appKey": config.HUB_SDK_APP_KEY,
            "release": config.APP_RELEASE or None, "user": identity}


def outside_api(path: str) -> bool:
    """True when the backend runs API-only and the path is not an API or health path."""
    return config.BACKEND_API_ONLY and not canonical_path(path).startswith(API_ONLY_PREFIXES)


def allowed_for(user: dict, sections: tuple[str, ...]) -> bool:
    return ANY_SIGNED_IN in sections or any(auth.can(user, section) for section in sections)


def page_redirect(request_uri: str, user: dict | None) -> str | None:
    """Where to send a browser that asks for a page, or None if it may see it.

    Shared by this server and the separate frontend (nginx asks /api/auth/check).
    """
    path = urlparse(request_uri).path
    sections = required_sections(path)
    if sections is None:
        # Signed-in users who open the sign-in page go straight to their dashboard.
        return auth.home_path(user) if user and canonical_path(path) == "/login.html" else None
    if user is None:
        target = request_uri if canonical_path(path) not in ("/", "/dashboard.html") else ""
        return "/login.html" + (f"?next={quote(target, safe='')}" if target else "")
    if allowed_for(user, sections):
        return None
    return auth.home_path(user) + "?denied=1"


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(config.FRONTEND_DIR), **kwargs)

    # ---- response helpers -------------------------------------------------
    def end_headers(self):
        path = urlparse(self.path).path
        if Path(path).suffix.lower() in {".png", ".jpg", ".jpeg", ".svg", ".woff", ".woff2"}:
            self.send_header("Cache-Control", "public, max-age=3600")
        else:
            self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        super().end_headers()

    def send_json(self, status: int, body: bytes | dict, *, gzip_body: bytes | None = None,
                  cookie: str | None = None) -> None:
        if isinstance(body, dict):
            body = json.dumps(body, separators=(",", ":")).encode()
        use_gzip = gzip_body is not None and "gzip" in self.headers.get("Accept-Encoding", "").lower()
        if use_gzip:
            body = gzip_body
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if gzip_body is not None:
            self.send_header("Vary", "Accept-Encoding")
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def redirect(self, location: str) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def send_document(self, build, *, prebuilt: bool = False) -> None:
        try:
            if prebuilt:
                body, compressed = build()
                self.send_json(200, body, gzip_body=compressed)
            else:
                self.send_json(200, json.dumps(build(), separators=(",", ":"), default=str).encode())
        except auth.AccessDenied as exc:
            self.send_json(403, {"error": str(exc)})
        except auth.AuthError as exc:
            self.send_json(400, {"error": str(exc)})
        except (ValueError, KeyError) as exc:
            self.send_json(400, {"error": str(exc)})
        except LookupError as exc:
            self.send_json(404, {"error": str(exc)})
        except Exception as exc:
            self.log_error("Request failed: %s", exc)
            self.send_json(500, {"error": "The request could not be completed."})

    def send_cached(self, key: str, signature_of, build) -> None:
        """Serve a data document from RESPONSES (see warm_caches)."""
        self.send_document(lambda: RESPONSES.get(key, signature_of, build), prebuilt=True)

    def list_directory(self, path):  # never list folder contents
        self.send_error(404, "File not found")
        return None

    # ---- session helpers --------------------------------------------------
    def session_token(self) -> str | None:
        return session_token_from(self.headers.get("Cookie", ""))

    def cookie_value(self, name: str) -> str | None:
        for part in self.headers.get("Cookie", "").split(";"):
            key, _, value = part.strip().partition("=")
            if key == name and value:
                return value
        return None

    def session_cookie(self, token: str, max_age: int) -> str:
        secure = "; Secure" if config.SESSION_COOKIE_SECURE else ""
        return f"{auth.SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={max_age}{secure}"

    def client_ip(self) -> str:
        # Behind the frontend proxy every request comes from the proxy, so use the
        # address it reports. Only enabled when the backend is reachable solely via the proxy.
        if config.TRUST_PROXY_HEADERS:
            forwarded = (self.headers.get("X-Real-IP") or "").strip()
            if forwarded:
                return forwarded[:64]
        return self.client_address[0]

    def authorize(self, path: str) -> tuple[bool, dict | None]:
        """Check sign-in and role for a path. Sends the refusal itself and returns (False, None)."""
        sections = required_sections(path)
        user = auth.user_for_token(self.session_token())
        if sections is None:
            return True, user
        is_api = path.startswith("/api/") or path.startswith("/inhouse/data/")
        if is_api:
            if user is None:
                self.send_json(401, {"error": "Please sign in."})
                return False, None
            if allowed_for(user, sections):
                return True, user
            self.send_json(403, {"error": "Your role does not allow access to this data."})
            return False, None
        redirect = page_redirect(self.path, user)
        if redirect and canonical_path(path) != "/login.html":
            self.redirect(redirect)
            return False, None
        return True, user

    def send_health(self) -> None:
        """Liveness plus database readiness, with a short reason when not ready.

        Details (host names, driver messages) go to the log only, not to the caller.
        """
        try:
            repository.check_schema()
            version = repository.plantation_signature()
        except psycopg2.errors.UndefinedTable as exc:
            self.log_error("Health: schema missing: %s", exc)
            return self.send_json(503, {"status": "error", "problem":
                                        "Database schema missing: run python -m backend.database.init_db"})
        except psycopg2.OperationalError as exc:
            self.log_error("Health: database unreachable: %s", str(exc).strip())
            return self.send_json(503, {"status": "error", "problem":
                                        "Database unreachable: check DATABASE_* settings, whitelist and SSL mode "
                                        "(details in the backend log)"})
        except Exception as exc:
            self.log_error("Health check failed: %s", exc)
            return self.send_json(503, {"status": "error", "problem": "Backend error (details in the backend log)"})
        return self.send_json(200, {"status": "ok", "plantationVersion": version})

    def send_live(self) -> None:
        """The process is up and answering (load balancer liveness)."""
        self.send_json(200, {"status": "live"})

    def send_ready(self) -> None:
        """Ready for traffic: not stopping and the database answers; 503 otherwise.

        Redis is reported but never makes a node unready (it is a cache only).
        """
        if not READY.is_set():
            return self.send_json(503, {"status": "stopping"})
        try:
            repository.check_schema()
        except Exception as exc:
            self.log_error("Readiness: database not ready: %s", str(exc).strip())
            return self.send_json(503, {"status": "not ready", "problem": "database"})
        self.send_json(200, {"status": "ready", "redis": LOGIN_THROTTLE.redis_status()})

    def refuse_outside_api(self) -> bool:
        """In API-only mode, answer 404 for anything but /api, in-house data and health."""
        if outside_api(urlparse(self.path).path):
            self.send_json(404, {"error": "Not found"})
            return True
        return False

    def send_auth_check(self) -> None:
        """Page access decision for the frontend proxy (nginx auth_request).

        204 = serve the page; 401/403 = redirect the browser to X-Auth-Redirect.
        """
        uri = self.headers.get("X-Original-URI") or ""
        if not uri.startswith("/"):
            return self.send_json(400, {"error": "X-Original-URI is required."})
        user = auth.user_for_token(self.session_token())
        redirect = page_redirect(uri, user)
        if redirect is None:
            self.send_response(204)
            self.send_header("Content-Length", "0")
            return self.end_headers()
        self.send_response(401 if user is None else 403)
        self.send_header("X-Auth-Redirect", redirect)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def read_json(self) -> dict | None:
        """Read a JSON body from a same-origin fetch request, or send an error and return None."""
        if self.headers.get("X-Requested-With") != "fetch" or \
                not self.headers.get("Content-Type", "").startswith("application/json"):
            self.send_json(400, {"error": "Requests must be sent by the dashboard."})
            return None
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc != self.headers.get("Host"):
            self.send_json(403, {"error": "Cross-site request refused."})
            return None
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY_BYTES:
            self.send_json(413, {"error": "Request too large."})
            return None
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self.send_json(400, {"error": "Invalid JSON."})
            return None
        if not isinstance(data, dict):
            self.send_json(400, {"error": "Invalid request."})
            return None
        return data

    # ---- GET / HEAD -------------------------------------------------------
    def do_HEAD(self):
        if self.refuse_outside_api():
            return None
        path = urlparse(self.path).path
        if path in ("/health/live", "/health/ready"):
            return self.do_GET()
        allowed, _ = self.authorize(path)
        if allowed:
            super().do_HEAD()

    def do_GET(self):
        if self.refuse_outside_api():
            return None
        url = urlparse(self.path)
        path = url.path
        if path == "/health/live":
            return self.send_live()
        if path == "/health/ready":
            return self.send_ready()
        allowed, user = self.authorize(path)
        if not allowed:
            return None
        if path == "/login.html" and user:
            return self.redirect(auth.home_path(user))
        if path in ("/admin", "/admin/"):
            return self.redirect("/admin/users.html")
        if path in INHOUSE_DOCUMENTS or path in ("/api/forecast-changes", "/api/last-week-forecast-accuracy"):
            return self.send_cached(*shared_documents()[path])
        if path == "/api/auth/check":
            return self.send_auth_check()
        if path == "/api/sso/config":
            return self.send_json(200, {"ssoEnabled": config.SSO_ENABLED, "ssoLabel": config.SSO_LABEL,
                                        "localLoginEnabled": config.LOCAL_LOGIN_ENABLED})
        if path == "/api/hub-sdk/config":
            return self.send_json(200, hub_sdk_config(user))
        if path == "/api/sso/login":
            return self.handle_sso_login(parse_qs(url.query))
        if path == "/api/sso/callback":
            return self.handle_sso_callback(parse_qs(url.query))
        if path == "/api/health":
            return self.send_health()
        if path == "/api/me":
            return self.send_document(lambda: {**auth.public_user(user), "home": auth.home_path(user)})
        if path == "/api/admin/users":
            return self.send_document(lambda: {
                "users": [auth.public_user(item) for item in auth_repository.list_users()],
                "roles": auth_repository.list_roles(),
                "passwordMinLength": config.PASSWORD_MIN_LENGTH,
                "ssoEnabled": config.SSO_ENABLED,
            })
        if path == "/api/admin/audit":
            return self.send_document(lambda: {"events": auth_repository.recent_audit(50)})
        if path == "/api/cumulative-rainfall":
            query = parse_qs(url.query)
            try:
                params = (query.get("region", [""])[0], int(query.get("startMonth", ["7"])[0]),
                          int(query.get("from", ["2015"])[0]),
                          int(query.get("to", [str(date.today().year - 1)])[0]))
            except ValueError:
                return self.send_json(400, {"error": "Invalid parameters."})
            return self.send_cached(f"cumulative:{json.dumps(params)}:{date.today().year}",
                                    cumulative_rainfall_data.data_signature,
                                    lambda: build_cumulative_rainfall(*params))
        if path == "/api/data":
            try:
                body, compressed = payload_bytes()
                return self.send_json(200, body, gzip_body=compressed)
            except Exception as exc:
                self.log_error("Request failed: %s", exc)
                return self.send_json(500, {"error": "Dashboard data could not be built."})
        if path.startswith("/api/"):
            return self.send_json(404, {"error": "Unknown API endpoint"})
        if canonical_path(path).startswith("/nginx/") or canonical_path(path) == "/dockerfile":
            return self.send_error(404, "File not found")  # frontend build files, not part of the site
        if path == "/":
            if not auth.can(user, "all_regions"):
                return self.redirect(auth.home_path(user))
            self.path = "/dashboard.html"
        return super().do_GET()

    # ---- POST -------------------------------------------------------------
    def do_POST(self):
        if self.refuse_outside_api():
            return None
        path = urlparse(self.path).path
        allowed, user = self.authorize(path)
        if not allowed:
            return None
        data = self.read_json()
        if data is None:
            return None
        ip = self.client_ip()
        if path == "/api/login":
            return self.handle_login(data, ip)
        if path == "/api/logout":
            auth.logout(self.session_token(), user, ip_address=ip)
            return self.send_json(200, {"ok": True}, cookie=self.session_cookie("", 0))
        if path == "/api/me/password":
            return self.send_document(lambda: auth.change_own_password(
                user, self.session_token(), data.get("currentPassword"), data.get("newPassword"),
                ip_address=ip) or {"ok": True})
        if path == "/api/admin/users":
            return self.send_document(lambda: auth.public_user(auth.create_user(user, data, ip_address=ip)))
        match = ADMIN_USER_PATH.match(path)
        if match and match.group(2):
            return self.send_document(lambda: auth.reset_password(
                user, int(match.group(1)), data.get("password"), ip_address=ip) or {"ok": True})
        if match:
            return self.send_document(lambda: auth.public_user(
                auth.update_user(user, int(match.group(1)), data, ip_address=ip)))
        return self.send_json(404, {"error": "Unknown API endpoint"})

    # ---- single sign-on (DWS Hub) ------------------------------------------
    def sso_failed(self, message: str, *, clear_restart: bool = False) -> None:
        self.send_response(302)
        self.send_header("Location", "/login.html?" + urlencode({"sso_error": message[:300]}))
        if clear_restart:
            self.send_header("Set-Cookie", self.restart_cookie(0))
        self.send_header("Content-Length", "0")
        self.end_headers()

    def restart_cookie(self, max_age: int) -> str:
        # Lax (not Strict): it must come back on the Hub's cross-site redirect to the callback.
        secure = "; Secure" if config.SESSION_COOKIE_SECURE else ""
        return f"{SSO_RESTART_COOKIE}=1; Path=/api/sso/; HttpOnly; SameSite=Lax; Max-Age={max_age}{secure}"

    def handle_sso_login(self, query: dict) -> None:
        if not config.SSO_ENABLED:
            return self.send_json(404, {"error": "DWS Hub sign-in is not enabled."})
        try:
            return self.redirect(sso.start_login(query.get("next", ["/"])[0]))
        except auth.AuthError as exc:
            return self.sso_failed(str(exc))
        except Exception as exc:
            self.log_error("SSO start failed: %s", exc)
            return self.sso_failed("DWS Hub sign-in is unavailable. Try again shortly.")

    def handle_sso_callback(self, query: dict) -> None:
        if not config.SSO_ENABLED:
            return self.send_json(404, {"error": "DWS Hub sign-in is not enabled."})
        if query.get("error"):
            reason = query.get("error_description", query["error"])[0]
            return self.sso_failed(f"DWS Hub did not sign you in: {reason}")
        try:
            token, _, next_path = sso.complete_login(
                query.get("code", [""])[0], query.get("state", [""])[0],
                ip_address=self.client_ip(), user_agent=self.headers.get("User-Agent"))
        except sso.UnknownSsoState as exc:
            # Opened from the DWS Hub tile: the Hub's code is discarded (it cannot be
            # redeemed without our PKCE verifier) and a normal sign-in starts instead.
            # The user is already signed in at the Hub, so it completes without a prompt.
            if self.cookie_value(SSO_RESTART_COOKIE):
                return self.sso_failed(str(exc), clear_restart=True)
            auth_repository.audit("sso_launch_restarted", ip_address=self.client_ip())
            self.send_response(302)
            self.send_header("Location", "/api/sso/login")
            self.send_header("Set-Cookie", self.restart_cookie(120))
            self.send_header("Content-Length", "0")
            return self.end_headers()
        except auth.AuthError as exc:
            return self.sso_failed(str(exc))
        except Exception as exc:
            self.log_error("SSO callback failed: %s", exc)
            return self.sso_failed("DWS Hub sign-in failed. Try again shortly.")
        # The Strict session cookie is not sent on a redirect chain that started at the
        # Hub, so continue with a page-initiated (same-site) navigation instead of a 302.
        target = html.escape(next_path, quote=True)
        body = (f'<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="0;url={target}">'
                f'<title>Signing in</title><p style="font-family:sans-serif">Signing you in… '
                f'<a href="{target}">Continue</a></p>').encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Set-Cookie", self.session_cookie(token, config.SESSION_HOURS * 3600))
        self.send_header("Set-Cookie", self.restart_cookie(0))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_login(self, data: dict, ip: str) -> None:
        if not config.LOCAL_LOGIN_ENABLED:
            return self.send_json(403, {"error": "Sign in with DWS Hub."})
        if LOGIN_THROTTLE.blocked(ip):
            return self.send_json(429, {"error": "Too many failed sign-in attempts. Wait a few minutes."})
        try:
            token, user = auth.login(str(data.get("email") or ""), str(data.get("password") or ""),
                                     ip_address=ip, user_agent=self.headers.get("User-Agent"))
        except auth.AuthError as exc:
            LOGIN_THROTTLE.failed(ip)
            return self.send_json(401, {"error": str(exc)})
        except Exception as exc:
            self.log_error("Sign-in failed: %s", exc)
            return self.send_json(500, {"error": "Sign-in is unavailable. Try again shortly."})
        LOGIN_THROTTLE.succeeded(ip)
        self.send_json(200, {"ok": True, "home": auth.home_path(user), "user": auth.public_user(user)},
                       cookie=self.session_cookie(token, config.SESSION_HOURS * 3600))


def shared_documents() -> dict[str, tuple]:
    """Documents that are the same for every visitor: path -> (cache key, signature, build)."""
    documents = {path: (path, repository.plantation_signature, build) for path, build in INHOUSE_DOCUMENTS.items()}
    documents["/api/forecast-changes"] = ("forecast-changes", repository.weather_signature, build_forecast_changes)
    # The compared week depends on today's date.
    documents["/api/last-week-forecast-accuracy"] = (
        f"last-week:{date.today().isoformat()}", repository.weather_signature, build_last_week_accuracy)
    return documents


def warm_caches() -> None:
    """Pre-build every shared document, and rebuild cached ones (e.g. cumulative) whose data changed.

    Runs at startup and every CACHE_WARM_SECONDS, so after a data refresh visitors get
    the new data without waiting for a build (they get the previous data until then).
    """
    def report(key: str, exc: Exception) -> None:
        print(f"Cache warm-up of {key} failed: {exc}", flush=True)

    try:
        load_payload(repository.weather_signature())
    except Exception as exc:
        report("/api/data", exc)
    try:
        cumulative_rainfall_data.load_snapshot()
    except Exception as exc:
        report("cumulative rainfall data", exc)
    for path, (key, signature_of, build) in shared_documents().items():
        try:
            RESPONSES.build(key, signature_of, build)
        except Exception as exc:
            report(path, exc)
    RESPONSES.refresh_stale()


def warm_caches_forever() -> None:
    while True:
        warm_caches()
        time.sleep(CACHE_WARM_SECONDS)


class DashboardServer(ThreadingHTTPServer):
    """Threaded server that knows how many requests are in flight (for a graceful stop)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.in_flight = 0
        self._idle = threading.Condition()

    def process_request_thread(self, request, client_address):
        with self._idle:
            self.in_flight += 1
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._idle:
                self.in_flight -= 1
                self._idle.notify_all()

    def wait_idle(self, timeout: float) -> bool:
        with self._idle:
            return self._idle.wait_for(lambda: self.in_flight == 0, timeout=max(0.0, timeout))


# Seconds between failing readiness and closing the listener, so the load balancer (health
# check 2 s x 2) stops sending new requests before the port closes.
DRAIN_SECONDS = 5


def graceful_stop(server: DashboardServer, scheduler, grace: float) -> None:
    """SIGTERM: fail readiness, keep serving briefly, stop accepting, finish in-flight requests."""
    started = time.monotonic()
    READY.clear()
    print("Stopping: readiness now fails; finishing in-flight requests", flush=True)
    if scheduler:
        scheduler.stop()
    time.sleep(min(DRAIN_SECONDS, grace / 2))
    server.shutdown()  # serve_forever() returns; no new connections are accepted
    if not server.wait_idle(grace - (time.monotonic() - started)):
        print(f"Stopping with {server.in_flight} request(s) still running after {grace:.0f} s", flush=True)


def main() -> None:
    socket.setdefaulttimeout(30)
    threading.Thread(target=warm_caches_forever, name="cache-warmer", daemon=True).start()
    scheduler = refresh_scheduler.start()
    server = DashboardServer((config.DASHBOARD_HOST, config.DASHBOARD_PORT), Handler)
    stopper: list[threading.Thread] = []

    def on_sigterm(signum, frame):
        if not stopper:  # shutdown() must not run on the thread inside serve_forever()
            stopper.append(threading.Thread(target=graceful_stop, name="graceful-stop",
                                            args=(server, scheduler, config.SHUTDOWN_GRACE_SECONDS)))
            stopper[0].start()

    signal.signal(signal.SIGTERM, on_sigterm)
    mode = "API only" if config.BACKEND_API_ONLY else "pages and API"
    print(f"Dashboard ready: http://localhost:{config.DASHBOARD_PORT} ({mode})")
    print(f"Network address: {config.DASHBOARD_PUBLIC_URL}")
    print("Keep this window open. Press Ctrl+C to stop.")
    server.serve_forever()
    if stopper:
        stopper[0].join()
    server.server_close()
    db.reset_pools()
    print("Stopped.", flush=True)
    sys.exit(0)


if __name__ == "__main__":
    main()

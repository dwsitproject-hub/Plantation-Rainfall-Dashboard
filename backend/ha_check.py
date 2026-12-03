"""High-availability checks, run inside the backend image with the node's own settings.

    docker compose run --rm backend-1 python -m backend.ha_check            (deploy/ha/dc.sh be ...)
    ... python -m backend.ha_check --nodes http://10.0.0.5:5071,http://10.0.0.5:5072

Prints PASS / WARN / FAIL per readiness rule (docs/HA-READINESS.md) and exits 1 when
anything fails. --nodes also probes running backend containers: health endpoints and
API-only mode (a page path must answer 404).
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import sys
import urllib.error
import urllib.request
from urllib.parse import urlparse

from backend import config, login_throttle, refresh_scheduler
from backend.database.db import connect

NODES_PER_ENVIRONMENT = 4  # 2 servers x 2 backend containers
REFRESH_CONNECTIONS = 2  # the refresh lock connection + the refresh's own pool use


class Report:
    def __init__(self) -> None:
        self.failed = 0

    def line(self, status: str, rule: str, message: str) -> None:
        if status == "FAIL":
            self.failed += 1
        print(f"{status:4}  {rule:4}  {message}", flush=True)

    def check(self, ok: bool, rule: str, passed: str, failed: str, *, warn: bool = False) -> None:
        self.line("PASS" if ok else ("WARN" if warn else "FAIL"), rule, passed if ok else failed)


def is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def check_settings(report: Report) -> None:
    report.check(config.BACKEND_API_ONLY, "R3", "BACKEND_API_ONLY=true (pages only from the frontend)",
                 "BACKEND_API_ONLY is false: the backend also serves pages")
    report.check(config.TRUST_PROXY_HEADERS, "R1", "TRUST_PROXY_HEADERS=true (visitor address from the frontend)",
                 "TRUST_PROXY_HEADERS is false: audit and throttling see the ALB address", warn=True)
    report.check(not is_ip(config.DATABASE_HOST), "R8", f"database by name ({config.DATABASE_HOST})",
                 f"DATABASE_HOST is an IP address ({config.DATABASE_HOST}); use the RDS hostname")
    if config.SSO_ENABLED:
        hub = urlparse(config.sso()["discovery_url"]).hostname or ""
        report.check(not is_ip(hub), "R8", f"DWS Hub by name ({hub})", f"SSO_DISCOVERY_URL uses an IP ({hub})")
    if config.REDIS_URL:
        redis_host = urlparse(config.REDIS_URL).hostname or ""
        report.check(not is_ip(redis_host), "R8", f"Redis by name ({redis_host})",
                     f"REDIS_URL uses an IP ({redis_host})")
    report.check(config.DATABASE_SSLMODE in ("require", "verify-ca", "verify-full"), "R7",
                 f"DATABASE_SSLMODE={config.DATABASE_SSLMODE}",
                 f"DATABASE_SSLMODE={config.DATABASE_SSLMODE}: use require or stricter")
    try:
        times = refresh_scheduler.parse_times(config.REFRESH_TIMES)
        refresh_scheduler.parse_days(config.REFRESH_DAYS)
        report.check(bool(times), "R5", f"in-app refresh at {config.REFRESH_TIMES} (once across nodes)",
                     "REFRESH_TIMES is empty: no scheduled refresh on this node (fine for the pilot; "
                     "production then still needs the host cron line)", warn=True)
    except config.ConfigError as exc:
        report.line("FAIL", "R5", str(exc))
    public_https = config.DASHBOARD_PUBLIC_URL.startswith("https://")
    report.check(public_https == config.SESSION_COOKIE_SECURE, "R1",
                 f"SESSION_COOKIE_SECURE={str(config.SESSION_COOKIE_SECURE).lower()} matches DASHBOARD_PUBLIC_URL",
                 "SESSION_COOKIE_SECURE does not match the scheme of DASHBOARD_PUBLIC_URL", warn=True)


def check_database(report: Report) -> None:
    try:
        connection = connect()
    except Exception as exc:
        report.line("FAIL", "R7", f"database unreachable: {str(exc).strip()}")
        return
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()")
            row = cursor.fetchone()
            report.check(bool(row and row[0]), "R7", "database connection is encrypted (TLS)",
                         "database connection is NOT encrypted")
            cursor.execute("SELECT to_regclass('rainfall.data_version'), to_regclass('rainfall.refresh_schedule_slot')")
            base, slots = cursor.fetchone()
            report.check(bool(base and slots), "R9", "schema is applied (incl. refresh_schedule_slot)",
                         "schema missing or old: run python -m backend.database.init_db once")
            cursor.execute("SHOW max_connections")
            limit = int(cursor.fetchone()[0])
            needed = NODES_PER_ENVIRONMENT * config.DATABASE_POOL_SIZE + REFRESH_CONNECTIONS
            report.check(needed <= limit // 2, "R7",
                         f"connection budget: {needed} for this app of max_connections {limit}",
                         f"connection budget: this app may open {needed} of max_connections {limit} "
                         "(shared with other apps); lower DATABASE_POOL_SIZE", warn=True)
    finally:
        connection.close()


def check_redis(report: Report) -> None:
    if not config.REDIS_URL:
        report.line("WARN", "R6", "REDIS_URL is empty: each node throttles failed sign-ins on its own")
        return
    try:
        client = login_throttle.redis_client(config.REDIS_URL)
        key = f"{config.REDIS_KEY_PREFIX}ha-check"
        client.set(key, "1", ex=30)
        ok = client.get(key) == "1"
        client.delete(key)
        tls = config.REDIS_URL.startswith("rediss://")
        report.check(ok, "R6", f"Redis read/write OK ({'TLS' if tls else 'no TLS'})", "Redis read/write failed")
    except Exception as exc:
        report.line("FAIL", "R6", f"Redis unreachable ({type(exc).__name__}: {exc}); "
                                  "the app still works, but fix it before cutover")


def fetch(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.status, response.read(2000).decode(errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(2000).decode(errors="replace")


def check_nodes(report: Report, nodes: list[str]) -> None:
    for node in nodes:
        node = node.rstrip("/")
        try:
            live, _ = fetch(f"{node}/health/live")
            ready, body = fetch(f"{node}/health/ready")
            page, _ = fetch(f"{node}/")
            api, _ = fetch(f"{node}/api/me")
        except Exception as exc:
            report.line("FAIL", "R3", f"{node} unreachable: {exc}")
            continue
        report.check(live == 200, "R3", f"{node} /health/live 200", f"{node} /health/live answered {live}")
        report.check(ready == 200, "R3", f"{node} /health/ready 200 {body.strip()}",
                     f"{node} /health/ready answered {ready} {body.strip()}")
        report.check(page == 404, "R3", f"{node} / answers 404 (API only)", f"{node} / answered {page}, expected 404")
        report.check(api == 401, "R3", f"{node} /api/me answers 401 without a session",
                     f"{node} /api/me answered {api}, expected 401")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--nodes", default="", help="backend base URLs to probe, comma separated")
    args = parser.parse_args(argv)
    report = Report()
    check_settings(report)
    check_database(report)
    check_redis(report)
    if args.nodes:
        check_nodes(report, [node for node in args.nodes.split(",") if node.strip()])
    print(json.dumps({"failed": report.failed}))
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())

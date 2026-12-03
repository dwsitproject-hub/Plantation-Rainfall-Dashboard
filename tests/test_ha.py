"""High availability: API-only backend, health checks, graceful stop, shared sign-in
throttle (Redis), database failover recovery, the once-per-slot refresh scheduler and
the frontend's backend upstream (docs/HA-READINESS.md)."""

from __future__ import annotations

import http.client
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, time as clock, timedelta, timezone
from pathlib import Path

import pytest

from backend import config, dashboard_server, login_throttle, refresh_scheduler
from backend.database import db as database, init_db, repository
from backend.database.db import transaction

WIB = timezone(timedelta(hours=7))
UPSTREAM_SCRIPT = Path(__file__).resolve().parent.parent / "frontend" / "nginx" / "40-backend-upstream.sh"


# --- shared sign-in throttle ---------------------------------------------------------

class FakeRedis:
    """The few Redis commands the throttle uses, in memory (SET NX EX, INCR, GET, DELETE)."""

    def __init__(self):
        self.values, self.down = {}, False

    def _check(self):
        if self.down:
            raise ConnectionError("Redis is down")

    def get(self, key):
        self._check()
        return self.values.get(key)

    def delete(self, key):
        self._check()
        self.values.pop(key, None)

    def ping(self):
        self._check()
        return True

    def pipeline(self):
        redis, commands = self, []

        class Pipeline:
            def set(self, key, value, nx=False, ex=None):
                commands.append(("set", key, value, nx))

            def incr(self, key):
                commands.append(("incr", key))

            def execute(self):
                redis._check()
                for command in commands:
                    if command[0] == "set" and not (command[3] and command[1] in redis.values):
                        redis.values[command[1]] = str(command[2])
                    elif command[0] == "incr":
                        redis.values[command[1]] = str(int(redis.values.get(command[1], 0)) + 1)

        return Pipeline()


def test_nodes_sharing_redis_count_the_same_failures(monkeypatch):
    monkeypatch.setattr(login_throttle, "FAILED_LOGINS_PER_IP", 4)
    redis = FakeRedis()
    node_a = login_throttle.LoginThrottle(login_throttle.RedisCounter(redis, "t:"))
    node_b = login_throttle.LoginThrottle(login_throttle.RedisCounter(redis, "t:"))
    for node in (node_a, node_b, node_a, node_b):
        assert not node.blocked("10.0.0.9")
        node.failed("10.0.0.9")
    assert node_a.blocked("10.0.0.9") and node_b.blocked("10.0.0.9")
    assert not node_a.blocked("10.0.0.10")
    node_b.succeeded("10.0.0.9")
    assert not node_a.blocked("10.0.0.9")
    assert node_a.redis_status() == "ok"


def test_redis_down_falls_back_to_memory_and_is_retried(monkeypatch):
    monkeypatch.setattr(login_throttle, "FAILED_LOGINS_PER_IP", 2)
    redis = FakeRedis()
    throttle = login_throttle.LoginThrottle(login_throttle.RedisCounter(redis, "t:"))
    redis.down = True
    throttle.failed("10.0.0.9")  # no exception reaches the sign-in
    throttle.failed("10.0.0.9")
    assert throttle.blocked("10.0.0.9")  # counted in memory meanwhile
    assert throttle.redis_status() == "down"
    redis.down = False
    assert throttle.blocked("10.0.0.9")  # still on memory until the retry time
    monkeypatch.setattr(throttle, "_shared_down_until", 0.0)
    assert not throttle.blocked("10.0.0.9")  # Redis again: an empty Redis is fine


def test_without_redis_url_the_throttle_is_per_node(monkeypatch):
    monkeypatch.setattr(config, "REDIS_URL", "")
    throttle = login_throttle.from_config()
    assert throttle.shared is None and throttle.redis_status() == "off"


# --- scheduled refresh: once per slot across nodes -------------------------------------

def test_schedule_settings_are_parsed():
    assert refresh_scheduler.parse_times("12:00, 06:30,6:30") == [clock(6, 30), clock(12, 0)]
    assert refresh_scheduler.parse_times("") == []
    assert refresh_scheduler.parse_days("mon,TUE,saturday") == {0, 1, 5}
    with pytest.raises(config.ConfigError):
        refresh_scheduler.parse_times("6.30")
    with pytest.raises(config.ConfigError):
        refresh_scheduler.parse_days("mon,funday")


def test_due_slots_respect_days_and_the_catch_up_window():
    times, weekdays = [clock(6, 30), clock(12, 0)], {0, 1, 2, 3, 4, 5}
    monday_noon = datetime(2026, 12, 7, 12, 10, tzinfo=WIB)
    assert refresh_scheduler.due_slots(monday_noon, times, weekdays, timedelta(minutes=60)) == [
        datetime(2026, 12, 7, 12, 0, tzinfo=WIB)]
    assert refresh_scheduler.due_slots(monday_noon, times, weekdays, timedelta(hours=6)) == [
        datetime(2026, 12, 7, 6, 30, tzinfo=WIB), datetime(2026, 12, 7, 12, 0, tzinfo=WIB)]
    sunday = datetime(2026, 12, 6, 12, 5, tzinfo=WIB)
    assert refresh_scheduler.due_slots(sunday, times, weekdays, timedelta(minutes=60)) == []
    before = datetime(2026, 12, 7, 6, 29, tzinfo=WIB)
    assert refresh_scheduler.due_slots(before, times, weekdays, timedelta(minutes=60)) == []


def test_only_one_node_claims_a_slot(db):
    slot = datetime(2026, 12, 7, 6, 30, tzinfo=WIB)
    assert refresh_scheduler.claim(slot, "zone-a")
    assert not refresh_scheduler.claim(slot, "zone-b")
    assert not refresh_scheduler.claim(slot, "zone-a")


def test_a_dead_claim_is_taken_over_once_but_not_while_a_refresh_runs(db):
    slot = datetime(2026, 12, 7, 6, 30, tzinfo=WIB)
    assert refresh_scheduler.claim(slot, "zone-a")
    with transaction() as cursor:
        cursor.execute("UPDATE refresh_schedule_slot SET claimed_at = now() - interval '10 minutes'")
    with repository.refresh_lock():  # zone-a's refresh is still running
        assert not refresh_scheduler.claim(slot, "zone-b")
    assert refresh_scheduler.claim(slot, "zone-b")  # zone-a died: taken over
    with transaction() as cursor:
        cursor.execute("UPDATE refresh_schedule_slot SET claimed_at = now() - interval '10 minutes'")
    assert not refresh_scheduler.claim(slot, "zone-c")  # at most MAX_ATTEMPTS claims


def test_two_schedulers_run_a_due_slot_once(db):
    now = datetime.now().astimezone()
    slot_time = (now - timedelta(minutes=1)).time().replace(second=0, microsecond=0)
    every_day = set(range(7))
    command = [sys.executable, "-c", "raise SystemExit(0)"]
    nodes = [refresh_scheduler.RefreshScheduler([slot_time], every_day, timedelta(minutes=60), node=name,
                                                command=command) for name in ("zone-a", "zone-b")]
    results = {}
    threads = [threading.Thread(target=lambda n=node: results.__setitem__(n.node, n.tick())) for node in nodes]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(len(ran) for ran in results.values()) == [0, 1]
    with transaction() as cursor:
        cursor.execute("SELECT count(*), max(attempts), max(exit_code), bool_and(finished_at IS NOT NULL) "
                       "FROM refresh_schedule_slot")
        assert cursor.fetchone() == (1, 1, 0, True)
    assert all(node.tick() == [] for node in nodes)  # already done


def test_a_scheduler_stopped_mid_run_leaves_the_slot_open(db):
    now = datetime.now().astimezone()
    slot_time = (now - timedelta(minutes=1)).time().replace(second=0, microsecond=0)
    node = refresh_scheduler.RefreshScheduler([slot_time], set(range(7)), timedelta(minutes=60), node="zone-a",
                                              command=[sys.executable, "-c", "import time; time.sleep(30)"])
    runner = threading.Thread(target=node.tick)
    runner.start()
    deadline = time.monotonic() + 10
    while node.process is None and time.monotonic() < deadline:
        time.sleep(0.05)
    node.stop()
    runner.join(10)
    assert not runner.is_alive()
    with transaction() as cursor:
        cursor.execute("SELECT finished_at FROM refresh_schedule_slot")
        assert cursor.fetchone() == (None,)  # another node may take it over


def test_scheduler_is_off_without_refresh_times(monkeypatch):
    monkeypatch.setattr(config, "REFRESH_TIMES", "")
    assert refresh_scheduler.from_config() is None


# --- database failover ----------------------------------------------------------------

def test_the_next_request_after_killed_sessions_works(db, monkeypatch):
    monkeypatch.setattr(database, "POOL_PING_AFTER_SECONDS", 0)
    for _ in range(3):
        with transaction() as cursor:
            cursor.execute("SELECT 1")
    killer = database.connect()
    killer.autocommit = True
    with killer.cursor() as cursor:
        cursor.execute("SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
                       "WHERE application_name = 'plantation-rainfall' AND pid <> pg_backend_pid()")
    killer.close()
    with transaction() as cursor:  # the dead pooled connection is replaced, not used
        cursor.execute("SELECT 1")
        assert cursor.fetchone() == (1,)


# --- backend: API only, health, graceful stop -------------------------------------------

@pytest.fixture
def api_server(db, monkeypatch):
    init_db.apply_schema()
    monkeypatch.setattr(config, "BACKEND_API_ONLY", True)
    httpd = dashboard_server.DashboardServer(("127.0.0.1", 0), dashboard_server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd
    dashboard_server.READY.set()
    httpd.shutdown()
    httpd.server_close()


def request(server, method, path):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
    connection.request(method, path)
    response = connection.getresponse()
    body = response.read()
    connection.close()
    return response.status, body


def test_api_only_backend_answers_api_and_health_only(api_server):
    for path in ("/", "/dashboard.html", "/login.html", "/js/login.js", "/admin/users.html",
                 "/api/../dashboard.html", "/%61pi/x/../../login.html"):
        assert request(api_server, "GET", path)[0] == 404, path
    assert request(api_server, "HEAD", "/")[0] == 404
    assert request(api_server, "GET", "/api/me")[0] == 401
    assert request(api_server, "GET", "/inhouse/data/plantations.json")[0] == 401
    assert request(api_server, "GET", "/health/live") == (200, b'{"status":"live"}')
    status, body = request(api_server, "GET", "/health/ready")
    assert status == 200 and b'"ready"' in body and b'"redis":"off"' in body
    assert request(api_server, "HEAD", "/health/ready") == (200, b"")
    assert request(api_server, "GET", "/api/health")[0] == 200  # kept for the old checks


def test_pages_are_still_served_when_not_api_only(db, monkeypatch):
    monkeypatch.setattr(config, "BACKEND_API_ONLY", False)
    assert not dashboard_server.outside_api("/dashboard.html")
    monkeypatch.setattr(config, "BACKEND_API_ONLY", True)
    assert dashboard_server.outside_api("/dashboard.html")
    assert not dashboard_server.outside_api("/API/me")


def test_graceful_stop_fails_readiness_then_finishes_in_flight_requests(api_server, monkeypatch):
    monkeypatch.setattr(dashboard_server, "DRAIN_SECONDS", 0.5)
    started = threading.Event()

    def slow_live(handler):
        started.set()
        time.sleep(1.5)
        handler.send_json(200, {"status": "live"})

    monkeypatch.setattr(dashboard_server.Handler, "send_live", slow_live)
    results = []
    slow = threading.Thread(target=lambda: results.append(request(api_server, "GET", "/health/live")))
    slow.start()
    assert started.wait(5)

    class Scheduler:
        stopped = False

        def stop(self):
            self.stopped = True

    scheduler = Scheduler()
    stopper = threading.Thread(target=dashboard_server.graceful_stop, args=(api_server, scheduler, 10))
    stopper.start()
    time.sleep(0.2)
    status, body = request(api_server, "GET", "/health/ready")
    assert status == 503 and b"stopping" in body  # the load balancer stops sending traffic
    stopper.join(15)
    slow.join(5)
    assert results == [(200, b'{"status":"live"}')]  # the in-flight request finished
    assert scheduler.stopped and api_server.in_flight == 0


# --- frontend: backend upstream written at container start -------------------------------

def run_upstream_script(tmp_path, **env):
    shell = shutil.which("sh") or shutil.which("bash")
    if not shell:
        pytest.skip("no POSIX shell")
    out = tmp_path / "00-backend.conf"
    environment = {k: v for k, v in os.environ.items() if k not in (
        "BACKEND_SERVERS", "BACKEND_URL", "TRUSTED_PROXY_CIDR", "REAL_IP_HEADER", "BACKEND_KEEPALIVE_TIMEOUT")}
    environment.update(env, UPSTREAM_CONF=str(out))
    result = subprocess.run([shell, str(UPSTREAM_SCRIPT)], env=environment, capture_output=True, text=True)
    return result, (out.read_text() if out.exists() else "")


def test_upstream_lists_both_zones_and_trusts_the_alb(tmp_path):
    result, conf = run_upstream_script(
        tmp_path, BACKEND_SERVERS="172.28.92.68:15070, 172.28.103.207:15070", BACKEND_URL="http://backend:8000",
        TRUSTED_PROXY_CIDR="172.28.80.0/20,172.28.96.0/20", REAL_IP_HEADER="X-Forwarded-For")
    assert result.returncode == 0, result.stderr
    assert "server 172.28.92.68:15070;" in conf and "server 172.28.103.207:15070;" in conf
    assert "backend:8000" not in conf
    assert "keepalive_timeout 10s;" in conf
    assert "set_real_ip_from 172.28.80.0/20;" in conf and "set_real_ip_from 172.28.96.0/20;" in conf
    assert "real_ip_header X-Forwarded-For;" in conf


def test_upstream_falls_back_to_the_single_backend_url(tmp_path):
    result, conf = run_upstream_script(tmp_path, BACKEND_URL="http://172.28.80.51:5070")
    assert result.returncode == 0, result.stderr
    assert "server 172.28.80.51:5070;" in conf
    assert "set_real_ip_from 127.0.0.1/32;" in conf and "real_ip_header X-Real-IP;" in conf
    result, _ = run_upstream_script(tmp_path, BACKEND_URL="https://backend:8443")
    assert result.returncode != 0

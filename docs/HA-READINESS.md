# Plantation Rainfall — HA, API Gateway and Redis readiness

Applies *HA, API GW, Redis & DRC — Application Team Guideline v4* (1 Dec 2026) to this app.
Code and deploy files are on branch `restructure/production-layout` (to merge into `SIT`).
Every change sits behind a setting whose default is today's behaviour, so the current
production (`deploy/production/`, host cron) keeps running unchanged until cutover.

| | |
| --- | --- |
| Exposure class | `kpndomain.com` — internal only (office / VPN) |
| Guideline verdict | Config only, effort S — **confirmed**, with the additions in section 1 |
| API Gateway routes | **None**: nothing outside calls this app (section 5) |
| Redis | Optional, for one thing: the failed sign-in throttle shared by all nodes (section 6) |
| Shared files (D2, Synology) | **Not needed**: no uploads or shared files, so the Synology route does not block this app |
| Zone B | FE `172.28.96.50`, BE `172.28.96.51` |

---

## 1. Review of the gap analysis for this app

The verdict (*Config only — host cron refresh.sh into a locked job*) is right in size but
incomplete in content. Reading the code against R1–R10 found these points:

**What the guideline got right, or already holds**

1. *Sessions, sign-in state and caches need no work.* Sessions are server-side in PostgreSQL
   (`app_session`), Hub sign-in state too (`sso_login_request`), and the in-memory response
   caches are keyed on `data_version` rows in PostgreSQL, so every node rebuilds on the same
   signal (R4 "caches checked against a shared version"). The gap analysis could say so: it
   tells the team there is no session migration to plan.
2. *The refresh was already locked.* `backend/update_dashboard_data.py` holds a PostgreSQL
   advisory lock for the whole run; a second run exits with code 75. "Into a locked job" was
   half done. What was missing is the **trigger**: host cron on one server, written in server
   time (the BE server clock is Asia/Shanghai, so the lines say 07:30/13:00 for 06:30/12:00
   WIB), set up by hand, and invisible to a fresh node (R9). On two nodes the lock alone
   stops overlap, but not a second run once the first has finished or failed fast.

**What the gap analysis missed**

3. *Two fixed IPs (R8).* Production pins `dwshub.kpndomain.com` to `172.28.80.50` with
   `extra_hosts`, and the frontend reaches the backend at `http://172.28.80.51:5070`. Both
   break in Zone B. The Hub name must resolve through internal DNS on every BE server.
   Note: the DWS Hub itself is served from the Zone A frontend server, so if Zone A is lost,
   Hub SSO is lost for every app; the local break-glass sign-in (`LOCAL_LOGIN_ENABLED=true`)
   must stay on.
4. *The backend also served pages (R3).* It is a `SimpleHTTPRequestHandler`; in the image the
   pages are absent, but `/` still answered `302` and every page path went through sign-in
   logic. The R3 check ("anything but 404 fails") failed.
5. *One piece of in-process state (R4):* the per-address failed sign-in throttle was a dict in
   memory, so two nodes allowed twice the attempts. This is the app's one real use for Redis.
6. *No health endpoints or graceful stop.* There was `/api/health` only, and `docker stop`
   killed requests mid-flight (daemon threads).
7. *First request after a DB failover failed.* The pool dropped a dead connection only after
   a request had failed on it, so after an RDS failover each node returned up to
   `DATABASE_POOL_SIZE` errors.
8. *Real client IP behind the ALB.* The frontend trusted `X-Real-IP` from `0.0.0.0/0`, which
   was safe only because it listened on `127.0.0.1`. The ALB sends `X-Forwarded-For`, from
   two address ranges. Carrying the old setting into HA would let anyone fake their address
   and dodge the sign-in throttle.
9. *Outbound allow-lists (D7).* The refresh calls Syncera (SAP rainfall) and Open-Meteo.
   Zone B leaves through a different SNAT address. **Ask the Syncera owner whether they
   allow-list source IPs before a refresh runs from Zone B.**
10. *Syncera's rate limit is shared.* Syncera refuses more than ~6 requests a minute per
    client. A pilot refresh during a production refresh would make both fail with 429s, so the
    pilot runs with the schedule off.
11. *Connection budget.* 2 servers × 2 containers × `DATABASE_POOL_SIZE=10` + refresh = 42
    connections on an RDS instance other apps share. `python -m backend.ha_check` reports the
    instance limit.

**Points on the topology and the guideline itself**

12. The topology drawing labels vSwitch Zone B `172.28.96.0/20` but the Zone B servers
    `172.31.96.50/.51`; the guideline and the server list say `172.28.96.50/.51`. The drawing
    also still shows *ALB → backend* and *API Gateway → backend* paths that v4 dropped.
    Update the drawing so teams do not copy the old paths.
13. Redis in the topology sits in every app's path. For this app it should not: moving
    sessions to Redis would add a failure domain and a re-login on every DR failover (D6),
    for no gain over PostgreSQL. Keep Redis a cache here.

---

## 2. Readiness rules R1–R10

| # | Rule | Before | Now | Evidence / setting |
| --- | --- | --- | --- | --- |
| R1 | No TLS in the app; proxy headers only from known hops | No TLS in app. FE trusted `X-Real-IP` from `0.0.0.0/0` | PASS | FE: `TRUSTED_PROXY_CIDR` (list), `REAL_IP_HEADER=X-Forwarded-For`; BE: `TRUST_PROXY_HEADERS=true` with BE ports open only to the ALB |
| R2 | Same FE image on both nodes; no FE state | `container_name`, host-IP port binds | PASS | `deploy/ha/docker-compose.frontend.yml` (identical on both nodes) |
| R3 | BE = `/api` + health only; FE forwards to both BEs | BE served `/`, single `BACKEND_URL` IP | PASS | `BACKEND_API_ONLY=true`; FE `BACKEND_SERVERS` (both ALB zone addresses), retry on the other |
| R4 | No session/cache/file in process memory or local disk | Sign-in throttle in memory | PASS | `REDIS_URL` (shared throttle); sessions in PostgreSQL; caches keyed on `data_version` |
| R5 | Every job runs once | Lock existed; host cron on one server | PASS | `REFRESH_TIMES` + `refresh_schedule_slot` (one claim per slot) + advisory lock |
| R6 | Redis from env; survives failover and an empty Redis | No Redis | PASS | `REDIS_URL` (`rediss://` for TLS); Redis down/empty → sign-in works, throttle falls back to memory |
| R7 | DB by name, TLS, reconnect after failover, migrations once | No failover recovery | PASS | Pool pings idle connections and drops all on failure; `DATABASE_SSLMODE`, `DATABASE_SSLROOTCERT`; schema step once in `release.sh` |
| R8 | No fixed IPs; Docker networks outside VPC ranges | `extra_hosts` Hub IP, BE IP, default Docker network | PASS | DNS names only; `RAINFALL_SUBNET` pinned (proposed `192.168.253.0/24`) |
| R9 | Starts from image + env alone | Host cron, settings in the checkout | PASS | Settings in `/opt/plantation-rainfall/`; schema step idempotent; schedule in the image |
| R10 | Staging = production images and env names | Separate compose per environment | PASS | One compose pair in `deploy/ha/`; env files with the same keys |

Also required by the guideline:

| Item | Implementation |
| --- | --- |
| FE health | `GET`/`HEAD /health` → 200 (nginx only; `/healthz` kept) |
| BE health | `/health/live` (process up), `/health/ready` (database answers, not stopping; 503 otherwise; Redis reported, never fatal) |
| Graceful stop | SIGTERM → readiness 503 at once, keep serving 5 s, close the listener, finish in-flight requests, stop the scheduler (its running refresh is ended so another node can take the slot), close the pool, exit within `SHUTDOWN_GRACE_SECONDS` (20 s; compose allows 30 s) |
| Connection budget | `DATABASE_POOL_SIZE` per container; `ha_check` compares with `max_connections` |
| Weak secrets | Not applicable: no JWT or session signing secret (sessions are random tokens, hashed in PostgreSQL) |
| Keep-alive | FE → ALB idle keep-alive 10 s (`BACKEND_KEEPALIVE_TIMEOUT`), below the ALB's 75 s |

---

## 3. Inventory (step 1 deliverable for the HA lead)

**Hostnames** (all in env; send to Infra)

| Name | Used for |
| --- | --- |
| `plantation-rainfall.kpndomain.com` | Users (ALB listener rule `plantation-rainfall-web`) |
| `plantation-rainfall-pilot.kpndomain.com` | ALB onboarding test name (hosts line only) |
| `http://plantation-rainfall.kpndomain.com/api/sso/callback` | Hub redirect URI (unchanged at cutover) |
| `dwshub.kpndomain.com` | OIDC discovery/token/JWKS from the BE; Hub SDK script in browsers |
| ApsaraDB RDS PostgreSQL host (`*.pgsql.ap-southeast-5.rds.aliyuncs.com`) | Database |
| ApsaraDB for Redis host | Shared sign-in throttle (to be created) |
| `syncera.gamasap.com` | SAP rainfall (outbound HTTPS, read only) |
| `api.open-meteo.com`, `archive-api.open-meteo.com` | Weather data (outbound HTTPS) |

**Ports** (PROPOSED: confirm in the Infra register before first start)

| Where | Today | HA |
| --- | --- | --- |
| FE server, ALB server group `plantation-rainfall-web` | `127.0.0.1:3070` behind host nginx :80 | `3071` (pilot `8071`) |
| BE server, two containers per server | `5070` | `5071`, `5072` (pilot `15071`, `15072`) |
| ALB internal listener (frontend-only) | — | `15070` → server group `plantation-rainfall-api` |
| Docker subnet per server | default (172.x) | `192.168.253.0/24` |

**Jobs:** data refresh 06:30 and 12:00 WIB, Monday–Saturday (13 min; 25 min on the first
refresh of a month and weekly), now `REFRESH_TIMES=06:30,12:00`. The cache warmer runs on every
node but only reads (no writes, no outside calls).

**Files:** none shared. The estate workbook is in the image; `WORK_DIR` is scratch for one refresh.

**Callers:** browsers only. **Outbound:** RDS, Redis, DWS Hub, Syncera, Open-Meteo.

---

## 4. Settings added (all default to today's behaviour)

| Setting | Where | Default | HA value |
| --- | --- | --- | --- |
| `BACKEND_API_ONLY` | BE | `false` | `true` (set by `deploy/ha/docker-compose.backend.yml`) |
| `SHUTDOWN_GRACE_SECONDS` | BE | `20` | `20` |
| `REDIS_URL`, `REDIS_KEY_PREFIX` | BE | empty (off) | `rediss://:<password>@<redis host>:6379/0` |
| `REFRESH_TIMES`, `REFRESH_DAYS`, `REFRESH_CATCH_UP_MINUTES` | BE | empty (off), mon–sat, 60 | `06:30,12:00` (pilot: empty) |
| `DATABASE_SSLROOTCERT` | BE | empty | ApsaraDB CA file for `verify-ca` (optional) |
| `BACKEND_SERVERS` | FE | empty (use `BACKEND_URL`) | ALB internal listener, both zones |
| `TRUSTED_PROXY_CIDR` (now a list), `REAL_IP_HEADER` | FE | `127.0.0.1/32`, `X-Real-IP` | `172.28.80.0/20,172.28.96.0/20`, `X-Forwarded-For` |
| `BACKEND_KEEPALIVE_TIMEOUT` | FE | `10s` | `10s` |

New database table: `refresh_schedule_slot` (created by `init_db`).

---

## 5. API Gateway

Route inventory: every route is called by this app's own frontend (`/api/*`, `/inhouse/data/*`,
`/api/auth/check` from nginx) or by load balancer probes (`/health/*`). No external system,
partner or other app calls this backend. **Candidate routes for the API Gateway: none.**
Nothing to configure when Infra builds it (D11).

---

## 6. Redis

Used for the failed sign-in throttle only (20 failures per address per 10 minutes, shared by all
nodes). Keys: `<REDIS_KEY_PREFIX>login-failures:<address>`, each with a 10-minute expiry, so the
data is small and disposable. Commands used: GET, SET NX EX, INCR, DEL, PING (Redis 5.0+).

- Redis down, failing over, or empty: sign-in works; each node counts in memory until Redis
  answers again (retried every 30 s). Redis never makes a node unready.
- DR (D6): nothing to copy; a fresh Redis is fine.
- Pilot: its own Redis, or the staging Redis with `REDIS_KEY_PREFIX=plantation-rainfall-pilot:`.

Sessions deliberately stay in PostgreSQL (section 1, point 13).

---

## 7. Two-node test (step 3 gate) — done locally

`deploy/ha/local-test/run.sh` builds both images and starts PostgreSQL, Redis, two API-only
backends and the frontend on the pinned subnet, then checks: API-only 404s, health checks, one
session on both nodes, the shared throttle across nodes, sign-in with Redis stopped, the first
request after killed DB sessions, 80 requests while one backend stops, stop time under 25 s,
and the scheduled refresh claimed by exactly one node. Remove it with `run.sh down`.

Result on 3 Dec 2026 (Docker Desktop, subnet `192.168.253.0/24`): **all checks passed** —
80 of 80 requests succeeded while backend-1 stopped; backend-2 stopped in 8 s; the 12:30 slot
was claimed once (`attempts = 1`) and run by backend-1 only, also after both nodes restarted;
the session made through the frontend worked on both nodes; 20 failures split over both nodes
blocked the address on both; sign-in worked with Redis stopped; the first request after
`pg_terminate_backend` answered 200 on both nodes. `ha_check` passed everything except the two
expected local R7 lines (the local PostgreSQL has no TLS).

---

## 8. Zone B pilot runbook

The pilot runs this branch on the Zone B servers, cut off from production: its own database
copy on the staging RDS, its own Redis prefix, SSO and Hub SDK off, schedule off.
Settings live in `/opt/plantation-rainfall-pilot/`; the code in `/opt/plantation-rainfall-src`.

### 8.1 [Zone B BE 172.28.96.51] and [Zone B FE 172.28.96.50] — server is clean

```bash
docker ps -a ; crontab -l ; systemctl is-active nginx
```
Anything copied from Zone A (production containers, cron lines, host nginx sites) is stopped
and removed by Infra before you continue.

### 8.2 [both Zone B servers] — code and settings

```bash
sudo mkdir -p /opt/plantation-rainfall-pilot && sudo chown "$USER" /opt/plantation-rainfall-pilot
git clone git@github-plantrainfall:dwsitproject-hub/Plantation-Rainfall-Dashboard.git /opt/plantation-rainfall-src
cd /opt/plantation-rainfall-src && git checkout SIT
cp deploy/ha/compose.env.example /opt/plantation-rainfall-pilot/compose.env
# BE server:
cp deploy/ha/backend.env.example /opt/plantation-rainfall-pilot/backend.env
# FE server:
cp deploy/ha/frontend.env.example /opt/plantation-rainfall-pilot/frontend.env
chmod 600 /opt/plantation-rainfall-pilot/*.env
```

Pilot values (`compose.env`): `RAINFALL_SETTINGS_DIR=/opt/plantation-rainfall-pilot`,
`COMPOSE_PROJECT_NAME=plantation-rainfall-pilot-be` (FE: `-pilot-fe`),
`BACKEND_PORT_1=15071`, `BACKEND_PORT_2=15072`, `FRONTEND_PORT=8071`, `RAINFALL_SUBNET` from the register.

Pilot values (`backend.env`): staging RDS host, `DATABASE_NAME=plantation_rainfall_pilot`,
`REDIS_KEY_PREFIX=plantation-rainfall-pilot:`, `REFRESH_TIMES=` (empty), `SSO_ENABLED=false`,
`HUB_SDK_APP_KEY=` (empty), `DASHBOARD_PUBLIC_URL=http://plantation-rainfall-pilot.kpndomain.com/`.

Pilot values (`frontend.env`): for the isolated test before the ALB exists, point at the Zone B
backend containers directly: `BACKEND_SERVERS=172.28.96.51:15071,172.28.96.51:15072`,
`TRUSTED_PROXY_CIDR=127.0.0.1/32`, `REAL_IP_HEADER=X-Real-IP`. Switch to the ALB internal
listener addresses in step 9.

### 8.3 [both Zone B servers] — pre-flight

```bash
cd /opt/plantation-rainfall-src
RAINFALL_SETTINGS_DIR=/opt/plantation-rainfall-pilot bash deploy/ha/preflight.sh be   # BE server
RAINFALL_SETTINGS_DIR=/opt/plantation-rainfall-pilot bash deploy/ha/preflight.sh fe   # FE server
```
Every line PASS before continuing. Typical FAILs: RDS/Redis whitelist missing `172.28.96.51`,
no Internet (SNAT), Hub name not resolving (only matters with SSO on), subnet clash.

### 8.4 [Zone B BE] — database copy

Create the empty database `plantation_rainfall_pilot` on the staging RDS (owner `rainfall_app`),
then fill `/opt/plantation-rainfall-pilot/copy-db.env` (see the head of `deploy/ha/copy-db.sh`):

```bash
RAINFALL_SETTINGS_DIR=/opt/plantation-rainfall-pilot bash deploy/ha/copy-db.sh
```

### 8.5 [Zone B BE] then [Zone B FE] — release

```bash
RAINFALL_SETTINGS_DIR=/opt/plantation-rainfall-pilot bash deploy/ha/release.sh be SIT
RAINFALL_SETTINGS_DIR=/opt/plantation-rainfall-pilot deploy/ha/dc.sh be run --rm -it backend-1 python -m backend.auth.create_admin
RAINFALL_SETTINGS_DIR=/opt/plantation-rainfall-pilot bash deploy/ha/release.sh fe SIT
```

### 8.6 [Zone B BE] — checks (keep the output for the write-up)

```bash
RAINFALL_SETTINGS_DIR=/opt/plantation-rainfall-pilot deploy/ha/dc.sh be exec -T backend-1 \
    python -m backend.ha_check --nodes http://backend-1:8000,http://backend-2:8000
```

Failover, from the FE server (sign in first in a browser through an SSH tunnel, or use the
`/api/health` route, which needs no session):

```bash
for i in $(seq 1 80); do curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8071/api/health; sleep 0.2; done | sort | uniq -c
# meanwhile on the BE server:  deploy/ha/dc.sh be stop backend-1   (then start it again)
```
Expected: `80 200`. DB drop: on the staging RDS run
`SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = 'plantation_rainfall_pilot'`,
then the next request still answers 200.

One manual refresh to prove the job (outside production refresh times, 06:30/12:00 WIB):

```bash
RAINFALL_SETTINGS_DIR=/opt/plantation-rainfall-pilot deploy/ha/dc.sh be run --rm -T backend-1 python -m backend.update_dashboard_data
```

### 8.7 Clean up after the pilot

Drop `plantation_rainfall_pilot`, `deploy/ha/dc.sh be down` / `fe down`, delete
`/opt/plantation-rainfall-pilot/`, and the Redis keys `plantation-rainfall-pilot:*`.

---

## 9. ALB onboarding (values for Infra)

| Item | Setting |
| --- | --- |
| Server group `plantation-rainfall-web` | FE servers `172.28.80.50` and `172.28.96.50`, port `3071` (pilot `8071`). HEAD `/health`, expect `http_2xx`. Timeout 2 s, interval 2 s, healthy/unhealthy thresholds 2. Draining 30 s. No session persistence (sessions are in PostgreSQL) |
| Listener rule on HTTP:80 | `plantation-rainfall.kpndomain.com` (pilot: `plantation-rainfall-pilot.kpndomain.com`) → `plantation-rainfall-web` |
| Internal listener | HTTP `15070`, frontend-only → server group `plantation-rainfall-api`: `172.28.80.51:5071`, `:5072`, `172.28.96.51:5071`, `:5072` (pilot `172.28.96.51:15071`, `:15072`). GET `/health/ready`, same 2/2/2/2, draining 30 s. Request timeout 120 s, idle timeout 75 s |
| Frontend setting | `BACKEND_SERVERS=172.28.92.68:15070,172.28.103.207:15070`, `TRUSTED_PROXY_CIDR=172.28.80.0/20,172.28.96.0/20`, `REAL_IP_HEADER=X-Forwarded-For` |
| Security groups | FE port from `172.28.80.0/20`, `172.28.96.0/20` only. BE ports from the ALB's addresses only (they are trusted for the visitor address). ALB group: Allow `15070` from each FE server (priority 1), Deny `15070` from `0.0.0.0/0` (priority 100) |
| Whitelists | RDS and Redis: `172.28.80.51` and `172.28.96.51` |
| DNS | `dwshub.kpndomain.com` resolvable on both BE servers (replaces the `extra_hosts` pin) |
| TLS | Not on the app. When HTTPS arrives on the WAF/ALB, set `SESSION_COOKIE_SECURE=true` and the `https://` redirect URI in the Hub |

Proof (from the office): hosts line `172.28.92.68 plantation-rainfall-pilot.kpndomain.com`; the
server group shows both FEs healthy; 40 requests to `/?albtest=N` split across both FE access
logs (`deploy/ha/dc.sh fe logs frontend | grep -c albtest`); stop one FE and the app still loads.

---

## 10. Production cutover (in an agreed window)

1. [BE Zone A `172.28.80.51`] and [BE Zone B `172.28.96.51`]: settings in
   `/opt/plantation-rainfall/` (production values; `REFRESH_TIMES` **empty for now**),
   `preflight.sh be`, then `release.sh be <tag>` on Zone A and `release.sh be <tag> --no-migrate`
   on Zone B. The old `5070` backend keeps serving users.
2. [FE Zone A `172.28.80.50`] and [FE Zone B `172.28.96.50`]: `preflight.sh fe`, `release.sh fe <tag>`
   on each. The old `127.0.0.1:3070` frontend and host nginx site keep serving users.
3. Infra adds both FEs to `plantation-rainfall-web` and points `plantation-rainfall.kpndomain.com`
   at the ALB rule instead of the host nginx.
4. Same window, on Zone A BE: remove the refresh cron line (`crontab -e`), then set
   `REFRESH_TIMES=06:30,12:00` in `backend.env` on **both** BE servers and recreate the
   containers one at a time: `deploy/ha/dc.sh be up -d --force-recreate backend-1`, wait until
   `dc.sh be ps` shows it healthy, then the same for `backend-2`.
5. Gate: stop one FE and one BE — the app still works; the next refresh ran once
   (`SELECT * FROM rainfall.refresh_schedule_slot ORDER BY slot DESC LIMIT 3`).

**Rollback:** Infra points the hostname back at the host nginx; the old containers were never
stopped. Restore the cron line if it was removed.

**Step 7, after a stable week:** stop and remove the old `deploy/production/` containers (FE
`3070`, BE `5070`), the host nginx site `plantation-rainfall.conf`, the `extra_hosts` pin and
the refresh cron line, and close port `5070` in the security group.

---

## 11. Open items

| Item | Owner | Blocks |
| --- | --- | --- |
| Confirm ports `3071`, `5071/5072`, `15070` (pilot `8071`, `15071/15072`) and subnet `192.168.253.0/24` in the register | Infra | Pilot |
| ApsaraDB for Redis instance (or staging Redis for the pilot) and whitelist | Infra | R6 in production (app works without it) |
| Internal DNS for `dwshub.kpndomain.com` on Zone B | Infra / Network | SSO from Zone B |
| Syncera source-IP allow-list for the Zone B SNAT address | App owner with Syncera | Refresh from Zone B |
| RDS whitelist `172.28.96.51`; check `max_connections` against 42 | Infra | Pilot |
| Topology drawing: Zone B addresses and v4 traffic paths | HA lead | Documentation |

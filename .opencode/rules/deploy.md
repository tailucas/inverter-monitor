---
globs:
  - 'Makefile'
  - 'Dockerfile'
  - 'docker-compose.yml'
  - 'config/**'
  - 'app/**'
keywords:
  - deploy
  - rollback
  - acer
  - ttyUSB0
---
# Deployment — building and shipping `inverter-monitor` with GitHub Actions

**Status: GitHub Actions CI and deploy workflows are committed and active on
the `master` branch.** The repo compose deliberately does not use compose
`secrets:`; runtime 1Password credentials come from the host `.env` (mode
`0600`). Verify the live stack with §6 before changing it.

Reference implementation: `tailucas/simple-app` (`.opencode/rules/github-actions.md`).
Runner facts: home-lab `.opencode/rules/github-runner.md`, `docs/ci-deploy.md`.
This file covers only what is different for **this** app.

## 1. What this application is

A **hardware-facing collector**. It speaks to an inverter/BMS over a **USB serial
device**, persists readings to SQLite, and exposes a Telegram bot (with Gemini
image analysis and Sonoff switch control) plus a Prometheus metrics endpoint.

Three consequences that shape deployment:

* it needs a **device node**, not just a port;
* it is a **long-running poller** — no HTTP request path to exercise;
* it runs a **Telegram polling bot**, which is a **singleton per bot token**.

## 2. Runtime contract

| Requirement | Detail |
|---|---|
| **Serial device** | `devices: ["/dev/ttyUSB0:/dev/ttyUSB0"]`. The host node is `crw-rw---- root:dialout`; the image adds `app` to `dialout` (`usermod -aG dialout app`). If the USB adapter re-enumerates as `/dev/ttyUSB1`, the container fails to start — that is a host problem, not an image problem. |
| **1Password Connect** | Runtime dependency: `Creds()` is used in `app/__main__.py`, `app/sonoff.py`, `app/telegram_bot.py`, `app/gemini_image.py`. The repo compose deliberately does not declare `secrets:`; the host `.env` (mode `0600`) supplies `OP_CONNECT_HOST=http://host.docker.internal:8082`, `OP_CONNECT_TOKEN` and `OP_VAULT`. |
| **Telegram token** | One poller only. Two containers with the same bot token produce `Conflict: terminated by other getUpdates request` and **both** stop responding. Never run a second copy for a canary, and never deploy this stack to `giada` as a spare. |
| **`BMS_SERIAL_PORT`** | Must match the container-side device path (`/dev/ttyUSB0`). |
| **`./data`** | See §3. |
| **Locale** | `LANG`/`LANGUAGE`/`LC_ALL` in `.env`. |

The build needs **no** secret (`uv sync --no-dev` + PyPI only), and this project
has **no Java**, so the Maven-`PATH` workaround is irrelevant.

## 3. `./data/` — what it is, and the rules

`/home/tai/inverter-monitor/data` (bind-mounted at `/data`, **284 KB** on
2026-11-27):

| Path | What it is |
|---|---|
| `gauge_all_20.db`, `gauge_all_21.db` | **One SQLite database per inverter** (`TABLESPACE_PATH`-style naming). The long-term history lives here. |
| `supervisord.log` | supervisord's own log (pid/log file target). |
| `cron-std{out,err}---supervisor-*.log` | cron program output captured by supervisord. |

Rules:

* The databases **grow continuously** (one row per sample). Treat them as state to
  preserve, not cache to clear — a deploy must never recreate `data/`.
* When you need a consistent copy, stop the stack first. Do not `cp` a live
  SQLite file that is being written.
* `data/` is gitignored and excluded by `.dockerignore`; it must never be sent to
  a CI runner.
* Ownership must stay uid 999 (`app`).

## 4. Current deployment (verified 2026-11-27, read-only)

| Fact | Value |
|---|---|
| Host / dir | `acer`, `/home/tai/inverter-monitor` |
| Container | `inverter-monitor-app-1`, image `tailucas/inverter-monitor`, up, `restarts=0` |
| Ports | 9401→9401 (metrics) |
| Devices | `/dev/ttyUSB0` (present on `acer`, `root:dialout`) |
| Image ref | `tailucas/inverter-monitor:latest` (`lab_image_inverter_monitor`) |
| Catalog | `ansible/vars/container_catalog.yml` → `inverter-monitor` |
| Secrets live | Host `.env` (mode `0600`) carries `OP_CONNECT_HOST=http://host.docker.internal:8082`, `OP_CONNECT_TOKEN` and `OP_VAULT`; compose `secrets:` is not used |
| Repo | `tailucas/inverter-monitor`, branch **`master`** |

## 5. What is specific to this project

1. **Branch is `master`, not `main`.**
2. **The deploy preflight must check the serial device**, or the failure is
   confusing (`error gathering device information while adding custom device`):
   ```bash
   test -c /dev/ttyUSB0 || { echo "::error::/dev/ttyUSB0 is missing"; exit 1; }
   ```
   `test -c` proves it is a character device; `-e` would accept a stale symlink.
3. **The device is briefly released during recreate.** `compose up -d` stops the
   old container before starting the new one, so the BMS serial handle closes and
   reopens. That is normal, but it means a deploy coincides with a short gap in
   readings — do not deploy while you are watching a live gauge.
4. **`build: network: host` is present** in the compose file. It is harmless on
   the Linux CI runner, but it is why a local build on a non-Linux Docker host
   can behave differently. Leave it unless you can prove the build works without
   it.
5. **There is no usable readiness endpoint.** Port 9401 is published and
   `docker-proxy` accepts connections, but `curl http://127.0.0.1:9401/metrics`
   returned **no response** on 2026-11-27, and the app's own log lines do not
   reach `docker logs` at all. So verification is supervisord-based (§6), exactly
   like `net-tool`.
6. **`ruff` and `mypy` are both clean** on `app/` (12 source files), so CI gates
   on both.
7. **`.python-version` is already `3.14`.**

## 6. Verifying a deploy

```bash
cid=$(docker compose ps -q app)
docker logs "$cid" 2>&1 | grep "success: app entered RUNNING state"
sleep 30
! docker logs "$cid" 2>&1 | grep -q "exited:"
docker inspect "$cid" --format '{{.State.Status}} restarts={{.RestartCount}}'
```

Why not something better:

* `/metrics` on 9401 accepts a TCP connection via `docker-proxy` but does not
  answer — it is a pre-existing condition of this stack, not a deploy signal.
* `log.info("Startup complete.")` exists (`app/__main__.py:2482`) but does not
  appear in `docker logs`, so it cannot be asserted here.
* `ss -ltn` is worthless: every published port is accepted whether or not the app
  is behind it.

`restarts=0` after the settle window is the strongest available local evidence;
the real confirmation is a reading appearing in a `gauge_all_*.db`, or a Telegram
reply.

## 7. If a host still has the pre-migration secrets layout

The repo contract is: `docker-compose.yml` has no `secrets:` block, and the host
`.env` carries `OP_CONNECT_HOST=http://host.docker.internal:8082`,
`OP_CONNECT_TOKEN` and `OP_VAULT` (mode `0600`). If a host still has the old
layout, migrate it in this order before deploying:

1. Ensure `/dev/ttyUSB0` exists as a character device and is mapped into the container.
2. Add the three `OP_*` values to the host `.env` (mode `0600`). Use the values already
   inside the running container at `/run/secrets/op_connect_token` and
   `/run/secrets/op_vault` without printing them.
3. Remove the `secrets:` block from the host compose so it mirrors the repo.
4. Prove it with `env -u OP_CONNECT_TOKEN -u OP_VAULT docker compose up -d --force-recreate`,
   then confirm the container stays up with `restarts=0` and a new row lands in
   `data/gauge_all_*.db`.
5. Only then allow `deploy.yml` to run.

## 8. Related documents

| Document | Why |
|---|---|
| `tailucas/simple-app` → `.opencode/rules/github-actions.md` | reference implementation and environment/1Password rules |
| `tailucas/net-tool` → `.opencode/rules/deploy.md` | the supervisord-based verification pattern this file reuses |
| home-lab → `docs/ci-deploy.md` | adoption checklist and ownership boundary |
| home-lab → `.opencode/rules/github-runner.md` | runner names, groups, labels, silent-failure pitfalls |
| home-lab → `.opencode/rules/hosts.md` | `/dev/ttyUSB0` is listed there as a stack prerequisite |

## Base image pinning

`Dockerfile` reads `FROM ghcr.io/tailucas/base-app:${BASE_TAG}` with
`ARG BASE_TAG=python`, so a bare `docker build` gets the Python-only toolchain.
CI and `make build` pass the tag from `.base-app-tag`, which makes a rebuild
reproducible: bump that file deliberately to take a new base image, and roll a bad
one back by restoring the previous line. The base publishes per-runtime variants
(`python`, `python-java`, `python-golang`, `golang`) as `:<variant>` and an
immutable `:<variant>-<commit sha>` (this project pins `:<python>-<commit sha>`),
and the package is public, so no registry credential is involved. Variants
provide toolchains only; they do not enable `RUN_JAVA_APP`/`RUN_GO_APP`.

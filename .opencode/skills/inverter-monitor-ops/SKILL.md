---
name: Inverter Monitor Ops
description: 'Use when operating or changing inverter-monitor (Deye/Sunsynk inverter + HinaESS BMS monitoring, MQTT load shedding, Sonoff switching and Telegram bot).'
---

# Inverter Monitor Ops

Read `.opencode/rules/{coding,deploy,logging,observability,telegram}.md` before changing code.

## Safe local checks

- `make test` — `uv run pytest tests/` (BMS decoder fixtures `tests/bmsdata1.bin` / `tests/bmsdata2.bin`, Sonoff payload vectors, load-alert logic, message formatters and Telegram helpers).
- `make lint` — `ruff format app tests`, `ruff check app tests`, `mypy app tests`.
- `make update` upgrades the lockfile and environment; run only when the user asks.
- `make configure` reads 1Password and rewrites `.env`; run only when the user asks, and never print `.env`.

## Hard operational rules

- **Telegram singleton:** never start a second copy/canary or deploy this stack to another host while the production bot is running. Two pollers on one token produce `Conflict: terminated by other getUpdates request` and both stop responding.
- **Hardware:** `/dev/ttyUSB0` must exist as a character device and be mapped into the container; `BMS_SERIAL_PORT` must match. If the adapter re-enumerates to `/dev/ttyUSB1`, that is a host problem.
- **Data:** `data/gauge_all_20.db` and `data/gauge_all_21.db` are per-inverter SQLite history. Never delete or recreate them; stop the stack before taking a consistent copy. Keep uid 999 ownership.
- **Metrics:** port `9401` is published; `/metrics` may accept TCP while the app is starting. `restarts=0` after the settle window plus a new row in a gauge DB (or a Telegram reply) is the strongest local evidence.
- Deployed on `acer` at `/home/tai/inverter-monitor`, branch `master`, via GitHub Actions.

## Runtime map

- `LoggerReader` polls the Deye/Sunsynk Wi-Fi logger (TCP 8899, chunked registers, CRC16-MODBUS) via `app/single_flight.py`; failures back off exponentially up to 60 s and never propagate.
- `BmsReader` consumes decoded frames from `SerialPortReader` (RS485 9600 8N1) and `app/bms_decoder.py`; heartbeat/count incidents go to PagerDuty.
- `WeatherReader` fetches OpenWeather data for the solar multiplier.
- `MqttSubscriber` evaluates load shedding (`load_shed`, `overcast`, `surplus_ration`, `battery_ration`; optional warn-only flags `load_shed_enabled`, `overcast_enabled`, `surplus_ration_enabled`, `battery_ration_enabled`) and controls MQTT switch banks plus `SonoffController` LAN devices (`shed_only` defaults true).
- Telegram commands: `/status`, `/history`, `/battery`, `/cell`, `/imagine`, `/startloadshed`, `/endloadshed`. The manual load-shed commands always work even when automatic conditions are warn-only.
- Bot fan-out details and command formatting are in `.opencode/rules/telegram.md`.

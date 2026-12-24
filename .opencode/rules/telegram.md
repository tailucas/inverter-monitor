---
globs:
  - 'app/bot.py'
  - 'app/telegram_bot.py'
  - 'app/image_prompts.py'
  - 'app/gemini_image.py'
  - 'app/__main__.py'
  - 'tests/test_bot*.py'
  - 'tests/test_telegram*.py'
  - 'tests/test_image_prompts.py'
  - 'tests/test_gemini_image.py'
keywords:
  - telegram
  - /status
  - /imagine
  - /startloadshed
---
# Telegram bot (inverter-monitor)

Follow the global `telegram-bot` rule for generic `python-telegram-bot` handler,
conversation and parse-mode conventions. This file records the project-specific
integration, notifications and command set.

> **Logging:** all logging in this project is structured (static message +
> `extra` fields). Interpolated log messages are banned — see
> `.opencode/rules/logging.md`.

---

## 1. Application Integration (`app/__main__.py` + `app/bot.py`)

Telegram support runs as an `AppThread` alongside the other workers — there
is no standalone bot process and no database bootstrap. In `main()`:

1. Validate credentials (`Creds().validate_creds()`) and reduce Sentry noise
   (`ignore_logger` on `telegram.ext.Updater`, `telegram.ext._updater`,
   `asyncio`).
2. Load configuration, field mappings, and telemetry clients before starting
   any thread.
3. Build `TelegramBot(creds_obj=..., inverter_query=logger_reader.query_now)`
   only when `is_flag_enabled("telegram-bot")`; otherwise log a structured
   WARNING that the bot is disabled.
4. Start the `AppThread`s in dependency order (EventProcessor first, then the
   load alert monitor, readers, MQTT subscriber, Telegram bot), then the
   nanny; park in `threads.interruptable_sleep.wait()` and shut down through
   `die()` / `tracing.shutdown()` / `zmq_term()` / `bye()`.

`TelegramBot` (`app/bot.py`) owns:

- a PULL socket bound to `inproc://telegram` (`URL_WORKER_TELEGRAM`) consumed
  by a background receiver thread, shared with the `EventProcessor` and
  `LoadAlertMonitor` fan-outs;
- its own `asyncio` event loop, `Application`, and a `terminator` thread that
  waits on `threads.interruptable_sleep` and stops the loop (see below);
- the bot token from `Creds` (`Telegram/<APP_NAME>/token`).

### Graceful Shutdown

Always include a `terminator` function wired to `threads.interruptable_sleep`:

```python
def terminator(loop: AbstractEventLoop) -> None:
    log.debug("asyncio loop terminator is ready.")
    threads.interruptable_sleep.wait()
    log.info(
        "Terminating asyncio loop",
        extra={"shutting_down": threads.shutting_down},
    )
    loop.stop()
```

### Imports from `tailucas_pylib`

```python
from tailucas_pylib import threads
from tailucas_pylib.threads import die, bye
from tailucas_pylib import APP_NAME, app_config, log
from tailucas_pylib.creds import Creds
```

`APP_NAME` is injected automatically by the pylib init system. Do NOT hardcode it.

---

## 2. Generic Telegram conventions

This bot uses plain `CommandHandler`s plus an echo `MessageHandler` today; the
`ConversationHandler` is only the `END` sentinel until a dialog is added. For
handler signatures, typing action, emoji, global error handling, multi-step
conversation wiring and parse-mode decisions, follow the global `telegram-bot`
rule. Project-specific transport/formatting choices:

- Default formatted replies use legacy `ParseMode.MARKDOWN` with
  `disable_web_page_preview=True`.
- Any `InlineKeyboardMarkup` uses `reply_html`; bot-initiated notifications use
  HTML.
- Photos/charts use plain captions.
- Every command is allowlisted and logs a structured INFO record.

---

## 5. Bot-Initiated Notifications (Fan-Out)

The bot also pushes unsolicited alerts to every allowlisted chat:

```
app/__main__.py producers              app/bot.py consumer
MqttSubscriber (switch_event) ─┐
                               ├─ ZMQ PUSH ─▶ PULL (inproc://telegram)
LoadAlertMonitor (load_alert) ─┘                 │ receiver thread
                                                 ▼
                                       queue.Queue (thread-safe)
                                                 ▼
                    asyncio dispatcher (post_init) ─▶ bot.send_message
```

Rules:

- Producers emit notification-only payloads: `{"switch_event": {...}}` and
  `{"load_alert": {...}}`. They are never exported as metrics.
- The receiver also caches the latest `weather` sample (`WeatherBuffer`) so
  `/status` can show the last cloudiness reading, and the latest switch-bank
  stats (`SwitchStatsBuffer`) so `/imagine` can show the active rationing
  reason.
- The receiver thread only parses ZMQ payloads and enqueues them; it never
  touches asyncio directly. `_enqueue_notification()` puts the payload on a
  `queue.Queue` and wakes the dispatcher with
  `loop.call_soon_threadsafe(event.set)`.
- The dispatcher task is created in PTB's `post_init` (after `initialize()`,
  before polling starts) with `asyncio.create_task` — `Application.create_task`
  would not await it because the application is not yet `running`. It drains
  the queue and sends to every `enabled_users_csv` user with
  `application.bot.send_message(chat_id=..., text=..., parse_mode=ParseMode.HTML)`,
  and is cancelled in PTB's `post_stop`.
- Notifications received before PTB is initialized are buffered in the queue
  and drained on start; a missed wake-up is recovered by the drain loop's
  periodic timeout.
- Message text is built by pure HTML formatters in `app/telegram_bot.py`
  (`build_notification_message`, `format_switch_event_message`,
  `format_load_warning_message`, `format_load_recovery_message`). Escape
  external strings with `html.escape`; never compose messages in the
  dispatcher.
- A formatter or per-user send failure must never kill the dispatcher: log it
  (structured fields only) and continue with the remaining users.
- Every ID in `enabled_users_csv` must have started the bot (`/start`) to
  receive bot-initiated notifications — Telegram forbids a bot from
  initiating a conversation with a user. A configured
  `[telegram] chat_room_id` (provisioned as `TELEGRAM_CHAT_ROOM_ID`; a group
  room the bot has joined) takes precedence over the per-user fan-out and
  avoids that restriction entirely; a blank or non-numeric room id logs a
  WARNING and falls back to the user list. The resolved destination is logged
  once at startup (`"Telegram notification destinations resolved"`).
  Permanent recipient failures (`Forbidden`, `BadRequest: chat not found`)
  log one actionable WARNING per recipient (with `chat_id`, `error_type`, and
  `error`) and mute that recipient for the remainder of the process;
  transient failures keep the full WARNING with traceback. One recipient must
  never abort the fan-out.
- Telegram rate limits (`RetryAfter`) defer the affected recipient with a
  bounded wait (at most 30 s) and retry the send once; a failed retry falls
  back to the transient-failure WARNING.
- Log only structured fields (`kind`, `reason`, `switch_banks`,
  `recipient_count`); never log the rendered message body.

---

## 6. Command Set & Patterns (inverter-monitor)

Current commands (registered as simple `CommandHandler`s in `app/bot.py`
`run()`):

- `/status` — live inverter query (via `logger_reader.query_now`) plus cached
  BMS and weather summaries. Cloudiness appears as a whole-number percentage
  with no space and no decimals (value wrapped in backticks; em dash when no
  weather sample has arrived yet).
- `/history [hours]` — power time-series chart (power queries only).
- `/battery [hours]` — battery time-series chart.
- `/cell [hours]` — per-cell voltages with a balancing recommendation
  (thresholds `CELL_BALANCED_MV` = 30 mV and `CELL_MONITOR_MV` = 80 mV in
  `app/telegram_bot.py`).
- `/imagine [material] [style]` — Gemini-generated picture of the inverter's
  current state. The composed prompt is replied to the user first (HTML
  `<pre>` block), then the image follows as a photo with a plain-text
  caption. `StyleConfig` presets (the style parameter's domain: medium
  sentence, designed lighting, camera, lens, palette, any quoted rendered
  text, and the image response format's aspect ratio and size) and the
  `DEFAULT_LOCATIONS` outdoor settings (plain strings, sky visible) live in
  `app/image_prompts.py`; the location is never user-selectable — one
  outdoor setting is picked at random (not labelled in the header or logs),
  and the style is the second argument overriding the random pick.
  Arguments are resolved by the pure `resolve_imagine_args`: both optional
  arguments are strict lowercase snake_case (Telegram splits on whitespace,
  so underscores join words); one token is the material unless it names a
  built-in style, two tokens are material then style, and the second token
  may be any other slug, which becomes a custom style whose words are
  passed to the image model with the default 4:5/1K response format
  (built-ins keep their own format). A location-like token is just a
  material, and unusable arguments come back as error codes the bot
  phrases (`too_many_args`, `invalid_material`, `invalid_style`). A
  material from
  `DEFAULT_MATERIALS` is picked at random whenever the user names none, so
  every picture keeps specific physical makeup, and the previous picture's
  style, location and material are excluded from the next rotation so
  consecutive pictures never repeat a choice. Prompts always state that the
  subject is outdoors
  with the sky visible, name the time of day (`dawn`, `morning`, `midday`,
  `afternoon`, `dusk`, `evening` — derived from the weather sample's
  `sunrise_epoch`/`sunset_epoch`) and describe the wind
  (`wind_speed_ms`/`wind_deg`/`wind_gust_ms`). Prompts fill the guide's
  formula (subject, action, location/context, composition, style) and stay
  inside the self-imposed `MAX_PROMPT_TOKENS`/`MAX_PROMPT_CHARS` budget.
  Prompts are token-counted by `app/gemini_image.py` before the request, and
  the client's own error message is relayed verbatim (plain text, never
  Markdown-parsed). The transient `404 Requested entity was not found` the
  Interactions API intermittently returns for a valid request is retried
  once (INFO `"Retrying Gemini image request after not-found error"`, after
  `IMAGE_REQUEST_RETRY_DELAY_SECONDS`); if that retry fails with any error,
  the failure is logged and relayed exactly like a first failure.
- `/startloadshed` — force load shedding now: the load-shed latch is forced
  active (restarting its cooldown clock) and the switch banks and Sonoff
  devices are switched off immediately. The shed holds through the cooldown
  and is self-extended by any above-threshold sample.
- `/endloadshed` — end load shedding now: the load-shed and overcast cooldown
  latches are reset, the switch banks are restored and Sonoff devices whose
  `shed_only` credential is false are enabled (shed-only devices stay off).
  A trip condition that is still live sheds again on the next sample, so the
  safety logic stays authoritative.

Both manual commands hand the request to the `MqttSubscriber` decision loop
through the thread-safe `switch_control` callable
(`MqttSubscriber.request_switch_command`, drained every loop iteration), so the
reply is immediate and the switch-event broadcast follows as a normal
notification.

Conventions:

- Every command logs an INFO record (`"Telegram command"` for allowlisted
  users, `"Ignoring user not in allowlist"` otherwise) carrying `command`,
  `chat_id`, `chat_type`, `chat_title`, and `user_id` — send any command in
  the target group to discover its chat ID for `TELEGRAM_CHAT_ROOM_ID`.
- Hours arguments parse through the shared `_parse_hours` helper (1–720,
  default `DEFAULT_HISTORY_HOURS`).
- Image generation also runs in `loop.run_in_executor(...)`, and the
  `typing` chat action is sent before both the prompt and the image are
  produced.
- Prometheus fetch + matplotlib rendering always run in
  `loop.run_in_executor(...)` so the asyncio loop stays responsive.
- Chart messages are photos with plain-text captions; the no-data
  and error paths reply with Markdown text.
- Prometheus series labels (e.g., `bms_addr`, `cell`) become DataFrame columns
  through `_to_df(..., use_labels=True)`; unlabeled queries key on the
  friendly metric name.

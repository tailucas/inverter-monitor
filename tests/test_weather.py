#!/usr/bin/env python
"""Unit tests for OpenWeather polling defaults and error sanitization."""

import importlib
import logging
from typing import Any

import pytest
import requests
from tailucas_pylib import APP_NAME, app_config

if not app_config.has_section("metrics"):
    app_config.add_section("metrics")
if not app_config.has_option("metrics", "debug_csv"):
    app_config.set("metrics", "debug_csv", "")
if not app_config.has_section("app"):
    app_config.add_section("app")
if not app_config.has_option("app", "paging_enabled"):
    app_config.set("app", "paging_enabled", "false")

app_module = importlib.import_module("app.__main__")


def test_default_weather_poll_interval_stays_within_daily_limit() -> None:
    interval = app_module.DEFAULT_WEATHER_POLL_INTERVAL_SECONDS
    assert interval == 120
    assert 86400 // interval == 720


def test_redact_query_parameters_redacts_all_values() -> None:
    text = (
        "Max retries exceeded with url: /data/2.5/weather"
        "?lat=-33.9&lon=18.4&appid=secret-value&units=metric"
    )
    redacted = app_module.redact_query_parameters(text)
    assert "secret-value" not in redacted
    assert "?lat=***&lon=***&appid=***&units=***" in redacted


def test_get_weather_data_logs_sanitized_timeout(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    secret = "test-openweather-key"
    error = requests.exceptions.ReadTimeout(
        "HTTPSConnectionPool(host='api.openweathermap.org', port=443): "
        "Read timed out. (read timeout=10) with url: "
        f"/data/2.5/weather?lat=-33.9&lon=18.4&appid={secret}&units=metric"
    )

    def fake_get(*args: Any, **kwargs: Any) -> Any:
        raise error

    monkeypatch.setattr(app_module.requests, "get", fake_get)
    reader = object.__new__(app_module.WeatherReader)
    reader.api_key = secret
    reader.lat = "-33.9"
    reader.lon = "18.4"

    with caplog.at_level(logging.WARNING, logger=APP_NAME):
        assert reader.get_weather_data() is None

    records = [
        record
        for record in caplog.records
        if record.getMessage() == "Problem getting weather data."
    ]
    assert len(records) == 1
    record: Any = records[0]
    assert record.error_type == "ReadTimeout"
    assert secret not in record.error
    assert "appid=***" in record.error
    assert record.exc_info is None
    assert secret not in caplog.text

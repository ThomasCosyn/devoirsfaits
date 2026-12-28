from __future__ import annotations

import importlib
import os
from contextlib import contextmanager

import pytest

import app.config as config


@contextmanager
def _model_environment(value: str | None):
    previous = os.environ.get("MISTRAL_MODEL")
    if value is None:
        os.environ.pop("MISTRAL_MODEL", None)
    else:
        os.environ["MISTRAL_MODEL"] = value
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("MISTRAL_MODEL", None)
        else:
            os.environ["MISTRAL_MODEL"] = previous
        importlib.reload(config)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("large4", "mistral-large-4"),
        (" FLASH ", "mistral-5-0-flash"),
        ("mistral-5-flash", "mistral-5-0-flash"),
        ("mistral-5-0-flash", "mistral-5-0-flash"),
        ("nano", "mistral-5-0-nano"),
        ("mistral-5-nano", "mistral-5-0-nano"),
        ("mistral-5-0-nano", "mistral-5-0-nano"),
        ("mistral-large-latest", "mistral-large-latest"),
        ("mistral-small-2603", "mistral-small-2603"),
        ("", "mistral-large-4"),
    ],
)
def test_resolve_mistral_model(value, expected):
    assert config._resolve_mistral_model(value) == expected


def test_settings_utilise_large4_par_defaut():
    with _model_environment(None):
        reloaded = importlib.reload(config)
        assert reloaded.settings.MISTRAL_MODEL == "mistral-large-4"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("flash", "mistral-5-0-flash"),
        ("nano", "mistral-5-0-nano"),
    ],
)
def test_settings_charge_les_nouveaux_modeles(value, expected):
    with _model_environment(value):
        reloaded = importlib.reload(config)
        assert reloaded.settings.MISTRAL_MODEL == expected

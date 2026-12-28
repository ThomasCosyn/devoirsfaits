from __future__ import annotations

import argparse
import asyncio
import json
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace

import langfuse
import openai
import pytest

from app import llm, tutor
from cli import manage


class FakeStream:
    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration


class FakeGeneration:
    def update(self, **kwargs):
        pass

    def end(self):
        pass


class FakeLangfuse:
    def __init__(self):
        self.observations = []

    def start_observation(self, **kwargs):
        self.observations.append(kwargs)
        return FakeGeneration()


class FakeAsyncClient:
    def __init__(self):
        self.calls = []
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self.create)
        )

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if kwargs.get("stream"):
            return FakeStream()
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=" transcription "))]
        )


def patch_async_client(monkeypatch, module, model):
    client = FakeAsyncClient()
    observations = FakeLangfuse()
    monkeypatch.setattr(module, "get_client", lambda: client)
    monkeypatch.setattr(module, "get_langfuse", lambda: observations)
    monkeypatch.setattr(module.settings, "MISTRAL_MODEL", model)
    monkeypatch.setattr(langfuse, "propagate_attributes", lambda **kwargs: nullcontext())
    return client, observations


def assert_temperature(kwargs, expected):
    if expected is None:
        assert "temperature" not in kwargs
    else:
        assert kwargs["temperature"] == expected


def assert_langfuse_parameters(observation, request):
    expected = {"max_tokens": request["max_tokens"]}
    if "temperature" in request:
        expected["temperature"] = request["temperature"]
    assert observation["model_parameters"] == expected


async def collect(stream):
    return [part async for part in stream]


@pytest.mark.parametrize(
    "model",
    [
        "mistral-5-flash",
        "mistral-5-0-flash",
        "mistral-5-nano",
        "mistral-5-0-nano",
        "mistral-5-1-flash",
        "MISTRAL-5-0-FLASH",
    ],
)
def test_mistral_5_family_omits_temperature(model):
    assert llm.mistral_completion_parameters(
        model, temperature=0.3, max_tokens=1500
    ) == {"max_tokens": 1500}


@pytest.mark.parametrize(
    "model",
    ["mistral-large-4", "mistral-large-latest", "mistral-small-2603", "custom-mistral-5-flash"],
)
def test_other_models_keep_temperature(model):
    assert llm.mistral_completion_parameters(
        model, temperature=0.3, max_tokens=1500
    ) == {"max_tokens": 1500, "temperature": 0.3}


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("mistral-5-0-flash", None),
        ("mistral-5-0-nano", None),
        ("mistral-large-4", 0),
    ],
)
def test_transcribe_image_adapts_temperature(monkeypatch, model, expected):
    client, _ = patch_async_client(monkeypatch, llm, model)

    result = asyncio.run(llm.transcribe_image("data:image/jpeg;base64,AAAA"))

    assert result == "transcription"
    assert len(client.calls) == 1
    request = client.calls[0]
    assert_temperature(request, expected)
    assert request["max_tokens"] == 600


@pytest.mark.parametrize(
    ("model", "expected"),
    [("mistral-5-0-flash", None), ("mistral-large-4", 0.3)],
)
def test_stream_chat_adapts_request_and_langfuse(monkeypatch, model, expected):
    client, observations = patch_async_client(monkeypatch, llm, model)

    asyncio.run(collect(llm.stream_chat(
        [],
        "contexte",
        session_id="session",
        user_id="user",
        tags=[],
        metadata={},
    )))

    assert len(client.calls) == 1
    request = client.calls[0]
    assert_temperature(request, expected)
    assert len(observations.observations) == 1
    assert_langfuse_parameters(observations.observations[0], request)


@pytest.mark.parametrize(
    ("model", "expected"),
    [("mistral-5-0-nano", None), ("mistral-large-4", 0.3)],
)
def test_tutor_stream_adapts_request_and_langfuse(monkeypatch, model, expected):
    client, observations = patch_async_client(monkeypatch, tutor, model)
    stream_fn = tutor.make_stream_fn(
        session_id="session",
        user_id="user",
        tags=[],
        metadata={},
    )

    asyncio.run(collect(stream_fn([{"role": "user", "content": "Bonjour"}])))

    assert len(client.calls) == 1
    request = client.calls[0]
    assert_temperature(request, expected)
    assert len(observations.observations) == 1
    assert_langfuse_parameters(observations.observations[0], request)


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("mistral-5-0-flash", None),
        ("mistral-5-0-nano", None),
        ("mistral-large-4", 0.2),
    ],
)
def test_gen_reponses_adapts_temperature(monkeypatch, model, expected):
    calls = []
    payload = {
        "reponse_finale": "$12$",
        "methode": "Algorithme d'Euclide",
        "etapes": ["Décomposer", "Conclure"],
        "statut": "brouillon",
    }
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload)))]
    )

    class FakeSyncClient:
        def __init__(self):
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=self.create)
            )

        def create(self, **kwargs):
            calls.append(kwargs)
            return response

    @contextmanager
    def fake_get_db():
        yield SimpleNamespace(execute=lambda *args: None)

    monkeypatch.setattr(openai, "OpenAI", lambda **kwargs: FakeSyncClient())
    monkeypatch.setattr(manage.settings, "MISTRAL_API_KEY", "test")
    monkeypatch.setattr(manage, "get_db", fake_get_db)
    monkeypatch.setattr(manage, "_reponse_rows", lambda *args: [{
        "id": 1,
        "slug": "exo-1",
        "niveau": "2nd",
        "niveau_nom": "2nd",
        "titre": "Exercice",
        "enonce": "Énoncé",
        "correction": "Correction",
        "reponse_finale": None,
        "methode": None,
        "etapes": None,
        "statut": None,
    }])

    manage.cmd_gen_reponses(argparse.Namespace(
        niveau=None,
        slug=None,
        force=True,
        limit=0,
        model=model,
        out=None,
    ))

    assert len(calls) == 1
    assert_temperature(calls[0], expected)
    assert calls[0]["max_tokens"] == 1200
    assert calls[0]["response_format"] == {"type": "json_object"}

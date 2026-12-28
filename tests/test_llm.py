"""Tests de app/llm.py : aucun message au contenu vide ne doit partir vers l'API
(l'API Mistral rejette ces requêtes en 400)."""
from __future__ import annotations

import asyncio

from app import llm


class _FakeStream:
    def __init__(self, chunks):
        self._chunks = chunks

    async def __aiter__(self):
        for c in self._chunks:
            yield c


class _FakeCompletions:
    def __init__(self):
        self.kwargs = None

    async def create(self, **kwargs):
        self.kwargs = kwargs
        delta = type("Delta", (), {"content": "réponse"})()
        choice = type("Choice", (), {"delta": delta})()
        chunk = type("Chunk", (), {"choices": [choice], "usage": None})()
        return _FakeStream([chunk])


class _FakeClient:
    def __init__(self):
        self.completions = _FakeCompletions()
        self.chat = type("Chat", (), {"completions": self.completions})()


def test_stream_chat_ecarte_les_messages_vides(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(llm, "get_client", lambda: client)
    monkeypatch.setattr(llm, "get_langfuse", lambda: None)
    history = [
        {"role": "user", "content": "Question"},
        {"role": "assistant", "content": ""},
        {"role": "user", "content": "Autre question"},
    ]

    async def consume():
        return [
            chunk
            async for chunk in llm.stream_chat(
                history, "contexte",
                session_id="s", user_id="u", tags=[], metadata={},
            )
        ]

    out = asyncio.run(consume())
    assert out == ["réponse"]
    envoyes = client.completions.kwargs["messages"]
    assert [m["content"] for m in envoyes[1:]] == ["Question", "Autre question"]

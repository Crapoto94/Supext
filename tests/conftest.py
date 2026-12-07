from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from supext.edge.app import create_app
from supext.edge.settings import EdgeSettings

TOKEN = "jeton-de-test"


class FakeDispatcher:
    def __init__(self) -> None:
        self.sent = []

    async def send(self, n):
        from supext.edge.notifiers import Delivery
        self.sent.append(n)
        return [Delivery(n.channel, t, True) for t in n.targets]


def make_settings(**overrides) -> EdgeSettings:
    data = {
        "database": "sqlite:///:memory:",
        "ingest_tokens": {"core-test": TOKEN},
        "heartbeat_timeout": 300,
        "contacts": [
            {"id": "a", "name": "Astreinte", "email": "a@example.fr", "phone": "+33600000000"},
            {"id": "d", "name": "Direction", "email": "d@example.fr"},
        ],
        "groups": {
            "astreinte": {"members": ["a"], "teams_webhook": "https://teams.example/hook"},
            "direction": {"members": ["d"]},
        },
        "rules": [{
            "name": "Sauvegardes",
            "match": {"category": "Sauvegardes", "min_status": "critical"},
            "steps": [
                {"after_minutes": 0, "groups": ["astreinte"], "channels": ["email", "teams"]},
                {"after_minutes": 30, "groups": ["direction"], "channels": ["email"]},
            ],
        }],
    }
    data.update(overrides)
    return EdgeSettings.model_validate(data)


@pytest.fixture
def dispatcher() -> FakeDispatcher:
    return FakeDispatcher()


@pytest.fixture
def app(dispatcher):
    return create_app(make_settings(), dispatcher=dispatcher, run_loop=False)


@pytest.fixture
def client(app) -> TestClient:
    with TestClient(app) as c:
        yield c

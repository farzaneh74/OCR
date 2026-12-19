"""The status page's endpoints: the IT specialist (superadmin) sees it, and can check now."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models.service_check import ServiceCheck
from app.services import health
from app.services.health import Service

pytestmark = pytest.mark.integration

SERVICES = "/api/v1/system/services"
CHECK = "/api/v1/system/services/check"


@pytest.fixture(autouse=True)
def fake_services(monkeypatch):
    def down():
        raise ConnectionError("no route to host")

    monkeypatch.setattr(health, "SERVICES", [
        Service("ocr_model", "مدل OCR", health.MODELS, lambda: None),
        Service("database", "پایگاه داده", health.DATA, down),
    ])


# ─── Status ──────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("who", ["viewer_client", "admin_client"])
def test_only_the_it_specialist_sees_it(who, request):
    client = request.getfixturevalue(who)
    assert client.get(SERVICES).status_code == 403
    assert client.post(CHECK).status_code == 403


def test_the_it_specialist_sees_every_service(superadmin_client):
    response = superadmin_client.get(SERVICES)

    assert response.status_code == 200
    body = response.json()
    assert body["interval_seconds"] == health.settings.service_check_interval_seconds
    assert [(s["key"], s["label"], s["status"]) for s in body["services"]] == [
        ("ocr_model", "مدل OCR", "unknown"), ("database", "پایگاه داده", "unknown")]
    assert len(body["services"][0]["hours"]) == 24


def test_check_now_records_a_round_and_answers_with_it(superadmin_client, db):
    response = superadmin_client.post(CHECK)

    assert response.status_code == 200
    states = {s["key"]: s["status"] for s in response.json()["services"]}
    assert states == {"ocr_model": "up", "database": "down"}
    assert len(db.execute(select(ServiceCheck)).all()) == 2


def test_without_history_only_the_states_come_back(superadmin_client):
    superadmin_client.post(CHECK)

    services = superadmin_client.get(SERVICES, params={"history": "false"}).json()["services"]

    assert [(s["status"], s["hours"], s["uptime_24h"]) for s in services] == [
        ("up", [], None), ("down", [], None)]


"""Every API answers errors as ``{"error": str, "message": str}``: the front
reads those two as strings and shows ``message`` to the user."""

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from shared.web.errors import install_error_handlers

pytestmark = pytest.mark.unit


@pytest.fixture
def client():
    app = FastAPI()
    install_error_handlers(app)

    @app.get("/items")
    def items(limit: int):
        return {"limit": limit}

    @app.get("/conflict")
    def conflict():
        raise HTTPException(status_code=409, detail="Name already taken")

    @app.get("/runs/{name}")
    def run(name: str):
        raise HTTPException(status_code=404, detail="Run not found")

    @app.get("/boom")
    def boom():
        raise RuntimeError("secret internal detail")

    return TestClient(app, raise_server_exceptions=False)


def test_validation_errors_name_the_field_in_a_message_string(client):
    body = client.get("/items?limit=abc").json()

    # Without this the front fell back to "Request failed".
    assert isinstance(body["message"], str) and "limit" in body["message"]
    assert isinstance(body["error"], str)
    # FastAPI's list stays available for anything that wants the detail.
    assert body["detail"][0]["loc"] == ["query", "limit"]


def test_http_exceptions_keep_their_detail_as_the_message(client):
    response = client.get("/conflict")

    assert response.status_code == 409
    assert response.json() == {"error": "Name already taken", "message": "Name already taken"}


def test_unknown_routes_and_crashes_get_a_generic_body(client):
    assert client.get("/nope").json()["message"] == "Resource not found"

    crashed = client.get("/boom")
    assert crashed.status_code == 500
    assert "secret" not in crashed.text


def test_a_specific_404_keeps_its_own_message(client):
    """The status-code handler answers before the HTTPException one, so a
    generic 404 body used to replace every specific "X not found"."""
    assert client.get("/runs/r1").json()["message"] == "Run not found"

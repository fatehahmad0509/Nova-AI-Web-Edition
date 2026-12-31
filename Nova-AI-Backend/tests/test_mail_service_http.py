"""The real MailService.send HTTP path, against httpx.MockTransport (no network)."""
import json
import logging

import httpx
import pytest

from app.config import settings
from app.services import mail_service
from app.services.mail_service import MailService

HTML = "<p>Code: <b>12345678</b></p>"


@pytest.fixture
def brevo(monkeypatch):
    """Route MailService's AsyncClient through a handler; returns the list of seen requests."""
    class Seen(list):
        state: dict

    seen = Seen()
    state = {"handler": lambda request: httpx.Response(201, json={})}

    def handler(request):
        seen.append(request)
        return state["handler"](request)

    real = httpx.AsyncClient
    monkeypatch.setattr(mail_service.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(settings, "brevo_api_key", "test-brevo-key")
    seen.state = state
    return seen


async def test_send_posts_brevo_shaped_request(brevo):
    await MailService().send("a@x.com", "Konu", HTML)
    (req,) = brevo
    assert str(req.url) == "https://api.brevo.com/v3/smtp/email"
    assert req.headers["api-key"] == "test-brevo-key"
    assert json.loads(req.content) == {
        "sender": {"email": settings.mail_from_email, "name": settings.mail_from_name},
        "to": [{"email": "a@x.com"}],
        "subject": "Konu",
        "htmlContent": HTML,
    }


async def test_send_swallows_4xx(brevo, caplog):
    brevo.state["handler"] = lambda request: httpx.Response(401, json={"message": "bad key"})
    with caplog.at_level(logging.DEBUG):
        await MailService().send("a@x.com", "Konu", HTML)  # must not raise
    assert "12345678" not in caplog.text


async def test_send_swallows_connect_error_without_logging_body(brevo, caplog):
    def boom(request):
        raise httpx.ConnectError(f"cannot connect: {request.content.decode()}")

    brevo.state["handler"] = boom
    with caplog.at_level(logging.DEBUG):
        await MailService().send("a@x.com", "Konu", HTML)  # must not raise
    assert "12345678" not in caplog.text and "<b>" not in caplog.text


async def test_send_reports_delivery_outcome(brevo):
    assert await MailService().send("a@x.com", "Konu", HTML) is True
    brevo.state["handler"] = lambda request: httpx.Response(500, json={})
    assert await MailService().send("a@x.com", "Konu", HTML) is False

    def boom(request):
        raise httpx.ConnectError("down")

    brevo.state["handler"] = boom
    assert await MailService().send("a@x.com", "Konu", HTML) is False

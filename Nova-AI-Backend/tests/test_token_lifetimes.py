from app.config import Settings
from app.core.jwt import TokenType, create_access_token, create_refresh_token, decode_token


def test_default_lifetimes_are_30_minutes_and_30_days():
    assert Settings.model_fields["access_token_expire_minutes"].default == 30
    assert Settings.model_fields["refresh_token_expire_days"].default == 30


def test_issued_tokens_use_configured_lifetimes(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "access_token_expire_minutes", 30)
    monkeypatch.setattr(settings, "refresh_token_expire_days", 30)
    access = decode_token(create_access_token("u1"), TokenType.ACCESS)
    refresh = decode_token(create_refresh_token("u1"), TokenType.REFRESH)
    assert access["exp"] - access["iat"] == 30 * 60
    assert refresh["exp"] - refresh["iat"] == 30 * 86400

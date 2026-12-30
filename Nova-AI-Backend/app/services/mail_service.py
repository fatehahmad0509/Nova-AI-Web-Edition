"""Transactional mail via the Brevo HTTP API (Render's free tier blocks SMTP).

send() never raises and never logs message bodies: they may contain codes.
"""
from datetime import datetime
from html import escape

import httpx

from app.config import settings
from app.core.logging import get_logger
from app.services.verification_code_service import CodePurpose

logger = get_logger(__name__)

BREVO_URL = "https://api.brevo.com/v3/smtp/email"

_CODE_SUBJECTS = {
    CodePurpose.VERIFY: "E-posta adresinizi doğrulayın",
    CodePurpose.RESET: "Şifre sıfırlama kodunuz",
    CodePurpose.PASSWORD: "Şifre değiştirme kodunuz",
    CodePurpose.LOGIN: "Giriş doğrulama kodunuz",
    CodePurpose.EMAIL_CHANGE: "E-posta değişikliği doğrulama kodunuz",
    CodePurpose.DELETE: "Hesap silme doğrulama kodunuz",
}


class MailService:
    async def send(self, to_email: str, subject: str, html: str) -> None:
        if settings.dev_mail_console and not settings.brevo_api_key:
            print(f"[mail:dev] to={to_email} subject={subject}\n{html}")  # noqa: T201
            return
        body = {
            "sender": {"email": settings.mail_from_email, "name": settings.mail_from_name},
            "to": [{"email": to_email}],
            "subject": subject,
            "htmlContent": html,
        }
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(BREVO_URL, json=body, headers={"api-key": settings.brevo_api_key})
            if resp.status_code >= 400:
                logger.error("Brevo rejected mail (status=%s)", resp.status_code)
        except Exception as exc:
            # Type only: exception text could echo the request body.
            logger.error("Mail send failed (%s)", type(exc).__name__)

    async def send_code(self, to_email: str, purpose: CodePurpose, code: str) -> None:
        html = f"<p>Doğrulama kodunuz: <b>{escape(code)}</b></p><p>Kod 10 dakika geçerlidir. Bunu siz istemediyseniz bu maili yok sayın.</p>"
        await self.send(to_email, _CODE_SUBJECTS[purpose], html)

    async def send_login_notice(self, to_email: str, ip: str, when: datetime) -> None:
        html = f"<p>Hesabınıza {escape(ip)} IP adresinden {when:%Y-%m-%d %H:%M} UTC tarihinde giriş yapıldı.</p><p>Bu siz değilseniz şifrenizi hemen değiştirin.</p>"
        await self.send(to_email, "Hesabınıza giriş yapıldı", html)

    async def send_password_changed(self, to_email: str) -> None:
        html = "<p>Hesabınızın şifresi değiştirildi.</p><p>Bunu siz yapmadıysanız hemen şifre sıfırlama akışını kullanın.</p>"
        await self.send(to_email, "Şifreniz değiştirildi", html)

    async def send_email_changed(self, to_old_email: str, new_email: str) -> None:
        html = f"<p>Hesabınızın e-posta adresi {escape(new_email)} olarak değiştirildi.</p><p>Bunu siz yapmadıysanız destek ile iletişime geçin.</p>"
        await self.send(to_old_email, "E-posta adresiniz değiştirildi", html)

    async def send_twofa_changed(self, to_email: str, enabled: bool) -> None:
        state = "açıldı" if enabled else "kapatıldı"
        html = f"<p>Hesabınızda e-posta kodlu iki adımlı doğrulama {escape(state)}.</p><p>Bunu siz yapmadıysanız şifrenizi hemen değiştirin.</p>"
        await self.send(to_email, f"İki adımlı doğrulama {state}", html)


def get_mail_service() -> MailService:
    """FastAPI dependency; tests override it with a fake."""
    return MailService()

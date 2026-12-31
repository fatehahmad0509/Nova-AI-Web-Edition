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
    CodePurpose.VERIFY: "Verify your email address",
    CodePurpose.RESET: "Your password reset code",
    CodePurpose.PASSWORD: "Your password change code",
    CodePurpose.LOGIN: "Your sign-in verification code",
    CodePurpose.EMAIL_CHANGE: "Your email change verification code",
    CodePurpose.DELETE: "Your account deletion verification code",
}


class MailService:
    async def send(self, to_email: str, subject: str, html: str) -> bool:
        """True only if Brevo accepted the mail."""
        if settings.dev_mail_console and not settings.brevo_api_key:
            print(f"[mail:dev] to={to_email} subject={subject}\n{html}")  # noqa: T201
            return True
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
                return False
        except Exception as exc:
            # Type only: exception text could echo the request body.
            logger.error("Mail send failed (%s)", type(exc).__name__)
            return False
        return True

    async def send_code(self, to_email: str, purpose: CodePurpose, code: str) -> bool:
        html = f"<p>Your verification code: <b>{escape(code)}</b></p><p>The code is valid for 10 minutes. If you did not request this, you can ignore this email.</p>"
        return await self.send(to_email, _CODE_SUBJECTS[purpose], html)

    async def send_login_notice(self, to_email: str, ip: str, when: datetime) -> None:
        html = f"<p>Your account was signed in to from IP address {escape(ip)} on {when:%Y-%m-%d %H:%M} UTC.</p><p>If this was not you, change your password immediately.</p>"
        await self.send(to_email, "New sign-in to your account", html)

    async def send_password_changed(self, to_email: str) -> None:
        html = "<p>Your account password was changed.</p><p>If you did not do this, use the password reset flow right away.</p>"
        await self.send(to_email, "Your password was changed", html)

    async def send_email_changed(self, to_old_email: str, new_email: str) -> None:
        html = f"<p>Your account email address was changed to {escape(new_email)}.</p><p>If you did not do this, contact support.</p>"
        await self.send(to_old_email, "Your email address was changed", html)

    async def send_twofa_changed(self, to_email: str, enabled: bool) -> None:
        state = "enabled" if enabled else "disabled"
        html = f"<p>Email-code two-step verification was {escape(state)} on your account.</p><p>If you did not do this, change your password immediately.</p>"
        await self.send(to_email, f"Two-step verification {state}", html)


def get_mail_service() -> MailService:
    """FastAPI dependency; tests override it with a fake."""
    return MailService()

"""Business logic for registration, login, token refresh, and logout."""
from datetime import datetime, timezone

from fastapi import BackgroundTasks, Request

from app.core.exceptions import (
    AccountBlockedError,
    ConflictError,
    EmailNotVerifiedError,
    InvalidCodeError,
    RateLimitError,
    UnauthorizedError,
)
from app.core.limiter import client_ip
from app.core.jwt import TokenError, TokenType, create_access_token, create_refresh_token, decode_token, issued_before
from app.core.logging import get_logger
from app.core.security import hash_password, verify_password
from app.models.user import User
from app.repositories.user_repository import UserRepository
from app.services.cache_service import CacheService, login_quota_keys
from app.services.mail_service import MailService
from app.services.verification_code_service import CodePurpose, VerificationCodeService

logger = get_logger(__name__)

_BLACKLIST_PREFIX = "auth:blacklist:jti:"


class AuthService:
    """Encapsulates authentication and account-credential use cases."""

    def __init__(
        self,
        user_repo: UserRepository,
        cache: CacheService,
        codes: VerificationCodeService,
        mail: MailService,
    ):
        self._user_repo = user_repo
        self._cache = cache
        self._codes = codes
        self._mail = mail

    async def register(self, email: str, password: str, background: BackgroundTasks) -> User:
        """Create an unverified account and mail its verification code."""
        existing = await self._user_repo.get_by_email(email)
        if existing is not None:
            raise ConflictError("An account with this email already exists")

        await self._codes.enforce_email_quota(email)
        password_hash = await hash_password(password)
        user = await self._user_repo.create(email=email, password_hash=password_hash)
        self._send_verification_code(user, background)
        return user

    async def resend_verification(self, email: str, background: BackgroundTasks) -> None:
        """Always succeeds for the caller; mails only if an unverified account exists."""
        await self._codes.enforce_email_quota(email)
        user = await self._user_repo.get_by_email(email)
        if user is not None and not user.is_verified:
            self._send_verification_code(user, background)

    async def verify_email(self, email: str, code: str) -> None:
        user = await self._user_repo.get_by_email(email)
        if user is None or user.is_verified:
            # Same answer as a wrong code so registered addresses are not revealed.
            raise InvalidCodeError()
        await self._codes.verify(str(user.id), CodePurpose.VERIFY, code)
        await self._user_repo.set_verified(user)

    async def forgot_password(self, email: str, background: BackgroundTasks) -> None:
        """Always succeeds for the caller; mails only if the account exists."""
        await self._codes.enforce_email_quota(email)
        user = await self._user_repo.get_by_email(email)
        if user is not None:
            background.add_task(self._issue_and_send, str(user.id), user.email, CodePurpose.RESET)

    async def reset_password(
        self, email: str, code: str, new_password: str, background: BackgroundTasks
    ) -> None:
        user = await self._user_repo.get_by_email(email)
        if user is None:
            # Same answer as a wrong code so registered addresses are not revealed.
            raise InvalidCodeError()
        await self._codes.verify(str(user.id), CodePurpose.RESET, code)
        # Mailbox access was just proven, so an unverified account becomes verified
        # (same commit as the password, so a failure cannot leave half the change).
        await self._user_repo.update_password(user, await hash_password(new_password), mark_verified=True)
        await self._codes.revoke_all(str(user.id))  # e.g. a LOGIN code issued with the old password
        await self._cache.delete(*login_quota_keys(user.email))  # a password change lifts a login-code lockout
        background.add_task(self._mail.send_password_changed, user.email)

    def _send_verification_code(self, user: User, background: BackgroundTasks) -> None:
        # Issue + mail in one background task so the response time does not depend on
        # whether an account exists.
        background.add_task(self._issue_and_send, str(user.id), user.email, CodePurpose.VERIFY)

    async def _issue_and_send(self, user_id: str, email: str, purpose: CodePurpose) -> bool:
        """True if a code was issued and the mail service reports it accepted the mail."""
        # A failed code write must not break the request (the user can request a new code).
        try:
            code = await self._codes.issue(user_id, purpose)
        except RuntimeError:
            logger.error("Could not issue verification code for an account")
            return False
        return await self._mail.send_code(email, purpose, code)

    async def login(
        self, email: str, password: str, background: BackgroundTasks, request: Request
    ) -> tuple[str, str] | None:
        """Validate credentials; return a token pair, or None when a 2FA code was mailed instead."""
        user = await self._user_repo.get_by_email(email)
        before = user and (user.password_hash, user.password_changed_at)
        if user is None or not await verify_password(password, user.password_hash):
            logger.warning("Authentication failure for a login attempt")
            raise UnauthorizedError("Invalid email or password")

        # bcrypt runs for a while; a reset/password change may have committed meanwhile,
        # in which case the password we just checked is no longer valid.
        await self._user_repo.refresh(user)
        if (user.password_hash, user.password_changed_at) != before:
            logger.warning("Credentials changed during login")
            raise UnauthorizedError("Invalid email or password")

        # Checked after the password so this endpoint never reveals that an
        # address belongs to a blocked account to someone guessing emails.
        if user.is_blocked:
            raise AccountBlockedError()
        if not user.is_verified:
            # Mail a fresh code (it replaces the register one); over quota the screen still opens.
            # Same address bucket as resend-verification: the password only proves the caller
            # registered this address, not that they own the mailbox, so a second budget
            # would multiply the VERIFY mail a stranger can send to it. Inline: FastAPI drops
            # background tasks on the error response raised below.
            # The password is verified, so telling the caller whether a mail went out leaks nothing.
            code_sent, retry_after = False, None
            try:
                await self._codes.enforce_email_quota(user.email)
                code_sent = await self._issue_and_send(str(user.id), user.email, CodePurpose.VERIFY)
            except RateLimitError as exc:
                retry_after = exc.retry_after_seconds
            raise EmailNotVerifiedError(code_sent=code_sent, retry_after_seconds=retry_after)

        # 2FA branch only after password, race, blocked and verified checks.
        if user.is_twofa_active:
            await self._send_login_code(user, CodePurpose.LOGIN, background)
            return None

        self._notify_login(user, request, background)
        return create_access_token(str(user.id)), create_refresh_token(str(user.id))

    async def _send_login_code(
        self, user: User, purpose: CodePurpose, background: BackgroundTasks
    ) -> None:
        # Own bucket: the shared one would let a stranger lock this user out. Over the
        # limit no new mail is sent, but only while a pending code is still valid
        # (it may have been used, wiped by failed attempts or revoked).
        # A second, hourly bucket (5 mails/h) caps Brevo volume and the code-guess budget
        # per account; it only counts logins that would actually send a mail.
        minute_key, hour_key = login_quota_keys(user.email)
        within_quota = await self._cache.increment_with_expiry(minute_key, 60) <= 1
        has_pending = await self._codes.has_pending(str(user.id), purpose)
        if within_quota or not has_pending:
            if await self._cache.increment_with_expiry(hour_key, 3600) <= 5:
                background.add_task(self._issue_and_send, str(user.id), user.email, purpose)
            elif not has_pending:
                # No mail and no valid code: a silent 200 would leave the owner waiting for nothing.
                # The password is already verified, so this does not reveal the account to a stranger.
                # (Only 2FA reaches here: its account is verified, so the address is owned.)
                raise RateLimitError("Too many login codes requested, try again later")

    async def verify_2fa(
        self, email: str, code: str, background: BackgroundTasks, request: Request
    ) -> tuple[str, str]:
        user = await self._user_repo.get_by_email(email)
        if user is None:
            # Same answer as a wrong code so registered addresses are not revealed.
            raise InvalidCodeError()
        await self._codes.verify(str(user.id), CodePurpose.LOGIN, code)
        # The account may have been blocked after the password step; the code proves
        # mailbox access, so revealing the state to its holder is fine.
        if user.is_blocked:
            raise AccountBlockedError()
        if not user.is_verified:
            raise EmailNotVerifiedError()
        self._notify_login(user, request, background)
        return create_access_token(str(user.id)), create_refresh_token(str(user.id))

    def _notify_login(self, user: User, request: Request, background: BackgroundTasks) -> None:
        background.add_task(
            self._mail.send_login_notice, user.email, client_ip(request), datetime.now(timezone.utc)
        )

    async def refresh(self, refresh_token: str) -> str:
        try:
            payload = decode_token(refresh_token, TokenType.REFRESH)
        except TokenError:
            raise UnauthorizedError("Invalid or expired refresh token")

        jti = payload.get("jti")
        if jti and await self._is_blacklisted(jti):
            raise UnauthorizedError("Refresh token has been revoked")

        user_id = payload.get("sub")
        user = await self._user_repo.get_by_id(user_id)
        if user is None:
            raise UnauthorizedError("User no longer exists")

        if user.is_blocked:
            raise AccountBlockedError()

        if issued_before(payload, user.password_changed_at):
            raise UnauthorizedError("Session ended by a password change")

        return create_access_token(str(user.id))

    async def logout(self, refresh_token: str) -> None:
        """Revoke a refresh token by blacklisting its jti until it would expire."""
        try:
            payload = decode_token(refresh_token, TokenType.REFRESH)
        except TokenError:
            return

        jti = payload.get("jti")
        exp = payload.get("exp")
        if not jti or not exp:
            return

        ttl_seconds = max(int(exp - datetime.now(timezone.utc).timestamp()), 1)
        await self._cache.set_json(f"{_BLACKLIST_PREFIX}{jti}", True, ttl_seconds=ttl_seconds)

    async def _is_blacklisted(self, jti: str) -> bool:
        value = await self._cache.get_json(f"{_BLACKLIST_PREFIX}{jti}")
        return bool(value)

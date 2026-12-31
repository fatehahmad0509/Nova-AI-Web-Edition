"""Business logic for account deletion and in-session credential changes."""
from fastapi import BackgroundTasks

from app.core.exceptions import ConflictError, InvalidCodeError, InvalidPasswordError
from app.core.jwt import create_access_token, create_refresh_token
from app.core.logging import get_logger
from app.core.security import hash_password, verify_password
from app.models.user import User
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.memory_repository import MemoryRepository
from app.repositories.user_repository import UserRepository
from app.services.cache_service import CacheService, login_quota_keys
from app.services.mail_service import MailService
from app.services.verification_code_service import CodePurpose, VerificationCodeService

logger = get_logger(__name__)


class AccountService:
    """Encapsulates account deletion."""

    def __init__(
        self,
        user_repo: UserRepository,
        conversation_repo: ConversationRepository,
        memory_repo: MemoryRepository,
        cache: CacheService,
        codes: VerificationCodeService,
        mail: MailService,
    ):
        self._user_repo = user_repo
        self._conversations = conversation_repo
        self._memories = memory_repo
        self._cache = cache
        self._codes = codes
        self._mail = mail

    async def request_code(self, user: User, purpose: CodePurpose, background: BackgroundTasks) -> None:
        """Mail a code for `purpose` to the signed-in user's own address."""
        await self._codes.enforce_user_quota(str(user.id))
        background.add_task(self._issue_and_send, str(user.id), user.email, purpose)

    async def _issue_and_send(
        self, user_id: str, email: str, purpose: CodePurpose, payload: dict | None = None
    ) -> None:
        # A failed code write must not break the request (the user can request a new code).
        try:
            code = await self._codes.issue(user_id, purpose, payload)
        except RuntimeError:
            logger.error("Could not issue verification code for an account")
            return
        await self._mail.send_code(email, purpose, code)

    async def _check_current_password(self, user: User, current_password: str) -> None:
        before = (user.password_hash, user.password_changed_at)
        if not await verify_password(current_password, user.password_hash):
            raise InvalidPasswordError()
        # bcrypt runs for a while; another change may have committed meanwhile, in
        # which case the password we just checked is no longer the current one.
        await self._user_repo.refresh(user)
        if (user.password_hash, user.password_changed_at) != before:
            raise InvalidPasswordError()

    async def request_email_change(
        self, user: User, new_email: str, current_password: str, background: BackgroundTasks
    ) -> None:
        """Mail a code to the NEW address after checking the password."""
        await self._check_current_password(user, current_password)
        new_email = new_email.lower()
        # Also rejects the user's own current address (accepted behaviour, see PLAN).
        if await self._user_repo.get_by_email(new_email) is not None:
            raise ConflictError("An account with this email already exists")
        # The user bucket caps mails per account; the address bucket alone mints a fresh bucket per new_email.
        await self._codes.enforce_user_quota(str(user.id))
        await self._codes.enforce_email_quota(new_email)
        background.add_task(
            self._issue_and_send, str(user.id), new_email, CodePurpose.EMAIL_CHANGE, {"new_email": new_email}
        )

    async def confirm_email_change(self, user: User, code: str, background: BackgroundTasks) -> User:
        payload = await self._codes.verify(str(user.id), CodePurpose.EMAIL_CHANGE, code)
        old_email = user.email
        user = await self._user_repo.update_email(user, payload["new_email"])
        # Codes mailed to the old address must not work for the account any more.
        await self._codes.revoke_all(str(user.id))
        background.add_task(self._mail.send_email_changed, old_email, user.email)
        return user

    async def change_password(
        self, user: User, current_password: str, code: str, new_password: str, background: BackgroundTasks
    ) -> tuple[str, str]:
        """Change the password and return a fresh token pair for this session."""
        await self._check_current_password(user, current_password)

        await self._codes.verify(str(user.id), CodePurpose.PASSWORD, code)
        await self._user_repo.update_password(user, await hash_password(new_password))
        await self._codes.revoke_all(str(user.id))  # e.g. a LOGIN code issued with the old password
        await self._cache.delete(*login_quota_keys(user.email))  # a password change lifts a login-code lockout
        background.add_task(self._mail.send_password_changed, user.email)
        # Minted after password_changed_at is written, else they would invalidate themselves.
        return create_access_token(str(user.id)), create_refresh_token(str(user.id))

    async def set_twofa(
        self, user: User, enabled: bool, current_password: str, background: BackgroundTasks
    ) -> User:
        await self._check_current_password(user, current_password)
        if user.is_twofa_active == enabled:
            return user
        user = await self._user_repo.set_twofa(user, enabled)
        background.add_task(self._mail.send_twofa_changed, user.email, enabled)
        return user

    async def delete_account(self, user: User, current_password: str, code: str | None = None) -> None:
        """Verify the password (and the mailed code when 2FA is on), then delete the account."""
        await self._check_current_password(user, current_password)
        if user.is_twofa_active:
            if not code:
                raise InvalidCodeError()
            await self._codes.verify(str(user.id), CodePurpose.DELETE, code)

        conversations = await self._conversations.list_for_user(user.id)
        for conversation in conversations:
            await self._cache.invalidate_conversation_messages(str(conversation.id))
            await self._conversations.delete(conversation)

        # Explicit: SQLite (tests) does not enforce the FK cascade.
        await self._memories.delete_all_for_user(user.id)
        await self._cache.invalidate_user_conversations(str(user.id))
        await self._user_repo.delete(user)

        logger.info("Account and all associated data deleted for a user")

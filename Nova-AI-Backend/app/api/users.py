"""User-related endpoints, including account deletion."""
from fastapi import APIRouter, BackgroundTasks, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user
from app.core.limiter import rate_limit
from app.core.plans import get_daily_limit, get_daily_search_limit, is_unlimited
from app.db.session import get_db
from app.models.user import User
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.token_usage_repository import TokenUsageRepository
from app.repositories.user_repository import UserRepository
from app.schemas.account import (
    AccountCodeRequest,
    ChangePasswordRequest,
    ConfirmEmailChangeRequest,
    DeleteAccountRequest,
    EmailChangeCodeRequest,
    TwoFactorToggleRequest,
)
from app.schemas.auth import TokenResponse
from app.schemas.common import MessageResponse
from app.schemas.user import MemoryToggleRequest, UsageRead, UserDetailsUpdate, UserRead
from app.services.account_service import AccountService
from app.services.cache_service import CacheService, get_cache_service
from app.services.mail_service import MailService, get_mail_service
from app.services.verification_code_service import (
    CodePurpose,
    VerificationCodeService,
    get_verification_code_service,
)

router = APIRouter(prefix="/users", tags=["users"])

# Password-guessing and mail-sending routes; one shared per-user bucket, plus per-IP on the mailers.
_ACCOUNT_LIMIT = Depends(rate_limit("account", limit=10, window_seconds=60, by="user"))
_ACCOUNT_IP_LIMIT = Depends(rate_limit("account:ip", limit=10, window_seconds=60, by="ip"))


def get_account_service(
    db: AsyncSession = Depends(get_db),
    cache: CacheService = Depends(get_cache_service),
    codes: VerificationCodeService = Depends(get_verification_code_service),
    mail: MailService = Depends(get_mail_service),
) -> AccountService:
    return AccountService(
        user_repo=UserRepository(db),
        conversation_repo=ConversationRepository(db),
        cache=cache,
        codes=codes,
        mail=mail,
    )


def get_user_repository(db: AsyncSession = Depends(get_db)) -> UserRepository:
    return UserRepository(db)


def get_token_usage_repository(db: AsyncSession = Depends(get_db)) -> TokenUsageRepository:
    return TokenUsageRepository(db)


@router.get("/me", response_model=UserRead)
async def get_me(current_user: User = Depends(get_current_user)) -> UserRead:
    """Return the currently authenticated user's profile."""
    return UserRead.model_validate(current_user)


@router.get("/me/usage", response_model=UsageRead)
async def get_my_usage(
    current_user: User = Depends(get_current_user),
    usage_repo: TokenUsageRepository = Depends(get_token_usage_repository),
) -> UsageRead:
    """Return today's token/search usage for the current user alongside their plan limits."""
    usage = await usage_repo.get_today(current_user.id)
    unlimited = is_unlimited(current_user.plan)

    return UsageRead(
        plan=current_user.plan,
        tokens_used_today=usage.total_tokens if usage is not None else 0,
        token_limit=None if unlimited else int(get_daily_limit(current_user.plan)),
        searches_used_today=usage.search_count if usage is not None else 0,
        search_limit=None if unlimited else int(get_daily_search_limit(current_user.plan)),
    )


@router.put("/me/details", response_model=UserRead)
async def update_my_details(
    body: UserDetailsUpdate,
    current_user: User = Depends(get_current_user),
    user_repo: UserRepository = Depends(get_user_repository),
) -> UserRead:
    """Set or update the free-form info Nova uses to personalize replies.

    Send an empty string to clear it.
    """
    updated_user = await user_repo.update_details(current_user, body.details)
    return UserRead.model_validate(updated_user)


@router.put("/me/memory", response_model=UserRead)
async def set_my_memory(
    body: MemoryToggleRequest,
    current_user: User = Depends(get_current_user),
    user_repo: UserRepository = Depends(get_user_repository),
) -> UserRead:
    """Turn "Remember past conversations" on or off (off = the history-search tool is not offered)."""
    updated_user = await user_repo.set_remember_history(current_user, body.enabled)
    return UserRead.model_validate(updated_user)


@router.delete("/me", response_model=MessageResponse, status_code=status.HTTP_200_OK, dependencies=[_ACCOUNT_LIMIT])
async def delete_me(
    body: DeleteAccountRequest,
    current_user: User = Depends(get_current_user),
    service: AccountService = Depends(get_account_service),
) -> MessageResponse:
    """Permanently delete the account and all associated data."""
    await service.delete_account(current_user, body.password, body.code)
    return MessageResponse(message="Your account and all associated data have been deleted.")


@router.put("/me/2fa", response_model=UserRead, dependencies=[_ACCOUNT_LIMIT])
async def set_my_twofa(
    body: TwoFactorToggleRequest,
    background: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    service: AccountService = Depends(get_account_service),
) -> UserRead:
    """Turn mail-code 2FA on or off (both directions need the current password)."""
    user = await service.set_twofa(current_user, body.enabled, body.current_password, background)
    return UserRead.model_validate(user)


@router.post("/me/code", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_ACCOUNT_LIMIT, _ACCOUNT_IP_LIMIT])
async def request_my_code(
    body: AccountCodeRequest,
    background: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    service: AccountService = Depends(get_account_service),
) -> None:
    """Mail a confirmation code (password change or account deletion) to the user's address."""
    await service.request_code(current_user, CodePurpose(body.purpose), background)


@router.put("/me/password", response_model=TokenResponse, dependencies=[_ACCOUNT_LIMIT])
async def change_my_password(
    body: ChangePasswordRequest,
    background: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    service: AccountService = Depends(get_account_service),
) -> TokenResponse:
    """Change the password; other sessions end, this one gets a new token pair."""
    access, refresh = await service.change_password(
        current_user, body.current_password, body.code, body.new_password, background
    )
    return TokenResponse(access_token=access, refresh_token=refresh)


@router.post("/me/email/request-code", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_ACCOUNT_LIMIT, _ACCOUNT_IP_LIMIT])
async def request_email_change_code(
    body: EmailChangeCodeRequest,
    background: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    service: AccountService = Depends(get_account_service),
) -> None:
    """Mail a confirmation code to the new address (requires the current password)."""
    await service.request_email_change(current_user, body.new_email, body.current_password, background)


@router.put("/me/email", response_model=UserRead, dependencies=[_ACCOUNT_LIMIT])
async def confirm_email_change(
    body: ConfirmEmailChangeRequest,
    background: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    service: AccountService = Depends(get_account_service),
) -> UserRead:
    """Switch to the new address; the old address is notified afterwards."""
    user = await service.confirm_email_change(current_user, body.code, background)
    return UserRead.model_validate(user)

"""Authentication endpoints: register, login, refresh, and logout."""
from fastapi import APIRouter, BackgroundTasks, Depends, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.limiter import rate_limit
from app.db.session import get_db
from app.repositories.user_repository import UserRepository
from app.schemas.auth import (
    AccessTokenResponse,
    ForgotPasswordRequest,
    LoginRequest,
    LoginResponse,
    LogoutRequest,
    RefreshRequest,
    RegisterRequest,
    ResendVerificationRequest,
    ResetPasswordRequest,
    TokenResponse,
    Verify2FARequest,
    VerifyEmailRequest,
)
from app.schemas.user import UserRead
from app.services.auth_service import AuthService
from app.services.cache_service import CacheService, get_cache_service
from app.services.mail_service import MailService, get_mail_service
from app.services.verification_code_service import VerificationCodeService, get_verification_code_service

router = APIRouter(prefix="/auth", tags=["auth"])

_AUTH_RATE_LIMIT = Depends(rate_limit("auth", limit=10, window_seconds=60, by="ip"))


def get_auth_service(
    db: AsyncSession = Depends(get_db),
    cache: CacheService = Depends(get_cache_service),
    codes: VerificationCodeService = Depends(get_verification_code_service),
    mail: MailService = Depends(get_mail_service),
) -> AuthService:
    return AuthService(
        user_repo=UserRepository(db),
        cache=cache,
        codes=codes,
        mail=mail,
    )


@router.post(
    "/register",
    response_model=UserRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[_AUTH_RATE_LIMIT],
)
async def register(
    body: RegisterRequest,
    background: BackgroundTasks,
    service: AuthService = Depends(get_auth_service),
) -> UserRead:
    """Create an unverified account and mail its verification code."""
    user = await service.register(body.email, body.password, background)
    return UserRead.model_validate(user)


@router.post("/verify-email", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_AUTH_RATE_LIMIT])
async def verify_email(body: VerifyEmailRequest, service: AuthService = Depends(get_auth_service)) -> None:
    """Confirm an address with the mailed code. Returns no tokens; the user logs in normally."""
    await service.verify_email(body.email, body.code)


@router.post("/resend-verification", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_AUTH_RATE_LIMIT])
async def resend_verification(
    body: ResendVerificationRequest,
    background: BackgroundTasks,
    service: AuthService = Depends(get_auth_service),
) -> None:
    """Always 204, whether or not the address belongs to an unverified account."""
    await service.resend_verification(body.email, background)


@router.post("/forgot-password", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_AUTH_RATE_LIMIT])
async def forgot_password(
    body: ForgotPasswordRequest,
    background: BackgroundTasks,
    service: AuthService = Depends(get_auth_service),
) -> None:
    """Always 204, whether or not the address has an account."""
    await service.forgot_password(body.email, background)


@router.post("/reset-password", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_AUTH_RATE_LIMIT])
async def reset_password(
    body: ResetPasswordRequest,
    background: BackgroundTasks,
    service: AuthService = Depends(get_auth_service),
) -> None:
    """Set a new password with the mailed code and end all other sessions."""
    await service.reset_password(body.email, body.code, body.new_password, background)


@router.post("/login", response_model=LoginResponse, dependencies=[_AUTH_RATE_LIMIT])
async def login(
    body: LoginRequest,
    request: Request,
    background: BackgroundTasks,
    service: AuthService = Depends(get_auth_service),
) -> LoginResponse:
    """Return a token pair, or `twofa_required` (200) when a mailed code must be confirmed."""
    tokens = await service.login(body.email, body.password, background, request)
    if tokens is None:
        return LoginResponse(twofa_required=True)
    return LoginResponse(access_token=tokens[0], refresh_token=tokens[1])


@router.post("/verify-2fa", response_model=TokenResponse, dependencies=[_AUTH_RATE_LIMIT])
async def verify_2fa(
    body: Verify2FARequest,
    request: Request,
    background: BackgroundTasks,
    service: AuthService = Depends(get_auth_service),
) -> TokenResponse:
    """Exchange the mailed login code for a token pair."""
    access_token, refresh_token = await service.verify_2fa(body.email, body.code, background, request)
    return TokenResponse(access_token=access_token, refresh_token=refresh_token)


@router.post("/refresh", response_model=AccessTokenResponse, dependencies=[_AUTH_RATE_LIMIT])
async def refresh(body: RefreshRequest, service: AuthService = Depends(get_auth_service)) -> AccessTokenResponse:
    """Exchange a valid refresh token for a new access token."""
    access_token = await service.refresh(body.refresh_token)
    return AccessTokenResponse(access_token=access_token)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_AUTH_RATE_LIMIT])
async def logout(body: LogoutRequest, service: AuthService = Depends(get_auth_service)) -> None:
    """Revoke a refresh token, logging the user out of that session."""
    await service.logout(body.refresh_token)

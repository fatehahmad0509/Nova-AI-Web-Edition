"""Pydantic schemas for account management endpoints."""
from typing import Literal

from pydantic import BaseModel, EmailStr, Field


class DeleteAccountRequest(BaseModel):
    password: str = Field(min_length=1, max_length=128)
    code: str | None = Field(default=None, max_length=16)


class TwoFactorToggleRequest(BaseModel):
    enabled: bool
    current_password: str = Field(min_length=1, max_length=128)


class AccountCodeRequest(BaseModel):
    purpose: Literal["password", "delete"]


class EmailChangeCodeRequest(BaseModel):
    new_email: EmailStr
    current_password: str = Field(min_length=1, max_length=128)


class ConfirmEmailChangeRequest(BaseModel):
    code: str = Field(min_length=1, max_length=16)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    code: str = Field(min_length=1, max_length=16)
    new_password: str = Field(min_length=8, max_length=128)

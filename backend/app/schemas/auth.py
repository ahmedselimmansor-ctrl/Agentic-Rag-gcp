import re
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field, field_validator

# Deliberately pragmatic rather than RFC 5322 complete: one @, no whitespace,
# a dot in the domain, sane lengths. Full RFC validation accepts addresses no
# mail system will deliver to and rejects nothing that matters here.
_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[a-zA-Z]{2,}$")

Password = Annotated[str, Field(min_length=12, max_length=1024)]


class _EmailMixin(BaseModel):
    email: str = Field(min_length=3, max_length=320)

    @field_validator("email")
    @classmethod
    def _valid_email(cls, v: str) -> str:
        normalized = v.strip().lower()
        if not _EMAIL_RE.match(normalized):
            raise ValueError("invalid email address")
        return normalized


class RegisterRequest(_EmailMixin):
    password: Password
    display_name: str = Field(default="", max_length=120)


class LoginRequest(_EmailMixin):
    password: str = Field(min_length=1, max_length=1024)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=1, max_length=4096)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=1024)
    new_password: Password


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int


class UserOut(BaseModel):
    id: str
    email: str
    display_name: str
    role: str
    created_at: datetime

    model_config = {"from_attributes": True}

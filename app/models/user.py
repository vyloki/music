"""
Wave - User Data Models
Pydantic models for user registration, login, profile, and DB representation.
"""

from pydantic import BaseModel, EmailStr, Field, field_validator
from typing import Optional, List
from datetime import datetime
import re


# --- Request Models (what the client sends) ---

class UserRegister(BaseModel):
    """Schema for user registration request."""
    username: str = Field(
        ...,
        min_length=3,
        max_length=30,
        pattern=r"^[a-zA-Z0-9_]+$",
        description="Username (alphanumeric + underscores, 3-30 chars)"
    )
    email: EmailStr = Field(
        ...,
        description="Valid email address"
    )
    password: str = Field(
        ...,
        min_length=6,
        max_length=128,
        description="Password (6-128 chars)"
    )
    display_name: Optional[str] = Field(
        default=None,
        max_length=50,
        description="Display name shown in the app"
    )
    otp_code: Optional[str] = Field(
        default=None,
        pattern=r"^\d{6}$",
        description="6-digit email confirmation code"
    )


class RegisterOtpVerifyRequest(BaseModel):
    """Schema for verifying registration email OTP."""
    email: EmailStr = Field(..., description="Registered email address")
    otp_code: str = Field(..., pattern=r"^\d{6}$", description="6-digit OTP code")


class ForgotPasswordRequest(BaseModel):
    """Schema for requesting a password reset OTP."""
    email: EmailStr = Field(..., description="Account email address")


class ResetPasswordRequest(BaseModel):
    """Schema for confirming a password reset with OTP."""
    email: EmailStr = Field(..., description="Account email address")
    otp_code: str = Field(..., pattern=r"^\d{6}$", description="6-digit reset OTP code")
    new_password: str = Field(
        ...,
        min_length=6,
        max_length=128,
        description="New password (6-128 chars)"
    )


class UserLogin(BaseModel):
    """Schema for user login request."""
    email: EmailStr = Field(
        ...,
        description="Email address"
    )
    password: str = Field(
        ...,
        description="Password"
    )


class UserProfileUpdate(BaseModel):
    """Schema for updating user profile."""
    display_name: Optional[str] = Field(
        default=None,
        max_length=50
    )
    avatar_url: Optional[str] = Field(default=None, max_length=512)
    settings: Optional[dict] = None

    @field_validator("avatar_url")
    @classmethod
    def validate_avatar_url(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            return None
        if not re.match(r"^https?://", cleaned, flags=re.IGNORECASE):
            raise ValueError("avatar_url must use http:// or https://")
        if any(ch in cleaned for ch in ('"', "'", "<", ">", "\n", "\r", "\t", " ")):
            raise ValueError("avatar_url contains invalid characters")
        return cleaned

    @field_validator("settings")
    @classmethod
    def validate_settings(cls, v: Optional[dict]) -> Optional[dict]:
        if v is None:
            return None
        allowed_keys = {
            "theme",
            "quality",
            "language_preference",
            "autoplay",
            "crossfade",
            "lyrics_font",
            "lyrics_favorite_fonts",
        }
        filtered = {k: val for k, val in v.items() if k in allowed_keys}
        if "lyrics_font" in filtered:
            font_val = filtered["lyrics_font"]
            if not isinstance(font_val, str) or not re.match(r"^[a-z0-9_-]{1,64}$", font_val):
                raise ValueError("lyrics_font must be a valid font identifier")
        if "lyrics_favorite_fonts" in filtered:
            favs = filtered["lyrics_favorite_fonts"]
            if not isinstance(favs, list):
                raise ValueError("lyrics_favorite_fonts must be a list")
            cleaned_favs = []
            seen = set()
            for item in favs[:100]:
                if not isinstance(item, str) or not re.match(r"^[a-z0-9_-]{1,64}$", item):
                    raise ValueError("lyrics_favorite_fonts contains an invalid font identifier")
                if item not in seen:
                    seen.add(item)
                    cleaned_favs.append(item)
            filtered["lyrics_favorite_fonts"] = cleaned_favs
        if len(str(filtered)) > 4096:
            raise ValueError("settings payload too large")
        return filtered


# --- Response Models (what the server returns) ---

class UserResponse(BaseModel):
    """Schema for user data returned to the client."""
    id: str = Field(..., description="User ID")
    username: str
    email: str
    display_name: Optional[str] = None
    avatar_url: Optional[str] = None
    created_at: Optional[datetime] = None
    pair_code: Optional[str] = None
    liked_tracks: List[str] = []
    settings: dict = Field(default_factory=lambda: {
        "theme": "sand",
        "quality": "high",
        "language_preference": [],
        "lyrics_font": "default",
        "lyrics_favorite_fonts": [],
    })


class TokenResponse(BaseModel):
    """Schema for JWT token response after login."""
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int = Field(
        ...,
        description="Access token expiry in seconds"
    )
    cookie_auth: bool = False
    user: UserResponse


class RefreshTokenRequest(BaseModel):
    """Schema for token refresh request."""
    refresh_token: Optional[str] = None


class MessageResponse(BaseModel):
    """Generic message response."""
    message: str
    success: bool = True


class RegisterOtpResponse(BaseModel):
    """Response returned when registration requires email OTP confirmation."""
    otp_required: bool = True
    email: str
    expires_in_seconds: int
    message: str
    success: bool = True


class SessionInfo(BaseModel):
    """Summary of an active authenticated device session."""
    id: str = Field(..., description="Session ID (sid)")
    device_name: str = "Web Browser"
    user_agent: str = ""
    ip: str = ""
    created_at: Optional[datetime] = None
    last_seen_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    is_current: bool = False


class SessionListResponse(BaseModel):
    """List of active sessions for the current user."""
    sessions: List[SessionInfo] = Field(default_factory=list)


class RevokeSessionsResponse(BaseModel):
    """Response returned after revoking one or more sessions."""
    revoked_count: int = 0
    message: str
    success: bool = True

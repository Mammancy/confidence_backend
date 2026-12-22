from pydantic import BaseModel, Field


class DeleteAccountRequest(BaseModel):
    password: str = Field(min_length=1, max_length=128)


class PrivacySettingsUpdate(BaseModel):
    memory_enabled: bool | None = None
    public_profile_visible: bool | None = None


class PrivacySettingsResponse(BaseModel):
    memory_enabled: bool
    public_profile_visible: bool

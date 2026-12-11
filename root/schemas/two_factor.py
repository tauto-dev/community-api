"""Request and response schemas for the two_factor routes."""

from shared.web.schemas import ResponseModel

# ── Response schemas ───────────────────────────────────────────────────────


class TwoFactorStatusResponse(ResponseModel):
    enabled: bool
    backup_codes_remaining: int


class TwoFactorSetupResponse(ResponseModel):
    qr_data_url: str
    secret: str  # shown once for manual entry


class TwoFactorEnableResponse(ResponseModel):
    message: str
    backup_codes: list[str]  # shown once — user must save these


class TwoFactorDisableResponse(ResponseModel):
    """Every older session ends; a signed-in session gets its replacement token here."""

    message: str
    # Not `data`: the customer app's fetcher unwraps a `data` field and would
    # drop username and exp.
    token: str | None = None
    username: str | None = None
    exp: int | None = None


class VerifyTwoFactorResponse(ResponseModel):
    """Full JWT response after successful 2FA verification."""

    data: str
    username: str
    exp: int

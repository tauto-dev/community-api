"""The 2FA partial-token body keeps its pre-model wire shape: only the true step is sent."""

from root.schemas.auth import PartialTokenResponse


def test_challenge_omits_setup_flag():
    body = PartialTokenResponse(username="u", partial_token="p", requires_2fa=True).model_dump(
        mode="json"
    )
    assert body == {"username": "u", "partial_token": "p", "requires_2fa": True}


def test_setup_omits_challenge_flag():
    body = PartialTokenResponse(
        username="u", partial_token="p", requires_2fa_setup=True
    ).model_dump(mode="json")
    assert body == {"username": "u", "partial_token": "p", "requires_2fa_setup": True}

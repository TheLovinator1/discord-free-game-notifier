"""Tests for automatically discovered Epic mobile giveaways."""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest
from discord_webhook import DiscordEmbed

from discord_free_game_notifier import epic_mobile_giveaways
from discord_free_game_notifier.epic_mobile_giveaways import EpicMobileGiveaway
from discord_free_game_notifier.epic_mobile_giveaways import EpicMobileStoreError
from discord_free_game_notifier.epic_mobile_giveaways import epic_mobile_discover_url
from discord_free_game_notifier.epic_mobile_giveaways import fetch_epic_mobile_giveaways
from discord_free_game_notifier.epic_mobile_giveaways import get_epic_mobile_giveaways
from discord_free_game_notifier.epic_mobile_giveaways import parse_epic_mobile_giveaways

if TYPE_CHECKING:
    from pydantic import JsonValue

NOW = dt.datetime(2026, 12, 12, 5, 0, tzinfo=dt.UTC)


def _payload(
    *,
    purchases: list[dict[str, JsonValue]] | None = None,
    include_shelf: bool = True,
    platform: str = "android",
) -> dict[str, JsonValue]:
    """Build a minimal mobile discover response.

    Returns:
        A discover response containing an optional free-game shelf.
    """
    modules: list[JsonValue] = [{"type": "carousel", "offers": []}]
    if include_shelf:
        modules.append(
            {
                "type": "freeGame",
                "topicId": f"mobile-{platform}-free-game",
                "offers": [
                    {
                        "offerId": f"horn-{platform}-offer",
                        "content": {
                            "title": "Horn",
                            "catalogItemId": f"horn-{platform}-item",
                            "mapping": {"slug": f"horn-{platform}-5df7e3"},
                            "media": {
                                "card16x9": {"imageSrc": "https://example.com/horn-wide.jpg"},
                                "appIcon": {"imageSrc": "https://example.com/horn-icon.png"},
                            },
                            "purchase": purchases
                            or [
                                {
                                    "purchaseType": "Claim",
                                    "purchaseStateEffectiveDate": "2026-12-12T04:39:00.000Z",
                                },
                            ],
                        },
                    },
                ],
            },
        )
    return {"data": modules}


def test_epic_mobile_discover_url_has_required_parameters() -> None:
    """The discover endpoint requires country and platform parameters."""
    url: str = epic_mobile_discover_url("android")

    assert url.startswith("https://egs-platform-service.store.epicgames.com/api/v2/public/discover/home?")
    assert "country=US" in url
    assert "platform=android" in url
    assert "store=EGS" in url
    assert "locale=en" in url


def test_parse_epic_mobile_giveaway_from_claim() -> None:
    """A started Claim offer becomes a platform-specific giveaway."""
    giveaways = parse_epic_mobile_giveaways(_payload(), "android", NOW)

    assert len(giveaways) == 1
    giveaway = giveaways[0]
    assert giveaway.id == "epic-mobile-android-horn-android-item"
    assert giveaway.legacy_ids == ("epic-mobile-android-horn-android-5df7e3",)
    assert giveaway.title == "Horn (Android)"
    assert giveaway.platform == "android"
    assert giveaway.link == "https://store.epicgames.com/en-US/p/horn-android-5df7e3"
    assert giveaway.image == "https://example.com/horn-wide.jpg"
    assert giveaway.end_date is None
    assert "Epic's Android store" in giveaway.description


def test_parse_epic_mobile_giveaway_uses_discount_end_date() -> None:
    """The discount end date is the giveaway end when present."""
    purchases = [
        {
            "purchaseType": "Claim",
            "purchaseStateEffectiveDate": "2026-12-12T04:39:00.000Z",
            "discount": {"discountEndDate": "2026-12-19T16:00:00.000Z"},
        },
    ]

    giveaway = parse_epic_mobile_giveaways(_payload(purchases=purchases), "android", NOW)[0]

    assert giveaway.end_date == dt.datetime(2026, 12, 19, 16, 0, tzinfo=dt.UTC)


def test_parse_epic_mobile_giveaway_uses_next_purchase_state_as_end() -> None:
    """When the discount has no end, the next purchase state marks the end."""
    purchases = [
        {
            "purchaseType": "Claim",
            "purchaseStateEffectiveDate": "2026-12-12T04:39:00.000Z",
        },
        {
            "purchaseType": "Purchase",
            "purchaseStateEffectiveDate": "2026-12-19T16:00:00.000Z",
        },
    ]

    giveaway = parse_epic_mobile_giveaways(_payload(purchases=purchases), "android", NOW)[0]

    assert giveaway.end_date == dt.datetime(2026, 12, 19, 16, 0, tzinfo=dt.UTC)


def test_parse_epic_mobile_giveaway_ignores_ended_claim() -> None:
    """Once the paid state has started, the giveaway is no longer claimable."""
    purchases = [
        {
            "purchaseType": "Claim",
            "purchaseStateEffectiveDate": "2026-12-01T16:00:00.000Z",
        },
        {
            "purchaseType": "Purchase",
            "purchaseStateEffectiveDate": "2026-12-08T16:00:00.000Z",
        },
    ]

    assert parse_epic_mobile_giveaways(_payload(purchases=purchases), "android", NOW) == []


def test_parse_epic_mobile_giveaways_without_shelf_returns_empty() -> None:
    """A week without a giveaway has no free-game shelf."""
    assert parse_epic_mobile_giveaways(_payload(include_shelf=False), "android", NOW) == []


def test_parse_epic_mobile_giveaways_raises_without_shelves() -> None:
    """An unexpected top-level response is reported as a store change."""
    with pytest.raises(EpicMobileStoreError, match="answered without its shelves"):
        parse_epic_mobile_giveaways(["not", "modules"], "android", NOW)


def test_parse_epic_mobile_giveaways_raises_without_offers() -> None:
    """A free-game shelf without an offer list is reported as a store change."""
    data: dict[str, JsonValue] = {"data": [{"type": "freeGame"}]}

    with pytest.raises(EpicMobileStoreError, match="has no offer list"):
        parse_epic_mobile_giveaways(data, "android", NOW)


def test_fetch_epic_mobile_giveaways_parses_response() -> None:
    """Fetching uses curl-cffi impersonation and parses the body."""
    response = MagicMock()
    response.ok = True
    response.status_code = 200
    response.json.return_value = _payload()

    with patch.object(epic_mobile_giveaways.curl_requests, "get", return_value=response) as mock_get:
        giveaways = fetch_epic_mobile_giveaways("android", now=NOW)

    assert len(giveaways) == 1
    mock_get.assert_called_once()
    assert "platform=android" in mock_get.call_args.args[0]
    assert mock_get.call_args.kwargs["impersonate"] == "firefox"


def test_fetch_epic_mobile_giveaways_raises_on_http_error() -> None:
    """An error response is surfaced to the caller."""
    response = MagicMock()
    response.ok = False
    response.status_code = 403

    with (
        patch.object(epic_mobile_giveaways.curl_requests, "get", return_value=response),
        pytest.raises(EpicMobileStoreError, match="HTTP 403"),
    ):
        fetch_epic_mobile_giveaways("android", now=NOW)


@patch.object(epic_mobile_giveaways, "already_posted", return_value=False)
@patch.object(epic_mobile_giveaways.settings, "is_platform_enabled", return_value=True)
@patch.object(epic_mobile_giveaways, "fetch_epic_mobile_giveaways")
def test_get_epic_mobile_giveaways_builds_embeds(
    mock_fetch: MagicMock,
    mock_enabled: MagicMock,
    mock_posted: MagicMock,
) -> None:
    """Enabled platforms are fetched and turned into embeds."""
    mock_fetch.return_value = parse_epic_mobile_giveaways(_payload(), "android", NOW)

    result = get_epic_mobile_giveaways(("android",))

    assert len(result) == 1
    embed, game_id = result[0]
    assert isinstance(embed, DiscordEmbed)
    assert game_id == "epic-mobile-android-horn-android-item"
    assert embed.author["name"] == "Horn (Android)"
    mock_enabled.assert_called_once_with("android")
    mock_posted.assert_any_call(game_service=epic_mobile_giveaways.GameService.EPIC, game_name=game_id)
    mock_posted.assert_any_call(
        game_service=epic_mobile_giveaways.GameService.EPIC,
        game_name="epic-mobile-android-horn-android-5df7e3",
    )


@patch.object(epic_mobile_giveaways, "already_posted", return_value=True)
@patch.object(epic_mobile_giveaways.settings, "is_platform_enabled", return_value=True)
@patch.object(epic_mobile_giveaways, "fetch_epic_mobile_giveaways")
def test_get_epic_mobile_giveaways_skips_already_posted(
    mock_fetch: MagicMock,
    mock_enabled: MagicMock,
    mock_posted: MagicMock,
) -> None:
    """Already posted giveaways are not sent again."""
    mock_fetch.return_value = parse_epic_mobile_giveaways(_payload(), "android", NOW)

    assert get_epic_mobile_giveaways(("android",)) == []


@patch.object(epic_mobile_giveaways, "already_posted", return_value=False)
@patch.object(epic_mobile_giveaways.settings, "is_platform_enabled", return_value=True)
@patch.object(epic_mobile_giveaways, "fetch_epic_mobile_giveaways")
def test_get_epic_mobile_giveaways_continues_after_one_platform_fails(
    mock_fetch: MagicMock,
    mock_enabled: MagicMock,
    mock_posted: MagicMock,
) -> None:
    """A failure on Android must not hide the iOS giveaway."""

    def fetch(platform: str, now: dt.datetime | None = None) -> list[EpicMobileGiveaway]:
        if platform == "android":
            msg = "Android is down"
            raise EpicMobileStoreError(msg)
        return parse_epic_mobile_giveaways(_payload(platform="ios"), "ios", NOW)

    mock_fetch.side_effect = fetch

    result = get_epic_mobile_giveaways(("android", "ios"))

    assert len(result) == 1
    assert result[0][1] == "epic-mobile-ios-horn-ios-item"


@patch.object(epic_mobile_giveaways.settings, "is_platform_enabled", return_value=True)
@patch.object(epic_mobile_giveaways, "fetch_epic_mobile_giveaways")
def test_get_epic_mobile_giveaways_honors_legacy_slug_id(
    mock_fetch: MagicMock,
    mock_enabled: MagicMock,
) -> None:
    """IDs written before the catalog-item change still suppress the giveaway."""
    mock_fetch.return_value = parse_epic_mobile_giveaways(_payload(), "android", NOW)

    def posted(*, game_service: epic_mobile_giveaways.GameService, game_name: str) -> bool:
        return game_name == "epic-mobile-android-horn-android-5df7e3"

    with patch.object(epic_mobile_giveaways, "already_posted", side_effect=posted):
        assert get_epic_mobile_giveaways(("android",)) == []

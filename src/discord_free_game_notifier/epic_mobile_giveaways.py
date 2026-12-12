"""Automatic discovery of Epic Games Store mobile giveaways.

Epic gives away a mobile game every week (Android everywhere, iOS in the EU).
These offers only appear in Epic's mobile store, not in the curated PC
free-games feed. Each platform's copy is a separate offer with its own page,
so the Android and iOS entries are listed independently.
"""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING
from typing import Literal

from curl_cffi import requests as curl_requests
from discord_webhook import DiscordEmbed
from loguru import logger
from pydantic import BaseModel
from pydantic import Field
from pydantic import JsonValue
from pydantic import ValidationError

from discord_free_game_notifier import settings
from discord_free_game_notifier.utils import already_posted
from discord_free_game_notifier.webhook import GameService
from discord_free_game_notifier.webhook import send_embed_webhook

if TYPE_CHECKING:
    from collections.abc import Iterable

EpicMobilePlatform = Literal["android", "ios"]

EPIC_MOBILE_PLATFORMS: tuple[EpicMobilePlatform, ...] = ("android", "ios")

PLATFORM_NAMES: dict[EpicMobilePlatform, str] = {
    "android": "Android",
    "ios": "iOS",
}

EPIC_MOBILE_API_URL = "https://egs-platform-service.store.epicgames.com/api/v2/public/discover/home"
EPIC_ICON_URL = "https://thelovinator1.github.io/discord-free-game-notifier/images/Epic.png"


class EpicMobileStoreError(ValueError):
    """Raised when Epic's mobile store returns an unexpected response."""


class MobileDiscount(BaseModel):
    """Discount information attached to a mobile offer."""

    discountEndDate: str | None = None


class MobilePurchase(BaseModel):
    """One purchase state of an Epic mobile offer."""

    purchaseType: str | None = None
    purchaseStateEffectiveDate: str | None = None
    discount: MobileDiscount | None = None


class MobileImage(BaseModel):
    """Image reference in a mobile offer's media block."""

    imageSrc: str | None = None


class MobileMedia(BaseModel):
    """Media attached to a mobile offer."""

    card16x9: MobileImage | None = None
    appIcon: MobileImage | None = None


class MobileMapping(BaseModel):
    """Store mapping for a mobile offer."""

    slug: str | None = None


class MobileContent(BaseModel):
    """Content details of a mobile offer."""

    title: str | None = None
    catalogItemId: str | None = None
    mapping: MobileMapping | None = None
    media: MobileMedia | None = None
    purchase: list[MobilePurchase] = Field(default_factory=list)


class MobileOffer(BaseModel):
    """A single offer on Epic's mobile free-games shelf."""

    offerId: str | None = None
    content: MobileContent | None = None


class DiscoverModule(BaseModel):
    """One shelf in Epic's mobile discover response."""

    type: str | None = None
    offers: list[JsonValue] | None = None


class DiscoverResponse(BaseModel):
    """Top-level response from Epic's mobile discover endpoint."""

    data: list[JsonValue]


class EpicMobileGiveaway(BaseModel):
    """A currently claimable Epic mobile giveaway."""

    id: str
    legacy_ids: tuple[str, ...] = ()
    title: str
    platform: EpicMobilePlatform
    link: str
    image: str
    description: str
    end_date: dt.datetime | None = None


def epic_mobile_store_name(platform: EpicMobilePlatform) -> str:
    """Return a human-readable name for one of Epic's mobile stores."""
    return f"Epic's {PLATFORM_NAMES[platform]} store"


def epic_mobile_discover_url(platform: EpicMobilePlatform) -> str:
    """Build the discover URL for one platform's free-games shelf.

    `country` is required by the endpoint. The US answer also lists the iOS
    giveaway, which is otherwise only shown in EU storefronts.

    Returns:
        str: The discover URL for the requested platform.
    """
    params: dict[str, str] = {
        "count": "10",
        "country": "US",
        "locale": "en",
        "platform": platform,
        "start": "0",
        "store": "EGS",
    }
    query: str = "&".join(f"{key}={value}" for key, value in params.items())
    return f"{EPIC_MOBILE_API_URL}?{query}"


def _parse_epic_date(value: str | None) -> dt.datetime | None:
    """Parse an Epic ISO timestamp into an aware UTC datetime.

    Returns:
        The parsed datetime in UTC, or `None` when the value is missing or invalid.
    """
    if not value:
        return None
    try:
        parsed: dt.datetime = dt.datetime.fromisoformat(value)
    except TypeError, ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)
    return parsed.astimezone(dt.UTC)


def _effective_at(purchase: MobilePurchase) -> dt.datetime:
    """Return when a purchase state starts, or the Unix epoch when unknown."""
    return _parse_epic_date(purchase.purchaseStateEffectiveDate) or dt.datetime.min.replace(tzinfo=dt.UTC)


def _current_purchase(purchases: list[MobilePurchase], now: dt.datetime) -> tuple[MobilePurchase, MobilePurchase | None] | None:
    """Return the active purchase state and the one after it.

    Epic lists purchase states ahead of time: a claim is followed by a paid
    purchase once the giveaway ends. The active state is the last one that has
    started. If a clock runs behind the server, none may have started yet;
    in that case the first state is used.
    """
    ordered: list[MobilePurchase] = sorted(purchases, key=_effective_at)
    if not ordered:
        return None
    started: int = sum(1 for purchase in ordered if _effective_at(purchase) <= now)
    index: int = max(started - 1, 0)
    return ordered[index], ordered[index + 1] if index + 1 < len(ordered) else None


def _claim_end(current: MobilePurchase, next_purchase: MobilePurchase | None) -> dt.datetime | None:
    """Return when the giveaway ends, if the store tells us."""
    end: str | None = current.discount.discountEndDate if current.discount else None
    if not end and next_purchase:
        end = next_purchase.purchaseStateEffectiveDate
    return _parse_epic_date(end)


def _format_mobile_giveaway(offer: MobileOffer, platform: EpicMobilePlatform, now: dt.datetime) -> EpicMobileGiveaway | None:
    """Convert a raw offer into a giveaway, or `None` when it isn't claimable.

    Returns:
        The formatted giveaway, or `None` when the offer is not an active claim.
    """
    content: MobileContent | None = offer.content
    if content is None:
        return None

    slug: str = (content.mapping.slug if content.mapping and content.mapping.slug else "").strip()
    title: str = (content.title or "").strip()
    state: tuple[MobilePurchase, MobilePurchase | None] | None = _current_purchase(content.purchase, now)
    if not slug or not title or state is None or state[0].purchaseType != "Claim":
        return None

    current, next_purchase = state
    end_date: dt.datetime | None = _claim_end(current, next_purchase)
    store_name: str = epic_mobile_store_name(platform)
    tag: str = f" ({PLATFORM_NAMES[platform]})"
    image: str = (
        (content.media.card16x9.imageSrc if content.media and content.media.card16x9 else None)
        or (content.media.appIcon.imageSrc if content.media and content.media.appIcon else None)
        or "/icon/128.png"
    )

    # Prefer Epic's internal product/offer IDs over the store slug. The slug
    # can be re-generated when a product page changes; the catalog item and
    # offer IDs identify the same giveaway across polls. Keep the old
    # slug-based ID as an alias so entries written before this change still
    # suppress the current giveaway.
    identity: str = content.catalogItemId or offer.offerId or slug
    slug_id: str = f"epic-mobile-{platform}-{slug}"
    primary_id: str = f"epic-mobile-{platform}-{identity}"
    legacy_ids: tuple[str, ...] = (slug_id,) if slug_id != primary_id else ()

    return EpicMobileGiveaway(
        id=primary_id,
        legacy_ids=legacy_ids,
        title=f"{title}{tag}",
        platform=platform,
        link=f"https://store.epicgames.com/en-US/p/{slug}",
        image=image,
        description=f"**{title}** is free on {store_name}. Claim it from the Epic Games Store app or its web page.",
        end_date=end_date,
    )


def parse_epic_mobile_giveaways(data: JsonValue, platform: EpicMobilePlatform, now: dt.datetime | None = None) -> list[EpicMobileGiveaway]:
    """Parse a mobile discover response into currently claimable giveaways.

    Returns:
        The currently claimable giveaways on the requested platform.

    Raises:
        EpicMobileStoreError: If the response is missing its shelf list, or a
            free-games shelf exists without an offer list.
    """
    current_time: dt.datetime = now or dt.datetime.now(tz=dt.UTC)
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=dt.UTC)

    try:
        response: DiscoverResponse = DiscoverResponse.model_validate(data)
    except ValidationError as e:
        msg = f"{epic_mobile_store_name(platform)} answered without its shelves"
        raise EpicMobileStoreError(msg) from e

    shelf: DiscoverModule | None = None
    for module in response.data:
        if not isinstance(module, dict):
            continue
        try:
            parsed_module = DiscoverModule.model_validate(module)
        except ValidationError:
            continue
        if parsed_module.type == "freeGame":
            shelf = parsed_module
            break

    # A week without a giveaway may simply have no such shelf.
    if shelf is None:
        return []

    if shelf.offers is None:
        msg: str = f"{epic_mobile_store_name(platform)} free-games shelf has no offer list"
        raise EpicMobileStoreError(msg)

    giveaways: list[EpicMobileGiveaway] = []
    for raw_offer in shelf.offers:
        try:
            offer: MobileOffer = MobileOffer.model_validate(raw_offer)
        except ValidationError as e:
            logger.warning(f"{epic_mobile_store_name(platform)}: Skipping malformed free-game offer: {e}")
            continue
        if giveaway := _format_mobile_giveaway(offer, platform, current_time):
            giveaways.append(giveaway)
    return giveaways


def fetch_epic_mobile_giveaways(platform: EpicMobilePlatform, now: dt.datetime | None = None) -> list[EpicMobileGiveaway]:
    """Fetch and parse one platform's current mobile giveaways.

    Returns:
        The currently claimable giveaways on the requested platform.

    Raises:
        EpicMobileStoreError: If Epic answers with an error or an unexpected
            response body.
    """
    url: str = epic_mobile_discover_url(platform)
    try:
        response: curl_requests.Response = curl_requests.get(url, timeout=30, impersonate="firefox")
    except (TimeoutError, curl_requests.exceptions.Timeout) as e:
        msg: str = f"{epic_mobile_store_name(platform)} timed out: {e}"
        raise EpicMobileStoreError(msg) from e
    except curl_requests.exceptions.RequestException as e:
        msg = f"{epic_mobile_store_name(platform)} request failed: {e}"
        raise EpicMobileStoreError(msg) from e

    if not response.ok:
        msg = f"{epic_mobile_store_name(platform)} returned HTTP {response.status_code}"
        raise EpicMobileStoreError(msg)

    try:
        payload: JsonValue = response.json()
    except ValueError as e:
        msg = f"{epic_mobile_store_name(platform)} returned invalid JSON: {e}"
        raise EpicMobileStoreError(msg) from e

    return parse_epic_mobile_giveaways(payload, platform, now)


def _build_embed(giveaway: EpicMobileGiveaway) -> DiscordEmbed:
    """Build a Discord embed for a mobile giveaway.

    Returns:
        The embed ready to send to Discord.
    """
    embed = DiscordEmbed(description=giveaway.description)
    embed.set_image(url=giveaway.image)
    embed.set_timestamp()
    embed.add_embed_field(name="Platform", value=PLATFORM_NAMES[giveaway.platform], inline=True)

    if giveaway.end_date is not None:
        unix_end_date: int = int(giveaway.end_date.timestamp())
        embed.add_embed_field(name="Ends", value=f"<t:{unix_end_date}:R> (<t:{unix_end_date}:f>)", inline=True)

    embed.set_footer(text="Epic Games")
    embed.set_author(name=giveaway.title, url=giveaway.link, icon_url=EPIC_ICON_URL)
    return embed


def get_epic_mobile_giveaways(
    platforms: Iterable[EpicMobilePlatform] | None = None,
) -> list[tuple[DiscordEmbed, str]]:
    """Get new mobile giveaways for the enabled platforms.

    Each platform is requested separately so one store failing still lets the
    other platform's giveaway through.

    Returns:
        Tuples of Discord embeds and their stable giveaway IDs.
    """
    selected: tuple[EpicMobilePlatform, ...] = tuple(platforms) if platforms is not None else EPIC_MOBILE_PLATFORMS
    current_time: dt.datetime = dt.datetime.now(tz=dt.UTC)
    notified_games: list[tuple[DiscordEmbed, str]] = []

    for platform in selected:
        if not settings.is_platform_enabled(platform):
            continue

        try:
            giveaways: list[EpicMobileGiveaway] = fetch_epic_mobile_giveaways(platform, now=current_time)
        except (OSError, ValueError) as e:
            logger.error(f"Error fetching {epic_mobile_store_name(platform)} free game: {e}")
            continue

        for giveaway in giveaways:
            if giveaway.end_date is not None and giveaway.end_date < current_time:
                logger.debug(f"{giveaway.title}: Giveaway has ended, skipping.")
                continue
            if already_posted(game_service=GameService.EPIC, game_name=giveaway.id) or any(
                already_posted(game_service=GameService.EPIC, game_name=legacy_id) for legacy_id in giveaway.legacy_ids
            ):
                continue
            notified_games.append((_build_embed(giveaway), giveaway.id))

    return notified_games


def main() -> None:
    """Check for free Epic mobile giveaways and send them to Discord."""
    for embed, game_id in get_epic_mobile_giveaways():
        send_embed_webhook(embed=embed, game_id=game_id, game_service=GameService.EPIC)


if __name__ == "__main__":
    main()

from __future__ import annotations

from typing import TYPE_CHECKING

from discord_free_game_notifier import epic_mobile
from discord_free_game_notifier import epic_mobile_giveaways
from discord_free_game_notifier import webhook

if TYPE_CHECKING:
    from discord_webhook import DiscordEmbed


def main() -> None:
    """Check Epic mobile free games and send notifications.

    This includes both the manually curated `epic_mobile.json` entries and the
    automatically discovered Android/iOS giveaways.
    """
    free_games: list[tuple[DiscordEmbed, str]] | None = epic_mobile.get_epic_mobile_json_games()
    if free_games:
        for embed, game_id in free_games:
            webhook.send_embed_webhook(embed=embed, game_id=game_id, game_service=webhook.GameService.EPIC)

    for embed, game_id in epic_mobile_giveaways.get_epic_mobile_giveaways():
        webhook.send_embed_webhook(embed=embed, game_id=game_id, game_service=webhook.GameService.EPIC)


if __name__ == "__main__":
    main()

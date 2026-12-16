# tests/game/test_biomes.py
"""
Tests for server-wide biomes, scheduling, multipliers, and /biome command views.
"""

import time
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

import discord
from systems.core.database import db
from systems.game import biomes
from systems.game.biomes import (
    BIOMES,
    check_and_advance_biome,
    clear_active_biome,
    format_active_biome_banner,
    get_active_biome,
    set_next_biome_timestamp,
    trigger_biome,
)
from systems.bot.commands.biome import BiomeBrowserView, BiomeCommand
from systems.game.raritylist import RARITIES
from systems.game.utils import (
    RARITY_ID_TO_NAME,
    _WEBHOOK_CACHE,
    log_biome_event,
    roll_rarities,
)


@pytest.fixture(autouse=True)
def reset_biome_state():
    clear_active_biome()
    set_next_biome_timestamp(time.time() + 7200)
    yield
    clear_active_biome()


def test_all_biome_rarities_exist_in_raritylist():
    for biome_id, defn in BIOMES.items():
        assert defn["rarities"], f"Biome {biome_id} has no rarities"
        for rid in defn["rarities"]:
            assert rid in RARITY_ID_TO_NAME, (
                f"Biome {biome_id} references unknown rarity ID '{rid}'"
            )


def test_biome_trigger_and_expiration():
    now = 1_700_000_000.0
    state = trigger_biome(biome_id="jotunn_frost", multiplier=5.0, duration_seconds=1200, now=now)
    assert state["id"] == "jotunn_frost"
    assert state["multiplier"] == 5.0
    assert state["ends_at"] == now + 1200
    assert RARITY_ID_TO_NAME["jotunn"] in state["rarity_names"]

    active = get_active_biome(now=now + 600)
    assert active is not None
    assert active["id"] == "jotunn_frost"

    banner = format_active_biome_banner(now=now + 600)
    assert banner is not None
    assert "Jötunn Permafrost" in banner
    assert "x5" in banner
    assert "10m 0s" in banner

    expired = get_active_biome(now=now + 1201)
    assert expired is None


def test_check_and_advance_biome_triggers_when_scheduled():
    now = 1_700_000_000.0
    set_next_biome_timestamp(now + 100)

    assert check_and_advance_biome(now=now + 50) is None
    assert get_active_biome(now=now + 50) is None

    triggered = check_and_advance_biome(now=now + 100)
    assert triggered is not None
    assert 3.0 <= triggered["multiplier"] <= 10.0
    assert 15 * 60 <= triggered["duration_seconds"] <= 30 * 60
    assert get_active_biome(now=now + 100) is not None


@pytest.mark.asyncio
async def test_roll_rarities_applies_biome_multiplier(tmp_path):
    test_db = str(tmp_path / "test_biome_rolls.db")
    old_path = db.db_path
    await db.close()
    db.db_path = test_db
    await db.initialize()

    try:
        trigger_biome(biome_id="the_53_apparition", multiplier=10.0, duration_seconds=900)
        captured_weights = {}

        orig_choices = biomes.random.choices

        def spy_choices(population, weights=None, k=1):
            captured_weights["weights"] = list(weights)
            return orig_choices(population, weights=weights, k=k)

        with patch("systems.game.utils.random.choices", side_effect=spy_choices):
            res = await roll_rarities("user_biome_1", count=5, provided_luck=1.0)
            assert len(res) == 5

        idx_53 = next(i for i, r in enumerate(RARITIES) if r[2] == "53")
        idx_common = next(i for i, r in enumerate(RARITIES) if r[2] == "common")
        assert abs(captured_weights["weights"][idx_53] - (RARITIES[idx_53][1] * 10.0)) < 1e-12
        assert abs(captured_weights["weights"][idx_common] - RARITIES[idx_common][1]) < 1e-12
    finally:
        await db.close()
        db.db_path = old_path


@pytest.mark.asyncio
async def test_biome_command_and_browser():
    bot = MagicMock()
    cog = BiomeCommand(bot)
    inter = MagicMock()
    inter.user.id = 42
    inter.response.send_message = AsyncMock()
    inter.response.edit_message = AsyncMock()

    await cog.biome.callback(cog, inter)
    inter.response.send_message.assert_awaited_once()
    kwargs = inter.response.send_message.call_args.kwargs
    embed = kwargs["embed"]
    view: BiomeBrowserView = kwargs["view"]
    assert "No Biome" in embed.title

    trigger_biome(biome_id="solar_flare", multiplier=7.0, duration_seconds=1800)
    status_embed = view.format_embed()
    assert "Solar Flare" in status_embed.title
    assert any("x7" in f.value for f in status_embed.fields)

    await view.switch_to_browse(inter)
    assert view.mode == "browse"
    inter.response.edit_message.assert_awaited()


@pytest.mark.asyncio
async def test_log_biome_event_sends_embed_via_webhook():
    """Verify log_biome_event passes all required webhook args and sends the biome embed."""
    _WEBHOOK_CACHE.clear()
    mock_webhook = MagicMock(spec=discord.Webhook)
    mock_webhook.name = "Rarity Logger"
    mock_webhook.send = AsyncMock()

    mock_channel = MagicMock(spec=discord.TextChannel)
    mock_channel.id = 123456789
    mock_channel.name = "✨🎰・rare-rolls"
    mock_channel.webhooks = AsyncMock(return_value=[mock_webhook])

    mock_guild = MagicMock(spec=discord.Guild)
    mock_guild.text_channels = [mock_channel]

    mock_bot = MagicMock()
    mock_bot.get_guild.return_value = mock_guild
    mock_bot.user.display_avatar.url = "https://example.com/bot.png"

    state = trigger_biome(biome_id="solar_flare", multiplier=5.0, duration_seconds=900)
    await log_biome_event(mock_bot, state)

    mock_webhook.send.assert_awaited_once()
    send_kwargs = mock_webhook.send.call_args.kwargs
    assert send_kwargs["username"] == "Rarity Logger"
    assert send_kwargs["avatar_url"] == "https://example.com/bot.png"
    assert "Solar Flare" in send_kwargs["embed"].title
    _WEBHOOK_CACHE.clear()


def test_christmas_event_window_luck_and_cooldowns():
    import datetime
    from systems.game.biomes import (
        BIOME_COOLDOWN_MAX,
        BIOME_COOLDOWN_MIN,
        get_biome_cooldown_bounds,
    )
    from systems.game.events import (
        CHRISTMAS_RARITY_IDS,
        get_event_luck_multiplier,
        is_christmas_event,
    )

    dec_26 = datetime.datetime(2026, 12, 26, 12, 0, tzinfo=datetime.timezone.utc).timestamp()
    jan_05 = datetime.datetime(2027, 1, 5, 23, 59, tzinfo=datetime.timezone.utc).timestamp()
    jan_06 = datetime.datetime(2027, 1, 6, 0, 0, tzinfo=datetime.timezone.utc).timestamp()

    assert is_christmas_event(dec_26) is True
    assert is_christmas_event(jan_05) is True
    assert is_christmas_event(jan_06) is False

    assert get_event_luck_multiplier(dec_26) == 2.0
    assert get_event_luck_multiplier(jan_06) == 1.0

    assert get_biome_cooldown_bounds(dec_26) == (BIOME_COOLDOWN_MIN // 2, BIOME_COOLDOWN_MAX // 2)
    assert get_biome_cooldown_bounds(jan_06) == (BIOME_COOLDOWN_MIN, BIOME_COOLDOWN_MAX)

    xmas_biome = BIOMES["christmas"]
    assert set(xmas_biome["rarities"]) == CHRISTMAS_RARITY_IDS
    assert len(xmas_biome["rarities"]) == 5


@pytest.mark.asyncio
async def test_christmas_rarities_gated_outside_event(fresh_db):
    from systems.game.events import CHRISTMAS_RARITY_IDS

    await fresh_db.ensure_user("u_xmas_gate")
    xmas_indices = [i for i, r in enumerate(RARITIES) if r[2] in CHRISTMAS_RARITY_IDS]
    assert len(xmas_indices) == 5

    captured = {}

    def spy_choices(population, weights=None, k=1):
        captured["weights"] = list(weights)
        return [population[0]] * k

    with (
        patch("systems.game.utils.is_christmas_event", return_value=False),
        patch("systems.game.utils.random.choices", side_effect=spy_choices),
    ):
        await roll_rarities("u_xmas_gate", count=1, provided_luck=1.0)
        assert all(captured["weights"][i] == 0.0 for i in xmas_indices)

    with (
        patch("systems.game.utils.is_christmas_event", return_value=True),
        patch("systems.game.utils.random.choices", side_effect=spy_choices),
    ):
        await roll_rarities("u_xmas_gate", count=1, provided_luck=1.0)
        assert all(captured["weights"][i] > 0.0 for i in xmas_indices)

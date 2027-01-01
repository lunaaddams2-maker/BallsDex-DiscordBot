from datetime import datetime, timedelta, timezone
import random
from typing import TYPE_CHECKING

import discord
from asgiref.sync import sync_to_async
from discord import app_commands
from discord.ext import commands
from django.db import connection, transaction
from django.db.models import F

if TYPE_CHECKING:
    from ballsdex.core.bot import BallsDexBot

EST_OFFSET = timezone(timedelta(hours=-5))
DAILY_MIN = 60
DAILY_MAX = 100


def _reset_key_and_ts() -> tuple[str, int]:
    now = datetime.now(EST_OFFSET)
    shifted = now - timedelta(hours=19)
    target = now.replace(hour=19, minute=0, second=0, microsecond=0)
    if now >= target:
        target += timedelta(days=1)
    return shifted.strftime("%Y-%m-%d"), int(target.timestamp())


@sync_to_async
def _claim_daily(user_id: int) -> tuple[bool, int, int]:
    from bd_models.models import Player

    reset_key, reset_ts = _reset_key_and_ts()
    with transaction.atomic():
        with connection.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sp_daily_bux (
                    user_id BIGINT PRIMARY KEY,
                    last_reset_key TEXT NOT NULL,
                    last_amount INTEGER NOT NULL
                )
                """
            )
            cur.execute(
                "SELECT last_reset_key, last_amount FROM sp_daily_bux WHERE user_id = %s FOR UPDATE",
                [user_id],
            )
            row = cur.fetchone()
            if row and row[0] == reset_key:
                return False, row[1], reset_ts

            amount = random.randint(DAILY_MIN, DAILY_MAX)
            cur.execute(
                """
                INSERT INTO sp_daily_bux (user_id, last_reset_key, last_amount)
                VALUES (%s, %s, %s)
                ON CONFLICT (user_id)
                DO UPDATE SET last_reset_key = EXCLUDED.last_reset_key, last_amount = EXCLUDED.last_amount
                """,
                [user_id, reset_key, amount],
            )
        player, _ = Player.objects.get_or_create(discord_id=user_id)
        Player.objects.filter(pk=player.pk).update(money=F("money") + amount)
    return True, amount, reset_ts


class SquareBux(commands.Cog):
    def __init__(self, bot: "BallsDexBot") -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        existing = self.bot.tree.get_command("squarebux")
        if isinstance(existing, app_commands.Group):
            if existing.get_command("daily") is None:
                existing.add_command(
                    app_commands.Command(
                        name="daily",
                        description="Claim 60-100 Squarebux (resets daily at 7 PM EST).",
                        callback=self.daily,
                    )
                )
        else:
            grp = app_commands.Group(name="squarebux", description="Daily Squarebux claims.")
            grp.add_command(
                app_commands.Command(
                    name="daily",
                    description="Claim 60-100 Squarebux (resets daily at 7 PM EST).",
                    callback=self.daily,
                )
            )
            self.bot.tree.add_command(grp)

    async def daily(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        claimed, amount, reset_ts = await _claim_daily(interaction.user.id)
        if claimed:
            await interaction.followup.send(
                f"You claimed **{amount} Squarebux**! Next reset: <t:{reset_ts}:R> (7:00 PM EST)."
            )
        else:
            await interaction.followup.send(
                f"You already claimed **{amount} Squarebux** today. Next reset: <t:{reset_ts}:R> (7:00 PM EST).",
                ephemeral=True,
            )

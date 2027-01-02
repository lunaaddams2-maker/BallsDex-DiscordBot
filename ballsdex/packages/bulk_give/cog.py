from typing import TYPE_CHECKING

import discord
from asgiref.sync import sync_to_async
from discord import app_commands
from discord.ext import commands

if TYPE_CHECKING:
    from ballsdex.core.bot import BallsDexBot


@sync_to_async
def _fetch_square_choices(query: str) -> list[tuple[str, int]]:
    from bd_models.models import Ball

    qs = Ball.objects.all().order_by("country")
    if query:
        qs = qs.filter(country__icontains=query)
    return list(qs.values_list("country", "pk")[:25])


@sync_to_async
def _fetch_special_choices(query: str) -> list[tuple[str, int]]:
    from bd_models.models import Special

    qs = Special.objects.all().order_by("name")
    if query:
        qs = qs.filter(name__icontains=query)
    return list(qs.values_list("name", "pk")[:25])


@sync_to_async
def _bulk_give_squares(
    user_id: int,
    square_ref: str,
    amount: int,
    special_ref: str | None,
) -> tuple[bool, str]:
    from django.db import transaction
    from bd_models.models import Ball, BallInstance, Player, Special

    if square_ref.isdigit():
        ball = Ball.objects.filter(pk=int(square_ref)).first()
    else:
        ball = Ball.objects.filter(country__iexact=square_ref.strip()).first()
    if ball is None:
        return False, f"Square `{square_ref}` not found."

    special = None
    if special_ref:
        if special_ref.isdigit():
            special = Special.objects.filter(pk=int(special_ref)).first()
        else:
            special = Special.objects.filter(name__iexact=special_ref.strip()).first()
        if special is None:
            return False, f"Special `{special_ref}` not found."

    with transaction.atomic():
        player, _ = Player.objects.get_or_create(discord_id=user_id)
        instances = [
            BallInstance(ball=ball, player=player, special=special)
            for _ in range(amount)
        ]
        BallInstance.objects.bulk_create(instances, batch_size=500)

    label = f"{special.name} " if special else ""
    return True, f"Gave **{amount:,}x {label}{ball.country}** to <@{user_id}>."


class BulkGiveCog(commands.Cog):
    def __init__(self, bot: "BallsDexBot") -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        admin_grp = self.bot.tree.get_command("admin")
        if not isinstance(admin_grp, app_commands.Group):
            admin_grp = app_commands.Group(name="admin", description="Admin commands.")
            self.bot.tree.add_command(admin_grp)

        squares_grp = admin_grp.get_command("squares")
        if not isinstance(squares_grp, app_commands.Group):
            squares_grp = app_commands.Group(
                name="squares", description="Admin Square commands."
            )
            admin_grp.add_command(squares_grp)

        bulk_grp = squares_grp.get_command("bulk")
        if not isinstance(bulk_grp, app_commands.Group):
            bulk_grp = app_commands.Group(
                name="bulk", description="Bulk Square management."
            )
            squares_grp.add_command(bulk_grp)

        if bulk_grp.get_command("give") is None:
            bulk_grp.add_command(
                app_commands.Command(
                    name="give",
                    description="Give any amount of a Square (and optional special) to a player.",
                    callback=self.bulk_give,
                )
            )

    async def square_ac(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        rows = await _fetch_square_choices(current)
        return [app_commands.Choice(name=name[:100], value=str(pk)) for name, pk in rows]

    async def special_ac(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        rows = await _fetch_special_choices(current)
        return [app_commands.Choice(name=name[:100], value=str(pk)) for name, pk in rows]

    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(
        square="Pick the Square to give",
        user="Player receiving the Squares",
        amount="How many to give (any positive amount)",
        special="Optional special from your specials list",
    )
    @app_commands.autocomplete(square=square_ac, special=special_ac)
    async def bulk_give(
        self,
        interaction: discord.Interaction,
        square: str,
        user: discord.Member,
        amount: app_commands.Range[int, 1],
        special: str | None = None,
    ) -> None:
        if amount < 1:
            await interaction.response.send_message(
                "Amount must be at least `1`.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        _, msg = await _bulk_give_squares(user.id, square, amount, special)
        await interaction.followup.send(msg, ephemeral=True)

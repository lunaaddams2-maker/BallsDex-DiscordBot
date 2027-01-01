from typing import TYPE_CHECKING
import random

import discord
from asgiref.sync import sync_to_async
from discord import app_commands
from discord.ext import commands
from django.db import connection, transaction
from django.db.models import F

if TYPE_CHECKING:
    from ballsdex.core.bot import BallsDexBot

START_MP = 60
MP_PER_TURN = 5


def _ensure_battle_tables() -> None:
    with transaction.atomic():
        with connection.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sq_battle_decks (
                    user_id BIGINT NOT NULL,
                    name TEXT NOT NULL,
                    instance_ids TEXT NOT NULL,
                    PRIMARY KEY (user_id, name)
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sq_battle_results (
                    id SERIAL PRIMARY KEY,
                    winner_id BIGINT NOT NULL,
                    loser_id BIGINT NOT NULL,
                    wager INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )


@sync_to_async
def _save_deck(user_id: int, name: str, raw_ids: str, allow_dupes: bool = True) -> tuple[bool, str]:
    from bd_models.models import BallInstance

    _ensure_battle_tables()
    tokens = [t.strip().lstrip("#").upper() for t in raw_ids.split(",") if t.strip()]
    if len(tokens) < 3 or len(tokens) > 10:
        return False, "A deck must have between **3 and 10** Squares (comma-separated hex IDs)."
    if not allow_dupes and len(set(tokens)) != len(tokens):
        return False, "Duplicate Squares are not allowed in this deck."

    resolved: list[str] = []
    for tok in tokens:
        try:
            pk = int(tok, 16)
        except ValueError:
            return False, f"`#{tok}` is not a valid Square hex ID."
        inst = BallInstance.objects.filter(pk=pk, player__discord_id=user_id).select_related("ball").first()
        if inst is None:
            return False, f"You do not own Square `#{tok}`."
        resolved.append(f"{inst.pk:X}")

    with transaction.atomic():
        with connection.cursor() as cur:
            cur.execute(
                """
                INSERT INTO sq_battle_decks (user_id, name, instance_ids)
                VALUES (%s, %s, %s)
                ON CONFLICT (user_id, name)
                DO UPDATE SET instance_ids = EXCLUDED.instance_ids
                """,
                [user_id, name.strip(), ",".join(resolved)],
            )
    return True, f"Saved deck **{name.strip()}** with **{len(resolved)}** Squares."


@sync_to_async
def _load_team(user_id: int, deck_name: str, buffs: bool) -> list[dict] | None:
    from bd_models.models import BallInstance

    _ensure_battle_tables()
    with connection.cursor() as cur:
        cur.execute(
            "SELECT instance_ids FROM sq_battle_decks WHERE user_id = %s AND LOWER(name) = LOWER(%s)",
            [user_id, deck_name.strip()],
        )
        row = cur.fetchone()
    if not row:
        return None
    team = []
    for hx in row[0].split(","):
        inst = BallInstance.objects.filter(pk=int(hx, 16), player__discord_id=user_id).select_related("ball").first()
        if inst is None:
            return None
        hp = int(getattr(inst, "health", 100) or 100)
        atk = int(getattr(inst, "attack", 50) or 50)
        if not buffs:
            hp = int(getattr(inst.ball, "health", hp) or hp)
            atk = int(getattr(inst.ball, "attack", atk) or atk)
        team.append(
            {
                "hex": f"{inst.pk:X}",
                "name": inst.ball.country,
                "hp": max(1, hp),
                "atk": max(1, atk),
                "mp": random.randint(0, 40),
            }
        )
    return team


@sync_to_async
def _finish_match(winner_id: int, loser_id: int, wager: int) -> None:
    from bd_models.models import Player

    _ensure_battle_tables()
    with transaction.atomic():
        if wager > 0:
            w_player, _ = Player.objects.get_or_create(discord_id=winner_id)
            l_player, _ = Player.objects.get_or_create(discord_id=loser_id)
            Player.objects.filter(pk=w_player.pk).update(money=F("money") + wager)
            Player.objects.filter(pk=l_player.pk).update(money=F("money") - wager)
        with connection.cursor() as cur:
            cur.execute(
                "INSERT INTO sq_battle_results (winner_id, loser_id, wager) VALUES (%s, %s, %s)",
                [winner_id, loser_id, wager],
            )


def _format_team(label: str, status: str, team: list[dict]) -> str:
    power = sum(u["hp"] + u["atk"] for u in team)
    lines = [f"**{label}'s team** — {status}"]
    for u in team:
        lines.append(f"`#{u['hex']}` **{u['name']}** {u['hp']} HP · {u['atk']} ATK · {u['mp']} MP")
    lines.append(f"Team power: **{power:,}**")
    return "\n".join(lines)


class BattleView(discord.ui.View):
    def __init__(
        self,
        challenger: discord.abc.User,
        opponent: discord.abc.User,
        p1_team: list[dict],
        wager: int,
        buffs: bool,
        duplicates: bool,
        abilities: bool,
    ) -> None:
        super().__init__(timeout=300)
        self.challenger = challenger
        self.opponent = opponent
        self.p1_team = p1_team
        self.p2_team: list[dict] | None = None
        self.wager = wager
        self.buffs = buffs
        self.duplicates = duplicates
        self.abilities = abilities
        self.manpower = {challenger.id: START_MP, opponent.id: START_MP}
        self.turn_id = challenger.id
        self.ended = False

    def render(self, footer: str = "") -> str:
        buff_txt = "buffs on" if self.buffs else "buffs off"
        dupe_txt = "duplicates allowed" if self.duplicates else "no duplicates"
        abil_txt = "abilities on" if self.abilities else "abilities off"
        header = (
            f"Hey {self.opponent.mention}, **{self.challenger.display_name}** is challenging you to a battle!\n"
            f"**Battle Setup**\n"
            f"{len(self.p1_team)} Squares · {buff_txt} · {dupe_txt} · {abil_txt} · "
            f"{START_MP} manpower (+{MP_PER_TURN}/turn)"
        )
        if self.wager > 0:
            header += f" · **{self.wager:,}** Squarebux wager"
        p1_txt = _format_team(self.challenger.display_name, "Locked in", self.p1_team)
        if self.p2_team is None:
            p2_txt = f"**{self.opponent.display_name}'s team** — Waiting for deck"
        else:
            p2_txt = _format_team(self.opponent.display_name, "Locked in", self.p2_team)
        body = f"{header}\n\n{p1_txt}\n\n— vs —\n{p2_txt}"
        if footer:
            body += f"\n\n{footer}"
        return body

    @discord.ui.button(label="Attack", style=discord.ButtonStyle.primary)
    async def attack_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self.ended or self.p2_team is None:
            await interaction.response.send_message("Waiting for both teams to lock in.", ephemeral=True)
            return
        if interaction.user.id != self.turn_id:
            await interaction.response.send_message("It is not your turn.", ephemeral=True)
            return
        atk_team = self.p1_team if self.turn_id == self.challenger.id else self.p2_team
        def_team = self.p2_team if self.turn_id == self.challenger.id else self.p1_team
        attacker = next(u for u in atk_team if u["hp"] > 0)
        defender = next(u for u in def_team if u["hp"] > 0)
        mp_bonus = 0
        if self.abilities and self.manpower[self.turn_id] >= 20:
            self.manpower[self.turn_id] -= 20
            mp_bonus = attacker["mp"] * 2
        dmg = attacker["atk"] + mp_bonus
        defender["hp"] = max(0, defender["hp"] - dmg)
        self.manpower[self.turn_id] += MP_PER_TURN

        if all(u["hp"] <= 0 for u in def_team):
            self.ended = True
            loser = self.opponent if interaction.user.id == self.challenger.id else self.challenger
            await _finish_match(interaction.user.id, loser.id, self.wager)
            await _sp_record_battle(interaction.user.id, loser.id)
            for item in self.children:
                item.disabled = True
            await interaction.response.edit_message(
                content=self.render(f"**{interaction.user.display_name}** won the battle!"),
                view=self,
            )
            return

        self.turn_id = self.opponent.id if self.turn_id == self.challenger.id else self.challenger.id
        next_user = self.challenger if self.turn_id == self.challenger.id else self.opponent
        await interaction.response.edit_message(
            content=self.render(
                f"**{attacker['name']}** dealt **{dmg}** damage to **{defender['name']}**. "
                f"Next turn: {next_user.mention} ({self.manpower[self.turn_id]} MP)."
            ),
            view=self,
        )

    @discord.ui.button(label="Forfeit / Cancel", style=discord.ButtonStyle.danger)
    async def forfeit_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id not in (self.challenger.id, self.opponent.id):
            await interaction.response.send_message("Only players in this battle can cancel.", ephemeral=True)
            return
        self.ended = True
        for item in self.children:
            item.disabled = True
        verb = "cancelled" if self.p2_team is None else "forfeited"
        await interaction.response.edit_message(
            content=self.render(f"**{interaction.user.display_name}** {verb} the battle (does not count for SquarePass)."),
            view=self,
        )


class Battle(commands.Cog):
    def __init__(self, bot: "BallsDexBot") -> None:
        self.bot = bot
        self._active: dict[int, BattleView] = {}

    async def cog_load(self) -> None:
        battle_grp = self.bot.tree.get_command("battle")
        if not isinstance(battle_grp, app_commands.Group):
            battle_grp = app_commands.Group(name="battle", description="PvP Square battles and decks.")
            self.bot.tree.add_command(battle_grp)

        deck_grp = battle_grp.get_command("deck")
        if not isinstance(deck_grp, app_commands.Group):
            deck_grp = app_commands.Group(name="deck", description="Manage named battle decks (3-10 Squares).")
            battle_grp.add_command(deck_grp)

        if deck_grp.get_command("create") is None:
            deck_grp.add_command(
                app_commands.Command(
                    name="create",
                    description="Save a named battle deck of 3 to 10 Squares (comma-separated hex IDs).",
                    callback=self.deck_create,
                )
            )
        if battle_grp.get_command("start") is None:
            battle_grp.add_command(
                app_commands.Command(
                    name="start",
                    description="Challenge another player to a PvP battle.",
                    callback=self.battle_start,
                )
            )
        if battle_grp.get_command("accept") is None:
            battle_grp.add_command(
                app_commands.Command(
                    name="accept",
                    description="Lock in your named deck for a pending battle in this channel.",
                    callback=self.battle_accept,
                )
            )

    @app_commands.describe(name="Deck name", squares="3 to 10 Square hex IDs separated by commas")
    async def deck_create(self, interaction: discord.Interaction, name: str, squares: str) -> None:
        await interaction.response.defer(ephemeral=True)
        ok, msg = await _save_deck(interaction.user.id, name, squares)
        await interaction.followup.send(msg, ephemeral=True)

    @app_commands.describe(
        opponent="Player to challenge",
        deck="Your saved deck name",
        wager="Optional Squarebux wager",
        buffs="Include card stat buffs",
        duplicates="Allow duplicate Squares",
        abilities="Enable MP abilities",
    )
    async def battle_start(
        self,
        interaction: discord.Interaction,
        opponent: discord.Member,
        deck: str,
        wager: int = 0,
        buffs: bool = True,
        duplicates: bool = True,
        abilities: bool = True,
    ) -> None:
        if opponent.bot or opponent.id == interaction.user.id:
            await interaction.response.send_message("Pick another human player to battle.", ephemeral=True)
            return
        if wager < 0:
            await interaction.response.send_message("Wager cannot be negative.", ephemeral=True)
            return
        await interaction.response.defer()
        team = await _load_team(interaction.user.id, deck, buffs)
        if not team:
            await interaction.followup.send(
                f"Deck **{deck}** not found or missing Squares. Create one with `/battle deck create`.",
                ephemeral=True,
            )
            return
        if not duplicates and len({u["name"] for u in team}) != len(team):
            await interaction.followup.send("That deck contains duplicate Squares.", ephemeral=True)
            return
        view = BattleView(interaction.user, opponent, team, wager, buffs, duplicates, abilities)
        self._active[interaction.channel_id] = view
        await interaction.followup.send(
            content=view.render(f"{opponent.mention}, run `/battle accept deck:<name>` to lock in your team."),
            view=view,
        )

    @app_commands.describe(deck="Your saved deck name")
    async def battle_accept(self, interaction: discord.Interaction, deck: str) -> None:
        view = self._active.get(interaction.channel_id)
        if view is None or view.ended or view.opponent.id != interaction.user.id or view.p2_team is not None:
            await interaction.response.send_message("No open battle challenge for you in this channel.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        team = await _load_team(interaction.user.id, deck, view.buffs)
        if not team:
            await interaction.followup.send(f"Deck **{deck}** not found or missing Squares.", ephemeral=True)
            return
        if len(team) != len(view.p1_team):
            await interaction.followup.send(
                f"Your deck must have **{len(view.p1_team)}** Squares to match this battle.",
                ephemeral=True,
            )
            return
        if not view.duplicates and len({u["name"] for u in team}) != len(team):
            await interaction.followup.send("Duplicates are turned off for this battle.", ephemeral=True)
            return
        view.p2_team = team
        await interaction.followup.send(f"Locked in **{deck}**!", ephemeral=True)
        if interaction.channel is not None:
            await interaction.channel.send(
                content=view.render(f"Both teams locked in! First turn: {view.challenger.mention} ({START_MP} MP)."),
                view=view,
            )


async def _sp_record_battle(winner_id: int, loser_id: int) -> None:
    try:
        from asgiref.sync import sync_to_async
        from ballsdex.packages.squarepass.tracker import record_progress
        fn = sync_to_async(record_progress)
        await fn(winner_id, "battle_play", 1)
        await fn(loser_id, "battle_play", 1)
        await fn(winner_id, "battle_win", 1)
    except Exception:
        pass

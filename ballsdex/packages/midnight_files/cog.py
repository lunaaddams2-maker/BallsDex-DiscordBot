from __future__ import annotations

import json
import random
import re
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Optional

import discord
from asgiref.sync import sync_to_async
from bd_models.models import Ball, BallInstance, Player, Special
from discord import app_commands
from discord.ext import commands
from django.db import connection, transaction
from django.db.models import F
from settings.models import settings

from .db import EVENT_SLUG, init_hunt_schema

if TYPE_CHECKING:
    from ballsdex.core.bot import BallsDexBot

CHALLENGE_REWARD_BUX = 100
PLACEMENT_REWARDS = {
    1: {"bux": 15000, "rarity": "Mythical"},
    2: {"bux": 9000, "rarity": "Mythical"},
    3: {"bux": 7000, "rarity": "Shiny"},
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def normalize_text(raw: str) -> str:
    cleaned = raw.strip().lower()
    cleaned = re.sub(r"[^a-z0-9\s-]", "", cleaned)
    return re.sub(r"\s+", " ", cleaned)


async def grant_special_square(discord_id: int, rarity_name: str) -> BallInstance:
    player, _ = await Player.objects.aget_or_create(discord_id=discord_id)
    special = await Special.objects.aget(name__iexact=rarity_name)
    ball = await Ball.objects.order_by("?").afirst()
    return await BallInstance.objects.acreate(
        ball=ball,
        player=player,
        attack_bonus=random.randint(-settings.max_attack_bonus, settings.max_attack_bonus),
        health_bonus=random.randint(-settings.max_health_bonus, settings.max_health_bonus),
        special=special,
    )


def _credit_bux_in_tx(cur, event_id: int, key: str, user_id: int, amount: int, kind: str) -> bool:
    cur.execute(
        """
        INSERT INTO mf_reward_ledger
        (idempotency_key, event_id, recipient_user_id, reward_kind, amount, rarity, granted_at)
        VALUES (%s, %s, %s, %s, %s, NULL, %s)
        ON CONFLICT (idempotency_key) DO NOTHING
        """,
        [key, event_id, user_id, kind, amount, utc_now()],
    )
    if cur.rowcount == 1:
        player, _ = Player.objects.get_or_create(discord_id=user_id)
        Player.objects.filter(pk=player.pk).update(money=F("money") + amount)
        return True
    return False


def _participant_for_user(cur, event_id: int, user_id: int) -> tuple[str, int, str]:
    cur.execute(
        """
        SELECT t.id, t.name
        FROM mf_team_members m
        JOIN mf_teams t ON t.id = m.team_id
        WHERE m.event_id = %s AND m.user_id = %s AND m.left_at IS NULL
        """,
        [event_id, user_id],
    )
    row = cur.fetchone()
    if row:
        return "team", row[0], row[1]
    return "solo", user_id, f"<@{user_id}>"


class MidnightFilesCog(commands.Cog):
    hunt_group = app_commands.Group(name="hunt", description="The Midnight Files treasure hunt")
    team_group = app_commands.Group(name="team", description="Manage your Midnight Files team")
    admin_group = app_commands.Group(name="huntadmin", description="Admin controls for The Midnight Files")

    def __init__(self, bot: "BallsDexBot"):
        self.bot = bot

    async def cog_load(self) -> None:
        await init_hunt_schema()

    def _is_admin(self, interaction: discord.Interaction) -> bool:
        return bool(interaction.guild and interaction.user.guild_permissions.administrator)

    async def _announce(self, channel_id: Optional[int], text: str) -> None:
        if not channel_id:
            return
        channel = self.bot.get_channel(channel_id)
        if isinstance(channel, discord.TextChannel):
            await channel.send(text)

    @hunt_group.command(name="progress", description="View your current Midnight Files case progress.")
    async def hunt_progress(self, interaction: discord.Interaction) -> None:
        @sync_to_async
        def load_state():
            with transaction.atomic():
                with connection.cursor() as cur:
                    cur.execute("SELECT id, status FROM mf_events WHERE slug = %s", [EVENT_SLUG])
                    event_id, status = cur.fetchone()
                    p_type, p_id, p_label = _participant_for_user(cur, event_id, interaction.user.id)
                    cur.execute(
                        """
                        INSERT INTO mf_progress (event_id, participant_type, participant_id)
                        VALUES (%s, %s, %s)
                        ON CONFLICT (event_id, participant_type, participant_id) DO NOTHING
                        """,
                        [event_id, p_type, p_id],
                    )
                    cur.execute(
                        """
                        SELECT current_challenge, completed_count, completed_at
                        FROM mf_progress
                        WHERE event_id = %s AND participant_type = %s AND participant_id = %s
                        """,
                        [event_id, p_type, p_id],
                    )
                    current_num, done_count, completed_at = cur.fetchone()
                    cur.execute(
                        """
                        SELECT COUNT(*) + 1 FROM mf_progress
                        WHERE event_id = %s AND (
                            completed_count > %s
                            OR (completed_count = %s AND completed_at IS NOT NULL AND %s IS NOT NULL AND completed_at < %s)
                        )
                        """,
                        [event_id, done_count, done_count, completed_at, completed_at],
                    )
                    rank = cur.fetchone()[0]
                    cur.execute(
                        """
                        SELECT COALESCE(SUM(amount), 0) FROM mf_reward_ledger
                        WHERE event_id = %s AND recipient_user_id = %s AND reward_kind = 'challenge_bux'
                        """,
                        [event_id, interaction.user.id],
                    )
                    earned = cur.fetchone()[0]
                    challenge = None
                    if done_count < 15:
                        cur.execute(
                            """
                            SELECT act, title, mechanic, prompt, image_url
                            FROM mf_challenges WHERE event_id = %s AND number = %s
                            """,
                            [event_id, current_num],
                        )
                        challenge = cur.fetchone()
            return status, p_type, p_label, current_num, done_count, completed_at, rank, earned, challenge

        status, p_type, p_label, current_num, done_count, completed_at, rank, earned, ch = await load_state()
        embed = discord.Embed(title="The Midnight Files", color=0x1F2937)
        embed.add_field(name="Event Status", value=status.title(), inline=True)
        embed.add_field(name="Mode", value=f"{p_type.title()} ({p_label})", inline=True)
        embed.add_field(name="Progress", value=f"{done_count}/15 | Rank #{rank}", inline=True)
        embed.add_field(name="Your Challenge Earnings", value=f"{earned} ballsbux", inline=True)
        if ch is None:
            embed.description = f"Case closed at `{completed_at}`. The original Golden Square never left the archive."
        else:
            act, title, mechanic, prompt, img = ch
            embed.add_field(name=f"Act {act} — File {current_num}: {title} ({mechanic})", value=prompt, inline=False)
            if img:
                embed.set_image(url=img)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @hunt_group.command(name="solve", description="Submit an answer for your current unlocked challenge.")
    async def hunt_solve(self, interaction: discord.Interaction, answer: str) -> None:
        @sync_to_async
        def submit():
            with transaction.atomic():
                with connection.cursor() as cur:
                    cur.execute("SELECT id, status, announce_chan FROM mf_events WHERE slug = %s", [EVENT_SLUG])
                    event_id, status, chan_id = cur.fetchone()
                    if status != "active":
                        return ("status", f"The Midnight Files is currently `{status}`.", None, [])
                    p_type, p_id, p_label = _participant_for_user(cur, event_id, interaction.user.id)
                    cur.execute(
                        """
                        INSERT INTO mf_progress (event_id, participant_type, participant_id)
                        VALUES (%s, %s, %s)
                        ON CONFLICT (event_id, participant_type, participant_id) DO NOTHING
                        """,
                        [event_id, p_type, p_id],
                    )
                    cur.execute(
                        """
                        SELECT current_challenge, completed_count FROM mf_progress
                        WHERE event_id = %s AND participant_type = %s AND participant_id = %s
                        FOR UPDATE
                        """,
                        [event_id, p_type, p_id],
                    )
                    current_num, done_count = cur.fetchone()
                    if done_count >= 15:
                        return ("done", "You have already completed all 15 files.", None, [])
                    cur.execute(
                        "SELECT title, clue_fragment, accepted_json FROM mf_challenges WHERE event_id = %s AND number = %s",
                        [event_id, current_num],
                    )
                    title, clue, accepted_json = cur.fetchone()
                    accepted = {normalize_text(a) for a in json.loads(accepted_json)}
                    if normalize_text(answer) not in accepted:
                        return ("wrong", f"Incorrect answer for File {current_num}. Re-check the evidence.", None, [])
                    now = utc_now()
                    cur.execute(
                        """
                        INSERT INTO mf_completions
                        (event_id, participant_type, participant_id, challenge_number, solved_by_user_id, solved_at)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        ON CONFLICT (event_id, participant_type, participant_id, challenge_number) DO NOTHING
                        """,
                        [event_id, p_type, p_id, current_num, interaction.user.id, now],
                    )
                    if cur.rowcount == 0:
                        return ("dup", f"File {current_num} was already solved for your entry.", None, [])
                    new_done = done_count + 1
                    cur.execute(
                        """
                        UPDATE mf_progress
                        SET current_challenge = %s, completed_count = %s,
                            completed_at = COALESCE(completed_at, %s)
                        WHERE event_id = %s AND participant_type = %s AND participant_id = %s
                        """,
                        [min(current_num + 1, 16), new_done, now if new_done == 15 else None, event_id, p_type, p_id],
                    )
                    if p_type == "team":
                        cur.execute("UPDATE mf_teams SET locked = 1 WHERE id = %s", [p_id])
                        cur.execute(
                            "SELECT user_id FROM mf_team_members WHERE event_id = %s AND team_id = %s AND left_at IS NULL",
                            [event_id, p_id],
                        )
                        recipients = [r[0] for r in cur.fetchall()]
                    else:
                        recipients = [interaction.user.id]
                    for uid in recipients:
                        _credit_bux_in_tx(
                            cur, event_id, f"mf:{event_id}:u{uid}:c{current_num}", uid, CHALLENGE_REWARD_BUX, "challenge_bux"
                        )
                    notes = [
                        f"File {current_num} ({title}) solved by {p_label}. "
                        + (f"File {current_num + 1} is now unlocked for them." if new_done < 15 else "All 15 files are closed.")
                    ]
                    if current_num == 5:
                        notes.append("Act II unlocked: Someone is lying inside the Archive.")
                    elif current_num == 10:
                        notes.append("Act III unlocked: The truth behind the vault is surfacing.")
                    return (
                        "ok",
                        f"Verified. File {current_num} ({title}) solved. Clue: `{clue}` (+{CHALLENGE_REWARD_BUX} ballsbux).",
                        chan_id,
                        notes,
                    )

        _, reply, chan_id, notes = await submit()
        for note in notes:
            await self._announce(chan_id, note)
        await interaction.response.send_message(reply, ephemeral=True)

    @team_group.command(name="create", description="Create a team for The Midnight Files.")
    async def team_create(self, interaction: discord.Interaction, team_name: str) -> None:
        norm = normalize_text(team_name)

        @sync_to_async
        def create():
            with transaction.atomic():
                with connection.cursor() as cur:
                    cur.execute("SELECT id FROM mf_events WHERE slug = %s", [EVENT_SLUG])
                    event_id = cur.fetchone()[0]
                    cur.execute(
                        "SELECT completed_count FROM mf_progress WHERE event_id = %s AND participant_type = 'solo' AND participant_id = %s",
                        [event_id, interaction.user.id],
                    )
                    row = cur.fetchone()
                    if row and row[0] > 0:
                        return "Solo progress is already locked; you cannot switch to a team."
                    cur.execute(
                        "INSERT INTO mf_teams (event_id, name, name_norm, captain_id, created_at) VALUES (%s, %s, %s, %s, %s) RETURNING id",
                        [event_id, team_name.strip(), norm, interaction.user.id, utc_now()],
                    )
                    team_id = cur.fetchone()[0]
                    cur.execute(
                        "INSERT INTO mf_team_members (event_id, team_id, user_id, joined_at) VALUES (%s, %s, %s, %s)",
                        [event_id, team_id, interaction.user.id, utc_now()],
                    )
            return f"Team `{team_name.strip()}` created."

        try:
            msg = await create()
        except Exception:
            msg = "Either that team name is taken or you are already in a team."
        await interaction.response.send_message(msg, ephemeral=True)

    @team_group.command(name="invite", description="Invite a player to your team.")
    async def team_invite(self, interaction: discord.Interaction, player: discord.Member) -> None:
        @sync_to_async
        def invite():
            with transaction.atomic():
                with connection.cursor() as cur:
                    cur.execute("SELECT id FROM mf_events WHERE slug = %s", [EVENT_SLUG])
                    event_id = cur.fetchone()[0]
                    cur.execute(
                        "SELECT id, name, locked FROM mf_teams WHERE event_id = %s AND captain_id = %s",
                        [event_id, interaction.user.id],
                    )
                    team = cur.fetchone()
                    if not team:
                        return "Only a team captain can send invites."
                    if team[2]:
                        return "Your team roster is locked after solving File 1."
                    cur.execute(
                        """
                        INSERT INTO mf_team_invites (event_id, team_id, invited_user_id, invited_by, created_at)
                        VALUES (%s, %s, %s, %s, %s)
                        ON CONFLICT (event_id, team_id, invited_user_id) DO NOTHING
                        """,
                        [event_id, team[0], player.id, interaction.user.id, utc_now()],
                    )
                    return f"Invited {player.mention} to `{team[1]}`."

        await interaction.response.send_message(await invite(), ephemeral=True)

    @team_group.command(name="join", description="Accept an invite and join a team.")
    async def team_join(self, interaction: discord.Interaction, team_name: str) -> None:
        norm = normalize_text(team_name)

        @sync_to_async
        def join():
            with transaction.atomic():
                with connection.cursor() as cur:
                    cur.execute("SELECT id, max_team_size FROM mf_events WHERE slug = %s", [EVENT_SLUG])
                    event_id, max_size = cur.fetchone()
                    cur.execute(
                        "SELECT id, name, locked FROM mf_teams WHERE event_id = %s AND name_norm = %s",
                        [event_id, norm],
                    )
                    team = cur.fetchone()
                    if not team or team[2]:
                        return "Team not found or already locked."
                    cur.execute(
                        "SELECT 1 FROM mf_team_invites WHERE event_id = %s AND team_id = %s AND invited_user_id = %s",
                        [event_id, team[0], interaction.user.id],
                    )
                    if not cur.fetchone():
                        return "You need an invite from that team's captain."
                    cur.execute(
                        "SELECT COUNT(*) FROM mf_team_members WHERE event_id = %s AND team_id = %s AND left_at IS NULL",
                        [event_id, team[0]],
                    )
                    if cur.fetchone()[0] >= max_size:
                        return "That team is full."
                    cur.execute(
                        "INSERT INTO mf_team_members (event_id, team_id, user_id, joined_at) VALUES (%s, %s, %s, %s)",
                        [event_id, team[0], interaction.user.id, utc_now()],
                    )
                    return f"Joined team `{team[1]}`."

        try:
            msg = await join()
        except Exception:
            msg = "You are already on a team for this event."
        await interaction.response.send_message(msg, ephemeral=True)

    @team_group.command(name="leave", description="Leave your team before File 1 is solved.")
    async def team_leave(self, interaction: discord.Interaction) -> None:
        @sync_to_async
        def leave():
            with transaction.atomic():
                with connection.cursor() as cur:
                    cur.execute("SELECT id FROM mf_events WHERE slug = %s", [EVENT_SLUG])
                    event_id = cur.fetchone()[0]
                    cur.execute(
                        """
                        SELECT t.locked FROM mf_team_members m
                        JOIN mf_teams t ON t.id = m.team_id
                        WHERE m.event_id = %s AND m.user_id = %s AND m.left_at IS NULL
                        """,
                        [event_id, interaction.user.id],
                    )
                    row = cur.fetchone()
                    if not row:
                        return "You are not in a team."
                    if row[0]:
                        return "Teams lock after solving File 1."
                    cur.execute(
                        "DELETE FROM mf_team_members WHERE event_id = %s AND user_id = %s",
                        [event_id, interaction.user.id],
                    )
                    return "You left your team."

        await interaction.response.send_message(await leave(), ephemeral=True)

    @team_group.command(name="info", description="Show your team roster and shared progress.")
    async def team_info(self, interaction: discord.Interaction) -> None:
        @sync_to_async
        def info():
            with connection.cursor() as cur:
                cur.execute("SELECT id FROM mf_events WHERE slug = %s", [EVENT_SLUG])
                event_id = cur.fetchone()[0]
                p_type, p_id, p_label = _participant_for_user(cur, event_id, interaction.user.id)
                if p_type != "team":
                    return "You are participating solo."
                cur.execute(
                    "SELECT user_id FROM mf_team_members WHERE event_id = %s AND team_id = %s AND left_at IS NULL",
                    [event_id, p_id],
                )
                roster = ", ".join(f"<@{r[0]}>" for r in cur.fetchall())
                cur.execute(
                    "SELECT completed_count FROM mf_progress WHERE event_id = %s AND participant_type = 'team' AND participant_id = %s",
                    [event_id, p_id],
                )
                row = cur.fetchone()
                return f"Team `{p_label}` | Solved: `{row[0] if row else 0}/15` | Members: {roster}"

        await interaction.response.send_message(await info(), ephemeral=True)

    @team_group.command(name="leaderboard", description="Show top teams in The Midnight Files.")
    async def team_leaderboard(self, interaction: discord.Interaction) -> None:
        @sync_to_async
        def board():
            with connection.cursor() as cur:
                cur.execute("SELECT id FROM mf_events WHERE slug = %s", [EVENT_SLUG])
                event_id = cur.fetchone()[0]
                cur.execute(
                    """
                    SELECT t.name, p.completed_count, p.completed_at
                    FROM mf_progress p
                    JOIN mf_teams t ON t.id = p.participant_id
                    WHERE p.event_id = %s AND p.participant_type = 'team' AND t.disqualified = 0
                    ORDER BY p.completed_count DESC, (p.completed_at IS NULL) ASC, p.completed_at ASC
                    LIMIT 10
                    """,
                    [event_id],
                )
                return cur.fetchall()

        rows = await board()
        lines = [
            f"{i}. {name} — {cnt}/15" + (f" (finished {ts})" if ts else "")
            for i, (name, cnt, ts) in enumerate(rows, start=1)
        ]
        await interaction.response.send_message("\n".join(lines) or "No teams ranked yet.")

    @admin_group.command(name="status", description="Set event status (draft, active, paused, ended) and channel.")
    async def admin_status(
        self,
        interaction: discord.Interaction,
        status: str,
        channel: Optional[discord.TextChannel] = None,
    ) -> None:
        if not self._is_admin(interaction):
            await interaction.response.send_message("Admin only.", ephemeral=True)
            return
        if status not in {"draft", "active", "paused", "ended"}:
            await interaction.response.send_message("Use: draft, active, paused, or ended.", ephemeral=True)
            return

        @sync_to_async
        def update():
            now = utc_now()
            with transaction.atomic():
                with connection.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE mf_events
                        SET status = %s,
                            announce_chan = COALESCE(%s, announce_chan),
                            started_at = CASE WHEN %s = 'active' AND started_at IS NULL THEN %s ELSE started_at END,
                            ended_at = CASE WHEN %s = 'ended' THEN %s ELSE ended_at END
                        WHERE slug = %s
                        """,
                        [status, channel.id if channel else None, status, now, status, now, EVENT_SLUG],
                    )

        await update()
        await interaction.response.send_message(f"Event status set to `{status}`.", ephemeral=True)

    @admin_group.command(name="distribute", description="Distribute final 1st, 2nd, and 3rd placement prizes once.")
    async def admin_distribute(self, interaction: discord.Interaction) -> None:
        if not self._is_admin(interaction):
            await interaction.response.send_message("Admin only.", ephemeral=True)
            return

        @sync_to_async
        def pick_winners():
            with transaction.atomic():
                with connection.cursor() as cur:
                    cur.execute("SELECT id, announce_chan FROM mf_events WHERE slug = %s", [EVENT_SLUG])
                    event_id, chan_id = cur.fetchone()
                    cur.execute(
                        """
                        SELECT participant_type, participant_id, completed_at
                        FROM mf_progress
                        WHERE event_id = %s AND completed_count = 15 AND completed_at IS NOT NULL
                        ORDER BY completed_at ASC
                        LIMIT 3
                        """,
                        [event_id],
                    )
                    resolved = []
                    for rank, (p_type, p_id, ts) in enumerate(cur.fetchall(), start=1):
                        prize = PLACEMENT_REWARDS[rank]
                        if p_type == "team":
                            cur.execute("SELECT captain_id FROM mf_teams WHERE id = %s", [p_id])
                            recipient = cur.fetchone()[0]
                        else:
                            recipient = p_id
                        _credit_bux_in_tx(
                            cur, event_id, f"mf:{event_id}:place:{rank}:bux", recipient, prize["bux"], "placement_bux"
                        )
                        cur.execute(
                            """
                            INSERT INTO mf_reward_ledger
                            (idempotency_key, event_id, recipient_user_id, reward_kind, amount, rarity, granted_at)
                            VALUES (%s, %s, %s, 'placement_square', 1, %s, %s)
                            ON CONFLICT (idempotency_key) DO NOTHING
                            """,
                            [f"mf:{event_id}:place:{rank}:square", event_id, recipient, prize["rarity"], utc_now()],
                        )
                        grant_sq = cur.rowcount == 1
                        resolved.append((rank, p_type, p_id, recipient, prize["rarity"], prize["bux"], ts, grant_sq))
                    return chan_id, resolved

        chan_id, resolved = await pick_winners()
        summary = []
        for rank, p_type, p_id, recipient, rarity, bux, ts, grant_sq in resolved:
            if grant_sq:
                await grant_special_square(recipient, rarity)
            summary.append(f"#{rank}: {p_type} `{p_id}` -> <@{recipient}> ({rarity} Square + {bux} ballsbux, {ts})")
        if summary:
            await self._announce(chan_id, "Final Midnight Files results:\n" + "\n".join(summary))
        await interaction.response.send_message("\n".join(summary) or "No finishers yet.", ephemeral=True)

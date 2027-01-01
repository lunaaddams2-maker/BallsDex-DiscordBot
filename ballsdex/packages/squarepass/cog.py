from typing import TYPE_CHECKING

import discord
from asgiref.sync import sync_to_async
from discord import app_commands
from discord.ext import commands
from django.db import connection, transaction

from ballsdex.packages.squarepass import tracker  # noqa: F401
from ballsdex.packages.squarepass.db import (
    DAILY_TASK_POOL,
    FREE_COST,
    MAX_LEVEL,
    MILESTONE_REWARDS,
    PREMIUM_COST,
    TEAM_MAX_SIZE,
    WEEKLY_TASK_POOL,
    XP_PER_LEVEL,
    daily_reset_key,
    end_season_early,
    extend_season,
    grant_pass,
    init_squarepass_schema,
    weekly_reset_key,
    xp_to_level,
)

if TYPE_CHECKING:
    from ballsdex.core.bot import BallsDexBot


@sync_to_async
def _ensure_tasks_and_status(user_id: int) -> dict:
    season_id = init_squarepass_schema()
    d_key = daily_reset_key()
    w_key = weekly_reset_key()
    with transaction.atomic():
        with connection.cursor() as cur:
            cur.execute(
                "SELECT ends_at, active FROM sp_seasons WHERE id = %s",
                [season_id],
            )
            ends_at, active = cur.fetchone()
            cur.execute(
                "SELECT tier, xp FROM sp_members WHERE season_id = %s AND user_id = %s",
                [season_id, user_id],
            )
            member = cur.fetchone()
            if member is None:
                return {
                    "enrolled": False,
                    "ends_ts": int(ends_at.timestamp()),
                    "active": active,
                }
            tier, xp = member
            for kind, key, pool in (
                ("daily", d_key, DAILY_TASK_POOL),
                ("weekly", w_key, WEEKLY_TASK_POOL),
            ):
                cur.execute(
                    """
                    SELECT COUNT(*) FROM sp_tasks
                    WHERE season_id = %s AND user_id = %s
                      AND period_kind = %s AND period_key = %s
                    """,
                    [season_id, user_id, kind, key],
                )
                if cur.fetchone()[0] == 0:
                    for task_key, label, goal, xp_reward in pool:
                        cur.execute(
                            """
                            INSERT INTO sp_tasks (
                                season_id, user_id, period_kind, period_key,
                                task_key, label, goal, xp_reward
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            [season_id, user_id, kind, key, task_key, label, goal, xp_reward],
                        )
            cur.execute(
                """
                SELECT period_kind, label, progress, goal, xp_reward, completed
                FROM sp_tasks
                WHERE season_id = %s AND user_id = %s
                  AND ((period_kind = 'daily' AND period_key = %s)
                    OR (period_kind = 'weekly' AND period_key = %s))
                ORDER BY id
                """,
                [season_id, user_id, d_key, w_key],
            )
            tasks = cur.fetchall()
    return {
        "enrolled": True,
        "tier": tier,
        "xp": xp,
        "level": xp_to_level(xp),
        "ends_ts": int(ends_at.timestamp()),
        "active": active,
        "tasks": tasks,
    }


@sync_to_async
def _accept_team_invite(owner_id: int, partner_id: int) -> tuple[bool, str]:
    season_id = init_squarepass_schema()
    with transaction.atomic():
        with connection.cursor() as cur:
            cur.execute(
                "SELECT team_id FROM sp_team_members WHERE season_id = %s AND user_id = %s",
                [season_id, partner_id],
            )
            if cur.fetchone() is not None:
                return False, "You are already on a SquarePass team this season."
            cur.execute(
                "SELECT team_id FROM sp_team_members WHERE season_id = %s AND user_id = %s",
                [season_id, owner_id],
            )
            existing = cur.fetchone()
            if existing is not None:
                team_id = existing[0]
            else:
                cur.execute(
                    """
                    INSERT INTO sp_teams (season_id, owner_id)
                    VALUES (%s, %s)
                    ON CONFLICT (season_id, owner_id) DO UPDATE SET owner_id = EXCLUDED.owner_id
                    RETURNING id
                    """,
                    [season_id, owner_id],
                )
                team_id = cur.fetchone()[0]
                cur.execute(
                    """
                    INSERT INTO sp_team_members (season_id, team_id, user_id)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (season_id, user_id) DO NOTHING
                    """,
                    [season_id, team_id, owner_id],
                )
            cur.execute(
                "SELECT COUNT(*) FROM sp_team_members WHERE season_id = %s AND team_id = %s",
                [season_id, team_id],
            )
            if cur.fetchone()[0] >= TEAM_MAX_SIZE:
                return False, "That team is already full (max 2 players)."
            cur.execute(
                """
                INSERT INTO sp_team_members (season_id, team_id, user_id)
                VALUES (%s, %s, %s)
                """,
                [season_id, team_id, partner_id],
            )
    return True, "Accepted!"


@sync_to_async
def _get_team_view(user_id: int) -> list[tuple[int, int]] | None:
    season_id = init_squarepass_schema()
    with connection.cursor() as cur:
        cur.execute(
            "SELECT team_id FROM sp_team_members WHERE season_id = %s AND user_id = %s",
            [season_id, user_id],
        )
        row = cur.fetchone()
        if row is None:
            return None
        team_id = row[0]
        cur.execute(
            """
            SELECT tm.user_id, COALESCE(m.xp, 0)
            FROM sp_team_members tm
            LEFT JOIN sp_members m
              ON m.season_id = tm.season_id AND m.user_id = tm.user_id
            WHERE tm.season_id = %s AND tm.team_id = %s
            ORDER BY tm.user_id
            """,
            [season_id, team_id],
        )
        return cur.fetchall()


class TeamInviteView(discord.ui.View):
    def __init__(self, owner_id: int, partner_id: int) -> None:
        super().__init__(timeout=86400)
        self.owner_id = owner_id
        self.partner_id = partner_id

    @discord.ui.button(label="Accept", style=discord.ButtonStyle.success)
    async def accept_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if interaction.user.id != self.partner_id:
            await interaction.response.send_message("This invite is not for you.", ephemeral=True)
            return
        ok, msg = await _accept_team_invite(self.owner_id, self.partner_id)
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(view=self)
        await interaction.followup.send(msg, ephemeral=True)

    @discord.ui.button(label="Decline", style=discord.ButtonStyle.danger)
    async def decline_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if interaction.user.id != self.partner_id:
            await interaction.response.send_message("This invite is not for you.", ephemeral=True)
            return
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(content="Invite declined.", view=self)


class SquarePass(commands.Cog):
    def __init__(self, bot: "BallsDexBot") -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        sp_grp = self.bot.tree.get_command("squarepass")
        if not isinstance(sp_grp, app_commands.Group):
            sp_grp = app_commands.Group(
                name="squarepass", description="Seasonal SquarePass progression and teams."
            )
            self.bot.tree.add_command(sp_grp)

        for name, desc, cb in (
            ("unlock", "Unlock Regular (5,000) or Premium (13,000) SquarePass.", self.sp_unlock),
            ("tasks", "View your SquarePass level, season timer, and tasks.", self.sp_tasks),
        ):
            if sp_grp.get_command(name) is None:
                sp_grp.add_command(app_commands.Command(name=name, description=desc, callback=cb))

        team_grp = sp_grp.get_command("team")
        if not isinstance(team_grp, app_commands.Group):
            team_grp = app_commands.Group(name="team", description="Manage your 2-player SquarePass team.")
            sp_grp.add_command(team_grp)
        for name, desc, cb in (
            ("create", "Invite 1 player by DM to join your SquarePass team.", self.team_create),
            ("view", "View your SquarePass team and combined XP.", self.team_view),
        ):
            if team_grp.get_command(name) is None:
                team_grp.add_command(app_commands.Command(name=name, description=desc, callback=cb))

        admin_grp = self.bot.tree.get_command("admin")
        if not isinstance(admin_grp, app_commands.Group):
            admin_grp = app_commands.Group(name="admin", description="Admin commands.")
            self.bot.tree.add_command(admin_grp)
        admin_sp = admin_grp.get_command("squarepass")
        if not isinstance(admin_sp, app_commands.Group):
            admin_sp = app_commands.Group(name="squarepass", description="Admin SquarePass controls.")
            admin_grp.add_command(admin_sp)
        for name, desc, cb in (
            ("give", "Grant SquarePass to a user (pre-orders).", self.admin_give),
            ("extend", "Extend the active SquarePass season.", self.admin_extend),
            ("end", "End the active SquarePass season early.", self.admin_end),
        ):
            if admin_sp.get_command(name) is None:
                admin_sp.add_command(app_commands.Command(name=name, description=desc, callback=cb))

    @app_commands.describe(tier="Choose regular (5,000) or premium (13,000)")
    @app_commands.choices(
        tier=[
            app_commands.Choice(name=f"Regular ({FREE_COST:,} Squarebux)", value="free"),
            app_commands.Choice(name=f"Premium ({PREMIUM_COST:,} Squarebux)", value="premium"),
        ]
    )
    async def sp_unlock(
        self, interaction: discord.Interaction, tier: app_commands.Choice[str]
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        _, msg = await sync_to_async(grant_pass)(interaction.user.id, tier.value, True)
        await interaction.followup.send(msg, ephemeral=True)

    async def sp_tasks(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        info = await _ensure_tasks_and_status(interaction.user.id)
        if not info["enrolled"]:
            await interaction.followup.send(
                f"Unlock SquarePass first with `/squarepass unlock` "
                f"(Regular: **{FREE_COST:,}** · Premium: **{PREMIUM_COST:,}** Squarebux). "
                f"Season ends <t:{info['ends_ts']}:R>.",
                ephemeral=True,
            )
            return
        lines = [
            f"**SquarePass ({info['tier'].title()})** · Level **{info['level']}/{MAX_LEVEL}** "
            f"(**{info['xp']:,} XP**, {XP_PER_LEVEL} XP/level) · Ends <t:{info['ends_ts']}:R>",
        ]
        for kind, label, prog, goal, xp_rew, done in info["tasks"]:
            mark = "Done" if done else f"{prog}/{goal}"
            lines.append(f"[{kind.title()}] {label} — {mark} (+{xp_rew} XP)")
        milestones = ", ".join(f"Lv {lvl}" for lvl in sorted(MILESTONE_REWARDS))
        lines.append(f"Milestones: {milestones}")
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @app_commands.describe(partner="Player to invite to your 2-player SquarePass team")
    async def team_create(
        self, interaction: discord.Interaction, partner: discord.Member
    ) -> None:
        if partner.bot or partner.id == interaction.user.id:
            await interaction.response.send_message("Pick another human player.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        view = TeamInviteView(interaction.user.id, partner.id)
        try:
            await partner.send(
                f"**{interaction.user.display_name}** invited you to join their team for SquarePass!",
                view=view,
            )
        except discord.Forbidden:
            await interaction.followup.send(
                f"Could not DM **{partner.display_name}** (their DMs are closed).",
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            f"Sent a SquarePass team invite DM to **{partner.display_name}**.",
            ephemeral=True,
        )

    async def team_view(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        rows = await _get_team_view(interaction.user.id)
        if not rows:
            await interaction.followup.send(
                "You are playing **solo**. Use `/squarepass team create` to invite a teammate (max 2).",
                ephemeral=True,
            )
            return
        total_xp = sum(xp for _, xp in rows)
        roster = "\n".join(f"<@{uid}> — **{xp:,} XP**" for uid, xp in rows)
        await interaction.followup.send(
            f"**SquarePass Team** ({len(rows)}/{TEAM_MAX_SIZE})\n{roster}\n**Total Team XP:** {total_xp:,}",
            ephemeral=True,
        )

    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(
        user="Player receiving SquarePass",
        premium="Grant Premium SquarePass",
        regular="Grant Regular SquarePass",
    )
    async def admin_give(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
        premium: bool = False,
        regular: bool = False,
    ) -> None:
        if not premium and not regular:
            await interaction.response.send_message(
                "Set `premium` or `regular` to `True`.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        tier = "premium" if premium else "free"
        _, msg = await sync_to_async(grant_pass)(user.id, tier, False)
        await interaction.followup.send(f"{user.mention}: {msg}", ephemeral=True)

    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(days="Days to add", hours="Hours to add")
    async def admin_extend(
        self, interaction: discord.Interaction, days: int = 0, hours: int = 0
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        ok, new_ts = await sync_to_async(extend_season)(days, hours)
        if not ok:
            await interaction.followup.send("Enter a positive number of days or hours.", ephemeral=True)
            return
        await interaction.followup.send(
            f"Extended SquarePass season. New end time: <t:{new_ts}:F> (<t:{new_ts}:R>).",
            ephemeral=True,
        )

    @app_commands.default_permissions(administrator=True)
    async def admin_end(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        ended_ts = await sync_to_async(end_season_early)()
        await interaction.followup.send(
            f"Ended the SquarePass season early (<t:{ended_ts}:F>).",
            ephemeral=True,
        )

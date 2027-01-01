from django.db import connection, transaction

from ballsdex.packages.squarepass.db import (
    DAILY_CLEAR_BONUS_XP,
    DAILY_TASK_POOL,
    MILESTONE_REWARDS,
    PREMIUM_XP_MULT,
    WEEKLY_TASK_POOL,
    daily_reset_key,
    init_squarepass_schema,
    weekly_reset_key,
    xp_to_level,
)


def _grant_milestone_reward(user_id: int, level: int) -> None:
    from django.db.models import F
    from bd_models.models import Ball, BallInstance, Player, Special

    rewards = MILESTONE_REWARDS.get(level, [])
    if not rewards:
        return
    player, _ = Player.objects.get_or_create(discord_id=user_id)
    for kind, label, qty in rewards:
        if kind == "bux":
            Player.objects.filter(pk=player.pk).update(money=F("money") + qty)
        elif kind == "special_square":
            ball = Ball.objects.order_by("?").first()
            if ball is None:
                continue
            special = Special.objects.filter(name__iexact=label).first()
            for _ in range(qty):
                BallInstance.objects.create(
                    ball=ball,
                    player=player,
                    special=special,
                )


def record_progress(user_id: int, task_key: str, amount: int = 1) -> int:
    if amount <= 0:
        return 0
    season_id = init_squarepass_schema()
    d_key = daily_reset_key()
    w_key = weekly_reset_key()
    gained_xp = 0

    with transaction.atomic():
        with connection.cursor() as cur:
            cur.execute(
                "SELECT active FROM sp_seasons WHERE id = %s",
                [season_id],
            )
            s_row = cur.fetchone()
            if not s_row or not s_row[0]:
                return 0

            cur.execute(
                """
                SELECT tier, xp FROM sp_members
                WHERE season_id = %s AND user_id = %s
                FOR UPDATE
                """,
                [season_id, user_id],
            )
            member = cur.fetchone()
            if member is None:
                return 0
            tier, current_xp = member
            old_level = xp_to_level(current_xp)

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
                    for t_key, label, goal, xp_reward in pool:
                        cur.execute(
                            """
                            INSERT INTO sp_tasks (
                                season_id, user_id, period_kind, period_key,
                                task_key, label, goal, xp_reward
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            [season_id, user_id, kind, key, t_key, label, goal, xp_reward],
                        )

            cur.execute(
                """
                SELECT id, period_kind, progress, goal, xp_reward
                FROM sp_tasks
                WHERE season_id = %s AND user_id = %s
                  AND task_key = %s AND completed = FALSE
                  AND ((period_kind = 'daily' AND period_key = %s)
                    OR (period_kind = 'weekly' AND period_key = %s))
                FOR UPDATE
                """,
                [season_id, user_id, task_key, d_key, w_key],
            )
            rows = cur.fetchall()
            if not rows:
                return 0

            completed_daily = False
            for tid, p_kind, prog, goal, xp_rew in rows:
                new_prog = min(goal, prog + amount)
                done = new_prog >= goal
                cur.execute(
                    """
                    UPDATE sp_tasks
                    SET progress = %s, completed = %s
                    WHERE id = %s
                    """,
                    [new_prog, done, tid],
                )
                if done:
                    gained_xp += xp_rew
                    if p_kind == "daily":
                        completed_daily = True

            if completed_daily:
                cur.execute(
                    """
                    SELECT COUNT(*) FROM sp_tasks
                    WHERE season_id = %s AND user_id = %s
                      AND period_kind = 'daily' AND period_key = %s
                      AND completed = FALSE
                    """,
                    [season_id, user_id, d_key],
                )
                if cur.fetchone()[0] == 0:
                    gained_xp += DAILY_CLEAR_BONUS_XP

            if gained_xp > 0:
                if tier == "premium":
                    gained_xp = int(round(gained_xp * PREMIUM_XP_MULT))
                new_xp = current_xp + gained_xp
                cur.execute(
                    """
                    UPDATE sp_members SET xp = %s
                    WHERE season_id = %s AND user_id = %s
                    """,
                    [new_xp, season_id, user_id],
                )
                new_level = xp_to_level(new_xp)
                for lvl in range(old_level + 1, new_level + 1):
                    if lvl in MILESTONE_REWARDS:
                        cur.execute(
                            """
                            INSERT INTO sp_reward_claims (season_id, user_id, level)
                            VALUES (%s, %s, %s)
                            ON CONFLICT (season_id, user_id, level) DO NOTHING
                            """,
                            [season_id, user_id, lvl],
                        )
                        if cur.rowcount > 0:
                            _grant_milestone_reward(user_id, lvl)

    return gained_xp


def _sp_attach_model_signals() -> None:
    try:
        from django.db.models.signals import post_save
        from bd_models.models import BallInstance
        from ballsdex.packages.squarepass.tracker import record_progress
    except Exception:
        return

    def _on_ball_created(sender, instance, created, **kwargs):
        if not created:
            return
        try:
            player = getattr(instance, "player", None)
            uid = getattr(player, "discord_id", None)
            if uid:
                record_progress(int(uid), "catch_any", 1)
        except Exception:
            pass

    post_save.connect(
        _on_ball_created,
        sender=BallInstance,
        dispatch_uid="squarepass_catch_any_v1",
        weak=False,
    )


_sp_attach_model_signals()


def _sp_attach_social_signals() -> None:
    try:
        from django.db.models.signals import post_save, pre_save
        from bd_models.models import Friendship, Player, Trade
        from ballsdex.packages.squarepass.tracker import record_progress
    except Exception:
        return

    def _on_player_pre_save(sender, instance, **kwargs):
        if not instance.pk:
            return
        try:
            old_money = (
                Player.objects.filter(pk=instance.pk)
                .values_list("money", flat=True)
                .first()
            )
            if old_money is not None and instance.money < old_money:
                spent = int(old_money - instance.money)
                if spent > 0 and getattr(instance, "discord_id", None):
                    record_progress(int(instance.discord_id), "spend_bux", spent)
        except Exception:
            pass

    def _on_trade_created(sender, instance, created, **kwargs):
        if not created:
            return
        try:
            for attr in ("player1", "player2"):
                pl = getattr(instance, attr, None)
                uid = getattr(pl, "discord_id", None)
                if uid:
                    record_progress(int(uid), "trade_complete", 1)
        except Exception:
            pass

    def _on_friendship_created(sender, instance, created, **kwargs):
        if not created:
            return
        try:
            for attr in ("player1", "player2"):
                pl = getattr(instance, attr, None)
                uid = getattr(pl, "discord_id", None)
                if uid:
                    record_progress(int(uid), "add_friend", 1)
        except Exception:
            pass

    pre_save.connect(
        _on_player_pre_save,
        sender=Player,
        dispatch_uid="squarepass_spend_bux_v1",
        weak=False,
    )
    post_save.connect(
        _on_trade_created,
        sender=Trade,
        dispatch_uid="squarepass_trade_complete_v1",
        weak=False,
    )
    post_save.connect(
        _on_friendship_created,
        sender=Friendship,
        dispatch_uid="squarepass_add_friend_v1",
        weak=False,
    )


_sp_attach_social_signals()

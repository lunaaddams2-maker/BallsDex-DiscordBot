from datetime import datetime, timedelta, timezone
from django.db import connection, transaction
from django.db.models import F

FREE_COST = 5000
PREMIUM_COST = 13000
PREMIUM_XP_MULT = 1.25
PREMIUM_HEAD_START_XP = 500
DAILY_CLEAR_BONUS_XP = 150
MAX_LEVEL = 50
XP_PER_LEVEL = 250
SEASON_DAYS = 14
TEAM_MAX_SIZE = 2

EST_OFFSET = timezone(timedelta(hours=-5))

DAILY_TASK_POOL = [
    ("catch_any", "Catch 3 Squares", 3, 120),
    ("battle_play", "Finish 1 battle", 1, 140),
    ("battle_win", "Win 1 battle", 1, 180),
    ("trade_complete", "Complete 1 trade", 1, 130),
    ("spend_bux", "Spend 250 Squarebux", 250, 120),
    ("add_friend", "Add 1 friend", 1, 100),
]

WEEKLY_TASK_POOL = [
    ("catch_any", "Catch 20 Squares", 20, 600),
    ("battle_play", "Finish 5 battles", 5, 650),
    ("battle_win", "Win 3 battles", 3, 800),
    ("trade_complete", "Complete 5 trades", 5, 600),
    ("spend_bux", "Spend 2,000 Squarebux", 2000, 650),
    ("add_friend", "Add 3 friends", 3, 450),
]

MILESTONE_REWARDS = {
    10: [("special_square", "Rare", 2)],
    20: [("special_square", "Shiny", 1)],
    30: [("bux", "Squarebux", 10000)],
    40: [("special_square", "Mythic", 1)],
    50: [
        ("special_square", "Rare Mythic", 1),
        ("special_square", "Shiny", 1),
        ("bux", "Squarebux", 15000),
    ],
}


def now_est() -> datetime:
    return datetime.now(EST_OFFSET)


def daily_reset_key(dt: datetime | None = None) -> str:
    shifted = (dt or now_est()) - timedelta(hours=19)
    return shifted.strftime("%Y-%m-%d")


def weekly_reset_key(dt: datetime | None = None) -> str:
    shifted = (dt or now_est()) - timedelta(hours=19)
    year, week, _ = shifted.isocalendar()
    return f"{year}-W{week:02d}"


def xp_to_level(xp: int) -> int:
    return min(MAX_LEVEL, max(0, xp // XP_PER_LEVEL))


def init_squarepass_schema() -> int:
    now = now_est()
    ends = now + timedelta(days=SEASON_DAYS)
    with transaction.atomic():
        with connection.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sp_seasons (
                    id SERIAL PRIMARY KEY,
                    slug TEXT UNIQUE NOT NULL,
                    xp_multiplier DOUBLE PRECISION NOT NULL DEFAULT 1.0,
                    starts_at TIMESTAMPTZ NOT NULL,
                    ends_at TIMESTAMPTZ NOT NULL,
                    active BOOLEAN NOT NULL DEFAULT TRUE
                )
                """
            )
            cur.execute(
                """
                INSERT INTO sp_seasons (slug, xp_multiplier, starts_at, ends_at, active)
                VALUES ('season-1', 1.0, %s, %s, TRUE)
                ON CONFLICT (slug) DO NOTHING
                """,
                [now, ends],
            )
            cur.execute("SELECT id FROM sp_seasons ORDER BY id DESC LIMIT 1")
            season_id = cur.fetchone()[0]
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sp_members (
                    season_id INTEGER NOT NULL REFERENCES sp_seasons(id),
                    user_id BIGINT NOT NULL,
                    tier TEXT NOT NULL CHECK (tier IN ('free', 'premium')),
                    xp INTEGER NOT NULL DEFAULT 0,
                    last_reroll_key TEXT,
                    PRIMARY KEY (season_id, user_id)
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sp_tasks (
                    id SERIAL PRIMARY KEY,
                    season_id INTEGER NOT NULL REFERENCES sp_seasons(id),
                    user_id BIGINT NOT NULL,
                    period_kind TEXT NOT NULL CHECK (period_kind IN ('daily', 'weekly')),
                    period_key TEXT NOT NULL,
                    task_key TEXT NOT NULL,
                    label TEXT NOT NULL,
                    goal INTEGER NOT NULL,
                    progress INTEGER NOT NULL DEFAULT 0,
                    xp_reward INTEGER NOT NULL,
                    completed BOOLEAN NOT NULL DEFAULT FALSE
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sp_teams (
                    id SERIAL PRIMARY KEY,
                    season_id INTEGER NOT NULL REFERENCES sp_seasons(id),
                    owner_id BIGINT NOT NULL,
                    UNIQUE (season_id, owner_id)
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sp_team_members (
                    season_id INTEGER NOT NULL REFERENCES sp_seasons(id),
                    team_id INTEGER NOT NULL REFERENCES sp_teams(id) ON DELETE CASCADE,
                    user_id BIGINT NOT NULL,
                    PRIMARY KEY (season_id, user_id)
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sp_reward_claims (
                    season_id INTEGER NOT NULL REFERENCES sp_seasons(id),
                    user_id BIGINT NOT NULL,
                    level INTEGER NOT NULL,
                    PRIMARY KEY (season_id, user_id, level)
                )
                """
            )
    return season_id


def extend_season(days: int = 0, hours: int = 0) -> tuple[bool, int]:
    season_id = init_squarepass_schema()
    delta = timedelta(days=days, hours=hours)
    if delta.total_seconds() <= 0:
        return False, 0
    with transaction.atomic():
        with connection.cursor() as cur:
            cur.execute(
                "SELECT ends_at FROM sp_seasons WHERE id = %s FOR UPDATE",
                [season_id],
            )
            current_end = cur.fetchone()[0]
            base = max(current_end, now_est())
            new_end = base + delta
            cur.execute(
                "UPDATE sp_seasons SET ends_at = %s, active = TRUE WHERE id = %s",
                [new_end, season_id],
            )
    return True, int(new_end.timestamp())


def end_season_early() -> int:
    season_id = init_squarepass_schema()
    now = now_est()
    with transaction.atomic():
        with connection.cursor() as cur:
            cur.execute(
                "UPDATE sp_seasons SET ends_at = %s, active = FALSE WHERE id = %s",
                [now, season_id],
            )
    return int(now.timestamp())


def grant_pass(user_id: int, tier: str, charge: bool = False) -> tuple[bool, str]:
    from bd_models.models import Player

    season_id = init_squarepass_schema()
    cost = PREMIUM_COST if tier == "premium" else FREE_COST
    with transaction.atomic():
        if charge:
            player, _ = Player.objects.get_or_create(discord_id=user_id)
            updated = Player.objects.filter(pk=player.pk, money__gte=cost).update(
                money=F("money") - cost
            )
            if not updated:
                return False, f"You need **{cost:,}** Squarebux to unlock `{tier}`."
        start_xp = PREMIUM_HEAD_START_XP if tier == "premium" else 0
        with connection.cursor() as cur:
            cur.execute(
                """
                INSERT INTO sp_members (season_id, user_id, tier, xp)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (season_id, user_id)
                DO UPDATE SET
                    tier = EXCLUDED.tier,
                    xp = GREATEST(sp_members.xp, EXCLUDED.xp)
                """,
                [season_id, user_id, tier, start_xp],
            )
    return True, f"Granted **{tier}** SquarePass."

from __future__ import annotations

import json
from asgiref.sync import sync_to_async
from django.db import connection, transaction

EVENT_SLUG = "the-midnight-files"

DEFAULT_CHALLENGES = [
    (1, 1, "The Anonymous Message", "Caesar cipher",
     "A package tag arrived with the broken key. Shift each letter back 3 places: MDSDQ.",
     "Tag stamped 1998.", ["japan"], None),
    (2, 1, "The Unusual Flag", "Flag deduction",
     "The key sketch matches the only national flag shaped from two stacked triangles.",
     "Brass key tooth 2.", ["nepal"], None),
    (3, 1, "The Torn Document", "Anagram",
     "Unscramble the torn shipping label left inside the archive crate: ZILBAR.",
     "Case weighed empty.", ["brazil"], None),
    (4, 1, "The Witness Statement", "Geography clue",
     "A dock witness tracked the parcel to the world's fourth-largest island, east of Mozambique.",
     "Courier held a decoy.", ["madagascar"], None),
    (5, 1, "The Forged Report", "Spot the forgery",
     "A forged ledger claims the Giza pyramids stand along the Amazon River. Name the real country.",
     "Wax seal pre-dates the reported theft.", ["egypt"], None),
    (6, 2, "The Secret Transmission", "Morse code",
     "Decode the midnight radio transmission: .... .- .. - ..",
     "Second seal matches the inner vault.", ["haiti"], None),
    (7, 2, "The Missing Landmark", "Landmark deduction",
     "A rubbing from the white marble mausoleum in Agra was folded behind the manifest.",
     "Cartographer drew three intersecting lines.", ["india"], None),
    (8, 2, "The Broken Coordinates", "A1Z26 cipher",
     "Convert each number to its alphabet position (A=1): 3-8-9-14-1.",
     "Ledger ink matches the Archivist's desk.", ["china"], None),
    (9, 2, "The Missing Shipment", "Geography clue",
     "Freight records trace the false box through a low-lying delta country anchored by Rotterdam.",
     "The crate left seven years ago.", ["netherlands", "the netherlands"], None),
    (10, 2, "The Interrogation", "Statement logic",
     "One suspect swore the Louvre archive logs were filed in Madrid. Name the Louvre's real country.",
     "The alibi fails by one hour.", ["france"], None),
    (11, 3, "The Photograph", "Image puzzle",
     "Inspect the old archive photograph of Angkor Wat's five lotus towers and name the country.",
     "Written on the back: Founder.", ["cambodia"], None),
    (12, 3, "The Three Artifacts", "Matching puzzle",
     "Taj Mahal -> India, Angkor Wat -> Cambodia, Machu Picchu -> ?",
     "Key word uncovered: ORIGINAL.", ["peru"], None),
    (13, 3, "The Contradictory Timeline", "Timeline logic",
     "Customs stamped Busan arrival before Seoul departure. Name the country on the forged sheet.",
     "The swap took place in Year One.", ["south korea", "republic of korea"], None),
    (14, 3, "The Final Suspect", "Evidence elimination",
     "The Courier carried a decoy and the Cartographer only mapped vaults. Which suspect role forged the ink?",
     "The Archivist kept the Founder's instruction note.", ["the archivist", "archivist"], None),
    (15, 3, "The Midnight Vault", "Multi-stage synthesis",
     "Combine who ordered the Year One swap (Challenge 11 clue) and where the ORIGINAL stayed: Founder - Archive Vault.",
     "The original Golden Square never left the archive.",
     ["founder - archive vault", "founder archive vault"], None),
]


@sync_to_async
def init_hunt_schema() -> int:
    pk_def = (
        "BIGSERIAL PRIMARY KEY"
        if connection.vendor == "postgresql"
        else "INTEGER PRIMARY KEY AUTOINCREMENT"
    )
    with transaction.atomic():
        with connection.cursor() as cur:
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS mf_events (
                    id {pk_def},
                    slug TEXT UNIQUE NOT NULL,
                    title TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'draft',
                    announce_chan BIGINT,
                    max_team_size INTEGER NOT NULL DEFAULT 4,
                    started_at TEXT,
                    ended_at TEXT
                )
                """
            )
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS mf_challenges (
                    id {pk_def},
                    event_id BIGINT NOT NULL REFERENCES mf_events(id),
                    number INTEGER NOT NULL,
                    act INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    mechanic TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    clue_fragment TEXT NOT NULL,
                    accepted_json TEXT NOT NULL,
                    image_url TEXT,
                    UNIQUE (event_id, number)
                )
                """
            )
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS mf_teams (
                    id {pk_def},
                    event_id BIGINT NOT NULL REFERENCES mf_events(id),
                    name TEXT NOT NULL,
                    name_norm TEXT NOT NULL,
                    captain_id BIGINT NOT NULL,
                    locked INTEGER NOT NULL DEFAULT 0,
                    disqualified INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    UNIQUE (event_id, name_norm)
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS mf_team_members (
                    event_id BIGINT NOT NULL REFERENCES mf_events(id),
                    team_id BIGINT NOT NULL REFERENCES mf_teams(id),
                    user_id BIGINT NOT NULL,
                    joined_at TEXT NOT NULL,
                    left_at TEXT,
                    PRIMARY KEY (event_id, user_id)
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS mf_team_invites (
                    event_id BIGINT NOT NULL REFERENCES mf_events(id),
                    team_id BIGINT NOT NULL REFERENCES mf_teams(id),
                    invited_user_id BIGINT NOT NULL,
                    invited_by BIGINT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (event_id, team_id, invited_user_id)
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS mf_progress (
                    event_id BIGINT NOT NULL REFERENCES mf_events(id),
                    participant_type TEXT NOT NULL,
                    participant_id BIGINT NOT NULL,
                    current_challenge INTEGER NOT NULL DEFAULT 1,
                    completed_count INTEGER NOT NULL DEFAULT 0,
                    completed_at TEXT,
                    PRIMARY KEY (event_id, participant_type, participant_id)
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS mf_completions (
                    event_id BIGINT NOT NULL REFERENCES mf_events(id),
                    participant_type TEXT NOT NULL,
                    participant_id BIGINT NOT NULL,
                    challenge_number INTEGER NOT NULL,
                    solved_by_user_id BIGINT NOT NULL,
                    solved_at TEXT NOT NULL,
                    PRIMARY KEY (event_id, participant_type, participant_id, challenge_number)
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS mf_reward_ledger (
                    idempotency_key TEXT PRIMARY KEY,
                    event_id BIGINT NOT NULL REFERENCES mf_events(id),
                    recipient_user_id BIGINT NOT NULL,
                    reward_kind TEXT NOT NULL,
                    amount INTEGER NOT NULL DEFAULT 0,
                    rarity TEXT,
                    granted_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                INSERT INTO mf_events (slug, title, status)
                VALUES (%s, %s, 'draft')
                ON CONFLICT (slug) DO NOTHING
                """,
                [EVENT_SLUG, "The Midnight Files"],
            )
            cur.execute("SELECT id FROM mf_events WHERE slug = %s", [EVENT_SLUG])
            event_id = cur.fetchone()[0]
            for num, act, title, mechanic, prompt, clue, accepted, img in DEFAULT_CHALLENGES:
                cur.execute(
                    """
                    INSERT INTO mf_challenges
                    (event_id, number, act, title, mechanic, prompt, clue_fragment, accepted_json, image_url)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (event_id, number) DO NOTHING
                    """,
                    [event_id, num, act, title, mechanic, prompt, clue, json.dumps(accepted), img],
                )
    return event_id

import json
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import discord
from asgiref.sync import sync_to_async
from discord import app_commands
from discord.ext import commands

if TYPE_CHECKING:
    from ballsdex.core.bot import BallsDexBot

STATE_FILE = Path("/tmp/garnet_craft_state.json")

DEFAULT_STATE = {
    "recipes": {
        "garnet": {
            "__regular__": 1000,
            "new years 2027": 3,
            "tree": 20,
            "snow": 5,
            "comet": 1,
            "mythical": 6,
            "shiny": 15,
        },
        "collector": {
            "__regular__": 1000,
        },
    },
    "used": {
        "garnet": {},
        "collector": {},
    },
}


def _load_state() -> dict:
    if not STATE_FILE.exists():
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(DEFAULT_STATE, indent=2))
        return json.loads(json.dumps(DEFAULT_STATE))
    data = json.loads(STATE_FILE.read_text())
    data.setdefault("recipes", {})
    for k, v in DEFAULT_STATE["recipes"].items():
        data["recipes"].setdefault(k, dict(v))
    data.setdefault("used", {})
    for k in ("garnet", "collector"):
        data["used"].setdefault(k, {})
    return data


def _save_state(data: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(data, indent=2))


def _match_special(special_model, key: str):
    key_l = key.strip().lower()
    all_specials = list(special_model.objects.all())
    for sp in all_specials:
        if sp.name.strip().lower() == key_l:
            return sp
    aliases = {
        "shiny": ["shiny", "shinies"],
        "garnet": ["💎", "garnet"],
        "collector": ["collector"],
    }
    candidates = aliases.get(key_l, [key_l])
    for cand in candidates:
        for sp in all_specials:
            if cand in sp.name.strip().lower():
                return sp
    return None


@sync_to_async
def _fetch_square_choices(query: str) -> list[tuple[str, int]]:
    from bd_models.models import Ball

    qs = Ball.objects.all().order_by("country")
    if query:
        qs = qs.filter(country__icontains=query)
    return list(qs.values_list("country", "pk")[:25])


@sync_to_async
def _fetch_special_choices(query: str) -> list[tuple[str, str]]:
    from bd_models.models import Special

    items: list[tuple[str, str]] = [("Regular copies (no special)", "__regular__")]
    qs = Special.objects.all().order_by("name")
    if query:
        qs = qs.filter(name__icontains=query)
    for name in qs.values_list("name", flat=True)[:24]:
        items.append((name[:100], name.strip().lower()))
    if query and "regular" not in query.lower():
        items = items[1:]
    return items[:25]


@sync_to_async
def _update_requirement(recipe: str, special_key: str, amount: int) -> str:
    state = _load_state()
    key = "__regular__" if special_key == "__regular__" else special_key.strip().lower()
    if amount <= 0:
        state["recipes"][recipe].pop(key, None)
        _save_state(state)
        label = "Regular copies" if key == "__regular__" else key
        return f"Removed **{label}** requirement from **{recipe.title()}**."
    state["recipes"][recipe][key] = amount
    _save_state(state)
    label = "Regular copies" if key == "__regular__" else key
    return f"Set **{recipe.title()}** requirement: **{amount:,}x {label}**."


@sync_to_async
def _try_craft(user_id: int, square_ref: str, recipe: str) -> tuple[bool, str]:
    from django.db import transaction
    from bd_models.models import Ball, BallInstance, Player, Special

    if square_ref.isdigit():
        ball = Ball.objects.filter(pk=int(square_ref)).first()
    else:
        ball = Ball.objects.filter(country__iexact=square_ref.strip()).first()
    if ball is None:
        return False, f"Square `{square_ref}` not found."

    reward_special = _match_special(Special, recipe)
    if reward_special is None:
        reward_name = "Garnet" if recipe == "garnet" else "Collector"
        reward_special, _ = Special.objects.get_or_create(name=reward_name, defaults={"catch_phrase": reward_name, "rarity": 0.0, "hidden": False})
        if reward_special.hidden:
            reward_special.hidden = False
            reward_special.save(update_fields=["hidden"])

    state = _load_state()
    reqs: dict[str, int] = state["recipes"].get(recipe, {})
    used_ids: set[int] = set(state["used"][recipe].get(str(user_id), []))

    player, _ = Player.objects.get_or_create(discord_id=user_id)
    owned_qs = BallInstance.objects.filter(player=player, ball=ball).exclude(pk__in=used_ids)

    picked_ids: list[int] = []
    missing_lines: list[str] = []

    for req_key, needed in reqs.items():
        if req_key == "__regular__":
            ids = list(
                owned_qs.filter(special__isnull=True)
                .order_by("pk")
                .values_list("pk", flat=True)[:needed]
            )
            have = owned_qs.filter(special__isnull=True).count()
            label = "Regular"
        else:
            sp = _match_special(Special, req_key)
            if sp is None:
                missing_lines.append(f"- **{req_key}**: special not found in database (need {needed:,})")
                continue
            ids = list(
                owned_qs.filter(special=sp)
                .order_by("pk")
                .values_list("pk", flat=True)[:needed]
            )
            have = owned_qs.filter(special=sp).count()
            label = sp.name

        if have < needed:
            missing_lines.append(f"- **{label}**: {have:,} / {needed:,} unused (need {needed - have:,} more)")
        else:
            picked_ids.extend(ids)

    if missing_lines:
        return (
            False,
            f"Not enough unused copies of **{ball.country}** for **{reward_special.name}**:\n"
            + "\n".join(missing_lines),
        )

    with transaction.atomic():
        if reward_special.hidden:
            reward_special.hidden = False
            reward_special.save(update_fields=["hidden"])
        BallInstance.objects.create(
            ball=ball,
            player=player,
            special=reward_special,
            attack_bonus=0,
            health_bonus=0,
        )

    used_ids.update(picked_ids)
    state["used"][recipe][str(user_id)] = sorted(used_ids)
    _save_state(state)

    return (
        True,
        f"Crafted **1x {reward_special.name} {ball.country}!** None of your copies were removed, and the copies counted toward this craft are marked as used for **{recipe.title()}**.",
    )


async def _square_ac(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    rows = await _fetch_square_choices(current)
    return [app_commands.Choice(name=name[:100], value=str(pk)) for name, pk in rows]


async def _special_ac(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    rows = await _fetch_special_choices(current)
    return [app_commands.Choice(name=name[:100], value=val) for name, val in rows]


@app_commands.command(
    name="craft",
    description="Craft a Garnet (💎) special for a Square without losing copies.",
)
@app_commands.describe(square="Choose the Square you want to craft Garnet for")
@app_commands.autocomplete(square=_square_ac)
async def _garnet_craft_cmd(interaction: discord.Interaction, square: str) -> None:
    await interaction.response.defer(ephemeral=True)
    _, msg = await _try_craft(interaction.user.id, square, "garnet")
    await interaction.followup.send(msg, ephemeral=True)


@app_commands.command(
    name="craft",
    description="Craft a Collector special for a Square without losing copies.",
)
@app_commands.describe(square="Choose the Square you want to craft Collector for")
@app_commands.autocomplete(square=_square_ac)
async def _collector_craft_cmd(interaction: discord.Interaction, square: str) -> None:
    await interaction.response.defer(ephemeral=True)
    _, msg = await _try_craft(interaction.user.id, square, "collector")
    await interaction.followup.send(msg, ephemeral=True)


@app_commands.command(
    name="requirement_add",
    description="Add or update a Garnet or Collector crafting requirement.",
)
@app_commands.default_permissions(administrator=True)
@app_commands.describe(
    recipe="Which craft recipe to edit",
    special="Special name (or Regular copies)",
    amount="Required unused amount (set 0 to remove)",
)
@app_commands.autocomplete(special=_special_ac)
async def _requirement_add_cmd(
    interaction: discord.Interaction,
    recipe: Literal["garnet", "collector"],
    special: str,
    amount: app_commands.Range[int, 0],
) -> None:
    msg = await _update_requirement(recipe, special, amount)
    await interaction.response.send_message(msg, ephemeral=True)


@sync_to_async
def _fix_special_emojis() -> None:
    from bd_models.models import Special
    for n, e in (("Garnet", chr(0x1F48E)), ("Collector", chr(0x1F3C6))):
        sp = Special.objects.filter(name__iexact=n).first()
        if sp and not sp.emoji:
            sp.emoji = e
            sp.save(update_fields=["emoji"])

class GarnetCraftCog(commands.Cog):
    def __init__(self, bot: "BallsDexBot") -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        await _fix_special_emojis()
        garnet_grp = self.bot.tree.get_command("garnet")
        if not isinstance(garnet_grp, app_commands.Group):
            garnet_grp = app_commands.Group(name="garnet", description="Garnet crafting commands.")
            self.bot.tree.add_command(garnet_grp)
        if garnet_grp.get_command("craft") is None:
            garnet_grp.add_command(_garnet_craft_cmd)

        collector_grp = self.bot.tree.get_command("collector")
        if not isinstance(collector_grp, app_commands.Group):
            collector_grp = app_commands.Group(
                name="collector", description="Collector crafting commands."
            )
            self.bot.tree.add_command(collector_grp)
        if collector_grp.get_command("craft") is None:
            collector_grp.add_command(_collector_craft_cmd)

        admin_grp = self.bot.tree.get_command("admin")
        if not isinstance(admin_grp, app_commands.Group):
            admin_grp = app_commands.Group(name="admin", description="Admin commands.")
            self.bot.tree.add_command(admin_grp)
        admin_garnet = admin_grp.get_command("garnet")
        if not isinstance(admin_garnet, app_commands.Group):
            admin_garnet = app_commands.Group(
                name="garnet", description="Manage crafting requirements."
            )
            admin_grp.add_command(admin_garnet)
        if admin_garnet.get_command("requirement_add") is None:
            admin_garnet.add_command(_requirement_add_cmd)

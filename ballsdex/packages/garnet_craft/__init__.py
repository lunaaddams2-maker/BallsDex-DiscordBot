from typing import TYPE_CHECKING

from ballsdex.packages.garnet_craft.cog import GarnetCraftCog

if TYPE_CHECKING:
    from ballsdex.core.bot import BallsDexBot


async def setup(bot: "BallsDexBot"):
    await bot.add_cog(GarnetCraftCog(bot))

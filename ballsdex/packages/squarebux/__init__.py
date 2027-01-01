from typing import TYPE_CHECKING

from ballsdex.packages.squarebux.cog import SquareBux

if TYPE_CHECKING:
    from ballsdex.core.bot import BallsDexBot

async def setup(bot: "BallsDexBot") -> None:
    await bot.add_cog(SquareBux(bot))

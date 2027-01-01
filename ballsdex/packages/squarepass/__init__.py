from typing import TYPE_CHECKING

from ballsdex.packages.squarepass.cog import SquarePass

if TYPE_CHECKING:
    from ballsdex.core.bot import BallsDexBot


async def setup(bot: "BallsDexBot") -> None:
    await bot.add_cog(SquarePass(bot))

from typing import TYPE_CHECKING

from ballsdex.packages.bulk_give.cog import BulkGiveCog

if TYPE_CHECKING:
    from ballsdex.core.bot import BallsDexBot


async def setup(bot: "BallsDexBot") -> None:
    await bot.add_cog(BulkGiveCog(bot))

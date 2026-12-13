import logging
import sys

from ane import config
from ane.bot import AneBot


def main() -> None:
    if not config.DISCORD_TOKEN:
        sys.exit("DISCORD_TOKEN is missing. Copy .env.example to .env and fill it in.")
    if not config.GEMINI_API_KEY:
        print("Warning: GEMINI_API_KEY is empty, Ane will not be able to reply.")
    bot = AneBot()
    bot.run(config.DISCORD_TOKEN, log_level=logging.INFO)


if __name__ == "__main__":
    main()

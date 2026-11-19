"""Test a login from the terminal, without Telegram.

    python -m mealbot.cli            # prompts for Codice Persona, password, secret
    python -m mealbot.cli --debug    # also saves every login page to data/debug
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import logging

from .config import PROJECT_DIR
from .welfare import WelfareError, get_meal_token, normalize_secret


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate one 360 Welfare meal token.")
    parser.add_argument("--debug", action="store_true", help="save login pages to data/debug")
    args = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.WARNING, format="%(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.INFO if args.debug else logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    codice = input("Codice Persona: ").strip()
    password = getpass.getpass("Polimi password (hidden): ")
    secret = normalize_secret(getpass.getpass("Authenticator secret key (hidden): "))

    debug_dir = PROJECT_DIR / "data" / "debug" if args.debug else None
    try:
        token = asyncio.run(get_meal_token(codice, password, secret, label="cli", debug_dir=debug_dir))
    except WelfareError as exc:
        raise SystemExit(f"Failed: {exc}")
    print(f"\nMeal token: {token.number}")
    if debug_dir:
        print(f"Login pages saved in {debug_dir}")


if __name__ == "__main__":
    main()

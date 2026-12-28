"""Explicit CLI only. Never print credentials, input text, destinations or provider errors."""
import argparse
import os
import sys

from .operations import ACTIONS, operate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=ACTIONS)
    flags = parser.add_mutually_exclusive_group()
    flags.add_argument("--execute", action="store_true")
    flags.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.execute and not sys.stdin.isatty():
        parser.error("An interactive terminal is required")
    try:
        result = operate(args.action, execute=args.execute, env=os.environ)
        if not args.execute:
            print("Dry-run only. No transport initialized.")
        elif args.action in ("litellm", "codex"):
            print("Validated roles:", len(result.vacancies))
        elif args.action in ("fetch", "read"):
            print("Characters or posts received:", len(result))
        else:
            print("Submitted. Verify receipt independently.")
    except Exception as error:
        raise SystemExit(f"Operation stopped ({type(error).__name__}). Check settings and reconcile before retrying.") from None


if __name__ == "__main__":
    main()

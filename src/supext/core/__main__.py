"""Lancement : python -m supext.core --config config/core.yaml"""

from __future__ import annotations

import argparse
import asyncio
import logging

from supext.common.config import load_yaml

from .runner import CoreRunner


def main() -> None:
    parser = argparse.ArgumentParser(description="Supext Core (collecte interne)")
    parser.add_argument("--config", default="config/core.yaml")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()

    logging.basicConfig(level=args.log_level, format="%(asctime)s %(levelname)s %(name)s : %(message)s")
    runner = CoreRunner(load_yaml(args.config))
    try:
        asyncio.run(runner.run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

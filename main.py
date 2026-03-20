#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from pathlib import Path
import argparse
import logging
import sys
import yaml
from dotenv import load_dotenv

from sync.db import init_db
from sync.client import read_items
from sync.normalize import normalize_item
from sync.dispatcher import dispatch_entity
from sync.utils import setup_logger


def load_config(config_path: str) -> dict:
    """Load YAML configuration file."""
    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")

    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def ensure_directories(config: dict) -> None:
    """Create required directories for database and logs."""
    db_path = Path(config["database"]["path"])
    log_path = Path(config["logging"]["path"])

    db_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Minimal eLabFTW sync hub (items only)."
    )
    parser.add_argument(
        "--config",
        default="config.yaml",
        help="Path to config.yaml (default: config.yaml)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=50,
        help="Maximum number of items to pull from source node",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Do not write to target nodes, only print planned actions",
    )
    args = parser.parse_args()

    # 1. Load environment variables from .env
    load_dotenv()

    # 2. Load config
    try:
        config = load_config(args.config)
    except Exception as e:
        print(f"[FATAL] Failed to load config: {e}", file=sys.stderr)
        return 1

    # 3. Ensure required directories exist
    try:
        ensure_directories(config)
    except Exception as e:
        print(f"[FATAL] Failed to create directories: {e}", file=sys.stderr)
        return 1

    # 4. Setup logger
    try:
        logger = setup_logger(
            log_path=config["logging"]["path"],
            level=config["logging"].get("level", "INFO"),
        )
    except Exception as e:
        print(f"[FATAL] Failed to setup logger: {e}", file=sys.stderr)
        return 1

    logger.info("========== Sync job started ==========")

    # 5. Init DB
    try:
        conn = init_db(config["database"]["path"])
    except Exception as e:
        logger.exception("Failed to initialize database: %s", e)
        return 1

    sync_cfg = config["sync"]
    source_node = sync_cfg["source_node"]
    target_nodes = sync_cfg["target_nodes"]
    test_tag = sync_cfg.get("test_tag")

    logger.info("Source node: %s", source_node)
    logger.info("Target nodes: %s", ", ".join(target_nodes))
    logger.info("Filter tag: %s", test_tag if test_tag else "(no tag filter)")
    logger.info("Dry run: %s", args.dry_run)

    # 6. Read items from source node
    try:
        raw_items = read_items(
            node_name=source_node,
            config=config,
            limit=args.limit,
            tag_filter=test_tag,
        )
    except Exception as e:
        logger.exception("Failed to read items from source node '%s': %s", source_node, e)
        conn.close()
        return 1

    logger.info("Fetched %d item(s) from source node '%s'", len(raw_items), source_node)

    success_count = 0
    fail_count = 0

    # 7. Normalize and dispatch each item
    for idx, raw_item in enumerate(raw_items, start=1):
        try:
            entity = normalize_item(raw_item, node_name=source_node)
            logger.info(
                "[%d/%d] Normalized item local_id=%s title=%r",
                idx,
                len(raw_items),
                entity.get("local_id"),
                entity.get("title", ""),
            )

            dispatch_entity(
                entity=entity,
                source_node=source_node,
                target_nodes=target_nodes,
                config=config,
                conn=conn,
                dry_run=args.dry_run,
            )
            success_count += 1

        except Exception as e:
            fail_count += 1
            logger.exception(
                "[%d/%d] Failed to process item from source node '%s': %s",
                idx,
                len(raw_items),
                source_node,
                e,
            )

    # 8. Finalize
    try:
        conn.commit()
    except Exception as e:
        logger.exception("Failed to commit database transaction: %s", e)
        conn.close()
        return 1

    conn.close()

    logger.info("Sync job finished: success=%d, failed=%d", success_count, fail_count)
    logger.info("========== Sync job ended ==========")

    return 0 if fail_count == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
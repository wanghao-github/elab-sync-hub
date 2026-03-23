#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import argparse
from pathlib import Path
import sys

# Allow direct execution from repo root:
#   python scripts/sync_incremental.py
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sync.pipeline import run_incremental_pipeline


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run incremental eLabFTW synchronization pipeline."
    )
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--db", default="data/synchub.sqlite")

    parser.add_argument("--node-a", default="darmstadt")
    parser.add_argument("--node-b", default="demo")

    parser.add_argument(
        "--owner-fullname",
        default="",
        help='Only process entities whose fullname matches this value. Pass "" to disable.',
    )

    parser.add_argument("--include-items", action="store_true")
    parser.add_argument("--include-experiments", action="store_true")

    parser.add_argument(
        "--entities-max-per-type",
        type=int,
        default=None,
        help="Optional limit for entity stage, per type and per node.",
    )
    parser.add_argument(
        "--links-max-per-type",
        type=int,
        default=None,
        help="Optional limit for links stage, per type and per node.",
    )
    parser.add_argument(
        "--uploads-max-entities",
        type=int,
        default=None,
        help="Optional limit for uploads stage, counted on processed global entities.",
    )

    parser.add_argument("--progress-every", type=int, default=20)

    parser.add_argument(
        "--entity-tie-policy",
        choices=["node-a", "node-b"],
        default="node-a",
        help="If entity modified_at ties, prefer this node.",
    )
    parser.add_argument(
        "--uploads-preferred-node",
        choices=["node-a", "node-b"],
        default="node-a",
        help="If uploads/body modified_at ties, prefer this node.",
    )

    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--report-dir", default="reports")

    return parser


def main():
    parser = build_arg_parser()
    args = parser.parse_args()

    include_items = args.include_items
    include_experiments = args.include_experiments
    if not include_items and not include_experiments:
        include_items = True
        include_experiments = True

    run_incremental_pipeline(
        config_path=args.config,
        db_path=args.db,
        node_a=args.node_a,
        node_b=args.node_b,
        owner_fullname=args.owner_fullname,
        include_items=include_items,
        include_experiments=include_experiments,
        entities_max_per_type=args.entities_max_per_type,
        links_max_per_type=args.links_max_per_type,
        uploads_max_entities=args.uploads_max_entities,
        progress_every=args.progress_every,
        entity_tie_policy=args.entity_tie_policy,
        uploads_preferred_node=args.uploads_preferred_node,
        dry_run=args.dry_run,
        report_dir=args.report_dir,
    )


if __name__ == "__main__":
    main()
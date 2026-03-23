#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sync.stages.entities import run_entities_sync
from sync.stages.links import run_links_sync
from sync.stages.uploads import run_uploads_sync


def _ensure_report_dir(report_dir: str) -> Path:
    p = Path(report_dir)
    p.mkdir(parents=True, exist_ok=True)
    return p


def run_full_pipeline(
    *,
    config_path: str,
    db_path: str,
    node_a: str,
    node_b: str,
    owner_fullname: str = "",
    include_items: bool = True,
    include_experiments: bool = True,
    entities_max_per_type: int | None = None,
    links_max_per_type: int | None = None,
    uploads_max_entities: int | None = None,
    progress_every: int = 20,
    entity_tie_policy: str = "node-a",
    uploads_preferred_node: str = "node-a",
    dry_run: bool = False,
    report_dir: str = "reports",
) -> dict[str, Any]:
    """
    Full pipeline for first-time sync or wide-range reconciliation:
      1) entities
      2) links
      3) uploads/body images
    """
    report_root = _ensure_report_dir(report_dir)

    entities_report_path = str(report_root / "entities_sync_report.json")
    links_report_path = str(report_root / "links_sync_report.json")
    uploads_report_path = str(report_root / "uploads_sync_report.json")
    pipeline_report_path = str(report_root / "pipeline_full_report.json")

    entities_result = run_entities_sync(
        config_path=config_path,
        node_a=node_a,
        node_b=node_b,
        owner_fullname=owner_fullname,
        include_items=include_items,
        include_experiments=include_experiments,
        max_entities_per_type=entities_max_per_type,
        progress_every=progress_every,
        tie_policy=entity_tie_policy,
        dry_run=dry_run,
        report_path=entities_report_path,
    )

    links_result = run_links_sync(
        config_path=config_path,
        node_a=node_a,
        node_b=node_b,
        owner_fullname=owner_fullname,
        include_items=include_items,
        include_experiments=include_experiments,
        max_entities_per_type=links_max_per_type,
        progress_every=progress_every,
        dry_run=dry_run,
        report_path=links_report_path,
    )

    uploads_result = run_uploads_sync(
        config_path=config_path,
        db_path=db_path,
        node_a=node_a,
        node_b=node_b,
        owner_fullname=owner_fullname,
        include_items=include_items,
        include_experiments=include_experiments,
        max_entities=uploads_max_entities,
        progress_every=progress_every,
        preferred_node=uploads_preferred_node,
        dry_run=dry_run,
        report_path=uploads_report_path,
    )

    out = {
        "mode": "full",
        "config_path": config_path,
        "db_path": db_path,
        "node_a": node_a,
        "node_b": node_b,
        "owner_fullname": owner_fullname.strip() or None,
        "include_items": include_items,
        "include_experiments": include_experiments,
        "dry_run": dry_run,
        "reports": {
            "entities": entities_report_path,
            "links": links_report_path,
            "uploads": uploads_report_path,
        },
        "summary": {
            "entities": entities_result.get("summary", {}),
            "links": links_result.get("summary", {}),
            "uploads": uploads_result.get("summary", {}),
        },
    }

    with Path(pipeline_report_path).open("w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    print(f"Saved full pipeline report to {pipeline_report_path}")
    return out


def run_incremental_pipeline(
    *,
    config_path: str,
    db_path: str,
    node_a: str,
    node_b: str,
    owner_fullname: str = "",
    include_items: bool = True,
    include_experiments: bool = True,
    entities_max_per_type: int | None = None,
    links_max_per_type: int | None = None,
    uploads_max_entities: int | None = None,
    progress_every: int = 20,
    entity_tie_policy: str = "node-a",
    uploads_preferred_node: str = "node-a",
    dry_run: bool = False,
    report_dir: str = "reports",
) -> dict[str, Any]:
    """
    Incremental pipeline entry.

    For now, this is a thin wrapper around the same three stages, but it is
    intentionally separated so that later you can plug in:
      - sync_cursor
      - changed entity set
      - narrower uploads/links scope
    without changing the external CLI.
    """
    report_root = _ensure_report_dir(report_dir)

    entities_report_path = str(report_root / "entities_incremental_report.json")
    links_report_path = str(report_root / "links_incremental_report.json")
    uploads_report_path = str(report_root / "uploads_incremental_report.json")
    pipeline_report_path = str(report_root / "pipeline_incremental_report.json")

    entities_result = run_entities_sync(
        config_path=config_path,
        node_a=node_a,
        node_b=node_b,
        owner_fullname=owner_fullname,
        include_items=include_items,
        include_experiments=include_experiments,
        max_entities_per_type=entities_max_per_type,
        progress_every=progress_every,
        tie_policy=entity_tie_policy,
        dry_run=dry_run,
        report_path=entities_report_path,
    )

    links_result = run_links_sync(
        config_path=config_path,
        node_a=node_a,
        node_b=node_b,
        owner_fullname=owner_fullname,
        include_items=include_items,
        include_experiments=include_experiments,
        max_entities_per_type=links_max_per_type,
        progress_every=progress_every,
        dry_run=dry_run,
        report_path=links_report_path,
    )

    uploads_result = run_uploads_sync(
        config_path=config_path,
        db_path=db_path,
        node_a=node_a,
        node_b=node_b,
        owner_fullname=owner_fullname,
        include_items=include_items,
        include_experiments=include_experiments,
        max_entities=uploads_max_entities,
        progress_every=progress_every,
        preferred_node=uploads_preferred_node,
        dry_run=dry_run,
        report_path=uploads_report_path,
    )

    out = {
        "mode": "incremental",
        "config_path": config_path,
        "db_path": db_path,
        "node_a": node_a,
        "node_b": node_b,
        "owner_fullname": owner_fullname.strip() or None,
        "include_items": include_items,
        "include_experiments": include_experiments,
        "dry_run": dry_run,
        "reports": {
            "entities": entities_report_path,
            "links": links_report_path,
            "uploads": uploads_report_path,
        },
        "summary": {
            "entities": entities_result.get("summary", {}),
            "links": links_result.get("summary", {}),
            "uploads": uploads_result.get("summary", {}),
        },
    }

    with Path(pipeline_report_path).open("w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    print(f"Saved incremental pipeline report to {pipeline_report_path}")
    return out
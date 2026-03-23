#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

from sync.client import get_client
from sync.db import (
    init_db,
    init_link_map,
    clear_links_for_source_entity,
    upsert_entity_link_map,
    get_global_uuid_by_node_local_id,
    get_local_id_by_global_uuid,
    get_links_for_source_entity,
)


# =========================================================
# basic utils
# =========================================================

def load_config(config_path: str) -> dict:
    with open(config_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def summarize_report(report: list[dict]) -> dict[str, int]:
    out: dict[str, int] = {}
    for row in report:
        action = row.get("action", "unknown")
        out[action] = out.get(action, 0) + 1
    return out


def normalize_entity_type_from_link_type(linked_type: str | None) -> str | None:
    if linked_type == "items":
        return "item"
    if linked_type == "experiments":
        return "experiment"
    return None


def plural_entity_type(entity_type: str) -> str:
    if entity_type == "item":
        return "items"
    if entity_type == "experiment":
        return "experiments"
    raise ValueError(f"Unsupported entity_type: {entity_type}")


def get_allowed_entity_types(include_items: bool, include_experiments: bool) -> list[str]:
    allowed = []
    if include_items:
        allowed.append("item")
    if include_experiments:
        allowed.append("experiment")
    if not allowed:
        allowed = ["item", "experiment"]
    return allowed


# =========================================================
# low-level link API wrappers
# =========================================================

def get_forward_links(client, source_entity_type: str, source_entity_id: int, link_group: str) -> list[dict]:
    if source_entity_type == "item":
        if link_group == "items_links":
            return client.get_item_items_links(source_entity_id)
        if link_group == "experiments_links":
            return client.get_item_experiments_links(source_entity_id)

    if source_entity_type == "experiment":
        if link_group == "items_links":
            return client.get_experiment_items_links(source_entity_id)
        if link_group == "experiments_links":
            return client.get_experiment_experiments_links(source_entity_id)

    raise ValueError(
        f"Unsupported combination: source_entity_type={source_entity_type}, link_group={link_group}"
    )


def create_link(
    client,
    source_entity_type: str,
    source_entity_id: int,
    link_group: str,
    linked_local_id: int,
):
    if source_entity_type == "item":
        if link_group == "items_links":
            return client.create_item_to_item_link(source_entity_id, linked_local_id)
        if link_group == "experiments_links":
            return client.create_item_to_experiment_link(source_entity_id, linked_local_id)

    if source_entity_type == "experiment":
        if link_group == "items_links":
            return client.create_experiment_to_item_link(source_entity_id, linked_local_id)
        if link_group == "experiments_links":
            return client.create_experiment_to_experiment_link(source_entity_id, linked_local_id)

    raise ValueError(
        f"Unsupported combination: source_entity_type={source_entity_type}, link_group={link_group}"
    )


def delete_link(
    client,
    source_entity_type: str,
    source_entity_id: int,
    link_group: str,
    linked_local_id: int,
):
    if source_entity_type == "item":
        if link_group == "items_links":
            return client.delete_item_to_item_link(source_entity_id, linked_local_id)
        if link_group == "experiments_links":
            return client.delete_item_to_experiment_link(source_entity_id, linked_local_id)

    if source_entity_type == "experiment":
        if link_group == "items_links":
            return client.delete_experiment_to_item_link(source_entity_id, linked_local_id)
        if link_group == "experiments_links":
            return client.delete_experiment_to_experiment_link(source_entity_id, linked_local_id)

    raise ValueError(
        f"Unsupported combination: source_entity_type={source_entity_type}, link_group={link_group}"
    )


# =========================================================
# collect links into hub DB
# =========================================================

def collect_one_link_group(
    conn,
    *,
    source_node: str,
    source_entity_type: str,
    source_entity_id: int,
    source_global_uuid: str,
    link_group: str,
    links: list[dict],
    report: list[dict],
):
    for linked in links:
        linked_local_id = linked.get("entityid")
        raw_linked_type = linked.get("type")
        linked_entity_type = normalize_entity_type_from_link_type(raw_linked_type)

        if linked_local_id is None or linked_entity_type is None:
            report.append(
                {
                    "action": "skip_bad_link_payload",
                    "source_node": source_node,
                    "source_entity_type": source_entity_type,
                    "source_entity_id": source_entity_id,
                    "source_global_uuid": source_global_uuid,
                    "link_group": link_group,
                    "raw_link": linked,
                }
            )
            continue

        linked_global_uuid = get_global_uuid_by_node_local_id(
            conn,
            linked_entity_type,
            source_node,
            linked_local_id,
        )

        if not linked_global_uuid:
            report.append(
                {
                    "action": "skip_linked_uuid_missing",
                    "source_node": source_node,
                    "source_entity_type": source_entity_type,
                    "source_entity_id": source_entity_id,
                    "source_global_uuid": source_global_uuid,
                    "link_group": link_group,
                    "linked_entity_type": linked_entity_type,
                    "linked_local_id": linked_local_id,
                    "linked_title": linked.get("title"),
                }
            )
            continue

        upsert_entity_link_map(
            conn=conn,
            source_node=source_node,
            source_entity_type=source_entity_type,
            source_entity_id=source_entity_id,
            source_global_uuid=source_global_uuid,
            link_group=link_group,
            linked_entity_type=linked_entity_type,
            linked_local_id=linked_local_id,
            linked_global_uuid=linked_global_uuid,
        )

        report.append(
            {
                "action": "collected",
                "source_node": source_node,
                "source_entity_type": source_entity_type,
                "source_entity_id": source_entity_id,
                "source_global_uuid": source_global_uuid,
                "link_group": link_group,
                "linked_entity_type": linked_entity_type,
                "linked_local_id": linked_local_id,
                "linked_global_uuid": linked_global_uuid,
                "linked_title": linked.get("title"),
            }
        )


def collect_links_from_node(
    conn,
    config: dict,
    source_node: str,
    *,
    owner_fullname: str | None = None,
    include_items: bool = True,
    include_experiments: bool = True,
    max_entities_per_type: int | None = None,
    progress_every: int = 20,
) -> list[dict]:
    client = get_client(source_node, config)
    report: list[dict] = []

    allowed_types = get_allowed_entity_types(include_items, include_experiments)

    for source_entity_type in allowed_types:
        scanned = 0
        matched = 0

        if source_entity_type == "item":
            iterator = client.iter_all_items(
                page_size=100,
                scope=3,
                order="modified_at",
                sort="desc",
                state="1",
                extended=True,
            )
        else:
            iterator = client.iter_all_experiments(
                page_size=100,
                scope=3,
                order="modified_at",
                sort="desc",
                state="1",
                extended=True,
            )

        for obj in iterator:
            scanned += 1
            if progress_every > 0 and scanned % progress_every == 0:
                print(f"[COLLECT LINKS {source_node}] type={source_entity_type} scanned={scanned} matched={matched}")

            if owner_fullname and obj.get("fullname") != owner_fullname:
                continue

            matched += 1
            if max_entities_per_type is not None and matched > max_entities_per_type:
                break

            source_entity_id = obj["id"]
            source_global_uuid = get_global_uuid_by_node_local_id(
                conn,
                source_entity_type,
                source_node,
                source_entity_id,
            )

            if not source_global_uuid:
                report.append(
                    {
                        "action": "skip_no_source_uuid",
                        "source_node": source_node,
                        "source_entity_type": source_entity_type,
                        "source_entity_id": source_entity_id,
                        "title": obj.get("title"),
                    }
                )
                continue

            clear_links_for_source_entity(conn, source_node, source_entity_type, source_entity_id)

            for link_group in ("items_links", "experiments_links"):
                try:
                    links = get_forward_links(client, source_entity_type, source_entity_id, link_group)
                except Exception as e:
                    report.append(
                        {
                            "action": "warn_read_links_failed",
                            "source_node": source_node,
                            "source_entity_type": source_entity_type,
                            "source_entity_id": source_entity_id,
                            "source_global_uuid": source_global_uuid,
                            "title": obj.get("title"),
                            "link_group": link_group,
                            "error": str(e),
                        }
                    )
                    continue

                collect_one_link_group(
                    conn,
                    source_node=source_node,
                    source_entity_type=source_entity_type,
                    source_entity_id=source_entity_id,
                    source_global_uuid=source_global_uuid,
                    link_group=link_group,
                    links=links,
                    report=report,
                )

    return report


# =========================================================
# desired links on target side
# =========================================================

def build_desired_links_for_target_entity(
    conn,
    *,
    target_node: str,
    source_entity_type: str,
    source_global_uuid: str,
) -> dict[str, set[tuple[str, str]]]:
    """
    Returns:
        {
            "items_links": {("item", linked_global_uuid), ...},
            "experiments_links": {("experiment", linked_global_uuid), ...},
        }

    using the authoritative hub-collected links for the entity identified by source_global_uuid.
    """
    target_source_local_id = get_local_id_by_global_uuid(conn, source_global_uuid, source_entity_type, target_node)
    if target_source_local_id is None:
        return {"items_links": set(), "experiments_links": set()}

    rows = get_links_for_source_entity(conn, target_node, source_entity_type, target_source_local_id)

    out = {
        "items_links": set(),
        "experiments_links": set(),
    }
    for row in rows:
        out[row["link_group"]].add((row["linked_entity_type"], row["linked_global_uuid"]))
    return out


def build_current_links_for_target_entity(
    conn,
    client,
    *,
    target_node: str,
    source_entity_type: str,
    source_entity_id: int,
) -> dict[str, set[tuple[str, str]]]:
    out = {
        "items_links": set(),
        "experiments_links": set(),
    }

    for link_group in ("items_links", "experiments_links"):
        try:
            links = get_forward_links(client, source_entity_type, source_entity_id, link_group)
        except Exception:
            continue

        for linked in links:
            linked_local_id = linked.get("entityid")
            linked_entity_type = normalize_entity_type_from_link_type(linked.get("type"))
            if linked_local_id is None or linked_entity_type is None:
                continue

            linked_global_uuid = get_global_uuid_by_node_local_id(
                conn,
                linked_entity_type,
                target_node,
                linked_local_id,
            )
            if not linked_global_uuid:
                continue

            out[link_group].add((linked_entity_type, linked_global_uuid))

    return out


# =========================================================
# apply mirror to one target entity
# =========================================================

def apply_links_to_target_entity(
    conn,
    config: dict,
    *,
    target_node: str,
    source_entity_type: str,
    source_global_uuid: str,
    dry_run: bool = False,
) -> list[dict]:
    report: list[dict] = []
    client = get_client(target_node, config)
    can_write = bool(config["nodes"][target_node].get("can_write", True))

    source_entity_id = get_local_id_by_global_uuid(conn, source_global_uuid, source_entity_type, target_node)
    if source_entity_id is None:
        report.append(
            {
                "action": "skip_target_entity_missing",
                "target_node": target_node,
                "source_entity_type": source_entity_type,
                "source_global_uuid": source_global_uuid,
            }
        )
        return report

    desired = build_desired_links_for_target_entity(
        conn,
        target_node=target_node,
        source_entity_type=source_entity_type,
        source_global_uuid=source_global_uuid,
    )
    current = build_current_links_for_target_entity(
        conn,
        client,
        target_node=target_node,
        source_entity_type=source_entity_type,
        source_entity_id=source_entity_id,
    )

    for link_group in ("items_links", "experiments_links"):
        desired_set = desired[link_group]
        current_set = current[link_group]

        to_add = desired_set - current_set
        to_remove = current_set - desired_set

        # add missing
        for linked_entity_type, linked_global_uuid in sorted(to_add):
            linked_local_id = get_local_id_by_global_uuid(
                conn,
                linked_global_uuid,
                linked_entity_type,
                target_node,
            )
            if linked_local_id is None:
                report.append(
                    {
                        "action": "skip_add_target_link_missing_local_id",
                        "target_node": target_node,
                        "source_entity_type": source_entity_type,
                        "source_entity_id": source_entity_id,
                        "source_global_uuid": source_global_uuid,
                        "link_group": link_group,
                        "linked_entity_type": linked_entity_type,
                        "linked_global_uuid": linked_global_uuid,
                    }
                )
                continue

            if dry_run:
                report.append(
                    {
                        "action": "would_add_link",
                        "target_node": target_node,
                        "source_entity_type": source_entity_type,
                        "source_entity_id": source_entity_id,
                        "source_global_uuid": source_global_uuid,
                        "link_group": link_group,
                        "linked_entity_type": linked_entity_type,
                        "linked_global_uuid": linked_global_uuid,
                        "linked_local_id_on_target": linked_local_id,
                    }
                )
                continue

            if not can_write:
                report.append(
                    {
                        "action": "skip_add_link_readonly",
                        "target_node": target_node,
                        "source_entity_type": source_entity_type,
                        "source_entity_id": source_entity_id,
                        "source_global_uuid": source_global_uuid,
                        "link_group": link_group,
                        "linked_entity_type": linked_entity_type,
                        "linked_global_uuid": linked_global_uuid,
                    }
                )
                continue

            try:
                create_link(
                    client,
                    source_entity_type,
                    source_entity_id,
                    link_group,
                    linked_local_id,
                )
                report.append(
                    {
                        "action": "added_link",
                        "target_node": target_node,
                        "source_entity_type": source_entity_type,
                        "source_entity_id": source_entity_id,
                        "source_global_uuid": source_global_uuid,
                        "link_group": link_group,
                        "linked_entity_type": linked_entity_type,
                        "linked_global_uuid": linked_global_uuid,
                        "linked_local_id_on_target": linked_local_id,
                    }
                )
            except Exception as e:
                report.append(
                    {
                        "action": "failed_add_link",
                        "target_node": target_node,
                        "source_entity_type": source_entity_type,
                        "source_entity_id": source_entity_id,
                        "source_global_uuid": source_global_uuid,
                        "link_group": link_group,
                        "linked_entity_type": linked_entity_type,
                        "linked_global_uuid": linked_global_uuid,
                        "linked_local_id_on_target": linked_local_id,
                        "error": str(e),
                    }
                )

        # remove extra
        for linked_entity_type, linked_global_uuid in sorted(to_remove):
            linked_local_id = get_local_id_by_global_uuid(
                conn,
                linked_global_uuid,
                linked_entity_type,
                target_node,
            )
            if linked_local_id is None:
                report.append(
                    {
                        "action": "skip_remove_target_link_missing_local_id",
                        "target_node": target_node,
                        "source_entity_type": source_entity_type,
                        "source_entity_id": source_entity_id,
                        "source_global_uuid": source_global_uuid,
                        "link_group": link_group,
                        "linked_entity_type": linked_entity_type,
                        "linked_global_uuid": linked_global_uuid,
                    }
                )
                continue

            if dry_run:
                report.append(
                    {
                        "action": "would_remove_link",
                        "target_node": target_node,
                        "source_entity_type": source_entity_type,
                        "source_entity_id": source_entity_id,
                        "source_global_uuid": source_global_uuid,
                        "link_group": link_group,
                        "linked_entity_type": linked_entity_type,
                        "linked_global_uuid": linked_global_uuid,
                        "linked_local_id_on_target": linked_local_id,
                    }
                )
                continue

            if not can_write:
                report.append(
                    {
                        "action": "skip_remove_link_readonly",
                        "target_node": target_node,
                        "source_entity_type": source_entity_type,
                        "source_entity_id": source_entity_id,
                        "source_global_uuid": source_global_uuid,
                        "link_group": link_group,
                        "linked_entity_type": linked_entity_type,
                        "linked_global_uuid": linked_global_uuid,
                    }
                )
                continue

            try:
                delete_link(
                    client,
                    source_entity_type,
                    source_entity_id,
                    link_group,
                    linked_local_id,
                )
                report.append(
                    {
                        "action": "removed_link",
                        "target_node": target_node,
                        "source_entity_type": source_entity_type,
                        "source_entity_id": source_entity_id,
                        "source_global_uuid": source_global_uuid,
                        "link_group": link_group,
                        "linked_entity_type": linked_entity_type,
                        "linked_global_uuid": linked_global_uuid,
                        "linked_local_id_on_target": linked_local_id,
                    }
                )
            except Exception as e:
                report.append(
                    {
                        "action": "failed_remove_link",
                        "target_node": target_node,
                        "source_entity_type": source_entity_type,
                        "source_entity_id": source_entity_id,
                        "source_global_uuid": source_global_uuid,
                        "link_group": link_group,
                        "linked_entity_type": linked_entity_type,
                        "linked_global_uuid": linked_global_uuid,
                        "linked_local_id_on_target": linked_local_id,
                        "error": str(e),
                    }
                )

    return report


# =========================================================
# main orchestration
# =========================================================

def run_links_sync(
    *,
    config_path: str,
    node_a: str,
    node_b: str,
    owner_fullname: str = "",
    include_items: bool = True,
    include_experiments: bool = True,
    max_entities_per_type: int | None = None,
    progress_every: int = 20,
    dry_run: bool = False,
    report_path: str = "reports/links_sync_report.json",
) -> dict[str, Any]:
    load_dotenv()
    config = load_config(config_path)
    conn = init_db(config["database"]["path"])
    init_link_map(conn)

    owner_fullname = owner_fullname.strip() or None

    collect_report: list[dict] = []
    collect_report.extend(
        collect_links_from_node(
            conn=conn,
            config=config,
            source_node=node_a,
            owner_fullname=owner_fullname,
            include_items=include_items,
            include_experiments=include_experiments,
            max_entities_per_type=max_entities_per_type,
            progress_every=progress_every,
        )
    )
    collect_report.extend(
        collect_links_from_node(
            conn=conn,
            config=config,
            source_node=node_b,
            owner_fullname=owner_fullname,
            include_items=include_items,
            include_experiments=include_experiments,
            max_entities_per_type=max_entities_per_type,
            progress_every=progress_every,
        )
    )

    # Build set of source entities present in hub link map by scanning collected rows
    target_entities: set[tuple[str, str]] = set()
    for row in collect_report:
        if row.get("action") == "collected":
            target_entities.add((row["source_entity_type"], row["source_global_uuid"]))

    apply_report: list[dict] = []
    processed = 0
    for source_entity_type, source_global_uuid in sorted(target_entities):
        processed += 1
        if progress_every > 0 and processed % progress_every == 0:
            print(f"[APPLY LINKS] processed={processed}")

        apply_report.extend(
            apply_links_to_target_entity(
                conn,
                config,
                target_node=node_a,
                source_entity_type=source_entity_type,
                source_global_uuid=source_global_uuid,
                dry_run=dry_run,
            )
        )
        apply_report.extend(
            apply_links_to_target_entity(
                conn,
                config,
                target_node=node_b,
                source_entity_type=source_entity_type,
                source_global_uuid=source_global_uuid,
                dry_run=dry_run,
            )
        )

    full_report = collect_report + apply_report
    summary = summarize_report(full_report)

    out = {
        "node_a": node_a,
        "node_b": node_b,
        "owner_fullname": owner_fullname,
        "dry_run": dry_run,
        "summary": summary,
        "rows": full_report,
    }

    report_file = Path(report_path)
    report_file.parent.mkdir(parents=True, exist_ok=True)
    with report_file.open("w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    print("Summary:", json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"Saved report to {report_file}")

    return out


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Link synchronization stage.")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--node-a", default="darmstadt")
    parser.add_argument("--node-b", default="demo")
    parser.add_argument("--owner-fullname", default="")
    parser.add_argument("--include-items", action="store_true")
    parser.add_argument("--include-experiments", action="store_true")
    parser.add_argument("--max-entities-per-type", type=int, default=None)
    parser.add_argument("--progress-every", type=int, default=20)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--report-path", default="reports/links_sync_report.json")
    return parser


def main():
    parser = build_arg_parser()
    args = parser.parse_args()

    include_items = args.include_items
    include_experiments = args.include_experiments
    if not include_items and not include_experiments:
        include_items = True
        include_experiments = True

    run_links_sync(
        config_path=args.config,
        node_a=args.node_a,
        node_b=args.node_b,
        owner_fullname=args.owner_fullname,
        include_items=include_items,
        include_experiments=include_experiments,
        max_entities_per_type=args.max_entities_per_type,
        progress_every=args.progress_every,
        dry_run=args.dry_run,
        report_path=args.report_path,
    )


if __name__ == "__main__":
    main()